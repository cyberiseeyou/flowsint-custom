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
from flowsint_types import Document, Individual, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    birth_date_from_parts,
    merge_birth_date_into,
    direct_url_for,
    fan_out_family,
    graph_subject_facts,
    host_api_post,
    individual_from_name_string,
    known_identifiers,
    name_parts_for,
    mark_related,
    mark_subject,
    merge_partial_identifiers,
    normalize_individual_names,
    note_direct_fetch,
    note_host_failure,
    note_unverified,
    provenance,
    record_url_from_result,
    reconcile_partials,
    reconcile_partials_with_graph,
    reject_suspect_url,
    search_city_state,
    stamp,
    write_address_reconciled,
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
                cleaned.append(normalize_individual_names(item))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(normalize_individual_names(Individual(**item)))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(individual_from_name_string(item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search That's Them for each authorized individual."""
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
            # City AND state from seed anchors / known addresses:
            # a name-only search is how same-name strangers enter
            # the candidate pool (Mat's directive, Track I1).
            facts = graph_subject_facts(self, individual)
            city, state = search_city_state(individual, facts)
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
                "subject_facts": facts,
            }
            stored_url = direct_url_for(
                individual, enricher="individual_to_thatsthem", source=SOURCE
            )
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[That's Them] failed for {first} {last}: {result.get('error', status)}"},
                )
                note_host_failure(
                    self, "That's Them", f"{first} {last}",
                    status, result.get("error"),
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
                        SOURCE, "That's Them", result.get("verification"),
                    )
                Logger.info(
                    self.sketch_id,
                    {"message": unverified_message("That's Them", f"{first} {last}", result)},
                )
                if not (result.get("direct_fetch") and result.get("verification")):
                    note_unverified(
                        self, individual, "That's Them", SOURCE,
                        result.get("verification"),
                    )
                enriched.append(individual)
                continue
            mark_subject(individual)
            record_url = record_url_from_result(result)
            if record_url:
                attach_record_url(
                    individual, record_url,
                    enricher="individual_to_thatsthem", source=SOURCE,
                )
            if chosen.get("birth_year"):
                # Never fabricate January: a year-only source
                # stays year-precision; precision merge fills or
                # extends, never overwrites (2026-12-19).
                merge_birth_date_into(
                    individual,
                    birth_date_from_parts(
                        chosen.get("birth_year"),
                        chosen.get("birth_month"),
                        chosen.get("birth_day"),
                    ),
                    source=SOURCE,
                )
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
                "record_url": record_url,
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
            completions = completions + reconcile_partials_with_graph(
                self, individual, SOURCE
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
                attach_record_url(
                    phone_obj, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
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
                # Track I4: That's Them masks house numbers, so
                # these are partials. A partial matching a full
                # address already known for the subject becomes
                # evidence on it — never a second Location node.
                _outcome, loc = write_address_reconciled(
                    self, individual, addr, rel, SOURCE, tracker,
                    force_partial=True,
                    record_url=extraction.get("record_url"),
                )

            people = [
                {"name": name, "relationship": "family", "basis": "stated"}
                for name in chosen.get("family") or []
            ]
            fan_out_family(
                self, individual, people, SOURCE, tracker,
                record_url=extraction.get("record_url"),
            )

            for name in chosen.get("associates") or []:
                assoc = Individual.from_string(name)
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
                source_url=extraction.get("record_url") or extraction.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
