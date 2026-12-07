"""Flowsint enricher: JudyRecords court cases (T175).

Input: an Individual (primary subject or family member). Searches
JudyRecords (700M+ US court cases, multi-state) by name with the
site's strict-then-lenient comma syntax; only the free first
page (10 results) is read, and coverage is reported honestly.

Name-only matches are leads. A case is graphed as a CourtCase
node linked INVOLVED_IN only when corroborated: its state
matches a subject state AND a party name agrees with the
subject, or the case text/party addresses mention a subject
street or city, or a co-party matches a known relative.
Uncorroborated cases are recorded in the coverage Document as
possible matches, never graphed as fact. Other parties on a
corroborated case become restricted Individuals linked
INVOLVED_IN to the case (attorneys excluded). Indiana cases
note that MyCase remains authoritative for Indiana detail —
Judy is the multi-state discovery layer, and legal names are
never set from Judy (court source of truth is MyCase/marriage
licenses per standing rule).

Calls the Kali-local OSINT host API (/trigger-judyrecords),
which drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import CourtCase, Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    graph_subject_facts,
    host_api_post,
    mark_related,
    name_parts_for,
    note_direct_fetch,
    provenance,
    record_url_from_result,
    reject_suspect_url,
    residence_city_state,
    search_city_state,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-judyrecords"
SOURCE = "judyrecords"
ROLE_CASE_PARTY = "case_party"


def _name_tokens(name: str) -> List[str]:
    """Lowercase alphanumeric name tokens."""
    return [t for t in re.split(r"[^a-z0-9]+", (name or "").lower()) if t]


def _party_matches_subject(party_name: str, subject_names: List[str]) -> bool:
    """First+last token agreement between a party and the subject.

    Court records carry legal names, so first-token and
    last-token agreement (middle names/initials ignored) is the
    right bar; surname-only never counts.
    """
    p_tokens = _name_tokens(party_name)
    if len(p_tokens) < 2:
        return False
    for subject_name in subject_names:
        s_tokens = _name_tokens(subject_name)
        if len(s_tokens) >= 2 and p_tokens[0] == s_tokens[0] and (
            p_tokens[-1] == s_tokens[-1]
        ):
            return True
    return False


def _corroborate_case(
    case: Dict[str, Any],
    subject_names: List[str],
    subject_states: List[str],
    subject_cities: List[str],
    subject_streets: List[str],
    relative_names: List[str],
) -> Tuple[bool, List[str]]:
    """Decide whether a Judy case may be graphed as the subject's.

    Returns (corroborated, reasons). Corroboration requires the
    subject to be a named party (name agreement) plus at least
    one of: case state in subject states, subject street/city
    in the case text or a party address, or a co-party matching
    a known relative.
    """
    parties = case.get("parties") or []
    subject_party = None
    for party in parties:
        if _party_matches_subject(party.get("name") or "", subject_names):
            subject_party = party
            break
    caption = case.get("caption") or ""
    if subject_party is None and caption:
        for side in re.split(r"\s+vs?\.?\s+", caption, flags=re.IGNORECASE):
            if _party_matches_subject(side, subject_names):
                subject_party = {"name": side.strip(), "role": "", "address": ""}
                break
    if subject_party is None:
        return False, ["subject is not a named party"]

    reasons = ["subject named as a party"]
    states = {s.upper() for s in subject_states if s}
    if case.get("state") and case["state"] in states:
        reasons.append(f"case state {case['state']} matches subject state")
        return True, reasons
    haystack_parts = [
        case.get("snippet") or "",
        caption,
        subject_party.get("address") or "",
    ]
    haystack_parts.extend(
        (p.get("address") or "") for p in parties
    )
    haystack = " ".join(haystack_parts).lower()
    for street in subject_streets:
        token = re.sub(r"[^a-z0-9 ]", "", (street or "").lower()).strip()
        if token and token in haystack:
            reasons.append(f"subject street '{street}' in case text")
            return True, reasons
    for city in subject_cities:
        if city and city.lower() in haystack:
            reasons.append(f"subject city '{city}' in case text")
            return True, reasons
    for party in parties:
        name = party.get("name") or ""
        if not name or _party_matches_subject(name, subject_names):
            continue
        for relative in relative_names:
            if _party_matches_subject(name, [relative]):
                reasons.append(f"co-party matches known relative {relative}")
                return True, reasons
    return False, reasons + ["no state/city/street/relative corroboration"]


@flowsint_enricher
class IndividualToJudyRecordsEnricher(Enricher):
    """[JudyRecords] Multi-state court-case discovery (first page)."""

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
        return "individual_to_judyrecords"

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
        """Search JudyRecords for each authorized individual."""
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
                "city": city,
                "state": state,
                "subject_facts": facts,
            }
            stored_url = direct_url_for(
                individual,
                enricher="individual_to_judyrecords", source=SOURCE,
            )
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=420)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[JudyRecords] failed for {first} {last}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            note_direct_fetch(self, result, source=SOURCE)
            facts = payload["subject_facts"]
            subject_names = [individual.full_name or parts["full"]]
            subject_names.extend(facts.get("aliases") or [])
            subject_states = list(facts.get("states") or [])
            if state and state not in subject_states:
                subject_states.append(state)
            subject_cities = list(facts.get("cities") or [])
            if city and city not in subject_cities:
                subject_cities.append(city)
            corroborated: List[Dict[str, Any]] = []
            possible: List[Dict[str, Any]] = []
            for case in result.get("cases") or []:
                ok, reasons = _corroborate_case(
                    case,
                    subject_names,
                    subject_states,
                    subject_cities,
                    list(facts.get("streets") or []),
                    list(facts.get("relative_names") or []),
                )
                case["corroborated"] = ok
                case["corroboration_reasons"] = reasons
                (corroborated if ok else possible).append(case)
            if result.get("direct_fetch") and not corroborated:
                # The stored case no longer corroborates as the
                # subject's: flag the URL suspect, graph nothing.
                self._job_outcome = reject_suspect_url(
                    self, individual,
                    str(result.get("direct_url") or ""),
                    SOURCE, "JudyRecords", None,
                )
                enriched.append(individual)
                continue
            for case in corroborated:
                attach_record_url(
                    individual, case.get("record_url"),
                    source=SOURCE, own_record=False,
                )
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[JudyRecords] {first} {last}: "
                    f"{len(result.get('cases') or [])} first-page cases "
                    f"of {result.get('total_results')} total, "
                    f"{len(corroborated)} corroborated"
                )},
            )
            self._extracted_data.append({
                "individual": individual,
                "corroborated": corroborated,
                "possible": possible,
                "total_results": result.get("total_results"),
                "pages": result.get("pages"),
                "query_used": result.get("query_used"),
                "search_url": result.get("search_url"),
                "record_url": record_url_from_result(result),
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Graph corroborated CourtCases; document coverage + leads."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            src_key = f"person:{(individual.full_name or '').lower()}:"
            subject_names = [individual.full_name or ""]

            for case in extraction["corroborated"]:
                case_number = case.get("case_number") or (
                    f"judy:{case.get('record_id')}"
                )
                party_names = [
                    p.get("name") for p in case.get("parties") or []
                    if p.get("name")
                ]
                status = case.get("disposition") or case.get("status") or ""
                case_obj = CourtCase(
                    case_number=case_number,
                    status=status,
                    court=case.get("court") or case.get("title") or "",
                    filing_date=case.get("filing_date") or "",
                    case_type=case.get("case_type") or "",
                    parties=party_names,
                    charges=list(case.get("charges") or []),
                    url=case.get("record_url"),
                )
                attach_record_url(
                    case_obj, case.get("record_url"),
                    enricher="individual_to_judyrecords", source=SOURCE,
                )
                attach_record_url(
                    individual, case.get("record_url"),
                    source=SOURCE, own_record=False,
                )
                evidence_bits = [case.get("caption") or ""]
                if case.get("snippet"):
                    evidence_bits.append(case["snippet"])
                for event in case.get("events") or []:
                    evidence_bits.append(
                        f"{event.get('date')}: {event.get('event')}"
                    )
                case_obj.evidence = "\n".join(
                    b for b in evidence_bits if b
                )[:6000]
                try:
                    case_obj.jurisdiction = case.get("state") or ""
                except Exception:
                    pass
                # Track J: record which surname form produced
                # this case (variant-search evidence trail).
                if case.get("searched_surname"):
                    case_obj.searched_surname = str(
                        case["searched_surname"]
                    )
                if case.get("variant_source"):
                    case_obj.variant_source = str(
                        case["variant_source"]
                    )
                case_key = f"case:{case_number}"
                if not tracker.node_seen(case_key):
                    tracker.mark_node(case_key)
                    self.create_node(stamp(
                        case_obj, source=SOURCE,
                        source_reported_at=case.get("filing_date"),
                    ))
                if tracker.should_create_relationship(
                    src_key, case_key, "INVOLVED_IN"
                ):
                    props = provenance(SOURCE)
                    props["corroboration"] = "; ".join(
                        case.get("corroboration_reasons") or []
                    )
                    self.create_relationship(
                        individual, case_obj, "INVOLVED_IN",
                        properties=props,
                    )

                for party in case.get("parties") or []:
                    name = party.get("name") or ""
                    role = (party.get("role") or "").lower()
                    if not name or "attorney" in role:
                        continue
                    if _party_matches_subject(name, subject_names):
                        continue
                    if _name_tokens(name) and _name_tokens(name)[0] in (
                        "state", "city", "county", "people",
                    ):
                        continue
                    person = Individual.from_string(name)
                    mark_related(person, ROLE_CASE_PARTY)
                    attach_record_url(
                        person, case.get("record_url"),
                        source=SOURCE, own_record=False,
                    )
                    p_key = f"person:{name.lower()}:"
                    if not tracker.node_seen(p_key):
                        tracker.mark_node(p_key)
                        self.create_node(stamp(person, source=SOURCE))
                    if tracker.should_create_relationship(
                        p_key, case_key, "INVOLVED_IN"
                    ):
                        self.create_relationship(
                            person, case_obj, "INVOLVED_IN",
                            properties=provenance(SOURCE),
                        )

            indiana_cases = [
                c for c in extraction["corroborated"] + extraction["possible"]
                if c.get("state") == "IN"
            ]
            doc = Document(
                title=f"JudyRecords search: {individual.full_name}",
                description=json.dumps({
                    "coverage": (
                        "Free first page only (10 results per page); "
                        f"query '{extraction.get('query_used')}' "
                        f"returned {extraction.get('total_results')} "
                        f"total results across "
                        f"{extraction.get('pages')} page(s). Deeper "
                        "pages are paid and were not fetched."
                    ),
                    "corroborated_cases": [
                        {
                            "case_number": c.get("case_number"),
                            "caption": c.get("caption"),
                            "court": c.get("court"),
                            "state": c.get("state"),
                            "case_type": c.get("case_type"),
                            "filing_date": c.get("filing_date"),
                            "charges": c.get("charges"),
                            "disposition": c.get("disposition"),
                            "record_url": c.get("record_url"),
                            "corroboration": c.get("corroboration_reasons"),
                        }
                        for c in extraction["corroborated"]
                    ],
                    "possible_matches": [
                        {
                            "case_number": c.get("case_number"),
                            "caption": c.get("caption"),
                            "court": c.get("court"),
                            "state": c.get("state"),
                            "case_type": c.get("case_type"),
                            "filing_date": c.get("filing_date"),
                            "record_url": c.get("record_url"),
                            "snippet": (c.get("snippet") or "")[:400],
                            "reasons": c.get("corroboration_reasons"),
                        }
                        for c in extraction["possible"]
                    ],
                    "indiana_note": (
                        "Indiana cases found; MyCase remains "
                        "authoritative for Indiana detail."
                        if indiana_cases else None
                    ),
                }, indent=1, default=str)[:8000],
                doc_type="Court Records Search",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="judyrecords",
                source_url=(
                    (extraction["corroborated"][0].get("record_url")
                     if extraction["corroborated"] else None)
                    or extraction.get("record_url")
                    or extraction.get("search_url")
                ),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
