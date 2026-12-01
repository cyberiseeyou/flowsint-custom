"""Chat tools for the Flowsint AI assistant (flowsint-core, NEW file).

Drop-in new file: flowsint_core/core/services/chat_tools.py.
Provides the 9 tools the assistant can call against the investigation
graph (get_graph, list_sketches, list_enrichers, get_node,
update_node_properties, add_note, merge_nodes, run_enricher), with
native tool calling on the local FLM model. Requires the patched
chat_service.py (tool loop), llm_types.py (TOOL role + tool_calls),
and openai_provider.py (complete_with_tools). Merges never delete
nodes; every touched node gets a collected_at stamp.

Apply with: cp docker/patches/chat_tools.py \
    <flowsint>/flowsint-core/src/flowsint_core/core/services/chat_tools.py
"""

"""Tools the Flowsint AI assistant can call while chatting.

Prototype (2026-11-26): lets the chat assistant inspect and change the
investigation sketch it is chatting about — read the graph, update node
properties, add observations, merge duplicate Individuals, and run
enrichers when extra data would help answer the user's question.

Safety rules enforced here (not left to the model):
- Every tool is scoped to ONE sketch, resolved from the chat's
  investigation (or an explicit sketch_id from the request). Tools refuse
  to touch any other sketch.
- Nothing is ever deleted. Merges go through the host API /trigger-merge,
  which marks duplicates ``merged_into`` + ``status="merged"`` and links
  them with a MERGED_INTO edge.
- Every node a tool touches gets ``collected_at`` stamped with the current
  UTC time.
- Tool results are returned as short JSON strings so a small local model
  (FLM qwen3.5:9b) can use them reliably.
"""

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

HOST_API_BASE = os.environ.get(
    "CHAT_HOST_API_BASE", "http://host.docker.internal:8000"
)
MAX_TOOL_RESULT_CHARS = 6000
MAX_GRAPH_NODES = 60
MAX_GRAPH_EDGES = 80
ENRICHER_POLL_SECONDS = 180
ENRICHER_POLL_INTERVAL = 10

# Property keys the assistant may never overwrite through tools.
_BLOCKED_PROPERTY_KEYS = {
    "id", "sketch_id", "deleted_at", "elementId", "type",
    # Authorization metadata must be changed only through an investigator
    # action in the graph UI, never by the LLM tool itself.
    "investigation_role", "enrichment_allowed",
}
_MAX_PROPERTIES_PER_UPDATE = 20
_MAX_STRING_VALUE = 1000
_ASSISTANT_EDITABLE_PROPERTIES = {
    "investigator_notes",
    "ai_observations",
    "analyst_summary",
    "review_reason",
    "needs_review",
    "review_status",
    "tags",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate(text: str, limit: int) -> str:
    if len(text) > limit:
        return text[:limit] + "..."
    return text


CHAT_TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_graph",
            "description": (
                "Get a summary of all nodes and edges in the active "
                "investigation sketch. Use this first when a question is "
                "about what is in the sketch."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_sketches",
            "description": (
                "List the sketches in this investigation, with their ids, "
                "titles, and which one is currently active for tools."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_enrichers",
            "description": (
                "List enrichers that can gather more data, optionally "
                "filtered by the node type they accept (Individual, "
                "Location, Phone, Email, CourtCase, Username, Website)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "input_type": {
                        "type": "string",
                        "description": "Node type the enricher must accept",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_node",
            "description": "Get the full properties of one node by its graph id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the node",
                    }
                },
                "required": ["node_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_node_properties",
            "description": (
                "Set or add properties on a node. Only set properties "
                "whose names you have seen on the node or in tool results. "
                "Do not invent new property names."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the node",
                    },
                    "properties": {
                        "type": "object",
                        "description": "Property names to values to set",
                        "additionalProperties": True,
                    },
                },
                "required": ["node_id", "properties"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_note",
            "description": (
                "Add an observation note to a node. Use for conclusions or "
                "observations drawn from the data, so they are recorded on "
                "the node for review."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the node",
                    },
                    "note": {
                        "type": "string",
                        "description": "The observation to record",
                    },
                },
                "required": ["node_id", "note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "merge_nodes",
            "description": (
                "Find potential duplicate matches among explicitly authorized "
                "primary-subject Individuals in the active sketch. Pass a node "
                "id to compare that subject, or omit it to compare all authorized "
                "primary subjects. Matches are review candidates by default; "
                "automatic merging is disabled unless explicitly enabled "
                "server-side. Nodes are never deleted."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": (
                            "Graph element id of the person to deduplicate "
                            "around; omit to resolve the whole sketch"
                        ),
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_enricher",
            "description": (
                "Run a named enricher only when the user has authorized "
                "additional collection and the target Individual is explicitly "
                "marked investigation_role=primary_subject or family_member "
                "with enrichment_allowed=true. Associates, candidates and unclassified "
                "people are rejected. Check list_enrichers first for the exact "
                "name and accepted node type. TWO-STEP: always call first "
                "with approved=false to get a proposal, show it to the user, "
                "and only call again with approved=true after the user "
                "explicitly confirms in this conversation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "enricher_name": {
                        "type": "string",
                        "description": "Exact enricher name from list_enrichers",
                    },
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the node to enrich",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "true only after the user explicitly confirmed "
                            "this exact enrichment in this conversation"
                        ),
                    },
                },
                "required": ["enricher_name", "node_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_contradictions",
            "description": (
                "Find conflicting information in the sketch: properties "
                "with different values from different sources, and people "
                "who share identifiers but look like different individuals. "
                "Read-only."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_next_steps",
            "description": (
                "Get evidence-backed investigative next steps for this "
                "sketch: unenriched subjects, failed jobs, pending merge "
                "candidates, contradictions, promotable leads, and missing "
                "identifiers. Read-only."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_relationships",
            "description": (
                "Find proposed relationships: pairs of people who share a "
                "phone, email, address, or other identifier node but have "
                "no direct relationship edge yet. Each suggestion cites "
                "the shared identifier as evidence. Read-only."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "accept_relationship_suggestion",
            "description": (
                "Accept a shared-identifier relationship suggestion: "
                "creates an ASSOCIATED_WITH edge classified as reported "
                "(unverified). TWO-STEP: call first with approved=false, "
                "show the proposal, and only call with approved=true "
                "after the user explicitly confirms."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_a_uuid": {
                        "type": "string",
                        "description": "Durable uuid of the first person",
                    },
                    "node_b_uuid": {
                        "type": "string",
                        "description": "Durable uuid of the second person",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "true only after the user explicitly confirmed"
                        ),
                    },
                },
                "required": ["node_a_uuid", "node_b_uuid"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_investigation_role",
            "description": (
                "Propose or apply an investigation-role change for an "
                "Individual node. Roles: primary_subject and family_member (authorized "
                "investigation target; enables enrichment), related_person, "
                "associate, witness, organization_contact, candidate_subject, "
                "secondary_subject (all keep enrichment "
                "disabled). ALWAYS call first with approved=false to get a "
                "proposal, show it to the user, and only call again with "
                "approved=true after the user explicitly confirms in this "
                "conversation. Never approve on the user's behalf."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the Individual node",
                    },
                    "role": {
                        "type": "string",
                        "description": "Investigation role to set",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "true only after the user explicitly confirmed "
                            "this exact change in this conversation"
                        ),
                    },
                },
                "required": ["node_id", "role"],
            },
        },
    },
]


class ChatToolExecutor:
    """Executes chat tools, scoped to one sketch.

    Args:
        db: SQLAlchemy session (request-scoped, same one the chat route uses).
        user_id: UUID of the chatting user; all sketch access is checked
            against this user.
        investigation_id: UUID of the chat's investigation, or None.
        sketch_id: Explicit sketch UUID from the request, or None to resolve
            from the investigation.
        enricher_catalog: List of enricher metadata dicts (name, category,
            description, inputs) from the flowsint-enrichers registry.
    """

    def __init__(
        self,
        db: Session,
        user_id: UUID,
        investigation_id: Optional[UUID] = None,
        sketch_id: Optional[str] = None,
        enricher_catalog: Optional[List[Dict[str, Any]]] = None,
    ):
        self._db = db
        self._user_id = user_id
        self._investigation_id = investigation_id
        self._explicit_sketch_id = sketch_id
        self._enricher_catalog = enricher_catalog or []
        self._sketch_id: Optional[str] = None
        self._sketch_resolved = False
        # Every tool call + outcome, for the server log and the final report.
        self.log: List[Dict[str, Any]] = []

    # -- sketch resolution -------------------------------------------------

    def resolve_sketch(self) -> Optional[str]:
        """Return the active sketch id, resolving it once and caching it."""
        if self._sketch_resolved:
            return self._sketch_id
        self._sketch_resolved = True
        if self._explicit_sketch_id:
            self._sketch_id = self._explicit_sketch_id
            return self._sketch_id
        if not self._investigation_id:
            return None
        from flowsint_core.core.repositories.sketch_repository import (
            SketchRepository,
        )

        sketches = SketchRepository(self._db).get_by_investigation(
            self._investigation_id
        )
        if not sketches:
            return None
        if len(sketches) == 1:
            self._sketch_id = str(sketches[0].id)
            return self._sketch_id
        # Several sketches: use the most recently updated one and say so.
        sketches.sort(key=lambda s: s.last_updated_at or s.created_at, reverse=True)
        self._sketch_id = str(sketches[0].id)
        return self._sketch_id

    def describe_context(self) -> str:
        """Short paragraph for the system prompt: which sketch tools use."""
        sketch_id = self.resolve_sketch()
        if not sketch_id:
            return (
                "No sketch is available for tools in this chat: the "
                "investigation has no sketches, so get_graph, get_node, "
                "update_node_properties, add_note, merge_nodes and "
                "run_enricher will all report that no sketch is available. "
                "Answer from the provided context only."
            )
        try:
            graph = self._get_graph_raw()
            n_nodes = len(graph.get("nds", []))
            n_edges = len(graph.get("rls", []))
        except Exception:
            n_nodes = n_edges = -1
        extra = ""
        if self._investigation_id:
            from flowsint_core.core.repositories.sketch_repository import (
                SketchRepository,
            )

            sketches = SketchRepository(self._db).get_by_investigation(
                self._investigation_id
            )
            if len(sketches) > 1:
                extra = (
                    f" The investigation has {len(sketches)} sketches; tools "
                    "use the most recently updated one. Use list_sketches "
                    "to see them."
                )
        count = (
            f" It currently has {n_nodes} nodes and {n_edges} edges."
            if n_nodes >= 0
            else ""
        )
        return (
            f"Tools operate on sketch {sketch_id}.{count}{extra} Only ever "
            "operate on this sketch."
        )

    # -- internal helpers --------------------------------------------------

    def _sketch_service(self):
        from flowsint_core.core.services import create_sketch_service

        return create_sketch_service(self._db)

    def _require_sketch(self) -> str:
        sketch_id = self.resolve_sketch()
        if not sketch_id:
            raise ValueError("no sketch available in this investigation")
        return sketch_id

    def _get_graph_raw(self) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        service = self._sketch_service()
        return service.get_graph(UUID(sketch_id), self._user_id)

    def _find_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        graph = self._get_graph_raw()
        for node in graph.get("nds", []):
            if node.get("id") == node_id:
                return node
        return None

    @staticmethod
    def _clean_properties(properties: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and sanitize a properties dict from the model."""
        if not isinstance(properties, dict):
            raise ValueError("properties must be an object")
        if len(properties) > _MAX_PROPERTIES_PER_UPDATE:
            raise ValueError(
                f"too many properties at once (max {_MAX_PROPERTIES_PER_UPDATE})"
            )
        cleaned: Dict[str, Any] = {}
        for key, value in properties.items():
            if key in _BLOCKED_PROPERTY_KEYS or key.startswith("_"):
                raise ValueError(f"property '{key}' may not be set by the assistant")
            if key not in _ASSISTANT_EDITABLE_PROPERTIES:
                raise ValueError(
                    f"property '{key}' is not in the assistant-editable allowlist; "
                    "factual and authorization properties require investigator action"
                )
            if isinstance(value, str):
                value = _truncate(value, _MAX_STRING_VALUE)
            elif isinstance(value, list):
                value = [
                    _truncate(v, _MAX_STRING_VALUE) if isinstance(v, str) else v
                    for v in value[:20]
                ]
            elif not isinstance(value, (int, float, bool)) and value is not None:
                value = _truncate(str(value), _MAX_STRING_VALUE)
            cleaned[key] = value
        return cleaned

    # -- tools ---------------------------------------------------------------

    def get_graph(self) -> Dict[str, Any]:
        graph = self._get_graph_raw()
        nodes = graph.get("nds", [])
        edges = graph.get("rls", [])
        label_by_id = {n.get("id"): n.get("nodeLabel", "?") for n in nodes}
        node_summaries = []
        for node in nodes[:MAX_GRAPH_NODES]:
            props = node.get("nodeProperties") or {}
            if not isinstance(props, dict):
                props = {"value": props}
            kept = {}
            for key, value in list(props.items())[:12]:
                text = json.dumps(value, default=str)
                kept[key] = _truncate(text, 200)
            node_summaries.append(
                {
                    "id": node.get("id"),
                    "type": node.get("nodeType"),
                    "label": node.get("nodeLabel"),
                    "properties": kept,
                }
            )
        edge_summaries = []
        for edge in edges[:MAX_GRAPH_EDGES]:
            edge_summaries.append(
                {
                    "from": label_by_id.get(edge.get("source"), edge.get("source")),
                    "label": edge.get("label") or edge.get("type"),
                    "to": label_by_id.get(edge.get("target"), edge.get("target")),
                }
            )
        return {
            "sketch_id": self._sketch_id,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "nodes_truncated": len(nodes) > MAX_GRAPH_NODES,
            "nodes": node_summaries,
            "edges": edge_summaries,
        }

    def list_sketches(self) -> Dict[str, Any]:
        if not self._investigation_id:
            return {"sketches": [], "active_sketch_id": self.resolve_sketch()}
        from flowsint_core.core.repositories.sketch_repository import SketchRepository

        sketches = SketchRepository(self._db).get_by_investigation(
            self._investigation_id
        )
        active = self.resolve_sketch()
        return {
            "active_sketch_id": active,
            "sketches": [
                {
                    "id": str(s.id),
                    "title": s.title,
                    "last_updated_at": (
                        s.last_updated_at.isoformat() if s.last_updated_at else None
                    ),
                }
                for s in sketches
            ],
        }

    def list_enrichers(self, input_type: Optional[str] = None) -> Dict[str, Any]:
        items = []
        for entry in self._enricher_catalog:
            inputs = entry.get("inputs") or {}
            # Registry metadata "inputs" is usually a dict of input-type info.
            inputs_text = json.dumps(inputs, default=str)
            if input_type and input_type.lower() not in inputs_text.lower():
                continue
            items.append(
                {
                    "name": entry.get("name"),
                    "category": entry.get("category"),
                    "description": _truncate(entry.get("description") or "", 200),
                    "inputs": inputs_text[:300],
                }
            )
        return {"count": len(items), "enrichers": items[:70]}

    def get_node(self, node_id: str) -> Dict[str, Any]:
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        return {
            "id": node.get("id"),
            "type": node.get("nodeType"),
            "label": node.get("nodeLabel"),
            "properties": node.get("nodeProperties") or {},
        }

    def update_node_properties(
        self, node_id: str, properties: Dict[str, Any]
    ) -> Dict[str, Any]:
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        cleaned = self._clean_properties(properties)
        cleaned["collected_at"] = _now_iso()
        sketch_id = self._require_sketch()
        # Updates MUST nest under nodeProperties: the graph read path only
        # returns properties stored as nodeProperties.<key> (flat top-level
        # keys are written to Neo4j but never read back).
        self._sketch_service().update_node(
            UUID(sketch_id), self._user_id, node_id, {"nodeProperties": cleaned}
        )
        return {
            "status": "updated",
            "node_id": node_id,
            "properties_set": sorted(cleaned.keys()),
        }

    def add_note(self, node_id: str, note: str) -> Dict[str, Any]:
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        props = node.get("nodeProperties") or {}
        observations = props.get("ai_observations")
        if not isinstance(observations, list):
            observations = []
        # Stored as a list of strings: the flatten step drops lists of dicts
        # ("Neo4j incompatible"), but keeps lists of primitives.
        observations.append(f"[{_now_iso()}] {_truncate(note, 1000)}")
        observations = observations[-100:]
        sketch_id = self._require_sketch()
        # Nest under nodeProperties (see update_node_properties).
        self._sketch_service().update_node(
            UUID(sketch_id),
            self._user_id,
            node_id,
            {
                "nodeProperties": {
                    "ai_observations": observations,
                    "collected_at": _now_iso(),
                }
            },
        )
        return {
            "status": "note added",
            "node_id": node_id,
            "note_count": len(observations),
        }

    def merge_nodes(self, node_id: Optional[str] = None) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        if node_id and not self._find_node(node_id):
            raise ValueError(f"node {node_id} not found in the active sketch")
        body = {"sketch_id": sketch_id, "use_llm": True}
        if node_id:
            body["node_id"] = node_id
        host_token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
        if not host_token:
            raise ValueError("TPS_HOST_API_TOKEN is not configured; merge request refused")
        req = urllib.request.Request(
            HOST_API_BASE + "/trigger-merge",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {host_token}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                result = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise ValueError(f"merge service returned HTTP {exc.code}")
        except urllib.error.URLError as exc:
            raise ValueError(f"merge service unreachable: {exc.reason}")
        if isinstance(result, dict) and result.get("status") == "error":
            raise ValueError(f"merge failed: {result.get('error')}")
        return result

    def run_enricher(
        self, enricher_name: str, node_id: str, approved: bool = False
    ) -> Dict[str, Any]:
        """Two-step enrichment: proposal first, run only on approval."""
        names = {e.get("name") for e in self._enricher_catalog}
        if names and enricher_name not in names:
            raise ValueError(
                f"unknown enricher '{enricher_name}'. Use list_enrichers "
                "to see the exact names."
            )
        sketch_id = self._require_sketch()
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        properties = node.get("nodeProperties") or {}
        role = str(properties.get("investigation_role") or "").strip().lower()
        if (
            properties.get("enrichment_allowed") is not True
            or role not in ("primary_subject", "family_member")
            or role in {
                "related_person", "candidate_subject", "associate", "witness",
                "organization_contact", "secondary_subject",
            }
        ):
            raise ValueError(
                "enrichment is disabled for this related entity; explicitly promote "
                "the entity through the investigation workflow before enriching it"
            )
        label = (
            properties.get("full_name") or node.get("nodeLabel") or node_id
        )
        if not approved:
            return {
                "status": "approval_required",
                "proposal": {
                    "enricher": enricher_name,
                    "node_id": node_id,
                    "node": label,
                },
                "instruction": (
                    "Show this proposal to the user and ask for explicit "
                    "confirmation. Only then call run_enricher again with "
                    "approved=true."
                ),
            }
        before = self._get_graph_raw()
        before_counts = (len(before.get("nds", [])), len(before.get("rls", [])))

        from flowsint_core.core.celery import celery
        from flowsint_core.core.graph import create_graph_service
        from flowsint_core.core.services.type_registry_service import (
            create_type_registry_service,
        )

        type_registry = create_type_registry_service(self._db)
        resolver = type_registry.build_type_resolver(self._user_id)
        graph_service = create_graph_service(
            sketch_id=sketch_id, type_resolver=resolver
        )
        entities = graph_service.get_nodes_by_ids_for_task([node_id])
        entities = [
            entity.model_dump(mode="json", serialize_as_any=True)
            for entity in entities
        ]
        if not entities:
            raise ValueError(f"node {node_id} could not be loaded for enrichment")
        # Record the enrichment job (duplicate active launches reuse it).
        from flowsint_core.core.services import create_enrichment_job_service

        job_service = create_enrichment_job_service(self._db)
        node_uuid = node.get("uuid") or properties.get("uuid") or ""
        job = job_service.create_job(
            UUID(sketch_id),
            enricher_name,
            [node_uuid] if node_uuid else [],
            target_labels=[label],
            created_by=self._user_id,
        )
        if job.celery_task_id:
            return {
                "status": "running",
                "enricher": enricher_name,
                "task_id": job.celery_task_id,
                "job_id": str(job.id),
                "duplicate": True,
                "note": "an identical enrichment is already running",
            }
        task = celery.send_task(
            "run_enricher",
            args=[enricher_name, entities, sketch_id, str(self._user_id)],
        )
        job_service.attach_task(job.id, task.id)

        # Poll the actual Celery task state. Graph counts are not a task
        # lifecycle signal: an enricher may update existing nodes, or add a
        # node long before it has finished processing the rest of its results.
        deadline = time.time() + ENRICHER_POLL_SECONDS
        while time.time() < deadline:
            if task.ready():
                current = self._get_graph_raw()
                after_counts = (len(current.get("nds", [])), len(current.get("rls", [])))
                if task.successful():
                    return {
                        "status": "completed",
                        "enricher": enricher_name,
                        "task_id": task.id,
                        "job_id": str(job.id),
                        "nodes_before": before_counts[0],
                        "nodes_after": after_counts[0],
                        "edges_before": before_counts[1],
                        "edges_after": after_counts[1],
                        "nodes_added": after_counts[0] - before_counts[0],
                        "edges_added": after_counts[1] - before_counts[1],
                    }
                task_error = str(task.result or "Celery task failed")
                return {
                    "status": "failed",
                    "enricher": enricher_name,
                    "task_id": task.id,
                    "job_id": str(job.id),
                    "error": _truncate(task_error, 1000),
                }
            time.sleep(ENRICHER_POLL_INTERVAL)
        return {
            "status": "running",
            "enricher": enricher_name,
            "task_id": task.id,
            "job_id": str(job.id),
            "nodes_before": before_counts[0],
            "edges_before": before_counts[1],
            "note": (
                f"task has not finished after {ENRICHER_POLL_SECONDS}s; "
                "poll the task status or inspect the sketch again later."
            ),
        }

    # -- dispatch --------------------------------------------------------------

    # -- review tools ------------------------------------------------------

    def _review_service(self):
        from flowsint_core.core.services import create_review_service

        return create_review_service(self._db)

    def find_contradictions(self) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        contradictions = self._review_service().find_contradictions(
            UUID(sketch_id), self._user_id
        )
        return {"contradictions": contradictions, "count": len(contradictions)}

    def suggest_next_steps(self) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        steps = self._review_service().suggest_next_steps(
            UUID(sketch_id), self._user_id
        )
        return {"next_steps": steps, "count": len(steps)}

    def suggest_relationships(self) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        suggestions = self._review_service().suggest_relationships(
            UUID(sketch_id), self._user_id
        )
        return {"suggestions": suggestions, "count": len(suggestions)}

    def accept_relationship_suggestion(
        self, node_a_uuid: str, node_b_uuid: str, approved: bool = False
    ) -> Dict[str, Any]:
        """Two-step accept: proposal first, apply only on approval."""
        sketch_id = self._require_sketch()
        service = self._review_service()
        suggestions = service.suggest_relationships(UUID(sketch_id), self._user_id)
        match = next(
            (s for s in suggestions
             if {s["node_a_uuid"], s["node_b_uuid"]} == {node_a_uuid, node_b_uuid}),
            None,
        )
        if match is None:
            raise ValueError(
                "no shared-identifier suggestion exists for this pair; "
                "call suggest_relationships first"
            )
        if not approved:
            return {
                "status": "approval_required",
                "proposal": match,
                "instruction": (
                    "Show this proposal and its evidence to the user. Only "
                    "call accept_relationship_suggestion with approved=true "
                    "after explicit confirmation."
                ),
            }
        from flowsint_core.core.enums import AuditActorType

        return service.accept_relationship_suggestion(
            UUID(sketch_id), self._user_id, node_a_uuid, node_b_uuid,
            actor_type=AuditActorType.AI_ASSISTANT,
        )

    def _audit_tool(self, name: str, result: Dict[str, Any]) -> None:
        """Write an audit event for a graph-changing tool call."""
        graph_changing = {
            "update_node_properties", "add_note", "merge_nodes",
            "run_enricher", "set_investigation_role",
            "accept_relationship_suggestion",
        }
        if name not in graph_changing or result.get("error"):
            return
        if result.get("status") == "approval_required":
            return
        try:
            from flowsint_core.core.enums import AuditActorType
            from flowsint_core.core.services import create_audit_service

            sketch_id = self.resolve_sketch()
            create_audit_service(self._db).record(
                action=f"chat.{name}",
                actor_type=AuditActorType.AI_ASSISTANT,
                actor_id=self._user_id,
                sketch_id=UUID(sketch_id) if sketch_id else None,
                investigation_id=self._investigation_id,
                target_type="chat_tool",
                target_id=name,
                details={"result_status": result.get("status")},
            )
        except Exception:
            pass  # auditing must never break the tool result

    _VALID_ROLES = {
        "primary_subject",
        "related_person",
        "associate",
        "witness",
        "organization_contact",
        "candidate_subject",
        "family_member",
        "secondary_subject",
    }

    def set_investigation_role(
        self, node_id: str, role: str, approved: bool = False
    ) -> Dict[str, Any]:
        """Two-step role change: proposal first, apply only on approval.

        Role/permission properties decide who may be enriched, so the
        assistant may never flip them silently. With approved=false
        this returns a proposal for the investigator to confirm in
        chat; with approved=true it applies the change and records an
        audit observation on the node.
        """
        normalized = str(role or "").strip().lower()
        if normalized not in self._VALID_ROLES:
            raise ValueError(
                f"invalid investigation role '{role}'; valid roles: "
                + ", ".join(sorted(self._VALID_ROLES))
            )
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        props = node.get("nodeProperties") or {}
        label = (
            props.get("full_name")
            or node.get("label")
            or node.get("nodeLabel")
            or node_id
        )
        current_role = props.get("investigation_role") or "unspecified"
        enrichment = normalized in ("primary_subject", "family_member")
        if not approved:
            return {
                "status": "approval_required",
                "proposal": {
                    "node_id": node_id,
                    "node": label,
                    "current_role": current_role,
                    "new_role": normalized,
                    "enrichment_allowed_after": enrichment,
                },
                "instruction": (
                    "Show this proposal to the user and ask for explicit "
                    "confirmation. Only then call set_investigation_role "
                    "again with approved=true."
                ),
            }
        observations = props.get("ai_observations")
        if not isinstance(observations, list):
            observations = []
        observations.append(
            f"[{_now_iso()}] Investigation role set to {normalized} "
            f"(enrichment_allowed={str(enrichment).lower()}) via assistant "
            "at investigator request."
        )
        observations = observations[-100:]
        sketch_id = self._require_sketch()
        # PostgreSQL is the authority for designations: write through
        # the subject service (PG record + Neo4j mirror + audit event)
        # when the node's durable uuid is available.
        node_uuid = node.get("uuid") or props.get("uuid")
        if node_uuid:
            from flowsint_core.core.enums import AuditActorType, InvestigationRole
            from flowsint_core.core.services import create_subject_service

            try:
                role_enum = InvestigationRole(normalized)
            except ValueError:
                role_enum = None
            if role_enum is not None:
                create_subject_service(self._db).designate(
                    UUID(sketch_id), str(node_uuid), role_enum, self._user_id,
                    via="chat", actor_type=AuditActorType.AI_ASSISTANT,
                )
        self._sketch_service().update_node(
            UUID(sketch_id),
            self._user_id,
            node_id,
            {
                "nodeProperties": {
                    "investigation_role": normalized,
                    "enrichment_allowed": enrichment,
                    "ai_observations": observations,
                    "collected_at": _now_iso(),
                }
            },
        )
        return {
            "status": "updated",
            "node_id": node_id,
            "node": label,
            "previous_role": current_role,
            "investigation_role": normalized,
            "enrichment_allowed": enrichment,
        }

    def execute(self, name: str, arguments: str) -> str:
        """Run one tool call and return its result as a JSON string.

        Never raises: failures are returned as {"error": ...} so the model
        can react to them instead of the whole chat breaking.
        """
        try:
            args = json.loads(arguments) if arguments else {}
        except json.JSONDecodeError:
            result: Dict[str, Any] = {"error": "tool arguments were not valid JSON"}
            self._log_call(name, arguments, result, ok=False)
            return _truncate(json.dumps(result), MAX_TOOL_RESULT_CHARS)
        # Attribute graph writes made by tools to the AI assistant in
        # the observation record.
        try:
            from flowsint_core.core.graph.service import (
                observation_source_context,
            )

            observation_source_context.set("ai_assistant")
        except Exception:
            pass
        try:
            if name == "get_graph":
                result = self.get_graph()
            elif name == "list_sketches":
                result = self.list_sketches()
            elif name == "list_enrichers":
                result = self.list_enrichers(args.get("input_type"))
            elif name == "get_node":
                result = self.get_node(str(args["node_id"]))
            elif name == "update_node_properties":
                result = self.update_node_properties(
                    str(args["node_id"]), dict(args["properties"])
                )
            elif name == "add_note":
                result = self.add_note(str(args["node_id"]), str(args["note"]))
            elif name == "merge_nodes":
                node_id = args.get("node_id")
                result = self.merge_nodes(str(node_id) if node_id else None)
            elif name == "set_investigation_role":
                result = self.set_investigation_role(
                    str(args["node_id"]),
                    str(args["role"]),
                    bool(args.get("approved", False)),
                )
            elif name == "run_enricher":
                result = self.run_enricher(
                    str(args["enricher_name"]),
                    str(args["node_id"]),
                    bool(args.get("approved", False)),
                )
            elif name == "find_contradictions":
                result = self.find_contradictions()
            elif name == "suggest_next_steps":
                result = self.suggest_next_steps()
            elif name == "suggest_relationships":
                result = self.suggest_relationships()
            elif name == "accept_relationship_suggestion":
                result = self.accept_relationship_suggestion(
                    str(args["node_a_uuid"]),
                    str(args["node_b_uuid"]),
                    bool(args.get("approved", False)),
                )
            else:
                result = {"error": f"unknown tool '{name}'"}
            # NB: some tools return an "error" key set to None on success
            # (e.g. merge), so check the value, not key presence.
            ok = not result.get("error")
        except (KeyError, TypeError, ValueError) as exc:
            result = {"error": str(exc)}
            ok = False
        except Exception as exc:  # noqa: BLE001 - surface as a tool error
            result = {"error": f"tool failed: {exc}"}
            ok = False
        if ok:
            self._audit_tool(name, result)
        self._log_call(name, arguments, result, ok=ok)
        return _truncate(
            json.dumps(result, default=str), MAX_TOOL_RESULT_CHARS
        )

    def _log_call(
        self, name: str, arguments: str, result: Dict[str, Any], ok: bool
    ) -> None:
        entry = {
            "tool": name,
            "arguments": arguments,
            "ok": ok,
            "summary": _truncate(json.dumps(result, default=str), 500),
        }
        self.log.append(entry)
        print(f"[chat-tools] {name} ok={ok} args={arguments} -> {entry['summary']}")
