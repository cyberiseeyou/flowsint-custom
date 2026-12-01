"""Unit tests for the fail-closed investigation-role enricher gate."""
from __future__ import annotations

from flowsint_core.core.enricher_base import Enricher


class FakeIndividual:
    """Stand-in whose class name must read as a person type."""

    def __init__(self, role=None, allowed=None):
        self.investigation_role = role
        self.enrichment_allowed = allowed


FakeIndividual.__name__ = "Individual"


class FakePhone:
    def __init__(self, allowed=None):
        self.enrichment_allowed = allowed


def test_primary_subject_passes_gate():
    assert Enricher._enrichment_blocked(
        FakeIndividual("primary_subject", True)) is False


def test_string_true_passes_gate():
    assert Enricher._enrichment_blocked(
        FakeIndividual("primary_subject", "true")) is False


def test_related_person_blocked():
    assert Enricher._enrichment_blocked(
        FakeIndividual("related_person", False)) is True


def test_unclassified_individual_blocked():
    assert Enricher._enrichment_blocked(FakeIndividual()) is True


def test_primary_role_without_permission_blocked():
    assert Enricher._enrichment_blocked(
        FakeIndividual("primary_subject", False)) is True


def test_permission_without_primary_role_blocked():
    assert Enricher._enrichment_blocked(
        FakeIndividual("witness", True)) is True


def test_non_individual_passes_by_default():
    assert Enricher._enrichment_blocked(FakePhone()) is False


def test_non_individual_explicit_false_blocked():
    assert Enricher._enrichment_blocked(FakePhone(False)) is True
    assert Enricher._enrichment_blocked(FakePhone("false")) is True


def test_dict_node_properties_shape():
    blocked = {"nodeProperties": {"full_name": "X Y",
                                  "investigation_role": "associate",
                                  "enrichment_allowed": False}}
    allowed = {"nodeProperties": {"full_name": "X Y",
                                  "investigation_role": "primary_subject",
                                  "enrichment_allowed": True}}
    assert Enricher._enrichment_blocked(blocked) is True
    assert Enricher._enrichment_blocked(allowed) is False
