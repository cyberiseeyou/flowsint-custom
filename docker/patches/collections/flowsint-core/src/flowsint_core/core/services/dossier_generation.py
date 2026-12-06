"""LLM dossier generation from existing sketch graph data.

This module deliberately has no external collection capability.  It only reads
nodes and edges already in the active sketch and creates one user-initiated
Markdown dossier with full data intact.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


def _props(node: Dict[str, Any]) -> Dict[str, Any]:
    props = node.get("nodeProperties")
    return props if isinstance(props, dict) else {}


def _label(node: Dict[str, Any]) -> str:
    props = _props(node)
    return str(props.get("full_name") or props.get("name") or node.get("nodeLabel") or "Unnamed")


def _type(node: Dict[str, Any]) -> str:
    return str(node.get("nodeType") or "").lower()


def _source(node: Dict[str, Any], edge: Optional[Dict[str, Any]] = None) -> str:
    if edge:
        ep = edge.get("properties") or {}
        if isinstance(ep, dict) and ep.get("source"):
            return str(ep["source"])
    props = _props(node)
    source = props.get("source")
    if source:
        return str(source)
    sources = props.get("sources")
    if isinstance(sources, list) and sources:
        return ", ".join(str(v) for v in sources)
    return "graph"


def build_llm_dossier_facts(nodes: Sequence[Dict[str, Any]], edges: Sequence[Dict[str, Any]], subject_uuid: str) -> Dict[str, Any]:
    """Bound the graph facts sent to the dossier LLM to the subject and its neighborhood."""
    by_id = {str(n.get("id") or ""): n for n in nodes}
    subject = None
    for n in nodes:
        if str(n.get("uuid") or "") == str(subject_uuid):
            subject = n
            break
    if subject is None:
        subject = next((n for n in nodes if _type(n) == "individual" and str(n.get("uuid") or "") == str(subject_uuid)), None)
    if subject is None:
        return {"error": "Subject node not found", "subject_uuid": subject_uuid}

    subject_id = str(subject.get("id") or "")
    neighbors: List[Dict[str, Any]] = []
    relations: List[Dict[str, Any]] = []
    for edge in edges:
        src = str(edge.get("source") or "")
        tgt = str(edge.get("target") or "")
        if subject_id not in (src, tgt):
            continue
        other_id = tgt if src == subject_id else src
        other = by_id.get(other_id)
        if not other:
            continue
        neighbors.append(other)
        ep = edge.get("properties") or {}
        relations.append({
            "label": str(edge.get("label") or ""),
            "other": _label(other),
            "other_uuid": str(other.get("uuid") or ""),
            "other_type": _type(other),
            "properties": dict(ep) if isinstance(ep, dict) else {},
            "source": _source(other, edge),
        })

    def entity(node: Dict[str, Any]) -> Dict[str, Any]:
        props = _props(node)
        return {
            "uuid": str(node.get("uuid") or ""),
            "id": str(node.get("id") or ""),
            "type": _type(node),
            "label": _label(node),
            "properties": props,
            "source": _source(node),
        }

    return {
        "subject": entity(subject),
        "neighbor_entities": [entity(n) for n in neighbors],
        "relationships": relations,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


DOSSIER_SYSTEM_PROMPT = """You are creating an evidence-grounded OSINT dossier for a licensed private investigator.

You will receive ONLY acquired graph facts. All names, addresses, phones, emails, dates, court records, and relationships must remain intact and be quoted exactly as supplied.

Rules:
1. Separate VERIFIED/SOURCED FACTS from HYPOTHESES and OPEN QUESTIONS.
2. Every factual section must cite its source field or relationship source. Do not silently upgrade inferred facts to verified facts.
3. Do not invent missing values, dates, identifiers, relatives, or connections.
4. Make connections only when shared identifiers, co-residence, court records, stated relationships, surname patterns, or temporal evidence support a hypothesis. State confidence and the exact evidence in every hypothesis.
5. Preserve all supplied personal information in the report; do not summarize away addresses, phone numbers, emails, aliases, or court records.
6. Return structured Markdown with: Identity; Summary; Relationships and Hypotheses; Addresses and Timeline; Phones and Emails; Accounts and Digital Footprint; Court/Public Records; Evidence Inventory; Contradictions and Gaps; Open OSINT lanes; Confidence Assessment.
7. Any inference must begin with "Hypothesis:" and state what evidence supports it and what would confirm or disconfirm it.
"""


def dossier_prompt(facts: Dict[str, Any]) -> str:
    return "Create the full dossier from this sketch graph data only:\n\n" + json.dumps(facts, default=str)
