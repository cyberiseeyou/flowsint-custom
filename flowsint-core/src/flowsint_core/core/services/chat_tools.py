"""Chat tools for the Flowsint AI assistant (flowsint-core, NEW file).

Drop-in new file: flowsint_core/core/services/chat_tools.py.
Provides the tools the assistant can call against the investigation
graph (get_graph, list_sketches, create_sketch,
create_primary_subject, create_node, create_relationship,
list_enrichers, get_enricher_guidance, get_node,
update_node_properties, add_note, merge_nodes, run_enricher,
run_enrichers, find_contradictions, review_contradictions,
resolve_contradiction, get_next_steps,
suggest_relationships, accept_relationship_suggestion,
set_investigation_role, organize_graph, style_nodes,
create_collection, create_analysis, build_dossier, delete_nodes,
delete_relationships), with native tool calling on the local FLM
model. Requires the patched chat_service.py (tool loop),
llm_types.py (TOOL role + tool_calls), and openai_provider.py
(complete_with_tools). Merges never delete nodes; every node whose
data a tool touches gets a collected_at stamp.

Autonomy model (2026-12-01): enrichment, role promotion,
relationship acceptance, graph organization, styling, collections,
and analysis creation execute immediately — the assistant acts on
the investigator's stated goal without asking "yes/continue" at
every step. The ONLY two-step tools are delete_nodes and
delete_relationships: data removal requires explicit investigator
confirmation.

Investigation-start model (2026-12-01): the assistant can begin an
investigation from an empty sketch. create_sketch opens a sketch
when the investigation has none, create_primary_subject seeds the
subject Individual (investigator-stated name/residence only) and
designates it primary_subject through the subject service, and
create_node / create_relationship build the rest of the graph.
Creation is duplicate-guarded: an existing node with the same type
and normalized label is returned instead of duplicated.

Apply with: cp docker/patches/chat_tools.py \
    <flowsint>/flowsint-core/src/flowsint_core/core/services/chat_tools.py
"""

"""Tools the Flowsint AI assistant can call while chatting.

Prototype (2026-11-26): lets the chat assistant inspect and change the
investigation sketch it is chatting about — read the graph, update node
properties, add observations, merge duplicate Individuals, and run
enrichers when extra data would help answer the user's question.
Autonomy update (2026-12-01): the assistant executes goal-driven
work (enrichment batches, role promotion, graph organization,
styling, collections, analysis creation) without per-step
confirmation; only data removal stays two-step.

Safety rules enforced here (not left to the model):
- Every tool is scoped to ONE sketch, resolved from the chat's
  investigation (or an explicit sketch_id from the request). Tools refuse
  to touch any other sketch.
- Enrichment stays gated: only Individuals marked
  investigation_role=primary_subject or family_member with
  enrichment_allowed=true can be enriched. The assistant may promote
  a person via set_investigation_role when the investigator's task
  implies investigating them; promotions are audited and must be
  reported in the assistant's answer.
- Removal is the only two-step operation: delete_nodes and
  delete_relationships return a proposal first and delete only after
  the investigator confirms. Merges never delete: they go through
  the host API /trigger-merge, which marks duplicates ``merged_into``
  + ``status="merged"`` and links them with a MERGED_INTO edge.
- Every node whose data a tool touches gets ``collected_at`` stamped
  with the current UTC time. Pure display changes (positions,
  colors, sizes, icons) do not stamp collected_at — they are not
  data collection.
- Tool results are returned as short JSON strings so a small local model
  (FLM qwen3.5:9b) can use them reliably.
"""

import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

HOST_API_BASE = os.environ.get(
    "CHAT_HOST_API_BASE", "http://host.docker.internal:8000"
)
MAX_TOOL_RESULT_CHARS = 6000
# Guidance tools (list_enrichers index, get_enricher_guidance)
# return catalog-scale payloads by design: the compact index
# covers every enricher and must never truncate, so those two
# tools serialize under a larger, still-bounded budget.
GUIDANCE_TOOL_RESULT_CHARS = 40000
MAX_GRAPH_NODES = 60
MAX_GRAPH_EDGES = 80
ENRICHER_POLL_SECONDS = 180
ENRICHER_POLL_INTERVAL = 10
MAX_BATCH_RUNS = 8
GRAPH_SUMMARY_MAX_CHARS = 5000
GRAPH_SUMMARY_MAX_INDIVIDUALS = 25


def _serialize_tool_result(
    result: Dict[str, Any], max_chars: int = MAX_TOOL_RESULT_CHARS
) -> str:
    """Serialize a tool result as JSON within the size cap.

    Cutting serialized JSON mid-string produces invalid JSON the
    model (and any strict parser) cannot use. When the result is
    too large, trim list values progressively and mark the result
    as truncated instead.
    """
    text = json.dumps(result, default=str)
    if len(text) <= max_chars:
        return text
    trimmed = dict(result)
    trimmed["truncated"] = True
    for key, value in list(trimmed.items()):
        if isinstance(value, list) and len(value) > 3:
            trimmed[key] = value[:3]
    text = json.dumps(trimmed, default=str)
    if len(text) <= max_chars:
        return text
    return json.dumps({
        "truncated": True,
        "note": "tool result exceeded the size cap; key fields only",
        "status": result.get("status"),
        "count": result.get("count"),
        "error": result.get("error"),
    })

# Property keys the assistant may never overwrite through tools.
_BLOCKED_PROPERTY_KEYS = {
    "id", "sketch_id", "deleted_at", "elementId", "type",
    # Authorization metadata changes go through the dedicated
    # set_investigation_role tool (subject-service write-through +
    # audit), never through generic property updates.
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


_ANCHOR_ADDRESS_KEYS = ("street", "city", "state", "zip", "period", "kind")
_ANCHOR_PRIOR_KEYS = ("city", "state", "period")
_ANCHOR_EMPLOYMENT_KEYS = ("employer", "role", "city", "state", "period")
_ANCHOR_DESCRIPTOR_KEYS = ("sex", "gender", "height", "weight", "ethnicity")


def _clean_anchor_entries(
    value: Any, keys: Tuple[str, ...], label: str
) -> List[Dict[str, Any]]:
    """Validate a list of anchor entry dicts, keeping known keys only.

    Args:
        value: Raw tool argument (list of dicts, or None).
        keys: Allowed string keys per entry.
        label: Argument name for error messages.

    Returns:
        Cleaned entries (empty entries dropped).

    Raises:
        ValueError: The argument is not a list of objects.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list of objects")
    entries: List[Dict[str, Any]] = []
    for item in value[:10]:
        if not isinstance(item, dict):
            raise ValueError(f"{label} entries must be objects")
        entry = {
            key: _truncate(str(item[key]).strip(), 200)
            for key in keys
            if item.get(key) not in (None, "")
        }
        if entry:
            entries.append(entry)
    return entries


def _clean_descriptors(value: Any) -> Dict[str, Any]:
    """Validate a descriptors dict (sex/height/weight/ethnicity)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("descriptors must be an object")
    return {
        key: _truncate(str(value[key]).strip(), 100)
        for key in _ANCHOR_DESCRIPTOR_KEYS
        if value.get(key) not in (None, "")
    }


def _clean_name_variants(
    value: Any, primary_surname: str = ""
) -> List[Dict[str, Any]]:
    """Validate alternate-surname seed entries (Track J).

    Accepts a list of surname strings or objects with
    ``surname`` (required), ``full_name``, and ``source_note``
    (the investigator's stated basis, e.g. "divorced, kept the
    married name"). Returns normalized variant dicts stamped
    investigator_seed with collected_at; a variant equal to the
    primary surname is dropped (it is the primary name).

    Raises:
        ValueError: The argument is not a list, or an entry has
            no usable surname.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("alternate_surnames must be a list")
    primary_key = ""
    if primary_surname:
        tokens = re.findall(r"[a-z]+", str(primary_surname).lower())
        primary_key = tokens[-1] if tokens else ""
    variants: List[Dict[str, Any]] = []
    seen: set = set()
    for item in value[:10]:
        if isinstance(item, str):
            item = {"surname": item}
        if not isinstance(item, dict):
            raise ValueError(
                "alternate_surnames entries must be surnames or objects"
            )
        surname_raw = str(
            item.get("surname") or item.get("last_name") or ""
        ).strip()
        full_name = str(item.get("full_name") or "").strip()
        if not surname_raw and full_name:
            tokens = re.findall(r"[a-z]+", full_name.lower())
            surname_raw = tokens[-1].title() if tokens else ""
        tokens = re.findall(r"[a-z]+", surname_raw.lower())
        if not tokens:
            raise ValueError(
                "alternate_surnames entries need a surname"
            )
        key = tokens[-1]
        if key in seen or (primary_key and key == primary_key):
            continue
        seen.add(key)
        surname = " ".join(
            t.title() if len(t) > 1 else t.upper() for t in tokens
        )
        variants.append({
            "surname": surname,
            "surname_key": key,
            "full_name": _truncate(full_name, 200),
            "source": "investigator_seed",
            "source_url": "",
            "collected_at": _now_iso(),
            "inferred": False,
            "citation": _truncate(
                str(item.get("source_note") or item.get("citation") or ""),
                300,
            ),
        })
    return variants


def _merge_seed_variants(
    existing_props: Dict[str, Any],
    new_variants: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Union existing node variants with newly seeded ones.

    Existing variants are read from the ``name_variants`` prop
    and the stored ``seed_anchors`` JSON. New entries win on
    provenance richness; nothing seeded is ever dropped.
    """
    by_key: Dict[str, Dict[str, Any]] = {}

    def _absorb(raw: Any) -> None:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = []
        entries = raw if isinstance(raw, list) else []
        for item in entries:
            if not isinstance(item, dict):
                continue
            key = str(item.get("surname_key") or "")
            if not key:
                tokens = re.findall(
                    r"[a-z]+", str(item.get("surname") or "").lower()
                )
                key = tokens[-1] if tokens else ""
            if key:
                by_key[key] = item

    _absorb(existing_props.get("name_variants"))
    stored = existing_props.get("seed_anchors")
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:
            stored = {}
    if isinstance(stored, dict):
        _absorb(stored.get("name_variants"))
    for variant in new_variants:
        by_key[variant["surname_key"]] = variant
    return [by_key[key] for key in sorted(by_key)]


def _build_seed_anchors(
    *,
    middle_names: List[str],
    known_addresses: List[Dict[str, Any]],
    prior_cities: List[Dict[str, Any]],
    employment: List[Dict[str, Any]],
    descriptors: Dict[str, Any],
    birth_date: Optional[str] = None,
    age: Optional[int] = None,
    name_variants: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble the structured seed-anchors dict for a subject.

    Seed anchors are the investigator-stated facts the
    person-verification gate checks candidates against (street
    addresses, prior cities, employment, descriptors, middle
    names). They persist as the ``seed_anchors`` JSON prop plus
    individual structured props, with source investigator_seed —
    prose notes alone are not checkable (Farrah E wrong-match,
    2026-12-02).
    """
    anchors: Dict[str, Any] = {
        "middle_names": middle_names,
        "addresses": known_addresses,
        "prior_cities": prior_cities,
        "employment": employment,
        "descriptors": descriptors,
        "name_variants": list(name_variants or []),
        "alternate_surnames": [
            v["surname"] for v in (name_variants or [])
        ],
    }
    if birth_date:
        anchors["birth_date"] = birth_date
        year_match = re.search(r"(\d{4})", birth_date)
        if year_match:
            anchors["birth_year"] = int(year_match.group(1))
            anchors["birth_year_exact"] = True
        month_match = re.search(r"\d{4}[-/](0?[1-9]|1[0-2])\b", birth_date)
        if month_match:
            anchors["birth_month"] = int(month_match.group(1))
    if age is not None:
        anchors["age"] = age
    return anchors


def _anchor_props(anchors: Dict[str, Any]) -> Dict[str, Any]:
    """Node props persisting seed anchors (JSON + structured fields)."""
    props: Dict[str, Any] = {
        "seed_anchors": _truncate(
            json.dumps(anchors, default=str), _MAX_STRING_VALUE
        ),
    }
    middles = anchors.get("middle_names") or []
    if middles:
        props["middle_name"] = " ".join(middles)
    if anchors.get("name_variants"):
        props["name_variants"] = _truncate(
            json.dumps(anchors["name_variants"], default=str),
            _MAX_STRING_VALUE,
        )
        props["alternate_surnames"] = list(
            anchors.get("alternate_surnames") or []
        )
    addresses = anchors.get("addresses") or []
    if addresses:
        props["known_addresses"] = _truncate(
            json.dumps(addresses, default=str), _MAX_STRING_VALUE
        )
        first = addresses[0]
        street = str(first.get("street") or "").strip()
        city = str(first.get("city") or "").strip()
        state = str(first.get("state") or "").strip()
        zip_code = str(first.get("zip") or "").strip()
        formatted = ", ".join(p for p in (street, city) if p)
        if state:
            formatted = f"{formatted}, {state}" if formatted else state
        if zip_code:
            formatted = f"{formatted} {zip_code}".strip()
        if formatted:
            props["current_address"] = formatted
    if anchors.get("prior_cities"):
        props["prior_cities"] = _truncate(
            json.dumps(anchors["prior_cities"], default=str),
            _MAX_STRING_VALUE,
        )
    if anchors.get("employment"):
        props["employment"] = _truncate(
            json.dumps(anchors["employment"], default=str),
            _MAX_STRING_VALUE,
        )
    if anchors.get("descriptors"):
        props["descriptors"] = _truncate(
            json.dumps(anchors["descriptors"], default=str),
            _MAX_STRING_VALUE,
        )
        for key in ("sex", "height", "weight", "ethnicity"):
            if anchors["descriptors"].get(key):
                props[key] = anchors["descriptors"][key]
    return props


def _summarize_tool_args(args: Dict[str, Any]) -> str:
    """Compact one-line summary of tool arguments for the activity feed.

    Args:
        args: Parsed tool-call arguments.

    Returns:
        ``key=value`` pairs with long values truncated, or an empty
        string when the call takes no arguments.
    """
    parts: List[str] = []
    for key, value in list((args or {}).items())[:6]:
        if isinstance(value, (dict, list)):
            rendered = _truncate(json.dumps(value, default=str), 80)
        else:
            rendered = _truncate(str(value), 80)
        parts.append(f"{key}={rendered}")
    return ", ".join(parts)


def _summarize_tool_result(result: Dict[str, Any], ok: bool) -> str:
    """Compact outcome summary of a tool result for the activity feed.

    Args:
        result: The tool's result dict.
        ok: Whether the tool succeeded.

    Returns:
        Short human-readable outcome (error text on failure).
    """
    if not ok:
        return _truncate(str(result.get("error") or "tool failed"), 300)
    bits: List[str] = []
    for key in ("status", "count", "job_id", "message", "summary"):
        value = result.get(key)
        if value not in (None, "", [], {}):
            bits.append(f"{key}: {_truncate(str(value), 160)}")
    if not bits:
        bits.append(_truncate(json.dumps(result, default=str), 300))
    return " · ".join(bits)


# -- display palettes (mirror flowsint-app node-display-settings) ----------

# Fixed cluster/row order for layouts; other types follow alphabetically.
_TYPE_ORDER = [
    "Individual", "Phone", "Email", "Username", "Location",
    "Document", "CourtCase", "SocialAccount",
]

# Colors mirror the frontend DEFAULT_COLORS (flowsint-app/src/stores/
# node-display-settings.ts), keyed by graph nodeType. CourtCase has no
# frontend entry; it gets a distinct steel indigo.
TYPE_COLORS: Dict[str, str] = {
    "Individual": "#4C8EDA",
    "Phone": "#4CB5AE",
    "Email": "#8E7CC3",
    "Username": "#8B83C1",
    "Location": "#E57373",
    "Document": "#8F9CA3",
    "CourtCase": "#5F6CAF",
    "SocialAccount": "#A76DAA",
    "Website": "#D279A6",
    "Organization": "#BCA18A",
    "Domain": "#66A892",
    "Ip": "#5AA1C8",
    "File": "#8F9CA3",
}
_DEFAULT_TYPE_COLOR = "#9B6F9B"

# Icons mirror the frontend TYPE_TO_ICON (Lucide icon names; the
# frontend validates nodeIcon against the Lucide set, so any valid
# Lucide name renders). CourtCase -> Scale.
TYPE_ICONS: Dict[str, str] = {
    "Individual": "User",
    "Phone": "Phone",
    "Email": "Mail",
    "Username": "UserPlus",
    "Location": "MapPin",
    "Document": "FileText",
    "CourtCase": "Scale",
    "SocialAccount": "Share2",
    "Website": "Globe",
    "Organization": "Building2",
    "Domain": "Globe",
    "Ip": "Network",
    "File": "File",
}
_DEFAULT_TYPE_ICON = "FileQuestion"

# by_role styling: authorized subjects stand out, restricted people recede.
ROLE_COLORS: Dict[str, str] = {
    "primary_subject": "#E03131",
    "family_member": "#74C0FC",
    "related_person": "#ADB5BD",
    "associate": "#ADB5BD",
    "witness": "#ADB5BD",
    "organization_contact": "#ADB5BD",
    "candidate_subject": "#CED4DA",
    "secondary_subject": "#ADB5BD",
}
_UNSPECIFIED_ROLE_COLOR = "#CED4DA"

_AUTHORIZED_ROLES = ("primary_subject", "family_member")


def _canonical_type(node_type: Optional[str]) -> str:
    """Lowercase graph node type.

    Graph reads return lowercase nodeType values ("individual",
    "phone", ...), while the palettes above use PascalCase display
    names. All type comparisons and palette lookups must go through
    this canonical form.
    """
    return str(node_type or "").strip().lower()


def _is_individual(node: Dict[str, Any]) -> bool:
    """True when a graph node dict is an Individual."""
    return _canonical_type(node.get("nodeType")) == "individual"


_TYPE_ORDER_LC = [t.lower() for t in _TYPE_ORDER]
_TYPE_COLORS_LC = {k.lower(): v for k, v in TYPE_COLORS.items()}
_TYPE_ICONS_LC = {k.lower(): v for k, v in TYPE_ICONS.items()}



def _props_of(node: Dict[str, Any]) -> Dict[str, Any]:
    """Return a graph node's properties as a plain dict.

    Args:
        node: A node dict from the sketch graph payload (``nds``).

    Returns:
        The ``nodeProperties`` dict, or ``{}`` when absent/not a dict.
    """
    props = node.get("nodeProperties")
    return props if isinstance(props, dict) else {}


def _node_label(node: Dict[str, Any]) -> str:
    """Return a node's display label, falling back to its id."""
    props = _props_of(node)
    return str(
        props.get("full_name") or node.get("nodeLabel") or node.get("id") or "?"
    )


def _type_rank(node_type: Optional[str]) -> Tuple[int, str]:
    """Sort key placing known types first in fixed order, others after."""
    name = _canonical_type(node_type)
    if name in _TYPE_ORDER_LC:
        return (_TYPE_ORDER_LC.index(name), "")
    return (len(_TYPE_ORDER_LC), name)


def _node_sort_key(node: Dict[str, Any]) -> Tuple[int, str, str, str]:
    """Deterministic node ordering: type rank, label, id."""
    rank, other = _type_rank(node.get("nodeType"))
    return (rank, other, _node_label(node).lower(), str(node.get("id") or ""))


def _enrichment_allowed(value: Any) -> bool:
    """True when an enrichment_allowed prop value means allowed.

    Mirrors the enricher gate semantics: boolean true, the string
    "true", or 1 all count as allowed.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value == 1


def _partial_count(props: Dict[str, Any]) -> int:
    """Count uncompleted partial (masked) identifiers on a node.

    Partials live in the ``partial_phones`` / ``partial_emails``
    props as JSON strings (or already-parsed lists). Completed
    partials are not counted: reconciliation moves them out of
    these props into ``completed_partials``.
    """
    total = 0
    for key in ("partial_phones", "partial_emails"):
        raw = props.get(key)
        if isinstance(raw, list):
            total += len(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, list):
                total += len(parsed)
    return total


_YEAR_RE = re.compile(r"\b(1[89]\d\d|20\d\d)\b")


def _extract_year(value: Any) -> Optional[int]:
    """Extract the earliest plausible year (1800-2099) from a value.

    Args:
        value: A string, number, or list of them (e.g. an ISO date,
            a year range string, or a list of years).

    Returns:
        The smallest year found, or None.
    """
    years: List[int] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            year = _extract_year(item)
            if year is not None:
                years.append(year)
    elif isinstance(value, (int, float)) and 1800 <= int(value) <= 2099:
        years.append(int(value))
    elif isinstance(value, str):
        years.extend(int(m) for m in _YEAR_RE.findall(value))
    return min(years) if years else None


def _birth_year(props: Dict[str, Any]) -> Optional[int]:
    """Return a person's birth year from birth props, if known."""
    for key in ("birth_date", "birth_year", "dob"):
        year = _extract_year(props.get(key))
        if year is not None:
            return year
    return None


def _node_year(node: Dict[str, Any]) -> Optional[int]:
    """Earliest known year for a node, for the timeline layout.

    Checks birth props, address-year props, document date props,
    and finally the collected_at stamp.
    """
    props = _props_of(node)
    for key in (
        "birth_date", "birth_year", "dob",
        "years", "year", "address_years", "start_year", "from_year",
        "date", "published_date", "filing_date", "filed_date",
        "death_date", "death_year",
    ):
        year = _extract_year(props.get(key))
        if year is not None:
            return year
    return _extract_year(props.get("collected_at"))


def degree_size(degree: int, max_degree: int) -> int:
    """Scale a node size by edge degree, clamped to 14..44.

    Args:
        degree: The node's undirected edge count.
        max_degree: The largest degree in the graph.

    Returns:
        An integer node size between 14 and 44.
    """
    if max_degree <= 0:
        return 20
    size = 14 + round(30 * (degree / max_degree))
    return max(14, min(44, size))


# Generation delta for a RELATED_TO edge's ``relationship`` prop,
# which describes the TARGET's relationship to the SOURCE (see
# osint_common.fan_out_family). Positive = target is a younger
# generation (drawn below), negative = older (drawn above).
_KINSHIP_DELTAS: Dict[str, int] = {
    "parent": -1, "mother": -1, "father": -1, "parent-in-law": -1,
    "grandparent": -2, "grandmother": -2, "grandfather": -2,
    "aunt/uncle": -1, "aunt": -1, "uncle": -1,
    "child": 1, "son": 1, "daughter": 1, "child-in-law": 1,
    "grandchild": 2, "grandson": 2, "granddaughter": 2,
    "niece/nephew": 1, "niece": 1, "nephew": 1,
    "spouse": 0, "wife": 0, "husband": 0, "former spouse": 0,
    "partner": 0, "sibling": 0, "brother": 0, "sister": 0,
    "cousin": 0, "relative": 0, "family": 0,
}


def _kinship_delta(relationship: Any) -> int:
    """Generation offset implied by a relationship label (default 0)."""
    return _KINSHIP_DELTAS.get(str(relationship or "").strip().lower(), 0)


def _adjacency(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, List[Tuple[str, Dict[str, Any]]]]:
    """Undirected adjacency: node id -> [(neighbor id, edge), ...]."""
    valid = {str(n.get("id")) for n in nodes}
    adj: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for edge in edges:
        source, target = str(edge.get("source")), str(edge.get("target"))
        if source not in valid or target not in valid or source == target:
            continue
        adj[source].append((target, edge))
        adj[target].append((source, edge))
    return adj


def _grid_positions(
    ordered_ids: List[str], origin_x: float, origin_y: float,
    cell_w: float = 190.0, cell_h: float = 160.0,
) -> Dict[str, Tuple[float, float]]:
    """Place ids on a square-ish grid starting at the origin."""
    if not ordered_ids:
        return {}
    cols = math.ceil(math.sqrt(len(ordered_ids)))
    positions: Dict[str, Tuple[float, float]] = {}
    for index, node_id in enumerate(ordered_ids):
        row, col = divmod(index, cols)
        positions[node_id] = (origin_x + col * cell_w, origin_y + row * cell_h)
    return positions


def _layout_grid(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Simple grid sorted by type, then label."""
    ordered = sorted(nodes, key=_node_sort_key)
    return _grid_positions([str(n.get("id")) for n in ordered], 0.0, 0.0)


def _layout_clusters(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Group nodes by type into separated grid clusters.

    Types appear in the fixed _TYPE_ORDER (others alphabetical).
    Each cluster occupies a square region sized by sqrt(count);
    regions sit on a uniform grid pitched by the largest region.
    """
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        groups[str(node.get("nodeType") or "Other")].append(node)
    if not groups:
        return {}
    ordered_types = sorted(groups.keys(), key=_type_rank)
    # Region side per cluster: grid extent + padding.
    sides: Dict[str, float] = {}
    for node_type in ordered_types:
        cols = math.ceil(math.sqrt(len(groups[node_type])))
        sides[node_type] = cols * 190.0 + 160.0
    pitch = max(sides.values()) + 280.0
    region_cols = math.ceil(math.sqrt(len(ordered_types)))
    positions: Dict[str, Tuple[float, float]] = {}
    for index, node_type in enumerate(ordered_types):
        row, col = divmod(index, region_cols)
        origin_x, origin_y = col * pitch, row * pitch
        members = sorted(groups[node_type], key=_node_sort_key)
        positions.update(
            _grid_positions(
                [str(n.get("id")) for n in members], origin_x, origin_y
            )
        )
    return positions


def _primary_subject_ids(nodes: List[Dict[str, Any]]) -> List[str]:
    """Ids of Individuals marked primary_subject, in label order."""
    primaries = [
        n for n in nodes
        if _is_individual(n)
        and str(_props_of(n).get("investigation_role") or "").strip().lower()
        == "primary_subject"
    ]
    primaries.sort(key=_node_sort_key)
    return [str(n.get("id")) for n in primaries]


def _layout_radial(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, Tuple[float, float]]:
    """Primary subjects at center, neighbors on rings by BFS distance."""
    if not nodes:
        return {}
    node_by_id = {str(n.get("id")): n for n in nodes}
    adj = _adjacency(nodes, edges)
    centers = _primary_subject_ids(nodes)
    if not centers:
        # Fall back to the highest-degree node (label order breaks ties).
        centers = [
            max(
                node_by_id,
                key=lambda nid: (
                    len(adj.get(nid, [])),
                    _node_label(node_by_id[nid]).lower(),
                ),
            )
        ]
    distance: Dict[str, int] = {cid: 0 for cid in centers}
    queue: deque = deque(centers)
    while queue:
        current = queue.popleft()
        for neighbor, _edge in adj.get(current, []):
            if neighbor not in distance:
                distance[neighbor] = distance[current] + 1
                queue.append(neighbor)
    max_ring = max(distance.values(), default=0)
    rings: Dict[int, List[str]] = defaultdict(list)
    for node in nodes:
        nid = str(node.get("id"))
        rings[distance.get(nid, max_ring + 1)].append(nid)
    positions: Dict[str, Tuple[float, float]] = {}
    center_ids = sorted(rings.pop(0, []), key=lambda nid: _node_sort_key(node_by_id[nid]))
    if len(center_ids) == 1:
        positions[center_ids[0]] = (0.0, 0.0)
    else:
        for index, nid in enumerate(center_ids):
            angle = 2 * math.pi * index / len(center_ids)
            positions[nid] = (140.0 * math.cos(angle), 140.0 * math.sin(angle))
    for ring in sorted(rings):
        members = sorted(rings[ring], key=lambda nid: _node_sort_key(node_by_id[nid]))
        radius = 300.0 * ring
        offset = ring * 0.618  # golden-angle-ish rotation per ring
        for index, nid in enumerate(members):
            angle = offset + 2 * math.pi * index / len(members)
            positions[nid] = (radius * math.cos(angle), radius * math.sin(angle))
    return positions


def _layout_family_tree(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, Tuple[float, float]]:
    """Individuals in generation rows; other nodes clustered below.

    Generations come from a BFS out of the primary subjects over
    RELATED_TO edges, applying the kinship delta of each edge's
    ``relationship`` prop (parents above, children below, spouses
    and siblings on the same row). Individuals unreachable from a
    primary subject sit on the subject row. Non-Individual nodes
    form a type-sorted grid beneath the tree.
    """
    individuals = [n for n in nodes if _is_individual(n)]
    others = [n for n in nodes if not _is_individual(n)]
    positions: Dict[str, Tuple[float, float]] = {}
    if individuals:
        node_by_id = {str(n.get("id")): n for n in individuals}
        generation: Dict[str, int] = {}
        # Directed kinship adjacency among Individuals.
        kin: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
        for edge in edges:
            source, target = str(edge.get("source")), str(edge.get("target"))
            if source not in node_by_id or target not in node_by_id:
                continue
            if str(edge.get("label") or "").upper() != "RELATED_TO":
                continue
            props = edge.get("properties") or {}
            delta = _kinship_delta(props.get("relationship"))
            kin[source].append((target, delta))
            kin[target].append((source, -delta))
        seeds = _primary_subject_ids(individuals)
        if not seeds:
            seeds = [str(sorted(individuals, key=_node_sort_key)[0].get("id"))]
        queue: deque = deque()
        for seed in seeds:
            generation[seed] = 0
            queue.append(seed)
        while queue:
            current = queue.popleft()
            for neighbor, delta in kin.get(current, []):
                if neighbor not in generation:
                    generation[neighbor] = generation[current] + delta
                    queue.append(neighbor)
        for node in individuals:
            generation.setdefault(str(node.get("id")), 0)
        rows: Dict[int, List[str]] = defaultdict(list)
        for node in individuals:
            rows[generation[str(node.get("id"))]].append(str(node.get("id")))
        # Order rows outward from generation 0 so children line up
        # under their parents (and parents over their children).
        placed_x: Dict[str, float] = {}

        def row_order(ids: List[str], anchor_gen: int) -> List[str]:
            def key(nid: str) -> Tuple[float, str, str]:
                anchors = [
                    placed_x[other]
                    for other, _d in kin.get(nid, [])
                    if generation.get(other) == anchor_gen and other in placed_x
                ]
                anchor_x = sum(anchors) / len(anchors) if anchors else float("inf")
                return (anchor_x, _node_label(node_by_id[nid]).lower(), nid)

            return sorted(ids, key=key)

        ordered_gens = sorted(rows.keys(), key=lambda g: (abs(g), g))
        for gen in ordered_gens:
            anchor_gen = gen - 1 if gen > 0 else gen + 1 if gen < 0 else gen
            ids = row_order(rows[gen], anchor_gen)
            width = (len(ids) - 1) * 200.0
            for index, nid in enumerate(ids):
                x = index * 200.0 - width / 2.0
                placed_x[nid] = x
                positions[nid] = (x, gen * 220.0)
        max_gen = max(rows.keys()) if rows else 0
        below_y = (max_gen + 1) * 220.0 + 160.0
    else:
        below_y = 0.0
    if others:
        ordered = sorted(others, key=_node_sort_key)
        cols = max(1, math.ceil(math.sqrt(len(ordered))))
        width = (cols - 1) * 190.0
        for index, node in enumerate(ordered):
            row, col = divmod(index, cols)
            positions[str(node.get("id"))] = (
                col * 190.0 - width / 2.0,
                below_y + row * 160.0,
            )
    return positions


def _layout_timeline(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """X by earliest known year, Y by type row; undated nodes last."""
    dated: List[Tuple[int, Dict[str, Any]]] = []
    undated: List[Dict[str, Any]] = []
    for node in nodes:
        year = _node_year(node)
        if year is None:
            undated.append(node)
        else:
            dated.append((year, node))
    positions: Dict[str, Tuple[float, float]] = {}
    if not dated and not undated:
        return positions
    type_rows: Dict[str, int] = {}
    for node in sorted(nodes, key=_node_sort_key):
        node_type = str(node.get("nodeType") or "Other")
        if node_type not in type_rows:
            type_rows[node_type] = len(type_rows)
    min_year = min((year for year, _n in dated), default=0)
    max_x = 0.0
    cell_counts: Counter = Counter()
    for year, node in sorted(dated, key=lambda pair: (pair[0], _node_sort_key(pair[1]))):
        node_type = str(node.get("nodeType") or "Other")
        cell = (year, node_type)
        stagger = cell_counts[cell] * 46.0
        cell_counts[cell] += 1
        x = (year - min_year) * 130.0 + stagger
        max_x = max(max_x, x)
        positions[str(node.get("id"))] = (x, type_rows[node_type] * 170.0)
    undated_x = max_x + 320.0
    for node in sorted(undated, key=_node_sort_key):
        node_type = str(node.get("nodeType") or "Other")
        cell = ("undated", node_type)
        stagger = cell_counts[cell] * 46.0
        cell_counts[cell] += 1
        positions[str(node.get("id"))] = (
            undated_x + stagger,
            type_rows[node_type] * 170.0,
        )
    return positions


LAYOUTS = ("clusters", "family_tree", "radial", "timeline", "grid")


def compute_layout(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    layout: str,
) -> Dict[str, Tuple[float, float]]:
    """Compute deterministic (x, y) positions for every graph node.

    Args:
        nodes: Node dicts from the sketch graph payload (``nds``).
        edges: Edge dicts from the sketch graph payload (``rls``).
        layout: One of ``clusters``, ``family_tree``, ``radial``,
            ``timeline``, ``grid``.

    Returns:
        Mapping of node element id to (x, y) covering every node.

    Raises:
        ValueError: For an unknown layout name.
    """
    if layout == "clusters":
        return _layout_clusters(nodes)
    if layout == "family_tree":
        return _layout_family_tree(nodes, edges)
    if layout == "radial":
        return _layout_radial(nodes, edges)
    if layout == "timeline":
        return _layout_timeline(nodes)
    if layout == "grid":
        return _layout_grid(nodes)
    raise ValueError(
        f"unknown layout '{layout}'; valid layouts: {', '.join(LAYOUTS)}"
    )


def build_graph_summary(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    next_steps: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Compact graph summary for the assistant's system prompt.

    Covers type counts, per-Individual coverage (role, birth year,
    linked phones/emails/locations, photo, uncompleted partials),
    pending merge/contradiction counts when the next-steps data
    carries them, and the top 5 next steps. Capped at
    GRAPH_SUMMARY_MAX_CHARS.

    Args:
        nodes: Node dicts from the sketch graph payload (``nds``).
        edges: Edge dicts from the sketch graph payload (``rls``).
        next_steps: Steps from the review service, or None.

    Returns:
        The summary text (possibly truncated with an ellipsis note).
    """
    type_counts = Counter(str(n.get("nodeType") or "Other") for n in nodes)
    type_text = ", ".join(
        f"{name} {count}"
        for name, count in sorted(
            type_counts.items(), key=lambda pair: _type_rank(pair[0])
        )
    )
    lines = [
        f"Graph summary: {len(nodes)} nodes, {len(edges)} edges. "
        f"Types: {type_text or 'none'}."
    ]
    node_by_id = {str(n.get("id")): n for n in nodes}
    adj = _adjacency(nodes, edges)
    individuals = [n for n in nodes if _is_individual(n)]

    def individual_rank(node: Dict[str, Any]) -> Tuple[int, int, str]:
        role = str(_props_of(node).get("investigation_role") or "").strip().lower()
        role_rank = {"primary_subject": 0, "family_member": 1}.get(role, 2)
        degree = len(adj.get(str(node.get("id")), []))
        return (role_rank, -degree, _node_label(node).lower())

    individuals.sort(key=individual_rank)
    shown = individuals[:GRAPH_SUMMARY_MAX_INDIVIDUALS]
    if shown:
        lines.append(
            f"Individuals (showing {len(shown)} of {len(individuals)} — "
            "partial list; anyone not listed may still be in the graph, "
            "use search_nodes to check):"
        )
    # The most connected individuals regardless of role: a heavily
    # linked restricted person (e.g. a phone holder with a large
    # imported record) must never be invisible in this summary.
    by_degree = sorted(
        individuals,
        key=lambda n: (-len(adj.get(str(n.get("id")), [])), _node_label(n).lower()),
    )[:5]
    if by_degree:
        connected = ", ".join(
            f"{_node_label(n)} (degree {len(adj.get(str(n.get('id')), []))}, "
            f"{str(_props_of(n).get('investigation_role') or 'unspecified')})"
            for n in by_degree
        )
        lines.append(f"Most connected individuals: {connected}.")
    for node in shown:
        props = _props_of(node)
        role = str(props.get("investigation_role") or "unspecified")
        birth = _birth_year(props)
        linked = Counter(
            str(node_by_id[nid].get("nodeType") or "")
            for nid, _e in adj.get(str(node.get("id")), [])
            if nid in node_by_id
        )
        photo = bool(
            node.get("nodeImage")
            or props.get("photo_url")
            or props.get("photo")
            or props.get("image_url")
        )
        birth_text = f", b.{birth}" if birth else ""
        lines.append(
            f"- {_node_label(node)} [{role}{birth_text}] "
            f"phones:{linked.get('Phone', 0)} "
            f"emails:{linked.get('Email', 0)} "
            f"locations:{linked.get('Location', 0)} "
            f"photo:{'yes' if photo else 'no'} "
            f"partials:{_partial_count(props)}"
        )
    steps = next_steps or []
    pending_bits: List[str] = []
    for step in steps:
        kind = str(step.get("kind") or "")
        if kind == "review_merge_candidates" and step.get("count"):
            pending_bits.append(f"{step['count']} merge candidates pending")
        if kind == "resolve_contradictions" and step.get("count"):
            pending_bits.append(f"{step['count']} contradictions open")
    if pending_bits:
        lines.append("Pending review: " + "; ".join(pending_bits) + ".")
    if steps:
        lines.append(
            "Advisory next steps from the review engine (call "
            "get_next_steps for the full list). These are input to "
            "your own gap analysis, not an order: select tools by "
            "guidance fit to the investigator's goal and the data "
            "above, and depart from any step with a stated reason:"
        )
        for index, step in enumerate(steps[:5], start=1):
            title = (
                step.get("title")
                or step.get("detail")
                or step.get("kind")
                or "step"
            )
            enricher = step.get("enricher")
            suffix = f" (enricher: {enricher})" if enricher else ""
            lines.append(f"{index}. {_truncate(str(title), 160)}{suffix}")
    summary = "\n".join(lines)
    if len(summary) > GRAPH_SUMMARY_MAX_CHARS:
        summary = summary[:GRAPH_SUMMARY_MAX_CHARS] + "\n... (summary truncated)"
    return summary



def annotate_advisory_steps(
    steps: List[Dict[str, Any]],
    executed: List[Dict[str, Any]],
    guidance_by_name: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Annotate advisory next steps for guidance-based selection.

    Pure filtering/annotation over review-engine steps so the
    assistant selects from current data instead of executing a
    list mechanically:

    - launch steps whose (enricher, target) pair is settled in
      the run ledger move to the settled list — settled pairs
      are absolute and never actionable. Track J3 exception:
      a pair the ledger marks re-eligible ("new surname
      variant: X") stays actionable, carrying ``rerun_reason``
      so the assistant runs it knowing it searches the new
      surname;
    - surviving launch steps carry their enricher's guidance
      purpose + first when_to_use scenario so fit can be judged
      against the investigator's goal and the node's gaps
      without another round trip (full guidance stays available
      via ``get_enricher_guidance``);
    - non-launch steps (reviews, retries) pass through with
      ``advisory: True``.

    Args:
        steps: Compact step dicts (enricher/node_uuid keys for
            launch steps).
        executed: ``executed_summary`` rows (enricher +
            target_uuid).
        guidance_by_name: Enricher name → guidance dict (or
            compact index entry with purpose).

    Returns:
        ``(actionable, settled)`` step lists.
    """
    settled_pairs = {
        (str(row.get("enricher") or ""), str(row.get("target_uuid") or ""))
        for row in executed or []
    }
    reeligible_reasons = {
        (str(row.get("enricher") or ""), str(row.get("target_uuid") or "")): str(
            row.get("reeligible_reason") or ""
        )
        for row in executed or []
        if row.get("reeligible_reason")
    }
    actionable: List[Dict[str, Any]] = []
    settled: List[Dict[str, Any]] = []
    for step in steps or []:
        entry = dict(step)
        entry["advisory"] = True
        enricher = str(step.get("enricher") or "")
        target_uuid = str(step.get("node_uuid") or "")
        pair = (enricher, target_uuid)
        if enricher and pair in settled_pairs and pair not in reeligible_reasons:
            entry["settled"] = True
            entry["settled_reason"] = (
                "pair already executed (run ledger); settled pairs "
                "are absolute — never re-run"
            )
            settled.append(entry)
            continue
        entry["settled"] = False
        if pair in reeligible_reasons:
            entry["rerun_reason"] = reeligible_reasons[pair]
            entry["selection_hint"] = (
                "re-eligible rerun: "
                + reeligible_reasons[pair]
                + " — the prior run searched the earlier surname "
                "set only; run it when the new surname could "
                "hold records the goal needs"
            )
        if enricher:
            guidance = guidance_by_name.get(enricher) or {}
            if guidance.get("purpose"):
                entry["guidance_purpose"] = guidance["purpose"]
            when = guidance.get("when_to_use") or []
            if when:
                entry["guidance_when_to_use"] = when[0]
            entry["selection_hint"] = (
                "weigh guidance_purpose/when_to_use against the "
                "goal and the node's current gaps; run only if "
                "it fits, otherwise depart with a stated reason"
            )
        actionable.append(entry)
    return actionable, settled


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
                "List ALL enrichers as a compact selection index "
                "(name, input/output node types, one-line purpose, "
                "OPSEC posture, key requirement) — never truncated. "
                "Select tools by fit to the investigator's goal: "
                "filter by input_type for a node type, by category, "
                "or by query keywords (e.g. 'court records', "
                "'breach', 'photo'). Then call "
                "get_enricher_guidance for the full guidance of "
                "each candidate before running it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "input_type": {
                        "type": "string",
                        "description": "Node type the enricher must accept (Individual, Location, Phone, Email, Username, Website, Domain, Ip, Document, Image, CourtCase, Organization, ASN, CIDR, CryptoWallet)",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional registry category filter",
                    },
                    "query": {
                        "type": "string",
                        "description": "Optional keywords matched against name, purpose, and use cases",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_enricher_guidance",
            "description": (
                "Get the FULL guidance for one enricher by exact "
                "name: what it does, required inputs (node type "
                "and identifier requirements), expected outputs "
                "(node type, key data, relationship labels), when "
                "to use it, when not to use it / limitations, "
                "prerequisites (keys, host services, graph state), "
                "and OPSEC posture. Call this for each candidate "
                "from list_enrichers before deciding to run it, "
                "and whenever the investigator asks what a tool "
                "does or what it needs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "enricher_name": {
                        "type": "string",
                        "description": "Exact enricher name from list_enrichers",
                    }
                },
                "required": ["enricher_name"],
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
            "name": "search_nodes",
            "description": (
                "Search the active sketch for nodes by name or text: "
                "matches node labels, full names, aliases, phone "
                "numbers, and email addresses (case-insensitive "
                "substring). Returns matching nodes with their ids, "
                "types, roles, connection counts, and neighbors. Use "
                "this FIRST whenever the investigator names or tags a "
                "person or entity, and always before saying someone "
                "is not in the graph: the graph summary and get_graph "
                "are truncated on large sketches, so absence from "
                "them is not evidence of absence."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Name or text to search for, e.g. "
                            "'Charlene Cosby', 'Cosby', '841-4949'"
                        ),
                    },
                    "node_type": {
                        "type": "string",
                        "description": (
                            "Optional node type filter, e.g. "
                            "'Individual', 'Phone', 'Location'"
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_primary_subject",
            "description": (
                "Begin an investigation: create the subject's Individual "
                "node and designate it primary_subject (enrichment "
                "allowed) so enrichers can run on it. Use this when the "
                "sketch is empty or the person the user named has no "
                "node yet. Seed values must come ONLY from what the "
                "user stated — never invent a residence, age, phone, "
                "or email. If the user gave no residence, omit it. "
                "Extract EVERY identifying fact the user stated into "
                "the structured anchor arguments (middle_name, "
                "known_addresses, prior_cities, employment, "
                "descriptors, alternate_surnames, birth_date/age, "
                "phone, email): the "
                "verification gate checks candidates against these "
                "anchors, and facts left only in notes cannot "
                "prevent a wrong-person match. "
                "Alternate surnames (maiden/married/former names — "
                "'records under X', 'maiden name Y', 'formerly Z', "
                "'divorced, kept the name') go in "
                "alternate_surnames: people searches test every "
                "surname variant, so a subject whose records sit "
                "under a married name is found. "
                "Returns the new node_id and candidate enrichers to "
                "evaluate against the seed anchors and goal via "
                "get_enricher_guidance before running any of them. "
                "If a person "
                "with the same name already exists, that node is "
                "returned instead of creating a duplicate."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "full_name": {
                        "type": "string",
                        "description": "Subject's full name exactly as the user stated it",
                    },
                    "place_of_residence": {
                        "type": "string",
                        "description": "Residence as stated, e.g. 'Terre Haute, IN'; omit if unknown",
                    },
                    "city": {
                        "type": "string",
                        "description": "City of residence if stated separately",
                    },
                    "state": {
                        "type": "string",
                        "description": "State of residence if stated separately (e.g. IN)",
                    },
                    "birth_date": {
                        "type": "string",
                        "description": "Birth date if stated: YYYY, YYYY-MM, or YYYY-MM-DD",
                    },
                    "age": {
                        "type": "integer",
                        "description": "Age in years if stated",
                    },
                    "phone": {
                        "type": "string",
                        "description": "Known phone number if stated",
                    },
                    "email": {
                        "type": "string",
                        "description": "Known email address if stated",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Investigator context from the user's request (keep the prose here too)",
                    },
                    "middle_name": {
                        "type": "string",
                        "description": "Middle name or initial if stated (e.g. 'L' or 'Lynn'); a wrong middle initial rejects a candidate",
                    },
                    "known_addresses": {
                        "type": "array",
                        "description": "Every street address the user stated for the subject, most recent first",
                        "items": {
                            "type": "object",
                            "properties": {
                                "street": {"type": "string"},
                                "city": {"type": "string"},
                                "state": {"type": "string"},
                                "zip": {"type": "string"},
                                "period": {"type": "string", "description": "When they lived there, as stated"},
                            },
                        },
                    },
                    "prior_cities": {
                        "type": "array",
                        "description": "Cities/states the user said the subject previously lived in",
                        "items": {
                            "type": "object",
                            "properties": {
                                "city": {"type": "string"},
                                "state": {"type": "string"},
                                "period": {"type": "string"},
                            },
                        },
                    },
                    "employment": {
                        "type": "array",
                        "description": "Employers the user stated for the subject",
                        "items": {
                            "type": "object",
                            "properties": {
                                "employer": {"type": "string"},
                                "role": {"type": "string"},
                                "city": {"type": "string"},
                                "period": {"type": "string", "description": "Employment dates as stated"},
                            },
                        },
                    },
                    "descriptors": {
                        "type": "object",
                        "description": "Physical descriptors the user stated",
                        "properties": {
                            "sex": {"type": "string"},
                            "height": {"type": "string"},
                            "weight": {"type": "string"},
                            "ethnicity": {"type": "string"},
                        },
                    },
                    "alternate_surnames": {
                        "type": "array",
                        "description": (
                            "Alternate surnames the subject's records "
                            "may sit under: maiden name, married "
                            "name, former names. Extract from "
                            "statements like 'records under "
                            "Strickland', 'maiden name Kimberling', "
                            "'formerly X', 'divorced, kept the "
                            "name'. People searches test every "
                            "surname variant."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "surname": {"type": "string"},
                                "full_name": {"type": "string"},
                                "source_note": {
                                    "type": "string",
                                    "description": "The stated basis, e.g. 'divorced, kept married name'",
                                },
                            },
                            "required": ["surname"],
                        },
                    },
                },
                "required": ["full_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_node",
            "description": (
                "Create a node of any type in the active sketch "
                "(individual, location, phone, email, username, "
                "document, courtcase, socialaccount, website, "
                "organization, domain, ip, asn, cidr, cryptowallet, "
                "file, image). Use it to "
                "record entities the user states or tool results "
                "establish — never invent property values. For the "
                "investigation's subject use create_primary_subject "
                "instead. Pass role only for an individual the user's "
                "task targets (primary_subject) or identifies as "
                "family (family_member). If a node of the same type "
                "and label already exists it is returned instead of "
                "duplicated. An Individual who is a surname-variant "
                "duplicate of an existing subject (same first name, "
                "alternate surname tied to the subject) is REFUSED "
                "with a variant_duplicate/possible_variant result: "
                "call add_name_variant on the subject instead of "
                "creating a second person. Create a genuinely "
                "different same-first-name person only with "
                "distinct_person_evidence citing the distinction "
                "(different birth data, distinct identity)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_type": {
                        "type": "string",
                        "description": "Node type, e.g. individual, phone, location",
                    },
                    "label": {
                        "type": "string",
                        "description": "Node label (name, number, address, title)",
                    },
                    "properties": {
                        "type": "object",
                        "description": "Property names to values, only values stated by the user or shown in tool results",
                        "additionalProperties": True,
                    },
                    "role": {
                        "type": "string",
                        "description": "For individuals only: primary_subject, family_member, related_person, associate, witness, organization_contact, candidate_subject, secondary_subject",
                    },
                    "distinct_person_evidence": {
                        "type": "string",
                        "description": (
                            "For individuals only: cited evidence "
                            "that this person is genuinely different "
                            "from a same-first-name subject with an "
                            "alternate surname (different birth "
                            "data, distinct identity). Required to "
                            "create a possible surname variant as a "
                            "separate person."
                        ),
                    },
                },
                "required": ["node_type", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_relationship",
            "description": (
                "Connect two existing nodes with a labeled "
                "relationship (e.g. RELATED_TO, HAS_PHONE, LIVES_AT, "
                "HAS_EMAIL). Only create relationships the data "
                "supports; never assert a family relationship from "
                "co-occurrence alone."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source_node_id": {
                        "type": "string",
                        "description": "Graph element id of the source node",
                    },
                    "target_node_id": {
                        "type": "string",
                        "description": "Graph element id of the target node",
                    },
                    "label": {
                        "type": "string",
                        "description": "Relationship label in UPPER_SNAKE_CASE",
                    },
                },
                "required": ["source_node_id", "target_node_id", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "exclude_candidate",
            "description": (
                "Exclude a wrong-person candidate: when the user "
                "says a matched person is NOT the subject (wrong "
                "individual, namesake, wrong city/person), call "
                "this with that person's node_id. It records a "
                "fingerprint so the verification gate blocks that "
                "person permanently, and soft-deletes the "
                "candidate plus nodes sourced only from its "
                "fan-out (restorable). Never exclude the primary "
                "subject. After excluding, re-run people-search "
                "enrichers on the subject."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the wrong-person Individual",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why this is the wrong person, in the user's terms",
                    },
                },
                "required": ["node_id", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_sketch",
            "description": (
                "Create a new sketch in this investigation and make "
                "it the active sketch for tools. ONLY when the "
                "investigation has no sketch yet, or when the user "
                "explicitly asks to start a fresh/new sketch (then "
                "set investigator_requested_new=true). When a sketch "
                "already exists, work in it: seed the subject with "
                "create_primary_subject in the CURRENT sketch — "
                "never create a second sketch to investigate a "
                "person."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Sketch title, e.g. 'Kenny Ingram investigation'",
                    },
                    "description": {
                        "type": "string",
                        "description": "What this sketch investigates",
                    },
                    "investigator_requested_new": {
                        "type": "boolean",
                        "description": (
                            "True ONLY when the investigator "
                            "explicitly asked for a new/fresh "
                            "sketch. Required to create a sketch "
                            "when one already exists."
                        ),
                    },
                },
                "required": ["title"],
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
            "name": "resolve_all_merges",
            "description": (
                "Sketch-wide duplicate check: run merge resolution "
                "for EVERY person in the active sketch (authorized "
                "subjects and family first). Matches become merge "
                "candidates for the investigator to approve in the "
                "Review tab — this tool never merges or deletes "
                "anything itself. Use it when the user asks to find "
                "or clean up duplicates across the whole sketch, or "
                "after a large enrichment fan-out. Returns counts "
                "of people checked and candidates created/existing."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_merge_candidates",
            "description": (
                "List pending merge candidates in the active sketch "
                "with their evidence (matching/conflicting "
                "identifiers, marriage-license links, confidence). "
                "Use this before deciding a merge, and whenever the "
                "user asks what duplicates await approval."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decide_merge_candidate",
            "description": (
                "Approve or reject one pending merge candidate by "
                "id (from list_merge_candidates). ONLY call this "
                "when the investigator has explicitly approved or "
                "rejected that specific merge in this conversation "
                "— never decide on your own judgment. Approval "
                "executes the merge immediately (properties, "
                "relationships, and observations transfer; the "
                "duplicate node is soft-deleted with a snapshot). "
                "Returns the execution outcome."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "candidate_id": {
                        "type": "string",
                        "description": "Merge candidate id from list_merge_candidates",
                    },
                    "approve": {
                        "type": "boolean",
                        "description": "True to approve and execute, False to reject",
                    },
                },
                "required": ["candidate_id", "approve"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "geocode_all_addresses",
            "description": (
                "Sketch-wide: launch geocoding for every Location "
                "node that lacks latitude/longitude, adding "
                "coordinates (with precision and source) to each "
                "address. Addresses that already have coordinates "
                "are skipped. Returns launched/skipped counts; the "
                "jobs run in the background and appear in the "
                "Activity panel."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "derive_name_variants",
            "description": (
                "Sketch-wide: derive surname variants (maiden/"
                "married/former names) from marriage-license and "
                "dissolution/divorce evidence already in the "
                "graph, adding each supported variant to the "
                "subject node with its citation. New variants "
                "re-eligible name-searching enrichers (TPS, "
                "ThatsThem, MyCase, ...) for those subjects — "
                "they appear as next steps labeled 'new surname "
                "variant: X'. Returns scanned/updated counts "
                "and per-person derivations. Run this when a "
                "subject's records may sit under another surname "
                "and marriage/divorce evidence is in the graph."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_name_variant",
            "description": (
                "Add an alternate surname (maiden, married, or "
                "former name) to an EXISTING subject node as a "
                "name variant. Use this whenever a candidate, "
                "lead, or user reference shares an authorized "
                "subject's first name (and middle initial when "
                "present) under a different surname: that is a "
                "possible name variant of the subject, NOT a new "
                "person. Adding the variant makes name-searching "
                "enrichers test that surname and re-eligibles "
                "settled name-searching tools under the "
                "surname-variant exception; the result lists the "
                "re-eligible enrichers to run on the subject. "
                "Never create a new Individual for an alternate "
                "surname of an existing subject."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "Graph element id of the existing subject Individual",
                    },
                    "surname": {
                        "type": "string",
                        "description": "The alternate surname to add, e.g. 'Strickland'",
                    },
                    "provenance": {
                        "type": "string",
                        "description": (
                            "Where the surname was observed: "
                            "candidate_observed (a candidate/lead "
                            "carried it), investigator_stated (the "
                            "user said records sit under it), "
                            "marriage_license, court_record, "
                            "dissolution, obituary, "
                            "maiden_name_record, or other"
                        ),
                    },
                    "citation": {
                        "type": "string",
                        "description": "Evidence citation for the variant (record, license/case number, or the user's statement)",
                    },
                    "full_name": {
                        "type": "string",
                        "description": "Full alternate name form when known, e.g. 'Racheal N Strickland'",
                    },
                    "source_url": {
                        "type": "string",
                        "description": "Source record URL when one exists",
                    },
                },
                "required": ["node_id", "surname"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "capture_imagery_all",
            "description": (
                "Sketch-wide: capture map imagery (satellite "
                "overhead, map overhead, and Street View) for "
                "every Location with a street address, stored as "
                "Image nodes linked to the address. Addresses that "
                "already have all three imagery kinds are skipped; "
                "missing coordinates are geocoded first. Returns "
                "launched/skipped counts; jobs run in the "
                "background."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dedup_partials",
            "description": (
                "Sketch-wide partial-data reconciliation: fuller "
                "addresses/phones/emails absorb masked or duplicate "
                "lesser forms as evidence (a partial address like "
                "'1501 xxx xxx' matching a known '1501 5th Ave' "
                "becomes evidence on the full address, never a "
                "second node), completable partials are completed, "
                "and affected people's properties are resynced. "
                "Ambiguous partials (consistent with two different "
                "fulls) are reported, never guessed. Person merges "
                "are NOT performed — use resolve_all_merges for "
                "people. Defaults to a dry run that only reports "
                "the plan; pass dry_run=false to apply (lesser "
                "nodes are soft-deleted with evidence retained)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dry_run": {
                        "type": "boolean",
                        "description": (
                            "True (default) reports the plan without "
                            "writing; false applies it"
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
            "name": "resync_properties",
            "description": (
                "Recompute every person's derived properties from "
                "the graph: current address (latest residence "
                "period), past addresses, phones, emails, "
                "usernames, and name variants from linked nodes "
                "and observations. Investigator-seeded identity "
                "values are never overwritten — disagreements "
                "surface as seed conflicts. Use when node "
                "properties look stale next to the graph. No "
                "nodes are merged or deleted."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_sketch",
            "description": (
                "Produce a structured export of the active sketch: "
                "entities grouped by type (people, phones, "
                "emails, usernames, locations, documents, images, "
                "court cases) with key fields and provenance, "
                "plus all relationships. Returns per-type counts "
                "and a download URL the investigator can open to "
                "save the file (JSON, or a CSV zip with one CSV "
                "per type when format=csv)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "format": {
                        "type": "string",
                        "description": "'json' (default) or 'csv' (zip of per-type CSVs)",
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
                "Run a named enricher on a node immediately (no "
                "confirmation needed). Individual targets must be "
                "marked investigation_role=primary_subject or "
                "family_member with enrichment_allowed=true; if the "
                "gate blocks you and the user's task implies "
                "investigating that person, promote them with "
                "set_investigation_role and retry. Identifier "
                "targets (Phone, Email, Username, Location) are "
                "authorized through their owner: a subject's or "
                "family member's phone/email can be enriched "
                "directly, as can an orphan identifier with no "
                "owner in the graph yet. Check "
                "list_enrichers first for the exact name and accepted "
                "node type. Runs may take minutes; a 'running' result "
                "means the task is still going — continue with other "
                "steps and report it as running. No-rerun rule: a "
                "tool that already executed on a node (any status) "
                "returns already_executed and can never run again "
                "from chat; check get_next_steps' executed list "
                "before calling. One exception: when the executed "
                "list or a next step marks the pair re-eligible "
                "('new surname variant: X'), the rerun is "
                "permitted and searches the new surname."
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
                            "Accepted for compatibility and ignored; "
                            "enrichment runs immediately"
                        ),
                    },
                    "force": {
                        "type": "boolean",
                        "description": (
                            "Ignored. Executed pairs never re-run "
                            "from chat (no-rerun rule): a tool that "
                            "already executed on this node returns "
                            "already_executed. A failed job can be "
                            "retried only by the investigator in "
                            "the UI."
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
            "name": "run_enrichers",
            "description": (
                "Run up to 8 enrichments in one call, executed "
                "sequentially and immediately. Use this to pursue a "
                "goal across several people or sources at once (for "
                "example people-search enrichers on a subject and "
                "their family members). Each run is gated like "
                "run_enricher; per-run results and summary counts "
                "are returned."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "runs": {
                        "type": "array",
                        "description": "Enrichments to run (max 8)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "enricher_name": {"type": "string"},
                                "node_id": {"type": "string"},
                                "force": {
                                    "type": "boolean",
                                    "description": (
                                        "Ignored: executed pairs "
                                        "never re-run from chat "
                                        "(no-rerun rule)."
                                    ),
                                },
                            },
                            "required": ["enricher_name", "node_id"],
                        },
                    }
                },
                "required": ["runs"],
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
                "Each contradiction carries a stable key plus any "
                "persisted AI review and resolution state. Read-only."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "review_contradictions",
            "description": (
                "AI-review contradictions immediately (no confirmation "
                "needed): assembles the evidence deterministically and "
                "produces a verdict per contradiction (accept a value, "
                "same/different person, or ambiguous) with a "
                "recommended action. Pass a contradiction key (from "
                "find_contradictions) to review one, or omit it to "
                "review all new/changed contradictions (up to 20). "
                "Reviews never change graph data; apply a resolution "
                "with resolve_contradiction when the investigator "
                "directs it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": (
                            "Contradiction key from find_contradictions; "
                            "omit to review all"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_contradiction",
            "description": (
                "Resolve one contradiction immediately when the "
                "investigator directs it: accept_value sets the node "
                "property to the accepted value (losing values stay "
                "in the observation record), propose_merge creates a "
                "merge candidate for the pair, mark_distinct "
                "annotates both people as distinct persons. Every "
                "resolution is audit-logged; report exactly what "
                "was applied."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Contradiction key from find_contradictions",
                    },
                    "action": {
                        "type": "string",
                        "enum": [
                            "accept_value",
                            "propose_merge",
                            "mark_distinct",
                        ],
                        "description": "Resolution to apply",
                    },
                    "value": {
                        "type": "string",
                        "description": (
                            "For accept_value: the conflicting value "
                            "to accept, verbatim"
                        ),
                    },
                },
                "required": ["key", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_next_steps",
            "description": (
                "Get the review engine's advisory next steps for "
                "this sketch: unenriched subjects, failed jobs, "
                "pending merge candidates, contradictions, "
                "promotable leads, and missing identifiers. "
                "Advisory input, not an order: weigh each step "
                "against the investigator's goal, the current "
                "graph data, and the enricher's guidance "
                "(get_enricher_guidance); run the steps that fit "
                "your gap analysis with run_enricher/"
                "run_enrichers, depart from the rest with a "
                "stated reason, and never run a step merely "
                "because it is listed. Steps carry guidance "
                "purpose annotations and settled pairs are "
                "filtered out (see settled_steps). Read-only "
                "itself."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_next_steps",
            "description": (
                "Alias of get_next_steps: advisory next steps to "
                "weigh against the goal, current graph data, and "
                "enricher guidance — not a run list. Read-only "
                "itself."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_relationships",
            "description": (
                "Find review items about connections between people. "
                "Returns two lists: relationship_suggestions "
                "(co-residence at a shared address with overlapping "
                "or unknown residence periods — the only pairs that "
                "may earn a direct edge) and shared_identifiers "
                "(phones/emails/etc. linked to 2+ people, each with "
                "a temporal verdict: temporal_overlap = possible "
                "connection needing review, non_overlapping = "
                "sequential use / number reuse, temporal_unknown = "
                "timelines incomplete). A shared phone or email "
                "never justifies a direct person-to-person edge — "
                "the connection shows through the identifier node. "
                "Read-only."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "accept_relationship_suggestion",
            "description": (
                "Accept a co-residence relationship suggestion "
                "immediately (no confirmation needed): creates the "
                "edge with the proposed label (or your chosen "
                "label) classified as reported (unverified). The "
                "edge is an addition, not a removal; report it in "
                "your answer as reported, never as a verified fact. "
                "Shared phones/emails are not acceptable here — "
                "they never become direct edges."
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
                    "label": {
                        "type": "string",
                        "description": (
                            "Optional UPPER_SNAKE edge label override "
                            "(e.g. RELATED_TO, ROOMMATE_OF); defaults "
                            "to the suggestion's proposed label"
                        ),
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "Accepted for compatibility and ignored; "
                            "the suggestion applies immediately"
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
                "Set an Individual's investigation role immediately "
                "(no confirmation needed). Roles: primary_subject and "
                "family_member (authorized investigation targets; "
                "enable enrichment), related_person, associate, "
                "witness, organization_contact, candidate_subject, "
                "secondary_subject (all keep enrichment disabled). "
                "Promote people the data identifies as family of a "
                "subject to family_member while carrying out the "
                "user's task; promote to primary_subject when the "
                "user's task is to investigate that person. Always "
                "report promotions in your answer."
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
                            "Accepted for compatibility and ignored; "
                            "the role change applies immediately"
                        ),
                    },
                },
                "required": ["node_id", "role"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "organize_graph",
            "description": (
                "Reorganize the whole sketch layout immediately. "
                "Layouts: clusters (grouped by node type), "
                "family_tree (generations: parents above, children "
                "below, spouses side by side), radial (primary "
                "subjects at center, rings by distance), timeline "
                "(x by earliest known year, rows by type), grid "
                "(plain sorted grid). Use family_tree for family "
                "questions, radial to see connections around a "
                "subject, clusters for an overview."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "layout": {
                        "type": "string",
                        "enum": [
                            "clusters", "family_tree", "radial",
                            "timeline", "grid",
                        ],
                        "description": "Layout to apply to the sketch",
                    }
                },
                "required": ["layout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "style_nodes",
            "description": (
                "Restyle node colors, icons, and sizes immediately "
                "so the graph is easier to read. Modes: by_type "
                "(color + icon per node type), by_role (Individuals "
                "colored by investigation role: primary subjects "
                "stand out, restricted people recede), by_degree "
                "(size scaled by connection count). Optionally "
                "limit to specific node_ids."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["by_type", "by_role", "by_degree"],
                        "description": "Styling mode",
                    },
                    "node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Graph element ids to style; omit to "
                            "style every node"
                        ),
                    },
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_collection",
            "description": (
                "Create a collection (a named grouping of nodes) in "
                "the sketch immediately. Members can be given as "
                "explicit node_ids, or selected by node_type (e.g. "
                "all Phone nodes) and/or investigation role (e.g. "
                "all family_member Individuals). Collections only "
                "organize; they never change investigative data."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Collection name",
                    },
                    "node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Graph element ids to add as members",
                    },
                    "node_type": {
                        "type": "string",
                        "description": (
                            "Add every node of this type (Individual, "
                            "Phone, Email, Location, Document, ...)"
                        ),
                    },
                    "role": {
                        "type": "string",
                        "description": (
                            "Add every Individual with this "
                            "investigation_role"
                        ),
                    },
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_analysis",
            "description": (
                "Create a new AI-written analysis document for this "
                "investigation from the current sketch data. Each "
                "call creates a fresh analysis. Use it when the "
                "user asks for an analysis, report, or write-up of "
                "what the graph shows."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Optional analysis title",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_dossier",
            "description": (
                "Build a new LLM dossier version for one person in "
                "this sketch and save it in Analyses. The dossier "
                "combines deterministic cited facts from the sketch "
                "with a citation-validated LLM analytic layer "
                "(summary, theories, connection hypotheses). "
                "USER-INITIATED ONLY: call this ONLY when the "
                "investigator explicitly asks to build/generate a "
                "dossier, profile, or report document for a person. "
                "Never call it proactively, never as a post-"
                "enrichment step, and never to answer a general "
                "question (use get_graph/search_nodes for those). "
                "Pass the investigator's exact request wording in "
                "investigator_request; the tool refuses without "
                "dossier-related wording. Each call creates a new "
                "version; no graph edges are created."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "investigator_request": {
                        "type": "string",
                        "description": "The investigator's exact request wording asking for the dossier/profile/report",
                    },
                    "subject_name": {
                        "type": "string",
                        "description": "Person to profile, as named by the investigator; omit for the primary subject",
                    },
                    "subject_id": {
                        "type": "string",
                        "description": "Graph element id of the subject, if already known",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional dossier title",
                    },
                },
                "required": ["investigator_request"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_to_obsidian",
            "description": (
                "Export this sketch to Obsidian vault-format notes "
                "(one Markdown note per entity with provenance, "
                "wikilinked relationships, plus an index note). "
                "One-way export; re-exporting preserves hand-written "
                "note content outside the flowsint markers. Use it "
                "when the user asks to export to Obsidian or wants "
                "the investigation as vault notes. Returns notes "
                "written, filename collisions, and either a zip "
                "download path (mode=zip) or the server folder "
                "(mode=path)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["zip", "path"],
                        "description": (
                            "zip = downloadable archive (default); "
                            "path = write under the server exports root"
                        ),
                    },
                    "subdir": {
                        "type": "string",
                        "description": (
                            "Optional exports-root subdirectory for "
                            "path mode (defaults to the sketch name)"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_nodes",
            "description": (
                "Remove nodes from the sketch. TWO-STEP — removal is "
                "the one action that requires investigator "
                "confirmation: call first with approved=false to "
                "get a proposal listing exactly what would be "
                "removed, show it to the user, and only call again "
                "with approved=true after the user explicitly "
                "confirms. Never delete on your own initiative."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Graph element ids to remove",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "true only after the user explicitly "
                            "confirmed this exact removal"
                        ),
                    },
                },
                "required": ["node_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_relationships",
            "description": (
                "Remove relationships (edges) from the sketch. "
                "TWO-STEP like delete_nodes: call first with "
                "approved=false for a proposal, show it to the "
                "user, and only call with approved=true after "
                "explicit confirmation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relationship_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Graph element ids of edges to remove",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": (
                            "true only after the user explicitly "
                            "confirmed this exact removal"
                        ),
                    },
                },
                "required": ["relationship_ids"],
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
        """System-prompt context: active sketch + compact graph summary.

        The summary (type counts, per-Individual coverage, pending
        review counts, top next steps) lets the assistant reason
        about gaps and suggest concrete actions without a get_graph
        round-trip. Summary building is best-effort: any failure
        degrades to the plain sketch paragraph, never breaks chat.
        """
        sketch_id = self.resolve_sketch()
        if not sketch_id:
            return (
                "No sketch exists yet in this investigation. Call "
                "create_sketch to open one, then create_primary_subject "
                "to seed the subject, then run people-search enrichers "
                "on the returned node_id. Until a sketch exists, the "
                "graph tools report that no sketch is available."
            )
        graph: Optional[Dict[str, Any]] = None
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
        base = (
            f"Tools operate on sketch {sketch_id}.{count}{extra} Only ever "
            "operate on this sketch. Connection model: two people are "
            "never linked directly just because they share a phone, "
            "email, or username — each links to the identifier node "
            "and the connection shows through it. A shared identifier "
            "implies a possible connection only when the reported "
            "timelines overlap (temporal_overlap); sequential holders "
            "are number reuse, noted but not a connection. Use "
            "suggest_relationships to see shared-identifier verdicts "
            "and co-residence suggestions."
        )
        if n_nodes == 0:
            base += (
                " The sketch is EMPTY. Do NOT call create_sketch — "
                "this sketch already exists and is where the "
                "investigator is working. To begin the "
                "investigation, call create_primary_subject with "
                "the subject's name and any residence the user "
                "stated, then select the first enrichers from the "
                "seed data just recorded: read the seed anchors, "
                "list enrichers for the subject's node type, "
                "compare guidance against the goal and the "
                "anchors, and run the best-fitting tools with a "
                "stated rationale (advisory next steps may inform, "
                "never dictate, that choice). You CAN create nodes "
                "— never tell the user a node must exist before "
                "you can act."
            )
        if graph is None:
            return base
        try:
            steps: Optional[List[Dict[str, Any]]] = None
            try:
                steps = self._review_service().suggest_next_steps(
                    UUID(sketch_id), self._user_id
                )
            except Exception:
                steps = None  # next steps are a bonus, not a requirement
            summary = build_graph_summary(
                graph.get("nds", []), graph.get("rls", []), steps
            )
            # Cleaned primary-subject fact table + temporal
            # verdicts + explicit ALREADY RUN/ELIGIBLE lists
            # (input_cleaning): deterministic presentation so the
            # model reasons over explicit facts instead of
            # computing timelines or recalling ledger state.
            # Best-effort; failure leaves the summary unchanged.
            try:
                from flowsint_core.core.llm.input_cleaning import (
                    graph_context_block,
                )
                from flowsint_core.core.services.run_ledger import (
                    executed_summary,
                )

                ledger, _aliases, ledger_nodes = self._run_ledger()
                executed = executed_summary(ledger, ledger_nodes)
                eligible = sorted({
                    str(step.get("enricher"))
                    for step in (steps or [])
                    if step.get("enricher")
                })
                block = graph_context_block(
                    graph.get("nds", []), graph.get("rls", []),
                    executed, eligible,
                )
                if block:
                    summary = summary + "\n\n" + block[:4000]
            except Exception:
                pass
            return base + "\n\n" + summary
        except Exception:
            return base

    # -- internal helpers --------------------------------------------------

    def _sketch_service(self):
        from flowsint_core.core.services import create_sketch_service

        return create_sketch_service(self._db)

    def _require_sketch(self) -> str:
        sketch_id = self.resolve_sketch()
        if not sketch_id:
            raise ValueError(
                "no sketch available in this investigation; "
                "call create_sketch first"
            )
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
        # Rank before capping so truncation keeps subjects, family,
        # and the most connected nodes instead of arbitrary graph
        # order (which hid high-degree restricted people entirely).
        adj = _adjacency(nodes, edges)

        def node_rank(node: Dict[str, Any]) -> Tuple[int, int, int, str]:
            role = str(
                _props_of(node).get("investigation_role") or ""
            ).strip().lower()
            role_rank = {"primary_subject": 0, "family_member": 1}.get(role, 2)
            degree = len(adj.get(str(node.get("id")), []))
            return (
                _type_rank(str(node.get("nodeType") or "Other")),
                role_rank,
                -degree,
                _node_label(node).lower(),
            )

        ranked_nodes = sorted(nodes, key=node_rank)
        node_summaries = []
        for node in ranked_nodes[:MAX_GRAPH_NODES]:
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
            "note": (
                "Node list is ranked (subjects, family, most connected) "
                "and capped; nodes not listed may still exist. Use "
                "search_nodes to find a specific person or entity."
                if len(nodes) > MAX_GRAPH_NODES
                else "Complete node list."
            ),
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

    def list_enrichers(
        self,
        input_type: Optional[str] = None,
        category: Optional[str] = None,
        query: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Compact selection index over the full enricher catalog.

        Every matching enricher is returned (no truncation): name,
        input/output node types, purpose, OPSEC posture, and key
        requirement — enough to select by fit to the goal. Full
        per-tool guidance comes from ``get_enricher_guidance``.

        Args:
            input_type: Node type the enricher must accept.
            category: Registry category filter.
            query: Keywords matched (all terms) against name,
                purpose, category, and guidance use cases.

        Returns:
            Count, total catalog size, and the index entries.
        """
        from .enricher_guidance import compact_index_entry, guidance_for

        terms = [
            t for t in re.split(r"\s+", str(query or "").strip().lower()) if t
        ]
        items: List[Dict[str, Any]] = []
        for entry in self._enricher_catalog:
            if input_type:
                entry_input = str(
                    (entry.get("inputs") or {}).get("type") or ""
                )
                if entry_input.lower() != input_type.strip().lower():
                    continue
            if category and str(entry.get("category") or "").lower() != (
                category.strip().lower()
            ):
                continue
            if terms:
                guidance = guidance_for(str(entry.get("name") or ""), entry)
                haystack = " ".join(
                    [
                        str(entry.get("name") or ""),
                        str(entry.get("category") or ""),
                        guidance["purpose"],
                        " ".join(guidance["when_to_use"]),
                        " ".join(
                            guidance["expected_outputs"]["key_data"]
                        ),
                    ]
                ).lower()
                if not all(term in haystack for term in terms):
                    continue
            items.append(compact_index_entry(entry))
        items.sort(key=lambda e: str(e.get("name") or ""))
        return {
            "count": len(items),
            "total_available": len(self._enricher_catalog),
            "enrichers": items,
            "note": (
                "Compact index for selection. Call "
                "get_enricher_guidance(enricher_name) for full "
                "guidance (required inputs, expected outputs, "
                "when to use / not use, prerequisites) before "
                "running a tool."
            ),
        }

    def get_enricher_guidance(self, enricher_name: str) -> Dict[str, Any]:
        """Full guidance for one enricher, untruncated.

        Args:
            enricher_name: Exact registry enricher name.

        Returns:
            The guidance dict plus registry description and the
            parameter summary (names/types/required/defaults —
            never key values).

        Raises:
            ValueError: Unknown enricher name (with close-match
                suggestions when the catalog has any).
        """
        from .enricher_guidance import guidance_for

        wanted = str(enricher_name or "").strip()
        meta = next(
            (
                e
                for e in self._enricher_catalog
                if str(e.get("name") or "").lower() == wanted.lower()
            ),
            None,
        )
        if meta is None:
            suggestions = [
                str(e.get("name"))
                for e in self._enricher_catalog
                if wanted.lower() in str(e.get("name") or "").lower()
            ][:5]
            hint = (
                f" Close matches: {', '.join(suggestions)}."
                if suggestions
                else " Use list_enrichers to see exact names."
            )
            raise ValueError(f"unknown enricher '{enricher_name}'.{hint}")
        name = str(meta.get("name"))
        params = [
            {
                "name": p.get("name"),
                "type": p.get("type"),
                "required": bool(p.get("required", False)),
                "default": p.get("default"),
                "description": p.get("description"),
            }
            for p in meta.get("params_schema") or []
            if isinstance(p, dict)
        ]
        return {
            "enricher": name,
            "guidance": guidance_for(name, meta),
            "description": meta.get("description"),
            "params": params,
            "run_with": (
                "run_enricher(enricher_name, node_id) or "
                "run_enrichers for a batch; the run ledger refuses "
                "settled enricher/target pairs server-side"
            ),
        }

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

    def search_nodes(
        self, query: str, node_type: Optional[str] = None
    ) -> Dict[str, Any]:
        """Find nodes by name/text across the whole sketch (no truncation).

        The graph summary and get_graph cap their node lists, so on a
        large sketch a person can be present yet invisible to both.
        This search scans every node: label, full_name, aliases, and
        (for Phone/Email nodes) the identifier itself. Matches rank
        exact label, then label prefix, then substring, then degree.
        """
        graph = self._get_graph_raw()
        nodes = graph.get("nds", [])
        edges = graph.get("rls", [])
        needle = re.sub(r"\s+", " ", str(query or "").strip().lower())
        if not needle:
            raise ValueError("search query must not be empty")
        needle_digits = re.sub(r"\D", "", needle)
        node_by_id = {str(n.get("id")): n for n in nodes}
        adj = _adjacency(nodes, edges)

        def match_rank(node: Dict[str, Any]) -> Optional[int]:
            props = _props_of(node)
            label = _node_label(node).lower()
            names = [label]
            full_name = str(props.get("full_name") or "").lower()
            if full_name:
                names.append(full_name)
            for alias in props.get("aliases") or []:
                names.append(str(alias).lower())
            for name in names:
                if name == needle:
                    return 0
            for name in names:
                if name.startswith(needle):
                    return 1
            for name in names:
                if needle in name:
                    return 2
            if needle_digits and len(needle_digits) >= 4:
                digits = re.sub(r"\D", "", label)
                if needle_digits in digits:
                    return 2
            return None

        scored: List[Tuple[int, int, str, Dict[str, Any]]] = []
        for node in nodes:
            if node_type and str(node.get("nodeType") or "").lower() != (
                node_type.strip().lower()
            ):
                continue
            rank = match_rank(node)
            if rank is None:
                continue
            degree = len(adj.get(str(node.get("id")), []))
            scored.append((rank, -degree, _node_label(node).lower(), node))
        scored.sort(key=lambda item: (item[0], item[1], item[2]))

        matches: List[Dict[str, Any]] = []
        for _rank, neg_degree, _label, node in scored[:20]:
            props = _props_of(node)
            neighbors: List[str] = []
            for nid, edge in adj.get(str(node.get("id")), [])[:12]:
                neighbor = node_by_id.get(nid)
                if neighbor is None:
                    continue
                edge_label = edge.get("label") or edge.get("type") or "?"
                neighbors.append(f"{edge_label}: {_node_label(neighbor)}")
            entry: Dict[str, Any] = {
                "id": node.get("id"),
                "type": node.get("nodeType"),
                "label": _node_label(node),
                "degree": -neg_degree,
                "neighbors": neighbors,
            }
            role = props.get("investigation_role")
            if role:
                entry["investigation_role"] = role
            birth = _birth_year(props)
            if birth:
                entry["birth_year"] = birth
            for key in (
                "holder_kind",
                "temporal_relevance",
                "temporal_basis",
                "source",
                "collected_at",
            ):
                if props.get(key):
                    entry[key] = _truncate(str(props[key]), 200)
            matches.append(entry)
        return {
            "query": query,
            "total_matches": len(scored),
            "matches": matches,
            "note": (
                "Search covered every node in the sketch. "
                + (
                    "No node matches: the person/entity is not in this "
                    "sketch under that name."
                    if not scored
                    else "Use get_node with a match id for full properties."
                )
            ),
        }

    # -- creation tools (investigation start) ------------------------------
    #
    # The assistant can begin an investigation from an empty sketch:
    # create_sketch opens a sketch, create_primary_subject seeds and
    # designates the subject, create_node / create_relationship build
    # the graph. Creation is duplicate-guarded (same type + normalized
    # label returns the existing node) and seed facts come only from
    # structured arguments the investigator stated — authorization
    # properties still change only through the subject service.

    _CREATION_NODE_TYPES = {
        "individual", "location", "phone", "email", "username",
        "document", "courtcase", "socialaccount", "website",
        "organization", "domain", "ip", "file", "image",
        # Network/crypto seed types: without these the assistant
        # could run asn/cidr/wallet enrichers only on nodes some
        # other enricher happened to create first.
        "asn", "cidr", "cryptowallet",
    }
    # Primary identifier property seeded from the label for the
    # network/crypto types, whose enrichers read the typed field
    # (asn_str/network/address), not the display label.
    _CREATION_PRIMARY_FIELDS = {
        "asn": "asn_str",
        "cidr": "network",
        "cryptowallet": "address",
    }
    _PEOPLE_SEARCH_ENRICHERS = (
        "individual_to_tps",
        "individual_to_thatsthem",
        "individual_to_anywho",
    )
    _MAX_CREATION_PROPERTIES = 30

    @staticmethod
    def _normalize_label(text: Any) -> str:
        """Normalize a label/name for duplicate comparison."""
        return re.sub(r"\s+", " ", str(text or "").strip().lower()).strip(" .")

    @staticmethod
    def _clean_creation_properties(
        properties: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Validate seed properties for a new node.

        Unlike property updates (annotation allowlist only), creation
        accepts the factual seed properties the investigator stated.
        Blocked/authorization keys are still refused: roles change
        only through the subject service.
        """
        if not isinstance(properties, dict):
            raise ValueError("properties must be an object")
        if len(properties) > ChatToolExecutor._MAX_CREATION_PROPERTIES:
            raise ValueError(
                "too many properties at once "
                f"(max {ChatToolExecutor._MAX_CREATION_PROPERTIES})"
            )
        cleaned: Dict[str, Any] = {}
        for key, value in properties.items():
            if key in _BLOCKED_PROPERTY_KEYS or key.startswith("_"):
                raise ValueError(
                    f"property '{key}' may not be set at creation; "
                    "roles go through set_investigation_role"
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

    def _next_position(self) -> Tuple[float, float]:
        """Next free grid slot so created nodes never stack at (100,100)."""
        graph = self._get_graph_raw()
        count = len(graph.get("nds", []))
        if count == 0:
            return (0.0, 0.0)
        col, row = count % 6, count // 6
        return (float(col * 240 - 600), float(row * 200 - 300))

    def _make_graph_node(
        self,
        node_type: str,
        label: str,
        properties: Dict[str, Any],
        x: float,
        y: float,
    ) -> Any:
        """Build the GraphNode the sketch service persists."""
        from flowsint_core.core.graph import GraphNode
        from flowsint_core.core.graph.types import NodeMetadata

        return GraphNode(
            id=None,
            nodeType=node_type,
            nodeLabel=label,
            nodeMetadata=NodeMetadata(),
            nodeProperties=properties,
            x=x,
            y=y,
        )

    def _add_graph_node(
        self, node_type: str, label: str, properties: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Persist one node; return its element id and durable uuid."""
        sketch_id = self._require_sketch()
        x, y = self._next_position()
        node = self._make_graph_node(node_type, label, properties, x, y)
        result = self._sketch_service().add_node(
            UUID(sketch_id), self._user_id, node
        )
        created = result.get("node") if isinstance(result, dict) else None
        element_id = getattr(created, "id", None)
        if element_id is None and isinstance(created, dict):
            element_id = created.get("id")
        if not element_id:
            raise ValueError("node creation failed: no element id returned")
        found = self._find_node(str(element_id))
        return {
            "node_id": str(element_id),
            "uuid": (found or {}).get("uuid"),
        }

    def _find_node_by_type_label(
        self, node_type: str, label: str
    ) -> Optional[Dict[str, Any]]:
        """Existing node of this type whose label/name matches, or None."""
        graph = self._get_graph_raw()
        wanted = self._normalize_label(label)
        for node in graph.get("nds", []):
            if _canonical_type(node.get("nodeType")) != node_type:
                continue
            props = _props_of(node)
            names = [node.get("nodeLabel"), props.get("full_name")]
            if any(
                self._normalize_label(name) == wanted
                for name in names
                if name
            ):
                return node
        return None

    def _suggested_people_search(self) -> List[str]:
        """Candidate people-search enrichers present in the catalog.

        Candidates to evaluate against the seed anchors and the
        investigator's goal via guidance — not a run list. The
        assistant selects from current data; this only names the
        verification-gated people-search family when present.
        """
        catalog = {e.get("name") for e in self._enricher_catalog}
        picked = [n for n in self._PEOPLE_SEARCH_ENRICHERS if n in catalog]
        return picked or list(self._PEOPLE_SEARCH_ENRICHERS)

    def create_primary_subject(
        self,
        full_name: str,
        place_of_residence: Optional[str] = None,
        city: Optional[str] = None,
        state: Optional[str] = None,
        birth_date: Optional[str] = None,
        age: Optional[int] = None,
        phone: Optional[str] = None,
        email: Optional[str] = None,
        notes: Optional[str] = None,
        middle_name: Optional[str] = None,
        known_addresses: Optional[List[Dict[str, Any]]] = None,
        prior_cities: Optional[List[Dict[str, Any]]] = None,
        employment: Optional[List[Dict[str, Any]]] = None,
        descriptors: Optional[Dict[str, Any]] = None,
        alternate_surnames: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """Seed the investigation subject and designate primary_subject.

        Seed facts come only from the structured arguments (what the
        investigator stated); nothing is inferred. Every stated
        identifying fact must be passed as a structured anchor
        (known_addresses, prior_cities, employment, descriptors,
        middle_name) — the person-verification gate checks
        candidates against these anchors, and facts left only in
        notes prose cannot prevent a wrong-person match. The node
        is designated through the subject service (PostgreSQL
        record + audit) exactly like set_investigation_role, so
        enrichment is allowed immediately. An existing Individual
        with the same normalized name is reused and designated
        instead of creating a duplicate; newly stated anchors are
        merged onto it.

        Returns:
            Creation outcome with node_id, uuid, role, the seed
            properties set, and suggested people-search enrichers to
            run next.

        Raises:
            ValueError: Missing/invalid seed values.
        """
        name = re.sub(r"\s+", " ", str(full_name or "").strip())
        if not name:
            raise ValueError("full_name is required")
        residence = (
            str(place_of_residence).strip() if place_of_residence else None
        )
        city_v = str(city).strip() if city else None
        state_v = str(state).strip() if state else None
        if residence and (not city_v or not state_v):
            parts = [p.strip() for p in residence.split(",") if p.strip()]
            if len(parts) >= 2:
                city_v = city_v or parts[0]
                state_v = state_v or parts[-1]
            elif parts:
                city_v = city_v or parts[0]
        if not residence and city_v and state_v:
            residence = f"{city_v}, {state_v}"
        birth_v: Optional[str] = None
        if birth_date:
            birth_v = str(birth_date).strip()
            if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", birth_v):
                raise ValueError(
                    "birth_date must be YYYY, YYYY-MM, or YYYY-MM-DD"
                )
        age_v: Optional[int] = None
        if age is not None:
            try:
                age_v = int(age)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ValueError("age must be an integer")
            if not 0 <= age_v <= 130:
                raise ValueError("age out of range (0-130)")
        phone_v: Optional[str] = None
        if phone:
            phone_v = str(phone).strip()
            if len(re.sub(r"\D", "", phone_v)) < 7:
                raise ValueError("phone must contain at least 7 digits")
        email_v: Optional[str] = None
        if email:
            email_v = str(email).strip()
            if "@" not in email_v:
                raise ValueError("email must contain '@'")
        addresses_v = _clean_anchor_entries(
            known_addresses, _ANCHOR_ADDRESS_KEYS, "known_addresses"
        )
        priors_v = _clean_anchor_entries(
            prior_cities, _ANCHOR_PRIOR_KEYS, "prior_cities"
        )
        employment_v = _clean_anchor_entries(
            employment, _ANCHOR_EMPLOYMENT_KEYS, "employment"
        )
        descriptors_v = _clean_descriptors(descriptors)

        tokens = name.split(" ")
        variants_v = _clean_name_variants(
            alternate_surnames,
            primary_surname=tokens[-1] if len(tokens) > 1 else "",
        )
        middle_names: List[str] = []
        if middle_name:
            middle_names = [
                t for t in re.split(r"\s+", str(middle_name).strip()) if t
            ]
        elif len(tokens) >= 3:
            middle_names = tokens[1:-1]
        anchors = _build_seed_anchors(
            middle_names=middle_names,
            known_addresses=addresses_v,
            prior_cities=priors_v,
            employment=employment_v,
            descriptors=descriptors_v,
            birth_date=birth_v,
            age=age_v,
            name_variants=variants_v,
        )
        if addresses_v:
            first_addr = addresses_v[0]
            city_v = city_v or (str(first_addr["city"]) if first_addr.get("city") else None)
            state_v = state_v or (str(first_addr["state"]) if first_addr.get("state") else None)
            if not residence and city_v and state_v:
                residence = f"{city_v}, {state_v}"

        props: Dict[str, Any] = {
            "full_name": name,
            "first_name": tokens[0],
            # The investigator's stated name is the preferred name;
            # legal name is established later from court/marriage
            # records, never assumed from the seed.
            "preferred_name": name,
        }
        if len(tokens) > 1:
            props["last_name"] = tokens[-1]
        props.update(_anchor_props(anchors))
        if residence:
            props["place_of_residence"] = residence
        if city_v:
            props["city"] = city_v
        if state_v:
            props["state"] = state_v
        if birth_v:
            props["birth_date"] = birth_v
        if age_v is not None:
            props["age"] = age_v
        if phone_v:
            props["phones"] = [phone_v]
        if email_v:
            props["emails"] = [email_v]
        if notes:
            props["investigator_notes"] = _truncate(
                str(notes), _MAX_STRING_VALUE
            )
        props["collected_at"] = _now_iso()
        props["source"] = "investigator_seed"
        props["information_classification"] = "reported"

        suggested = self._suggested_people_search()
        existing = self._find_node_by_type_label("individual", name)
        if existing:
            node_id = str(existing.get("id"))
            # Merge newly stated seed anchors onto the existing
            # node (investigator facts from this request carry the
            # same trust as creation; source marks them seed).
            existing_props = existing.get("nodeProperties") or {}
            if variants_v:
                # Surname variants union: seeded variants are
                # never dropped by a later seed call.
                merged_variants = _merge_seed_variants(
                    existing_props, variants_v
                )
                props["name_variants"] = _truncate(
                    json.dumps(merged_variants, default=str),
                    _MAX_STRING_VALUE,
                )
                props["alternate_surnames"] = [
                    v["surname"] for v in merged_variants
                ]
                anchors["name_variants"] = merged_variants
                anchors["alternate_surnames"] = props["alternate_surnames"]
                props["seed_anchors"] = _truncate(
                    json.dumps(anchors, default=str), _MAX_STRING_VALUE
                )
            anchor_update = {
                key: value
                for key, value in props.items()
                if key not in ("full_name", "first_name", "last_name",
                               "preferred_name")
                and existing_props.get(key) != value
            }
            if anchor_update:
                anchor_update["collected_at"] = _now_iso()
                anchor_update["source"] = "investigator_seed"
                sketch_id = self._require_sketch()
                self._sketch_service().update_node(
                    UUID(sketch_id),
                    self._user_id,
                    node_id,
                    {"nodeProperties": anchor_update},
                )
            role_result = self.set_investigation_role(
                node_id, "primary_subject"
            )
            return {
                "status": "already_exists",
                "node_id": node_id,
                "uuid": existing.get("uuid"),
                "label": existing.get("nodeLabel"),
                "node_type": "individual",
                "investigation_role": role_result["investigation_role"],
                "enrichment_allowed": role_result["enrichment_allowed"],
                "anchors_set": sorted(anchor_update.keys()),
                "suggested_enrichers": suggested,
                "candidate_enrichers": suggested,
                "note": (
                    "Existing person node reused and designated "
                    "primary_subject; no duplicate created. "
                    "candidate_enrichers names tools to evaluate "
                    "against this node's current data and the "
                    "goal via get_enricher_guidance — select by "
                    "guidance fit, do not run the list wholesale."
                ),
            }
        # Track K2: seeding a second subject under an alternate
        # surname of an existing authorized subject is the
        # variant-duplicate defect — redirect to add_name_variant
        # on the existing subject instead of creating a person.
        verdict = self._variant_duplicate_check(props)
        if verdict is not None:
            result = self._variant_duplicate_result(verdict, name)
            result["note"] = (
                "No subject was created: this name is an alternate "
                f"surname of the existing subject "
                f"'{verdict['subject_label']}'. Call add_name_variant "
                f"on that node (node_id "
                f"{verdict['subject_node_id']}) with surname "
                f"'{verdict['matched_surname']}' and provenance "
                "investigator_stated, then run enrichers on the "
                "existing subject. If this is genuinely a different "
                "person, create them with create_node and cited "
                "distinct_person_evidence."
            )
            return result
        created = self._add_graph_node("individual", name, props)
        role_result = self.set_investigation_role(
            created["node_id"], "primary_subject"
        )
        return {
            "status": "created",
            "node_id": created["node_id"],
            "uuid": created["uuid"],
            "label": name,
            "node_type": "individual",
            "investigation_role": role_result["investigation_role"],
            "enrichment_allowed": role_result["enrichment_allowed"],
            "properties_set": sorted(props.keys()),
            "suggested_enrichers": suggested,
            "candidate_enrichers": suggested,
            "next_action": (
                "Select the first enrichers from the seed data: "
                "read the anchors just set, compare candidate "
                "guidance (get_enricher_guidance) against the "
                "goal and the gaps in the seed, run the "
                "best-fitting tools, and state the rationale. "
                "get_next_steps is advisory input to that "
                "choice, not a run list."
            ),
        }

    def _variant_duplicate_check(
        self, candidate_props: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Variant-duplicate verdict for a candidate person, or None.

        Track K2 pre-check: mirrors the GraphService creation
        guard so the assistant gets a structured redirect (call
        add_name_variant / merge) instead of a raw error.
        """
        try:
            from flowsint_core.core.services.variant_duplicate import (
                detect_variant_duplicate,
            )
        except Exception:  # noqa: BLE001 - guard backstop still applies
            return None
        try:
            graph = self._get_graph_raw()
        except Exception:  # noqa: BLE001 - no sketch yet: nothing to match
            # create_primary_subject can run before any sketch
            # exists; with no graph there are no subjects to be a
            # variant of. The GraphService guard still applies at
            # write time.
            return None
        subjects: List[Dict[str, Any]] = []
        for node in graph.get("nds", []):
            if _canonical_type(node.get("nodeType")) != "individual":
                continue
            subjects.append({
                "node_id": str(node.get("id") or ""),
                "uuid": str(node.get("uuid") or ""),
                "label": _node_label(node),
                "props": _props_of(node),
            })
        return detect_variant_duplicate(candidate_props, subjects)

    @staticmethod
    def _variant_duplicate_result(
        verdict: Dict[str, Any], label_v: str
    ) -> Dict[str, Any]:
        """Structured refusal result for a variant-duplicate creation."""
        hard = verdict["verdict"] == "hard"
        return {
            "status": "variant_duplicate" if hard else "possible_variant",
            "created": False,
            "label": label_v,
            "subject_node_id": verdict["subject_node_id"],
            "subject_uuid": verdict["subject_uuid"],
            "subject_label": verdict["subject_label"],
            "matched_surname": verdict["matched_surname"],
            "evidence_kind": verdict["evidence_kind"],
            "evidence": verdict["evidence"],
            "redirect": verdict["redirect"],
            "guidance": verdict["guidance"],
            "note": (
                "No node was created. Call add_name_variant on "
                f"'{verdict['subject_label']}' with surname "
                f"'{verdict['matched_surname']}', then run the "
                "re-eligible enrichers on the subject."
                if hard
                else "No node was created. Treat the surname as a "
                "possible variant first (add_name_variant on "
                f"'{verdict['subject_label']}'); create a separate "
                "person only with distinct_person_evidence citing "
                "why this is a different person."
            ),
        }

    def create_node(
        self,
        node_type: str,
        label: str,
        properties: Optional[Dict[str, Any]] = None,
        role: Optional[str] = None,
        distinct_person_evidence: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create one node of any supported type (duplicate-guarded).

        Properties are investigator/tool-established facts only;
        authorization keys are refused (roles designate through the
        subject service). An existing node of the same type with the
        same normalized label is returned instead of duplicated.

        Track K2: an Individual who is a surname-variant
        duplicate of an authorized subject is refused with a
        structured ``variant_duplicate`` result (hard evidence)
        or ``possible_variant`` result (soft: first+middle or
        birth match, alternate surname, no variant evidence
        yet). A soft case proceeds only with
        ``distinct_person_evidence`` and is stamped
        ``variant_suspect_of`` for review.

        Raises:
            ValueError: Unknown type, missing label, invalid role,
                or a refused property key.
        """
        canonical = _canonical_type(node_type).replace("_", "").replace(
            " ", ""
        )
        if canonical not in self._CREATION_NODE_TYPES:
            raise ValueError(
                f"unsupported node type '{node_type}'; supported: "
                + ", ".join(sorted(self._CREATION_NODE_TYPES))
            )
        props_in = dict(properties or {})
        label_v = str(label or "").strip()
        if not label_v:
            label_v = str(
                props_in.get("full_name") or props_in.get("name") or ""
            ).strip()
        if not label_v:
            raise ValueError("label is required")
        role_v: Optional[str] = None
        if role:
            role_v = str(role).strip().lower()
            if canonical != "individual":
                raise ValueError("role applies to individuals only")
            if role_v not in self._VALID_ROLES:
                raise ValueError(
                    f"invalid investigation role '{role}'; valid roles: "
                    + ", ".join(sorted(self._VALID_ROLES))
                )
        cleaned = self._clean_creation_properties(props_in)
        primary_field = self._CREATION_PRIMARY_FIELDS.get(canonical)
        if primary_field and not cleaned.get(primary_field):
            cleaned[primary_field] = label_v
        cleaned["collected_at"] = _now_iso()
        cleaned.setdefault("source", "ai_assistant")
        if canonical == "individual":
            # Investigator-stated identifying facts become seed
            # anchors so the verification gate can check
            # candidates against them (never prose-only).
            middle_raw = props_in.get("middle_name") or props_in.get(
                "middle_names"
            )
            if isinstance(middle_raw, (list, tuple)):
                node_middles = [str(v) for v in middle_raw if str(v).strip()]
            elif middle_raw:
                node_middles = [
                    t for t in re.split(r"\s+", str(middle_raw).strip()) if t
                ]
            else:
                label_tokens = label_v.split(" ")
                node_middles = (
                    label_tokens[1:-1] if len(label_tokens) >= 3 else []
                )
            label_tokens_all = label_v.split(" ")
            node_variants = _clean_name_variants(
                props_in.get("alternate_surnames")
                or props_in.get("name_variants"),
                primary_surname=(
                    label_tokens_all[-1]
                    if len(label_tokens_all) > 1
                    else ""
                ),
            )
            node_anchors = _build_seed_anchors(
                middle_names=node_middles,
                known_addresses=_clean_anchor_entries(
                    props_in.get("known_addresses") or props_in.get("addresses"),
                    _ANCHOR_ADDRESS_KEYS, "known_addresses",
                ),
                prior_cities=_clean_anchor_entries(
                    props_in.get("prior_cities"),
                    _ANCHOR_PRIOR_KEYS, "prior_cities",
                ),
                employment=_clean_anchor_entries(
                    props_in.get("employment"),
                    _ANCHOR_EMPLOYMENT_KEYS, "employment",
                ),
                descriptors=_clean_descriptors(props_in.get("descriptors")),
                birth_date=(
                    str(props_in["birth_date"])
                    if props_in.get("birth_date")
                    else None
                ),
                age=(
                    int(props_in["age"])
                    if isinstance(props_in.get("age"), int)
                    else None
                ),
                name_variants=node_variants,
            )
            has_anchor_facts = bool(
                node_anchors["addresses"]
                or node_anchors["prior_cities"]
                or node_anchors["employment"]
                or node_anchors["descriptors"]
                or node_anchors["middle_names"]
                or node_anchors["name_variants"]
            )
            if has_anchor_facts:
                cleaned.update(_anchor_props(node_anchors))
                # Only investigator-designated people (a role was
                # given, or the caller marked the seed source)
                # get seed-field protection; tool-established
                # facts stay ai_assistant-sourced.
                if role_v or props_in.get("source") == "investigator_seed":
                    cleaned["source"] = "investigator_seed"

        existing = self._find_node_by_type_label(canonical, label_v)
        if existing:
            out: Dict[str, Any] = {
                "status": "already_exists",
                "node_id": str(existing.get("id")),
                "uuid": existing.get("uuid"),
                "label": existing.get("nodeLabel"),
                "node_type": canonical,
                "note": "Existing node returned; no duplicate created.",
            }
            if role_v:
                role_result = self.set_investigation_role(
                    out["node_id"], role_v
                )
                out["investigation_role"] = role_result["investigation_role"]
                out["enrichment_allowed"] = role_result["enrichment_allowed"]
            return out
        variant_warning: Optional[Dict[str, Any]] = None
        if canonical == "individual":
            candidate_props = dict(cleaned)
            candidate_props.setdefault("full_name", label_v)
            verdict = self._variant_duplicate_check(candidate_props)
            if verdict is not None:
                evidence = str(
                    distinct_person_evidence
                    or props_in.get("distinct_person_evidence")
                    or ""
                ).strip()
                if verdict["verdict"] == "hard" or not evidence:
                    return self._variant_duplicate_result(verdict, label_v)
                # Soft case with cited distinct-person evidence:
                # create as a candidate, stamped for review.
                cleaned["variant_suspect_of"] = (
                    verdict["subject_uuid"] or verdict["subject_node_id"]
                )
                cleaned["variant_suspect_reason"] = verdict["redirect"]
                cleaned["distinct_person_evidence"] = _truncate(evidence, 500)
                # A variant-suspect is a candidate pending
                # review: carry candidate_subject (never an
                # authorized role) so gate/review semantics
                # treat it as the candidate it is.
                cleaned.setdefault(
                    "investigation_role", "candidate_subject"
                )
                cleaned.setdefault("enrichment_allowed", False)
                variant_warning = {
                    "subject_label": verdict["subject_label"],
                    "matched_surname": verdict["matched_surname"],
                    "evidence": verdict["evidence"],
                    "note": (
                        "Created as a separate candidate on the "
                        "cited distinct-person evidence and stamped "
                        "variant_suspect_of for review; merge "
                        "candidates will surface it if the evidence "
                        "does not hold."
                    ),
                }
        created = self._add_graph_node(canonical, label_v, cleaned)
        out = {
            "status": "created",
            "node_id": created["node_id"],
            "uuid": created["uuid"],
            "label": label_v,
            "node_type": canonical,
            "properties_set": sorted(cleaned.keys()),
        }
        if variant_warning:
            out["variant_warning"] = variant_warning
        if role_v:
            role_result = self.set_investigation_role(
                created["node_id"], role_v
            )
            out["investigation_role"] = role_result["investigation_role"]
            out["enrichment_allowed"] = role_result["enrichment_allowed"]
        return out

    def create_relationship(
        self, source_node_id: str, target_node_id: str, label: str
    ) -> Dict[str, Any]:
        """Connect two existing nodes (duplicate-guarded).

        Raises:
            ValueError: Missing endpoint, self-loop, or a label that
                is not UPPER_SNAKE_CASE.
        """
        source = self._find_node(source_node_id)
        if not source:
            raise ValueError(
                f"source node {source_node_id} not found in the active sketch"
            )
        target = self._find_node(target_node_id)
        if not target:
            raise ValueError(
                f"target node {target_node_id} not found in the active sketch"
            )
        if source_node_id == target_node_id:
            raise ValueError("source and target must be different nodes")
        label_v = re.sub(r"[\s\-]+", "_", str(label or "").strip().upper())
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,39}", label_v):
            raise ValueError(
                "label must be UPPER_SNAKE_CASE (letters, digits, "
                "underscores; max 40 chars)"
            )
        graph = self._get_graph_raw()
        for edge in graph.get("rls", []):
            edge_label = edge.get("label") or edge.get("type")
            if (
                edge.get("source") == source_node_id
                and edge.get("target") == target_node_id
                and edge_label == label_v
            ):
                return {
                    "status": "already_exists",
                    "source": source.get("nodeLabel"),
                    "target": target.get("nodeLabel"),
                    "label": label_v,
                    "note": "Relationship already present; not duplicated.",
                }
        sketch_id = self._require_sketch()
        result = self._sketch_service().add_relationship(
            UUID(sketch_id),
            self._user_id,
            source_node_id,
            target_node_id,
            label_v,
        )
        edge_value = result.get("edge") if isinstance(result, dict) else None
        return {
            "status": "created",
            "source": source.get("nodeLabel"),
            "target": target.get("nodeLabel"),
            "label": label_v,
            "edge": _truncate(json.dumps(edge_value, default=str), 300),
        }

    def exclude_candidate(
        self,
        node_id: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Exclude a wrong-person candidate and remediate its fan-out.

        Call this when the investigator says a matched person is
        the wrong individual. The candidate's fingerprint is
        recorded so the verification gate blocks that person
        forever, and the candidate node plus nodes sourced only
        from its fan-out are soft-deleted (snapshot retained;
        revoking the exclusion restores them). The seed subject
        and corroborated nodes are never deleted.

        Args:
            node_id: Element id of the wrong-person Individual.
            reason: Why this is the wrong person (investigator's
                words).

        Returns:
            Exclusion record with deleted-node summary.

        Raises:
            ValueError: Node missing/not an individual, or the
                node is the primary subject.
        """
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        props = node.get("nodeProperties") or {}
        if str(props.get("investigation_role") or "") == "primary_subject":
            raise ValueError(
                "the primary subject cannot be excluded; correct the "
                "seed anchors instead"
            )
        reason_v = _truncate(str(reason or "").strip(), 1000)
        if not reason_v:
            raise ValueError("reason is required for an exclusion")
        from .exclusion_service import create_exclusion_service

        sketch_id = self._require_sketch()
        result = create_exclusion_service(self._db).create_exclusion(
            UUID(sketch_id),
            self._user_id,
            node_id=str(node_id),
            reason=reason_v,
        )
        return {
            "status": "excluded",
            "exclusion_id": result["id"],
            "fingerprint": result["fingerprint"],
            "deleted_node_count": result["deleted_node_count"],
            "deleted_edge_count": result["deleted_edge_count"],
            "deleted_nodes": result.get("deleted_nodes") or [],
            "wrong_sources": result.get("wrong_sources") or [],
            "note": (
                "Wrong-person fan-out soft-deleted and the "
                "fingerprint now blocks this candidate in the "
                "verification gate. Re-run people-search enrichers "
                "on the subject to find the correct person."
            ),
        }

    def create_sketch(
        self,
        title: str,
        description: Optional[str] = None,
        investigator_requested_new: bool = False,
    ) -> Dict[str, Any]:
        """Create a sketch in this investigation and make it active.

        Gate (2026-12-07): when a sketch already resolves for this
        chat, creating another one silently abandons the sketch the
        investigator is looking at — the assistant created a second
        sketch and ran TPS there while the investigator's sketch
        stayed empty. Refuse unless the investigator explicitly
        asked for a new sketch (``investigator_requested_new``).

        Raises:
            ValueError: Chat not bound to an investigation, a
                missing title, or a sketch already exists and the
                investigator did not ask for a new one.
        """
        if not self._investigation_id:
            raise ValueError("this chat is not bound to an investigation")
        title_v = str(title or "").strip()
        if not title_v:
            raise ValueError("title is required")
        previous = self.resolve_sketch()
        if previous and not investigator_requested_new:
            raise ValueError(
                f"sketch {previous} already exists and is the active "
                "sketch — do NOT create another one. Work in the "
                "current sketch: call create_primary_subject there "
                "to seed the subject, then run enrichers. Only pass "
                "investigator_requested_new=true when the "
                "investigator explicitly asked for a NEW sketch."
            )
        sketch = self._sketch_service().create(
            title_v,
            str(description).strip() if description else None,
            self._investigation_id,
            self._user_id,
        )
        new_id = getattr(sketch, "id", None)
        if new_id is None and isinstance(sketch, dict):
            new_id = sketch.get("id")
        if not new_id:
            raise ValueError("sketch creation failed: no id returned")
        self._sketch_id = str(new_id)
        self._sketch_resolved = True
        return {
            "status": "created",
            "sketch_id": str(new_id),
            "title": title_v,
            "previous_sketch_id": previous,
            "note": (
                "New sketch is now active for tools. Seed it with "
                "create_primary_subject."
            ),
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
        # Review-first, explicitly: this tool proposes
        # candidates; execution happens only through an
        # investigator-approved decide_merge_candidate.
        body = {"sketch_id": sketch_id, "use_llm": True, "propose_only": True}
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
        if isinstance(result, dict):
            flagged = result.get("flagged") or []
            return {
                "status": result.get("status"),
                "reviewed": result.get("reviewed"),
                "candidates": [
                    {
                        "candidate_id": f.get("candidate_id"),
                        "a_label": f.get("a_label"),
                        "b_label": f.get("b_label"),
                        "confidence": f.get("confidence"),
                        "reasons": f.get("reasons"),
                    }
                    for f in flagged
                ],
                "warnings": result.get("warnings") or [],
                "note": (
                    "Candidates await investigator approval "
                    "(list_merge_candidates / decide_merge_candidate "
                    "or the Review tab); no nodes were merged."
                ),
            }
        return result

    def _commands_service(self):
        from flowsint_core.core.services import create_sketch_commands_service

        return create_sketch_commands_service(self._db)

    def resolve_all_merges(self) -> Dict[str, Any]:
        """Check every person in the sketch for duplicates.

        Review-first: matches become merge candidates for the
        investigator; nothing merges automatically.

        Returns:
            The command summary (checked/created/existing/errors).
        """
        sketch_id = self._require_sketch()
        summary = self._commands_service().resolve_all_merges(
            UUID(sketch_id), self._user_id
        )
        summary["note"] = (
            "Merge candidates await investigator approval in the "
            "Review tab; no nodes were merged or deleted."
        )
        return summary

    def list_merge_candidates(self) -> Dict[str, Any]:
        """Pending merge candidates with evidence for this sketch."""
        sketch_id = self._require_sketch()
        from flowsint_core.core.enums import MergeCandidateStatus
        from flowsint_core.core.services import (
            create_merge_candidate_service,
        )

        candidates = create_merge_candidate_service(self._db).list_for_sketch(
            UUID(sketch_id), self._user_id,
            status=MergeCandidateStatus.PROPOSED,
        )
        return {
            "count": len(candidates),
            "candidates": [
                {
                    "candidate_id": str(c.id),
                    "a_label": c.node_a_label,
                    "b_label": c.node_b_label,
                    "confidence": c.confidence,
                    "matching_identifiers": c.matching_identifiers,
                    "conflicting_identifiers": c.conflicting_identifiers,
                    "reasons": c.reasons,
                    "decision_source": c.decision_source,
                }
                for c in candidates
            ],
        }

    def decide_merge_candidate(
        self, candidate_id: str, approve: bool
    ) -> Dict[str, Any]:
        """Apply the investigator's merge decision; execute on approval.

        The assistant calls this only on the investigator's
        explicit instruction for that candidate. Approval runs
        core merge execution and records the outcome (including
        partial failures) on the candidate.
        """
        self._require_sketch()
        from flowsint_core.core.enums import AuditActorType
        from flowsint_core.core.services import (
            create_merge_candidate_service,
            create_merge_execution_service,
        )

        service = create_merge_candidate_service(self._db)
        candidate = service.decide(
            UUID(candidate_id), bool(approve), self._user_id,
            actor_type=AuditActorType.AI_ASSISTANT,
        )
        if not approve:
            return {
                "status": "rejected",
                "candidate_id": str(candidate.id),
                "a_label": candidate.node_a_label,
                "b_label": candidate.node_b_label,
            }
        result = create_merge_execution_service(
            self._db
        ).execute_candidate_merge(
            candidate.sketch_id,
            candidate.node_a_uuid,
            candidate.node_b_uuid,
            self._user_id,
            actor_type=AuditActorType.AI_ASSISTANT,
        )
        candidate = service.record_execution(
            candidate.id, result, actor_id=self._user_id
        )
        return {
            "status": result.get("status"),
            "candidate_id": str(candidate.id),
            "candidate_status": str(
                getattr(candidate.status, "value", candidate.status)
            ),
            "canonical_uuid": result.get("canonical_uuid"),
            "duplicate_uuid": result.get("duplicate_uuid"),
            "edges_moved": result.get("edges_moved"),
            "edges_merged": result.get("edges_merged"),
            "observations_moved": result.get("observations_moved"),
            "warnings": result.get("warnings") or [],
        }

    def geocode_all_addresses(self) -> Dict[str, Any]:
        """Geocode every address missing coordinates.

        Returns:
            The command summary (launched/skipped/job ids).
        """
        sketch_id = self._require_sketch()
        return self._commands_service().geocode_all(
            UUID(sketch_id), self._user_id
        )

    def derive_name_variants(self) -> Dict[str, Any]:
        """Derive surname variants from marriage/divorce evidence.

        Returns:
            The command summary (scanned/updated/derivations).
        """
        sketch_id = self._require_sketch()
        return self._commands_service().derive_name_variants(
            UUID(sketch_id), self._user_id
        )

    def add_name_variant(
        self,
        node_id: str,
        surname: str,
        provenance: str = "candidate_observed",
        citation: Optional[str] = None,
        full_name: Optional[str] = None,
        source_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a surname variant to an existing subject (Track K1).

        Unions the variant into ``name_variants``,
        ``alternate_surnames``, and the ``seed_anchors`` mirror
        (seeded variants are never removed) and reports which
        name-searching enrichers become re-eligible under the
        Track J3 surname-variant exception. This is the correct
        response to a same-first-name alternate surname — never
        a new Individual node.

        Args:
            node_id: Element id of the existing subject.
            surname: Alternate surname to add.
            provenance: candidate_observed, investigator_stated,
                marriage_license, court_record, dissolution,
                obituary, maiden_name_record, or other.
            citation: Evidence citation for the variant.
            full_name: Full alternate name form, when known.
            source_url: Source record URL, when one exists.

        Returns:
            Status (added/already_present), the node's variant
            surnames, and re-eligible enrichers with reasons.

        Raises:
            ValueError: Node missing/not an Individual, missing
                surname, or invalid provenance.
        """
        node = self._find_node(node_id)
        if not node:
            raise ValueError(f"node {node_id} not found in the active sketch")
        if _canonical_type(node.get("nodeType")) != "individual":
            raise ValueError("add_name_variant applies to Individual nodes")
        from flowsint_core.core.services.name_variants import (
            PROVENANCE_VALUES,
            apply_variant_to_props,
            build_variant_record,
            surname_key,
        )

        prov = str(provenance or "candidate_observed").strip().lower()
        if prov == "investigator_seed":
            raise ValueError(
                "investigator_seed provenance is reserved for seed "
                "capture; use investigator_stated"
            )
        if prov not in PROVENANCE_VALUES:
            raise ValueError(
                f"invalid provenance '{provenance}'; valid: "
                + ", ".join(sorted(PROVENANCE_VALUES - {"investigator_seed"}))
            )
        if not surname_key(surname):
            raise ValueError("surname is required")
        props = _props_of(node)
        record = build_variant_record(
            surname,
            prov,
            citation=_truncate(str(citation or ""), 300),
            source_url=_truncate(str(source_url or ""), 500),
            full_name=_truncate(str(full_name or ""), 200),
        )
        updated, added = apply_variant_to_props(props, record)
        updates: Dict[str, Any] = {
            "name_variants": _truncate(
                json.dumps(updated.get("name_variants") or [], default=str),
                _MAX_STRING_VALUE,
            ),
            "alternate_surnames": updated.get("alternate_surnames") or [],
            "seed_anchors": _truncate(
                json.dumps(updated.get("seed_anchors") or {}, default=str),
                _MAX_STRING_VALUE,
            ),
            "collected_at": _now_iso(),
        }
        if updated.get("aliases"):
            updates["aliases"] = updated["aliases"]
        sketch_id = self._require_sketch()
        self._sketch_service().update_node(
            UUID(sketch_id), self._user_id, node_id,
            {"nodeProperties": updates},
        )
        reeligible = self._reeligible_enrichers_for(node)
        return {
            "status": "added" if added else "already_present",
            "node_id": node_id,
            "label": _node_label(node),
            "surname": record["surname"],
            "provenance": prov,
            "name_variants": [
                str(r.get("surname") or "")
                for r in updated.get("name_variants") or []
            ],
            "reeligible_enrichers": reeligible,
            "note": (
                "Name-searching enrichers now test this surname "
                "for the subject. Run the re-eligible enrichers "
                "on the subject in your gap-driven flow; settled "
                "pairs without a reeligible_reason stay settled."
                if added
                else "Variant already on the subject; no change. "
                "Name searches already test this surname."
            ),
        }

    def _reeligible_enrichers_for(
        self, node: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """J3 re-eligible enrichers for one node after a variant add."""
        try:
            from flowsint_core.core.services.run_ledger import (
                ledger_entry,
                variant_reeligibility,
            )

            ledger, aliases, nodes = self._run_ledger()
            node_uuid = str(
                node.get("uuid") or _props_of(node).get("uuid") or ""
            )
            if not node_uuid:
                return []
            out: List[Dict[str, Any]] = []
            for (enricher, target), _entry in sorted(ledger.items()):
                entry = ledger_entry(ledger, enricher, node_uuid, aliases)
                if entry is None or str(entry.target_uuid) != target:
                    continue
                found = variant_reeligibility(entry, nodes)
                if found is not None:
                    out.append({
                        "enricher": enricher,
                        "reeligible_reason": found[1],
                        "new_surname_variants": found[0],
                    })
            return out
        except Exception:  # noqa: BLE001 - reporting is best-effort
            return []

    def capture_imagery_all(self) -> Dict[str, Any]:
        """Capture map imagery for every street address.

        Returns:
            The command summary (launched/skipped/job ids).
        """
        sketch_id = self._require_sketch()
        return self._commands_service().imagery_all(
            UUID(sketch_id), self._user_id
        )

    def dedup_partials(self, dry_run: bool = True) -> Dict[str, Any]:
        """Reconcile partial data sketch-wide (dry-run by default).

        Args:
            dry_run: True reports the plan only; False applies it.

        Returns:
            The command summary (actions by kind, ambiguous
            partials, property-sync totals).
        """
        sketch_id = self._require_sketch()
        summary = self._commands_service().dedup_partials(
            UUID(sketch_id), self._user_id, dry_run=bool(dry_run)
        )
        if dry_run:
            summary["note"] = (
                "Dry run: nothing was written. Call again with "
                "dry_run=false to apply; lesser nodes are "
                "soft-deleted with their evidence retained on "
                "the fuller node."
            )
        return summary

    def resync_properties(self) -> Dict[str, Any]:
        """Recompute person properties from the graph.

        Returns:
            The command summary (people checked/changed,
            seed conflicts, per-person changed fields).
        """
        sketch_id = self._require_sketch()
        return self._commands_service().resync_properties(
            UUID(sketch_id), self._user_id
        )

    def export_sketch(
        self, export_format: Optional[str] = None
    ) -> Dict[str, Any]:
        """Build the structured sketch export summary + download URL.

        Args:
            export_format: "json" (default) or "csv".

        Returns:
            Per-type counts and the download path for the file.
        """
        sketch_id = self._require_sketch()
        fmt = (export_format or "json").strip().lower()
        if fmt not in ("json", "csv"):
            raise ValueError("format must be 'json' or 'csv'")
        export = self._commands_service().build_export(
            UUID(sketch_id), self._user_id
        )
        return {
            "format": fmt,
            "generated_at": export["generated_at"],
            "counts": export["counts"],
            "download_url": (
                f"/api/sketches/{sketch_id}/export/structured"
                f"?format={fmt}"
            ),
            "note": (
                "Give the investigator the download_url to save "
                "the export file."
            ),
        }

    @staticmethod
    def _gate_module() -> Any:
        """Load the shared enrichment-gate module.

        The gate verdicts live in ``enrichment_gate`` so chat and
        the REST launch endpoints enforce identical semantics.
        Falls back to loading the sibling file when this module is
        imported standalone (tests).
        """
        try:
            from . import enrichment_gate

            return enrichment_gate
        except Exception:
            import importlib.util
            import sys
            from pathlib import Path

            path = Path(__file__).with_name("enrichment_gate.py")
            spec = importlib.util.spec_from_file_location(
                "enrichment_gate", path
            )
            module = importlib.util.module_from_spec(spec)
            # Register before exec: dataclasses resolve string
            # annotations through sys.modules[cls.__module__].
            sys.modules.setdefault(spec.name, module)
            spec.loader.exec_module(module)  # type: ignore[union-attr]
            return module

    def _gate_views(
        self,
    ) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
        """Normalized gate views + edge pairs for the sketch graph."""
        gate = self._gate_module()
        graph = self._get_graph_raw()
        views = {}
        for node in graph.get("nds", []):
            view = gate.view_from_raw_dict(node)
            views[view.node_id] = view
        edges = [
            (str(edge.get("source")), str(edge.get("target")))
            for edge in graph.get("rls", [])
        ]
        return views, edges

    def _individual_neighbors(
        self, node_id: str
    ) -> List[Tuple[str, bool]]:
        """(label, authorized) for each Individual adjacent to a node."""
        gate = self._gate_module()
        views, edges = self._gate_views()
        return gate.individual_neighbors(str(node_id), views, edges)

    def _enrichment_gate_error(
        self, node: Dict[str, Any]
    ) -> Optional[str]:
        """Gate verdict for an enrichment target; None means allowed.

        Delegates to the shared gate in ``enrichment_gate`` (the
        same verdicts the REST launch endpoints enforce) and adds
        chat-specific promotion guidance pointing at
        ``set_investigation_role``.
        """
        gate = self._gate_module()
        views, edges = self._gate_views()
        view = gate.view_from_raw_dict(node)
        verdict = gate.gate_verdict(view, views, edges)
        if verdict.allowed:
            return None
        if verdict.code == getattr(gate, "CODE_VARIANT_DUPLICATE", ""):
            # Track K3: merge/add-variant, never promotion.
            return (
                verdict.reason
                + " Call add_name_variant on the subject (or merge "
                "this node into the subject through the "
                "merge-candidate flow), then run enrichers on "
                "the subject. Do NOT call set_investigation_role "
                "for this node."
            )
        if verdict.code == gate.CODE_RESTRICTED_INDIVIDUAL:
            return (
                verdict.reason
                + " If the user's task implies investigating this "
                "person, or the data identifies them as family of "
                "a subject, call set_investigation_role to promote "
                "them, then retry this enrichment."
            )
        if verdict.code == gate.CODE_IDENTIFIER_RESTRICTED_OWNER:
            return (
                verdict.reason
                + " If the user's task implies investigating the "
                "owner, or the data identifies them as family of a "
                "subject, promote the owner with "
                "set_investigation_role, then retry."
            )
        return verdict.reason

    def _run_ledger(self) -> Tuple[Dict[Tuple[str, str], Any], Dict[str, str], Dict[str, Dict[str, Any]]]:
        """(ledger, aliases, phasing nodes) for the active sketch.

        Fail-closed (Track H1): errors propagate so the guard
        blocks the launch instead of silently allowing a
        re-run. Context-only callers (get_next_steps) catch and
        degrade their display data, never the guard.
        """
        try:
            from flowsint_core.core.repositories import (
                EnrichmentJobRepository,
            )
            from flowsint_core.core.services.run_ledger import (
                build_ledger,
                canonical_uuid_map,
            )

            sketch_id = self._require_sketch()
            graph = self._get_graph_raw()
            uuid_by_id: Dict[str, str] = {}
            nodes: Dict[str, Dict[str, Any]] = {}
            for node in graph.get("nds", []):
                props = _props_of(node)
                node_uuid = str(
                    node.get("uuid") or props.get("uuid") or ""
                )
                if not node_uuid:
                    continue
                uuid_by_id[str(node.get("id"))] = node_uuid
                nodes[node_uuid] = {
                    "label": node.get("nodeLabel") or "",
                    "type": str(node.get("nodeType") or "").lower(),
                    "props": props,
                }
            edges = []
            for edge in graph.get("rls", []):
                source = uuid_by_id.get(str(edge.get("source")))
                target = uuid_by_id.get(str(edge.get("target")))
                if source and target:
                    edges.append({
                        "source": source, "target": target,
                        "label": str(edge.get("label") or "").upper(),
                        "props": {},
                    })
            jobs = EnrichmentJobRepository(self._db).get_by_sketch(
                UUID(sketch_id), limit=500
            )
            return (
                build_ledger(jobs, nodes, edges),
                canonical_uuid_map(nodes),
                nodes,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed (H1)
            raise RuntimeError(
                f"run ledger unavailable; launch blocked: {exc}"
            ) from exc

    def _ledger_refusal(
        self, enricher_name: str, node: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """No-rerun refusal for one launch, or None to proceed.

        Mat's rule (2026-12-07, Track H1): any execution record
        settles the pair forever — succeeded, failed,
        incomplete, cancelled, running, or queued. There is no
        force override and no chat retry: a failed job can be
        retried only by the investigator in the UI. Refusals
        are recorded in Activity. Track J3 exception: a
        name-searching pair re-eligible through a new surname
        variant proceeds (the job outcome records the reason).
        """
        try:
            from flowsint_core.core.services.run_ledger import (
                resolve_canonical,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed (H1)
            return {
                "status": "ledger_unavailable",
                "enricher": enricher_name,
                "node_id": node.get("id"),
                "note": (
                    f"Run ledger unavailable ({exc}); launch "
                    "blocked rather than risk a re-run."
                ),
            }

        try:
            ledger, aliases, nodes = self._run_ledger()
        except Exception as exc:  # noqa: BLE001 - fail closed (H1)
            return {
                "status": "ledger_unavailable",
                "enricher": enricher_name,
                "node_id": node.get("id"),
                "note": (
                    f"Run ledger unavailable ({exc}); launch "
                    "blocked rather than risk a re-run."
                ),
            }
        props = _props_of(node)
        node_uuid = str(node.get("uuid") or props.get("uuid") or "")
        if not node_uuid:
            return {
                "status": "ledger_unavailable",
                "enricher": enricher_name,
                "node_id": node.get("id"),
                "note": (
                    "Target node has no durable uuid, so its "
                    "execution history cannot be checked; launch "
                    "blocked rather than risk a re-run."
                ),
            }
        entry = ledger.get((
            enricher_name, resolve_canonical(node_uuid, aliases)
        ))
        if entry is None:
            return None
        # Track J3: a new surname variant re-eligibles
        # name-searching pairs — the rerun searches the new
        # surname and its job outcome records the reason.
        try:
            from flowsint_core.core.services.run_ledger import (
                variant_reeligibility,
            )

            if variant_reeligibility(entry, nodes) is not None:
                return None
        except Exception:  # noqa: BLE001 - refusal stands (fail closed)
            pass
        label = props.get("full_name") or node.get("nodeLabel") or node_uuid
        payload = entry.refusal_payload()
        payload["node_id"] = node.get("id")
        payload["target_label"] = label
        if entry.retryable:
            payload["note"] = (
                f"{enricher_name} already executed on {label} "
                f"({str(entry.last_run_at or '')[:10]}) and its "
                "latest job failed. Executed pairs never re-run "
                "from chat; only the investigator can retry a "
                "failed job (Retry button in Review/Activity). "
                "Call get_next_steps for never-executed work."
            )
        else:
            payload["note"] = (
                f"{enricher_name} already executed on {label} "
                f"({str(entry.last_run_at or '')[:10]}, "
                f"{entry.last_status or 'recorded'}). Executed "
                "pairs are settled forever under the no-rerun "
                "rule — new inputs or completed prerequisites "
                "do not re-eligible them. Call get_next_steps "
                "for never-executed work."
            )
        try:
            from flowsint_core.core.enums import AuditActorType
            from flowsint_core.core.services.execution_guard import (
                record_refusal,
            )

            record_refusal(
                self._db,
                self._require_sketch(),
                {**payload, "executed": [payload],
                 "detail": payload["note"]},
                source="chat",
                actor_type=AuditActorType.AI_ASSISTANT,
                actor_id=self._user_id,
            )
        except Exception:  # noqa: BLE001 - refusal stands regardless
            pass
        return payload

    def _completed_run_result(
        self,
        *,
        enricher_name: str,
        task_id: str,
        job_id: Any,
        job_service: Any,
        before: Dict[str, Any],
        current: Dict[str, Any],
        before_counts: Any,
        after_counts: Any,
    ) -> Dict[str, Any]:
        """Completed-run payload with the job outcome surfaced.

        A run that writes nothing must never look like a silent
        success (2026-12-07 defect): the payload carries the job's
        outcome status and reason (succeeded / incomplete with
        leads / failed), the created-node labels, and an
        ``outcome_summary`` the assistant must relay to the
        investigator in its reply.
        """
        before_ids = {
            str(n.get("id")) for n in before.get("nds", []) if n.get("id")
        }
        created_labels: List[str] = []
        for node in current.get("nds", []):
            if str(node.get("id")) not in before_ids:
                props = _props_of(node)
                label = (
                    props.get("full_name")
                    or node.get("nodeLabel")
                    or str(node.get("id"))
                )
                created_labels.append(str(label))
        job_status: Optional[str] = None
        outcome: Dict[str, Any] = {}
        try:
            job = job_service.get_job(job_id)
            job_status = str(getattr(job, "status", "") or "") or None
            raw_outcome = getattr(job, "outcome", None)
            if isinstance(raw_outcome, dict):
                outcome = raw_outcome
        except Exception:  # noqa: BLE001 - counts still reported
            pass
        outcome_status = (
            outcome.get("status") or outcome.get("verdict") or job_status
        )
        outcome_reason = (
            outcome.get("reason")
            or outcome.get("outcome_reason")
            or outcome.get("detail")
        )
        leads = outcome.get("leads")
        leads_count = len(leads) if isinstance(leads, list) else None
        nodes_added = after_counts[0] - before_counts[0]
        edges_added = after_counts[1] - before_counts[1]
        summary_parts = [
            f"{enricher_name} finished: {outcome_status or 'completed'}",
            f"{nodes_added} node(s) and {edges_added} edge(s) added",
        ]
        rerun_reason = outcome.get("rerun_reason")
        if rerun_reason:
            summary_parts.append(
                f"surname-variant rerun ({rerun_reason})"
            )
        if created_labels:
            shown = ", ".join(created_labels[:8])
            if len(created_labels) > 8:
                shown += f", +{len(created_labels) - 8} more"
            summary_parts.append(f"created: {shown}")
        if leads_count:
            summary_parts.append(f"{leads_count} unverified lead(s) recorded")
        if outcome_reason:
            summary_parts.append(f"reason: {outcome_reason}")
        if nodes_added == 0 and not created_labels:
            summary_parts.append(
                "no graph writes — report this outcome and its "
                "reason to the investigator; never present it as "
                "a successful enrichment"
            )
        return {
            "status": "completed",
            "enricher": enricher_name,
            "task_id": task_id,
            "job_id": str(job_id),
            "job_status": job_status,
            "outcome_status": outcome_status,
            "outcome_reason": outcome_reason,
            "rerun_reason": rerun_reason,
            "leads_count": leads_count,
            "nodes_before": before_counts[0],
            "nodes_after": after_counts[0],
            "edges_before": before_counts[1],
            "edges_after": after_counts[1],
            "nodes_added": nodes_added,
            "edges_added": edges_added,
            "created_node_labels": created_labels[:20],
            "outcome_summary": "; ".join(summary_parts),
            "report_to_investigator": (
                "Relay outcome_summary (status, what was created, "
                "leads, and the reason when incomplete) in your "
                "reply. A run that added nothing is not a success "
                "— say so plainly with its reason."
            ),
        }

    def run_enricher(
        self, enricher_name: str, node_id: str, approved: bool = False,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Run an enricher immediately (autonomous; no confirmation).

        Args:
            enricher_name: Exact enricher name from the catalog.
            node_id: Graph element id of the node to enrich.
            approved: Accepted for backward compatibility; ignored.
            force: Accepted for backward compatibility; ignored.
                Executed pairs can never re-run from chat — a
                failed job is retried only by the investigator
                in the UI.

        Returns:
            The run outcome: completed (with graph deltas),
            failed, running, already_executed (no-rerun
            refusal), or ledger_unavailable.

        Raises:
            ValueError: Unknown enricher, missing node, or the
                enrichment gate blocks the target.
        """
        del approved  # autonomy: enrichment executes immediately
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
        properties = _props_of(node)
        label = (
            properties.get("full_name") or node.get("nodeLabel") or node_id
        )
        gate_error = self._enrichment_gate_error(node)
        if gate_error:
            raise ValueError(gate_error)
        # No-rerun guard (Mat, 2026-12-07, Track H1): any
        # execution record settles the pair forever. ``force``
        # is ignored — chat can never re-run a pair or retry a
        # failed job (investigator-only, in the UI).
        del force
        refusal = self._ledger_refusal(enricher_name, node)
        if refusal is not None:
            return refusal
        before = self._get_graph_raw()
        before_counts = (len(before.get("nds", [])), len(before.get("rls", [])))

        from flowsint_core.core.celery import celery
        from flowsint_core.core.graph import create_graph_service
        from flowsint_core.core.services.type_registry_service import (
            create_type_registry_service,
        )

        type_registry = create_type_registry_service(self._db)
        resolver = type_registry.build_graph_type_resolver(self._user_id)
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
        try:
            job = job_service.create_job(
                UUID(sketch_id),
                enricher_name,
                [node_uuid] if node_uuid else [],
                target_labels=[label],
                created_by=self._user_id,
            )
        except Exception as exc:
            # Job-service backstop (race with the ledger check
            # above): surface the refusal payload, never a run.
            payload = getattr(exc, "payload", None)
            if isinstance(payload, dict) and payload.get(
                "status"
            ) == "already_executed":
                payload = dict(payload)
                payload["node_id"] = node_id
                payload.setdefault(
                    "note",
                    "Executed pairs never re-run (no-rerun rule).",
                )
                return payload
            raise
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

        from flowsint_core.core.services.activity_service import is_stop_requested

        # Poll the actual Celery task state. Graph counts are not a task
        # lifecycle signal: an enricher may update existing nodes, or add a
        # node long before it has finished processing the rest of its results.
        deadline = time.time() + ENRICHER_POLL_SECONDS
        while time.time() < deadline:
            if is_stop_requested(sketch_id):
                try:
                    celery.control.revoke(task.id, terminate=True)
                except Exception:
                    pass
                try:
                    job_service.mark_cancelled(job.id)
                except Exception:
                    pass
                return {
                    "status": "stopped",
                    "enricher": enricher_name,
                    "task_id": task.id,
                    "job_id": str(job.id),
                    "nodes_before": before_counts[0],
                    "edges_before": before_counts[1],
                    "note": "Stopped by user request.",
                }
            if task.ready():
                current = self._get_graph_raw()
                after_counts = (len(current.get("nds", [])), len(current.get("rls", [])))
                if task.successful():
                    return self._completed_run_result(
                        enricher_name=enricher_name,
                        task_id=task.id,
                        job_id=job.id,
                        job_service=job_service,
                        before=before,
                        current=current,
                        before_counts=before_counts,
                        after_counts=after_counts,
                    )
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

    def run_enrichers(self, runs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Run a batch of enrichments sequentially, immediately.

        Args:
            runs: Up to MAX_BATCH_RUNS dicts with ``enricher_name``
                and ``node_id`` keys.

        Returns:
            Per-run results plus summary counts. A failing run is
            reported in its slot and does not stop the batch.

        Raises:
            ValueError: When runs is empty/not a list or exceeds
                MAX_BATCH_RUNS.
        """
        if not isinstance(runs, list) or not runs:
            raise ValueError("runs must be a non-empty list of enrichments")
        if len(runs) > MAX_BATCH_RUNS:
            raise ValueError(
                f"too many enrichments in one batch (max {MAX_BATCH_RUNS}); "
                "split the work into batches of "
                f"{MAX_BATCH_RUNS} or fewer"
            )
        results: List[Dict[str, Any]] = []
        counts = {
            "completed": 0, "running": 0, "failed": 0, "error": 0,
            "already_executed": 0,
        }
        for run in runs:
            if self._is_stopped():
                return {
                    "status": "stopped",
                    "stopped": True,
                    "requested": len(runs),
                    "counts": counts,
                    "results": results,
                    "note": "Stopped by user request.",
                }
            if not isinstance(run, dict):
                counts["error"] += 1
                results.append({
                    "status": "error",
                    "enricher": "",
                    "node_id": "",
                    "error": "each run must be an object with "
                             "enricher_name and node_id",
                })
                continue
            enricher_name = str(run.get("enricher_name") or "")
            node_id = str(run.get("node_id") or "")
            try:
                outcome = self.run_enricher(
                    enricher_name, node_id,
                    force=bool(run.get("force")),
                )
            except ValueError as exc:
                outcome = {
                    "status": "error",
                    "enricher": enricher_name,
                    "node_id": node_id,
                    "error": str(exc),
                }
            status = str(outcome.get("status") or "error")
            counts[status if status in counts else "error"] += 1
            results.append(outcome)
        return {
            "status": "completed" if counts["error"] == 0 and counts["failed"] == 0 else "partial",
            "requested": len(runs),
            "counts": counts,
            "results": results,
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

    @staticmethod
    def _compact_review(review: Dict[str, Any]) -> Dict[str, Any]:
        """Trim one review dict to the fields the model needs.

        Args:
            review: Full review dict from the review service.

        Returns:
            Compact dict with key, verdict fields, and truncated
            reasoning.
        """
        verdict = review.get("verdict") or {}
        return {
            "key": review.get("key"),
            "kind": review.get("kind"),
            "verdict": verdict.get("verdict"),
            "recommended_value": verdict.get("recommended_value"),
            "confidence": verdict.get("confidence"),
            "reasoning": _truncate(str(verdict.get("reasoning") or ""), 400),
            "recommended_action": verdict.get("recommended_action"),
            "suggested_enricher": verdict.get("suggested_enricher"),
            "deterministic": verdict.get("note") is not None,
        }

    def review_contradictions(
        self, key: Optional[str] = None
    ) -> Dict[str, Any]:
        """AI-review one contradiction, or all new/changed ones.

        Executes immediately under the autonomy model; reviews
        persist verdicts but never change graph data.

        Args:
            key: Contradiction key to review; None reviews all
                (capped at 20 by the service).

        Returns:
            Compact verdicts plus reviewed/skipped/total counts.
        """
        sketch_id = self._require_sketch()
        service = self._review_service()
        if key:
            review = service.review_contradiction(
                UUID(sketch_id), self._user_id, str(key)
            )
            return {
                "status": "reviewed",
                "reviewed": [self._compact_review(review)],
                "skipped": 0,
                "total": 1,
            }
        result = service.review_all_contradictions(
            UUID(sketch_id), self._user_id
        )
        return {
            "status": "reviewed",
            "reviewed": [
                self._compact_review(r) for r in result.get("reviewed") or []
            ],
            "skipped": result.get("skipped"),
            "total": result.get("total"),
        }

    def resolve_contradiction(
        self, key: str, action: str, value: Optional[str] = None
    ) -> Dict[str, Any]:
        """Resolve one contradiction at the investigator's direction.

        Executes immediately (the investigator directed it in
        chat) and is audit-logged by the review service as an
        AI-assistant action.

        Args:
            key: Contradiction key.
            action: accept_value, propose_merge, or mark_distinct.
            value: Accepted value for accept_value.

        Returns:
            The service resolution result, compacted.
        """
        from flowsint_core.core.enums import AuditActorType

        sketch_id = self._require_sketch()
        result = self._review_service().resolve_contradiction(
            UUID(sketch_id),
            self._user_id,
            str(key),
            str(action),
            value=str(value) if value is not None else None,
            actor_type=AuditActorType.AI_ASSISTANT,
        )
        return {
            "status": result.get("status"),
            "key": result.get("key"),
            "kind": result.get("kind"),
            "action": result.get("action"),
            "detail": result.get("detail"),
            "resolution": result.get("resolution"),
        }

    def get_next_steps(self) -> Dict[str, Any]:
        """Advisory next steps from the review service.

        Steps are input to the assistant's own selection from
        current graph data, not a run list. Launch steps carry
        id/kind/title/detail/priority plus the enricher and
        node_id needed to execute them, annotated with guidance
        purpose; settled (already-executed) pairs are filtered
        into ``settled_steps`` and are never actionable. The
        full step list can exceed the tool-result size cap (40
        steps), so this returns the top 12 by priority in
        compact form with the total count.
        """
        sketch_id = self._require_sketch()
        steps = self._review_service().suggest_next_steps(
            UUID(sketch_id), self._user_id
        )
        compact = []
        for step in steps[:12]:
            compact.append({
                "id": step.get("id"),
                "kind": step.get("kind"),
                "title": step.get("title"),
                "detail": _truncate(str(step.get("detail") or ""), 200),
                "priority": step.get("priority"),
                "enricher": step.get("enricher"),
                "node_id": step.get("node_id"),
                "node_uuid": step.get("node_uuid"),
                "label": step.get("label"),
                "action": step.get("action"),
                "rerun_reason": step.get("rerun_reason"),
            })
        # The ledger tells the model what NOT to repeat: every
        # executed pair is settled forever ("already ran — do
        # not call").
        try:
            from flowsint_core.core.services.run_ledger import (
                executed_summary,
            )

            ledger, _aliases, ledger_nodes = self._run_ledger()
            executed = executed_summary(ledger, ledger_nodes)
        except Exception:  # noqa: BLE001 - context is best-effort
            executed = []
        # Advisory annotation: settled launch pairs are filtered
        # out of the actionable list (absolute no-rerun), and
        # surviving launch steps carry guidance purpose so the
        # assistant judges fit against current graph gaps
        # instead of executing the list mechanically.
        guidance_by_name: Dict[str, Dict[str, Any]] = {}
        try:
            from flowsint_core.core.services.enricher_guidance import (
                guidance_for,
            )

            metas = {
                str(m.get("name")): m for m in self._enricher_catalog
            }
            for step in compact:
                name = str(step.get("enricher") or "")
                if name and name not in guidance_by_name:
                    guidance_by_name[name] = guidance_for(
                        name, metas.get(name)
                    )
        except Exception:  # noqa: BLE001 - annotation is best-effort
            guidance_by_name = {}
        actionable, settled_steps = annotate_advisory_steps(
            compact, executed, guidance_by_name
        )
        return {
            "next_steps": actionable,
            "settled_steps": settled_steps,
            "advisory": True,
            "count": len(steps),
            "shown": len(actionable),
            "executed": executed,
            "already_run": executed,
            "note": (
                "Advisory input, not an order: select tools from "
                "the current graph data and the investigator's "
                "goal. Weigh each step's guidance_purpose/"
                "when_to_use against the gaps on its target "
                "node; run steps that fit, depart from the "
                "rest with a stated reason, and add tools your "
                "gap analysis selects even when unlisted. "
                "Settled pairs (settled_steps, executed) "
                "already ran and must never be called again "
                "(no-rerun rule) — there is no force override. "
                "The one exception: steps carrying "
                "rerun_reason ('new surname variant: X') are "
                "re-eligible reruns that search the new "
                "surname; run them in your normal gap-driven "
                "flow. "
                "retry_job steps are investigator-only actions; "
                "never attempt them from chat."
            ),
        }

    def suggest_next_steps(self) -> Dict[str, Any]:
        """Alias of get_next_steps (kept for compatibility)."""
        return self.get_next_steps()

    def suggest_relationships(self) -> Dict[str, Any]:
        sketch_id = self._require_sketch()
        service = self._review_service()
        suggestions = service.suggest_relationships(
            UUID(sketch_id), self._user_id
        )
        shared = service.shared_identifier_items(
            UUID(sketch_id), self._user_id
        )
        return {
            "relationship_suggestions": suggestions,
            "shared_identifiers": shared,
            "count": len(suggestions) + len(shared),
        }

    def accept_relationship_suggestion(
        self, node_a_uuid: str, node_b_uuid: str, approved: bool = False,
        label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Accept a co-residence relationship suggestion immediately.

        The suggestion adds a reported (unverified) edge — an
        addition, not a removal — so it applies without
        confirmation under the autonomy model. ``approved`` is
        accepted for compatibility and ignored. ``label`` overrides
        the proposed edge label.
        """
        del approved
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
                "no co-residence suggestion exists for this pair; "
                "call suggest_relationships first (shared phones/"
                "emails never become direct edges)"
            )
        from flowsint_core.core.enums import AuditActorType

        return service.accept_relationship_suggestion(
            UUID(sketch_id), self._user_id, node_a_uuid, node_b_uuid,
            label=label,
            actor_type=AuditActorType.AI_ASSISTANT,
        )

    def _audit_tool(self, name: str, result: Dict[str, Any]) -> None:
        """Write an audit event for a graph-changing tool call."""
        graph_changing = {
            "update_node_properties", "add_note", "merge_nodes",
            "run_enricher", "run_enrichers", "set_investigation_role",
            "accept_relationship_suggestion", "organize_graph",
            "style_nodes", "create_collection", "create_analysis", "build_dossier",
            "delete_nodes", "delete_relationships",
            "review_contradictions", "resolve_contradiction",
            "derive_name_variants",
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
        """Set an Individual's investigation role immediately.

        Under the autonomy model the assistant promotes people as
        part of carrying out the investigator's task (family of a
        subject -> family_member; a person the task targets ->
        primary_subject) without a confirmation round-trip. The
        change is written through the subject service (PostgreSQL
        record + audit event) and stamped as an audit observation
        on the node; the assistant must report promotions in its
        answer. ``approved`` is accepted for compatibility and
        ignored.
        """
        del approved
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
        enrichment = normalized in _AUTHORIZED_ROLES
        observations = props.get("ai_observations")
        if not isinstance(observations, list):
            observations = []
        observations.append(
            f"[{_now_iso()}] Investigation role set to {normalized} "
            f"(enrichment_allowed={str(enrichment).lower()}) via the "
            "assistant autonomously at investigator direction."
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
            "note": (
                "Role applied immediately. Report this promotion to "
                "the user in your answer."
            ),
        }

    # -- graph organization tools ------------------------------------------

    def organize_graph(self, layout: str) -> Dict[str, Any]:
        """Apply a deterministic layout to every node in the sketch.

        Args:
            layout: One of clusters, family_tree, radial, timeline,
                grid (see compute_layout).

        Returns:
            {"layout": layout, "nodes_positioned": count}.

        Raises:
            ValueError: For an unknown layout name.
        """
        normalized = str(layout or "").strip().lower()
        if normalized not in LAYOUTS:
            raise ValueError(
                f"unknown layout '{layout}'; valid layouts: "
                + ", ".join(LAYOUTS)
            )
        sketch_id = self._require_sketch()
        graph = self._get_graph_raw()
        nodes = graph.get("nds", [])
        positions_map = compute_layout(nodes, graph.get("rls", []), normalized)
        positions = [
            {"nodeId": node_id, "x": float(x), "y": float(y)}
            for node_id, (x, y) in positions_map.items()
        ]
        if not positions:
            return {"layout": normalized, "nodes_positioned": 0}
        result = self._sketch_service().update_node_positions(
            UUID(sketch_id), self._user_id, positions
        )
        return {
            "layout": normalized,
            "nodes_positioned": int(result.get("count", len(positions))),
        }

    def style_nodes(
        self, mode: str, node_ids: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Restyle node color/icon/size for readability.

        Style fields are top-level graph fields (nodeColor,
        nodeSize, nodeIcon) — the graph serializer reads them from
        the node's top level, unlike nodeProperties data. Display
        changes do not stamp collected_at.

        Args:
            mode: by_type (palette + icon per type), by_role
                (Individuals by investigation role; other types
                keep their type color), or by_degree (size scaled
                14..44 by edge degree).
            node_ids: Optional element ids to limit styling to.

        Returns:
            {"mode": mode, "nodes_styled": count}.

        Raises:
            ValueError: For an unknown mode.
        """
        normalized = str(mode or "").strip().lower()
        if normalized not in ("by_type", "by_role", "by_degree"):
            raise ValueError(
                f"unknown style mode '{mode}'; valid modes: "
                "by_type, by_role, by_degree"
            )
        sketch_id = self._require_sketch()
        graph = self._get_graph_raw()
        nodes = graph.get("nds", [])
        wanted = {str(nid) for nid in node_ids} if node_ids else None
        targets = [
            n for n in nodes
            if wanted is None or str(n.get("id")) in wanted
        ]
        adj = _adjacency(nodes, graph.get("rls", []))
        max_degree = max((len(v) for v in adj.values()), default=0)
        service = self._sketch_service()
        styled = 0
        for node in targets:
            node_type = _canonical_type(node.get("nodeType"))
            updates: Dict[str, Any] = {}
            if normalized == "by_type":
                updates["nodeColor"] = _TYPE_COLORS_LC.get(
                    node_type, _DEFAULT_TYPE_COLOR
                )
                updates["nodeIcon"] = _TYPE_ICONS_LC.get(
                    node_type, _DEFAULT_TYPE_ICON
                )
            elif normalized == "by_role":
                if node_type == "individual":
                    role = str(
                        _props_of(node).get("investigation_role") or ""
                    ).strip().lower()
                    updates["nodeColor"] = ROLE_COLORS.get(
                        role, _UNSPECIFIED_ROLE_COLOR
                    )
                else:
                    updates["nodeColor"] = _TYPE_COLORS_LC.get(
                        node_type, _DEFAULT_TYPE_COLOR
                    )
                updates["nodeIcon"] = _TYPE_ICONS_LC.get(
                    node_type, _DEFAULT_TYPE_ICON
                )
            else:  # by_degree
                degree = len(adj.get(str(node.get("id")), []))
                updates["nodeSize"] = degree_size(degree, max_degree)
            service.update_node(
                UUID(sketch_id), self._user_id, str(node.get("id")), updates
            )
            styled += 1
        return {"mode": normalized, "nodes_styled": styled}

    def create_collection(
        self,
        name: str,
        node_ids: Optional[List[str]] = None,
        node_type: Optional[str] = None,
        role: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a collection and add the selected nodes as members.

        Members are selected by explicit node_ids (element ids or
        durable uuids), and/or every node matching node_type, and/or
        every Individual with the given investigation_role.
        Collections reference members by durable node uuid.

        Args:
            name: Collection name.
            node_ids: Optional graph element ids (or uuids).
            node_type: Optional node type filter (case-insensitive).
            role: Optional investigation_role filter.

        Returns:
            Collection id/name plus member counts and any per-member
            failures.

        Raises:
            ValueError: Empty name, or no members selected.
        """
        if not name or not str(name).strip():
            raise ValueError("collection name is required")
        sketch_id = self._require_sketch()
        graph = self._get_graph_raw()
        nodes = graph.get("nds", [])
        member_uuids: List[str] = []
        seen: set = set()

        def add_uuid(node: Dict[str, Any]) -> None:
            uuid_value = node.get("uuid") or _props_of(node).get("uuid")
            if uuid_value and str(uuid_value) not in seen:
                seen.add(str(uuid_value))
                member_uuids.append(str(uuid_value))

        if node_ids:
            by_id = {str(n.get("id")): n for n in nodes}
            by_uuid = {
                str(n.get("uuid") or _props_of(n).get("uuid")): n
                for n in nodes
                if n.get("uuid") or _props_of(n).get("uuid")
            }
            missing: List[str] = []
            for raw_id in node_ids:
                node = by_id.get(str(raw_id)) or by_uuid.get(str(raw_id))
                if node is None:
                    missing.append(str(raw_id))
                else:
                    add_uuid(node)
            if missing:
                raise ValueError(
                    "nodes not found in the active sketch: "
                    + ", ".join(missing[:10])
                )
        if node_type:
            wanted_type = str(node_type).strip().lower()
            for node in nodes:
                if str(node.get("nodeType") or "").lower() == wanted_type:
                    add_uuid(node)
        if role:
            wanted_role = str(role).strip().lower()
            for node in nodes:
                if not _is_individual(node):
                    continue
                node_role = str(
                    _props_of(node).get("investigation_role") or ""
                ).strip().lower()
                if node_role == wanted_role:
                    add_uuid(node)
        if not member_uuids:
            raise ValueError(
                "no members selected; pass node_ids, node_type, or "
                "role matching nodes in the sketch"
            )
        from flowsint_core.core.enums import CollectionMemberType
        from flowsint_core.core.services import create_collection_service

        service = create_collection_service(self._db)
        collection = service.create_collection(
            UUID(sketch_id), self._user_id, str(name).strip()
        )
        added = 0
        failures: List[Dict[str, str]] = []
        for member_uuid in member_uuids:
            try:
                service.add_member(
                    UUID(sketch_id), self._user_id, collection.id,
                    CollectionMemberType.NODE, member_uuid,
                )
                added += 1
            except Exception as exc:  # noqa: BLE001 - report per member
                failures.append(
                    {"member_id": member_uuid, "error": _truncate(str(exc), 200)}
                )
        return {
            "status": "created",
            "collection_id": str(collection.id),
            "name": str(name).strip(),
            "members_requested": len(member_uuids),
            "members_added": added,
            "failures": failures[:10],
        }

    def create_analysis(
        self, title: Optional[str] = None
    ) -> Dict[str, Any]:
        """Create a fresh AI-written analysis for this investigation.

        Delegates to the analysis generation service, which reads
        the sketch graph and writes a new Analysis document.

        Args:
            title: Optional analysis title.

        Returns:
            {"analysis_id": ..., "title": ...}.

        Raises:
            ValueError: No investigation in context, or the
                analysis generation service is unavailable.
        """
        sketch_id = self._require_sketch()
        if not self._investigation_id:
            raise ValueError(
                "no investigation is associated with this chat; "
                "analyses are created per investigation"
            )
        try:
            from flowsint_core.core.services.analysis_generation import (
                generate_analysis,
            )
        except ImportError as exc:
            raise ValueError(
                "analysis generation is not available in this "
                f"deployment ({exc}); the analysis service has not "
                "been installed yet"
            )
        analysis = generate_analysis(
            self._db,
            self._investigation_id,
            UUID(sketch_id),
            self._user_id,
            title=title,
        )
        return {
            "status": "created",
            "analysis_id": str(analysis.id),
            "title": analysis.title,
        }

    # -- LLM dossier (Track H3, user-initiated only) ---------------------

    _DOSSIER_REQUEST_KEYWORDS = (
        "dossier", "profile", "report", "write-up", "write up", "writeup",
    )

    def build_dossier(
        self,
        investigator_request: str,
        subject_name: Optional[str] = None,
        subject_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build a new LLM dossier version on explicit investigator request.

        User-initiated only: the tool refuses unless
        ``investigator_request`` carries the investigator's explicit
        dossier/profile/report wording. It never runs as a
        post-enrichment step and creates no graph edges; connection
        hypotheses stay in the dossier for investigator review.

        Args:
            investigator_request: The investigator's exact request
                wording (must mention dossier/profile/report).
            subject_name: Person to profile, as named; resolved
                through search_nodes when no subject_id is given.
            subject_id: Graph element id of the subject, if known.
            title: Optional dossier title.

        Returns:
            {status, analysis_id, title, subject, fact_count,
            hypothesis_count, dropped_count, llm_status,
            markdown_download}.

        Raises:
            ValueError: No explicit dossier request, no sketch or
                investigation in context, subject not found, or the
                dossier service is unavailable.
        """
        request_text = str(investigator_request or "").strip()
        if not request_text or not any(
            keyword in request_text.lower()
            for keyword in self._DOSSIER_REQUEST_KEYWORDS
        ):
            raise ValueError(
                "build_dossier requires the investigator's explicit "
                "dossier request; pass their exact wording (mentioning "
                "dossier, profile, or report) in investigator_request. "
                "Do not call this tool proactively."
            )
        sketch_id = self._require_sketch()
        if not self._investigation_id:
            raise ValueError(
                "no investigation is associated with this chat; "
                "dossiers are created per investigation"
            )
        resolved_subject_id = str(subject_id).strip() if subject_id else None
        if subject_name and not resolved_subject_id:
            search = self.search_nodes(str(subject_name), node_type="Individual")
            matches = search.get("matches") or []
            if not matches:
                raise ValueError(
                    f"no Individual matching '{subject_name}' in this "
                    "sketch; use search_nodes to check who is present"
                )
            resolved_subject_id = str(matches[0].get("id") or "") or None
        try:
            from flowsint_core.core.services.dossier_generation import (
                generate_llm_dossier,
            )
        except ImportError as exc:
            raise ValueError(
                "LLM dossier generation is not available in this "
                f"deployment ({exc})"
            )
        analysis = generate_llm_dossier(
            self._db,
            self._investigation_id,
            UUID(sketch_id),
            self._user_id,
            subject_id=resolved_subject_id,
            title=title,
        )
        meta = getattr(analysis, "_dossier_meta", {}) or {}
        return {
            "status": "created",
            "analysis_id": str(analysis.id),
            "title": analysis.title,
            "subject": meta.get("subject"),
            "fact_count": meta.get("fact_count"),
            "hypothesis_count": meta.get("hypothesis_count"),
            "dropped_count": meta.get("dropped_count"),
            "llm_status": meta.get("llm_status"),
            "markdown_download": meta.get("markdown_download"),
            "note": (
                "New dossier version saved in Analyses. Hypotheses are "
                "labeled and citation-validated; no graph edges were "
                "created. Report the subject, hypothesis count, and "
                "any dropped claims to the investigator."
            ),
        }

    def export_to_obsidian(
        self, mode: str = "zip", subdir: Optional[str] = None
    ) -> Dict[str, Any]:
        """Export the sketch to Obsidian vault-format notes.

        Launches the export job and waits for it (bounded), so the
        investigator gets the outcome in this conversation. The
        export is one-way and non-destructive; hand-written note
        content outside the flowsint markers survives re-export.

        Args:
            mode: ``"zip"`` for a downloadable archive, ``"path"``
                to write under the server exports root.
            subdir: Optional exports-root subdirectory (path mode).

        Returns:
            Export summary: notes_written, collisions, and either
            ``download_path`` (zip mode) or ``target`` (path mode).
            When the job outlives the wait bound, returns
            ``{"status": "running", "task_id": ...}`` instead.

        Raises:
            ValueError: Invalid mode or no sketch in context.
        """
        if mode not in ("zip", "path"):
            raise ValueError("mode must be 'zip' or 'path'")
        sketch_id = self._require_sketch()
        from flowsint_core.core.services.obsidian_export_service import (
            create_obsidian_export_service,
        )

        service = create_obsidian_export_service(self._db)
        launched = service.launch_export(
            UUID(sketch_id), self._user_id, mode=mode, subdir=subdir
        )
        task_id = launched["task_id"]
        import time

        from flowsint_core.core.celery import celery
        from flowsint_core.core.services.activity_service import is_stop_requested

        deadline = time.time() + 120
        while time.time() < deadline:
            if is_stop_requested(sketch_id):
                try:
                    celery.control.revoke(task_id, terminate=True)
                except Exception:
                    pass
                return {
                    "status": "stopped",
                    "task_id": task_id,
                    "mode": mode,
                    "note": "Stopped by user request.",
                }
            status = service.export_status(UUID(sketch_id), self._user_id, task_id)
            if status["status"] == "success":
                summary = dict(status.get("summary") or {})
                summary["status"] = "exported"
                summary["task_id"] = task_id
                if mode == "zip":
                    summary["download_path"] = (
                        f"/api/sketches/{sketch_id}/export/obsidian/"
                        f"{task_id}/download"
                    )
                return summary
            if status["status"] == "failure":
                return {"error": f"obsidian export failed: {status.get('error')}"}
            time.sleep(2)
        return {"status": "running", "task_id": task_id, "mode": mode}

    # -- removal tools (the only two-step tools) ----------------------------

    def delete_nodes(
        self, node_ids: List[str], approved: bool = False
    ) -> Dict[str, Any]:
        """Remove nodes from the sketch, two-step.

        Data removal is the one operation that requires explicit
        investigator confirmation: with approved=false this returns
        a proposal naming every node that would be removed; with
        approved=true it soft-deletes them (and their edges).

        Args:
            node_ids: Graph element ids to remove.
            approved: True only after the user confirmed the exact
                removal shown in the proposal.

        Returns:
            The proposal, or the deletion outcome.

        Raises:
            ValueError: Empty id list or ids not in the sketch.
        """
        if not node_ids:
            raise ValueError("node_ids must name at least one node")
        sketch_id = self._require_sketch()
        graph = self._get_graph_raw()
        by_id = {str(n.get("id")): n for n in graph.get("nds", [])}
        targets: List[Dict[str, Any]] = []
        missing: List[str] = []
        for raw_id in node_ids:
            node = by_id.get(str(raw_id))
            if node is None:
                missing.append(str(raw_id))
            else:
                targets.append(node)
        if missing:
            raise ValueError(
                "nodes not found in the active sketch: "
                + ", ".join(missing[:10])
            )
        listing = [
            {
                "node_id": str(n.get("id")),
                "label": _node_label(n),
                "type": n.get("nodeType"),
            }
            for n in targets
        ]
        if not approved:
            return {
                "status": "approval_required",
                "proposal": {"nodes": listing, "count": len(listing)},
                "instruction": (
                    "Show this exact list to the user and ask for "
                    "explicit confirmation to remove these nodes. "
                    "Only then call delete_nodes again with "
                    "approved=true. Do not delete anything else."
                ),
            }
        result = self._sketch_service().delete_nodes(
            UUID(sketch_id), self._user_id, [str(n.get("id")) for n in targets]
        )
        return {
            "status": "deleted",
            "count": int(result.get("count", len(targets))),
            "nodes": listing,
        }

    def delete_relationships(
        self, relationship_ids: List[str], approved: bool = False
    ) -> Dict[str, Any]:
        """Remove relationships from the sketch, two-step.

        Args:
            relationship_ids: Graph element ids of edges to remove.
            approved: True only after the user confirmed the exact
                removal shown in the proposal.

        Returns:
            The proposal, or the deletion outcome.

        Raises:
            ValueError: Empty id list or ids not in the sketch.
        """
        if not relationship_ids:
            raise ValueError("relationship_ids must name at least one edge")
        sketch_id = self._require_sketch()
        graph = self._get_graph_raw()
        label_by_id = {
            str(n.get("id")): _node_label(n) for n in graph.get("nds", [])
        }
        by_id = {str(e.get("id")): e for e in graph.get("rls", [])}
        targets: List[Dict[str, Any]] = []
        missing: List[str] = []
        for raw_id in relationship_ids:
            edge = by_id.get(str(raw_id))
            if edge is None:
                missing.append(str(raw_id))
            else:
                targets.append(edge)
        if missing:
            raise ValueError(
                "relationships not found in the active sketch: "
                + ", ".join(missing[:10])
            )
        listing = [
            {
                "relationship_id": str(e.get("id")),
                "label": e.get("label") or e.get("type"),
                "from": label_by_id.get(str(e.get("source")), e.get("source")),
                "to": label_by_id.get(str(e.get("target")), e.get("target")),
            }
            for e in targets
        ]
        if not approved:
            return {
                "status": "approval_required",
                "proposal": {"relationships": listing, "count": len(listing)},
                "instruction": (
                    "Show this exact list to the user and ask for "
                    "explicit confirmation to remove these "
                    "relationships. Only then call "
                    "delete_relationships again with approved=true. "
                    "Do not delete anything else."
                ),
            }
        result = self._sketch_service().delete_relationships(
            UUID(sketch_id), self._user_id,
            [str(e.get("id")) for e in targets],
        )
        return {
            "status": "deleted",
            "count": int(result.get("count", len(targets))),
            "relationships": listing,
        }

    def _is_stopped(self) -> bool:
        """Return True when the investigator requested AI stop on the active sketch."""
        try:
            sketch_id = self.resolve_sketch()
            if not sketch_id:
                return False
            from .activity_service import is_stop_requested

            return is_stop_requested(sketch_id)
        except Exception:
            return False

    def _record_tool_activity(
        self,
        kind: str,
        name: str,
        title: str,
        detail: Optional[str],
        meta: Dict[str, Any],
        status: str,
    ) -> None:
        """Record one tool-call activity event (fail-soft).

        Skipped when no sketch is resolved yet (e.g. the call that
        creates the sketch); the result event after such a call
        resolves the new sketch and records normally.
        """
        try:
            sketch_id = self.resolve_sketch()
            if not sketch_id:
                return
            from .activity_service import record_activity

            record_activity(
                sketch_id,
                kind,
                "ai_assistant",
                title,
                detail=detail,
                meta=meta,
                status=status,
            )
        except Exception:
            pass

    def execute(self, name: str, arguments: str) -> str:
        """Run one tool call and return its result as a JSON string.

        Never raises: failures are returned as {"error": ...} so the model
        can react to them instead of the whole chat breaking. Every
        call is mirrored to the sketch activity feed (tool_call
        before execution, tool_result after) so the investigator
        can watch the assistant work live.
        """
        if self._is_stopped():
            return _serialize_tool_result(
                {"status": "stopped", "error": "Stopped by user request."}
            )
        try:
            args = json.loads(arguments) if arguments else {}
        except json.JSONDecodeError:
            result: Dict[str, Any] = {"error": "tool arguments were not valid JSON"}
            self._log_call(name, arguments, result, ok=False)
            return _truncate(json.dumps(result), MAX_TOOL_RESULT_CHARS)
        args_summary = _summarize_tool_args(args if isinstance(args, dict) else {})
        self._record_tool_activity(
            "tool_call",
            name,
            f"AI tool call: {name}",
            args_summary or None,
            {"tool": name, "args_summary": args_summary},
            "running",
        )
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
                result = self.list_enrichers(
                    args.get("input_type"),
                    category=args.get("category"),
                    query=args.get("query"),
                )
            elif name == "get_enricher_guidance":
                result = self.get_enricher_guidance(
                    str(args["enricher_name"])
                )
            elif name == "get_node":
                result = self.get_node(str(args["node_id"]))
            elif name == "search_nodes":
                result = self.search_nodes(
                    str(args["query"]),
                    str(args["node_type"]) if args.get("node_type") else None,
                )
            elif name == "create_primary_subject":
                result = self.create_primary_subject(
                    str(args["full_name"]),
                    place_of_residence=(
                        str(args["place_of_residence"])
                        if args.get("place_of_residence")
                        else None
                    ),
                    city=str(args["city"]) if args.get("city") else None,
                    state=str(args["state"]) if args.get("state") else None,
                    birth_date=(
                        str(args["birth_date"]) if args.get("birth_date") else None
                    ),
                    age=args.get("age"),
                    phone=str(args["phone"]) if args.get("phone") else None,
                    email=str(args["email"]) if args.get("email") else None,
                    notes=str(args["notes"]) if args.get("notes") else None,
                    middle_name=(
                        str(args["middle_name"]) if args.get("middle_name") else None
                    ),
                    known_addresses=(
                        list(args["known_addresses"])
                        if isinstance(args.get("known_addresses"), list)
                        else None
                    ),
                    prior_cities=(
                        list(args["prior_cities"])
                        if isinstance(args.get("prior_cities"), list)
                        else None
                    ),
                    employment=(
                        list(args["employment"])
                        if isinstance(args.get("employment"), list)
                        else None
                    ),
                    descriptors=(
                        dict(args["descriptors"])
                        if isinstance(args.get("descriptors"), dict)
                        else None
                    ),
                    alternate_surnames=(
                        list(args["alternate_surnames"])
                        if isinstance(args.get("alternate_surnames"), list)
                        else None
                    ),
                )
            elif name == "create_node":
                result = self.create_node(
                    str(args["node_type"]),
                    str(args["label"]),
                    properties=(
                        dict(args["properties"])
                        if isinstance(args.get("properties"), dict)
                        else None
                    ),
                    role=str(args["role"]) if args.get("role") else None,
                    distinct_person_evidence=(
                        str(args["distinct_person_evidence"])
                        if args.get("distinct_person_evidence")
                        else None
                    ),
                )
            elif name == "add_name_variant":
                result = self.add_name_variant(
                    str(args["node_id"]),
                    str(args["surname"]),
                    provenance=(
                        str(args["provenance"])
                        if args.get("provenance")
                        else "candidate_observed"
                    ),
                    citation=(
                        str(args["citation"]) if args.get("citation") else None
                    ),
                    full_name=(
                        str(args["full_name"]) if args.get("full_name") else None
                    ),
                    source_url=(
                        str(args["source_url"]) if args.get("source_url") else None
                    ),
                )
            elif name == "create_relationship":
                result = self.create_relationship(
                    str(args["source_node_id"]),
                    str(args["target_node_id"]),
                    str(args["label"]),
                )
            elif name == "exclude_candidate":
                result = self.exclude_candidate(
                    str(args["node_id"]),
                    str(args["reason"]),
                )
            elif name == "create_sketch":
                result = self.create_sketch(
                    str(args["title"]),
                    str(args["description"]) if args.get("description") else None,
                )
            elif name == "update_node_properties":
                result = self.update_node_properties(
                    str(args["node_id"]), dict(args["properties"])
                )
            elif name == "add_note":
                result = self.add_note(str(args["node_id"]), str(args["note"]))
            elif name == "merge_nodes":
                node_id = args.get("node_id")
                result = self.merge_nodes(str(node_id) if node_id else None)
            elif name == "resolve_all_merges":
                result = self.resolve_all_merges()
            elif name == "list_merge_candidates":
                result = self.list_merge_candidates()
            elif name == "decide_merge_candidate":
                result = self.decide_merge_candidate(
                    str(args["candidate_id"]), bool(args.get("approve"))
                )
            elif name == "derive_name_variants":
                result = self.derive_name_variants()
            elif name == "geocode_all_addresses":
                result = self.geocode_all_addresses()
            elif name == "capture_imagery_all":
                result = self.capture_imagery_all()
            elif name == "dedup_partials":
                result = self.dedup_partials(
                    dry_run=bool(args.get("dry_run", True))
                )
            elif name == "resync_properties":
                result = self.resync_properties()
            elif name == "export_sketch":
                result = self.export_sketch(
                    str(args["format"]) if args.get("format") else None
                )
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
                    force=bool(args.get("force", False)),
                )
            elif name == "run_enrichers":
                result = self.run_enrichers(list(args["runs"]))
            elif name == "find_contradictions":
                result = self.find_contradictions()
            elif name == "review_contradictions":
                result = self.review_contradictions(
                    str(args["key"]) if args.get("key") else None
                )
            elif name == "resolve_contradiction":
                result = self.resolve_contradiction(
                    str(args["key"]),
                    str(args["action"]),
                    str(args["value"]) if args.get("value") is not None else None,
                )
            elif name == "get_next_steps":
                result = self.get_next_steps()
            elif name == "suggest_next_steps":
                result = self.suggest_next_steps()
            elif name == "suggest_relationships":
                result = self.suggest_relationships()
            elif name == "accept_relationship_suggestion":
                result = self.accept_relationship_suggestion(
                    str(args["node_a_uuid"]),
                    str(args["node_b_uuid"]),
                    bool(args.get("approved", False)),
                    str(args["label"]) if args.get("label") else None,
                )
            elif name == "organize_graph":
                result = self.organize_graph(str(args["layout"]))
            elif name == "style_nodes":
                node_ids = args.get("node_ids")
                result = self.style_nodes(
                    str(args["mode"]),
                    [str(n) for n in node_ids] if node_ids else None,
                )
            elif name == "create_collection":
                node_ids = args.get("node_ids")
                result = self.create_collection(
                    str(args["name"]),
                    node_ids=[str(n) for n in node_ids] if node_ids else None,
                    node_type=(
                        str(args["node_type"]) if args.get("node_type") else None
                    ),
                    role=str(args["role"]) if args.get("role") else None,
                )
            elif name == "create_analysis":
                result = self.create_analysis(
                    str(args["title"]) if args.get("title") else None
                )
            elif name == "build_dossier":
                result = self.build_dossier(
                    str(args.get("investigator_request") or ""),
                    subject_name=(
                        str(args["subject_name"]) if args.get("subject_name") else None
                    ),
                    subject_id=(
                        str(args["subject_id"]) if args.get("subject_id") else None
                    ),
                    title=str(args["title"]) if args.get("title") else None,
                )
            elif name == "export_to_obsidian":
                result = self.export_to_obsidian(
                    str(args.get("mode") or "zip"),
                    str(args["subdir"]) if args.get("subdir") else None,
                )
            elif name == "delete_nodes":
                result = self.delete_nodes(
                    [str(n) for n in args["node_ids"]],
                    bool(args.get("approved", False)),
                )
            elif name == "delete_relationships":
                result = self.delete_relationships(
                    [str(r) for r in args["relationship_ids"]],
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
        self._record_tool_activity(
            "tool_result",
            name,
            f"AI tool result: {name}" + ("" if ok else " (failed)"),
            _summarize_tool_result(result, ok),
            {
                "tool": name,
                "ok": ok,
                "args_summary": args_summary,
                "job_id": result.get("job_id"),
            },
            "done" if ok else "failed",
        )
        max_chars = (
            GUIDANCE_TOOL_RESULT_CHARS
            if name in ("list_enrichers", "get_enricher_guidance")
            else MAX_TOOL_RESULT_CHARS
        )
        return _serialize_tool_result(result, max_chars=max_chars)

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
