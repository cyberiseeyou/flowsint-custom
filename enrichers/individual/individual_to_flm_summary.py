import json
import requests
from typing import Any, Dict, List, Optional, Union
from datetime import datetime

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

FASTFLOW_API_BASE = "http://host.docker.internal:52625/v1"

@flowsint_enricher
class IndividualToFLMSummaryEnricher(Enricher):
    """[FLM Summary] Analyzes all graph data connected to an individual using FastFlowLM to generate an intelligence report."""

    InputType = Individual
    OutputType = Document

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
                "name": "model",
                "type": "string",
                "description": "The FastFlowLM model to use (default: qwen3.5:4b)",
                "required": False,
                "default": "qwen3.5:9b"
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_flm_summary"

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
                    cleaned.append(Individual(first_name=parts[0], last_name=" ".join(parts[1:]), full_name=item))
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        return cleaned

    def __run_flm(self, individual: Individual, model: str) -> Optional[str]:
        # Gather graph data
        cypher = """
        MATCH (i:Individual {full_name: $full_name, sketch_id: $sketch_id})-[r]-(connected)
        WHERE connected.deleted_at IS NULL
        RETURN labels(connected) as type, properties(connected) as props, type(r) as rel
        """
        results = self._graph_service.query(cypher, {"full_name": individual.full_name, "sketch_id": self.sketch_id})
        
        if not results:
            Logger.info(self.sketch_id, {"message": f"[FLM] No connected data found in graph for {individual.full_name}."})
            return "No connected nodes found in the graph to analyze."
            
        data_text = f"Known entities connected to {individual.full_name}:\n\n"
        for row in results:
            # Safely unpack Neoj4 results which behave like dictionaries
            props = dict(row.get('props', {}))
            # Remove internal fields to save context
            for key in ['sketch_id', 'created_at', 'nodeLabel', 'id', 'deleted_at']:
                props.pop(key, None)
                
            labels = row.get('type', ['Unknown'])
            label = labels[0] if labels else "Unknown"
            
            data_text += f"- Type: {label} | Relationship: {row.get('rel')} | Properties: {json.dumps(props)}\n"
            
        Logger.info(self.sketch_id, {"message": f"[FLM] Found {len(results)} connected entities. Sending to LLM..."})
        
        prompt = (
            "You are an expert OSINT (Open Source Intelligence) analyst. "
            "Please analyze the following raw graph data connected to the subject. "
            "Write a comprehensive professional summary report synthesizing their timeline, connections, addresses, "
            "and key findings. Highlight any anomalies (e.g. court cases in counties where the subject has no known address). "
            "Format your response in clean, readable Markdown.\n\n"
            f"{data_text}"
        )
        
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You are an expert OSINT analyst."},
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.3
        }
        
        try:
            response = requests.post(
                f"{FASTFLOW_API_BASE}/chat/completions", 
                json=payload, 
                headers={"Authorization": "Bearer flm"}, 
                timeout=300
            )
            
            if response.status_code == 200:
                return response.json()["choices"][0]["message"]["content"]
            else:
                Logger.error(self.sketch_id, {"message": f"[FLM] API failed with {response.status_code}: {response.text}"})
                return None
        except Exception as e:
            Logger.error(self.sketch_id, {"message": f"[FLM] Connection error: {e}"})
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        documents: List[OutputType] = []
        self._extracted_data = []

        model_param = self.params.get("model", "qwen3.5:9b") if self.params else "qwen3.5:9b"

        for individual in data:
            if not individual.full_name:
                continue
                
            report_content = self.__run_flm(individual, model_param)
            
            if report_content:
                title = f"LLM Intelligence Report: {individual.full_name}"
                doc = Document(
                    title=title,
                    description=report_content,
                    doc_type="Markdown",
                    created_date=datetime.now().isoformat(),
                    author=model_param
                )
                documents.append(doc)
                self._extracted_data.append({
                    "individual": individual,
                    "doc": doc
                })
                
        return documents

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        for extraction in self._extracted_data:
            individual = extraction["individual"]
            doc = extraction["doc"]
            
            # The report is LLM analysis: inferred, never observed fact.
            self.create_node(stamp(individual))
            self.create_node(
                stamp(doc, source=f"flm:{doc.author}", classification=CLASS_INFERRED)
            )
            self.create_relationship(
                individual, doc, "HAS_REPORT",
                properties=provenance(f"flm:{doc.author}"),
            )
            
        return results
