"""Flowsint enricher: AnyWho people search (T82).

Input: an Individual (primary subject or family member). Searches
AnyWho and, only when the host-side person-verification gate
confirms the candidate is the correct person (name agreement +
corroboration against known subject facts), writes age and
aliases onto the subject, creates partial-address Location nodes
with residence year ranges (valid_from/valid_until edge props),
fans out listed relatives as unrestricted family members, and
stores phone prefixes + carriers and masked emails in a Document
as partial evidence (never as full Phone/Email nodes — AnyWho
masks subscriber digits on the free tier). Unverified or
ambiguous candidates write nothing; the rejection reasons are
logged for review.

Calls the Kali-local OSINT host API (/trigger-anywho), which
drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    fan_out_family,
    graph_subject_facts,
    host_api_post,
    known_identifiers,
    mark_subject,
    merge_partial_identifiers,
    provenance,
    reconcile_partials,
    stamp,
    unverified_message,
    verification_ok,
    verification_summary,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-anywho"
SOURCE = "anywho"


@flowsint_enricher
class IndividualToAnyWhoEnricher(Enricher):
    """[AnyWho] Address history with years, relatives, contact prefixes."""

    InputType = Individual
    OutputType = Individual

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault=None,
        params: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        return []

    @classmethod
    def name(cls) -> str:
        return "individual_to_anywho"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep only authorized subjects/family members with a name."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, Individual):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(Individual.from_string(item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search AnyWho for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            first = individual.first_name or ""
            last = individual.last_name or ""
            if not (first and last) and individual.full_name:
                parts = individual.full_name.split()
                if len(parts) >= 2:
                    first, last = parts[0], parts[-1]
            if not (first and last):
                enriched.append(individual)
                continue
            city = state = None
            residence = individual.place_of_residence or ""
            if "," in residence:
                bits = [b.strip() for b in residence.split(",")]
                city = bits[0] or None
                state = bits[1][:2] if len(bits) > 1 else None
            payload = {
                "first": first, "last": last,
                "age": individual.age, "city": city, "state": state,
                # Known full/partial identifiers let masked candidate
                # data partially verify the match host-side.
                **known_identifiers(individual),
                # Full subject facts (graph locations, relatives,
                # identifiers) drive the person-verification gate.
                "subject_facts": graph_subject_facts(self, individual),
            }
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[AnyWho] failed for {first} {last}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            chosen = result.get("chosen")
            # Defense in depth: never trust a chosen candidate the
            # verification gate did not confirm — no subject stamp,
            # no field writes, nothing for postprocess to fan out.
            if not chosen or not verification_ok(result):
                Logger.info(
                    self.sketch_id,
                    {"message": unverified_message("AnyWho", f"{first} {last}", result)},
                )
                enriched.append(individual)
                continue
            mark_subject(individual)
            detail = chosen.get("detail") or {}
            age = detail.get("age") or chosen.get("age")
            if age is not None and individual.age is None:
                individual.age = age
            aliases = [
                a for a in (detail.get("aliases") or chosen.get("aliases") or [])
                if a
            ]
            if aliases:
                existing = list(getattr(individual, "aliases", None) or [])
                for alias in aliases:
                    if alias not in existing and alias != individual.full_name:
                        existing.append(alias)
                try:
                    individual.aliases = existing
                except Exception:
                    pass
            self._extracted_data.append({
                "individual": individual,
                "chosen": chosen,
                "candidates": result.get("candidates") or [],
                "search_url": result.get("search_url"),
                "verification": result.get("verification"),
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write addresses, relatives, and the partial-evidence Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            chosen = extraction["chosen"]
            detail = chosen.get("detail") or {}
            # Re-check the gate before any graph write: scan()
            # already filtered, but postprocess must never fan out
            # an unverified record.
            if not verification_ok({"verification": extraction.get("verification")}):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[AnyWho] Skipping unverified record for {individual.full_name}"},
                )
                continue

            # Masked identifiers (card prefixes + detail carriers /
            # masked emails) become structured partials on the
            # subject; known full values complete the masks they
            # satisfy.
            partial_phones = list(chosen.get("partial_phones") or []) + list(
                detail.get("partial_phones") or []
            )
            partial_emails = list(detail.get("partial_emails") or [])
            merge_partial_identifiers(
                individual, partial_phones, partial_emails, SOURCE
            )
            known = known_identifiers(individual)
            completions = reconcile_partials(
                individual,
                known["known_phones"],
                known["known_emails"],
                SOURCE,
            )
            if completions:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[AnyWho] {len(completions)} partial(s) completed for {individual.full_name}"},
                )

            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            addresses: List[Dict[str, Any]] = list(detail.get("addresses") or [])
            if not addresses:
                if chosen.get("lives_in"):
                    addresses.append(dict(chosen["lives_in"], current=True))
                addresses.extend(chosen.get("previous") or [])
            for addr in addresses:
                loc = Location(
                    address=addr.get("street") or "",
                    city=addr.get("city") or "",
                    state=addr.get("state") or "",
                    zip=addr.get("zip") or "",
                    country=addr.get("country") or "US",
                )
                try:
                    loc.address_partial = True
                except Exception:
                    pass
                loc_key = (
                    f"address:{(addr.get('street') or '').lower()}_"
                    f"{(addr.get('city') or '').lower()}_{addr.get('zip') or ''}"
                )
                if not tracker.node_seen(loc_key):
                    tracker.mark_node(loc_key)
                    self.create_node(stamp(loc, source=SOURCE))
                rel = "LIVES_AT" if addr.get("current") else "LIVED_AT"
                if tracker.should_create_relationship(src_key, loc_key, rel):
                    props = provenance(SOURCE)
                    props["address_partial"] = "true"
                    if addr.get("valid_from"):
                        props["valid_from"] = str(addr["valid_from"])
                    if addr.get("valid_until"):
                        props["valid_until"] = str(addr["valid_until"])
                    if addr.get("residence_type"):
                        props["residence_type"] = str(addr["residence_type"])
                    self.create_relationship(individual, loc, rel, properties=props)

            people: List[Dict[str, Any]] = []
            for rel in detail.get("relatives") or []:
                people.append({
                    "name": rel.get("name"),
                    "relationship": "relative",
                    "basis": "stated",
                    "age": rel.get("age"),
                })
            if not people:
                people = [
                    {"name": name, "relationship": "relative", "basis": "stated"}
                    for name in chosen.get("related") or []
                ]
            created = fan_out_family(self, individual, people, SOURCE, tracker)
            for rel in detail.get("relatives") or []:
                node = created.get(rel.get("name") or "")
                if node is not None and rel.get("age") is not None:
                    try:
                        node.age = int(rel["age"])
                    except (TypeError, ValueError):
                        pass

            doc = Document(
                title=f"AnyWho record: {detail.get('name') or chosen.get('name') or individual.full_name}",
                description=json.dumps({
                    "identity_verification": verification_summary(
                        extraction.get("verification")
                    ),
                    "match_score": chosen.get("score"),
                    "candidates_considered": len(extraction.get("candidates") or []),
                    "detail_url": chosen.get("detail_url"),
                    "counts": chosen.get("counts"),
                    "phone_prefixes_partial": detail.get("phones") or chosen.get("phone_prefixes"),
                    "masked_emails_partial": detail.get("masked_emails"),
                    "partial_corroboration": chosen.get("partial_corroboration"),
                    "partial_completions": completions,
                    "online_presence": detail.get("online_presence"),
                    "legal_records_count": detail.get("legal_records"),
                }, indent=1, default=str)[:8000],
                doc_type="People Search Record",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="anywho",
                source_url=extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
