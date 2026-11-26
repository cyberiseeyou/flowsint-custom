"""Flowsint enricher: LLM document summary for a CourtCase.

Input: a CourtCase node. Output: a Document node holding an LLM-written
summary of the case documents (filings, orders, exhibits).

Downloads and extracts the case event documents via the Kali-local
OSINT host API (http://host.docker.internal:8000/trigger-mycase-docs),
then summarizes them with FLM on Kali (http://host.docker.internal:52625/v1).
"""

import requests
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import CourtCase, Document

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

HOST_API_URL = "http://host.docker.internal:8000/trigger-mycase-docs"
FLM_API_URL = "http://host.docker.internal:52625/v1/chat/completions"
FLM_MODEL = "qwen3.5:4b"

SYSTEM_PROMPT = (
    "You are an expert legal analyst. Summarize the court case documents below "
    "into a concise, factual investigator brief: what each document is, the key "
    "facts and dates it establishes, and any outcome or order it records. "
    "Do not invent facts not present in the documents. Format in clean Markdown."
)


@flowsint_enricher
class CourtCaseToFlmDocsEnricher(Enricher):
    """[FLM] Summarizes a court case documents with the local LLM."""

    InputType = CourtCase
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
        return []

    @classmethod
    def name(cls) -> str:
        return "courtcase_to_flm_docs"

    @classmethod
    def category(cls) -> str:
        return "CourtCase"

    @classmethod
    def key(cls) -> str:
        return "case_number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(CourtCase(case_number=item.strip()))
            elif isinstance(item, dict) and item.get("case_number"):
                cleaned.append(CourtCase(**item))
            elif isinstance(item, CourtCase):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[COURTCASE_TO_FLM_DOCS] The input type did not match."},
            )
        return cleaned

    def __fetch_docs(self, case_number: str) -> Optional[Dict[str, Any]]:
        try:
            response = requests.post(
                HOST_API_URL, json={"case_number": case_number}, timeout=300
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[FLM-DOCS] Host API error: {data['error']}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[FLM-DOCS] Host API status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[FLM-DOCS] Host API exception: {exc}"}
            )
            return None

    def __summarize(self, docs_text: str) -> Optional[str]:
        if not docs_text.strip():
            return None
        payload = {
            "model": FLM_MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": docs_text[:12000]},
            ],
            "temperature": 0.0,
        }
        try:
            response = requests.post(FLM_API_URL, json=payload, timeout=300)
            if response.status_code == 200:
                return response.json()["choices"][0]["message"]["content"]
            Logger.error(
                self.sketch_id,
                {"message": f"[FLM-DOCS] FLM failed with {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[FLM-DOCS] FLM exception: {exc}"}
            )
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Summarize each case docket with the local LLM."""
        documents: List[OutputType] = []
        self._extracted_data = []

        for case in data:
            case_number = (case.case_number or "").strip()
            if not case_number:
                continue
            fetched = self.__fetch_docs(case_number)
            docs = (fetched or {}).get("documents", []) or []
            texts = []
            for doc_rec in docs:
                text = (doc_rec.get("extracted_text") or "").strip()
                if text and doc_rec.get("status") == "ok":
                    name = doc_rec.get("name") or doc_rec.get("filename") or "document"
                    texts.append(f"--- {name} ---\n{text[:6000]}")
            docs_text = "\n\n".join(texts)
            if not docs_text.strip():
                Logger.info(
                    self.sketch_id,
                    {"message": f"[FLM-DOCS] No document text for {case_number}"},
                )
                continue
            summary = self.__summarize(docs_text)
            if not summary:
                continue
            doc = Document(
                title=f"LLM Document Summary: {case_number}",
                description=summary,
                doc_type="Markdown",
                created_date=datetime.now().isoformat(),
                author=FLM_MODEL,
            )
            documents.append(doc)
            self._extracted_data.append({"case": case, "doc": doc})

        return documents

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Link each summary Document to its CourtCase."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            case = extraction["case"]
            doc = extraction["doc"]
            self.create_node(stamp(case))
            self.create_node(stamp(doc))
            self.create_relationship(case, doc, "HAS_SUMMARY")
        return results
