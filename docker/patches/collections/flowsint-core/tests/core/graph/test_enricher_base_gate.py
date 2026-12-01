"""Unit tests for the fail-closed investigation-role enricher gate.

Authorized roles: primary_subject and family_member (relatives are
unrestricted — Mat, 2026-12-01). Associates stay restricted.
"""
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


def test_family_member_passes_gate():
    # Relatives are unrestricted (Mat, 2026-12-01).
    assert Enricher._enrichment_blocked(
        FakeIndividual("family_member", True)) is False
    assert Enricher._enrichment_blocked(
        FakeIndividual("family_member", "true")) is False


def test_family_member_without_permission_blocked():
    assert Enricher._enrichment_blocked(
        FakeIndividual("family_member", False)) is True


def test_associate_blocked_even_with_permission():
    assert Enricher._enrichment_blocked(
        FakeIndividual("associate", True)) is True
    assert Enricher._enrichment_blocked(
        FakeIndividual("associate", False)) is True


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


def test_numeric_param_default_coerced_to_str():
    # Regression (2026-12-01): ParamsModel fields are all str, so a
    # numeric schema default (max_sites=0) failed validation and
    # killed username_to_whatsmyname before scan() ran.
    from flowsint_core.core.enricher_base import build_params_model

    model = build_params_model([
        {"name": "max_sites", "type": "number", "required": False,
         "default": 0},
        {"name": "use_breach", "type": "boolean", "required": False,
         "default": False},
    ])
    validated = model(max_sites="0", use_breach="False")
    assert validated.max_sites == "0"
    assert validated.use_breach == "False"
    # Defaults alone must also validate.
    assert model().max_sites == "0"
