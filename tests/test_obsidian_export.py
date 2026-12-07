"""Flowsint → Obsidian export tests (T76).

Covers the pure rendering core (filename sanitization/collision,
vault-format frontmatter with per-field provenance, wikilinked
relationships with Admiralty grades, index note), the re-export
preservation contract (hand-written content outside the flowsint
markers and user-added frontmatter keys survive), zip/directory
writers, exports-root traversal rejection, and launch permission
gating (zip needs read, path needs update).

Run: python -m pytest tests/test_obsidian_export.py -q
"""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import types
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)


def _load_module(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _package(name: str) -> types.ModuleType:
    pkg = types.ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = pkg
    return pkg


class _NotFoundError(Exception):
    pass


class _PermissionDeniedError(Exception):
    pass


class _ValidationError(Exception):
    pass


class _BaseService:
    def __init__(self, db: Any, **_kwargs: Any) -> None:
        self._db = db

    def _check_permission(self, user_id, investigation_id, actions) -> None:
        roles = _InvestigationRepository.roles.get(user_id)
        if roles is None:
            raise _PermissionDeniedError("no role")
        if "update" in actions and not set(roles) & {"owner", "editor"}:
            raise _PermissionDeniedError("read-only")


class _InvestigationRepository:
    roles: Dict[Any, Any] = {}

    def __init__(self, db: Any) -> None:
        self._db = db

    def get_by_id(self, investigation_id: Any) -> Any:
        return SimpleNamespace(id=investigation_id, name="Labaume")


class _SketchRepository:
    def __init__(self, db: Any) -> None:
        self._db = db

    def get_by_id(self, sketch_id: Any) -> Any:
        return SimpleNamespace(
            id=sketch_id, title="Britney Dash",
            investigation_id="inv-1",
        )


class _EmptyRepo:
    def __init__(self, db: Any) -> None:
        self._db = db

    def get_by_sketch(self, *args: Any, **kwargs: Any) -> List[Any]:
        return []

    def get_by_relationship_uuids(self, uuids: Any) -> List[Any]:
        return []


def _install_stubs() -> types.ModuleType:
    _package("flowsint_core")
    _package("flowsint_core.core")
    _package("flowsint_core.core.services")
    repos_pkg = _package("flowsint_core.core.repositories")

    enums = types.ModuleType("flowsint_core.core.enums")

    class _Status:
        PROPOSED = "proposed"

    enums.MergeCandidateStatus = _Status  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.enums"] = enums

    repos_pkg.InvestigationRepository = _InvestigationRepository  # type: ignore[attr-defined]
    repos_pkg.SketchRepository = _SketchRepository  # type: ignore[attr-defined]
    repos_pkg.ObservationRepository = _EmptyRepo  # type: ignore[attr-defined]
    repos_pkg.RelationshipClassificationRepository = _EmptyRepo  # type: ignore[attr-defined]
    repos_pkg.MergeCandidateRepository = _EmptyRepo  # type: ignore[attr-defined]

    base = types.ModuleType("flowsint_core.core.services.base")
    base.BaseService = _BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = _NotFoundError  # type: ignore[attr-defined]
    exceptions.PermissionDeniedError = _PermissionDeniedError  # type: ignore[attr-defined]
    exceptions.ValidationError = _ValidationError  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    celery_mod = types.ModuleType("flowsint_core.core.celery")
    sent: List[Any] = []

    class _FakeCelery:
        @staticmethod
        def send_task(name: str, args: Any = None) -> Any:
            sent.append((name, args))
            return SimpleNamespace(id="task-123")

    celery_mod.celery = _FakeCelery()  # type: ignore[attr-defined]
    celery_mod.sent = sent  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.celery"] = celery_mod

    return _load_module(
        "flowsint_core.core.services.obsidian_export_service",
        CORE / "services" / "obsidian_export_service.py",
    )


export = _install_stubs()


def _node(nid: str, ntype: str, uuid: str, **props: Any) -> Dict[str, Any]:
    return {
        "id": nid,
        "uuid": uuid,
        "nodeType": ntype,
        "nodeLabel": props.get("full_name") or props.get("title") or "",
        "nodeProperties": props,
    }


def _graph():
    nodes = [
        _node("n1", "individual", "aaaa1111-0000-0000-0000-000000000001",
              full_name="Britney Marie Labaume", birth_date="2001-12",
              investigation_role="primary_subject",
              source="truepeoplesearch", collected_at="2026-12-01T10:00:00Z",
              photo_url="https://example.test/britney.jpg"),
        _node("n2", "individual", "bbbb2222-0000-0000-0000-000000000002",
              full_name="Britney Marie Labaume",
              investigation_role="family_member",
              source="anywho", collected_at="2026-12-01T11:00:00Z"),
        _node("n3", "phone", "cccc3333-0000-0000-0000-000000000003",
              number="+18126914605", carrier="Verizon",
              source="truepeoplesearch", collected_at="2026-12-01T10:00:00Z"),
        _node("n4", "location", "dddd4444-0000-0000-0000-000000000004",
              address="403 W Logan St", city="Brazil", state="IN", zip="47834",
              latitude=39.52, longitude=-87.12,
              source="truepeoplesearch", collected_at="2026-12-01T10:00:00Z"),
        _node("n5", "image", "eeee5555-0000-0000-0000-000000000005",
              title="Photo of Britney Marie Labaume",
              url="https://example.test/britney.jpg",
              source="findagrave", collected_at="2026-12-01T12:00:00Z"),
        _node("n6", "courtcase", "ffff6666-0000-0000-0000-000000000006",
              case_number="11D01-2401-CC-000001", court="Clay Superior Court",
              source="mycase", collected_at="2026-12-01T13:00:00Z"),
    ]
    edges = [
        {"id": "e1", "uuid": "edge-uuid-1", "source": "n1", "target": "n3",
         "label": "HAS_PHONE",
         "properties": {"valid_from": "2021-04-01", "is_current": True}},
        {"id": "e2", "uuid": "edge-uuid-2", "source": "n1", "target": "n4",
         "label": "LIVES_AT",
         "properties": {"valid_from": "2019-01-01", "last_reported": "2026-02-01"}},
        {"id": "e3", "uuid": "edge-uuid-3", "source": "n1", "target": "n5",
         "label": "HAS_IMAGE", "properties": {}},
        {"id": "e4", "uuid": "edge-uuid-4", "source": "n6", "target": "n1",
         "label": "PARTY", "properties": {}},
    ]
    observations = {
        "aaaa1111-0000-0000-0000-000000000001": [
            {"property_name": "birth_date", "value_text": "2001-12",
             "value_json": None, "source": "truepeoplesearch",
             "classification": "observed",
             "collected_at": "2026-12-01T10:00:00Z",
             "source_reported_at": None},
            {"property_name": "birth_date", "value_text": "2001-12-05",
             "value_json": None, "source": "anywho",
             "classification": "observed",
             "collected_at": "2026-12-02T09:00:00Z",
             "source_reported_at": "2026-11-30"},
        ],
    }
    classifications = {
        "edge-uuid-2": {
            "classification": "residence", "verification_status": "verified",
            "confidence_source": "B", "confidence_credibility": 2,
        },
    }
    subjects = [
        {"node_uuid": "aaaa1111-0000-0000-0000-000000000001",
         "node_label": "Britney Marie Labaume", "role": "primary_subject"},
        {"node_uuid": "bbbb2222-0000-0000-0000-000000000002",
         "node_label": "Britney Marie Labaume", "role": "family_member"},
    ]
    return nodes, edges, observations, classifications, subjects


def _build():
    nodes, edges, observations, classifications, subjects = _graph()
    return export.build_export_files(
        nodes=nodes, edges=edges,
        observations_by_uuid=observations,
        classifications=classifications,
        subjects=subjects,
        sketch_name="Britney Dash",
        investigation_name="Labaume",
        exported_at="2026-12-02T15:00:00+00:00",
        pending_merge_candidates=1,
        contradictions=2,
    )


class FilenameTests(unittest.TestCase):
    def test_sanitize(self) -> None:
        self.assertEqual(
            export.sanitize_filename_component('A/B: C*D?"<>|'),
            "A B C D",
        )
        self.assertEqual(
            export.sanitize_filename_component("403 W Logan St, Brazil, IN"),
            "403 W Logan St, Brazil, IN",
        )

    def test_phone_format(self) -> None:
        self.assertEqual(export.format_phone_label("+18126914605"), "(812) 691-4605")
        self.assertEqual(export.format_phone_label("+442071234567"), "+442071234567")

    def test_socialaccount_and_website_labels(self) -> None:
        social = {
            "id": "s1", "uuid": "u1", "nodeType": "socialaccount",
            "nodeLabel": "cyberiseeyou@7cups.com",
            "nodeProperties": {
                "username": {"nodeLabel": "cyberiseeyou",
                             "value": "cyberiseeyou", "platform": None},
                "platform": "7cups.com",
                "profile_url": "https://www.7cups.com/@cyberiseeyou",
            },
        }
        paths, collisions = export.assign_note_paths([social])
        self.assertEqual(collisions, 0)
        self.assertEqual(
            paths["s1"],
            "02-Entities/SocialMedia/SOCIAL - cyberiseeyou@7cups.com.md",
        )
        site = _node("w1", "website", "u2", url="https://en.gravatar.com/")
        self.assertEqual(export.node_label(site), "en.gravatar.com")
        self.assertEqual(
            export._value_text({"nodeLabel": "cyberiseeyou", "value": "cyberiseeyou"}),
            "cyberiseeyou",
        )

    def test_collision_suffix_and_wikilinks(self) -> None:
        nodes, *_ = _graph()
        paths, collisions = export.assign_note_paths(nodes)
        self.assertEqual(collisions, 2)
        self.assertEqual(
            paths["n1"],
            "02-Entities/Persons/PERSON - Britney Marie Labaume (aaaa1111).md",
        )
        self.assertEqual(
            paths["n3"], "02-Entities/Phones/PHONE - (812) 691-4605.md"
        )
        self.assertEqual(
            export.wikilink(paths["n4"]),
            "[[ADDR - 403 W Logan St, Brazil, IN, 47834]]",
        )


class NoteRenderingTests(unittest.TestCase):
    def test_person_note_frontmatter_and_body(self) -> None:
        files, summary = _build()
        path = "02-Entities/Persons/PERSON - Britney Marie Labaume (aaaa1111).md"
        frontmatter, body = files[path]
        self.assertEqual(frontmatter["entity_type"], "person")
        self.assertEqual(frontmatter["uid"], "aaaa1111-0000-0000-0000-000000000001")
        self.assertEqual(frontmatter["role"], "primary subject")
        self.assertEqual(frontmatter["dob"], "2001-12")
        self.assertIn("source/truepeoplesearch", frontmatter["sources"])
        self.assertIn("source/anywho", frontmatter["sources"])
        self.assertEqual(
            frontmatter["provenance"]["birth_date"],
            ["source/anywho", "source/truepeoplesearch"],
        )
        self.assertEqual(frontmatter["validation"]["confidence"], "medium")
        self.assertIn("[[PHONE - (812) 691-4605]]", frontmatter["phone_numbers"])
        # Latest observation wins in the facts table.
        self.assertIn("| birth_date | 2001-12-05 |", body)
        # Relationships carry periods + Admiralty grade.
        self.assertIn("Admiralty B2", body)
        self.assertIn("2019-01-01–2026-02-01", body)
        self.assertIn("[[ADDR - 403 W Logan St, Brazil, IN, 47834]]", body)
        self.assertIn("![Britney Marie Labaume](https://example.test/britney.jpg)", body)
        self.assertIn("## Observations", body)
        self.assertEqual(summary["notes_written"], 7)
        self.assertEqual(summary["collisions"], 2)

    def test_location_and_court_notes(self) -> None:
        files, _ = _build()
        loc_fm, _ = files["02-Entities/Addresses/ADDR - 403 W Logan St, Brazil, IN, 47834.md"]
        self.assertEqual(loc_fm["entity_type"], "address")
        self.assertEqual(loc_fm["zip_code"], "47834")
        self.assertEqual(loc_fm["coordinates"], "39.52, -87.12")
        court_fm, _ = files["02-Entities/CourtRecords/COURT - 11D01-2401-CC-000001.md"]
        self.assertEqual(court_fm["case_number"], "11D01-2401-CC-000001")

    def test_index_note(self) -> None:
        files, summary = _build()
        index_path = summary["index_path"]
        self.assertTrue(index_path.startswith("01-Investigations/EXPORT - Britney Dash"))
        _, body = files[index_path]
        self.assertIn("[[PERSON - Britney Marie Labaume (aaaa1111)]]", body)
        self.assertIn("| individual | 2 |", body)
        self.assertIn("Pending merge candidates: 1", body)
        self.assertIn("Contradictions needing review: 2", body)


class PreservationTests(unittest.TestCase):
    def test_frontmatter_merge_preserves_user_keys(self) -> None:
        existing = (
            "---\nname: Old Name\nmy_custom_key: keep me\n"
            "validation:\n  confidence: 'high'\n---\n\nbody\n"
        )
        merged = export.merge_frontmatter(
            existing, {"name": "New Name", "entity_type": "person"}
        )
        self.assertIn("name: New Name", merged)
        self.assertIn("my_custom_key: keep me", merged)
        self.assertIn("entity_type: person", merged)
        self.assertIn("confidence: 'high'", merged)

    def test_marker_preservation(self) -> None:
        existing = (
            "---\nname: X\n---\n\nMy hand-written intro.\n\n"
            f"{export.BEGIN_MARKER}\nold generated\n{export.END_MARKER}\n\n"
            "## My notes\n\nDo not lose this.\n"
        )
        body = export.apply_generated_body(existing, "fresh generated")
        self.assertIn("My hand-written intro.", body)
        self.assertIn("fresh generated", body)
        self.assertNotIn("old generated", body)
        self.assertIn("Do not lose this.", body)

    def test_no_marker_note_keeps_body(self) -> None:
        existing = "---\nname: X\n---\n\nOriginal vault note body.\n"
        body = export.apply_generated_body(existing, "generated block")
        self.assertIn("generated block", body)
        self.assertIn("Original vault note body.", body)

    def test_directory_reexport_preserves_hand_edits(self) -> None:
        import tempfile

        files, _ = _build()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "vault"
            export.write_export_directory(files, target)
            note = target / "02-Entities/Persons/PERSON - Britney Marie Labaume (aaaa1111).md"
            text = note.read_text(encoding="utf-8")
            edited = text.replace(
                export.END_MARKER,
                export.END_MARKER
                + "\n\n## Investigator notes\n\n- Check voter records.",
            ).replace("status: active", "status: active\ninvestigator_flag: priority")
            note.write_text(edited, encoding="utf-8")
            result = export.write_export_directory(files, target)
            self.assertEqual(result["preserved"], len(files))
            after = note.read_text(encoding="utf-8")
            self.assertIn("Check voter records.", after)
            self.assertIn("investigator_flag: priority", after)

    def test_zip_contents(self) -> None:
        files, _ = _build()
        payload = export.build_export_zip(files)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            self.assertIn(
                "02-Entities/Phones/PHONE - (812) 691-4605.md", names
            )
            phone = archive.read(
                "02-Entities/Phones/PHONE - (812) 691-4605.md"
            ).decode()
            self.assertIn("entity_type: phone", phone)
            self.assertIn(export.BEGIN_MARKER, phone)


class TargetDirTests(unittest.TestCase):
    def test_traversal_rejected(self) -> None:
        with mock.patch.dict(os.environ, {"OBSIDIAN_EXPORT_ROOT": "/tmp/exports-test"}):
            with self.assertRaises(_ValidationError):
                export.resolve_target_dir("../escape", "Sketch")
            with self.assertRaises(_ValidationError):
                export.resolve_target_dir("/etc/passwd", "Sketch")
            target = export.resolve_target_dir(None, "Britney Dash")
            self.assertEqual(str(target), "/tmp/exports-test/britney-dash")


class LaunchPermissionTests(unittest.TestCase):
    def setUp(self) -> None:
        # Other test modules install their own celery stubs; make
        # sure ours (with send_task) is the one the service sees.
        celery_mod = types.ModuleType("flowsint_core.core.celery")
        sent: List[Any] = []

        class _FakeCelery:
            @staticmethod
            def send_task(name: str, args: Any = None) -> Any:
                sent.append((name, args))
                return SimpleNamespace(id="task-123")

        celery_mod.celery = _FakeCelery()  # type: ignore[attr-defined]
        celery_mod.sent = sent  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.celery"] = celery_mod
        self.sent = sent
        _InvestigationRepository.roles = {
            "viewer-1": ["viewer"],
            "editor-1": ["editor"],
        }
        self.service = export.ObsidianExportService(
            db=None,
            sketch_repo=_SketchRepository(None),
            investigation_repo=_InvestigationRepository(None),
            observation_repo=_EmptyRepo(None),
            classification_repo=_EmptyRepo(None),
            merge_candidate_repo=_EmptyRepo(None),
        )

    def test_zip_launch_read_ok(self) -> None:
        result = self.service.launch_export("sketch-1", "viewer-1", mode="zip")
        self.assertEqual(result["task_id"], "task-123")
        self.assertEqual(self.sent[-1][0], "export_obsidian")

    def test_path_launch_requires_update(self) -> None:
        with self.assertRaises(_PermissionDeniedError):
            self.service.launch_export("sketch-1", "viewer-1", mode="path")
        result = self.service.launch_export("sketch-1", "editor-1", mode="path")
        self.assertEqual(result["status"], "queued")


if __name__ == "__main__":
    unittest.main()


class PersonDossierParityTests(unittest.TestCase):
    """I6: PERSON notes emit the canonical dossier structure."""

    def test_person_note_canonical_sections_in_order(self) -> None:
        files, _ = _build()
        _fm, body = files[
            "02-Entities/Persons/PERSON - Britney Marie Labaume (aaaa1111).md"
        ]
        positions = []
        for heading in export.PERSON_DOSSIER_SECTIONS:
            marker = f"## {heading}\n"
            self.assertIn(marker, body, f"missing section {heading}")
            positions.append(body.index(marker))
        self.assertEqual(positions, sorted(positions))
        # Address line carries period, Admiralty grade, confidence.
        addresses = body.split("## Addresses")[1].split("## Phones")[0]
        self.assertIn("[[ADDR - 403 W Logan St, Brazil, IN, 47834]]", addresses)
        self.assertIn("Admiralty B2", addresses)
        self.assertIn("confidence high", addresses)
        self.assertIn("Chronological", addresses)
        # Court + phone sections populated from edges.
        self.assertIn("[[PHONE - (812) 691-4605]]", body.split("## Phones")[1].split("## Emails")[0])
        self.assertIn("11D01-2401-CC-000001", body.split("## Court Records")[1].split("## Public Records")[0])
        # New example sections render explicit-empty when unpopulated.
        self.assertIn(
            "None recorded in graph.",
            body.split("## Public Records")[1].split("## Owned Assets")[0],
        )
        self.assertIn(
            "None recorded in graph.",
            body.split("## Owned Assets")[1].split("## Social Media")[0],
        )
        # Photo renders under Visual Identification with its URL.
        visual = body.split("## Visual Identification")[1].split("## Timeline")[0]
        self.assertIn("https://example.test/britney.jpg", visual)
        self.assertIn("![Britney Marie Labaume](https://example.test/britney.jpg)", visual)
        # Notes subsections render in example order.
        notes = body.split("## Notes")[1].split("## Excluded Hypotheses")[0]
        positions = [notes.index(f"### {label}") for label in export.NOTES_SUBSECTIONS]
        self.assertEqual(positions, sorted(positions))
        # Investigation Path + append-only Update section render.
        path_block = body.split("## Investigation Path")[1].split("## Sources")[0]
        self.assertIn("source/truepeoplesearch", path_block)
        self.assertIn("## Update 2026-12-02 15:00", body)
        self.assertLess(body.index("## Fact Index"), body.index("## Update 2026-12-02 15:00"))
        # Pending OSINT names real gaps (no email/social in fixture).
        pending = body.split("## Pending OSINT")[1].split("## Sources")[0]
        self.assertIn("Gap: no email", pending)
        # Fact Index + confidence assessment render.
        self.assertIn("[F001]", body.split("## Fact Index")[1])
        self.assertIn("Overall:", body.split("## Confidence Assessment")[1].split("## Fact Index")[0])
        # Verification section present with identity-verification row.
        self.assertIn("Identity verification", body.split("## Verification / Validation")[1].split("## Excluded")[0])

    def test_person_sections_mirror_dossier_contract(self) -> None:
        self.assertEqual(
            export.PERSON_DOSSIER_SECTIONS[0], "Summary"
        )
        self.assertEqual(export.PERSON_DOSSIER_SECTIONS[-1], "Fact Index")
        self.assertEqual(len(export.PERSON_DOSSIER_SECTIONS), 24)

    def test_person_frontmatter_kinship_and_assets(self) -> None:
        nodes = [
            _node("p1", "individual", "11111111-0000-0000-0000-000000000001",
                  full_name="Jon Doe", middle_name="Quincy", age=35,
                  investigation_role="primary_subject",
                  source="truepeoplesearch",
                  collected_at="2026-12-01T10:00:00Z"),
            _node("p2", "individual", "22222222-0000-0000-0000-000000000002",
                  full_name="Jane Doe", source="obituary",
                  collected_at="2026-12-01T10:00:00Z"),
            _node("p3", "individual", "33333333-0000-0000-0000-000000000003",
                  full_name="Kid Doe", source="obituary",
                  collected_at="2026-12-01T10:00:00Z"),
            _node("p4", "vehicle", "44444444-0000-0000-0000-000000000004",
                  title="2012 GMC Acadia", make="GMC", model="Acadia",
                  source="records", collected_at="2026-12-01T10:00:00Z"),
            _node("p5", "username", "55555555-0000-0000-0000-000000000005",
                  value="jondoe", platform="GitHub", source="sherlock",
                  collected_at="2026-12-01T10:00:00Z"),
        ]
        edges = [
            {"id": "x1", "uuid": "edge-x1", "source": "p2", "target": "p1",
             "label": "PARENT_OF", "properties": {"relationship_basis": "mother"}},
            {"id": "x2", "uuid": "edge-x2", "source": "p1", "target": "p3",
             "label": "PARENT_OF", "properties": {}},
            {"id": "x3", "uuid": "edge-x3", "source": "p1", "target": "p4",
             "label": "OWNS", "properties": {}},
            {"id": "x4", "uuid": "edge-x4", "source": "p1", "target": "p5",
             "label": "HAS_USERNAME", "properties": {}},
        ]
        files, _summary = export.build_export_files(
            nodes=nodes, edges=edges, observations_by_uuid={},
            classifications={},
            subjects=[{"node_uuid": "11111111-0000-0000-0000-000000000001",
                       "node_label": "Jon Doe", "role": "primary_subject"}],
            sketch_name="Kinship Sketch", investigation_name="Kinship",
            exported_at="2026-12-02T15:00:00+00:00",
            pending_merge_candidates=0, contradictions=0,
        )
        frontmatter, body = files["02-Entities/Persons/PERSON - Jon Doe.md"]
        self.assertEqual(frontmatter["middle_name"], "Quincy")
        self.assertEqual(frontmatter["dob_range"], "1990-1991")
        self.assertIn("[[PERSON - Jane Doe]]", frontmatter["parents"])
        self.assertIn("[[PERSON - Kid Doe]]", frontmatter["children"])
        assets = body.split("## Owned Assets")[1].split("## Social Media")[0]
        self.assertIn("2012 GMC Acadia", assets)
        accounts = body.split("## Known Accounts")[1].split("## Visual Identification")[0]
        self.assertIn("jondoe", accounts)

    def test_reexport_preserves_update_sections(self) -> None:
        import tempfile

        files, _ = _build()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "vault"
            export.write_export_directory(files, target)
            note = target / "02-Entities/Persons/PERSON - Britney Marie Labaume (aaaa1111).md"
            first_text = note.read_text(encoding="utf-8")
            self.assertEqual(first_text.count("## Update 2026-12-02 15:00"), 1)
            # Second export at a later timestamp.
            nodes, edges, observations, classifications, subjects = _graph()
            files2, _ = export.build_export_files(
                nodes=nodes, edges=edges,
                observations_by_uuid=observations,
                classifications=classifications, subjects=subjects,
                sketch_name="Britney Dash", investigation_name="Labaume",
                exported_at="2026-12-03T09:00:00+00:00",
                pending_merge_candidates=1, contradictions=2,
            )
            export.write_export_directory(files2, target)
            after = note.read_text(encoding="utf-8")
            self.assertEqual(after.count("## Update 2026-12-02 15:00"), 1)
            self.assertEqual(after.count("## Update 2026-12-03 09:00"), 1)
            self.assertLess(
                after.index("## Update 2026-12-02 15:00"),
                after.index("## Update 2026-12-03 09:00"),
            )
