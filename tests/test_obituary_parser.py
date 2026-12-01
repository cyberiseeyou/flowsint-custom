"""Unit tests for the obituary survivor parser (T144).

Run: python3 -m unittest tests.test_obituary_parser -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scrapers"))

import obituary_parser as op  # noqa: E402

MAT_EXAMPLE = (
    "James Doe, age 81, of Terre Haute, Indiana, passed away on "
    "March 3, 2024. He is survived by his son Jon Doe, daughter "
    "Jane Smith, and 2 grandsons, Timmy Doe and Eric Smith. "
    "He was preceded in death by his wife, Mary Doe."
)


class ObituaryParserTests(unittest.TestCase):
    def test_mat_example_survivors(self) -> None:
        parsed = op.parse_obituary(MAT_EXAMPLE, use_llm_fallback=False)
        self.assertEqual(parsed["deceased"]["name"], "James Doe")
        self.assertEqual(parsed["deceased"]["death_date"], "2024-03-03")
        self.assertEqual(parsed["deceased"]["age"], 81)
        by_name = {p["name"]: p for p in parsed["survivors"]}
        self.assertEqual(by_name["Jon Doe"]["relationship_to_deceased"], "son")
        self.assertEqual(by_name["Jane Smith"]["relationship_to_deceased"], "daughter")
        # Married-name maiden inference: Jane Smith née Doe.
        self.assertEqual(by_name["Jane Smith"]["maiden_name"], "Doe")
        self.assertEqual(by_name["Jane Smith"]["maiden_basis"], "inferred")
        self.assertEqual(by_name["Timmy Doe"]["relationship_to_deceased"], "grandchild")
        self.assertEqual(by_name["Eric Smith"]["relationship_to_deceased"], "grandchild")
        # Predeceased spouse captured separately.
        pre = {p["name"]: p for p in parsed["predeceased"]}
        self.assertIn("Mary Doe", pre)
        self.assertEqual(pre["Mary Doe"]["relationship_to_deceased"], "spouse")

    def test_mat_example_grandchild_parents(self) -> None:
        parsed = op.parse_obituary(MAT_EXAMPLE, use_llm_fallback=False)
        links = {(l["from"], l["to"]) for l in parsed["inferred_links"]}
        self.assertIn(("Timmy Doe", "Jon Doe"), links)
        self.assertIn(("Eric Smith", "Jane Smith"), links)
        for link in parsed["inferred_links"]:
            self.assertEqual(link["basis"], "inferred")
            self.assertTrue(link["cited_text"])

    def test_mat_example_poi_relationships(self) -> None:
        parsed = op.parse_obituary(MAT_EXAMPLE, use_llm_fallback=False)
        related = {p["name"]: p for p in op.relate_to_poi(parsed, "Jon Doe")}
        self.assertEqual(related["Jane Smith"]["relationship_to_poi"], "sibling")
        self.assertEqual(related["Timmy Doe"]["relationship_to_poi"], "child")
        self.assertEqual(related["Eric Smith"]["relationship_to_poi"], "nephew_niece")

    def test_locations_and_spouse(self) -> None:
        text = (
            "Robert A. Miller, 74, passed away January 9, 2025. "
            "He is survived by his wife, Carol Miller of Brazil, Indiana; "
            "son David Miller of Indianapolis, Indiana; and sister "
            "Susan Clark of Terre Haute, Indiana."
        )
        parsed = op.parse_obituary(text, use_llm_fallback=False)
        by_name = {p["name"]: p for p in parsed["survivors"]}
        self.assertEqual(by_name["Carol Miller"]["relationship_to_deceased"], "spouse")
        self.assertEqual(by_name["Carol Miller"]["city"], "Brazil")
        self.assertEqual(by_name["Carol Miller"]["state"], "IN")
        self.assertEqual(by_name["David Miller"]["city"], "Indianapolis")
        self.assertEqual(by_name["Susan Clark"]["relationship_to_deceased"], "sibling")
        self.assertEqual(by_name["Susan Clark"]["maiden_name"], "Miller")

    def test_unnamed_grandchildren_counted_not_invented(self) -> None:
        text = (
            "Helen Brooks died June 1, 2023. She is survived by her "
            "daughter, Amy Brooks, and 3 grandchildren."
        )
        parsed = op.parse_obituary(text, use_llm_fallback=False)
        self.assertEqual(parsed["counts"]["grandchildren_unnamed"], 3)
        names = [p["name"] for p in parsed["survivors"]]
        self.assertEqual(names, ["Amy Brooks"])

    def test_no_survivor_section_yields_empty(self) -> None:
        parsed = op.parse_obituary(
            "John Smith passed away. Funeral services will be held Friday.",
            use_llm_fallback=False,
        )
        self.assertEqual(parsed["survivors"], [])

    def test_every_person_carries_citation(self) -> None:
        parsed = op.parse_obituary(MAT_EXAMPLE, use_llm_fallback=False)
        for person in parsed["survivors"] + parsed["predeceased"]:
            self.assertTrue(person["cited_text"], person)


if __name__ == "__main__":
    unittest.main()
