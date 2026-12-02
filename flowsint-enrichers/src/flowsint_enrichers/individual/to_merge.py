"""Flowsint enricher: entity resolution — merge duplicate Individuals.

Input: an Individual node. Output: the canonical Individual node(s)
after resolving duplicates in the sketch.

Calls the host API bridge (/trigger-merge), which runs the
entity-resolution pipeline (entity_resolution.py). Policy (tightened
2026-12-01 after external review): auto-merge ONLY same full name +
same birth month/year + an independent corroborating identifier
(shared phone/email/address), and never when either side is a
non-subject related person. Everything else becomes a structured
merge proposal (matching/conflicting identifiers, confidence,
explanation) flagged for investigator approval. Conflicting birth
month/year means distinct people. Duplicates are NEVER deleted —
they are annotated merged_into and linked to the canonical node with
a MERGED_INTO edge. Merge application is staged: a partial failure
is reported as partial_failure with the failed operations listed,
never as success.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual

from flowsint_enrichers.osint_common import host_api_post
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher


def _norm_name(name: str) -> str:
    """Normalize a name for matching (lowercase, strip punctuation)."""
    if not name:
        return ""
    name = name.lower()
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    tokens = [t for t in re.split(r"\s+", name) if t not in ("jr", "sr", "ii", "iii", "iv")]
    name = " ".join(tokens)
    return re.sub(r"[^\w\s'\-]", " ", name).strip()


def _node_props(node: Any) -> Dict[str, Any]:
    """Extract flat properties from a GraphNode object."""
    raw = getattr(node, "nodeProperties", None) or {}
    props: Dict[str, Any] = {}
    if isinstance(raw, dict):
        for key, val in raw.items():
            short = key.split(".", 1)[-1] if "." in key else key
            props[short] = val
    props["element_id"] = getattr(node, "id", "") or ""
    return props


@flowsint_enricher
class IndividualToMergeEnricher(Enricher):
    """[Merge] Resolve duplicate Individual nodes in the sketch."""

    InputType = Individual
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
        return "individual_to_merge"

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
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Merge] The input type did not match."},
            )
        return cleaned

    def _find_anchor_id(self, ind: Individual) -> Optional[str]:
        """Find the input Individual's graph element id.

        Matches the sketch graph's Individual nodes by normalized full
        name plus any identifying property (birth_date, age, phone,
        email, residence). Returns None when no unique match exists —
        the host API then resolves all Individual pairs in the sketch.
        """
        if not self._graph_service:
            return None
        try:
            graph = self._graph_service.get_sketch_graph()
        except Exception:
            return None
        target_name = _norm_name(
            ind.full_name or f"{ind.first_name or ''} {ind.last_name or ''}"
        )
        target_birth = (ind.birth_date or "").strip()
        target_age = ind.age
        candidates = []
        for node in graph.nodes:
            ntype = (getattr(node, "nodeType", "") or "").lower()
            if "individual" not in ntype:
                continue
            props = _node_props(node)
            if props.get("merged_into") or props.get("status") == "merged":
                continue
            name = _norm_name(props.get("full_name") or "")
            if not name or name != target_name:
                continue
            score = 0
            if target_birth and props.get("birth_date") == target_birth:
                score += 3
            if target_age is not None and props.get("age") == target_age:
                score += 2
            if props.get("place_of_residence") and ind.place_of_residence:
                if str(props["place_of_residence"]).lower() in str(ind.place_of_residence).lower():
                    score += 1
            candidates.append((score, props["element_id"]))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        # Unique best match, or a clear winner over the rest.
        if len(candidates) == 1 or candidates[0][0] > candidates[1][0]:
            return candidates[0][1]
        return None

    def _run_on_host(
        self, sketch_id: str, node_id: Optional[str]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Call the host API merge endpoint for this sketch.

        Returns:
            (outcome, error): the resolution outcome on success,
            or (None, error text) when the host could not run —
            the caller must surface that as an incomplete job,
            never a silent success.
        """
        Logger.info(
            self.sketch_id,
            {"message": f"[Merge] Resolving duplicates in sketch {sketch_id}..."},
        )
        status, data = host_api_post(
            "/trigger-merge",
            {"sketch_id": sketch_id, "node_id": node_id, "use_llm": True},
            timeout=600,
        )
        if status == 200:
            if data.get("status") == "error":
                error = str(data.get("error") or "host merge error")
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Merge] API returned error: {error}"},
                )
                return None, error
            return data, None
        error = f"host API status {status}: {data.get('error', '')}"
        Logger.error(
            self.sketch_id,
            {"message": f"[Merge] API request failed: {error}"},
        )
        return None, error

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Resolve duplicates for the input Individual(s)."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        errors: List[str] = []

        seen_anchors: set = set()
        for ind in data:
            anchor_id = self._find_anchor_id(ind)
            if anchor_id and anchor_id in seen_anchors:
                continue
            if anchor_id:
                seen_anchors.add(anchor_id)
            outcome, error = self._run_on_host(self.sketch_id, anchor_id)
            if error:
                errors.append(error)
                continue
            if not outcome:
                continue
            self._extracted_data.append(outcome)
            # Return the canonical Individuals so the framework records
            # the merge result.
            for m in outcome.get("merges", []):
                props = m.get("merged_props") or {}
                name = props.get("full_name") or ind.full_name or ""
                enriched.append(Individual(
                    full_name=name,
                    first_name=props.get("first_name") or ind.first_name,
                    middle_name=props.get("middle_name") or ind.middle_name,
                    last_name=props.get("last_name") or ind.last_name,
                    birth_date=props.get("birth_date") or ind.birth_date,
                    age=props.get("age") if props.get("age") is not None else ind.age,
                    aliases=props.get("aliases"),
                    collected_at=datetime.now(timezone.utc).isoformat(),
                ))

        if errors:
            # A failed host run means duplicates were NOT checked;
            # report incomplete instead of a silent success.
            self._job_outcome = {
                "status": "incomplete",
                "reason": (
                    "merge resolution did not run: "
                    + "; ".join(errors)
                ),
                "suggested_prerequisites": [],
                "sources_checked": [],
                "sources_unchecked": ["entity_resolution"],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Log the merge outcome (the host API already wrote the graph)."""
        for outcome in getattr(self, "_extracted_data", []):
            merges = outcome.get("merges", [])
            flagged = outcome.get("flagged", [])
            partial = outcome.get("partial_failures", [])
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Merge] {len(merges)} merge(s), "
                    f"{len(flagged)} proposal(s) flagged for review, "
                    f"{len(partial)} partial failure(s), "
                    f"{outcome.get('reviewed', 0)} pair(s) reviewed."
                )},
            )
            for m in merges:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Merge] {m.get('duplicate_id')} merged into "
                        f"{m.get('canonical_id')} "
                        f"({m.get('verdict')}, conf {m.get('confidence')})."
                    )},
                )
            for p in partial:
                Logger.error(
                    self.sketch_id,
                    {"message": (
                        f"[Merge] PARTIAL FAILURE merging "
                        f"{p.get('duplicate_id')} into {p.get('canonical_id')}: "
                        f"failed ops {p.get('failed_operations')}. "
                        "Re-run the merge to complete the remaining operations."
                    )},
                )
        return results
