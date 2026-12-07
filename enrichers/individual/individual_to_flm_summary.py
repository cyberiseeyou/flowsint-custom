"""Retired FLM summary enricher (Track H3).

This enricher formerly generated a free-form LLM narrative report
from raw graph data. That separate narrative role is retired: the
single LLM dossier tool (``dossier_generation.generate_llm_dossier``,
UI "Build dossier" / chat ``build_dossier``) supersedes it with
deterministic cited facts and citation-validated analysis.

The class stays registered under its historical name so run-ledger
history and phasing references remain resolvable, but it performs
no collection and no LLM call: ``scan`` closes the job INCOMPLETE
with the retirement reason and points the investigator at the
dossier tool. It never creates a Document or a HAS_REPORT edge.
"""
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

RETIRED_REASON = (
    "individual_to_flm_summary is retired: its free-form LLM narrative "
    "role was superseded by the user-initiated LLM dossier tool "
    "(Build dossier / build_dossier), which writes citation-validated "
    "analysis over deterministic sketch facts. Run Build dossier for "
    "the subject instead."
)


@flowsint_enricher
class IndividualToFLMSummaryEnricher(Enricher):
    """[FLM Summary — retired] Superseded by the LLM dossier tool."""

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
                "description": (
                    "Deprecated and ignored: this enricher is retired "
                    "and no longer calls an LLM"
                ),
                "required": False,
                "default": "qwen3.5:9b",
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
        """Keep only authorized subjects (gate unchanged by retirement)."""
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
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Close INCOMPLETE with the retirement reason; collect nothing."""
        self._extracted_data = []
        names = ", ".join(
            str(item.full_name) for item in data if getattr(item, "full_name", None)
        )
        Logger.info(
            self.sketch_id,
            {"message": f"[FLM Summary retired] {RETIRED_REASON} Subjects: {names}"},
        )
        self._job_outcome = {
            "status": "incomplete",
            "reason": RETIRED_REASON,
            "sources_checked": [],
            "sources_unchecked": [],
            "suggested_prerequisites": [],
        }
        return []

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """No-op: the retired enricher writes nothing to the graph."""
        return results
