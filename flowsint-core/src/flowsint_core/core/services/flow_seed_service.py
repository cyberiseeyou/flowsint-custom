"""Seeded mechanical flows: Domain Recon, Email Recon, Username Sweep.

Flows are saved recipes for mechanical enricher chains. Four
recipes ship with the platform so the flows surface is useful
on day one and doubles as worked examples of the editor's
node/edge schema:

- **Domain Recon** — subdomains → IP resolution → IP info,
  plus WHOIS and DNS-record branches.
- **Email Recon** — domain extraction → subdomain/IP chain,
  plus breach check, Gravatar, and reputation branches.
- **Username Sweep** — Sherlock, Maigret, and Blackbird
  account-discovery branches.
- **Person Verify → Deepen** — the conditional-recipe worked
  example: TPS first, ThatsThem only on verified people
  (``verified_only``), MyCase only when verified and earlier
  steps found new nodes (``if_new_nodes``). The
  person-verification gate still applies inside every people
  enricher; the conditions keep unverified seeds from
  spending court-record and people-search runs.

Seeding is idempotent by flow name: existing flows (including
user-edited copies of a seed) are left untouched. Seeded
schemas carry ``"seeded": true`` so the flows list can badge
them; editing a seeded flow in the editor rewrites its schema
and naturally drops the badge. Every seeded step carries a
stable ``step_id`` UUID.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Union

from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers
from flowsint_types import Domain, Email, Individual, Username
from sqlalchemy.orm import Session

from flowsint_core.utils import extract_input_schema_flow

from ..models import Flow
from ..repositories import FlowRepository
from .base import BaseService

_TYPE_CLASSES = {
    "Domain": Domain,
    "Email": Email,
    "Username": Username,
    "Individual": Individual,
}

# Category colors mirror the editor's node palette fallbacks.
_CATEGORY_COLORS = {
    "domain": "#0ea5e9",
    "email": "#8b5cf6",
    "username": "#f59e0b",
    "ip": "#10b981",
    "social": "#ec4899",
    "individual": "#f43f5e",
}
_DEFAULT_COLOR = "#94a3b8"
_EDGE_STYLE = {"stroke": "#64748b"}
_EDGE_MARKER = {
    "type": "arrowclosed",
    "width": 15,
    "height": 15,
    "color": "#64748b",
}

SEED_FLOWS: List[Dict[str, Any]] = [
    {
        "name": "Domain Recon",
        "description": (
            "Mechanical domain sweep: enumerate subdomains, resolve "
            "them to IPs, and pull IP geo/ASN info; WHOIS and DNS "
            "records in parallel branches. The DNS branch uses "
            "PDCP when a key is configured and degrades gracefully "
            "without one."
        ),
        "input_type": "Domain",
        "branches": [
            ["domain_to_subdomains", "domain_to_ip", "ip_to_infos"],
            ["domain_to_whois"],
            ["domain_to_dns"],
        ],
    },
    {
        "name": "Email Recon",
        "description": (
            "Mechanical email sweep: extract the domain and run "
            "the subdomain/IP chain on it, plus breach exposure, "
            "Gravatar profile, and reputation branches."
        ),
        "input_type": "Email",
        "branches": [
            ["email_to_domain", "domain_to_subdomains", "domain_to_ip"],
            ["email_to_hibp"],
            ["email_to_gravatar"],
            ["email_to_emailrep"],
        ],
    },
    {
        "name": "Username Sweep",
        "description": (
            "Account discovery for one username across three "
            "independent engines (Sherlock, Maigret, Blackbird) "
            "so coverage gaps in one are visible against the others."
        ),
        "input_type": "Username",
        "branches": [
            ["username_to_sherlock"],
            ["username_to_maigret"],
            ["username_to_blackbird"],
        ],
    },
    {
        "name": "Person Verify → Deepen",
        "description": (
            "Conditional person recipe: TruePeopleSearch first; "
            "ThatsThem deepens only verified people "
            "(verified_only), and MyCase court records run only "
            "when the person is verified and earlier steps "
            "found new nodes (verified_only + if_new_nodes). "
            "An unverified seed ends after TPS with the skip "
            "reasons recorded on the execution."
        ),
        "input_type": "Individual",
        "branches": [
            [
                "individual_to_tps",
                {
                    "enricher": "individual_to_thatsthem",
                    "label": "ThatsThem (verified only)",
                    "conditions": [{"type": "verified_only"}],
                },
                {
                    "enricher": "individual_to_mycase",
                    "label": "MyCase (verified, if new nodes)",
                    "conditions": [
                        {"type": "verified_only"},
                        {"type": "if_new_nodes"},
                    ],
                },
            ],
        ],
    },
]


def _enricher_metadata(name: str) -> Dict[str, Any]:
    """Registry metadata for one enricher (raises when missing)."""
    for meta in ENRICHER_REGISTRY.list():
        if meta.get("name") == name:
            return meta
    raise ValueError(f"Seed flow references unknown enricher '{name}'")


def _type_node(input_type: str, timestamp: int) -> Dict[str, Any]:
    """Build the editor type node for a seed flow's input."""
    type_class = _TYPE_CLASSES[input_type]
    material = extract_input_schema_flow(type_class)
    return {
        "id": f"{material['name']}-{timestamp}",
        "type": "type",
        "position": {"x": 0, "y": 180},
        "data": {
            "id": material["name"],
            "class_name": material["class_name"],
            "module": material["module"],
            "key": material["name"],
            "color": _CATEGORY_COLORS.get(input_type.lower(), _DEFAULT_COLOR),
            "name": material["name"],
            "category": material["category"],
            "type": "type",
            "inputs": material["inputs"],
            "outputs": material["outputs"],
            "documentation": material.get("description"),
            "description": material.get("description"),
            "required_params": False,
            "params": {},
            "params_schema": [],
            "icon": None,
        },
    }


def _enricher_node(
    meta: Dict[str, Any],
    timestamp: int,
    x: int,
    y: int,
    label: Any = None,
    conditions: Any = None,
) -> Dict[str, Any]:
    """Build one editor enricher node from registry metadata."""
    category = (meta.get("category") or "").lower()
    data: Dict[str, Any] = {
        "id": meta["name"],
        "step_id": str(uuid.uuid4()),
        "class_name": meta.get("class_name"),
        "module": meta.get("module") or "",
        "key": meta["name"],
        "color": _CATEGORY_COLORS.get(category, _DEFAULT_COLOR),
        "name": meta["name"],
        "category": meta.get("category"),
        "type": "enricher",
        "inputs": meta.get("inputs"),
        "outputs": meta.get("outputs"),
        "documentation": meta.get("documentation"),
        "description": meta.get("description"),
        "required_params": meta.get("required_params"),
        "params": {},
        "params_schema": meta.get("params_schema") or [],
        "icon": meta.get("icon"),
    }
    if label:
        data["label"] = label
    if conditions:
        data["conditions"] = conditions
    return {
        "id": f"{meta['name']}-{timestamp}",
        "type": "enricher",
        "position": {"x": x, "y": y},
        "data": data,
    }


def _edge(source: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
    """Build one editor edge between two nodes (type-checked)."""
    source_type = (source["data"].get("outputs") or {}).get("type")
    target_type = (target["data"].get("inputs") or {}).get("type")
    if target_type not in ("Any", "", None) and source_type != target_type:
        raise ValueError(
            f"Seed flow chain type mismatch: {source['data']['name']} "
            f"outputs {source_type}, {target['data']['name']} "
            f"expects {target_type}"
        )
    return {
        "id": f"{source['id']}-{target['id']}",
        "source": source["id"],
        "target": target["id"],
        "sourceHandle": source_type,
        "targetHandle": target_type,
        "style": dict(_EDGE_STYLE),
        "markerEnd": dict(_EDGE_MARKER),
    }


def build_seed_schema(definition: Dict[str, Any]) -> Dict[str, Any]:
    """Build a complete flow_schema for one seed definition.

    Args:
        definition: Seed entry with ``input_type`` and
            ``branches`` (lists of enricher names).

    Returns:
        ``{"nodes": [...], "edges": [...], "seeded": True}``
        in the exact shape the flow editor saves.

    Raises:
        ValueError: On unknown enrichers or chain type mismatch.
    """
    load_all_enrichers()
    base_ts = int(time.time() * 1000)
    counter = 0

    def next_ts() -> int:
        nonlocal counter
        counter += 1
        return base_ts + counter

    type_node = _type_node(definition["input_type"], next_ts())
    nodes: List[Dict[str, Any]] = [type_node]
    edges: List[Dict[str, Any]] = []
    for branch_index, chain in enumerate(definition["branches"]):
        previous = type_node
        y = branch_index * 180
        for depth, chain_item in enumerate(chain):
            # Chain items are enricher names, or dicts carrying
            # a label and step conditions (conditional recipes).
            if isinstance(chain_item, dict):
                enricher_name = chain_item["enricher"]
                label = chain_item.get("label")
                conditions = chain_item.get("conditions")
            else:
                enricher_name = chain_item
                label = None
                conditions = None
            meta = _enricher_metadata(enricher_name)
            node = _enricher_node(
                meta,
                next_ts(),
                x=300 * (depth + 1),
                y=y,
                label=label,
                conditions=conditions,
            )
            nodes.append(node)
            edges.append(_edge(previous, node))
            previous = node
    return {"nodes": nodes, "edges": edges, "seeded": True}


class FlowSeedService(BaseService):
    """Idempotently creates the seeded mechanical flows."""

    def __init__(self, db: Session, flow_repo: FlowRepository, **kwargs):
        super().__init__(db, **kwargs)
        self._flow_repo = flow_repo

    def seed_flows(self) -> List[Dict[str, Any]]:
        """Create any missing seed flows; leave existing ones alone.

        Returns:
            One result per seed: name, action ("created" or
            "exists"), and the flow id.
        """
        results: List[Dict[str, Any]] = []
        existing = {f.name: f for f in self._flow_repo.get_all()}
        for definition in SEED_FLOWS:
            name = definition["name"]
            if name in existing:
                results.append(
                    {
                        "name": name,
                        "action": "exists",
                        "flow_id": str(existing[name].id),
                    }
                )
                continue
            schema = build_seed_schema(definition)
            flow = Flow(
                name=name,
                description=definition["description"],
                category=[definition["input_type"]],
                flow_schema=schema,
                # Seeded recipes carry the recommended cap
                # explicitly so an env change cannot silently
                # unbound them.
                max_step_inputs=200,
            )
            self._flow_repo.add(flow)
            self._commit()
            self._refresh(flow)
            results.append(
                {"name": name, "action": "created", "flow_id": str(flow.id)}
            )
        return results


def create_flow_seed_service(db: Session) -> FlowSeedService:
    """Factory mirroring the other service factories."""
    return FlowSeedService(db=db, flow_repo=FlowRepository(db))
