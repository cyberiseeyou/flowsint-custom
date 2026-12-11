"""Tests for document rendering + Markdown->Tiptap conversion."""
from flowsint_core.core.services.document_render import (
    render_document_markdown,
)
from flowsint_core.core.services.markdown_tiptap import markdown_to_tiptap


def test_verification_document_renders_readable():
    md = render_document_markdown("AnyWho record: Mathew Conder", {
        "identity_verification": {
            "verified": True, "tier": "weak", "score": 0.54,
            "anchors_matched": ["city"],
            "reasons": ["name agreement"],
        },
        "match_score": 0.54,
    })
    assert md.startswith("# AnyWho record: Mathew Conder")
    assert "## Identity verification" in md
    assert "**Verified:** yes" in md
    assert "city" in md
    assert "{" not in md


def test_leads_document_renders_candidates():
    md = render_document_markdown("TPS candidate leads: X", {
        "leads": [{"name": "Jane Doe", "age": 40, "score": 0.3}],
        "note": "leads only",
    })
    assert "## Candidate leads" in md
    assert "### Jane Doe" in md
    assert "> leads only" in md


def test_markdown_string_passthrough():
    md = render_document_markdown("Dossier: X", "# Dossier: X\n\nbody")
    assert "body" in md


def test_markdown_to_tiptap_structure():
    doc = markdown_to_tiptap(
        "# Title\n\n## Section\n- one **bold**\n- two\n\n"
        "1. first\n2. second\n\n> quoted\n\npara [link](https://x.test)\n"
    )
    types = [b["type"] for b in doc["content"]]
    assert types == [
        "heading", "heading", "bulletList", "orderedList",
        "blockquote", "paragraph",
    ]
    bullet = doc["content"][2]["content"][0]["content"][0]["content"]
    assert any(
        n.get("marks") == [{"type": "bold"}] for n in bullet
    )
