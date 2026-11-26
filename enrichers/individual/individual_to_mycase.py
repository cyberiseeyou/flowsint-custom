"""Flowsint enricher: Individual -> Indiana MyCase court records.

Calls the host API /trigger-mycase, which searches the Indiana MyCase
public case index for the Individual (name + optional DOB filter to
separate same-name people). Creates CourtCase nodes with the full
docket. MyCase does not bypass CAPTCHA; blocks surface as errors.
"""

import json
import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import CourtCase, Individual

from flowsint_enrichers.registry import flowsint_enricher

API_URL = "http://host.docker.internal:8000/trigger-mycase"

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
            Logger.error(self.sketch_id, {"message": "[INDIVIDUAL_TO_MYCASE] The input type did not match."})
        return cleaned

    def __run_on_host(self, individual: Individual, location: Optional[str] = None) -> Optional[Dict[str, Any]]:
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
            "state": state
        }
        
        if not payload["first"] or not payload["last"]:
            if individual.full_name:
                parts = individual.full_name.split(maxsplit=1)
                payload["first"] = parts[0]
                if len(parts) > 1:
                    payload["last"] = parts[1]
                    
        Logger.info(self.sketch_id, {"message": f"[MyCase] Triggering MyCase API for {payload['first']} {payload['last']}..."})
        
        try:
            response = requests.post(API_URL, json=payload, timeout=300)
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(self.sketch_id, {"message": f"[MyCase] API returned error: {data['error']}"})
                    return None
                return data
            else:
                Logger.error(self.sketch_id, {"message": f"[MyCase] API request failed with status {response.status_code}"})
                return None
        except Exception as e:
            Logger.error(self.sketch_id, {"message": f"[MyCase] Exception triggering API: {e}"})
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
                cases.append(case_obj)
                self._extracted_data.append({
                    "individual": individual,
                    "case": case_obj
                })
                    
        return cases

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        for extraction in self._extracted_data:
            individual = extraction["individual"]
            case = extraction["case"]
            
            self.create_node(individual)
            self.create_node(case)
            self.create_relationship(individual, case, "INVOLVED_IN")

        return results
