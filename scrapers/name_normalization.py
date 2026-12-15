"""Re-export shim: the canonical name parser lives in
``flowsint_types.name_normalization``.

This file used to be a full copy of the parser, kept in sync by
hand -- and it drifted: by 2026-12-15 the canonical copy had
suffix-collapsing and court-caption parsing that this copy
lacked, so host scrapers parsed some names differently from
core/types.  There is now exactly one implementation.

Import order:

1. ``flowsint_types.name_normalization`` when the package is
   installed / on ``sys.path`` (containers, uv workspace).
2. The canonical file by relative path
   (``../flowsint-types/src/flowsint_types/name_normalization.py``)
   for host scrapers running from a repo checkout with only
   ``scrapers/`` on ``sys.path``.
3. Fail loudly.  Deploying ``scrapers/`` without the rest of the
   canonical layout (see docs/overlay.md) is unsupported; a
   silent stale copy is exactly the defect this shim removes.

Existing imports keep working unchanged:
``import name_normalization as _nn`` and
``from name_normalization import parse_person_name``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_canonical() -> ModuleType:
    """Load the canonical name-normalization module.

    Returns:
        The ``flowsint_types.name_normalization`` module, loaded
        from the installed package when available, otherwise from
        its canonical path in this checkout.

    Raises:
        ImportError: If neither route finds the canonical module.
    """
    try:
        from flowsint_types import name_normalization as canonical

        return canonical
    except ImportError:
        pass

    canonical_path = (
        Path(__file__).resolve().parent.parent
        / "flowsint-types"
        / "src"
        / "flowsint_types"
        / "name_normalization.py"
    )
    if canonical_path.is_file():
        spec = importlib.util.spec_from_file_location(
            "flowsint_types_name_normalization_canonical",
            canonical_path,
        )
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module

    raise ImportError(
        "canonical name parser not found: install flowsint-types "
        f"or keep the repo layout (expected {canonical_path}); "
        "see docs/overlay.md"
    )


_canonical = _load_canonical()

# Re-export the full public (and private-helper) surface the old
# copy exposed, so existing scraper/test imports do not break.
_TOKEN_RE = _canonical._TOKEN_RE
_tokens = _canonical._tokens
_is_initial = _canonical._is_initial
_display_token = _canonical._display_token
_display = _canonical._display
_as_alias_list = _canonical._as_alias_list
split_surname_field = _canonical.split_surname_field
parse_person_name = _canonical.parse_person_name
surname_of = _canonical.surname_of
normalize_person_name_fields = _canonical.normalize_person_name_fields
repair_node_name_props = _canonical.repair_node_name_props

__all__ = [
    "normalize_person_name_fields",
    "parse_person_name",
    "repair_node_name_props",
    "split_surname_field",
    "surname_of",
]
