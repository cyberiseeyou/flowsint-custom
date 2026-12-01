"""Flowsint enricher: Nuwber people search (T85).

Input: an Individual (primary subject or family member). Uses
Nuwber's direct /name/{slug}/{state} route; only when the
host-side person-verification gate confirms the candidate is
the correct person (name agreement + corroboration against
known subject facts, re-verified against the detail page)
does it write full date of birth and age onto the subject,
create Phone nodes for full numbers the detail page actually
carries (Nuwber detail pages are not masked the way That's
Them/AnyWho are), create Location nodes with address-history
year ranges, fan out FAQ/family-section relatives as
unrestricted family members with their stated relationship
labels, and store property notes and FAQ text in a Document.
Unverified or ambiguous candidates write nothing; the
rejection reasons are logged for review.

When Nuwber's Cloudflare edge blocks the request, the host
returns an explicit blocked error and this enricher writes
nothing — blocked is reported, never disguised as no data.

Calls the Kali-local OSINT host API (/trigger-nuwber).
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
    mark_subject,
    provenance,
    stamp,
    unverified_message,
    verification_ok,
    verification_summary,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-nuwber"
SOURCE = "nuwber"


@flowsint_enricher
class IndividualToNuwberEnricher(Enricher):
    """[Nuwber] Full DOB, phones, address history, FAQ family (when unblocked)."""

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
        return "individual_to_nuwber"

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
        """Search Nuwber for each authorized individual."""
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
                # Full subject facts (graph locations, relatives,
                # identifiers) drive the person-verification gate.
                "subject_facts": graph_subject_facts(self, individual),
            }
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Nuwber] failed for {first} {last}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            if result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Nuwber] {first} {last}: {result['error']}"},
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
                    {"message": unverified_message("Nuwber", f"{first} {last}", result)},
                )
                enriched.append(individual)
                continue
            mark_subject(individual)
            detail = chosen.get("detail") or {}
            if detail.get("dob"):
                individual.birth_date = detail["dob"]
            age = detail.get("age") or chosen.get("age")
            if age is not None and individual.age is None:
                individual.age = age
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
        """Write phones, addresses, relatives, and the record Document."""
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
                    {"message": f"[Nuwber] Skipping unverified record for {individual.full_name}"},
                )
                continue
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            for number in detail.get("phones") or []:
                phone = Phone(number=number)
                phone_key = f"phone:{number}"
                if not tracker.node_seen(phone_key):
                    tracker.mark_node(phone_key)
                    self.create_node(stamp(phone, source=SOURCE))
                if tracker.should_create_relationship(src_key, phone_key, "HAS_PHONE"):
                    self.create_relationship(
                        individual, phone, "HAS_PHONE", properties=provenance(SOURCE)
                    )

            addresses: List[Dict[str, Any]] = []
            if detail.get("current_address"):
                addresses.append(dict(detail["current_address"], current=True))
            for addr in detail.get("address_history") or []:
                if detail.get("current_address") and addr == detail["current_address"]:
                    continue
                addresses.append(addr)
            for addr in addresses:
                loc = Location(
                    address=addr.get("street") or "",
                    city=addr.get("city") or "",
                    state=addr.get("state") or "",
                    zip=addr.get("zip") or "",
                    country=addr.get("country") or "US",
                )
                if addr.get("partial"):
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
                    if addr.get("partial"):
                        props["address_partial"] = "true"
                    if addr.get("valid_from"):
                        props["valid_from"] = str(addr["valid_from"])
                    if addr.get("valid_until"):
                        props["valid_until"] = str(addr["valid_until"])
                    self.create_relationship(individual, loc, rel, properties=props)

            people = [
                {
                    "name": rel.get("name"),
                    "relationship": rel.get("relationship") or "relative",
                    "basis": rel.get("basis") or "stated",
                    "cited_text": rel.get("cited_text"),
                }
                for rel in detail.get("relatives") or []
            ]
            fan_out_family(self, individual, people, SOURCE, tracker)

            doc = Document(
                title=f"Nuwber record: {detail.get('name') or chosen.get('name') or individual.full_name}",
                description=json.dumps({
                    "identity_verification": verification_summary(
                        extraction.get("verification")
                    ),
                    "match_score": chosen.get("score"),
                    "detail_url": chosen.get("detail_url"),
                    "dob": detail.get("dob"),
                    "property": detail.get("property"),
                    "faq": detail.get("faq"),
                }, indent=1, default=str)[:8000],
                doc_type="People Search Record",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="nuwber",
                source_url=extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
