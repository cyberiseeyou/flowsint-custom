"""Flowsint enricher: co-residence family-role inference (T27).

Input: an Individual (primary subject or family member). Reads
the sketch graph for other Individuals sharing a Location with
the subject (LIVES_AT/LIVED_AT, validity ranges considered) and
infers a possible family role from age gap and surname evidence:

- age gap >= 16 years -> possible parent / possible child
- similar age + shared surname -> possible sibling
- similar age + different surname -> possible spouse/partner

Every inference is written as an inferred, needs_review
RELATED_TO edge with its evidence cited, plus a Document listing
inferences and skipped pairs. Pairs already carrying a stated
relationship are never overwritten. Labels stay "possible" —
co-residence suggests, it does not prove.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import find_anchor, normalize_graph

SOURCE = "co-residence"


def _age_of(props: Dict[str, Any]) -> Optional[int]:
    """Age from node props (age, else birth_date year)."""
    age = props.get("age")
    if age is not None:
        try:
            return int(age)
        except (TypeError, ValueError):
            pass
    birth = str(props.get("birth_date") or "")
    m = re.match(r"^(\d{4})", birth)
    if m:
        return datetime.now(timezone.utc).year - int(m.group(1))
    return None


def _surname(props: Dict[str, Any]) -> str:
    """Last name token from full_name (maiden name wins when present)."""
    maiden = str(props.get("maiden_name") or "").strip()
    if maiden:
        return maiden.split()[-1].lower()
    name = str(props.get("full_name") or "").strip()
    parts = name.split()
    from flowsint_types.name_normalization import parse_person_name

    parsed = parse_person_name(full_name=" ".join(parts))
    return (parsed["last_name"] or "").lower()


def _year(value: Any) -> Optional[int]:
    """Year int from a validity bound, or None."""
    m = re.match(r"^(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


def _overlap(a: Dict[str, Any], b: Dict[str, Any]) -> Tuple[bool, str]:
    """Whether two residence edges overlap in time (unknown = possible)."""
    a_from, a_until = _year(a.get("valid_from")), _year(a.get("valid_until"))
    b_from, b_until = _year(b.get("valid_from")), _year(b.get("valid_until"))
    if None in (a_from, b_from) and None in (a_until, b_until):
        return True, "residence years unknown (overlap assumed possible)"
    start = max(x for x in (a_from, b_from) if x is not None) if (a_from or b_from) else None
    end = min(x for x in (a_until, b_until) if x is not None) if (a_until or b_until) else None
    if start is not None and end is not None and start > end:
        return False, f"residence ranges do not overlap ({a_from}-{a_until} vs {b_from}-{b_until})"
    return True, "residence ranges overlap or are open-ended"


def infer_role(
    subject_props: Dict[str, Any], other_props: Dict[str, Any]
) -> Tuple[Optional[str], str]:
    """Infer a possible family role of other relative to subject.

    Returns:
        (relationship label or None, evidence text).
    """
    s_age, o_age = _age_of(subject_props), _age_of(other_props)
    s_sur, o_sur = _surname(subject_props), _surname(other_props)
    same_surname = bool(s_sur and s_sur == o_sur)
    if s_age is not None and o_age is not None:
        gap = o_age - s_age
        if gap >= 16:
            return "possible parent", f"age gap {gap}y (other older) at shared address"
        if gap <= -16:
            return "possible child", f"age gap {-gap}y (subject older) at shared address"
        if same_surname:
            return "possible sibling", f"similar age (gap {abs(gap)}y) + shared surname at shared address"
        return "possible spouse/partner", f"similar age (gap {abs(gap)}y), different surnames at shared address"
    if same_surname:
        return "possible relative", "shared surname at shared address (ages unknown)"
    return "possible co-resident", "shared address only (ages unknown)"


@flowsint_enricher
class IndividualToCoresidenceEnricher(Enricher):
    """[Co-residence] Infer possible family roles from shared addresses."""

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
        return "individual_to_coresidence"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep only authorized subjects/family members with a name."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, Individual):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(Individual.from_string(item.strip()))
        return cleaned

    def _analyze(self, individual: Individual) -> Optional[Dict[str, Any]]:
        """Find co-residents and infer roles from the graph."""
        if not self._graph_service:
            return None
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Co-residence] graph read failed: {exc}"})
            return None
        anchor = find_anchor(
            nodes, individual.full_name or "",
            birth_date=individual.birth_date, age=individual.age,
        )
        if not anchor:
            Logger.info(
                self.sketch_id,
                {"message": f"[Co-residence] {individual.full_name} not in graph yet"},
            )
            return None
        by_id = {n["id"]: n for n in nodes}
        anchor_id = anchor["id"]

        subject_residences: Dict[str, Dict[str, Any]] = {}
        for edge in edges:
            if edge["source"] == anchor_id and edge["label"] in ("LIVES_AT", "LIVED_AT"):
                subject_residences[edge["target"]] = edge["properties"]

        related_ids = set()
        for edge in edges:
            if edge["label"] in ("RELATED_TO", "MARRIED_TO"):
                if edge["source"] == anchor_id:
                    related_ids.add(edge["target"])
                elif edge["target"] == anchor_id:
                    related_ids.add(edge["source"])

        inferences: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        seen_people: set = set()
        for edge in edges:
            if edge["label"] not in ("LIVES_AT", "LIVED_AT"):
                continue
            if edge["target"] not in subject_residences:
                continue
            other = by_id.get(edge["source"])
            if not other or other["id"] == anchor_id:
                continue
            if "individual" not in other["type"]:
                continue
            if other["id"] in seen_people:
                continue
            seen_people.add(other["id"])
            name = str(other["props"].get("full_name") or "")
            location = by_id.get(edge["target"]) or {}
            loc_label = ", ".join(
                str(location.get("props", {}).get(k))
                for k in ("address", "city", "state")
                if location.get("props", {}).get(k)
            )
            if other["id"] in related_ids:
                skipped.append({
                    "name": name, "address": loc_label,
                    "reason": "stated relationship already exists",
                })
                continue
            overlaps, overlap_note = _overlap(
                subject_residences[edge["target"]], edge["properties"]
            )
            if not overlaps:
                skipped.append({
                    "name": name, "address": loc_label, "reason": overlap_note,
                })
                continue
            role, evidence = infer_role(anchor["props"], other["props"])
            inferences.append({
                "node": other, "name": name, "relationship": role,
                "evidence": f"{evidence}; {overlap_note}",
                "address": loc_label,
            })
        return {"inferences": inferences, "skipped": skipped}

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Analyze co-residence for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            analysis = self._analyze(individual)
            if analysis is None:
                enriched.append(individual)
                continue
            self._extracted_data.append({
                "individual": individual, "analysis": analysis,
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write inferred role edges + the analysis Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            analysis = extraction["analysis"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"
            for inference in analysis["inferences"]:
                name = inference["name"]
                if not name:
                    continue
                person = Individual.from_string(name)
                age = _age_of(inference["node"]["props"])
                if age is not None:
                    person.age = age
                key = f"person:{name.lower()}:"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(person, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(src_key, key, "RELATED_TO"):
                    props = provenance(SOURCE)
                    props["information_classification"] = CLASS_INFERRED
                    props["needs_review"] = True
                    props["relationship"] = inference["relationship"]
                    props["relationship_basis"] = "inferred"
                    props["inference_basis"] = (
                        f"co-residence at {inference['address']}: {inference['evidence']}"
                    )
                    self.create_relationship(
                        individual, person, "RELATED_TO", properties=props
                    )
            doc = Document(
                title=f"Co-residence analysis: {individual.full_name}",
                description=json.dumps({
                    "inferences": [
                        {
                            "name": i["name"],
                            "relationship": i["relationship"],
                            "address": i["address"],
                            "evidence": i["evidence"],
                        }
                        for i in analysis["inferences"]
                    ],
                    "skipped": analysis["skipped"],
                }, indent=1, default=str)[:8000],
                doc_type="Inference Report",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="co-residence",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
            Logger.info(
                self.sketch_id,
                {"message": f"[Co-residence] {individual.full_name}: {len(analysis['inferences'])} inference(s), {len(analysis['skipped'])} skipped"},
            )
        return results
