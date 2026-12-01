"""Flowsint enricher: reverse TPS phone lookup.

Input: a Phone node. Output: the Individual the number belongs to.

Calls the host API bridge (/trigger-tps-phone), which wraps tps.py.

Investigation-role rules: a reverse lookup discovers a person; it does
not make them an investigation subject. The discovered owner is marked
related_person with enrichment blocked. If they are the subject, entity
resolution unifies them with the subject node (subject role wins in
merges), or the investigator promotes them explicitly.

Holder discipline (temporal relevance): phone numbers are reassigned.
When the graph already ties this number to a known person (the owner)
and TPS returns a *different* person, that person is another holder of
the number -- not a new subject. Their full record is NOT imported.
Instead the holder gets a restricted node, a HAS_PHONE edge carrying
the reported tenure dates, and a temporal-relevance verdict comparing
when each person held the number and where each lived (see
temporal_relevance.py). Only a temporally overlapping holder earns a
POSSIBLE_CONNECTION edge for investigator review; a non-overlapping
holder is annotated as number reuse. When TPS returns the graph owner
themself (verified same person), their record fans out normally. When
the graph has no owner for the number, the result is a discovery:
identifiers and addresses import, relatives/associates do not.
"""

import re
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Phone

from flowsint_enrichers import temporal_relevance as tr
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    fan_out_tps_person,
    graph_identifier_owners,
    host_api_post,
    mark_related,
    merge_owner_facts,
    person_key,
    provenance,
    same_person,
    set_node_prop,
    stamp,
    tps_candidate_facts,
    tps_person_to_individual,
)
from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.report_builder import normalize_graph

SOURCE = "truepeoplesearch"


def _digits10(value: Any) -> str:
    """Last-10-digits form of a phone value."""
    return re.sub(r"\D", "", str(value or ""))[-10:]


@flowsint_enricher
class PhoneToTpsEnricher(Enricher):
    """[TPS] Takes a phone number and finds its owner on TruePeopleSearch."""

    InputType = Phone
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
        return "phone_to_tps"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Phone(number=item.strip()))
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, Phone):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[PHONE_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, phone: Phone) -> Optional[Dict[str, Any]]:
        """Call the host API reverse phone endpoint."""
        number = (phone.number or "").strip()
        if not number:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse phone lookup for {number}..."},
        )
        status, data = host_api_post(
            "/trigger-tps-phone", {"phone": number}, timeout=300
        )
        if status == 200:
            if data.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[TPS] API returned error: {data['error']}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[TPS] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    def _graph_owners(self, phone: Phone) -> List[Dict[str, Any]]:
        """Graph Individuals already tied to this phone number."""
        if not self._graph_service:
            return []
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(
                self.sketch_id,
                {"message": f"[TPS] graph read failed: {exc}"},
            )
            return []
        target = _digits10(phone.number)

        def _matches(node: Dict[str, Any]) -> bool:
            props = node.get("props") or {}
            return _digits10(props.get("number") or node.get("label")) == target

        return graph_identifier_owners(nodes, edges, "HAS_PHONE", _matches)

    def _classify(
        self,
        phone: Phone,
        outcome: Dict[str, Any],
        person_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Decide owner / holder / discovery handling for one result.

        Returns a dict with ``mode`` ("owner" | "holder" |
        "discovery"), the matched ``owner`` facts when relevant, and
        for holders the temporal ``verdict`` and ``holder_kind``.
        """
        cand = tps_candidate_facts(person_data)
        owners = self._graph_owners(phone)
        digits = _digits10(phone.number)
        # The candidate may already be a graph owner of this number
        # (a holder imported earlier). Owner mode means "TPS
        # returned the subject-side owner": when an authorized
        # owner exists, only matching THAT owner counts; matching
        # only herself makes her another holder, not the owner.
        authorized_owners = [o for o in owners if o.get("authorized")]
        check_owners = authorized_owners or owners
        for owner in check_owners:
            verified, reasons = same_person(
                owner, cand, exclude_phone_digits=digits
            )
            if verified:
                Logger.info(
                    self.sketch_id,
                    {
                        "message": f"[TPS] {phone.number} result is graph "
                        f"owner {owner['name']} ({'; '.join(reasons)})"
                    },
                )
                return {"mode": "owner", "owner": owner, "candidate": cand}
        if not owners:
            return {"mode": "discovery", "owner": None, "candidate": cand}
        # A different holder of a number the graph already owns.
        # Duplicate subject nodes are unioned so the verdict uses
        # every temporal fact the graph holds for the owner.
        owner = merge_owner_facts(check_owners)
        candidates = outcome.get("candidates") or []
        holder_current = bool(candidates) and (
            str(candidates[0].get("name") or "").strip().lower()
            == str(cand.get("name") or "").strip().lower()
        )
        holder_kind = "current" if holder_current else "prior_or_associated"
        phone_verdict, phone_basis = tr.phone_tenure_verdict(
            owner.get("identifier_last_reported"),
            cand.get("phones", {}).get(digits),
            holder_current=holder_current,
        )
        residence_verdict, residence_basis = tr.residence_overlap_verdict(
            owner.get("residence_periods") or [],
            cand.get("residence_periods") or [],
        )
        direct: List[str] = []
        cand_name = str(cand.get("name") or "").strip().lower()
        if cand_name and cand_name in (owner.get("relatives") or set()):
            direct.append("holder already in subject graph as relative/associate")
        owner_name = str(owner.get("name") or "").strip().lower()
        if owner_name and owner_name in (cand.get("relatives") or set()):
            direct.append("subject named in holder's relatives/associates")
        verdict = tr.holder_verdict(
            phone_verdict, phone_basis, residence_verdict, residence_basis,
            direct_reasons=direct,
        )
        Logger.info(
            self.sketch_id,
            {
                "message": f"[TPS] {phone.number} holder {cand.get('name')} "
                f"is not graph owner {owner['name']}: "
                f"{verdict['verdict']} ({verdict['basis']})"
            },
        )
        return {
            "mode": "holder",
            "owner": owner,
            "candidate": cand,
            "holder_kind": holder_kind,
            "verdict": verdict,
            "direct_reasons": direct,
        }

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Enrich phone numbers via reverse TPS lookup."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for phone in data:
            if not (phone.number or "").strip():
                continue
            outcome = self.__run_tps_on_host(phone)
            if not outcome or not outcome.get("match_found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No match found for phone {phone.number}"},
                )
                continue
            person_data = outcome.get("person", {})
            if not person_data:
                continue
            individual = tps_person_to_individual(person_data)
            # Reverse-lookup discovery: related person, not a subject.
            mark_related(individual, ROLE_RELATED_PERSON)
            classification = self._classify(phone, outcome, person_data)
            self._extracted_data.append(
                {
                    "phone": phone,
                    "individual": individual,
                    "tps_data": person_data,
                    "classification": classification,
                }
            )
            enriched.append(stamp(individual, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the owner/holder Individual and apply holder discipline."""
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]
            classification = extraction["classification"]
            mode = classification["mode"]
            cand = classification["candidate"]
            digits = _digits10(phone.number)
            holder_last_reported = cand.get("phones", {}).get(digits)

            if mode == "holder":
                verdict = classification["verdict"]
                set_node_prop(individual, "holder_kind", classification["holder_kind"])
                set_node_prop(individual, "temporal_relevance", verdict["verdict"])
                set_node_prop(individual, "temporal_basis", verdict["basis"])
                self.create_node(stamp(individual, source=SOURCE))
                self.create_node(stamp(phone, source=SOURCE))
                src_key = person_key(
                    individual.full_name or "", getattr(individual, "age", None)
                )
                if tracker.should_create_relationship(
                    src_key, f"phone:{phone.number}", "HAS_PHONE"
                ):
                    props = provenance(SOURCE)
                    props["holder_kind"] = classification["holder_kind"]
                    props["temporal_relevance"] = verdict["verdict"]
                    if holder_last_reported:
                        normalized = tr.format_month_index(
                            tr.parse_month(holder_last_reported)
                        )
                        props["last_reported"] = normalized or str(
                            holder_last_reported
                        )
                    self.create_relationship(
                        individual, phone, "HAS_PHONE", properties=props
                    )
                # A possible connection is earned by temporal overlap
                # or direct evidence -- never by number reuse alone.
                owner = classification["owner"]
                shared_place = bool(
                    set(owner.get("cities") or set())
                    & set(cand.get("cities") or set())
                )
                if verdict["verdict"] != tr.VERDICT_NO_OVERLAP and (
                    verdict["verdict"] == tr.VERDICT_OVERLAP
                    or shared_place
                    or classification.get("direct_reasons")
                ):
                    owner_obj = Individual.from_string(owner["name"])
                    owner_key = person_key(owner["name"], owner.get("age"))
                    if tracker.should_create_relationship(
                        owner_key, src_key, "POSSIBLE_CONNECTION"
                    ):
                        props = provenance(SOURCE)
                        props["information_classification"] = CLASS_INFERRED
                        props["needs_review"] = True
                        props["via_phone"] = phone.number
                        props["temporal_relevance"] = verdict["verdict"]
                        props["connection_basis"] = verdict["basis"]
                        self.create_relationship(
                            owner_obj,
                            individual,
                            "POSSIBLE_CONNECTION",
                            properties=props,
                        )
                continue

            # Owner (verified same person) or discovery (no graph owner).
            self.create_node(stamp(individual, source=SOURCE))
            self.create_node(stamp(phone, source=SOURCE))
            src_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            if tracker.should_create_relationship(
                src_key, f"phone:{phone.number}", "HAS_PHONE"
            ):
                props = provenance(SOURCE)
                if holder_last_reported:
                    normalized = tr.format_month_index(
                        tr.parse_month(holder_last_reported)
                    )
                    props["last_reported"] = normalized or str(
                        holder_last_reported
                    )
                self.create_relationship(
                    individual, phone, "HAS_PHONE", properties=props
                )
            if mode == "owner":
                authorized = bool(classification["owner"].get("authorized"))
                fan_out_tps_person(
                    self,
                    individual,
                    tps_data,
                    tracker,
                    source=SOURCE,
                    fan_out_level="full" if authorized else "discovery",
                    subject_authorized=authorized,
                )
            else:
                fan_out_tps_person(
                    self,
                    individual,
                    tps_data,
                    tracker,
                    source=SOURCE,
                    fan_out_level="discovery",
                    subject_authorized=False,
                )

        return results
