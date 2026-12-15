"""Investigation report exports: GraphML, STIX 2.1, HTML, PDF.

Pure functions over normalized node/edge dicts (the
``lineage_service.normalize_graph`` shape: nodes ``{uuid, label,
type, props}``, edges ``{id, source, target, label, props}``).
No reportlab in the dependency set, so PDF is a minimal, valid
PDF 1.4 writer (uncompressed text streams, Helvetica) — real
output, not a stub.
"""
from __future__ import annotations

import html
import json
import re
import uuid as _uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Sequence
from xml.etree import ElementTree as ET

_GRAPHML_NS = "http://graphml.graphdrawing.org/xmlns"
_STIX_NS = _uuid.UUID("2f7c9d3e-0000-4000-8000-000000000001")


def _scalar(value: Any) -> str:
    """Render a property value as a flat string for export formats."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "; ".join(_scalar(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


def _node_id(node: Mapping[str, Any]) -> str:
    """Stable export id for a node dict."""
    return str(node.get("uuid") or node.get("id") or node.get("element_id") or "")


def to_graphml(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    title: str = "flowsint",
) -> str:
    """Serialize the graph as GraphML XML.

    Args:
        nodes: Normalized node dicts.
        edges: Normalized edge dicts (source/target are node uuids).
        title: Graph id/title.

    Returns:
        GraphML document string (parseable XML).
    """
    ET.register_namespace("", _GRAPHML_NS)
    root = ET.Element(f"{{{_GRAPHML_NS}}}graphml")
    keys: Dict[str, str] = {}

    def key_id(name: str, domain: str) -> str:
        """Register/return a GraphML key id for an attribute name."""
        cache_key = f"{domain}:{name}"
        if cache_key not in keys:
            kid = f"k{len(keys)}"
            keys[cache_key] = kid
            key_el = ET.SubElement(root, f"{{{_GRAPHML_NS}}}key")
            key_el.set("id", kid)
            key_el.set("for", domain)
            key_el.set("attr.name", name)
            key_el.set("attr.type", "string")
        return keys[cache_key]

    # Pre-register keys so <key> elements precede <graph>.
    for node in nodes:
        key_id("label", "node"); key_id("type", "node")
        for name in (node.get("props") or {}):
            key_id(str(name), "node")
    for edge in edges:
        key_id("label", "edge")
        for name in (edge.get("props") or {}):
            key_id(str(name), "edge")

    graph = ET.SubElement(root, f"{{{_GRAPHML_NS}}}graph")
    graph.set("id", re.sub(r"[^A-Za-z0-9_-]", "_", title) or "flowsint")
    graph.set("edgedefault", "directed")
    known = set()
    for node in nodes:
        nid = _node_id(node)
        if not nid or nid in known:
            continue
        known.add(nid)
        el = ET.SubElement(graph, f"{{{_GRAPHML_NS}}}node")
        el.set("id", nid)
        attrs = {"label": node.get("label"), "type": node.get("type")}
        attrs.update(node.get("props") or {})
        for name, value in attrs.items():
            if value in (None, ""):
                continue
            data = ET.SubElement(el, f"{{{_GRAPHML_NS}}}data")
            data.set("key", key_id(str(name), "node"))
            data.text = _scalar(value)
    for index, edge in enumerate(edges):
        source, target = str(edge.get("source") or ""), str(edge.get("target") or "")
        if source not in known or target not in known:
            continue
        el = ET.SubElement(graph, f"{{{_GRAPHML_NS}}}edge")
        el.set("id", str(edge.get("id") or f"e{index}"))
        el.set("source", source)
        el.set("target", target)
        attrs = {"label": edge.get("label")}
        attrs.update(edge.get("props") or {})
        for name, value in attrs.items():
            if value in (None, ""):
                continue
            data = ET.SubElement(el, f"{{{_GRAPHML_NS}}}data")
            data.set("key", key_id(str(name), "edge"))
            data.text = _scalar(value)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


_STIX_TYPE_MAP = {
    "individual": ("identity", "individual"),
    "organization": ("identity", "organization"),
    "email": ("email-addr", None),
    "phone": ("x-flowsint-phone", None),
    "location": ("location", None),
    "domain": ("domain-name", None),
    "website": ("url", None),
    "ip": ("ipv4-addr", None),
    "username": ("user-account", None),
    "document": ("report", None),
}


def _stix_id(kind: str, seed: str) -> str:
    """Deterministic STIX id (uuid5) so re-exports are stable."""
    return f"{kind}--{_uuid.uuid5(_STIX_NS, f'{kind}:{seed}')}"


def to_stix_bundle(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    title: str = "flowsint investigation",
) -> Dict[str, Any]:
    """Serialize the graph as a STIX 2.1 bundle dict.

    Mapped types use native STIX objects; unmapped Flowsint types
    become ``x-flowsint-<type>`` custom objects (valid STIX 2.1
    extension naming). Edges become relationship objects.

    Args:
        nodes: Normalized node dicts.
        edges: Normalized edge dicts.
        title: Report title for the bundle's report object.

    Returns:
        Bundle dict with ``type``, ``id``, and ``objects``.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    objects: List[Dict[str, Any]] = []
    id_by_node: Dict[str, str] = {}
    for node in nodes:
        nid = _node_id(node)
        if not nid or nid in id_by_node:
            continue
        raw_type = str(node.get("type") or "entity").lower()
        stix_type, identity_class = _STIX_TYPE_MAP.get(
            raw_type, (f"x-flowsint-{re.sub(r'[^a-z0-9-]', '-', raw_type)}", None)
        )
        stix_id = _stix_id(stix_type, nid)
        id_by_node[nid] = stix_id
        props = node.get("props") or {}
        obj: Dict[str, Any] = {
            "type": stix_type,
            "spec_version": "2.1",
            "id": stix_id,
            "created": now,
            "modified": now,
            "name": str(node.get("label") or nid),
            "x_flowsint_uuid": nid,
            "x_flowsint_type": raw_type,
        }
        if identity_class:
            obj["identity_class"] = identity_class
        if stix_type in ("email-addr", "domain-name", "url", "ipv4-addr"):
            obj["value"] = str(props.get("value") or node.get("label") or "")
        if props:
            obj["x_flowsint_props"] = {
                str(k): _scalar(v) for k, v in props.items() if v not in (None, "")
            }
        objects.append(obj)
    for edge in edges:
        source = id_by_node.get(str(edge.get("source") or ""))
        target = id_by_node.get(str(edge.get("target") or ""))
        if not source or not target:
            continue
        label = str(edge.get("label") or "related-to").lower().replace("_", "-")
        objects.append({
            "type": "relationship",
            "spec_version": "2.1",
            "id": _stix_id("relationship", f"{source}:{label}:{target}"),
            "created": now,
            "modified": now,
            "relationship_type": label,
            "source_ref": source,
            "target_ref": target,
        })
    objects.append({
        "type": "report",
        "spec_version": "2.1",
        "id": _stix_id("report", title),
        "created": now,
        "modified": now,
        "name": title,
        "published": now,
        "object_refs": [o["id"] for o in objects],
    })
    return {
        "type": "bundle",
        "id": _stix_id("bundle", title),
        "objects": objects,
    }


def _summary_lines(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    title: str,
) -> List[str]:
    """Plain-text report lines shared by HTML and PDF renderers."""
    lines = [
        title,
        f"Generated {datetime.now(timezone.utc).isoformat()}",
        f"Nodes: {len(nodes)}  Edges: {len(edges)}",
        "",
        "Entities",
    ]
    for node in sorted(nodes, key=lambda n: str(n.get("label") or "")):
        lines.append(f"- [{node.get('type') or 'entity'}] {node.get('label') or _node_id(node)}")
        for name, value in sorted((node.get("props") or {}).items()):
            if value not in (None, "", [], {}):
                lines.append(f"    {name}: {_scalar(value)[:200]}")
    lines += ["", "Relationships"]
    label_by_id = {_node_id(n): str(n.get("label") or _node_id(n)) for n in nodes}
    for edge in edges:
        lines.append(
            f"- {label_by_id.get(str(edge.get('source')), edge.get('source'))} "
            f"--{edge.get('label') or 'RELATED'}--> "
            f"{label_by_id.get(str(edge.get('target')), edge.get('target'))}"
        )
    return lines


def to_html_report(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    title: str = "Flowsint investigation report",
) -> str:
    """Render a standalone HTML report (all values escaped).

    Args:
        nodes: Normalized node dicts.
        edges: Normalized edge dicts.
        title: Report title.

    Returns:
        Complete HTML document string.
    """
    esc = html.escape
    label_by_id = {_node_id(n): str(n.get("label") or _node_id(n)) for n in nodes}
    node_rows = "".join(
        f"<tr><td>{esc(str(n.get('type') or ''))}</td>"
        f"<td>{esc(str(n.get('label') or ''))}</td>"
        f"<td>{esc('; '.join(f'{k}: {_scalar(v)[:120]}' for k, v in sorted((n.get('props') or {}).items()) if v not in (None, '')))}</td></tr>"
        for n in sorted(nodes, key=lambda x: str(x.get("label") or ""))
    )
    edge_rows = "".join(
        f"<tr><td>{esc(label_by_id.get(str(e.get('source')), str(e.get('source'))))}</td>"
        f"<td>{esc(str(e.get('label') or ''))}</td>"
        f"<td>{esc(label_by_id.get(str(e.get('target')), str(e.get('target'))))}</td></tr>"
        for e in edges
    )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>{esc(title)}</title>"
        "<style>body{font-family:sans-serif;margin:2rem}"
        "table{border-collapse:collapse;width:100%}"
        "td,th{border:1px solid #ccc;padding:4px 8px;text-align:left;"
        "vertical-align:top}</style></head><body>"
        f"<h1>{esc(title)}</h1>"
        f"<p>Generated {esc(datetime.now(timezone.utc).isoformat())} — "
        f"{len(nodes)} entities, {len(edges)} relationships.</p>"
        "<h2>Entities</h2><table><tr><th>Type</th><th>Label</th>"
        f"<th>Properties</th></tr>{node_rows}</table>"
        "<h2>Relationships</h2><table><tr><th>From</th><th>Relation</th>"
        f"<th>To</th></tr>{edge_rows}</table>"
        "</body></html>"
    )


def _pdf_escape(text: str) -> str:
    """Escape a string for a PDF literal and strip non-latin1 chars."""
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def to_pdf_report(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    title: str = "Flowsint investigation report",
) -> bytes:
    """Render a minimal valid PDF 1.4 report (no external deps).

    Args:
        nodes: Normalized node dicts.
        edges: Normalized edge dicts.
        title: Report title.

    Returns:
        PDF bytes starting with ``%PDF-1.4``.
    """
    lines: List[str] = []
    for raw in _summary_lines(nodes, edges, title):
        while len(raw) > 110:
            lines.append(raw[:110])
            raw = "    " + raw[110:]
        lines.append(raw)
    pages = [lines[i:i + 48] for i in range(0, len(lines), 48)] or [[]]

    objects: List[bytes] = []
    # 1: catalog, 2: pages, 3: font; page/content pairs follow.
    page_ids = [4 + 2 * i for i in range(len(pages))]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, page_lines in enumerate(pages):
        content_id = page_ids[index] + 1
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {content_id} 0 R "
                f"/Resources << /Font << /F1 3 0 R >> >> >>"
            ).encode()
        )
        stream_lines = ["BT /F1 10 Tf 40 750 Td 14 TL"]
        for line in page_lines:
            stream_lines.append(f"({_pdf_escape(line)}) Tj T*")
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode("latin-1", "replace")
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: List[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)
