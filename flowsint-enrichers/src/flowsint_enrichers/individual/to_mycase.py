"""Flowsint enricher: Indiana MyCase court-record search.

Input: an Individual (the investigation subject). Output: CourtCase
nodes for the subject's cases, linked INVOLVED_IN. Other case parties
become related-person Individual nodes (enrichment blocked); attorneys
become organization contacts. A dissolution/divorce case yields an
inferred MARRIED_TO edge to the other party (former-spouse inference,
marked classification=inferred — an inference, not an observed fact).

Calls the host API bridge (/trigger-mycase).
"""

import re
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import CourtCase, Individual

from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    ROLE_ORGANIZATION_CONTACT,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    host_api_post,
    mark_related,
    mark_subject,
    person_key,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "indiana_mycase"
_DISSOLUTION_HINTS = ("dissolution", "divorce", "marriage")


def _normalize_party_name(name: str) -> str:
    """Normalize a MyCase party name ("LAST, FIRST MIDDLE") to "First Last"."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if "," in name:
        last, _, rest = name.partition(",")
        name = f"{rest.strip()} {last.strip()}".strip()
    return name.title() if name.isupper() else name


def _same_person(a: str, b: str) -> bool:
    """Loose same-person check on normalized names (token-set equality)."""
    def tokens(s: str) -> set:
        return set(re.findall(r"[a-z]+", _normalize_party_name(s).lower()))

    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    # Same last token + same first initial, or identical token sets.
    return ta == tb or (sorted(ta)[-1] == sorted(tb)[-1] and len(ta & tb) >= 2)


@flowsint_enricher
class IndividualToMyCaseEnricher(Enricher):
    """[Indiana Courts] Takes an individual and searches Indiana courts (mycase.in.gov)."""

    InputType = Individual
    OutputType = CourtCase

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
        return [
            {
                "name": "location",
                "type": "string",
                "description": "Location (City, State) to refine the search. E.g., 'Indianapolis, IN'.",
                "required": False,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_mycase"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue

            if isinstance(item, str):
                parts = item.strip().split()
                if len(parts) >= 2:
                    cleaned.append(
                        Individual(
                            first_name=parts[0],
                            last_name=" ".join(parts[1:]),
                            full_name=item,
                        )
                    )
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(self.sketch_id, {"message": "[INDIVIDUAL_TO_MYCASE] The input type did not match."})
        return cleaned

    def __run_on_host(
        self, individual: Individual, location: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        city = ""
        state = ""
        if location:
            parts = [p.strip() for p in location.split(",")]
            if len(parts) >= 2:
                city = parts[0]
                state = parts[1]

        payload = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": city,
            "state": state,
        }
        if not payload["first"] or not payload["last"]:
            if individual.full_name:
                parts = individual.full_name.split(maxsplit=1)
                payload["first"] = parts[0]
                if len(parts) > 1:
                    payload["last"] = parts[1]

        Logger.info(
            self.sketch_id,
            {"message": f"[MyCase] Triggering MyCase API for {payload['first']} {payload['last']}..."},
        )
        status, data = host_api_post("/trigger-mycase", payload, timeout=300)
        if status == 200:
            if data.get("error"):
                Logger.error(self.sketch_id, {"message": f"[MyCase] API returned error: {data['error']}"})
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[MyCase] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        cases: List[OutputType] = []
        self._extracted_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue

            location_param = self.params.get("location") if self.params else None
            if not location_param:
                if individual.place_of_residence:
                    location_param = individual.place_of_residence
                elif individual.current_address and getattr(individual.current_address, "city", None) and getattr(individual.current_address, "state", None):
                    location_param = f"{individual.current_address.city}, {individual.current_address.state}"

            outcome = self.__run_on_host(individual, location_param)
            if not outcome or not outcome.get("processed"):
                Logger.info(self.sketch_id, {"message": f"[MyCase] No match found for {individual.full_name}"})
                continue

            mark_subject(individual)
            for case_data in outcome.get("processed", []):
                case_num = case_data.get("case_number")
                if not case_num:
                    continue
                case_obj = CourtCase(
                    case_number=case_num,
                    status=case_data.get("status") or "",
                    court=case_data.get("court") or "",
                    filing_date=case_data.get("filing_date") or "",
                    case_type=case_data.get("case_type") or "",
                    parties=case_data.get("parties") or [],
                    charges=case_data.get("charges") or [],
                    url=case_data.get("detail_url") or "",
                )
                # Full docket text goes in the evidence field so the
                # investigator can read the whole case from the node.
                docket_text = case_data.get("docket_text") or ""
                if docket_text:
                    case_obj.evidence = docket_text[:6000]
                stamp(
                    case_obj,
                    source=SOURCE,
                    source_reported_at=case_data.get("filing_date") or None,
                )
                cases.append(case_obj)
                self._extracted_data.append(
                    {
                        "individual": individual,
                        "case": case_obj,
                        "case_data": case_data,
                    }
                )

        return cases

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        prov = provenance(SOURCE)
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            case = extraction["case"]
            case_data = extraction["case_data"]

            seed_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            case_key = f"case:{case.case_number}"
            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(individual, source=SOURCE))
            if not tracker.node_seen(case_key):
                tracker.mark_node(case_key)
                self.create_node(case)
            if tracker.should_create_relationship(seed_key, case_key, "INVOLVED_IN"):
                self.create_relationship(
                    individual, case, "INVOLVED_IN", properties=prov
                )

            # Other parties become related people (attorneys are
            # organization contacts), each linked to the case.
            subject_name = individual.full_name or ""
            case_type_text = (
                f"{case_data.get('case_type') or ''} {case_data.get('subtype') or ''}"
            ).lower()
            is_dissolution = any(h in case_type_text for h in _DISSOLUTION_HINTS)
            for party in case_data.get("party_details") or []:
                raw_name = party.get("name") or ""
                if not raw_name or _same_person(raw_name, subject_name):
                    continue
                party_name = _normalize_party_name(raw_name)
                party_role = (party.get("role") or "").lower()
                role = (
                    ROLE_ORGANIZATION_CONTACT
                    if "attorney" in party_role or "counsel" in party_role
                    else ROLE_RELATED_PERSON
                )
                party_ind = Individual.from_string(party_name)
                mark_related(party_ind, role)
                pkey = person_key(party_name, None)
                if not tracker.node_seen(pkey):
                    tracker.mark_node(pkey)
                    self.create_node(stamp(party_ind, source=SOURCE))
                if tracker.should_create_relationship(pkey, case_key, "INVOLVED_IN"):
                    self.create_relationship(
                        party_ind, case, "INVOLVED_IN", properties=prov
                    )
                # A dissolution case between the subject and this party
                # implies a former marriage — an inference, labeled as one.
                if is_dissolution and role == ROLE_RELATED_PERSON:
                    inferred = dict(prov)
                    inferred["information_classification"] = CLASS_INFERRED
                    inferred["inference_basis"] = (
                        f"party to dissolution case {case.case_number}"
                    )
                    if tracker.should_create_relationship(
                        seed_key, pkey, "MARRIED_TO"
                    ):
                        self.create_relationship(
                            individual,
                            party_ind,
                            "MARRIED_TO",
                            properties=inferred,
                        )

        return results
