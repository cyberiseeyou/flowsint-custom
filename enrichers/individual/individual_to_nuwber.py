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
from flowsint_types import Document, Individual, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    note_direct_fetch,
    note_host_failure,
    note_unverified,
    record_url_from_result,
    reject_suspect_url,
    search_city_state,
    fan_out_family,
    graph_subject_facts,
    host_api_post,
    mark_subject,
    name_parts_for,
    provenance,
    reconcile_partials_with_graph,
    stamp,
    write_address_reconciled,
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
            # Normalized name parts: a surname carrying a middle
            # initial ("A Labaume") searches under the real
            # surname, the initial kept as a middle token.
            _parts = name_parts_for(individual)
            first, last = _parts["first"], _parts["last"]
            if not (first and last):
                enriched.append(individual)
                continue
            # City AND state from seed anchors / known addresses
            # (Track I1): a name-only search is how same-name
            # strangers enter the candidate pool.
            facts = graph_subject_facts(self, individual)
            city, state = search_city_state(individual, facts)
            payload = {
                "first": first, "last": last,
                "age": individual.age, "city": city, "state": state,
                # Full subject facts (graph locations, relatives,
                # identifiers) drive the person-verification gate.
                "subject_facts": facts,
            }
            stored_url = direct_url_for(
                individual, enricher="individual_to_nuwber", source=SOURCE
            )
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Nuwber] failed for {first} {last}: {result.get('error', status)}"},
                )
                note_host_failure(
                    self, "Nuwber", f"{first} {last}",
                    status, result.get("error"),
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
            note_direct_fetch(self, result, source=SOURCE)
            chosen = result.get("chosen")
            # Defense in depth: never trust a chosen candidate the
            # verification gate did not confirm — no subject stamp,
            # no field writes, nothing for postprocess to fan out.
            if not chosen or not verification_ok(result):
                if result.get("direct_fetch") and result.get("verification"):
                    self._job_outcome = reject_suspect_url(
                        self, individual,
                        str(result.get("direct_url") or ""),
                        SOURCE, "Nuwber", result.get("verification"),
                    )
                Logger.info(
                    self.sketch_id,
                    {"message": unverified_message("Nuwber", f"{first} {last}", result)},
                )
                if not (result.get("direct_fetch") and result.get("verification")):
                    note_unverified(
                        self, individual, "Nuwber", SOURCE,
                        result.get("verification"),
                    )
                enriched.append(individual)
                continue
            mark_subject(individual)
            record_url = record_url_from_result(result)
            if record_url:
                attach_record_url(
                    individual, record_url,
                    enricher="individual_to_nuwber", source=SOURCE,
                )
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
                "record_url": record_url,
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
            # Track I4: Nuwber full phones complete stored
            # partials from earlier masked sources.
            reconcile_partials_with_graph(self, individual, SOURCE)
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            for number in detail.get("phones") or []:
                phone = Phone(number=number)
                attach_record_url(
                    phone, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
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
                # Track I4: reconciled write — partials matching
                # a known full address become evidence on it.
                rel = "LIVES_AT" if addr.get("current") else "LIVED_AT"
                edge_props: Dict[str, Any] = {}
                if addr.get("valid_from"):
                    edge_props["valid_from"] = str(addr["valid_from"])
                if addr.get("valid_until"):
                    edge_props["valid_until"] = str(addr["valid_until"])
                _outcome, loc = write_address_reconciled(
                    self, individual, addr, rel, SOURCE, tracker,
                    edge_props=edge_props,
                    force_partial=bool(addr.get("partial")),
                    record_url=extraction.get("record_url"),
                )

            people = [
                {
                    "name": rel.get("name"),
                    "relationship": rel.get("relationship") or "relative",
                    "basis": rel.get("basis") or "stated",
                    "cited_text": rel.get("cited_text"),
                }
                for rel in detail.get("relatives") or []
            ]
            fan_out_family(
                self, individual, people, SOURCE, tracker,
                record_url=extraction.get("record_url"),
            )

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
                source_url=extraction.get("record_url") or extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
