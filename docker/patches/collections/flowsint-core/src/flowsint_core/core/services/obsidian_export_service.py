"""Flowsint → Obsidian one-way export (backlog T76).

Renders a sketch graph into Obsidian vault-format Markdown notes
matching the investigator's vault conventions (``02-Entities``
folders by type, ``PERSON - Name`` style filenames, YAML
frontmatter with per-field provenance and a validation block,
wikilinked relationships). The export is one-way: Flowsint is the
source of truth and the vault is a reading surface. There is no
round-trip import.

Re-export safety: generated body content lives between
``<!-- flowsint:begin -->`` / ``<!-- flowsint:end -->`` markers.
Hand-written content outside the markers is preserved verbatim,
and frontmatter keys the export does not own are preserved
verbatim (raw block copy, no YAML round-trip). When an existing
note has no markers, the generated block is inserted at the top
of the body and the previous body is kept below it untouched.

Filename rule: ``{PREFIX} - {label}.md`` inside the type folder.
Namesake collisions (two entities with the same type and label)
are disambiguated with a short uuid suffix:
``PERSON - John Smith (a1b2c3d4).md``. The rule is deterministic
for a given graph, so wikilinks stay stable across re-exports.

The rendering core is pure (plain dicts in, note text out) so it
is unit-testable without Neo4j/PostgreSQL; ``ObsidianExportService``
binds it to the graph, observation, classification, and subject
stores and runs as a Celery job with activity-feed emission.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import MergeCandidateStatus
from ..repositories import (
    InvestigationRepository,
    MergeCandidateRepository,
    ObservationRepository,
    RelationshipClassificationRepository,
    SketchRepository,
)
from .base import BaseService
from .exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)

BEGIN_MARKER = "<!-- flowsint:begin -->"
END_MARKER = "<!-- flowsint:end -->"

# Flowsint nodeType (lowercase) -> (vault folder, filename prefix,
# frontmatter entity_type). Mirrors the investigator's vault layout
# under 02-Entities/.
TYPE_MAP: Dict[str, Tuple[str, str, str]] = {
    "individual": ("Persons", "PERSON", "person"),
    "location": ("Addresses", "ADDR", "address"),
    "phone": ("Phones", "PHONE", "phone"),
    "email": ("Emails", "EMAIL", "email"),
    "username": ("Usernames", "USER", "username"),
    "document": ("Documents", "DOC", "document"),
    "image": ("Images", "IMG", "image"),
    "courtcase": ("CourtRecords", "COURT", "court"),
    "organization": ("Organizations", "ORG", "organization"),
    "domain": ("Domains", "DOMAIN", "domain"),
    "website": ("Domains", "SITE", "website"),
    "ip": ("Domains", "IP", "ip"),
    "socialmedia": ("SocialMedia", "SOCIAL", "social"),
    "socialaccount": ("SocialMedia", "SOCIAL", "social"),
    "cryptowallet": ("Documents", "WALLET", "wallet"),
    "bankaccount": ("Documents", "ACCOUNT", "account"),
}

# Node properties that are graph internals or display plumbing,
# never exported as facts.
_INTERNAL_PROPS = frozenset({
    "uuid", "sketch_id", "deleted_at", "nodeLabel", "nodeImage",
    "nodeColor", "nodeSize", "nodeIcon", "nodeFlag", "nodeShape",
    "x", "y", "merged_into", "merge_sources", "merged_from",
})

# Properties rendered in dedicated sections instead of the facts
# table (photos, long text, identity plumbing).
_SECTION_PROPS = frozenset({
    "photo_url", "photo_urls", "notes", "note", "annotation",
    "summary", "description", "text", "content",
})

_ROLE_TEXT = {
    "primary_subject": "primary subject",
    "family_member": "family member",
    "related_person": "related person (restricted)",
    "associate": "associate (restricted)",
    "candidate_subject": "candidate subject (restricted)",
    "secondary_subject": "secondary subject (restricted)",
    "witness": "witness (restricted)",
    "organization_contact": "organization contact (restricted)",
}


# ---------------------------------------------------------------------------
# Pure helpers: labels, filenames, YAML
# ---------------------------------------------------------------------------

def type_layout(node_type: str) -> Tuple[str, str, str]:
    """Return (folder, prefix, entity_type) for a Flowsint node type.

    Args:
        node_type: Flowsint nodeType value (any case).

    Returns:
        Vault folder name, filename prefix, and frontmatter
        entity_type. Unknown types fall back to a capitalized
        plural folder and an uppercased prefix.
    """
    key = (node_type or "").strip().lower()
    if key in TYPE_MAP:
        return TYPE_MAP[key]
    folder = (key.capitalize() + "s") if key else "Entities"
    prefix = (key.upper()[:8] or "ENTITY")
    return folder, prefix, key or "entity"


def sanitize_filename_component(label: str) -> str:
    """Make a label safe for use inside a note filename.

    Removes path separators and other filename-hostile characters,
    collapses whitespace, and caps length. Commas and parentheses
    are kept (the vault uses them, e.g. ``ADDR - 1001 E Voorhees
    St, Terre Haute, IN 47802``).

    Args:
        label: Raw entity label.

    Returns:
        A filename-safe component (never empty).
    """
    text = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", str(label or ""))
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > 140:
        text = text[:140].rstrip(" .")
    return text or "Untitled"


def format_phone_label(number: str) -> str:
    """Format a US phone number the vault way: ``(812) 555-0100``.

    Args:
        number: Raw number (E.164 or otherwise).

    Returns:
        ``(AAA) BBB-CCCC`` for 10/11-digit US numbers, else the
        number unchanged.
    """
    digits = re.sub(r"\D", "", str(number or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return str(number or "").strip()


def _props(node: Dict[str, Any]) -> Dict[str, Any]:
    """Flat property dict for a serialized graph node."""
    raw = node.get("nodeProperties") or node.get("props") or {}
    if not isinstance(raw, dict):
        return {}
    props: Dict[str, Any] = {}
    for key, value in raw.items():
        short = str(key).split(".", 1)[-1] if "." in str(key) else str(key)
        if value is not None and value != "":
            props[short] = value
    return props


def node_label(node: Dict[str, Any]) -> str:
    """Display label for a graph node (filename + title source)."""
    props = _props(node)
    ntype = str(node.get("nodeType") or node.get("type") or "").lower()
    if ntype == "phone":
        return format_phone_label(str(props.get("number") or props.get("value") or node.get("nodeLabel") or ""))
    if ntype == "location":
        parts = [props.get("address"), props.get("city"), props.get("state"), props.get("zip")]
        label = ", ".join(str(p) for p in parts if p)
        if label:
            return label
    if ntype == "courtcase":
        case_no = props.get("case_number") or props.get("number")
        style = props.get("style") or props.get("title")
        if case_no and style:
            return f"{case_no} - {style}"
        if case_no:
            return str(case_no)
    if ntype == "socialaccount":
        top_label = node.get("nodeLabel") or node.get("label")
        if top_label:
            return str(top_label)
        username = props.get("username")
        handle = (
            username.get("value") or username.get("nodeLabel")
            if isinstance(username, dict) else username
        )
        platform = props.get("platform")
        if handle and platform:
            return f"{handle}@{platform}"
        if handle:
            return str(handle)
    if ntype in ("website", "domain"):
        raw_url = str(props.get("url") or props.get("domain")
                      or node.get("nodeLabel") or "")
        host = re.sub(r"^https?://", "", raw_url).strip("/")
        if host:
            return host
    for key in ("full_name", "name", "title", "email", "username",
                "value", "number", "url", "domain", "address"):
        value = props.get(key)
        if isinstance(value, (str, int, float)) and value:
            return str(value)
    return str(node.get("nodeLabel") or node.get("label") or ntype or "Entity")


def note_stem(node: Dict[str, Any]) -> str:
    """Note filename stem (no extension) before collision handling."""
    _, prefix, _ = type_layout(str(node.get("nodeType") or node.get("type") or ""))
    return f"{prefix} - {sanitize_filename_component(node_label(node))}"


def assign_note_paths(
    nodes: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, str], int]:
    """Assign each node a vault-relative note path.

    Args:
        nodes: Serialized graph nodes (each with ``id``/``uuid``).

    Returns:
        ``(paths, collisions)`` where ``paths`` maps node id to
        ``02-Entities/{folder}/{stem}.md`` and ``collisions``
        counts nodes that needed a uuid suffix.
    """
    stems: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        folder, _, _ = type_layout(str(node.get("nodeType") or node.get("type") or ""))
        stems[f"{folder}/{note_stem(node)}"].append(node)
    paths: Dict[str, str] = {}
    collisions = 0
    for key, group in stems.items():
        folder, stem = key.split("/", 1)
        for node in group:
            name = stem
            if len(group) > 1:
                collisions += 1
                suffix = str(node.get("uuid") or node.get("id") or "")[:8] or "dup"
                name = f"{stem} ({suffix})"
            paths[str(node.get("id"))] = f"02-Entities/{folder}/{name}.md"
    return paths, collisions


def wikilink(path: str) -> str:
    """Obsidian wikilink for a vault-relative note path."""
    stem = path.rsplit("/", 1)[-1]
    if stem.endswith(".md"):
        stem = stem[:-3]
    return f"[[{stem}]]"


def _yaml_scalar(value: Any) -> str:
    """Render one YAML scalar (quoted when needed)."""
    if value is None:
        return "''"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text == "":
        return "''"
    if re.search(r"[:#\[\]{}&*!|>'\"%@`,\n]|^\s|\s$|^-", text) or text.lower() in (
        "true", "false", "null", "~", "yes", "no",
    ):
        return "'" + text.replace("'", "''") + "'"
    return text


def render_yaml(data: Dict[str, Any], indent: int = 0) -> List[str]:
    """Render a dict as YAML lines (subset: scalars, lists, dicts)."""
    pad = "  " * indent
    lines: List[str] = []
    for key, value in data.items():
        if isinstance(value, dict):
            if not value:
                lines.append(f"{pad}{key}: {{}}")
            else:
                lines.append(f"{pad}{key}:")
                lines.extend(render_yaml(value, indent + 1))
        elif isinstance(value, (list, tuple)):
            if not value:
                lines.append(f"{pad}{key}: []")
            else:
                lines.append(f"{pad}{key}:")
                for item in value:
                    if isinstance(item, dict):
                        lines.append(f"{pad}  -")
                        lines.extend(render_yaml(item, indent + 2))
                    else:
                        lines.append(f"{pad}  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{pad}{key}: {_yaml_scalar(value)}")
    return lines


def split_frontmatter(text: str) -> Tuple[Optional[str], str]:
    """Split note text into (frontmatter block, body).

    Args:
        text: Full note text.

    Returns:
        ``(frontmatter, body)``; frontmatter is None when the note
        has no leading ``---`` block.
    """
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return None, text
    lines = text.splitlines()
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def _frontmatter_blocks(frontmatter: str) -> List[Tuple[str, str]]:
    """Split frontmatter into (top-level key, raw block) pairs.

    Raw blocks are preserved verbatim so user-added keys survive
    re-export without a YAML round-trip.
    """
    blocks: List[Tuple[str, str]] = []
    current_key: Optional[str] = None
    current: List[str] = []
    for line in frontmatter.splitlines():
        match = re.match(r"^([A-Za-z0-9_\-]+):", line)
        if match and not line.startswith((" ", "\t")):
            if current_key is not None:
                blocks.append((current_key, "\n".join(current)))
            current_key = match.group(1)
            current = [line]
        else:
            current.append(line)
    if current_key is not None:
        blocks.append((current_key, "\n".join(current)))
    return blocks


def merge_frontmatter(
    existing_text: Optional[str], generated: Dict[str, Any]
) -> str:
    """Merge generated frontmatter into an existing note's.

    Generated keys replace their existing blocks in place;
    unknown (user-added) keys keep their raw blocks and order;
    new generated keys append at the end.

    Args:
        existing_text: Current note text, or None for a new note.
        generated: Generated frontmatter mapping.

    Returns:
        The merged ``---`` frontmatter block (with fences).
    """
    generated_blocks = dict(
        _frontmatter_blocks("\n".join(render_yaml(generated)))
    )
    if not existing_text:
        body = "\n".join(render_yaml(generated))
        return f"---\n{body}\n---"
    existing_fm, _ = split_frontmatter(existing_text)
    if existing_fm is None:
        body = "\n".join(render_yaml(generated))
        return f"---\n{body}\n---"
    merged: List[str] = []
    seen: set = set()
    for key, block in _frontmatter_blocks(existing_fm):
        if key in generated_blocks:
            merged.append(generated_blocks[key])
            seen.add(key)
        else:
            merged.append(block)
    for key, block in generated_blocks.items():
        if key not in seen:
            merged.append(block)
    return "---\n" + "\n".join(merged) + "\n---"


def apply_generated_body(existing_text: Optional[str], generated_body: str) -> str:
    """Insert generated body between markers, preserving hand edits.

    Args:
        existing_text: Current note text, or None for a new note.
        generated_body: Freshly rendered generated body (without
            markers; they are added here).

    Returns:
        The new body text. Content outside the markers in an
        existing note is preserved verbatim; a note without
        markers keeps its whole body below the generated block.
    """
    block = f"{BEGIN_MARKER}\n{generated_body.rstrip()}\n{END_MARKER}"
    if not existing_text:
        return block + "\n"
    _, body = split_frontmatter(existing_text)
    begin = body.find(BEGIN_MARKER)
    end = body.find(END_MARKER)
    if begin != -1 and end != -1 and end > begin:
        return body[:begin] + block + body[end + len(END_MARKER):]
    preserved = body.strip("\n")
    if preserved.strip():
        return block + "\n\n" + preserved + "\n"
    return block + "\n"


def render_note_text(
    existing_text: Optional[str],
    generated_frontmatter: Dict[str, Any],
    generated_body: str,
) -> str:
    """Compose a full note, preserving hand-written content.

    Append-only Update sections inside the previous generated
    (marker) region are carried into the new generated body,
    ahead of this export's own Update section. Update sections
    written outside the markers are hand-written content and
    survive through the normal marker preservation instead.
    """
    frontmatter = merge_frontmatter(existing_text, generated_frontmatter)
    if existing_text:
        _, existing_body = split_frontmatter(existing_text)
        begin = existing_body.find(BEGIN_MARKER)
        end = existing_body.find(END_MARKER)
        if begin != -1 and end != -1 and end > begin:
            prior_updates = extract_update_sections(
                existing_body[begin + len(BEGIN_MARKER):end]
            )
            if prior_updates:
                preserved = "\n\n".join(
                    f"## {heading}\n\n{body}" if body else f"## {heading}"
                    for heading, body in prior_updates
                )
                update_at = generated_body.rfind("\n## Update")
                if update_at != -1:
                    generated_body = (
                        generated_body[:update_at]
                        + "\n\n"
                        + preserved
                        + generated_body[update_at:]
                    )
                else:
                    generated_body = generated_body.rstrip() + "\n\n" + preserved + "\n"
    body = apply_generated_body(existing_text, generated_body)
    return frontmatter + "\n\n" + body.lstrip("\n")


# Canonical PERSON-note section order, mirroring
# ``dossier_generation.CANONICAL_DOSSIER_SECTIONS`` so an exported
# PERSON note and a generated dossier read identically section by
# section. Extra sections (Photos, Facts, Observations) interleave
# without breaking this relative order.
PERSON_DOSSIER_SECTIONS = (
    "Summary",
    "Identity / Identifiers",
    "Addresses",
    "Phones",
    "Emails",
    "Family & Relationships",
    "Associates",
    "Occupation / Employment",
    "Court Records",
    "Public Records",
    "Owned Assets",
    "Social Media",
    "Known Accounts",
    "Visual Identification",
    "Timeline",
    "Verification / Validation",
    "Notes",
    "Excluded Hypotheses",
    "Pending OSINT",
    "Investigation Path",
    "Sources",
    "Graph Intelligence",
    "Confidence Assessment",
    "Fact Index",
)

# Explicit-empty line for applicable sections with no facts.
EMPTY_SECTION_LINE = "None recorded in graph."

# Notes subsections in the example dossiers' order.
NOTES_SUBSECTIONS = (
    "Identity corroboration",
    "Gaps (prioritized)",
    "Strong corroborations",
    "Stale-data / reassignment risk",
    "Operational flags",
    "Ethical / scope notes",
)

_UPDATE_HEADING_RE = re.compile(r"^## (Update\b[^\n]*)$", re.M)


def extract_update_sections(body: str) -> List[Tuple[str, str]]:
    """Extract append-only Update sections from a note body.

    Args:
        body: Note body text (frontmatter already split off).

    Returns:
        ``[(heading, body)]`` in document order; an Update
        section runs to the next ``## Update`` heading or the
        end of the text.
    """
    matches = list(_UPDATE_HEADING_RE.finditer(body or ""))
    sections: List[Tuple[str, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        sections.append((match.group(1).strip(), body[start:end].strip()))
    return sections


def _classify_kinship_edge(
    edge_label: str, outgoing: bool, relationship_text: str
) -> str:
    """Classify an Individual edge's kinship to the note subject.

    Deterministic from edge label, direction, and recorded
    relationship text — never inferred from surnames.

    Args:
        edge_label: Graph edge label (e.g. ``PARENT_OF``).
        outgoing: True when the edge runs subject -> other.
        relationship_text: Recorded relationship/basis text.

    Returns:
        ``parent``, ``child``, ``sibling``, ``spouse``,
        ``ex_spouse``, or ``relative``.
    """
    label = str(edge_label or "").upper()
    text = str(relationship_text or "").lower()
    ex_hint = any(
        marker in text
        for marker in ("ex-", "ex ", "ex_", "former spouse", "divorc", "dissolution")
    ) or label.startswith("EX_")
    spouseish = label in ("MARRIED_TO", "SPOUSE_OF", "WIFE_OF", "HUSBAND_OF") or any(
        marker in text for marker in ("wife", "husband", "spouse", "married")
    )
    if ex_hint and (spouseish or "ex" in text):
        return "ex_spouse"
    if spouseish:
        return "spouse"
    if label in ("PARENT_OF", "MOTHER_OF", "FATHER_OF"):
        return "child" if outgoing else "parent"
    if label in ("CHILD_OF", "SON_OF", "DAUGHTER_OF"):
        return "parent" if outgoing else "child"
    if label in ("SIBLING_OF", "BROTHER_OF", "SISTER_OF"):
        return "sibling"
    if any(marker in text for marker in ("mother", "father", "parent")):
        return "parent"
    if any(marker in text for marker in ("son", "daughter", "child")):
        return "child"
    if any(marker in text for marker in ("brother", "sister", "sibling")):
        return "sibling"
    return "relative"

_FAMILY_EDGE_LABELS = {
    "RELATED_TO", "MARRIED_TO", "PARENT_OF", "CHILD_OF",
    "SIBLING_OF", "SPOUSE_OF", "FAMILY", "RELATIVE",
}
_PRIOR_HOLDER_MARKERS = ("prior_holder", "prior holder", "former_holder", "previous_holder")


def _is_prior_holder_edge(edge_props: Dict[str, Any]) -> bool:
    """True when edge props mark a prior/former identifier holder."""
    for key in ("holder_kind", "temporal_relevance", "holder_status"):
        value = str(edge_props.get(key) or "").strip().lower()
        if any(marker in value for marker in _PRIOR_HOLDER_MARKERS):
            return True
    return False


# ---------------------------------------------------------------------------
# Pure rendering: facts, relationships, notes, index
# ---------------------------------------------------------------------------

def _source_slug(source: Any) -> str:
    """Vault-style source tag: ``source/truepeoplesearch``."""
    text = re.sub(r"[^a-z0-9]+", "-", str(source or "").strip().lower()).strip("-")
    return f"source/{text}" if text else "source/flowsint"


def _date_only(value: Any) -> str:
    """Date portion of an ISO timestamp, or the raw value."""
    if value is None:
        return ""
    return str(value)[:10]


def _value_text(value: Any) -> str:
    """Human-readable rendering of a property value."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        if value.get("address") or value.get("city"):
            parts = [value.get("address"), value.get("city"),
                     value.get("state"), value.get("zip")]
            return ", ".join(str(p) for p in parts if p)
        # Nested entity objects (e.g. a Username inside a
        # SocialAccount) render as their primary value.
        for key in ("value", "nodeLabel", "full_name", "name", "number", "email"):
            inner = value.get(key)
            if isinstance(inner, (str, int, float)) and inner:
                return str(inner)
        return "; ".join(f"{k}: {_value_text(v)}" for k, v in value.items() if v not in (None, ""))
    if isinstance(value, (list, tuple)):
        return ", ".join(_value_text(v) for v in value if v not in (None, ""))
    return str(value)


def _edge_period(edge_props: Dict[str, Any]) -> str:
    """Reported period text for an edge, when known."""
    start = edge_props.get("valid_from") or edge_props.get("first_reported") or edge_props.get("reported_from")
    end = edge_props.get("valid_until") or edge_props.get("last_reported") or edge_props.get("reported_until")
    current = edge_props.get("is_current") in (True, "true")
    if start and end:
        return f"{_date_only(start)}–{_date_only(end)}"
    if start:
        return f"from {_date_only(start)}"
    if end:
        return f"until {_date_only(end)}"
    if current:
        return "current"
    return ""


def _admiralty(classification: Optional[Dict[str, Any]]) -> str:
    """Admiralty grade (e.g. ``B2``) from a classification record."""
    if not classification:
        return ""
    source = classification.get("confidence_source")
    cred = classification.get("confidence_credibility")
    if source and cred:
        return f"{source}{cred}"
    if source:
        return str(source)
    if cred:
        return str(cred)
    return ""


def build_note(
    node: Dict[str, Any],
    *,
    paths: Dict[str, str],
    nodes_by_id: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    observations: Sequence[Dict[str, Any]],
    classifications: Dict[str, Dict[str, Any]],
    role: Optional[str],
    sketch_name: str,
    investigation_name: str,
    exported_at: str,
) -> Tuple[Dict[str, Any], str]:
    """Render one entity note's frontmatter and generated body.

    Args:
        node: Serialized graph node.
        paths: Node id → vault-relative note path (for wikilinks).
        nodes_by_id: All graph nodes by id.
        edges: All graph edges (serialized shape).
        observations: Observation dicts for this node (property_name,
            value_text/value_json, source, classification,
            collected_at, source_reported_at).
        classifications: Relationship classifications by edge uuid.
        role: Investigation role for this node, when designated.
        sketch_name: Source sketch title.
        investigation_name: Source investigation name.
        exported_at: Export timestamp (ISO, UTC).

    Returns:
        ``(frontmatter, body)`` ready for :func:`render_note_text`.
    """
    props = _props(node)
    ntype = str(node.get("nodeType") or node.get("type") or "").lower()
    _, prefix, entity_type = type_layout(ntype)
    label = node_label(node)
    node_id = str(node.get("id"))
    node_uuid = str(node.get("uuid") or props.get("uuid") or "")

    # --- facts from observations (latest value per property) ---
    obs_by_prop: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for obs in observations:
        obs_by_prop[str(obs.get("property_name") or "")].append(obs)
    for group in obs_by_prop.values():
        group.sort(key=lambda o: str(o.get("collected_at") or ""))

    fact_rows: List[Tuple[str, str, str, str, str]] = []
    provenance: Dict[str, List[str]] = {}
    sources: List[str] = []
    collected_dates: List[str] = []
    seen_props: set = set()
    for prop_name in sorted(obs_by_prop):
        group = obs_by_prop[prop_name]
        latest = group[-1]
        value = latest.get("value_text")
        if value in (None, ""):
            value = _value_text(latest.get("value_json"))
        srcs = sorted({_source_slug(o.get("source")) for o in group})
        collected = _date_only(latest.get("collected_at"))
        classification = str(latest.get("classification") or "observed")
        fact_rows.append((prop_name, str(value or ""), ", ".join(srcs), collected, classification))
        provenance[prop_name] = srcs
        seen_props.add(prop_name)
        for src in srcs:
            if src not in sources:
                sources.append(src)
        if collected:
            collected_dates.append(collected)

    # Node props without observations still export as facts, with
    # the node's own source/collected_at as provenance.
    node_source = props.get("source") or props.get("sources")
    node_sources = (
        [_source_slug(s) for s in node_source]
        if isinstance(node_source, list)
        else [_source_slug(node_source)] if node_source else []
    )
    node_collected = _date_only(props.get("collected_at"))
    if node_collected:
        collected_dates.append(node_collected)
    for src in node_sources:
        if src not in sources:
            sources.append(src)
    for key in sorted(props):
        if key in _INTERNAL_PROPS or key in _SECTION_PROPS or key in seen_props:
            continue
        if key in ("source", "sources", "collected_at", "information_classification",
                   "investigation_role", "enrichment_allowed", "nodeLabel"):
            continue
        value = _value_text(props[key])
        if not value:
            continue
        fact_rows.append((
            key, value, ", ".join(node_sources) or "source/flowsint",
            node_collected, str(props.get("information_classification") or "observed"),
        ))
        provenance[key] = node_sources or ["source/flowsint"]
    fact_rows.sort(key=lambda r: r[0])

    # --- relationships ---
    rel_lines: List[str] = []
    linked: Dict[str, List[str]] = defaultdict(list)
    # Structured buckets for the PERSON dossier sections.
    person_sections: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    timeline_rows: List[Tuple[str, str]] = []
    excluded_rows: List[str] = []
    identifier_neighbors: Dict[str, List[str]] = defaultdict(list)
    kinship_links: Dict[str, List[str]] = defaultdict(list)
    divorce_case_labels: List[str] = []
    for edge in edges:
        source_id, target_id = str(edge.get("source")), str(edge.get("target"))
        if node_id not in (source_id, target_id):
            continue
        outgoing = source_id == node_id
        other_id = target_id if outgoing else source_id
        other = nodes_by_id.get(other_id)
        if other is None:
            continue
        other_path = paths.get(other_id)
        other_link = wikilink(other_path) if other_path else node_label(other)
        edge_label = str(edge.get("label") or "RELATED_TO")
        edge_props = dict(edge.get("properties") or {})
        period = _edge_period(edge_props)
        classification = classifications.get(str(edge.get("uuid") or ""))
        grade = _admiralty(classification)
        bits = [b for b in (period, f"Admiralty {grade}" if grade else "") if b]
        if classification and classification.get("verification_status"):
            bits.append(str(classification["verification_status"]).lower())
        suffix = f" ({'; '.join(bits)})" if bits else ""
        arrow = f"—{edge_label}→" if outgoing else f"←{edge_label}—"
        rel_lines.append(f"- {arrow} {other_link}{suffix}")
        other_type = str(other.get("nodeType") or other.get("type") or "").lower()
        bucket = {
            "individual": "linked_persons",
            "location": "linked_addresses",
            "phone": "phone_numbers",
            "email": "emails",
            "username": "usernames",
        }.get(other_type)
        if bucket and other_link not in linked[bucket]:
            linked[bucket].append(other_link)
        # PERSON dossier buckets (chronological sort key + line).
        sort_key = _date_only(
            edge_props.get("valid_from") or edge_props.get("first_reported") or ""
        ) or "9999"
        prior = _is_prior_holder_edge(edge_props)
        if other_type in ("phone", "email", "location"):
            identifier_neighbors[other_id].append(node_id)
        if prior:
            excluded_rows.append(
                f"- {other_link} — recorded as a prior identifier "
                f"holder via {edge_label}; not treated as the "
                f"subject's current identifier{suffix}"
            )
        elif other_type == "location":
            if classification and str(
                classification.get("verification_status") or ""
            ).lower() == "verified":
                addr_conf = "high"
            elif period:
                addr_conf = "medium"
            else:
                addr_conf = "low"
            person_sections["Addresses"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix} [confidence {addr_conf}]")
            )
            if edge_label.upper() == "OWNS":
                person_sections["Owned Assets"].append(
                    (sort_key, f"- Owned property: {other_link}{suffix}")
                )
            other_props = _props(other)
            property_bits = [
                f"{key}: {other_props[key]}"
                for key in ("owner", "parcel_id", "assessed_value", "property_type")
                if other_props.get(key)
            ]
            if property_bits:
                person_sections["Public Records"].append(
                    (
                        sort_key,
                        f"- Property record for {other_link}: "
                        + ", ".join(property_bits)
                        + suffix,
                    )
                )
        elif other_type == "phone":
            person_sections["Phones"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
        elif other_type == "email":
            person_sections["Emails"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
            person_sections["Known Accounts"].append(
                (sort_key, f"- Email account: {other_link}{suffix}")
            )
        elif other_type == "individual":
            target = (
                "Family & Relationships"
                if edge_label.upper() in _FAMILY_EDGE_LABELS
                else "Associates"
            )
            person_sections[target].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
            if target == "Family & Relationships":
                relationship_text = " ".join(
                    str(edge_props.get(key) or "")
                    for key in ("relationship", "relationship_basis", "basis")
                )
                kinship = _classify_kinship_edge(
                    edge_label, outgoing, relationship_text
                )
                if kinship != "relative" and other_link not in kinship_links[kinship]:
                    kinship_links[kinship].append(other_link)
        elif other_type == "courtcase":
            person_sections["Court Records"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
            other_props = _props(other)
            case_text = " ".join(
                str(other_props.get(key) or "")
                for key in ("case_type", "summary", "description", "parties")
            ).lower()
            if "marriage" in case_text and "license" in case_text:
                person_sections["Public Records"].append(
                    (sort_key, f"- Marriage license record: {other_link}{suffix}")
                )
            if "divorce" in case_text or "dissolution" in case_text:
                divorce_case_labels.append(
                    str(other_props.get("case_number") or node_label(other))
                )
        elif other_type in ("socialaccount", "username", "website"):
            person_sections["Social Media"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
            person_sections["Known Accounts"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
        elif other_type == "document":
            other_props = _props(other)
            doc_text = (
                f"{other_props.get('doc_type') or ''} "
                f"{other_props.get('title') or node_label(other)}"
            ).lower()
            if any(
                marker in doc_text
                for marker in (
                    "marriage", "voter", "beacon", "parcel", "deed",
                    "assessor", "property", "birth certificate",
                    "death certificate", "obituary", "license",
                )
            ):
                person_sections["Public Records"].append(
                    (sort_key, f"- {other_link} ({edge_label}){suffix}")
                )
            else:
                person_sections["Documents & Evidence"].append(
                    (sort_key, f"- {other_link} ({edge_label}){suffix}")
                )
        elif other_type in ("vehicle", "property"):
            person_sections["Owned Assets"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
            if other_type == "property":
                person_sections["Public Records"].append(
                    (sort_key, f"- Property record: {other_link}{suffix}")
                )
        elif other_type == "license":
            person_sections["Public Records"].append(
                (sort_key, f"- License record: {other_link}{suffix}")
            )
        elif other_type == "organization":
            person_sections["Occupation / Employment"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
        elif other_type in ("image", "photo", "media"):
            person_sections["Visual Identification"].append(
                (sort_key, f"- {other_link} ({edge_label}){suffix}")
            )
        if period:
            timeline_rows.append(
                (sort_key, f"- {period}: {edge_label} {other_link}")
            )
    rel_lines.sort()
    for rows in person_sections.values():
        rows.sort(key=lambda r: (r[0], r[1]))
    timeline_rows.sort(key=lambda r: (r[0], r[1]))

    # --- frontmatter (vault conventions) ---
    role_value = role or props.get("investigation_role")
    aliases = props.get("aliases") or props.get("also_known_as") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    confidence = "medium"
    if len(sources) >= 3:
        confidence = "high"
    elif len(sources) <= 1:
        confidence = "low"
    frontmatter: Dict[str, Any] = {
        "name": label,
        "entity_type": entity_type,
        "uid": node_uuid,
        "aliases": [str(a) for a in aliases] if aliases else [],
        "created": min(collected_dates) if collected_dates else _date_only(exported_at),
        "last_updated": _date_only(exported_at),
        "role": _ROLE_TEXT.get(str(role_value), str(role_value)) if role_value else "",
        "confidence": confidence,
        "sources": sources or ["source/flowsint"],
        "tags": (sources or ["source/flowsint"]) + [f"confidence/{confidence}", "flowsint/export"],
        "provenance": provenance,
        "investigations": [f"[[{investigation_name}]]"] if investigation_name else [],
        "status": "active",
        "validation": {
            "discovered_via": sources[0] if sources else "source/flowsint",
            "cross_corroborated_by": ", ".join(sources[1:]) if len(sources) > 1 else "",
            "reverse_check": "N/A",
            "confidence": confidence,
            "date_verified": _date_only(exported_at),
            "disconfirming": "none",
        },
        "flowsint": {
            "uuid": node_uuid,
            "type": ntype,
            "sketch": sketch_name,
            "investigation": investigation_name,
            "exported_at": exported_at,
            "collected_range": (
                f"{min(collected_dates)} to {max(collected_dates)}"
                if collected_dates else ""
            ),
        },
    }
    for bucket, links in linked.items():
        frontmatter[bucket] = sorted(links)
    # Typed extras the vault tracks.
    if ntype == "individual":
        if props.get("birth_date"):
            frontmatter["dob"] = str(props["birth_date"])
        if props.get("age") is not None:
            frontmatter["age"] = props["age"]
        if props.get("gender"):
            frontmatter["gender"] = str(props["gender"])
        if props.get("middle_name"):
            frontmatter["middle_name"] = str(props["middle_name"])
        dob_range = (
            props.get("dob_range")
            or props.get("dob_year_range")
            or props.get("birth_year_range")
        )
        if not dob_range and props.get("age") is not None:
            birth_date_text = str(props.get("birth_date") or "")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", birth_date_text):
                try:
                    latest_birth_year = int(str(exported_at)[:4]) - int(
                        str(props["age"]).strip()
                    )
                    dob_range = f"{latest_birth_year - 1}-{latest_birth_year}"
                except (TypeError, ValueError):
                    dob_range = None
        if dob_range:
            frontmatter["dob_range"] = str(dob_range)
        # Kinship wikilinks from recorded family edges; a spouse
        # named in a divorce/dissolution case becomes ex-spouse.
        spouse_links = list(kinship_links.get("spouse", []))
        ex_spouse_links = list(kinship_links.get("ex_spouse", []))
        if divorce_case_labels and spouse_links:
            ex_spouse_links.extend(
                link for link in spouse_links if link not in ex_spouse_links
            )
            spouse_links = []
        if ex_spouse_links:
            frontmatter["ex_spouse"] = (
                ex_spouse_links[0] if len(ex_spouse_links) == 1 else ex_spouse_links
            )
        if kinship_links.get("child"):
            frontmatter["children"] = sorted(kinship_links["child"])
        if kinship_links.get("parent"):
            frontmatter["parents"] = sorted(kinship_links["parent"])
        if kinship_links.get("sibling"):
            frontmatter["siblings"] = sorted(kinship_links["sibling"])
        marital_status = props.get("marital_status")
        if not marital_status and ex_spouse_links:
            marital_status = "divorced"
            if divorce_case_labels:
                marital_status += f" ({divorce_case_labels[0]})"
        if not marital_status and spouse_links:
            marital_status = "married"
        if marital_status:
            frontmatter["marital_status"] = str(marital_status)
        current = props.get("current_address")
        if current:
            frontmatter["current_address"] = _value_text(current)
    elif ntype == "location":
        for key, fm_key in (("address", "street"), ("city", "city"),
                            ("state", "state"), ("zip", "zip_code"),
                            ("country", "country"), ("county", "county")):
            if props.get(key):
                frontmatter[fm_key] = str(props[key])
        lat, lon = props.get("latitude"), props.get("longitude")
        frontmatter["coordinates"] = f"{lat}, {lon}" if lat is not None and lon is not None else ""
    elif ntype == "phone":
        frontmatter["number"] = label
        frontmatter["carrier"] = str(props.get("carrier") or "")
        frontmatter["type"] = str(props.get("line_type") or props.get("type") or "")
    elif ntype == "email":
        frontmatter["address"] = str(props.get("email") or label)
        if "@" in frontmatter["address"]:
            frontmatter["domain"] = frontmatter["address"].split("@", 1)[1]
    elif ntype == "courtcase":
        if props.get("case_number"):
            frontmatter["case_number"] = str(props["case_number"])
        if props.get("court"):
            frontmatter["court"] = str(props["court"])

    # --- body ---
    summary_bits = [entity_type]
    if role_value:
        summary_bits.append(_ROLE_TEXT.get(str(role_value), str(role_value)))
    if ntype == "individual" and props.get("birth_date"):
        summary_bits.append(f"b. {props['birth_date']}")
    if ntype == "location" and props.get("city"):
        summary_bits.append(str(props["city"]))
    lines: List[str] = [
        f"# {prefix} - {label}",
        "",
        f"**{' | '.join(summary_bits)}**",
        "",
        "## Summary",
        "",
        f"Exported from Flowsint sketch \"{sketch_name}\" "
        f"(investigation \"{investigation_name}\") on {_date_only(exported_at)}. "
        f"{len(fact_rows)} facts, {len(rel_lines)} relationships, "
        f"{len(observations)} observations.",
        "",
    ]
    if ntype == "individual":
        lines += ["### Theories", "",
                  "No theories in export data — theories live in the "
                  "generated dossier (Build dossier); this note carries "
                  "the cited fact substrate.", ""]
    photo_urls: List[str] = []
    if props.get("photo_url"):
        photo_urls.append(str(props["photo_url"]))
    raw_urls = props.get("photo_urls")
    if isinstance(raw_urls, list):
        photo_urls.extend(str(u) for u in raw_urls if u)
    if ntype == "image" and props.get("url"):
        photo_urls.append(str(props["url"]))
    photo_urls = list(dict.fromkeys(photo_urls))
    if photo_urls and ntype != "individual":
        lines += ["## Photos", ""]
        for url in photo_urls:
            lines.append(f"![{label}]({url})")
        lines.append("")

    def _section(title: str, rows: List[str], empty: str = EMPTY_SECTION_LINE) -> None:
        lines.extend([f"## {title}", ""])
        lines.extend(rows if rows else [empty])
        lines.append("")

    if ntype == "individual":
        # --- Identity / Identifiers ---
        identity_rows = [
            f"- {field}: {value} [{src}]"
            for field, value, src, _c, _cl in fact_rows
            if field in ("full_name", "legal_name", "preferred_name",
                         "birth_date", "age", "gender", "aliases",
                         "maiden_name", "death_date", "middle_name")
        ]
        if props.get("identity_verification") or props.get("verification"):
            identity_rows.append(
                "- Identity verification recorded (person-verification gate passed)"
            )
        _section("Identity / Identifiers", identity_rows)
        if fact_rows:
            lines += ["## Facts", "",
                      "| Field | Value | Source | Collected | Classification |",
                      "|---|---|---|---|---|"]
            for field, value, src, collected, classification in fact_rows:
                safe_value = value.replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {field} | {safe_value} | {src} | {collected} | {classification} |")
            lines.append("")
        # --- Canonical linked sections ---
        address_rows = [line for _k, line in person_sections.get("Addresses", [])]
        if address_rows:
            address_rows = [
                "Chronological by recorded period (undated last); "
                "each address carries its confidence grade.",
                "",
            ] + address_rows
        _section("Addresses", address_rows)
        _section("Phones", [line for _k, line in person_sections.get("Phones", [])])
        _section("Emails", [line for _k, line in person_sections.get("Emails", [])])
        _section(
            "Family & Relationships",
            [line for _k, line in person_sections.get("Family & Relationships", [])],
        )
        _section(
            "Associates",
            [line for _k, line in person_sections.get("Associates", [])],
        )
        occupation_rows = [
            f"- {field}: {value} [{src}]"
            for field, value, src, _c, _cl in fact_rows
            if field in ("occupation", "employer", "employment_history",
                         "education_level", "schools_attended", "degrees")
        ] + [line for _k, line in person_sections.get("Occupation / Employment", [])]
        _section("Occupation / Employment", occupation_rows)
        _section(
            "Court Records",
            [line for _k, line in person_sections.get("Court Records", [])],
        )
        _section(
            "Public Records",
            [line for _k, line in person_sections.get("Public Records", [])],
        )
        if person_sections.get("Documents & Evidence"):
            _section(
                "Documents & Evidence",
                [line for _k, line in person_sections["Documents & Evidence"]],
            )
        _section(
            "Owned Assets",
            [line for _k, line in person_sections.get("Owned Assets", [])],
        )
        _section(
            "Social Media",
            [line for _k, line in person_sections.get("Social Media", [])],
        )
        _section(
            "Known Accounts",
            [line for _k, line in person_sections.get("Known Accounts", [])],
        )
        visual_rows = [line for _k, line in person_sections.get("Visual Identification", [])]
        for url in photo_urls:
            visual_rows.append(f"- Photo on file: {url}")
            visual_rows.append(f"![{label}]({url})")
        _section("Visual Identification", visual_rows)
        # --- Timeline (+ observations substrate) ---
        tl_rows = [line for _k, line in timeline_rows]
        for obs in sorted(observations, key=lambda o: str(o.get("collected_at") or "")):
            value = obs.get("value_text") or _value_text(obs.get("value_json"))
            tl_rows.append(
                f"- {_date_only(obs.get('collected_at'))}: "
                f"{obs.get('property_name') or ''} = {value} "
                f"[{_source_slug(obs.get('source'))}]"
            )
        _section("Timeline", tl_rows)
        if observations:
            lines += ["## Observations", "",
                      "| Collected | Field | Value | Source | Reported |",
                      "|---|---|---|---|---|"]
            ordered = sorted(observations, key=lambda o: str(o.get("collected_at") or ""))
            for obs in ordered:
                value = obs.get("value_text") or _value_text(obs.get("value_json"))
                safe = str(value or "").replace("|", "\\|").replace("\n", " ")
                lines.append(
                    f"| {_date_only(obs.get('collected_at'))} | {obs.get('property_name') or ''} "
                    f"| {safe} | {_source_slug(obs.get('source'))} "
                    f"| {_date_only(obs.get('source_reported_at'))} |"
                )
            lines.append("")
        # --- Verification / Validation ---
        identity_verification = (
            "identity verification recorded (person-verification gate passed)"
            if (props.get("identity_verification") or props.get("verification"))
            else "no identity verification recorded in export data"
        )
        lines += [
            "## Verification / Validation",
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Discovered via | {frontmatter['validation']['discovered_via']} |",
            f"| Identity verification | {identity_verification} |",
            f"| Cross-corroborated by | {frontmatter['validation']['cross_corroborated_by'] or '—'} |",
            f"| Confidence | {confidence} |",
            f"| Date verified | {_date_only(exported_at)} |",
            f"| Disconfirming | {frontmatter['validation']['disconfirming']} |",
            "",
        ]
        # --- Notes (example subsections, deterministic) ---
        lines += ["## Notes", ""]
        note_texts = [
            str(props[k])
            for k in ("notes", "note", "annotation", "summary", "description")
            if props.get(k)
        ]
        corroboration_rows = [
            f"- {field}: {value} [{src}]"
            for field, value, src, _c, _cl in fact_rows
            if field in ("full_name", "legal_name", "birth_date")
            and "," in src
        ]
        if props.get("identity_verification") or props.get("verification"):
            corroboration_rows.insert(
                0, "- Identity verification recorded (person-verification gate passed)"
            )
        notes_gap_rows: List[str] = []
        if not person_sections.get("Phones"):
            notes_gap_rows.append("- No phone on file")
        if not person_sections.get("Emails"):
            notes_gap_rows.append("- No email on file")
        if not photo_urls and not person_sections.get("Visual Identification"):
            notes_gap_rows.append("- No photo or image on file")
        if not person_sections.get("Addresses"):
            notes_gap_rows.append("- No address on file")
        if not person_sections.get("Public Records"):
            notes_gap_rows.append("- No public records recorded")
        if not props.get("birth_date"):
            notes_gap_rows.append("- No birth date on file")
        strong_rows = [
            f"- {field}: {value} [{src}]"
            for field, value, src, _c, _cl in fact_rows
            if "," in src
        ][:8]
        stale_rows = list(excluded_rows)
        for partial_key in ("partial_phones", "partial_emails"):
            if props.get(partial_key):
                stale_rows.append(
                    f"- Partial identifiers on record ({partial_key}): "
                    f"{_value_text(props[partial_key])}"
                )
        flag_rows: List[str] = []
        if props.get("needs_review") in (True, "true"):
            flag_rows.append(
                "- Subject node flagged for investigator review"
                + (f": {props['review_reason']}" if props.get("review_reason") else "")
            )
        flag_rows.extend(f"- Recorded note: {text}" for text in note_texts)
        notes_blocks: Dict[str, List[str]] = {
            "Identity corroboration": corroboration_rows,
            "Gaps (prioritized)": [
                f"- {index}. {row[2:]}"
                for index, row in enumerate(notes_gap_rows, start=1)
            ],
            "Strong corroborations": strong_rows,
            "Stale-data / reassignment risk": stale_rows,
            "Operational flags": flag_rows,
            "Ethical / scope notes": [
                "- Exported from sketch graph data only; no new "
                "collection was performed for this export.",
                "- Prior identifier holders are kept with their "
                "reasons and are not treated as the subject; "
                "contradicted data is annotated, never deleted.",
            ],
        }
        for subsection in NOTES_SUBSECTIONS:
            lines += [f"### {subsection}", ""]
            rows = notes_blocks.get(subsection) or []
            lines.extend(rows if rows else [EMPTY_SECTION_LINE])
            lines.append("")
        # --- Excluded Hypotheses ---
        _section(
            "Excluded Hypotheses",
            excluded_rows,
        )
        # --- Pending OSINT (deterministic gaps + lanes) ---
        gap_rows: List[str] = []
        if not person_sections.get("Phones"):
            gap_rows.append("- Gap: no phone on file — lane: people-search sweep (individual_to_tps / individual_to_thatsthem / individual_to_anywho)")
        if not person_sections.get("Emails"):
            gap_rows.append("- Gap: no email on file — lane: people-search records + individual_to_email_permutations candidates")
        if not person_sections.get("Addresses"):
            gap_rows.append("- Gap: no address on file — lane: people-search address history")
        if not photo_urls:
            gap_rows.append("- Gap: no photo on file — lane: individual_to_photos after email/username prerequisites")
        if not person_sections.get("Court Records"):
            gap_rows.append("- Gap: no court records linked — lane: individual_to_mycase (Indiana) / individual_to_judyrecords")
        if not person_sections.get("Social Media"):
            gap_rows.append("- Gap: no social accounts recorded — lane: individual_to_idcrawl usernames + username sweeps")
        if not props.get("birth_date"):
            gap_rows.append("- Gap: no birth date on file — lane: people-search birth data; court/marriage legal names")
        if not person_sections.get("Public Records"):
            gap_rows.append("- Gap: no public records recorded — lane: Beacon parcel records (location_to_beacon), marriage-license lookup (individual_to_imll), voter/licensing sources")
        if not person_sections.get("Owned Assets"):
            gap_rows.append("- Gap: no owned assets recorded — lane: Beacon parcel ownership on known addresses")
        _section(
            "Pending OSINT",
            gap_rows or ["No gaps flagged from sketch data."],
        )
        # --- Investigation Path ---
        path_rows: List[str] = []
        obs_by_source: Dict[str, List[str]] = defaultdict(list)
        for obs in observations:
            obs_by_source[_source_slug(obs.get("source"))].append(
                _date_only(obs.get("collected_at"))
            )
        for source_tag in sorted(obs_by_source):
            dates = sorted(d for d in obs_by_source[source_tag] if d)
            span = ""
            if dates:
                span = f", collected {dates[0]}"
                if dates[-1] != dates[0]:
                    span += f" → {dates[-1]}"
            path_rows.append(
                f"- {source_tag}: {len(obs_by_source[source_tag])} observation(s){span}"
            )
        by_enricher = props.get("source_url_by_enricher")
        if isinstance(by_enricher, str):
            try:
                by_enricher = json.loads(by_enricher)
            except ValueError:
                by_enricher = None
        if isinstance(by_enricher, dict):
            for enricher_name in sorted(by_enricher):
                if by_enricher[enricher_name]:
                    path_rows.append(
                        f"- Record source {enricher_name}: {by_enricher[enricher_name]}"
                    )
        if props.get("tps_url"):
            path_rows.append(f"- Record source TruePeopleSearch: {props['tps_url']}")
        lines += [
            "## Investigation Path",
            "",
            "Exported from sketch data only; no new collection was "
            "performed. Tools below are evidenced by observation "
            "provenance and stored per-enricher record URLs.",
            "",
        ]
        lines.extend(path_rows if path_rows else [EMPTY_SECTION_LINE])
        lines.append("")
        # --- Sources ---
        _section(
            "Sources",
            [f"- {src}" for src in (sources or ["source/flowsint"])],
        )
        # --- Graph Intelligence (shared-identifier connections) ---
        graph_rows: List[str] = []
        shared: Dict[str, List[str]] = defaultdict(list)
        for edge in edges:
            src_id, tgt_id = str(edge.get("source")), str(edge.get("target"))
            if src_id == node_id:
                shared[tgt_id].append(node_id)
            elif tgt_id == node_id:
                shared[src_id].append(node_id)
        for mid_id in shared:
            others = [
                str(e.get("source")) if str(e.get("target")) == mid_id else str(e.get("target"))
                for e in edges
                if mid_id in (str(e.get("source")), str(e.get("target")))
            ]
            other_people = [
                oid for oid in dict.fromkeys(others)
                if oid != node_id
                and str((nodes_by_id.get(oid) or {}).get("nodeType") or "").lower() == "individual"
            ]
            mid = nodes_by_id.get(mid_id)
            if other_people and mid is not None:
                mid_link = wikilink(paths[mid_id]) if mid_id in paths else node_label(mid)
                for oid in other_people:
                    other = nodes_by_id.get(oid) or {}
                    other_link = wikilink(paths[oid]) if oid in paths else node_label(other)
                    graph_rows.append(
                        f"- {other_link} shares {mid_link} with the subject "
                        "(shared identifier; connection requires temporal-overlap review)"
                    )
        _section(
            "Graph Intelligence",
            sorted(set(graph_rows)),
            "No deterministic connection links recorded around the subject.",
        )
        # --- Confidence Assessment ---
        def _area_grade(rows: List[Tuple[str, str]]) -> str:
            if not rows:
                return "LOW — no facts in sketch"
            return (
                f"{'HIGH' if len(sources) >= 2 else 'MEDIUM'} — "
                f"{len(rows)} linked record(s) from {len(sources)} source(s)"
            )
        _section(
            "Confidence Assessment",
            [
                f"- Identity match: {confidence.upper()} — {len(fact_rows)} fact(s), {len(sources)} source(s)",
                f"- Addresses: {_area_grade(person_sections.get('Addresses', []))}",
                f"- Phones: {_area_grade(person_sections.get('Phones', []))}",
                f"- Family & relationships: {_area_grade(person_sections.get('Family & Relationships', []) + person_sections.get('Associates', []))}",
                f"- Court records: {_area_grade(person_sections.get('Court Records', []))}",
                f"- Overall: {confidence.upper()} — exported from sketch graph data only",
            ],
        )
        # --- Fact Index ---
        _section(
            "Fact Index",
            [
                f"- [F{idx:03d}] ({field}) {value} [{src}; {collected}; {classification}]"
                for idx, (field, value, src, collected, classification) in enumerate(fact_rows, start=1)
            ],
        )
        # --- Append-only Update (this export; prior Updates are
        # carried forward by render_note_text on re-export) ---
        populated = [
            title
            for title in PERSON_DOSSIER_SECTIONS
            if person_sections.get(title)
            or title in ("Summary", "Verification / Validation", "Notes", "Sources")
            or (title == "Identity / Identifiers" and fact_rows)
            or (title == "Occupation / Employment" and occupation_rows)
            or (title == "Visual Identification" and visual_rows)
            or (title == "Timeline" and tl_rows)
            or (title == "Investigation Path" and path_rows)
            or (title == "Fact Index" and fact_rows)
        ]
        update_stamp = str(exported_at)[:16].replace("T", " ")
        lines += [
            f"## Update {update_stamp}",
            "",
            f"Exported from Flowsint sketch \"{sketch_name}\" "
            f"(investigation \"{investigation_name}\") on "
            f"{_date_only(exported_at)}.",
            "",
            f"- Facts: {len(fact_rows)}",
            f"- Relationships: {len(rel_lines)}",
            f"- Observations: {len(observations)}",
            "- Sections populated: " + (", ".join(populated) if populated else "none"),
            "",
        ]
    else:
        if fact_rows:
            lines += ["## Facts", "",
                      "| Field | Value | Source | Collected | Classification |",
                      "|---|---|---|---|---|"]
            for field, value, src, collected, classification in fact_rows:
                safe_value = value.replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {field} | {safe_value} | {src} | {collected} | {classification} |")
            lines.append("")
        if rel_lines:
            lines += ["## Relationships", ""] + rel_lines + [""]
        if observations:
            lines += ["## Observations", "",
                      "| Collected | Field | Value | Source | Reported |",
                      "|---|---|---|---|---|"]
            ordered = sorted(observations, key=lambda o: str(o.get("collected_at") or ""))
            for obs in ordered:
                value = obs.get("value_text") or _value_text(obs.get("value_json"))
                safe = str(value or "").replace("|", "\\|").replace("\n", " ")
                lines.append(
                    f"| {_date_only(obs.get('collected_at'))} | {obs.get('property_name') or ''} "
                    f"| {safe} | {_source_slug(obs.get('source'))} "
                    f"| {_date_only(obs.get('source_reported_at'))} |"
                )
            lines.append("")
    if ntype != "individual":
        # Person notes carry recorded notes under Notes >
        # Operational flags; other entity notes keep a plain
        # trailing Notes section.
        note_texts = [
            str(props[k]) for k in ("notes", "note", "annotation", "summary", "description")
            if props.get(k)
        ]
        if note_texts:
            lines += ["## Notes", ""]
            for text in note_texts:
                lines.append(f"- {text}")
            lines.append("")
    if ntype != "individual":
        lines += [
            "## Validation",
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Discovered via | {frontmatter['validation']['discovered_via']} |",
            f"| Cross-corroborated by | {frontmatter['validation']['cross_corroborated_by'] or '—'} |",
            f"| Confidence | {confidence} |",
            f"| Date verified | {_date_only(exported_at)} |",
            "",
            "## Pending OSINT",
            "",
            "<!-- Next-iteration tasks specific to this entity. -->",
        ]
    return frontmatter, "\n".join(lines)


def build_index_note(
    *,
    sketch_name: str,
    investigation_name: str,
    exported_at: str,
    nodes: Sequence[Dict[str, Any]],
    paths: Dict[str, str],
    subjects: Sequence[Dict[str, Any]],
    pending_merge_candidates: int,
    contradictions: Optional[int],
) -> Tuple[str, Dict[str, Any], str]:
    """Render the per-sketch export index note.

    Returns:
        ``(relative_path, frontmatter, body)``.
    """
    counts = Counter(
        str(n.get("nodeType") or n.get("type") or "entity").lower() for n in nodes
    )
    primaries = [s for s in subjects if s.get("role") == "primary_subject"]
    primary_links = []
    for subject in primaries:
        uuid = str(subject.get("node_uuid") or "")
        match = next(
            (n for n in nodes if str(n.get("uuid") or "") == uuid), None
        )
        if match is not None and str(match.get("id")) in paths:
            primary_links.append(wikilink(paths[str(match.get("id"))]))
        elif subject.get("node_label"):
            primary_links.append(str(subject["node_label"]))
    frontmatter: Dict[str, Any] = {
        "name": f"{investigation_name} — {sketch_name} (Flowsint export)",
        "entity_type": "investigation-export",
        "created": _date_only(exported_at),
        "last_updated": _date_only(exported_at),
        "tags": ["flowsint/export"],
        "status": "active",
        "flowsint": {
            "sketch": sketch_name,
            "investigation": investigation_name,
            "exported_at": exported_at,
            "node_count": len(nodes),
        },
    }
    lines = [
        f"# EXPORT - {sketch_name}",
        "",
        f"**Investigation:** {investigation_name} | **Exported:** {exported_at} | "
        f"**Entities:** {len(nodes)}",
        "",
        "## Primary target",
        "",
    ]
    if primary_links:
        lines += [f"- {link}" for link in primary_links]
    else:
        lines.append("- No primary subject designated.")
    lines += ["", "## Subjects", ""]
    if subjects:
        for subject in subjects:
            role = _ROLE_TEXT.get(str(subject.get("role")), str(subject.get("role") or ""))
            lines.append(f"- {subject.get('node_label') or subject.get('node_uuid')} — {role}")
    else:
        lines.append("- No subjects designated.")
    lines += ["", "## Entity counts", "",
              "| Type | Count |", "|---|---|"]
    for ntype, count in sorted(counts.items()):
        lines.append(f"| {ntype} | {count} |")
    lines += ["", "## Open items", "",
              f"- Pending merge candidates: {pending_merge_candidates}"]
    if contradictions is not None:
        lines.append(f"- Contradictions needing review: {contradictions}")
    lines += [
        "",
        "Entity notes live under `02-Entities/` by type. This export is "
        "one-way (Flowsint → Obsidian); re-exporting preserves "
        "hand-written content outside the flowsint markers.",
    ]
    path = (
        f"01-Investigations/EXPORT - "
        f"{sanitize_filename_component(sketch_name)} - {_date_only(exported_at)}.md"
    )
    return path, frontmatter, "\n".join(lines)


def build_export_files(
    *,
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    observations_by_uuid: Dict[str, List[Dict[str, Any]]],
    classifications: Dict[str, Dict[str, Any]],
    subjects: Sequence[Dict[str, Any]],
    sketch_name: str,
    investigation_name: str,
    exported_at: str,
    pending_merge_candidates: int = 0,
    contradictions: Optional[int] = None,
) -> Tuple[Dict[str, Tuple[Dict[str, Any], str]], Dict[str, Any]]:
    """Build every note's (frontmatter, body) for one sketch.

    Returns:
        ``(files, summary)`` where ``files`` maps vault-relative
        paths to ``(frontmatter, generated_body)`` and ``summary``
        carries counts for the API/activity report.
    """
    paths, collisions = assign_note_paths(nodes)
    nodes_by_id = {str(n.get("id")): n for n in nodes}
    role_by_uuid = {
        str(s.get("node_uuid")): s.get("role") for s in subjects
    }
    files: Dict[str, Tuple[Dict[str, Any], str]] = {}
    for node in nodes:
        node_uuid = str(node.get("uuid") or _props(node).get("uuid") or "")
        frontmatter, body = build_note(
            node,
            paths=paths,
            nodes_by_id=nodes_by_id,
            edges=edges,
            observations=observations_by_uuid.get(node_uuid, []),
            classifications=classifications,
            role=role_by_uuid.get(node_uuid),
            sketch_name=sketch_name,
            investigation_name=investigation_name,
            exported_at=exported_at,
        )
        files[paths[str(node.get("id"))]] = (frontmatter, body)
    index_path, index_fm, index_body = build_index_note(
        sketch_name=sketch_name,
        investigation_name=investigation_name,
        exported_at=exported_at,
        nodes=nodes,
        paths=paths,
        subjects=subjects,
        pending_merge_candidates=pending_merge_candidates,
        contradictions=contradictions,
    )
    files[index_path] = (index_fm, index_body)
    summary = {
        "notes_written": len(files),
        "collisions": collisions,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "by_type": dict(Counter(
            str(n.get("nodeType") or n.get("type") or "entity").lower()
            for n in nodes
        )),
        "index_path": index_path,
        "exported_at": exported_at,
    }
    return files, summary


def write_export_directory(
    files: Dict[str, Tuple[Dict[str, Any], str]], target_dir: Path
) -> Dict[str, Any]:
    """Write notes under ``target_dir``, preserving hand edits.

    Existing notes are re-rendered through
    :func:`render_note_text`, so content outside the flowsint
    markers and unknown frontmatter keys survive.

    Returns:
        Summary with ``notes_written`` and ``preserved`` (notes
        that already existed and kept hand-written content).
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    preserved = 0
    for relpath, (frontmatter, body) in files.items():
        destination = target_dir / relpath
        destination.parent.mkdir(parents=True, exist_ok=True)
        existing = None
        if destination.exists():
            existing = destination.read_text(encoding="utf-8", errors="replace")
            preserved += 1
        destination.write_text(
            render_note_text(existing, frontmatter, body), encoding="utf-8"
        )
        # The export runs as the container user; keep notes
        # host-editable so the investigator can annotate them.
        try:
            os.chmod(destination, 0o664)
            os.chmod(destination.parent, 0o775)
        except OSError:
            pass
    return {"notes_written": len(files), "preserved": preserved,
            "target": str(target_dir)}


def build_export_zip(files: Dict[str, Tuple[Dict[str, Any], str]]) -> bytes:
    """Render notes into an in-memory zip (fresh render, no merge)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for relpath, (frontmatter, body) in files.items():
            archive.writestr(relpath, render_note_text(None, frontmatter, body))
    return buffer.getvalue()


def exports_root() -> Path:
    """Server-side exports root (env override, container-safe default)."""
    configured = os.environ.get("OBSIDIAN_EXPORT_ROOT")
    if configured:
        return Path(configured)
    mounted = Path("/app/flowsint-core/obsidian-exports")
    if Path("/app/flowsint-core").exists():
        return mounted
    return Path.home() / "Obsidian-Exports"


def resolve_target_dir(subdir: Optional[str], sketch_name: str) -> Path:
    """Resolve a path-mode export target under the exports root.

    Args:
        subdir: Optional relative subdirectory requested by the
            investigator; defaults to the sketch name slug.
        sketch_name: Sketch title (default subdir source).

    Returns:
        Absolute target directory inside the exports root.

    Raises:
        ValidationError: On absolute paths or traversal attempts.
    """
    root = exports_root().resolve()
    raw = (subdir or "").strip() or re.sub(
        r"[^A-Za-z0-9]+", "-", sketch_name or "sketch"
    ).strip("-").lower() or "sketch"
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValidationError("Export path must stay inside the exports root")
    target = (root / candidate).resolve()
    if root != target and root not in target.parents:
        raise ValidationError("Export path must stay inside the exports root")
    return target


# ---------------------------------------------------------------------------
# DB-bound service
# ---------------------------------------------------------------------------

class ObsidianExportService(BaseService):
    """Export one sketch to Obsidian vault-format notes."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        observation_repo: ObservationRepository,
        classification_repo: RelationshipClassificationRepository,
        merge_candidate_repo: MergeCandidateRepository,
        **kwargs: Any,
    ):
        super().__init__(db, **kwargs)
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._observation_repo = observation_repo
        self._classification_repo = classification_repo
        self._merge_candidate_repo = merge_candidate_repo

    def _get_sketch_with_permission(
        self, sketch_id: UUID, user_id: UUID, actions: List[str]
    ):
        """Load a sketch and enforce investigation permission."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, actions)
        return sketch

    def launch_export(
        self,
        sketch_id: UUID,
        user_id: UUID,
        mode: str = "zip",
        subdir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Queue an export job and return its task id.

        Args:
            sketch_id: Sketch to export.
            user_id: Requesting user (read for zip, update for path).
            mode: ``"zip"`` (downloadable archive) or ``"path"``
                (write under the server exports root).
            subdir: Optional exports-root subdirectory (path mode).

        Returns:
            ``{"task_id", "status", "mode"}``.
        """
        if mode not in ("zip", "path"):
            raise ValidationError("mode must be 'zip' or 'path'")
        sketch = self._get_sketch_with_permission(
            sketch_id, user_id, ["read"] if mode == "zip" else ["update"]
        )
        if mode == "path":
            resolve_target_dir(subdir, sketch.title or "sketch")
        from ..celery import celery

        result = celery.send_task(
            "export_obsidian",
            args=[str(sketch_id), str(user_id), mode, subdir],
        )
        self._record(
            sketch_id, "job_queued", "Obsidian export queued",
            f"Mode: {mode}", {"task_id": result.id, "mode": mode}, "running",
        )
        return {"task_id": result.id, "status": "queued", "mode": mode}

    def export_status(self, sketch_id: UUID, user_id: UUID, task_id: str) -> Dict[str, Any]:
        """Status (and summary, when done) of one export task."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        from ..celery import celery

        result = celery.AsyncResult(task_id)
        payload: Dict[str, Any] = {"task_id": task_id, "status": result.state.lower()}
        if result.state == "SUCCESS":
            payload["summary"] = result.result
        elif result.state == "FAILURE":
            payload["error"] = str(result.result)
        return payload

    def export_download_path(
        self, sketch_id: UUID, user_id: UUID, task_id: str
    ) -> Path:
        """Filesystem path of a finished zip export (for download)."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        from ..celery import celery

        result = celery.AsyncResult(task_id)
        if result.state != "SUCCESS" or not isinstance(result.result, dict):
            raise NotFoundError("Export zip is not ready")
        zip_path = result.result.get("zip_path")
        if not zip_path or not Path(zip_path).exists():
            raise NotFoundError("Export zip is not available")
        return Path(zip_path)

    def run_export(
        self,
        sketch_id: UUID,
        user_id: UUID,
        mode: str = "zip",
        subdir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute the export synchronously (called by the celery task).

        Args:
            sketch_id: Sketch to export.
            user_id: Requesting user (permission re-checked here).
            mode: ``"zip"`` or ``"path"``.
            subdir: Optional exports-root subdirectory (path mode).

        Returns:
            Export summary (notes, collisions, target/zip path).
        """
        sketch = self._get_sketch_with_permission(
            sketch_id, user_id, ["read"] if mode == "zip" else ["update"]
        )
        self._record(
            sketch_id, "job_running", "Obsidian export running",
            f"Mode: {mode}", {"mode": mode}, "running",
        )
        try:
            files, summary = self._build_files(sketch, user_id)
            summary["mode"] = mode
            summary["sketch_id"] = str(sketch_id)
            if mode == "path":
                target = resolve_target_dir(subdir, sketch.title or "sketch")
                write_result = write_export_directory(files, target)
                summary.update(write_result)
            else:
                zip_bytes = build_export_zip(files)
                zip_dir = exports_root() / "_zips"
                zip_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                zip_path = zip_dir / f"{sketch_id}-{stamp}.zip"
                zip_path.write_bytes(zip_bytes)
                summary["zip_path"] = str(zip_path)
                summary["zip_bytes"] = len(zip_bytes)
            self._record(
                sketch_id, "job_succeeded", "Obsidian export finished",
                f"{summary['notes_written']} notes, "
                f"{summary['collisions']} filename collisions",
                {"notes_written": summary["notes_written"],
                 "collisions": summary["collisions"], "mode": mode},
                "done",
            )
            return summary
        except Exception as exc:
            self._record(
                sketch_id, "job_failed", "Obsidian export failed",
                str(exc), {"mode": mode}, "failed",
            )
            raise

    def _build_files(self, sketch, user_id: UUID):
        """Assemble note files + summary from graph and stores."""
        from ..graph.service import create_graph_service

        graph_service = create_graph_service(
            sketch_id=str(sketch.id), enable_batching=False
        )
        graph_data = graph_service.get_sketch_graph()
        graph = graph_data.model_dump(mode="json", serialize_as_any=True)
        nodes = graph.get("nodes") or []
        edges = graph.get("edges") or []

        observations_by_uuid: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for obs in self._observation_repo.get_by_sketch(sketch.id, limit=100000):
            observations_by_uuid[str(obs.node_uuid)].append({
                "property_name": obs.property_name,
                "value_text": obs.value_text,
                "value_json": obs.value_json,
                "source": obs.source,
                "classification": (
                    obs.classification.value
                    if hasattr(obs.classification, "value")
                    else str(obs.classification)
                ),
                "source_reported_at": (
                    obs.source_reported_at.isoformat()
                    if obs.source_reported_at else None
                ),
                "collected_at": (
                    obs.collected_at.isoformat() if obs.collected_at else None
                ),
            })

        edge_uuids = [str(e.get("uuid")) for e in edges if e.get("uuid")]
        classifications: Dict[str, Dict[str, Any]] = {}
        if edge_uuids:
            for row in self._classification_repo.get_by_relationship_uuids(
                sketch.id, edge_uuids
            ):
                classifications[str(row.relationship_uuid)] = {
                    "classification": (
                        row.classification.value
                        if hasattr(row.classification, "value")
                        else str(row.classification)
                    ),
                    "verification_status": (
                        row.verification_status.value
                        if hasattr(row.verification_status, "value")
                        else str(row.verification_status)
                    ),
                    "confidence_source": row.confidence_source,
                    "confidence_credibility": row.confidence_credibility,
                }

        subjects: List[Dict[str, Any]] = []
        try:
            from .subject_service import create_subject_service

            for subject in create_subject_service(self._db).list_subjects(
                sketch.id, user_id
            ):
                subjects.append({
                    "node_uuid": subject.node_uuid,
                    "node_label": subject.node_label,
                    "role": (
                        subject.role.value
                        if hasattr(subject.role, "value") else str(subject.role)
                    ),
                })
        except Exception as exc:  # noqa: BLE001 - subjects enrich, never block
            logger.warning("obsidian export: subjects unavailable: %s", exc)

        pending = 0
        try:
            pending = len(self._merge_candidate_repo.get_by_sketch(
                sketch.id, status=MergeCandidateStatus.PROPOSED
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("obsidian export: merge candidates unavailable: %s", exc)

        contradictions: Optional[int] = None
        try:
            from .review_service import create_review_service

            contradictions = len(create_review_service(self._db).find_contradictions(
                sketch.id, user_id, _auto_review=False
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("obsidian export: contradictions unavailable: %s", exc)

        investigation = self._investigation_repo.get_by_id(sketch.investigation_id)
        return build_export_files(
            nodes=nodes,
            edges=edges,
            observations_by_uuid=dict(observations_by_uuid),
            classifications=classifications,
            subjects=subjects,
            sketch_name=sketch.title or "Untitled sketch",
            investigation_name=(
                investigation.name if investigation and investigation.name
                else "Investigation"
            ),
            exported_at=datetime.now(timezone.utc).isoformat(),
            pending_merge_candidates=pending,
            contradictions=contradictions,
        )

    def _record(self, sketch_id, kind, title, detail, meta, status) -> None:
        """Fail-soft activity-feed emission for export lifecycle."""
        try:
            from .activity_service import record_activity

            record_activity(
                sketch_id, kind, "obsidian_export", title,
                detail=detail, meta=meta, status=status,
            )
        except Exception:  # noqa: BLE001 - activity never blocks export
            pass


def create_obsidian_export_service(db: Session) -> ObsidianExportService:
    """Factory mirroring the other core services."""
    return ObsidianExportService(
        db,
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
        observation_repo=ObservationRepository(db),
        classification_repo=RelationshipClassificationRepository(db),
        merge_candidate_repo=MergeCandidateRepository(db),
    )
