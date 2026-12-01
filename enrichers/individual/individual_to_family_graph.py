"""Flowsint enricher: family graph builder (T149, harvest-only).

Input: an Individual (primary subject or family member). Reads
the sketch graph and assembles the family picture from evidence
already collected (TPS/FTN relatives, obituary survivors,
co-residence, MyCase parties) without running enrichers on
relatives. Two-hop kinship is composed deterministically from
stated edges (parent's other child -> sibling candidate, child's
child -> grandchild candidate, spouse's parent -> parent-in-law
candidate) and written as inferred, needs_review RELATED_TO
edges. Output is a Document with the family tree, per-relative
facts, and gaps (missing phone/address/photo) so the next
enrichment step is obvious.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    mark_family,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import find_anchor, normalize_graph

SOURCE = "family-graph"

# Kinship composition: (POI->A label, A->B label) -> POI->B label.
# Labels are normalized relationship strings from edge props.
_COMPOSE: Dict[Tuple[str, str], str] = {
    ("parent", "child"): "sibling",
    ("parent", "spouse"): "parent",
    ("parent", "parent"): "grandparent",
    ("parent", "sibling"): "aunt/uncle",
    ("child", "child"): "grandchild",
    ("child", "spouse"): "child-in-law",
    ("spouse", "parent"): "parent-in-law",
    ("spouse", "child"): "child",
    ("sibling", "child"): "niece/nephew",
    ("sibling", "parent"): "parent",
    ("grandparent", "child"): "aunt/uncle",
    ("grandchild", "child"): "great-grandchild",
}

_CATEGORIES = [
    ("spouse", ("spouse", "wife", "husband", "partner")),
    ("parents", ("parent", "mother", "father", "parent-in-law")),
    ("siblings", ("sibling", "brother", "sister")),
    ("children", ("child", "son", "daughter", "child-in-law")),
    ("extended", ("grandparent", "grandmother", "grandfather",
                  "grandchild", "aunt/uncle", "niece/nephew",
                  "cousin", "great-grandchild")),
]


def _norm_rel(label: str) -> str:
    """Normalize a relationship label to a kinship token."""
    text = (label or "").strip().lower()
    mapping = {
        "wife": "spouse", "husband": "spouse", "former spouse": "spouse",
        "mother": "parent", "father": "parent",
        "son": "child", "daughter": "child",
        "brother": "sibling", "sister": "sibling",
        "grandmother": "grandparent", "grandfather": "grandparent",
        "grandson": "grandchild", "granddaughter": "grandchild",
        "aunt": "aunt/uncle", "uncle": "aunt/uncle",
        "nephew": "niece/nephew", "niece": "niece/nephew",
    }
    return mapping.get(text, text)


def _invert(label: str) -> str:
    """Invert a kinship label (A is POI's X -> POI is A's Y)."""
    return {
        "parent": "child", "child": "parent",
        "grandparent": "grandchild", "grandchild": "grandparent",
        "aunt/uncle": "niece/nephew", "niece/nephew": "aunt/uncle",
    }.get(label, label)


def _category(label: str) -> str:
    """Family-tree category for a relationship label."""
    for category, labels in _CATEGORIES:
        if label in labels:
            return category
    return "unknown_relation"


@flowsint_enricher
class IndividualToFamilyGraphEnricher(Enricher):
    """[Family Graph] Assemble the family picture from graph evidence."""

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
        return "individual_to_family_graph"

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

    def _build(self, individual: Individual) -> Optional[Dict[str, Any]]:
        """Harvest the family picture for one anchor from the graph."""
        if not self._graph_service:
            return None
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Family Graph] graph read failed: {exc}"})
            return None
        anchor = find_anchor(
            nodes, individual.full_name or "",
            birth_date=individual.birth_date, age=individual.age,
        )
        if not anchor:
            Logger.info(
                self.sketch_id,
                {"message": f"[Family Graph] {individual.full_name} not in graph yet"},
            )
            return None
        by_id = {n["id"]: n for n in nodes}
        anchor_id = anchor["id"]

        def rel_edges(node_id: str) -> List[Tuple[Dict[str, Any], Dict[str, Any], str]]:
            """RELATED_TO/MARRIED_TO edges touching node_id (edge, other, dir)."""
            out: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
            for edge in edges:
                if edge["label"] not in ("RELATED_TO", "MARRIED_TO"):
                    continue
                if edge["source"] == node_id and edge["target"] in by_id:
                    out.append((edge, by_id[edge["target"]], "out"))
                elif edge["target"] == node_id and edge["source"] in by_id:
                    out.append((edge, by_id[edge["source"]], "in"))
            return out

        def label_for(edge: Dict[str, Any], direction: str) -> str:
            """Kinship label of the other node relative to the anchor side."""
            raw = str(edge["properties"].get("relationship") or "")
            if edge["label"] == "MARRIED_TO":
                raw = raw or "spouse"
            label = _norm_rel(raw) if raw else "relative"
            return _invert(label) if direction == "in" else label

        def facts(node: Dict[str, Any]) -> Dict[str, Any]:
            """Known facts + gaps for one relative from graph edges."""
            props = node["props"]
            info: Dict[str, Any] = {
                "name": props.get("full_name") or "",
                "age": props.get("age"),
                "birth_date": props.get("birth_date"),
                "is_deceased": bool(props.get("is_deceased")),
                "phones": [], "emails": [], "addresses": [],
                "accounts": [], "photo": bool(props.get("photo_url")),
                "role": props.get("investigation_role"),
            }
            for edge in edges:
                if edge["source"] != node["id"]:
                    continue
                other = by_id.get(edge["target"])
                if not other:
                    continue
                op = other["props"]
                if edge["label"] == "HAS_PHONE" and op.get("number"):
                    info["phones"].append(str(op["number"]))
                elif edge["label"] == "HAS_EMAIL" and op.get("email"):
                    info["emails"].append(str(op["email"]))
                elif edge["label"] in ("LIVES_AT", "LIVED_AT"):
                    info["addresses"].append(", ".join(
                        str(op.get(k)) for k in ("address", "city", "state", "zip")
                        if op.get(k)
                    ))
                elif edge["label"] == "HAS_ACCOUNT" and op.get("profile_url"):
                    info["accounts"].append(str(op["profile_url"]))
            info["gaps"] = [
                gap for gap, present in (
                    ("age/birth", info["age"] or info["birth_date"]),
                    ("phone", info["phones"]),
                    ("email", info["emails"]),
                    ("address", info["addresses"]),
                    ("photo", info["photo"]),
                ) if not present
            ]
            return info

        direct: Dict[str, Dict[str, Any]] = {}
        for edge, other, direction in rel_edges(anchor_id):
            if "individual" not in other["type"]:
                continue
            label = label_for(edge, direction)
            direct[other["id"]] = {
                "node": other, "relationship": label,
                "basis": edge["properties"].get("relationship_basis") or "stated",
                "category": _category(label),
                "facts": facts(other),
            }

        composed: List[Dict[str, Any]] = []
        for mid_id, mid in direct.items():
            mid_label = mid["relationship"]
            for edge, other, direction in rel_edges(mid_id):
                if other["id"] in (anchor_id,) or other["id"] in direct:
                    continue
                if "individual" not in other["type"]:
                    continue
                hop_label = label_for(edge, direction)
                composed_label = _COMPOSE.get((mid_label, hop_label))
                if not composed_label:
                    continue
                composed.append({
                    "node": other,
                    "relationship": composed_label,
                    "via": mid["facts"]["name"],
                    "via_relationship": mid_label,
                    "hop_relationship": hop_label,
                    "category": _category(composed_label),
                    "facts": facts(other),
                })

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for entry in list(direct.values()):
            grouped.setdefault(entry["category"], []).append(entry)
        for entry in composed:
            grouped.setdefault(entry["category"], []).append(entry)

        lines = [
            f"# Family graph: {anchor['props'].get('full_name')}",
            "",
            f"Direct relatives: {len(direct)} · Composed two-hop: {len(composed)}",
            "",
        ]
        for category in ("spouse", "parents", "siblings", "children",
                         "extended", "unknown_relation"):
            entries = grouped.get(category) or []
            if not entries:
                continue
            lines.append(f"## {category.replace('_', ' ').title()}")
            for entry in entries:
                f = entry["facts"]
                bits = [f"- **{f['name']}** ({entry['relationship']})"]
                if entry.get("via"):
                    bits.append(f"via {entry['via']} ({entry['via_relationship']} -> {entry['hop_relationship']}, inferred)")
                if f["is_deceased"]:
                    bits.append("deceased")
                if f["birth_date"]:
                    bits.append(f"b. {f['birth_date']}")
                elif f["age"]:
                    bits.append(f"age {f['age']}")
                if f["addresses"]:
                    bits.append(f["addresses"][0])
                if f["phones"]:
                    bits.append(f["phones"][0])
                if f["gaps"]:
                    bits.append(f"gaps: {', '.join(f['gaps'])}")
                lines.append(" · ".join(bits))
            lines.append("")
        return {
            "anchor": anchor, "direct": direct, "composed": composed,
            "markdown": "\n".join(lines),
            "summary": {
                "direct_relatives": len(direct),
                "composed_relatives": len(composed),
                "categories": {k: len(v) for k, v in grouped.items()},
            },
        }

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Build the family picture for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            built = self._build(individual)
            if built is None:
                enriched.append(individual)
                continue
            self._extracted_data.append({
                "individual": individual, "built": built,
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write composed kinship edges + the family-graph Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            built = extraction["built"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"
            for entry in built["composed"]:
                node = entry["node"]
                name = str(node["props"].get("full_name") or "")
                if not name:
                    continue
                person = Individual.from_string(name)
                mark_family(person)
                key = f"person:{name.lower()}:"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(person, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(src_key, key, "RELATED_TO"):
                    props = provenance(SOURCE)
                    props["information_classification"] = CLASS_INFERRED
                    props["needs_review"] = True
                    props["relationship"] = entry["relationship"]
                    props["relationship_basis"] = "inferred"
                    props["inference_basis"] = (
                        f"composed kinship via {entry['via']}: "
                        f"{entry['via_relationship']} -> {entry['hop_relationship']}"
                    )
                    self.create_relationship(
                        individual, person, "RELATED_TO", properties=props
                    )
            doc = Document(
                title=f"Family graph: {individual.full_name}",
                description=(
                    built["markdown"]
                    + "\n\n```json\n"
                    + json.dumps(built["summary"], indent=1)
                    + "\n```"
                )[:30000],
                doc_type="Family Graph",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="family-graph",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_FAMILY_GRAPH", properties=provenance(SOURCE)
            )
            Logger.info(
                self.sketch_id,
                {"message": f"[Family Graph] {individual.full_name}: {built['summary']}"},
            )
        return results
