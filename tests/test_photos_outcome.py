"""Tests for photo-enrichment completeness + Image node emission.

Covers the prerequisite analysis (Gravatar needs an email, social
photos need linked accounts, memorial photos need obituary/grave
records for older subjects), the incomplete-outcome decisions, and
the enricher end-to-end with a fake graph + mocked host collector:
incomplete runs set ``_job_outcome`` instead of silently
succeeding, and found photos become Image nodes (no Photo
Collection Document).

Run: python -m pytest tests/test_photos_outcome.py -q
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from typing import Any, Dict, List, Optional

import enricher_harness as harness

HANDLES = harness.install_stubs()
T = HANDLES["types"]

PHOTOS_PATH = "enrichers/individual/individual_to_photos.py"


def make_individual(**overrides: Any) -> Any:
    """Build an authorized Individual stub for Jane Doe."""
    kwargs: Dict[str, Any] = {
        "full_name": "Jane Doe",
        "first_name": "Jane",
        "last_name": "Doe",
        "birth_date": "1990-05-01",
        "age": 35,
        "investigation_role": "primary_subject",
        "enrichment_allowed": True,
    }
    kwargs.update(overrides)
    return T["Individual"](**kwargs)


def anchor_node(**props: Any) -> Dict[str, Any]:
    """Normalized anchor node dict for Jane Doe."""
    base: Dict[str, Any] = {
        "full_name": "Jane Doe",
        "birth_date": "1990-05-01",
        "age": 35,
    }
    base.update(props)
    return {"id": "n-anchor", "type": "individual", "props": base}


def node(nid: str, ntype: str, props: Dict[str, Any]) -> Dict[str, Any]:
    """Normalized graph node dict."""
    return {"id": nid, "type": ntype, "props": props}


def edge(source: str, target: str, label: str) -> Dict[str, Any]:
    """Normalized graph edge dict."""
    return {"source": source, "target": target, "label": label, "properties": {}}


class FakeGraphService:
    """Graph service returning a fixed normalized graph."""

    def __init__(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> None:
        self._nodes = nodes
        self._edges = edges

    def get_sketch_graph(self) -> Any:
        return types.SimpleNamespace(nodes=self._nodes, edges=self._edges)


class CollectorMock:
    """Host photo-collector stand-in recording its payloads."""

    def __init__(
        self,
        status: int = 200,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.status = status
        self.result = result or {"photos": [], "duplicates": [], "failures": []}
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self, path: str, payload: Dict[str, Any], timeout: int = 300
    ) -> Any:
        self.calls.append({"path": path, "payload": payload})
        return self.status, self.result


def run_photos(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    mock: CollectorMock,
    individual: Optional[Any] = None,
) -> Any:
    """Execute the photos enricher against fakes; return instance."""
    cls = harness.load_enricher(PHOTOS_PATH)
    module = sys.modules["test_enricher_individual_to_photos"]
    original = module.host_api_post
    module.host_api_post = mock
    try:
        enricher = cls()
        enricher._graph_service = FakeGraphService(nodes, edges)
        results = asyncio.run(
            enricher.execute([individual or make_individual()])
        )
        enricher._results = results
        return enricher
    finally:
        module.host_api_post = original


def image_nodes(enricher: Any) -> List[Any]:
    """Created Image nodes from an enricher run."""
    return [n for n in enricher.created_nodes if type(n).__name__ == "Image"]


def document_nodes(enricher: Any) -> List[Any]:
    """Created Document nodes from an enricher run."""
    return [n for n in enricher.created_nodes if type(n).__name__ == "Document"]


class PrerequisiteAnalysisTests(unittest.TestCase):
    """analyze_photo_prerequisites / decide_photo_outcome units."""

    def setUp(self) -> None:
        harness.load_enricher(PHOTOS_PATH)
        self.module = sys.modules["test_enricher_individual_to_photos"]

    def test_no_emails_no_usernames_all_unchecked(self) -> None:
        anchor = anchor_node()
        analysis = self.module.analyze_photo_prerequisites(
            anchor, [anchor], [], [], make_individual()
        )
        self.assertFalse(analysis["has_emails"])
        self.assertFalse(analysis["has_usernames"])
        unchecked = {e["source"] for e in analysis["sources_unchecked"]}
        self.assertEqual(unchecked, {"gravatar", "social_profiles"})
        self.assertEqual(analysis["sources_not_applicable"], ["memorial"])
        self.assertEqual(
            analysis["suggested_prerequisites"],
            [
                "individual_to_tps",
                "individual_to_thatsthem",
                "individual_to_email_permutations",
                "individual_to_idcrawl",
            ],
        )

    def test_email_neighbor_makes_gravatar_checkable(self) -> None:
        anchor = anchor_node()
        email = node("n-email", "email", {"email": "jane@example.com"})
        edges = [edge("n-anchor", "n-email", "HAS_EMAIL")]
        analysis = self.module.analyze_photo_prerequisites(
            anchor, [anchor, email], edges, [], make_individual()
        )
        self.assertTrue(analysis["has_emails"])
        self.assertIn("gravatar", analysis["sources_checked"])
        self.assertNotIn(
            "individual_to_tps", analysis["suggested_prerequisites"]
        )

    def test_anchor_emails_prop_makes_gravatar_checkable(self) -> None:
        anchor = anchor_node(emails="jane@example.com, jdoe@mail.test")
        analysis = self.module.analyze_photo_prerequisites(
            anchor, [anchor], [], [], make_individual()
        )
        self.assertEqual(
            analysis["emails"], ["jane@example.com", "jdoe@mail.test"]
        )
        self.assertIn("gravatar", analysis["sources_checked"])

    def test_older_subject_memorial_unchecked(self) -> None:
        anchor = anchor_node(birth_date="1960-03-02", age=65)
        email = node("n-email", "email", {"email": "jane@example.com"})
        username = node("n-user", "username", {"value": "janedoe"})
        edges = [
            edge("n-anchor", "n-email", "HAS_EMAIL"),
            edge("n-anchor", "n-user", "HAS_USERNAME"),
        ]
        analysis = self.module.analyze_photo_prerequisites(
            anchor, [anchor, email, username], edges, [],
            make_individual(birth_date="1960-03-02", age=65),
        )
        self.assertTrue(analysis["memorial_applicable"])
        unchecked = {e["source"] for e in analysis["sources_unchecked"]}
        self.assertEqual(unchecked, {"memorial"})
        self.assertEqual(
            analysis["suggested_prerequisites"],
            ["individual_to_findagrave", "individual_to_legacy"],
        )

    def test_memorial_document_marks_memorial_checked(self) -> None:
        anchor = anchor_node(birth_date="1960-03-02", age=65)
        doc = node("n-doc", "document", {
            "title": "Find a Grave: Jane Doe", "source": "findagrave",
        })
        edges = [edge("n-anchor", "n-doc", "HAS_RECORD")]
        analysis = self.module.analyze_photo_prerequisites(
            anchor, [anchor, doc], edges, [],
            make_individual(birth_date="1960-03-02", age=65),
        )
        self.assertIn("memorial", analysis["sources_checked"])
        self.assertTrue(analysis["has_memorial_or_photo"])

    def test_decide_outcome_matrix(self) -> None:
        decide = self.module.decide_photo_outcome
        unchecked = {
            "sources_checked": ["graph_photos"],
            "sources_unchecked": [
                {"source": "gravatar", "reason": "no email addresses known yet"}
            ],
            "suggested_prerequisites": ["individual_to_tps"],
        }
        checked = {
            "sources_checked": ["graph_photos", "gravatar", "social_profiles"],
            "sources_unchecked": [],
            "suggested_prerequisites": [],
        }
        # Photos found -> complete regardless of unchecked sources.
        self.assertIsNone(decide(unchecked, photos_found=2))
        # Nothing found + unchecked sources -> incomplete.
        outcome = decide(unchecked, photos_found=0)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(outcome["suggested_prerequisites"], ["individual_to_tps"])
        self.assertIn("gravatar", outcome["reason"])
        # Nothing found + everything checked -> complete.
        self.assertIsNone(decide(checked, photos_found=0))
        # Collector failure -> incomplete even when sources checkable.
        outcome = decide(checked, photos_found=0, collector_error="boom")
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn("photo collector unavailable", outcome["reason"])


class PhotosEnricherOutcomeTests(unittest.TestCase):
    """End-to-end enricher behavior with fake graph + collector."""

    def test_no_candidates_no_prerequisites_incomplete(self) -> None:
        mock = CollectorMock()
        enr = run_photos([anchor_node()], [], mock)
        self.assertEqual(mock.calls, [], "collector must not run without candidates")
        outcome = enr._job_outcome
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(
            outcome["suggested_prerequisites"],
            [
                "individual_to_tps",
                "individual_to_thatsthem",
                "individual_to_email_permutations",
                "individual_to_idcrawl",
            ],
        )
        self.assertEqual(outcome["subjects"][0]["subject"], "Jane Doe")
        self.assertEqual(image_nodes(enr), [])
        self.assertEqual(document_nodes(enr), [])

    def test_gravatar_derived_from_anchor_emails_prop(self) -> None:
        anchor = anchor_node(emails="jane@example.com")
        mock = CollectorMock(result={
            "photos": [], "duplicates": [],
            "failures": [{"url": "x", "error": "download failed"}],
        })
        enr = run_photos([anchor], [], mock)
        self.assertEqual(len(mock.calls), 1)
        candidates = mock.calls[0]["payload"]["candidates"]
        gravatar = [c for c in candidates if c["source"] == "gravatar-derived"]
        self.assertEqual(len(gravatar), 1)
        self.assertIn("gravatar.com/avatar/", gravatar[0]["url"])
        # Social sources still unchecked -> incomplete, idcrawl suggested.
        outcome = enr._job_outcome
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(
            outcome["suggested_prerequisites"], ["individual_to_idcrawl"]
        )
        self.assertIn(
            "gravatar", outcome["subjects"][0]["sources_checked"]
        )

    def test_all_sources_checked_no_photo_completes(self) -> None:
        anchor = anchor_node()
        email = node("n-email", "email", {"email": "jane@example.com"})
        username = node("n-user", "username", {"value": "janedoe"})
        edges = [
            edge("n-anchor", "n-email", "HAS_EMAIL"),
            edge("n-anchor", "n-user", "HAS_USERNAME"),
        ]
        mock = CollectorMock(result={
            "photos": [], "duplicates": [],
            "failures": [{"url": "x", "error": "download failed"}],
        })
        enr = run_photos([anchor, email, username], edges, mock)
        self.assertIsNone(enr._job_outcome)
        self.assertEqual(image_nodes(enr), [])

    def test_photos_found_emits_image_nodes(self) -> None:
        anchor = anchor_node()
        email = node("n-email", "email", {"email": "jane@example.com"})
        edges = [edge("n-anchor", "n-email", "HAS_EMAIL")]
        mock = CollectorMock(result={
            "photos": [
                {
                    "url": "https://www.gravatar.com/avatar/abc?s=512&d=404",
                    "source": "gravatar-derived", "node": "jane@example.com",
                    "phash": "a1b2c3d4e5f6", "sha256": "00" * 8,
                    "width": 512, "height": 512, "bytes": 20480,
                    "format": "jpeg", "exif": {"Make": "Canon"},
                    "file": "/data/photos/jane-doe/a1b2c3d4e5f6.jpg",
                },
                {
                    "url": "https://github.com/janedoe.png",
                    "source": "zehef-github", "node": "Jane Doe",
                    "phash": "0f0f0f0f0f0f", "sha256": "11" * 8,
                    "width": 460, "height": 460, "bytes": 10240,
                    "format": "png", "exif": {},
                    "file": "/data/photos/jane-doe/0f0f0f0f0f0f.png",
                },
            ],
            "duplicates": [
                {
                    "url": "https://mirror.example.com/abc.jpg",
                    "source": "subject", "phash": "a1b2c3d4e5f7",
                    "duplicate_of": "a1b2c3d4e5f6",
                },
            ],
            "failures": [],
        })
        enr = run_photos([anchor, email], edges, mock)

        self.assertIsNone(enr._job_outcome)
        images = image_nodes(enr)
        self.assertEqual(len(images), 2)
        first = images[0]
        self.assertEqual(first.url, "https://www.gravatar.com/avatar/abc?s=512&d=404")
        self.assertEqual(first.phash, "a1b2c3d4e5f6")
        self.assertEqual(first.local_path, "/data/photos/jane-doe/a1b2c3d4e5f6.jpg")
        self.assertEqual(first.file_size, 20480)
        self.assertEqual(first.duplicate_count, 1)
        self.assertEqual(
            json.loads(first.duplicate_urls),
            ["https://mirror.example.com/abc.jpg"],
        )
        self.assertEqual(json.loads(first.exif), {"Make": "Canon"})
        self.assertEqual(first.source, "gravatar-derived")
        self.assertEqual(first.nodeImage, first.url)
        self.assertTrue(first.collected_at)

        has_image = [
            r for r in enr.created_relationships if r["label"] == "HAS_IMAGE"
        ]
        self.assertEqual(len(has_image), 2)
        self.assertEqual(document_nodes(enr), [], "no Photo Collection Document")

        subject = enr._results[0]
        self.assertEqual(subject.photo_url, first.url)
        self.assertEqual(subject.nodeImage, first.url)
        self.assertEqual(subject.photo_count, 2)

    def test_collector_failure_incomplete(self) -> None:
        anchor = anchor_node()
        email = node("n-email", "email", {"email": "jane@example.com"})
        edges = [edge("n-anchor", "n-email", "HAS_EMAIL")]
        mock = CollectorMock(status=500, result={"error": "host exploded"})
        enr = run_photos([anchor, email], edges, mock)
        outcome = enr._job_outcome
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn(
            "photo collector unavailable", outcome["subjects"][0]["reason"]
        )
        self.assertEqual(image_nodes(enr), [])

    def test_anchor_missing_incomplete(self) -> None:
        mock = CollectorMock()
        enr = run_photos([], [], mock)
        outcome = enr._job_outcome
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome["status"], "incomplete")
        unchecked = {
            e["source"] for e in outcome["subjects"][0]["sources_unchecked"]
        }
        self.assertIn("graph_photos", unchecked)
        self.assertIn("gravatar", unchecked)


if __name__ == "__main__":
    unittest.main(verbosity=2)
