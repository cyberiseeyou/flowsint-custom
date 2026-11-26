"""Flowsint enricher: Individual -> Indiana marriage licenses (MLPL).

Calls the host API /trigger-imll, which searches the Indiana Marriage
License Public Lookup for the Individual. Creates License nodes and
MARRIED_TO edges to the spouse (name matching is done server-side;
the API returns the spouse directly). The source only gives the
officiant's title, not a name.
"""

import json
import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import License, Individual

from flowsint_enrichers.registry import flowsint_enricher

API_URL = "http://host.docker.internal:8000/trigger-imll"


def _normalize_name(name: str) -> str:
    """Normalize a person name for comparison.

    The MLPL source returns names as "LAST, FIRST M." while Flowsint
    individuals carry "First M. Last". This folds both to the same
    lowercase "first last" form so the subject can be told apart from
    the spouse. Returns "" for an empty name.
    """
    name = (name or "").strip().lower()
    if not name:
        return ""
    if "," in name:
        last, _, rest = name.partition(",")
        rest = rest.strip()
        parts = rest.split()
        first = parts[0] if parts else ""
        middle = parts[1] if len(parts) > 1 else ""
        out = " ".join(p for p in (first, middle, last.strip()) if p)
        return out
    return " ".join(name.replace(".", "").split())


@flowsint_enricher
class IndividualToIMLLEnricher(Enricher):
    """[Indiana Marriage] Takes an individual and searches Indiana Marriage Licenses."""

    InputType = Individual
    OutputType = License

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
        return "individual_to_imll"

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
            if isinstance(item, str):
                parts = item.strip().split()
                if len(parts) >= 2:
                    firstname = parts[0]
                    lastname = " ".join(parts[1:])
                    cleaned.append(
                        Individual(
                            first_name=firstname, last_name=lastname, full_name=item
                        )
                    )
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(self.sketch_id, {"message": "[INDIVIDUAL_TO_IMLL] The input type did not match."})
        return cleaned

    def __run_on_host(self, individual: Individual) -> Optional[Dict[str, Any]]:
        payload = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": "",
            "state": ""
        }
        
        if not payload["first"] or not payload["last"]:
            if individual.full_name:
                parts = individual.full_name.split(maxsplit=1)
                payload["first"] = parts[0]
                if len(parts) > 1:
                    payload["last"] = parts[1]
                    
        Logger.info(self.sketch_id, {"message": f"[IMLL] Triggering IMLL API for {payload['first']} {payload['last']}..."})
        
        try:
            response = requests.post(API_URL, json=payload, timeout=300)
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(self.sketch_id, {"message": f"[IMLL] API returned error: {data['error']}"})
                    return None
                return data
            else:
                Logger.error(self.sketch_id, {"message": f"[IMLL] API request failed with status {response.status_code}"})
                return None
        except Exception as e:
            Logger.error(self.sketch_id, {"message": f"[IMLL] Exception triggering API: {e}"})
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        licenses: List[OutputType] = []
        self._extracted_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue
                
            outcome = self.__run_on_host(individual)
            
            if not outcome or not outcome.get("records"):
                Logger.info(self.sketch_id, {"message": f"[IMLL] No match found for {individual.full_name}"})
                continue
                
            for record in outcome.get("records", []):
                license_num = record.get("license_number") or record.get("license_id")
                if license_num:
                    issued = record.get("marriage_date")
                    county = record.get("issuing_county")

                    license_obj = License(
                        license_number=license_num,
                        license_type="Marriage",
                        issued_date=issued,
                        state_or_county=county,
                        applicant_1=record.get("applicant_1") or None,
                        applicant_2=record.get("applicant_2") or None,
                        officiant=record.get("officiant") or None,
                    )
                    licenses.append(license_obj)

                    self._extracted_data.append({
                        "individual": individual,
                        "license": license_obj,
                        "record": record
                    })

        return licenses

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        for extraction in self._extracted_data:
            individual = extraction["individual"]
            license_obj = extraction["license"]
            record = extraction["record"]

            self.create_node(individual)
            self.create_node(license_obj)
            self.create_relationship(individual, license_obj, "HOLDS_LICENSE")

            # The other applicant (the spouse). The host API computes this
            # with mlpl.record_spouse, which understands the "LAST, FIRST"
            # name format the source returns. Fall back to a normalized
            # comparison: the old naive compare ("conder, mathew l." !=
            # "mathew conder") mis-identified the subject as the spouse and
            # created a MARRIED_TO edge to himself.
            other_applicant = record.get("spouse") or None
            if not other_applicant:
                app1 = record.get("applicant_1") or ""
                app2 = record.get("applicant_2") or ""
                subj = _normalize_name(individual.full_name or "")
                if app1 and _normalize_name(app1) != subj:
                    other_applicant = app1
                elif app2 and _normalize_name(app2) != subj:
                    other_applicant = app2

            if other_applicant:
                other_ind = Individual.from_string(other_applicant)
                self.create_node(other_ind)
                self.create_relationship(other_ind, license_obj, "HOLDS_LICENSE")
                self.create_relationship(individual, other_ind, "MARRIED_TO")

        return results
