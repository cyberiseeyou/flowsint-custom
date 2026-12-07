"""Guard against duplicate enricher module registrations.

Regression (2026-12-07): the enrichers package carried both
``to_<name>.py`` and ``<category>_to_<name>.py`` modules defining
the same enricher. The registry imported both and the stale
``to_*`` copy won, so maintained fixes (source-URL persistence,
outcome notes) never ran live — AnyWho reported silent success
with zero writes. The stale copies were deleted and listed in
``docker/patches/collections-deletions.txt``; this test keeps the
overlay free of duplicate registrations.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

ENRICHERS_ROOT = Path(__file__).resolve().parents[1] / "enrichers"
DELETIONS_FILE = (
    Path(__file__).resolve().parents[1]
    / "docker"
    / "patches"
    / "collections-deletions.txt"
)

_CLASS_RE = re.compile(r"class\s+(\w+Enricher)\s*\(")


def _enricher_name(class_name: str) -> str:
    """Registry name for an enricher class (CamelCase -> snake)."""
    base = class_name[: -len("Enricher")] if class_name.endswith("Enricher") else class_name
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", base)
    snake = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", snake)
    return snake.lower()


def _registered_names() -> dict[str, list[str]]:
    """Map enricher class name -> files defining it in the overlay.

    Registration is by decorated class, so two modules defining
    the same enricher class (the to_* / <category>_to_* shadow
    pairs) are what must not recur.
    """
    found: dict[str, list[str]] = defaultdict(list)
    for path in sorted(ENRICHERS_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "@flowsint_enricher" not in text:
            continue
        for match in _CLASS_RE.finditer(text):
            found[match.group(1)].append(
                str(path.relative_to(ENRICHERS_ROOT))
            )
    return found


def test_no_duplicate_enricher_registrations() -> None:
    """Each enricher name is defined by exactly one module."""
    duplicates = {
        name: files
        for name, files in _registered_names().items()
        if len(files) > 1
    }
    assert not duplicates, f"duplicate enricher modules: {duplicates}"


def test_people_search_enrichers_present() -> None:
    """The people-search enrichers resolve to maintained modules."""
    names = _registered_names()
    for expected in (
        "IndividualToAnyWhoEnricher",
        "IndividualToIdcrawlEnricher",
        "IndividualToFtnEnricher",
        "IndividualToMyCaseEnricher",
        "IndividualToTpsEnricher",
        "IndividualToThatsThemEnricher",
        "IndividualToNuwberEnricher",
    ):
        assert expected in names, f"missing enricher {expected}"


def test_stale_upstream_duplicates_listed_for_deletion() -> None:
    """Known upstream to_* shadows stay deleted on fresh deploys."""
    text = DELETIONS_FILE.read_text(encoding="utf-8")
    for stale in (
        "individual/to_anywho.py",
        "individual/to_idcrawl.py",
        "individual/to_ftn.py",
        "individual/to_mycase.py",
        "individual/to_tps.py",
        "location/to_beacon.py",
    ):
        assert stale in text, f"{stale} missing from deletions list"
