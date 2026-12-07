"""Flowsint enricher: CNAM caller-ID name lookup (T159).

Input: a Phone node. Resolves the caller-ID name registered for
the number (FreeCNAM dip, VeriRoute second opinion) through the
host API (/trigger-cnam) and writes ``cnam_name`` /
``cnam_source`` / ``cnam_kind`` onto the Phone node.

Corroboration discipline: when the CNAM name matches an
Individual already linked to the number (HAS_PHONE), the match
is recorded as phone-ownership corroboration (Document +
``cnam_corroborates`` prop; the stamp upgrades the Phone node
to corroborated as a second source). When CNAM names someone
else, it is recorded as a lead only — no node fan-out, no
person-person edge; prior-holder analysis belongs to the TPS
reverse-lookup tools. When no free source returns a name
(generic CITY ST or UNKNOWN), the job closes INCOMPLETE naming
the sources checked.

CNAM matching is token-based with 15-char truncation tolerance
(``cnam_tools.cnam_name_matches`` mirrored here for graph-side
use): surname must match exactly, first name by equality,
initial, or prefix. Surname-only never corroborates.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    host_api_post,
    provenance,
    set_node_prop,
    stamp,
)
from flowsint_enrichers.report_builder import normalize_graph

API_PATH = "/trigger-cnam"
SOURCE = "cnam"


def _digits(value: str) -> str:
    """Digits-only form of a phone number (last 10)."""
    return re.sub(r"\D", "", value or "")[-10:]


def _name_tokens(name: str) -> List[str]:
    """Lowercased alpha name tokens, generational suffixes dropped."""
    tokens = re.findall(r"[a-z]+", (name or "").lower())
    return [t for t in tokens if t not in {"jr", "sr", "ii", "iii", "iv", "md", "esq"}]


def cnam_name_matches(cnam_name: str, person_name: str) -> bool:
    """Token-based CNAM↔person match (surname + first/initial/prefix)."""
    c_tokens = _name_tokens(cnam_name)
    p_tokens = _name_tokens(person_name)
    if len(c_tokens) < 2 or len(p_tokens) < 2:
        return False
    p_first, p_last = p_tokens[0], p_tokens[-1]
    if p_last not in c_tokens:
        return False
    for token in (t for t in c_tokens if t != p_last):
        if token == p_first:
            return True
        if len(token) == 1 and p_first.startswith(token):
            return True
        if len(token) >= 3 and p_first.startswith(token):
            return True
        if len(p_first) >= 3 and token.startswith(p_first):
            return True
    return False


@flowsint_enricher
class PhoneToCnamEnricher(Enricher):
    """[CNAM] Caller-ID name registered for the number."""

    InputType = Phone
    OutputType = Phone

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
        return "phone_to_cnam"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep phone inputs with a number."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Phone) and item.number:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, str) and item.strip():
                cleaned.append(Phone(number=item.strip()))
        return cleaned

    def _adjacent_individuals(self, phone: Phone) -> List[str]:
        """Names of Individuals holding a HAS_PHONE edge to this number."""
        names: List[str] = []
        if not self._graph_service:
            return names
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[CNAM] graph read failed: {exc}"})
            return names
        by_id = {n["id"]: n for n in nodes}
        target = _digits(phone.number or "")
        for edge in edges:
            if edge["label"] != "HAS_PHONE":
                continue
            other = by_id.get(edge["target"])
            if not other or "phone" not in other["type"]:
                continue
            if _digits(str(other["props"].get("number") or "")) != target:
                continue
            source_node = by_id.get(edge["source"]) or {}
            if "individual" not in str(source_node.get("type") or ""):
                continue
            full_name = str((source_node.get("props") or {}).get("full_name") or "").strip()
            if full_name and full_name not in names:
                names.append(full_name)
        return names

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Resolve CNAM for each phone through the host API."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        for phone in data:
            status, result = host_api_post(
                API_PATH, {"phone": phone.number}, timeout=420
            )
            if status != 200:
                failures.append(
                    f"{phone.number}: host CNAM lookup failed (status {status})"
                )
                enriched.append(phone)
                continue
            checked_at = datetime.now(timezone.utc).isoformat()
            set_node_prop(phone, "cnam_checked_at", checked_at)
            set_node_prop(phone, "cnam_kind", result.get("cnam_kind"))
            if result.get("cnam_city"):
                set_node_prop(phone, "cnam_city", result["cnam_city"])
                set_node_prop(phone, "cnam_state", result.get("cnam_state"))
            if result.get("carrier") and not phone.carrier:
                phone.carrier = result["carrier"]

            cnam_name = result.get("cnam_name")
            verdict = "no_name"
            matched_name: Optional[str] = None
            if cnam_name:
                set_node_prop(phone, "cnam_name", cnam_name)
                set_node_prop(phone, "cnam_source", result.get("cnam_source"))
                adjacent = self._adjacent_individuals(phone)
                for candidate in adjacent:
                    if cnam_name_matches(cnam_name, candidate):
                        matched_name = candidate
                        break
                if matched_name:
                    verdict = "corroborates"
                    set_node_prop(phone, "cnam_corroborates", matched_name)
                    set_node_prop(phone, "cnam_lead", False)
                else:
                    verdict = "lead"
                    set_node_prop(phone, "cnam_lead", True)
            else:
                sources = ", ".join(result.get("sources_checked") or ["none"])
                detail = result.get("cnam_kind") or "empty"
                if result.get("cnam_city"):
                    detail = f"{result['cnam_city']} {result.get('cnam_state') or ''}".strip()
                failures.append(
                    f"{phone.number}: no CNAM name on record "
                    f"(sources checked: {sources}; result: {detail})"
                )
            self._extracted_data.append({
                "phone": phone, "result": result,
                "verdict": verdict, "matched_name": matched_name,
            })
            enriched.append(phone)
        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "CNAM lookup incomplete: " + "; ".join(failures),
                "sources_checked": ["freecnam", "veriroute"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the phone node plus a CNAM evidence Document."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            result = extraction["result"]
            verdict = extraction["verdict"]
            matched_name = extraction["matched_name"]
            self.create_node(stamp(phone, source=SOURCE))
            cnam_name = result.get("cnam_name")
            if verdict == "corroborates":
                summary = (
                    f"CNAM for {phone.number} is \"{cnam_name}\" "
                    f"(source: {result.get('cnam_source')}), matching "
                    f"{matched_name}, who holds this number in the graph. "
                    "Recorded as phone-ownership corroboration."
                )
            elif verdict == "lead":
                summary = (
                    f"CNAM for {phone.number} is \"{cnam_name}\" "
                    f"(source: {result.get('cnam_source')}), which does not "
                    "match any Individual linked to this number. Recorded "
                    "as a lead only — no fan-out; prior-holder analysis "
                    "belongs to the TPS reverse-lookup tools."
                )
            else:
                summary = (
                    f"No CNAM name on record for {phone.number}. "
                    f"Sources checked: {', '.join(result.get('sources_checked') or [])}. "
                    f"Result kind: {result.get('cnam_kind')}"
                    + (
                        f" ({result.get('cnam_city')} {result.get('cnam_state') or ''})"
                        if result.get("cnam_city") else ""
                    )
                    + "."
                )
            doc = Document(
                title=f"CNAM lookup: {phone.number}",
                description=(
                    summary + "\n\n" + json.dumps(result, indent=1, default=str)[:6000]
                ),
                doc_type="CNAM Lookup",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="cnam",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                phone, doc, "HAS_CNAM_RECORD", properties=provenance(SOURCE)
            )
        return results
