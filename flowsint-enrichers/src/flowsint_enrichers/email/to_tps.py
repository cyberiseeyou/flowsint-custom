"""Flowsint enricher: reverse TPS email lookup.

Input: an Email node. Output: the Individual the address belongs to.

Calls the host API bridge (/trigger-tps-email), which wraps tps.py.

Investigation-role rules: a reverse lookup discovers a person; it does
not make them an investigation subject. The discovered owner is marked
related_person with enrichment blocked. If they are the subject, entity
resolution unifies them with the subject node (subject role wins in
merges), or the investigator promotes them explicitly.

Holder discipline (temporal relevance): email addresses are shared
and recycled like phone numbers. When the graph already ties this
address to a known person (the owner) and TPS returns a *different*
person, that person is another holder: their full record is NOT
imported. They get a restricted node, a HAS_EMAIL edge, and a
temporal-relevance verdict (email associations carry no reported
dates in TPS, so the verdict rests on residence-period overlap and
direct evidence; see temporal_relevance.py). Only an overlapping
holder earns a POSSIBLE_CONNECTION edge for review. When TPS returns
the graph owner themself (verified same person), their record fans
out normally; with no graph owner, the result is a discovery
(identifiers and addresses only).
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Individual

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


@flowsint_enricher
class EmailToTpsEnricher(Enricher):
    """[TPS] Takes an email address and finds its owner on TruePeopleSearch."""

    InputType = Email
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
        return "email_to_tps"

    @classmethod
    def category(cls) -> str:
        return "Email"

    @classmethod
    def key(cls) -> str:
        return "email"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Email(email=item.strip()))
            elif isinstance(item, dict) and item.get("email"):
                cleaned.append(Email(**item))
            elif isinstance(item, Email):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[EMAIL_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, email: Email) -> Optional[Dict[str, Any]]:
        """Call the host API reverse email endpoint."""
        address = (email.email or "").strip()
        if not address:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse email lookup for {address}..."},
        )
        status, data = host_api_post(
            "/trigger-tps-email", {"email": address}, timeout=300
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

    def _graph_owners(self, email: Email) -> List[Dict[str, Any]]:
        """Graph Individuals already tied to this email address."""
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
        target = (email.email or "").strip().lower()

        def _matches(node: Dict[str, Any]) -> bool:
            props = node.get("props") or {}
            return str(props.get("email") or node.get("label") or "").strip().lower() == target

        return graph_identifier_owners(nodes, edges, "HAS_EMAIL", _matches)

    def _classify(
        self, email: Email, person_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Decide owner / holder / discovery handling for one result."""
        cand = tps_candidate_facts(person_data)
        owners = self._graph_owners(email)
        # Owner mode means TPS returned the subject-side owner:
        # when an authorized owner exists, only matching that owner
        # counts (a previously imported holder matching only
        # herself is still a holder).
        authorized_owners = [o for o in owners if o.get("authorized")]
        check_owners = authorized_owners or owners
        for owner in check_owners:
            verified, reasons = same_person(owner, cand)
            if verified:
                Logger.info(
                    self.sketch_id,
                    {
                        "message": f"[TPS] {email.email} result is graph "
                        f"owner {owner['name']} ({'; '.join(reasons)})"
                    },
                )
                return {"mode": "owner", "owner": owner, "candidate": cand}
        if not owners:
            return {"mode": "discovery", "owner": None, "candidate": cand}
        owner = merge_owner_facts(check_owners)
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
            tr.VERDICT_UNKNOWN,
            "email associations carry no reported dates",
            residence_verdict,
            residence_basis,
            direct_reasons=direct,
        )
        Logger.info(
            self.sketch_id,
            {
                "message": f"[TPS] {email.email} holder {cand.get('name')} "
                f"is not graph owner {owner['name']}: "
                f"{verdict['verdict']} ({verdict['basis']})"
            },
        )
        return {
            "mode": "holder",
            "owner": owner,
            "candidate": cand,
            "verdict": verdict,
            "direct_reasons": direct,
        }

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Enrich email addresses via reverse TPS lookup."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for email in data:
            if not (email.email or "").strip():
                continue
            outcome = self.__run_tps_on_host(email)
            if not outcome or not outcome.get("match_found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No match found for email {email.email}"},
                )
                continue
            person_data = outcome.get("person", {})
            if not person_data:
                continue
            individual = tps_person_to_individual(person_data)
            # Reverse-lookup discovery: related person, not a subject.
            mark_related(individual, ROLE_RELATED_PERSON)
            classification = self._classify(email, person_data)
            self._extracted_data.append(
                {
                    "email": email,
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
            email = extraction["email"]
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]
            classification = extraction["classification"]
            mode = classification["mode"]
            cand = classification["candidate"]

            self.create_node(stamp(individual, source=SOURCE))
            self.create_node(stamp(email, source=SOURCE))
            src_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            email_key = f"email:{(email.email or '').strip().lower()}"

            if mode == "holder":
                verdict = classification["verdict"]
                set_node_prop(individual, "holder_kind", "email_holder")
                set_node_prop(individual, "temporal_relevance", verdict["verdict"])
                set_node_prop(individual, "temporal_basis", verdict["basis"])
                self.create_node(stamp(individual, source=SOURCE))
                if tracker.should_create_relationship(src_key, email_key, "HAS_EMAIL"):
                    props = provenance(SOURCE)
                    props["holder_kind"] = "email_holder"
                    props["temporal_relevance"] = verdict["verdict"]
                    self.create_relationship(
                        individual, email, "HAS_EMAIL", properties=props
                    )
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
                        props["via_email"] = email.email
                        props["temporal_relevance"] = verdict["verdict"]
                        props["connection_basis"] = verdict["basis"]
                        self.create_relationship(
                            owner_obj,
                            individual,
                            "POSSIBLE_CONNECTION",
                            properties=props,
                        )
                continue

            if tracker.should_create_relationship(src_key, email_key, "HAS_EMAIL"):
                self.create_relationship(
                    individual, email, "HAS_EMAIL", properties=provenance(SOURCE)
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
