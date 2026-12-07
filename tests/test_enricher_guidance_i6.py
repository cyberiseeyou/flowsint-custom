"""I6 guidance thoroughness + posture/catalog contract tests.

Standalone (no DB/container): loads enricher_guidance and
enricher_posture directly and asserts every curated entry carries
non-trivial scenarios + limitations, the corrected postures, and
the 116-entry catalog contract (n8n included with documented
launch exclusion; full DB-backed catalog test lives in
flowsint-core tests/services/test_enricher_guidance.py).

Run: python3 -m pytest tests/test_enricher_guidance_i6.py -q
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = (
    ROOT / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core" / "services"
)


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install() -> tuple[types.ModuleType, types.ModuleType]:
    for pkg in ("flowsint_core", "flowsint_core.core",
                "flowsint_core.core.services"):
        module = types.ModuleType(pkg)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg] = module
    posture = _load(
        "flowsint_core.core.services.enricher_posture",
        SERVICES / "enricher_posture.py",
    )
    guidance = _load(
        "flowsint_core.core.services.enricher_guidance",
        SERVICES / "enricher_guidance.py",
    )
    return guidance, posture


guidance_mod, posture_mod = _install()
GUIDANCE = guidance_mod.GUIDANCE
POSTURES = posture_mod.POSTURES

_PLACEHOLDERS = ("todo", "tbd", "placeholder", "lorem", "coming soon")


def test_guidance_and_posture_cover_same_116_enrichers() -> None:
    assert len(GUIDANCE) == 116
    assert set(GUIDANCE) == set(POSTURES)
    assert "n8n_connector" in GUIDANCE


def test_every_entry_is_thorough() -> None:
    for name, (purpose, _req, _ret, use, avoid, _pre) in GUIDANCE.items():
        limitations = [a for a in avoid if "run ledger" not in a]
        assert len(use) >= 2, (name, use)
        assert len(" ".join(use)) >= 80, name
        assert len(limitations) >= 2, (name, limitations)
        assert len(" ".join(limitations)) >= 80, name
        assert len(purpose) >= 40, name
        blob = " ".join([purpose, *use, *limitations]).lower()
        for phrase in _PLACEHOLDERS:
            assert phrase not in blob, (name, phrase)


def test_corrected_postures() -> None:
    infos = posture_mod.posture_for("phone_to_infos")
    assert infos["posture"] == "active"
    assert "Amazon" in infos["rationale"]
    assert "+33" in infos["rationale"]

    dorks = posture_mod.posture_for("individual_to_dorks")
    assert dorks["posture"] == "standard"
    assert "Chrome" in dorks["rationale"]
    assert "sends no queries" not in dorks["rationale"]

    variants = posture_mod.posture_for("phone_to_variants")
    assert variants["posture"] == "standard"
    assert "Chrome" in variants["rationale"]


def test_guidance_for_merges_posture_and_keys() -> None:
    meta = {
        "name": "phone_to_infos",
        "category": "phone",
        "inputs": {"type": "Phone"},
        "outputs": {"type": "Phone"},
        "params_schema": [],
    }
    guidance = guidance_mod.guidance_for("phone_to_infos", meta)
    assert guidance["reviewed"] is True
    assert guidance["posture"] == "active"
    assert any("+33" in item for item in guidance["when_not_to_use"])


def test_catalog_includes_n8n_with_documented_exclusion() -> None:
    source = (SERVICES / "enricher_catalog_service.py").read_text()
    # build_catalog no longer drops n8n from the catalog.
    assert 'enricher_registry.list(exclude=["n8n_connector"])' not in source
    assert "LAUNCH_EXCLUDED_ENRICHERS" in source
    assert '"launchable"' in source
    assert "def catalog_metadata" in source
    # Guidance/posture both carry n8n as reviewed entries.
    assert guidance_mod.guidance_for("n8n_connector", {
        "inputs": {"type": "Any"}, "outputs": {"type": "Any"},
        "params_schema": [],
    })["reviewed"] is True
    assert posture_mod.posture_for("n8n_connector")["reviewed"] == "true"
