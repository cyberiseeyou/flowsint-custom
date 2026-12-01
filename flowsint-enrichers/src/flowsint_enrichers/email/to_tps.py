"""Flowsint enricher: reverse TPS email lookup.

Input: an Email node. Output: the Individual the address belongs to,
plus the full TPS fan-out (phones, emails, addresses,
relatives/associates).

Calls the host API bridge (/trigger-tps-email), which wraps tps.py.

Investigation-role rules: a reverse lookup discovers a person; it does
not make them an investigation subject. The discovered owner is marked
related_person with enrichment blocked. If they are the subject, entity
resolution unifies them with the subject node (subject role wins in
merges), or the investigator promotes them explicitly.
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Individual

from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    fan_out_tps_person,
    host_api_post,
    mark_related,
    person_key,
    provenance,
    stamp,
    tps_person_to_individual,
)
from flowsint_enrichers.registry import flowsint_enricher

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
            self._extracted_data.append(
                {"email": email, "individual": individual, "tps_data": person_data}
            )
            enriched.append(stamp(individual, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the owner Individual, link it to the input email, and fan out."""
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            email = extraction["email"]
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]

            self.create_node(stamp(individual, source=SOURCE))
            self.create_node(stamp(email, source=SOURCE))
            src_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            if tracker.should_create_relationship(
                src_key, f"email:{(email.email or '').strip().lower()}", "HAS_EMAIL"
            ):
                self.create_relationship(
                    individual, email, "HAS_EMAIL", properties=provenance(SOURCE)
                )
            fan_out_tps_person(self, individual, tps_data, tracker, source=SOURCE)

        return results
