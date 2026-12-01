"""Flowsint enricher: That's Them people search (T83).

Input: an Individual (primary subject or family member). Searches
That's Them and, only when the host-side person-verification
gate confirms the candidate is the correct person (name
agreement + corroboration against known subject facts), writes
birth month/year and aliases onto the subject, creates
partial-address Location nodes (street name + city/state/ZIP —
house numbers are masked on the free tier and flagged partial),
fans out listed family members as unrestricted relatives, and
stores masked phone prefixes / emails as structured partial
identifiers on the subject: they partially verify candidates
against known full values, accumulate across sources, and
complete when a full value satisfies the mask (never written as
full Phone or Email nodes). Unverified or ambiguous candidates
write nothing; the rejection reasons are logged for review.

Calls the Kali-local OSINT host API (/trigger-thatsthem), which
drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    fan_out_family,
    graph_subject_facts,
    host_api_post,
    known_identifiers,
    mark_related,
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

API_PATH = "/trigger-thatsthem"
SOURCE = "thatsthem"
ROLE_ASSOCIATE = "associate"


def _year_of(value: Optional[str]) -> Optional[int]:
    """Extract a 4-digit year from a date string, if present."""
    if not value:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


@flowsint_enricher
class IndividualToThatsThemEnricher(Enricher):
    """[That's Them] Birth data, aliases, address history, and family."""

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
        return "individual_to_thatsthem"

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
        """Search That's Them for each authorized individual."""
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
                "first": first,
                "last": last,
                "birth_year": _year_of(individual.birth_date),
                "age": individual.age,
                "city": city,
                "state": state,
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
                    {"message": f"[That's Them] failed for {first} {last}: {result.get('error', status)}"},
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
                    {"message": unverified_message("That's Them", f"{first} {last}", result)},
                )
                enriched.append(individual)
                continue
            mark_subject(individual)
            if chosen.get("birth_year") and not individual.birth_date:
                month = chosen.get("birth_month") or 1
                individual.birth_date = f"{chosen['birth_year']}-{int(month):02d}"
            if chosen.get("age") is not None and individual.age is None:
                individual.age = chosen["age"]
            aliases = [a for a in chosen.get("aliases") or [] if a]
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
        """Write addresses, family, and the partial-evidence Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            chosen = extraction["chosen"]
            # Re-check the gate before any graph write: scan()
            # already filtered, but postprocess must never fan out
            # an unverified record.
            if not verification_ok({"verification": extraction.get("verification")}):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[That's Them] Skipping unverified record for {individual.full_name}"},
                )
                continue

            # Masked identifiers become structured partials on the
            # subject (accumulating across sources), then any full
            # values already known — or found in this record's
            # attributes — complete the masks they satisfy.
            merge_partial_identifiers(
                individual,
                chosen.get("partial_phones") or [],
                chosen.get("partial_emails") or [],
                SOURCE,
            )
            known = known_identifiers(individual)
            full_phones = list(chosen.get("phones_full") or [])
            completions = reconcile_partials(
                individual,
                known["known_phones"] + full_phones,
                known["known_emails"],
                SOURCE,
            )
            if completions:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[That's Them] {len(completions)} partial(s) completed for {individual.full_name}"},
                )

            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            # Full numbers actually present in page attributes become
            # Phone nodes (never fabricated from prefixes).
            for num in full_phones:
                key = f"phone:{num}"
                phone_obj = Phone(number=num)
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(phone_obj, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "HAS_PHONE"):
                    self.create_relationship(
                        individual, phone_obj, "HAS_PHONE",
                        properties=provenance(SOURCE),
                    )

            addresses: List[Any] = []
            if chosen.get("current_address"):
                addresses.append((chosen["current_address"], "LIVES_AT"))
            for addr in chosen.get("previous_addresses") or []:
                addresses.append((addr, "LIVED_AT"))
            for addr, rel in addresses:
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
                if tracker.should_create_relationship(src_key, loc_key, rel):
                    props = provenance(SOURCE)
                    props["address_partial"] = "true"
                    self.create_relationship(individual, loc, rel, properties=props)

            people = [
                {"name": name, "relationship": "family", "basis": "stated"}
                for name in chosen.get("family") or []
            ]
            fan_out_family(self, individual, people, SOURCE, tracker)

            for name in chosen.get("associates") or []:
                assoc = Individual.from_string(name)
                mark_related(assoc, ROLE_ASSOCIATE)
                key = f"person:{name.lower()}:"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(assoc, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "ASSOCIATED_WITH"):
                    self.create_relationship(
                        individual, assoc, "ASSOCIATED_WITH",
                        properties=provenance(SOURCE),
                    )

            doc = Document(
                title=f"That's Them record: {chosen.get('name') or individual.full_name}",
                description=json.dumps({
                    "identity_verification": verification_summary(
                        extraction.get("verification")
                    ),
                    "match_score": chosen.get("score"),
                    "candidates_considered": len(extraction.get("candidates") or []),
                    "birth": {
                        "month": chosen.get("birth_month"),
                        "year": chosen.get("birth_year"),
                        "age": chosen.get("age"),
                    },
                    "aliases": chosen.get("aliases"),
                    "lives_in": {"city": chosen.get("city"), "state": chosen.get("state")},
                    "phone_prefixes_partial": chosen.get("phone_prefixes"),
                    "masked_emails_partial": chosen.get("masked_emails"),
                    "partial_corroboration": chosen.get("partial_corroboration"),
                    "partial_completions": completions,
                    "phones_full": full_phones,
                    "family": chosen.get("family"),
                    "associates": chosen.get("associates"),
                }, indent=1, default=str)[:8000],
                doc_type="People Search Record",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="thatsthem",
                source_url=extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
