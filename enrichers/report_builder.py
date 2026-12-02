"""Deterministic dossier + timeline builders over a sketch graph.

Pure functions (T146/T147): given normalized graph nodes/edges and
an anchor Individual, produce a structured Markdown dossier and a
dated event timeline. No LLM is involved — every line traces to a
node property or edge with its source and collected_at provenance,
so the output can be audited against the graph. Dates are never
invented: partial dates keep their precision, undated facts are
listed as undated.

Graph input shape (normalized):
    nodes: [{id, type, props{...}}]
    edges: [{source, target, label, properties{...}}]
``normalize_graph`` adapts Flowsint GraphData objects (GraphNode /
GraphEdge) or plain dicts into that shape.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


def _props_of(node: Any) -> Dict[str, Any]:
    """Extract flat props from a GraphNode, dict, or stub object."""
    if isinstance(node, dict):
        raw = node.get("props") or node.get("nodeProperties") or node
    else:
        raw = getattr(node, "nodeProperties", None)
        if raw is None:
            raw = getattr(node, "props", None) or {}
    if isinstance(raw, dict):
        items = raw.items()
    elif hasattr(raw, "model_dump"):
        items = raw.model_dump(mode="json", serialize_as_any=True).items()
    else:
        items = vars(raw).items()
    props: Dict[str, Any] = {}
    for key, value in items:
        short = key.split(".", 1)[-1] if "." in str(key) else key
        if value is not None and value != "":
            props[short] = value
    return props


def normalize_graph(graph: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Normalize GraphData/dicts into (nodes, edges) plain dicts."""
    raw_nodes = graph.get("nodes") if isinstance(graph, dict) else getattr(graph, "nodes", [])
    raw_edges = graph.get("edges") if isinstance(graph, dict) else getattr(graph, "edges", [])
    nodes: List[Dict[str, Any]] = []
    for node in raw_nodes or []:
        if isinstance(node, dict):
            nid = node.get("id") or node.get("element_id") or ""
            ntype = node.get("type") or node.get("nodeType") or ""
        else:
            nid = getattr(node, "id", "") or ""
            ntype = getattr(node, "nodeType", "") or ""
        nodes.append({
            "id": str(nid),
            "type": str(ntype).lower(),
            "props": _props_of(node),
        })
    edges: List[Dict[str, Any]] = []
    for edge in raw_edges or []:
        if isinstance(edge, dict):
            edges.append({
                "source": str(edge.get("source") or ""),
                "target": str(edge.get("target") or ""),
                "label": str(edge.get("label") or edge.get("type") or ""),
                "properties": dict(edge.get("properties") or {}),
            })
        else:
            edges.append({
                "source": str(getattr(edge, "source", "") or ""),
                "target": str(getattr(edge, "target", "") or ""),
                "label": str(getattr(edge, "label", "") or ""),
                "properties": dict(getattr(edge, "properties", {}) or {}),
            })
    return nodes, edges


def _norm_name(name: str) -> str:
    """Normalize a person name for matching."""
    name = (name or "").lower()
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    tokens = [t for t in re.split(r"\s+", name) if t not in ("jr", "sr", "ii", "iii", "iv")]
    return re.sub(r"[^\w\s'\-]", " ", " ".join(tokens)).strip()


def find_anchor(
    nodes: List[Dict[str, Any]],
    full_name: str,
    birth_date: Optional[str] = None,
    age: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Find the anchor Individual node for a report.

    Matches by normalized full name; ties break on birth_date then
    age agreement. Returns None when no Individual matches.
    """
    target = _norm_name(full_name)
    if not target:
        return None
    best: Optional[Tuple[int, Dict[str, Any]]] = None
    for node in nodes:
        if "individual" not in node["type"]:
            continue
        props = node["props"]
        if props.get("merged_into") or props.get("status") == "merged":
            continue
        if _norm_name(str(props.get("full_name") or "")) != target:
            continue
        score = 1
        if birth_date and props.get("birth_date") == birth_date:
            score += 3
        if age is not None and props.get("age") == age:
            score += 2
        if best is None or score > best[0]:
            best = (score, node)
    return best[1] if best else None


class _Graph:
    """Adjacency helper over normalized nodes/edges."""

    def __init__(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]):
        self.nodes = {n["id"]: n for n in nodes}
        self.edges = edges
        self.out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.inc: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for edge in edges:
            self.out[edge["source"]].append(edge)
            self.inc[edge["target"]].append(edge)

    def neighbors(
        self, node_id: str, labels: Optional[set] = None
    ) -> List[Tuple[Dict[str, Any], Dict[str, Any], str]]:
        """Return (edge, other_node, direction) for adjacent edges."""
        out: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
        for edge in self.out.get(node_id, []):
            if labels and edge["label"] not in labels:
                continue
            other = self.nodes.get(edge["target"])
            if other:
                out.append((edge, other, "out"))
        for edge in self.inc.get(node_id, []):
            if labels and edge["label"] not in labels:
                continue
            other = self.nodes.get(edge["source"])
            if other:
                out.append((edge, other, "in"))
        return out


def _prov(props: Dict[str, Any]) -> str:
    """Short provenance suffix from node/edge props."""
    bits = []
    source = props.get("source") or props.get("sources")
    if source:
        bits.append(str(source) if not isinstance(source, list) else ", ".join(map(str, source)))
    collected = props.get("collected_at")
    if collected:
        bits.append(str(collected)[:10])
    classification = props.get("information_classification")
    if classification:
        bits.append(str(classification))
    return f" [{'; '.join(bits)}]" if bits else ""


def _display_name(node: Dict[str, Any]) -> str:
    """Best display label for a node."""
    props = node["props"]
    for key in ("full_name", "name", "title", "number", "email", "value",
                "username", "url", "address", "case_number"):
        if props.get(key):
            return str(props[key])
    if "location" in node["type"]:
        parts = [props.get("address"), props.get("city"), props.get("state"), props.get("zip")]
        return ", ".join(str(p) for p in parts if p) or "Location"
    return node["type"] or node["id"]


def _address_label(props: Dict[str, Any]) -> str:
    """Format a Location node's address."""
    parts = [props.get("address"), props.get("city"), props.get("state"), props.get("zip")]
    label = ", ".join(str(p) for p in parts if p)
    if props.get("address_partial") in (True, "true"):
        label += " (partial — house number masked at source)"
    return label


def build_dossier(
    anchor_id: str,
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    generated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a structured Markdown dossier for one Individual.

    Returns:
        Dict with markdown, subject name, and section counts.
    """
    graph = _Graph(nodes, edges)
    anchor = graph.nodes.get(anchor_id)
    if not anchor:
        return {"markdown": "", "subject": None, "error": "anchor not in graph"}
    props = anchor["props"]
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    subject = _display_name(anchor)
    lines: List[str] = [f"# Dossier: {subject}", "", f"Generated {generated_at[:19]}Z from sketch graph data. Every fact carries its source; nothing here is inferred by a model.", ""]

    # Identity
    lines.append("## Identity")
    identity_bits = []
    if props.get("birth_date"):
        identity_bits.append(f"Born {props['birth_date']}")
    if props.get("age") is not None:
        identity_bits.append(f"Age {props['age']}")
    if props.get("is_deceased") or props.get("death_date"):
        identity_bits.append(
            f"Deceased {props.get('death_date') or ''} {props.get('death_place') or ''}".strip()
        )
    if props.get("maiden_name"):
        identity_bits.append(f"Maiden name {props['maiden_name']}")
    if props.get("investigation_role"):
        identity_bits.append(f"Role {props['investigation_role']}")
    lines.append("- " + ("; ".join(identity_bits) if identity_bits else "No identity details recorded") + _prov(props))
    aliases = props.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.split(",") if a.strip()]
    if aliases:
        lines.append(f"- Aliases: {', '.join(map(str, aliases))}{_prov(props)}")
    if props.get("photo_url"):
        lines.append(f"- Photo: {props['photo_url']}{_prov(props)}")
    lines.append("")

    # Contact
    phones, emails = [], []
    for edge, other, _d in graph.neighbors(anchor_id):
        if "phone" in other["type"]:
            phones.append((edge, other))
        elif "email" in other["type"]:
            emails.append((edge, other))
    lines.append("## Contact")
    if phones:
        for _edge, node in sorted(phones, key=lambda t: _display_name(t[1])):
            p = node["props"]
            detail = ", ".join(
                str(p[k]) for k in ("carrier", "line_type", "region") if p.get(k)
            )
            lines.append(f"- Phone {p.get('number')}" + (f" ({detail})" if detail else "") + _prov(p))
    if emails:
        for _edge, node in sorted(emails, key=lambda t: _display_name(t[1])):
            lines.append(f"- Email {node['props'].get('email')}{_prov(node['props'])}")
    if not phones and not emails:
        lines.append("- No phone or email nodes linked")
    lines.append("")

    # Addresses
    lines.append("## Addresses")
    addr_rows = []
    for edge, other, _d in graph.neighbors(anchor_id, {"LIVES_AT", "LIVED_AT", "BURIED_AT", "OWNS", "RESIDES_AT"}):
        if "location" in other["type"]:
            addr_rows.append((edge, other))
    if addr_rows:
        for edge, node in sorted(addr_rows, key=lambda t: t[0]["label"]):
            validity = ""
            ep = edge["properties"]
            if ep.get("valid_from") or ep.get("valid_until"):
                validity = f" ({ep.get('valid_from') or '?'} → {ep.get('valid_until') or 'present'})"
            lines.append(f"- {edge['label']}: {_address_label(node['props'])}{validity}{_prov(ep or node['props'])}")
    else:
        lines.append("- No address nodes linked")
    lines.append("")

    # Family + associates
    lines.append("## Family")
    family_rows = []
    for edge, other, _d in graph.neighbors(anchor_id, {"RELATED_TO", "MARRIED_TO"}):
        if "individual" in other["type"]:
            family_rows.append((edge, other))
    if family_rows:
        for edge, node in sorted(family_rows, key=lambda t: _display_name(t[1])):
            p = node["props"]
            ep = edge["properties"]
            rel = ep.get("relationship") or edge["label"]
            basis = ep.get("relationship_basis") or ""
            bits = [f"{_display_name(node)} — {rel}"]
            if p.get("birth_date"):
                bits.append(f"b. {p['birth_date']}")
            if p.get("death_date"):
                bits.append(f"d. {p['death_date']}")
            if basis:
                bits.append(f"basis: {basis}")
            lines.append("- " + "; ".join(bits) + _prov(ep or p))
    else:
        lines.append("- No family relationships recorded")
    lines.append("")

    lines.append("## Associates")
    assoc_rows = [
        (e, n) for e, n, _d in graph.neighbors(anchor_id, {"ASSOCIATED_WITH"})
        if "individual" in n["type"]
    ]
    if assoc_rows:
        for edge, node in sorted(assoc_rows, key=lambda t: _display_name(t[1])):
            lines.append(f"- {_display_name(node)}{_prov(edge['properties'] or node['props'])}")
    else:
        lines.append("- No associates recorded")
    lines.append("")

    # Accounts & sites (2-hop via contact/username nodes)
    lines.append("## Accounts and Sites")
    account_rows: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
    seen_accounts = set()
    first_hop = [n for _e, n, _d in graph.neighbors(anchor_id)]
    for mid in first_hop:
        for edge, other, _d in graph.neighbors(mid["id"], {"HAS_ACCOUNT", "REGISTERED_ON", "HAS_USERNAME", "FOUND_ON"}):
            if other["id"] == anchor_id or other["id"] in seen_accounts:
                continue
            if any(t in other["type"] for t in ("socialaccount", "website", "username")):
                seen_accounts.add(other["id"])
                account_rows.append((_display_name(mid), other, edge["properties"]))
    for edge, other, _d in graph.neighbors(anchor_id, {"HAS_ACCOUNT", "REGISTERED_ON", "HAS_USERNAME"}):
        if other["id"] not in seen_accounts:
            seen_accounts.add(other["id"])
            account_rows.append((subject, other, edge["properties"]))
    if account_rows:
        for via, node, ep in sorted(account_rows, key=lambda t: _display_name(t[1])):
            p = node["props"]
            url = p.get("profile_url") or p.get("url") or ""
            platform = p.get("platform") or p.get("title") or node["type"]
            lines.append(f"- {platform}: {url} (via {via}){_prov(ep or p)}")
    else:
        lines.append("- No accounts or sites recorded")
    lines.append("")

    # Court cases
    lines.append("## Court Cases")
    case_rows = [
        (e, n) for e, n, _d in graph.neighbors(anchor_id)
        if "courtcase" in n["type"]
    ]
    if case_rows:
        for edge, node in sorted(case_rows, key=lambda t: _display_name(t[1])):
            p = node["props"]
            bits = [str(p.get("case_number") or _display_name(node))]
            for key in ("case_type", "status", "filing_date", "court"):
                if p.get(key):
                    bits.append(str(p[key]))
            lines.append("- " + "; ".join(bits) + _prov(p))
    else:
        lines.append("- No court cases linked")
    lines.append("")

    # Documents
    lines.append("## Documents and Evidence")
    doc_rows = [
        (e, n) for e, n, _d in graph.neighbors(anchor_id)
        if "document" in n["type"]
    ]
    if doc_rows:
        for edge, node in sorted(doc_rows, key=lambda t: _display_name(t[1])):
            p = node["props"]
            lines.append(f"- {p.get('title') or 'Document'} ({p.get('doc_type') or 'document'}){_prov(p)}")
    else:
        lines.append("- No documents linked")
    lines.append("")

    # Open questions
    lines.append("## Open Questions")
    questions: List[str] = []
    for edge, other, _d in graph.neighbors(anchor_id):
        ep = edge["properties"]
        if ep.get("needs_review") in (True, "true"):
            questions.append(
                f"Relationship to {_display_name(other)} ({ep.get('relationship') or edge['label']}) is inferred and needs review"
                + (f" — cited: {ep['cited_text']}" if ep.get("cited_text") else "")
            )
    for _edge, node in family_rows:
        if not node["props"].get("birth_date"):
            questions.append(f"No birth date on file for family member {_display_name(node)}")
    for edge, node in addr_rows:
        if node["props"].get("address_partial") in (True, "true"):
            questions.append(f"Partial address needs completion: {_address_label(node['props'])}")
    same_name = [
        n for n in nodes
        if "individual" in n["type"] and n["id"] != anchor_id
        and _norm_name(str(n["props"].get("full_name") or "")) == _norm_name(subject)
        and not n["props"].get("merged_into")
    ]
    if same_name:
        questions.append(f"{len(same_name)} other node(s) share this name — run merge resolution to confirm duplicates")
    if questions:
        for q in questions:
            lines.append(f"- {q}")
    else:
        lines.append("- None flagged")
    lines.append("")

    counts = {
        "phones": len(phones), "emails": len(emails),
        "addresses": len(addr_rows), "family": len(family_rows),
        "associates": len(assoc_rows), "accounts": len(account_rows),
        "court_cases": len(case_rows), "documents": len(doc_rows),
        "open_questions": len(questions),
    }
    return {"markdown": "\n".join(lines), "subject": subject, "counts": counts}


def _parse_date(value: Any) -> Optional[Tuple[Tuple[int, int, int], str, str]]:
    """Parse a partial date into (sort_key, display, precision)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))), text[:10], "day"
    m = re.match(r"^(\d{4})-(\d{2})$", text)
    if m:
        return (int(m.group(1)), int(m.group(2)), 1), text, "month"
    m = re.match(r"^(\d{4})$", text)
    if m:
        return (int(m.group(1)), 1, 1), text, "year"
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%B %Y", "%b %Y"):
        try:
            parsed = datetime.strptime(text, fmt)
            precision = "day" if "%d" in fmt else "month"
            return (parsed.year, parsed.month, parsed.day), text, precision
        except ValueError:
            continue
    m = re.search(r"(\d{4})", text)
    if m:
        return (int(m.group(1)), 1, 1), text, "year"
    return None


def build_timeline(
    anchor_id: str,
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    generated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a dated event timeline for one Individual.

    Events come from node dates (birth/death/court filings/account
    joins), edge validity periods, and grouped data-collection
    activity. Undated facts are listed separately, never assigned
    invented dates.

    Returns:
        Dict with events, markdown, and subject.
    """
    graph = _Graph(nodes, edges)
    anchor = graph.nodes.get(anchor_id)
    if not anchor:
        return {"events": [], "markdown": "", "subject": None, "error": "anchor not in graph"}
    props = anchor["props"]
    subject = _display_name(anchor)
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    events: List[Dict[str, Any]] = []
    undated: List[str] = []

    def add(date_value: Any, kind: str, label: str, source: Any = None) -> None:
        parsed = _parse_date(date_value)
        if not parsed:
            undated.append(label)
            return
        key, display, precision = parsed
        events.append({
            "sort_key": key, "date": display, "precision": precision,
            "kind": kind, "label": label, "source": str(source or ""),
        })

    if props.get("birth_date"):
        add(props["birth_date"], "birth", f"{subject} born", props.get("source"))
    if props.get("death_date"):
        place = f" in {props['death_place']}" if props.get("death_place") else ""
        add(props["death_date"], "death", f"{subject} died{place}", props.get("source"))

    for edge, other, _d in graph.neighbors(anchor_id):
        ep = edge["properties"]
        label = edge["label"]
        if label in ("LIVES_AT", "LIVED_AT", "BURIED_AT", "OWNS"):
            addr = _address_label(other["props"])
            when = ep.get("valid_from") or ep.get("source_reported_at") or ep.get("collected_at") or other["props"].get("collected_at")
            verb = {"LIVES_AT": "Residence recorded", "LIVED_AT": "Former residence recorded",
                    "BURIED_AT": "Buried", "OWNS": "Property recorded"}[label]
            validity = ""
            if ep.get("valid_from") or ep.get("valid_until"):
                validity = f" (valid {ep.get('valid_from') or '?'} → {ep.get('valid_until') or 'present'})"
            add(when, "address", f"{verb}: {addr}{validity}", ep.get("source") or other["props"].get("source"))
        elif label == "MARRIED_TO":
            when = ep.get("marriage_date") or ep.get("source_reported_at") or ep.get("collected_at")
            add(when, "marriage", f"Married {_display_name(other)}", ep.get("source"))
        elif "courtcase" in other["type"]:
            cp = other["props"]
            when = cp.get("filing_date") or cp.get("date") or cp.get("collected_at")
            add(when, "court", f"Court case {cp.get('case_number') or _display_name(other)} ({cp.get('case_type') or 'case'})", cp.get("source"))
        elif "document" in other["type"]:
            dp = other["props"]
            when = dp.get("created_date") or dp.get("collected_at")
            add(when, "document", f"Document: {dp.get('title') or 'untitled'}", dp.get("source") or dp.get("author"))

    # Account join dates (direct + 2-hop via contact nodes).
    seen_accounts = set()
    first_hop = [n for _e, n, _d in graph.neighbors(anchor_id)]
    for mid in first_hop:
        for edge, other, _d in graph.neighbors(mid["id"], {"HAS_ACCOUNT", "REGISTERED_ON"}):
            if other["id"] in seen_accounts or other["id"] == anchor_id:
                continue
            seen_accounts.add(other["id"])
            p = other["props"]
            joined = None
            fields_raw = p.get("account_fields")
            if isinstance(fields_raw, str) and fields_raw:
                try:
                    joined = (json.loads(fields_raw) or {}).get("joined")
                except ValueError:
                    joined = None
            platform = p.get("platform") or p.get("title") or _display_name(other)
            add(joined or p.get("collected_at"), "account",
                f"Account on {platform} (via {_display_name(mid)})", p.get("source"))

    # Grouped collection activity across the anchor's neighborhood.
    neighborhood = {anchor_id} | {n["id"] for n in first_hop}
    groups: Dict[Tuple[str, str], int] = defaultdict(int)
    for nid in neighborhood:
        node = graph.nodes.get(nid)
        if not node:
            continue
        p = node["props"]
        collected = str(p.get("collected_at") or "")[:10]
        if collected:
            groups[(collected, str(p.get("source") or "unknown"))] += 1
    for (day, source), count in sorted(groups.items()):
        add(day, "collection", f"{count} item(s) collected from {source}", source)

    events.sort(key=lambda e: (e["sort_key"], e["kind"], e["label"]))

    lines = [f"# Timeline: {subject}", "", f"Generated {generated_at[:19]}Z. Dates keep their source precision; undated facts are listed separately.", ""]
    if events:
        for event in events:
            src = f" [{event['source']}]" if event["source"] else ""
            lines.append(f"- **{event['date']}** ({event['kind']}) — {event['label']}{src}")
    else:
        lines.append("- No dated events in graph")
    if undated:
        lines.append("")
        lines.append("## Undated")
        for item in dict.fromkeys(undated):
            lines.append(f"- {item}")
    return {
        "events": [
            {k: v for k, v in e.items() if k != "sort_key"} for e in events
        ],
        "undated": list(dict.fromkeys(undated)),
        "markdown": "\n".join(lines),
        "subject": subject,
    }


def gravatar_url(email: str) -> str:
    """Return the Gravatar avatar URL for an email address.

    Args:
        email: Email address (any case/whitespace).

    Returns:
        Gravatar URL with ``d=404`` so a missing avatar fails the
        download instead of returning a placeholder.
    """
    import hashlib

    digest = hashlib.md5((email or "").strip().lower().encode()).hexdigest()
    return f"https://www.gravatar.com/avatar/{digest}?s=512&d=404"


_EMAIL_TOKEN_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _emails_from_value(value: Any) -> List[str]:
    """Extract email addresses from a prop value of any shape.

    Handles plain strings, comma/space-separated lists, JSON list
    strings, and real lists.

    Args:
        value: Raw property value.

    Returns:
        Normalized (lowercased, deduped) email addresses.
    """
    found: List[str] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_emails_from_value(item))
    elif isinstance(value, str):
        found.extend(m.group(0).lower() for m in _EMAIL_TOKEN_RE.finditer(value))
    seen: set = set()
    unique: List[str] = []
    for email in found:
        if email not in seen:
            seen.add(email)
            unique.append(email)
    return unique


def extract_emails(value: Any) -> List[str]:
    """Extract normalized email addresses from a prop value.

    Public wrapper over :func:`_emails_from_value` for enrichers
    that need email discovery outside graph candidate collection.

    Args:
        value: Raw property value (string, JSON list string, list).

    Returns:
        Normalized (lowercased, deduped) email addresses.
    """
    return _emails_from_value(value)


def collect_anchor_emails(
    anchor_id: str,
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> List[str]:
    """Collect every email address known for an anchor Individual.

    Sources: the anchor's own ``emails``/``email`` props (plain
    strings written by people-search fan-outs) and linked Email
    neighbor nodes. Used both for Gravatar derivation and for
    photo-prerequisite analysis (no emails means Gravatar cannot
    be checked at all).

    Args:
        anchor_id: Element id of the anchor node.
        nodes: Normalized graph nodes.
        edges: Normalized graph edges.

    Returns:
        Normalized, deduped email addresses.
    """
    graph = _Graph(nodes, edges)
    anchor = graph.nodes.get(anchor_id)
    if not anchor:
        return []
    emails: List[str] = []
    for key in ("emails", "email"):
        emails.extend(_emails_from_value(anchor["props"].get(key)))
    for _edge, other, _d in graph.neighbors(anchor_id):
        if "email" in other["type"]:
            emails.extend(_emails_from_value(other["props"].get("email")))
            emails.extend(_emails_from_value(other["props"].get("value")))
    seen: set = set()
    unique: List[str] = []
    for email in emails:
        if email not in seen:
            seen.add(email)
            unique.append(email)
    return unique


def collect_photo_candidates(
    anchor_id: str,
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Collect photo URL candidates for an Individual from the graph.

    Sources: photo_url/avatar_url/photo_urls props on the anchor and
    its contact/account neighbors, photo lists embedded in linked
    Document JSON (Zehef/BTE profiles), and a Gravatar URL derived
    from every known email — linked Email nodes and the anchor's
    own ``emails`` prop alike (validated later by download).
    """
    graph = _Graph(nodes, edges)
    anchor = graph.nodes.get(anchor_id)
    if not anchor:
        return []
    candidates: List[Dict[str, Any]] = []
    seen = set()

    # URLs another Individual owns are that person's photos, wherever
    # they surface — including a subject photo_urls prop polluted by
    # an earlier run that collected relatives' thumbnails.
    other_owned = set()
    for node in nodes:
        if node["id"] == anchor_id or "individual" not in node["type"]:
            continue
        p = node["props"]
        for key in ("photo_url", "avatar_url"):
            if isinstance(p.get(key), str):
                other_owned.add(p[key].strip())
        urls = p.get("photo_urls")
        if isinstance(urls, str):
            try:
                urls = json.loads(urls)
            except ValueError:
                urls = [urls]
        if isinstance(urls, list):
            other_owned.update(u.strip() for u in urls if isinstance(u, str))

    def add(url: Any, source: str, node_name: str) -> None:
        if not url or not isinstance(url, str):
            return
        url = url.strip()
        if not url.startswith("http") or url in seen or url in other_owned:
            return
        if "api.behindtheemail.com" in url:
            return  # masked BTE previews are not usable photos
        # Provenance by host beats a stale node-level source stamp.
        if "images.findagrave.com" in url:
            source = "findagrave"
        elif "gravatar.com" in url and source != "gravatar-derived":
            source = "gravatar"
        elif "githubusercontent.com" in url:
            source = "github"
        seen.add(url)
        candidates.append({"url": url, "source": source, "node": node_name})

    def from_node(node: Dict[str, Any]) -> None:
        p = node["props"]
        name = _display_name(node)
        add(p.get("photo_url"), str(p.get("source") or node["type"]), name)
        add(p.get("avatar_url"), str(p.get("source") or node["type"]), name)
        urls = p.get("photo_urls")
        if isinstance(urls, str):
            try:
                urls = json.loads(urls)
            except ValueError:
                urls = [urls]
        if isinstance(urls, list):
            for url in urls:
                add(url, str(p.get("source") or node["type"]), name)

    from_node(anchor)
    # Gravatar from every known email, including the anchor's own
    # plain-string emails prop (people-search fan-outs write emails
    # there without always creating Email nodes).
    for email in collect_anchor_emails(anchor_id, nodes, edges):
        add(gravatar_url(email), "gravatar-derived", email)
    for _edge, other, _d in graph.neighbors(anchor_id):
        if "document" in other["type"]:
            description = other["props"].get("description") or ""
            try:
                parsed = json.loads(description)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                gravatar = parsed.get("gravatar") or {}
                for url in gravatar.get("photos") or []:
                    add(url, "zehef-gravatar", _display_name(other))
                for gh in parsed.get("github") or []:
                    if isinstance(gh, dict):
                        add(gh.get("avatar_url"), "zehef-github", _display_name(other))
            continue
        if "individual" in other["type"]:
            # A relative's photo_url is that relative's photo, never the
            # subject's. Memorial family sections put thumbnails on the
            # family nodes; collecting them here misattributes them.
            continue
        from_node(other)
        # Accounts 2 hops out carry profile photos too.
        for _e2, acct, _d2 in graph.neighbors(other["id"], {"HAS_ACCOUNT", "REGISTERED_ON"}):
            from_node(acct)
    return candidates
