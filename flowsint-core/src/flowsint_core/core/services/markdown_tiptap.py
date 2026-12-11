"""Convert Markdown to Tiptap (ProseMirror) document JSON.

Analysis content is stored as Tiptap JSON; deterministic
Markdown producers (the dossier builder) convert through
here so their output lands in the analysis area in the
same editable form as LLM analyses. Supports the subset
the dossier emits: ATX headings, paragraphs, bullet and
numbered lists, blockquotes, bold, italic, inline code,
and links.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

_INLINE_RE = re.compile(
    r"(\*\*.+?\*\*|__.+?__|\*[^*]+?\*|_[^_]+?_|`[^`]+?`"
    r"|\[[^\]]+?\]\([^)]+?\))"
)


def _text_node(text: str, marks: List[Dict[str, Any]] | None = None):
    node: Dict[str, Any] = {"type": "text", "text": text}
    if marks:
        node["marks"] = marks
    return node


def _inline(text: str) -> List[Dict[str, Any]]:
    """Parse inline Markdown (bold/italic/code/links)."""
    nodes: List[Dict[str, Any]] = []
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            nodes.append(_text_node(text[pos:match.start()]))
        token = match.group(0)
        if token.startswith("**") or token.startswith("__"):
            inner = token[2:-2]
            nodes.append(_text_node(inner, [{"type": "bold"}]))
        elif token.startswith("`"):
            nodes.append(_text_node(token[1:-1], [{"type": "code"}]))
        elif token.startswith("["):
            label, _, href = token[1:].partition("](")
            href = href.rstrip(")")
            nodes.append(_text_node(label, [{
                "type": "link",
                "attrs": {"href": href, "target": "_blank"},
            }]))
        else:
            nodes.append(_text_node(token[1:-1], [{"type": "italic"}]))
        pos = match.end()
    if pos < len(text):
        nodes.append(_text_node(text[pos:]))
    return [n for n in nodes if n.get("text")]


def markdown_to_tiptap(markdown: str) -> Dict[str, Any]:
    """Convert Markdown text to a Tiptap document dict."""
    blocks: List[Dict[str, Any]] = []
    lines = str(markdown or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            blocks.append({
                "type": "heading",
                "attrs": {"level": len(heading.group(1))},
                "content": _inline(heading.group(2).strip()),
            })
            i += 1
            continue
        if re.match(r"^[-*]\s+", stripped):
            items = []
            while i < len(lines) and re.match(
                r"^\s*[-*]\s+", lines[i]
            ):
                item_text = re.sub(r"^\s*[-*]\s+", "", lines[i]).strip()
                # Continuation lines indented under the item
                i += 1
                while i < len(lines) and re.match(
                    r"^\s{2,}\S", lines[i]
                ) and not re.match(r"^\s*[-*]\s+", lines[i]):
                    item_text += " " + lines[i].strip()
                    i += 1
                items.append({
                    "type": "listItem",
                    "content": [{
                        "type": "paragraph",
                        "content": _inline(item_text),
                    }],
                })
            blocks.append({"type": "bulletList", "content": items})
            continue
        if re.match(r"^\d+[.)]\s+", stripped):
            items = []
            while i < len(lines) and re.match(
                r"^\s*\d+[.)]\s+", lines[i]
            ):
                item_text = re.sub(
                    r"^\s*\d+[.)]\s+", "", lines[i]
                ).strip()
                items.append({
                    "type": "listItem",
                    "content": [{
                        "type": "paragraph",
                        "content": _inline(item_text),
                    }],
                })
                i += 1
            blocks.append({"type": "orderedList", "content": items})
            continue
        if stripped.startswith(">"):
            quote_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(
                    lines[i].strip().lstrip(">").strip()
                )
                i += 1
            blocks.append({
                "type": "blockquote",
                "content": [{
                    "type": "paragraph",
                    "content": _inline(" ".join(quote_lines)),
                }],
            })
            continue
        # Paragraph: accumulate until a blank line or block start
        para = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if (
                not nxt
                or re.match(r"^#{1,6}\s+", nxt)
                or re.match(r"^[-*]\s+", nxt)
                or re.match(r"^\d+[.)]\s+", nxt)
                or nxt.startswith(">")
            ):
                break
            para.append(nxt)
            i += 1
        blocks.append({
            "type": "paragraph",
            "content": _inline(" ".join(para)),
        })
    if not blocks:
        blocks = [{"type": "paragraph", "content": []}]
    return {"type": "doc", "content": blocks}
