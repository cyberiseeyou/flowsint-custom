"""Migration integrity tests for the investigation-records migration.

Static cross-checks (the live `alembic upgrade head` runs against
Kali Postgres during deployment verification):

- revision chain is linear: e7a16f3a6aa0 -> b41d2a6c9f10 ->
  c7d1e2f3a4b5 -> d4e5f6a7b8c9 -> e5f6a7b8c9d0, then the
  JSONB (5ec20261215) and global-entities (j4b1c2d3e4f5)
  branches off i3a1b2c3d4e5 join at merge revision
  k5a1b2c3d4e5, single head in both the overlay mirror tree
  and the canonical flowsint-api tree;
- c7d1e2f3a4b5 upgrade creates the five investigation tables, the
  classification validity columns, and the evidence->job FK;
- e5f6a7b8c9d0 adds the INCOMPLETE job status and the outcome
  column, and its downgrade removes both;
- downgrade drops everything upgrade created;
- core/models.py declares the same tables/columns, so the ORM and
  the migration cannot drift apart silently.

Run: python3 tests/test_migrations.py
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-api" / "alembic" / "versions"
)
CANONICAL_VERSIONS = ROOT / "flowsint-api" / "alembic" / "versions"
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)

EXPECTED_TABLES = [
    "audit_events",
    "primary_subjects",
    "enrichment_jobs",
    "observations",
    "merge_candidates",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _revision_of(path: Path) -> str:
    m = re.search(r"^revision(?:\s*:\s*str)?\s*=\s*['\"]([^'\"]+)['\"]", _read(path), re.M)
    assert m, f"no revision in {path}"
    return m.group(1)


def _down_revisions_of(path: Path) -> tuple[str, ...]:
    """Parent revision ids of one migration (0, 1, or merge-many).

    Handles ``down_revision = "x"``, ``= None``, and the merge
    form ``= ("x", "y")`` (possibly spanning lines).
    """
    text = _read(path)
    m = re.search(
        r"^down_revision(?:\s*:\s*[^=]+)?\s*=\s*(\([^)]*\)|['\"][^'\"]+['\"]|None)",
        text, re.M | re.S,
    )
    assert m, f"no down_revision in {path}"
    return tuple(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)))


def _heads_of(versions_dir: Path) -> set[str]:
    """Revision ids in a versions dir that nothing points down to."""
    files = sorted(versions_dir.glob("*.py"))
    revisions = {_revision_of(f) for f in files}
    parents = {p for f in files for p in _down_revisions_of(f)}
    return revisions - parents


class MigrationChainTests(unittest.TestCase):
    def test_chain_is_linear_single_head(self) -> None:
        files = sorted(VERSIONS.glob("*.py"))
        self.assertEqual(len(files), 18, f"unexpected migration set: {files}")
        revisions = {
            _revision_of(f): _down_revisions_of(f) for f in files
        }
        self.assertEqual(
            revisions,
            {
                # e7a chains onto the upstream head f4d42260273d.
                "e7a16f3a6aa0": ("f4d42260273d",),
                "b41d2a6c9f10": ("e7a16f3a6aa0",),
                "c7d1e2f3a4b5": ("b41d2a6c9f10",),
                "d4e5f6a7b8c9": ("c7d1e2f3a4b5",),
                "e5f6a7b8c9d0": ("d4e5f6a7b8c9",),
                "f6a7b8c9d0e1": ("e5f6a7b8c9d0",),
                "b7c8d9e0f1a2": ("f6a7b8c9d0e1",),
                "c8d9e0f1a2b3": ("b7c8d9e0f1a2",),
                "d9e0f1a2b3c4": ("c8d9e0f1a2b3",),
                "e0f1a2b3c4d5": ("d9e0f1a2b3c4",),
                "f1a2b3c4d5e6": ("e0f1a2b3c4d5",),
                # F1 flow conditions, then F4 custom-type inheritance.
                "f1c0nd202612": ("f1a2b3c4d5e6",),
                "a7b8c9d0e1f2": ("f1c0nd202612",),
                # I2 merge-candidate superseded status.
                "i2a3b4c5d6e7": ("a7b8c9d0e1f2",),
                # I3 automatic run-evidence fields.
                "i3a1b2c3d4e5": ("i2a3b4c5d6e7",),
                # Security review: JSON -> JSONB columns.
                "5ec20261215": ("i3a1b2c3d4e5",),
                # Backend review: global entities/watchlists.
                "j4b1c2d3e4f5": ("i3a1b2c3d4e5",),
                # Integration: merge the two branch heads.
                "k5a1b2c3d4e5": ("5ec20261215", "j4b1c2d3e4f5"),
            },
        )
        self.assertEqual(_heads_of(VERSIONS), {"k5a1b2c3d4e5"})

    def test_canonical_tree_single_head(self) -> None:
        # The canonical tree carries the full upstream history
        # plus the same branch/merge revisions; it must also
        # resolve to exactly the merge head, or
        # `alembic upgrade head` is ambiguous at deploy time.
        self.assertEqual(
            _heads_of(CANONICAL_VERSIONS), {"k5a1b2c3d4e5"}
        )
        for name in (
            "5ec20261215_jsonb_investigation_records.py",
            "j4b1c2d3e4f5_global_entities_watchlists_members.py",
            "k5a1b2c3d4e5_merge_jsonb_global_entities.py",
        ):
            self.assertEqual(
                _read(CANONICAL_VERSIONS / name),
                _read(VERSIONS / name),
                f"overlay mirror diverged for {name}",
            )

    def test_merge_candidate_superseded_migration(self) -> None:
        text = _read(
            VERSIONS / "i2a3b4c5d6e7_merge_candidate_superseded.py"
        )
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn("ALTER TYPE mergecandidatestatus", upgrade)
        self.assertIn("ADD VALUE IF NOT EXISTS 'superseded'", upgrade)
        self.assertIn("autocommit_block", upgrade)
        enums = _read(CORE / "enums.py")
        self.assertIn('SUPERSEDED = "superseded"', enums)

    def test_run_evidence_fields_migration(self) -> None:
        text = _read(VERSIONS / "i3a1b2c3d4e5_run_evidence_fields.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        for column in ("source_urls", "payload_ref", "outcome"):
            self.assertIn(f'"{column}"', upgrade,
                          f"upgrade does not add {column}")
        self.assertIn('"idx_evidence_records_enrichment_job_id"', upgrade)
        downgrade = text.split("def downgrade")[1]
        for column in ("source_urls", "payload_ref", "outcome"):
            self.assertIn(f'drop_column("evidence_records", "{column}")',
                          downgrade, f"downgrade does not drop {column}")
        models = _read(CORE / "models.py")
        for column in ("source_urls", "payload_ref", "outcome"):
            self.assertIn(column, models, f"models.py missing {column}")
        self.assertIn('"idx_evidence_records_enrichment_job_id"', models)

    def test_undo_actions_migration(self) -> None:
        text = _read(VERSIONS / "f1a2b3c4d5e6_undo_actions.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn('create_table(\n        "undo_actions"', upgrade)
        self.assertIn('"idx_undo_actions_sketch_id"', upgrade)
        self.assertIn('"payload"', upgrade)
        downgrade = text.split("def downgrade")[1]
        self.assertIn('drop_table("undo_actions")', downgrade)
        models = _read(CORE / "models.py")
        self.assertIn('__tablename__ = "undo_actions"', models)
        self.assertIn("class UndoAction", models)

    def test_candidate_exclusions_migration(self) -> None:
        text = _read(VERSIONS / "c8d9e0f1a2b3_candidate_exclusions.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn('create_table(\n        "candidate_exclusions"', upgrade)
        self.assertIn('"idx_candidate_exclusions_sketch_id"', upgrade)
        self.assertIn('"fingerprint"', upgrade)
        self.assertIn('"snapshot"', upgrade)
        downgrade = text.split("def downgrade")[1]
        self.assertIn('drop_table("candidate_exclusions")', downgrade)
        models = _read(CORE / "models.py")
        self.assertIn('__tablename__ = "candidate_exclusions"', models)
        self.assertIn("class CandidateExclusion", models)

    def test_activity_events_migration(self) -> None:
        text = _read(VERSIONS / "b7c8d9e0f1a2_activity_events.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn("ALTER TYPE enrichmentjobstatus", upgrade)
        self.assertIn("ADD VALUE IF NOT EXISTS 'CANCELLED'", upgrade)
        self.assertIn('create_table(\n        "activity_events"', upgrade)
        self.assertIn('create_table(\n        "sketch_ai_state"', upgrade)
        self.assertIn('"idx_activity_events_sketch_id"', upgrade)
        downgrade = text.split("def downgrade")[1]
        self.assertIn('drop_table("activity_events")', downgrade)
        self.assertIn('drop_table("sketch_ai_state")', downgrade)
        models = _read(CORE / "models.py")
        self.assertIn('__tablename__ = "activity_events"', models)
        self.assertIn('__tablename__ = "sketch_ai_state"', models)
        self.assertIn("class ActivityEvent", models)
        self.assertIn("class SketchAiState", models)
        enums = _read(CORE / "enums.py")
        self.assertIn('CANCELLED = "cancelled"', enums)
        self.assertIn("class ActivityKind", enums)
        self.assertIn("class ActivityStatus", enums)

    def test_contradiction_reviews_migration(self) -> None:
        text = _read(VERSIONS / "d4e5f6a7b8c9_contradiction_reviews.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn('create_table(\n        "contradiction_reviews"', upgrade)
        self.assertIn("uq_contradiction_reviews_sketch_key", upgrade)
        downgrade = text.split("def downgrade")[1]
        self.assertIn('drop_table("contradiction_reviews")', downgrade)
        models = _read(CORE / "models.py")
        self.assertIn('__tablename__ = "contradiction_reviews"', models)
        self.assertIn("class ContradictionReview", models)

    def test_upgrade_creates_tables_and_columns(self) -> None:
        text = _read(VERSIONS / "c7d1e2f3a4b5_investigation_records.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        for table in EXPECTED_TABLES:
            self.assertIn(f'create_table(\n        "{table}"', upgrade,
                          f"upgrade does not create {table}")
        for column in ("valid_from", "valid_until", "enrichment_job_id"):
            self.assertIn(f'add_column', upgrade)
            self.assertIn(f'"{column}"', upgrade,
                          f"upgrade does not add {column}")
        fk_block = upgrade.split("fk_evidence_records_enrichment_job_id")[1][:300]
        self.assertIn('"enrichment_jobs"', fk_block,
                      "evidence enrichment_job_id must FK to enrichment_jobs")

    def test_downgrade_drops_everything(self) -> None:
        text = _read(VERSIONS / "c7d1e2f3a4b5_investigation_records.py")
        downgrade = text.split("def downgrade")[1]
        for table in EXPECTED_TABLES:
            self.assertIn(f'drop_table("{table}")', downgrade,
                          f"downgrade does not drop {table}")
        for column in ("valid_from", "valid_until", "enrichment_job_id"):
            self.assertIn(f'"{column}"', downgrade,
                          f"downgrade does not drop {column}")

    def test_models_match_migration(self) -> None:
        models = _read(CORE / "models.py")
        for table in EXPECTED_TABLES:
            self.assertIn(f'__tablename__ = "{table}"', models,
                          f"models.py missing table {table}")
        for column in ("valid_from", "valid_until", "enrichment_job_id"):
            self.assertIn(column, models, f"models.py missing {column}")
        for model in (
            "AuditEvent", "PrimarySubject", "EnrichmentJob",
            "Observation", "MergeCandidate",
        ):
            self.assertIn(f"class {model}", models, f"models.py missing {model}")

    def test_job_incomplete_outcome_migration(self) -> None:
        text = _read(VERSIONS / "e5f6a7b8c9d0_job_incomplete_outcome.py")
        upgrade = text.split("def upgrade")[1].split("def downgrade")[0]
        self.assertIn("ALTER TYPE enrichmentjobstatus", upgrade)
        self.assertIn("ADD VALUE IF NOT EXISTS 'INCOMPLETE'", upgrade)
        self.assertIn('"outcome"', upgrade)
        downgrade = text.split("def downgrade")[1]
        self.assertIn('drop_column("enrichment_jobs", "outcome")', downgrade)
        models = _read(CORE / "models.py")
        self.assertIn("outcome", models, "models.py missing outcome column")
        enums = _read(CORE / "enums.py")
        self.assertIn('INCOMPLETE = "incomplete"', enums)

    def test_enums_present(self) -> None:
        enums = _read(CORE / "enums.py")
        for name in (
            "InvestigationRole", "InformationClassification",
            "EnrichmentJobStatus", "MergeCandidateStatus", "AuditActorType",
        ):
            self.assertIn(f"class {name}", enums, f"enums.py missing {name}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
