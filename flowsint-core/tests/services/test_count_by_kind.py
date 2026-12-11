"""Tests for _count_by_kind (post-enrichment reconciliation summary).

Regression coverage for the NameError that failed every
post-enrichment review summary: _count_by_kind was referenced by
the reconciliation summary but never defined.
"""

from flowsint_core.core.services.post_enrichment_review import _count_by_kind


def test_counts_by_kind() -> None:
    """Actions are counted under their kind values."""
    actions = [
        {"kind": "complete_partial_phone"},
        {"kind": "merge_location_node"},
        {"kind": "complete_partial_phone"},
        {"kind": "alias_cleanup"},
    ]
    assert _count_by_kind(actions) == {
        "complete_partial_phone": 2,
        "merge_location_node": 1,
        "alias_cleanup": 1,
    }


def test_empty_and_missing_kinds() -> None:
    """Empty input and kind-less entries are handled safely."""
    assert _count_by_kind([]) == {}
    assert _count_by_kind(None) == {}
    assert _count_by_kind([{}, {"kind": ""}, {"kind": None}, "junk"]) == {
        "unknown": 4
    }
