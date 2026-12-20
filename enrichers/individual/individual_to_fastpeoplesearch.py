"""Flowsint enricher: Fast People Search (T152).

Input: an Individual (primary subject or family member). Searches
Fast People Search and, only when the host-side
person-verification gate confirms the candidate is the correct
person (name agreement + corroboration against known subject
facts), writes birth month/year, age, and aliases onto the
subject, creates full Phone/Email nodes with carrier and
first/last-reported dates, full-address Location nodes (current
address with its since-date and property facts; previous
addresses with recorded dates), fans out listed relatives as
unrestricted family members with birth years, and records
associates as restricted related people. Masked values, when a
profile masks them, become structured partial identifiers;
FPS's full values complete stored masks from other sources.
Unverified or ambiguous candidates write nothing; the
rejection reasons are logged for review.

FPS often retains data removed elsewhere (Bazzell ch. 17), so
it corroborates TPS/ThatsThem/AnyWho: a second source stamps
nodes corroborated via the shared provenance helper.

Calls the Kali-local OSINT host API (/trigger-fastpeoplesearch),
which drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, Individual, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    birth_date_from_parts,
    merge_birth_date_into,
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
    known_identifiers,
    mark_related,
    mark_subject,
    merge_partial_identifiers,
    name_parts_for,
    provenance,
    reconcile_partials,
    reconcile_partials_with_graph,
    stamp,
    write_address_reconciled,
    unverified_message,
    verification_ok,
    verification_summary,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-fastpeoplesearch"
SOURCE = "fastpeoplesearch"
ROLE_ASSOCIATE = "associate"


def _year_of(value: Optional[str]) -> Optional[int]:
    """Extract a 4-digit year from a date string, if present."""
    if not value:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


@flowsint_enricher
class IndividualToFastPeopleSearchEnricher(Enricher):
    """[Fast People Search] Contact, address, and family sweep."""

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
        return "individual_to_fastpeoplesearch"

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
        """Search Fast People Search for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            parts = name_parts_for(individual)
            first, last = parts["first"], parts["last"]
            if not (first and last):
                enriched.append(individual)
                continue
            facts = graph_subject_facts(self, individual)
            city, state = search_city_state(individual, facts)
            payload = {
                "first": first,
                "last": last,
                "full_name": individual.full_name or parts["full"],
                "aliases": parts["variants"],
                "birth_year": _year_of(individual.birth_date),
                "age": individual.age,
                "city": city,
                "state": state,
                **known_identifiers(individual),
                "subject_facts": facts,
            }
            stored_url = direct_url_for(
                individual,
                enricher="individual_to_fastpeoplesearch", source=SOURCE,
            )
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=420)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Fast People Search] failed for {first} {last}: {result.get('error', status)}"},
                )
                note_host_failure(
                    self, "Fast People Search", f"{first} {last}",
                    status, result.get("error"),
                )
                enriched.append(individual)
                continue
            note_direct_fetch(self, result, source=SOURCE)
            chosen = result.get("chosen")
            # Defense in depth: never trust a chosen candidate the
            # verification gate did not confirm.
            if not chosen or not verification_ok(result):
                if result.get("direct_fetch") and result.get("verification"):
                    self._job_outcome = reject_suspect_url(
                        self, individual,
                        str(result.get("direct_url") or ""),
                        SOURCE, "Fast People Search",
                        result.get("verification"),
                    )
                Logger.info(
                    self.sketch_id,
                    {"message": unverified_message("Fast People Search", f"{first} {last}", result)},
                )
                if not (result.get("direct_fetch") and result.get("verification")):
                    note_unverified(
                        self, individual, "Fast People Search", SOURCE,
                        result.get("verification"),
                    )
                enriched.append(individual)
                continue
            mark_subject(individual)
            record_url = record_url_from_result(result)
            if record_url:
                attach_record_url(
                    individual, record_url,
                    enricher="individual_to_fastpeoplesearch",
                    source=SOURCE,
                )
            detail = chosen.get("detail") or {}
            if detail.get("birth_year"):
                # Never fabricate January: a year-only source
                # stays year-precision; precision merge fills or
                # extends, never overwrites (2026-12-19).
                merge_birth_date_into(
                    individual,
                    birth_date_from_parts(
                        detail.get("birth_year"),
                        detail.get("birth_month"),
                        detail.get("birth_day"),
                    ),
                    source=SOURCE,
                )
            age = detail.get("age") or chosen.get("age")
            if age is not None and individual.age is None:
                individual.age = age
            aliases = list(chosen.get("aliases") or [])
            aliases.extend(detail.get("aliases") or [])
            if detail.get("full_name"):
                aliases.append(detail["full_name"])
            if aliases:
                existing = list(getattr(individual, "aliases", None) or [])
                for alias in aliases:
                    if alias and alias not in existing and alias != individual.full_name:
                        existing.append(alias)
                try:
                    individual.aliases = existing
                except Exception:
                    pass
            self._extracted_data.append({
                "individual": individual,
                "chosen": chosen,
                "detail": detail,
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
        """Write identifiers, addresses, family, and the record Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            chosen = extraction["chosen"]
            detail = extraction["detail"]
            if not verification_ok({"verification": extraction.get("verification")}):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Fast People Search] Skipping unverified record for {individual.full_name}"},
                )
                continue

            merge_partial_identifiers(
                individual,
                detail.get("partial_phones") or [],
                detail.get("partial_emails") or [],
                SOURCE,
            )
            full_phones = [
                p["number"] for p in detail.get("phones") or [] if p.get("number")
            ]
            full_emails = list(detail.get("emails") or [])
            known = known_identifiers(individual)
            completions = reconcile_partials(
                individual,
                known["known_phones"] + full_phones,
                known["known_emails"] + full_emails,
                SOURCE,
            ) + reconcile_partials_with_graph(self, individual, SOURCE)
            if completions:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Fast People Search] {len(completions)} partial(s) completed for {individual.full_name}"},
                )

            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            for phone_info in detail.get("phones") or []:
                num = phone_info.get("number")
                if not num:
                    continue
                key = f"phone:{num}"
                phone_obj = Phone(number=num)
                attach_record_url(
                    phone_obj, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(phone_obj, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "HAS_PHONE"):
                    props = provenance(SOURCE)
                    if phone_info.get("carrier"):
                        props["carrier"] = phone_info["carrier"]
                    if phone_info.get("line_type"):
                        props["line_type"] = phone_info["line_type"]
                    if phone_info.get("first_reported"):
                        props["valid_from"] = phone_info["first_reported"]
                    if phone_info.get("last_reported"):
                        props["last_reported"] = phone_info["last_reported"]
                    if phone_info.get("is_current"):
                        props["is_current"] = True
                    self.create_relationship(
                        individual, phone_obj, "HAS_PHONE", properties=props
                    )

            for email in full_emails:
                key = f"email:{email.strip().lower()}"
                email_obj = Email(email=email)
                attach_record_url(
                    email_obj, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(email_obj, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "HAS_EMAIL"):
                    self.create_relationship(
                        individual, email_obj, "HAS_EMAIL",
                        properties=provenance(SOURCE),
                    )

            self._write_addresses(
                individual, detail, tracker, src_key,
                record_url=extraction.get("record_url"),
            )

            people: List[Dict[str, Any]] = []
            for rel in detail.get("relatives") or []:
                person: Dict[str, Any] = {
                    "name": rel.get("name"),
                    "relationship": "relative",
                    "basis": "stated",
                    "cited_text": "listed as a relative on the "
                    "FastPeopleSearch profile",
                }
                if rel.get("birth_year"):
                    person["birth_year"] = rel["birth_year"]
                people.append(person)
            created = fan_out_family(
                self, individual, people, SOURCE, tracker,
                record_url=extraction.get("record_url"),
            )
            # FPS gives birth month too; sharpen YYYY to YYYY-MM.
            for rel in detail.get("relatives") or []:
                ind = created.get(rel.get("name") or "")
                if ind is not None and rel.get("birth_year") and rel.get("birth_month"):
                    ind.birth_date = (
                        f"{rel['birth_year']}-{int(rel['birth_month']):02d}"
                    )
                    self.create_node(stamp(ind, source=SOURCE))

            for assoc_info in detail.get("associates") or []:
                name = assoc_info.get("name") or ""
                if not name:
                    continue
                assoc = Individual.from_string(name)
                if assoc_info.get("birth_year"):
                    assoc.birth_date = str(assoc_info["birth_year"])
                    if assoc_info.get("birth_month"):
                        assoc.birth_date = (
                            f"{assoc_info['birth_year']}-"
                            f"{int(assoc_info['birth_month']):02d}"
                        )
                if assoc_info.get("age") is not None:
                    assoc.age = assoc_info["age"]
                mark_related(assoc, ROLE_ASSOCIATE)
                attach_record_url(
                    assoc, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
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
                title=f"Fast People Search record: {detail.get('full_name') or chosen.get('name') or individual.full_name}",
                description=json.dumps({
                    "identity_verification": verification_summary(
                        extraction.get("verification")
                    ),
                    "match_score": chosen.get("score"),
                    "candidates_considered": len(extraction.get("candidates") or []),
                    "full_name": detail.get("full_name"),
                    "birth": {
                        "month": detail.get("birth_month"),
                        "year": detail.get("birth_year"),
                        "age": detail.get("age") or chosen.get("age"),
                    },
                    "aliases": detail.get("aliases") or chosen.get("aliases"),
                    "current_address": detail.get("current_address"),
                    "current_since": detail.get("current_since"),
                    "property": detail.get("property"),
                    "phones": detail.get("phones"),
                    "emails": full_emails,
                    "previous_addresses": detail.get("previous_addresses"),
                    "relatives": detail.get("relatives"),
                    "associates": detail.get("associates"),
                    "marital_status": detail.get("marital_status"),
                    "employment": detail.get("employment"),
                    "work_experience": detail.get("work_experience"),
                    "partial_completions": completions,
                    "source_note": "FastPeopleSearch retains data "
                    "removed elsewhere (Bazzell ch. 17); treat as a "
                    "corroboration source.",
                }, indent=1, default=str)[:8000],
                doc_type="People Search Record",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="fastpeoplesearch",
                source_url=extraction.get("record_url") or chosen.get("detail_url") or extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results

    def _write_addresses(
        self,
        individual: Individual,
        detail: Dict[str, Any],
        tracker: RelationshipTracker,
        src_key: str,
        record_url: Optional[str] = None,
    ) -> None:
        """Create Location nodes + residence edges from FPS addresses.

        Track I4: writes go through write_address_reconciled —
        FPS full addresses complete stored partials (That's
        Them/AnyWho street-name nodes) instead of duplicating
        them, and equivalent fulls reuse the existing node.
        """
        current = detail.get("current_address")
        if current:
            extra_props: Dict[str, Any] = dict(detail.get("property") or {})
            if current.get("county"):
                extra_props["county"] = current["county"]
            edge_props: Dict[str, Any] = {"is_current": True}
            if detail.get("current_since"):
                edge_props["valid_from"] = detail["current_since"]
            _outcome, loc = write_address_reconciled(
                self, individual, current, "LIVES_AT", SOURCE, tracker,
                edge_props=edge_props, extra_node_props=extra_props,
                record_url=record_url,
            )
            individual.current_address = loc

        for addr in detail.get("previous_addresses") or []:
            extra_props = {}
            if addr.get("county"):
                extra_props["county"] = addr["county"]
            edge_props = {}
            if addr.get("recorded"):
                edge_props["last_reported"] = addr["recorded"]
                edge_props["valid_until"] = addr["recorded"]
            _outcome, loc = write_address_reconciled(
                self, individual, addr, "LIVED_AT", SOURCE, tracker,
                edge_props=edge_props, extra_node_props=extra_props,
                record_url=record_url,
            )
