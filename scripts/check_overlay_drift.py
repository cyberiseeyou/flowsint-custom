#!/usr/bin/env python3
"""Fail when deprecated overlay copies diverge from canonical sources.

Canonical sources (see docs/overlay.md):

* ``flowsint-api/``, ``flowsint-app/``, ``flowsint-core/``,
  ``flowsint-enrichers/``, ``flowsint-types/`` -- the packages.
* ``enrichers/`` and ``scrapers/`` -- host-side overlay trees, kept
  in their own layout (never copied over the packages).

Deprecated mirrors that must not silently drift further:

* ``docker/patches/collections/<path>`` mirrors ``<path>``.
* ``docker/patches/<name>.py`` mirrors the core service of the
  same name.
* ``enrichers/<path>`` mirrors
  ``flowsint-enrichers/src/flowsint_enrichers/<path>`` where both
  exist (the package copy is canonical; the overlay is stale).

Known, pre-existing divergence is recorded in ``KNOWN_DRIFT``
below with a reason, so CI fails on *new* drift instead of being
permanently red.  ``--strict`` ignores the allowlist and reports
every divergence; use it when burning the baseline down.  Extra
allowlist entries can be supplied with ``--allowlist FILE``
(one repo-relative path per line, ``#`` comments allowed).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# Pre-existing divergence at 8aaed1d (2026-12-15 audit).  In every
# case the canonical (top-level / package) copy is newer or larger
# and the mirror is stale; nothing here is intentional behaviour.
# Remove entries as mirrors are refreshed or deleted -- do not add
# entries to silence new drift without a reason.
KNOWN_DRIFT: dict[str, str] = {
    # docker/patches/collections copies that differ from canonical.
    "docker/patches/collections/flowsint-api/app/api/routes/investigation_records.py": "stale mirror; canonical route is newer",
    "docker/patches/collections/flowsint-api/app/api/routes/sketches.py": "stale mirror; canonical route is newer",
    "docker/patches/collections/flowsint-app/src/components/sketches/details-panel/details-panel.tsx": "stale mirror; canonical component is newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/celery.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/graph/service.py": "stale mirror; canonical graph service is much newer",
    # Stub/resurrection + parcel-credit fix track (2026-12-19)
    # changed the canonical graph repository; mirror stale,
    # deprecated (docs/overlay.md), canonical wins.
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/graph/repository.py": "stale mirror; canonical graph repository newer (stub/resurrection fix track)",
    "docker/patches/collections/flowsint-core/tests/core/graph/test_graph_repository.py": "stale mirror; canonical test updated (stub/resurrection fix track)",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/chat_service.py": "stale mirror; canonical service is newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/chat_tools.py": "stale mirror; canonical service is newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/dossier_generation.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/dossier_service.py": "stale mirror; canonical gained address-verdict section (2026-12-15)",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/enrichment_gate.py": "stale mirror; canonical gate is much newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/enrichment_job_service.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/execution_guard.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/merge_execution_service.py": "stale mirror; canonical service is much newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/name_normalization.py": "mirror holds the old full copy; canonical core module is a re-export shim over flowsint_types",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/name_variant_backfill.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/post_enrichment_review.py": "stale mirror; canonical review is newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/review_service.py": "stale mirror; canonical service is newer",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/sketch_commands_service.py": "stale mirror",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/sketch_service.py": "stale mirror",
    # Backend-review track (523696f) changed these canonical
    # files after the 8aaed1d baseline; mirrors are stale and
    # docker/patches is deprecated (docs/overlay.md), so the
    # canonical copy wins and the mirror is not refreshed.
    "docker/patches/collections/flowsint-api/app/main.py": "stale mirror; canonical main is newer (backend track)",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/models.py": "stale mirror; canonical models are newer (backend track)",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/evidence_service.py": "stale mirror; canonical service is newer (backend track)",
    "docker/patches/collections/flowsint-core/src/flowsint_core/core/services/search_service.py": "stale mirror; canonical service is much newer (backend track)",
    "docker/patches/collections/flowsint-enrichers/src/flowsint_enrichers/email/email_to_emailrep.py": "stale mirror",
    "docker/patches/collections/flowsint-enrichers/tests/test_flm_retirement.py": "stale mirror",
    # RBAC route-migration slice changed these canonical
    # routes after the baseline; mirrors stale, deprecated.
    "docker/patches/collections/flowsint-api/app/api/routes/activity.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/commands.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/exclusions.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/lineage.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/obsidian_export.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/provenance.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    "docker/patches/collections/flowsint-api/app/api/routes/undo.py": "stale mirror; canonical route gained require_sketch_access (RBAC migration slice)",
    # Frontend review track (ad8895d..eab6cdc) changed these
    # canonical files; mirrors stale, deprecated (docs/overlay.md).
    "docker/patches/collections/flowsint-app/src/components/layout/status-bar.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/map/map-panel.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/components/graph-main.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/components/graph-tooltip.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/context-menu/node-context-menu.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/edge/link-renderer.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/hooks/use-highlight-state.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/hooks/use-tooltip.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/index.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/node/node-renderer.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/utils/collection-graph-projection.test.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/utils/collection-graph-projection.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/utils/render-context.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/graph/utils/types.ts": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/components/sketches/review/review-panel.tsx": "stale mirror; canonical newer (frontend review track)",
    "docker/patches/collections/flowsint-app/src/env.d.ts": "stale mirror; canonical newer (frontend review track)",
    # Merge-fix track (2026-12-19) changed this canonical file;
    # mirror stale, deprecated (docs/overlay.md).
    "docker/patches/collections/flowsint-app/src/components/command.tsx": "stale mirror; canonical resolve-all toast surfaces per-node errors (merge-fix track)",
    "docker/patches/collections/flowsint-app/src/stores/graph-store.ts": "stale mirror; canonical newer (frontend review track)",
    # Mirror files with no canonical counterpart: stale upstream
    # to_* enricher shadows, already listed for deletion in
    # docker/patches/collections-deletions.txt.
    "docker/patches/collections/flowsint-enrichers/src/flowsint_enrichers/email/to_tps.py": "stale to_* shadow; in collections-deletions.txt",
    "docker/patches/collections/flowsint-enrichers/src/flowsint_enrichers/individual/to_tps.py": "stale to_* shadow; in collections-deletions.txt",
    "docker/patches/collections/flowsint-enrichers/src/flowsint_enrichers/location/to_tps.py": "stale to_* shadow; in collections-deletions.txt",
    "docker/patches/collections/flowsint-enrichers/src/flowsint_enrichers/phone/to_tps.py": "stale to_* shadow; in collections-deletions.txt",
    # Top-level docker/patches copies of core services.
    "docker/patches/chat_service.py": "stale mirror of flowsint_core chat_service",
    "docker/patches/chat_tools.py": "stale mirror of flowsint_core chat_tools",
    # enrichers/ overlay copies that differ from the package.
    # The package copy is canonical and newer in each case.
    "enrichers/individual/individual_to_beacon.py": "overlay older than flowsint-enrichers package copy",
    "enrichers/individual/individual_to_coresidence.py": "overlay older than flowsint-enrichers package copy",
    "enrichers/individual/individual_to_dossier.py": "overlay much older than package copy; do not deploy over package",
    "enrichers/individual/individual_to_email_permutations.py": "overlay older than flowsint-enrichers package copy",
    "enrichers/individual/individual_to_ftn.py": "overlay much older than package copy; do not deploy over package",
    "enrichers/individual/individual_to_tps.py": "overlay differs from flowsint-enrichers package copy",
    "enrichers/osint_common.py": "overlay older than flowsint-enrichers package copy",
}

EXCLUDED_DIRS = {"__pycache__", "node_modules", ".venv", ".git"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo")
EXCLUDED_MARKERS = (".bak",)


def _is_excluded(path: Path) -> bool:
    """Return True for caches, backups, and build artefacts.

    Args:
        path: Candidate file path (any root).

    Returns:
        True if the file should never participate in drift checks.
    """
    if any(part in EXCLUDED_DIRS for part in path.parts):
        return True
    if path.suffix in EXCLUDED_SUFFIXES:
        return True
    return any(marker in path.name for marker in EXCLUDED_MARKERS)


def _sha256(path: Path) -> str:
    """Return the SHA-256 hex digest of a file.

    Args:
        path: File to hash.

    Returns:
        Hex digest string.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_files(base: Path) -> list[Path]:
    """List non-excluded files under a directory, sorted.

    Args:
        base: Directory to walk; missing directories yield [].

    Returns:
        Sorted list of file paths.
    """
    if not base.is_dir():
        return []
    return sorted(
        p for p in base.rglob("*") if p.is_file() and not _is_excluded(p)
    )


def collect_drift(root: Path) -> dict[str, list[str]]:
    """Compare every mirror tree against its canonical source.

    Args:
        root: Repository root.

    Returns:
        Mapping with ``same`` count under key ``same_count`` (as a
        one-item list for a uniform shape), plus ``differ``,
        ``missing_canonical``, and ``shared_module`` path lists.
        Paths are repo-relative strings.
    """
    differ: list[str] = []
    missing: list[str] = []
    same = 0

    def compare(mirror: Path, canonical: Path) -> None:
        nonlocal same
        rel = str(mirror.relative_to(root))
        if not canonical.is_file():
            missing.append(rel)
        elif _sha256(mirror) == _sha256(canonical):
            same += 1
        else:
            differ.append(rel)

    # 1. docker/patches/collections/<path> vs <path>
    collections = root / "docker" / "patches" / "collections"
    for mirror in _iter_files(collections):
        compare(mirror, root / mirror.relative_to(collections))

    # 2. docker/patches/<name>.py vs core service of the same name
    patches = root / "docker" / "patches"
    services = (
        root
        / "flowsint-core"
        / "src"
        / "flowsint_core"
        / "core"
        / "services"
    )
    if patches.is_dir():
        for mirror in sorted(patches.glob("*.py")):
            if not _is_excluded(mirror):
                compare(mirror, services / mirror.name)

    # 3. enrichers/<path> vs flowsint-enrichers package copy
    overlay = root / "enrichers"
    package = (
        root / "flowsint-enrichers" / "src" / "flowsint_enrichers"
    )
    for mirror in _iter_files(overlay):
        canonical = package / mirror.relative_to(overlay)
        if canonical.is_file():
            compare(mirror, canonical)

    # 4. Shared modules: scrapers/name_normalization.py must stay a
    # re-export shim over flowsint_types.name_normalization, not a
    # second implementation.  A long file means the copy is back.
    shared: list[str] = []
    shim = root / "scrapers" / "name_normalization.py"
    if shim.is_file():
        text = shim.read_text(encoding="utf-8", errors="ignore")
        lines = text.count("\n") + 1
        if "flowsint_types" not in text or lines > 120:
            shared.append(
                "scrapers/name_normalization.py "
                f"({lines} lines; expected a re-export shim over "
                "flowsint_types.name_normalization)"
            )
    canonical_parser = (
        root
        / "flowsint-types"
        / "src"
        / "flowsint_types"
        / "name_normalization.py"
    )
    if not canonical_parser.is_file():
        shared.append(
            "flowsint-types/src/flowsint_types/name_normalization.py "
            "(canonical name parser missing)"
        )

    return {
        "same_count": [str(same)],
        "differ": sorted(differ),
        "missing_canonical": sorted(missing),
        "shared_module": shared,
    }


def load_allowlist(path: Path | None) -> dict[str, str]:
    """Load extra allowlist entries from a text file.

    Args:
        path: Optional file with one repo-relative path per line;
            blank lines and ``#`` comments are ignored.  A trailing
            ``# reason`` after a path is kept as the reason.

    Returns:
        Mapping of path to reason (possibly empty).
    """
    entries: dict[str, str] = {}
    if path is None:
        return entries
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry, _, reason = line.partition("#")
        entries[entry.strip()] = reason.strip() or "allowlisted"
    return entries


def main(argv: list[str] | None = None) -> int:
    """Run the drift check.

    Args:
        argv: Optional argument list (defaults to ``sys.argv``).

    Returns:
        0 when no unallowlisted drift exists, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: parent of scripts/)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="ignore the known-drift allowlist; report everything",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=None,
        help="extra allowlist file (one path per line)",
    )
    parser.add_argument(
        "--json", action="store_true", help="emit JSON instead of text"
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    result = collect_drift(root)
    allowlist: dict[str, str] = {}
    if not args.strict:
        allowlist.update(KNOWN_DRIFT)
        allowlist.update(load_allowlist(args.allowlist))

    drift = result["differ"] + result["missing_canonical"]
    known = [p for p in drift if p in allowlist]
    new = [p for p in drift if p not in allowlist]
    shared = result["shared_module"]

    if args.json:
        print(
            json.dumps(
                {
                    "same_count": int(result["same_count"][0]),
                    "differ": result["differ"],
                    "missing_canonical": result["missing_canonical"],
                    "known_drift": known,
                    "new_drift": new,
                    "shared_module_problems": shared,
                    "strict": args.strict,
                },
                indent=2,
            )
        )
    else:
        print(f"identical mirror files: {result['same_count'][0]}")
        print(f"differing mirror files: {len(result['differ'])}")
        print(
            "mirror files with no canonical counterpart: "
            f"{len(result['missing_canonical'])}"
        )
        if known:
            print(f"known drift (allowlisted baseline): {len(known)}")
            for path in known:
                print(f"  known  {path} -- {allowlist[path]}")
        if new:
            print(f"NEW DRIFT: {len(new)}")
            for path in new:
                print(f"  drift  {path}")
        for problem in shared:
            print(f"  shared {problem}")
        if not new and not shared:
            print("overlay drift check: OK (no new drift)")

    return 1 if (new or shared) else 0


if __name__ == "__main__":
    sys.exit(main())
