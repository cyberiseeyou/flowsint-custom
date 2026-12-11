"""Render Document payloads as readable Markdown documents.

Every Document node carries rendered ``content`` so the UI
document viewer shows an actual document — verification
scorecards, candidate leads, court cases, and generic
structured payloads render as headed, readable text
instead of a raw JSON blob (Mat, 2026-12-11: "If it says
document it should be an actual document").
"""
from __future__ import annotations

import json
from typing import Any, Dict, List


def _md_escape(value: Any) -> str:
    """Escape a scalar for Markdown body text."""
    return str(value).replace("|", "\\|")


def _render_value(value: Any, depth: int = 0) -> List[str]:
    """Render an arbitrary JSON value as readable Markdown lines."""
    lines: List[str] = []
    indent = "  " * depth
    if isinstance(value, dict):
        for key, item in value.items():
            label = str(key).replace("_", " ").strip()
            label = label[:1].upper() + label[1:] if label else label
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{indent}- **{label}**")
                lines.extend(_render_value(item, depth + 1))
            elif item not in (None, "", [], {}):
                lines.append(f"{indent}- **{label}:** {_md_escape(item)}")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                lines.extend(_render_value(item, depth))
                lines.append("")
            elif item not in (None, ""):
                lines.append(f"{indent}- {_md_escape(item)}")
    elif value not in (None, ""):
        lines.append(f"{indent}{_md_escape(value)}")
    return lines


def _render_verification(verification: Dict[str, Any]) -> List[str]:
    """Readable identity-verification scorecard section."""
    lines = ["## Identity verification", ""]
    verified = verification.get("verified")
    lines.append(
        f"- **Verified:** {'yes' if verified else 'no'}"
    )
    for key, label in (
        ("ambiguous", "Ambiguous"),
        ("tier", "Tier"),
        ("score", "Score"),
        ("name_agreement", "Name agreement"),
        ("name_basis", "Name basis"),
        ("matched_variant", "Matched surname variant"),
        ("searched_surname", "Searched surname"),
    ):
        value = verification.get(key)
        if value not in (None, "", []):
            lines.append(f"- **{label}:** {_md_escape(value)}")
    searched = verification.get("searched_names") or []
    if searched:
        lines.append("- **Searched names:**")
        for entry in searched:
            if isinstance(entry, dict):
                name = entry.get("full_name") or entry.get("name") or ""
                basis = entry.get("basis") or ""
                lines.append(
                    f"  - {_md_escape(name)}"
                    + (f" ({_md_escape(basis)})" if basis else "")
                )
            elif entry:
                lines.append(f"  - {_md_escape(entry)}")
    for key, label in (
        ("anchors_matched", "Anchors matched"),
        ("anchors_contradicted", "Anchors contradicted"),
        ("anchors_unchecked", "Anchors unchecked"),
        ("rejects", "Reject reasons"),
        ("reasons", "Reasons"),
    ):
        values = verification.get(key) or []
        if values:
            lines.append(f"- **{label}:**")
            for value in values:
                if isinstance(value, dict):
                    lines.extend(_render_value(value, 1))
                else:
                    lines.append(f"  - {_md_escape(value)}")
    lines.append("")
    return lines


def render_document_markdown(title: str, payload: Any) -> str:
    """Render a document payload as a readable Markdown document.

    Every Document node carries this as ``content`` so the UI
    document viewer shows an actual document — verification
    scorecards, candidate leads, court cases, and generic
    structured payloads all render as headed, readable text
    instead of a raw JSON blob.
    """
    lines = [f"# {title}", ""]
    if isinstance(payload, str):
        text = payload.strip()
        if text.startswith("{") or text.startswith("["):
            try:
                payload = json.loads(text)
            except (ValueError, TypeError):
                lines.append(text)
                return "\n".join(lines).strip() + "\n"
        else:
            lines.append(text)
            return "\n".join(lines).strip() + "\n"
    if not isinstance(payload, dict):
        lines.extend(_render_value(payload))
        return "\n".join(lines).strip() + "\n"

    handled = set()
    verification = payload.get("identity_verification")
    if isinstance(verification, dict) and verification:
        lines.extend(_render_verification(verification))
        handled.add("identity_verification")
    note = payload.get("note")
    if note:
        lines.append(f"> {_md_escape(note)}")
        lines.append("")
        handled.add("note")
    coverage = payload.get("coverage")
    if coverage:
        lines.append("## Coverage")
        lines.append("")
        lines.append(_md_escape(coverage))
        lines.append("")
        handled.add("coverage")
    leads = payload.get("leads")
    if isinstance(leads, list) and leads:
        lines.append("## Candidate leads")
        lines.append("")
        for lead in leads:
            if not isinstance(lead, dict):
                lines.append(f"- {_md_escape(lead)}")
                continue
            heading = lead.get("name") or "Candidate"
            lines.append(f"### {_md_escape(heading)}")
            lines.append("")
            lines.extend(_render_value(
                {k: v for k, v in lead.items() if k != "name"}
            ))
            lines.append("")
        handled.add("leads")
    for key in ("corroborated_cases", "other_cases", "cases"):
        cases = payload.get(key)
        if isinstance(cases, list) and cases:
            lines.append(f"## {key.replace('_', ' ').title()}")
            lines.append("")
            for case in cases:
                if isinstance(case, dict):
                    heading = (
                        case.get("case_number") or case.get("title")
                        or case.get("case_id") or "Case"
                    )
                    lines.append(f"### {_md_escape(heading)}")
                    lines.append("")
                    lines.extend(_render_value(case))
                    lines.append("")
                else:
                    lines.append(f"- {_md_escape(case)}")
            handled.add(key)
    for key, value in payload.items():
        if key in handled or value in (None, "", [], {}):
            continue
        label = str(key).replace("_", " ").strip().title()
        lines.append(f"## {label}")
        lines.append("")
        lines.extend(_render_value(value))
        lines.append("")
    return "\n".join(lines).strip() + "\n"

