"""Tests for the shared person-name parser (suffix handling)."""
from flowsint_types import Individual
from flowsint_types.name_normalization import (
    normalize_person_name_fields,
    parse_person_name,
)


def _parts(kwargs):
    got = parse_person_name(**kwargs)
    return (
        got["first_name"], got["middle_name"], got["last_name"],
        got["suffix"], got["full_name"],
    )


def test_suffix_never_surname():
    assert _parts({"full_name": "Malcolm L Conder JR"}) == (
        "Malcolm", "L", "Conder", "Jr", "Malcolm L Conder Jr",
    )


def test_duplicated_suffix_collapses():
    assert _parts({"full_name": "Malcolm L Conder Jr Jr"}) == (
        "Malcolm", "L", "Conder", "Jr", "Malcolm L Conder Jr",
    )


def test_bare_suffix_surname_field_repairs():
    assert _parts({
        "full_name": "Malcolm L Conder Jr Jr",
        "first_name": "Malcolm",
        "middle_name": "L Conder",
        "last_name": "Jr",
    }) == ("Malcolm", "L", "Conder", "Jr", "Malcolm L Conder Jr")


def test_court_caption_form():
    assert _parts({"full_name": "Malcolm L, Jr. Conder"}) == (
        "Malcolm", "L", "Conder", "Jr", "Malcolm L Conder Jr",
    )


def test_inverted_with_suffix():
    assert _parts({"full_name": "Conder, Malcolm L, Jr"}) == (
        "Malcolm", "L", "Conder", "Jr", "Malcolm L Conder Jr",
    )


def test_glued_initial_surname_form_stays_inverted():
    assert _parts({"full_name": "L JOHNSON, FARRAH"}) == (
        "Farrah", "L", "Johnson", "", "Farrah L Johnson",
    )


def test_normalize_repairs_stored_defect():
    repaired, repairs = normalize_person_name_fields({
        "full_name": "Malcolm L Conder Jr Jr",
        "first_name": "Malcolm",
        "middle_name": "L Conder",
        "last_name": "Jr",
    })
    assert repairs
    assert repaired["full_name"] == "Malcolm L Conder Jr"
    assert repaired["last_name"] == "Conder"
    assert repaired["middle_name"] == "L"
    assert repaired["name_suffix"] == "Jr"


def test_individual_from_string_caption():
    ind = Individual.from_string("Malcolm L, Jr. Conder")
    assert ind.full_name == "Malcolm L Conder Jr"
    assert ind.last_name == "Conder"
    assert ind.name_suffix == "Jr"


def test_individual_keeps_provided_full_name_for_dedupe():
    ind = Individual(
        full_name="Racheal Kimberling", first_name="Racheal",
        middle_name="N", last_name="Kimberling",
    )
    assert ind.full_name == "Racheal Kimberling"
    assert ind.nodeLabel == "Racheal Kimberling"
