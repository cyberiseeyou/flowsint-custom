"""Tests for the Image flowsint type (flowsint-types patch).

Loads ``image.py`` against stub ``flowsint_types`` base/registry
modules mirroring the upstream layout (FlowsintType base with a
nodeLabel field and extras allowed; a ``flowsint_type`` decorator
registering into TYPE_REGISTRY), then verifies registration, label
computation, and URL detection. A subprocess test proves
pkgutil-style auto-discovery registers Image from ``image.py``
alone, without an ``__init__`` import.

Run: python -m pytest tests/test_image_type.py -q
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, ValidationError

ROOT = Path(__file__).resolve().parents[1]
IMAGE_PY = (
    ROOT / "docker" / "patches" / "collections" / "flowsint-types"
    / "src" / "flowsint_types" / "image.py"
)


class _StubFlowsintType(BaseModel):
    """Stand-in for the upstream FlowsintType base."""

    model_config = ConfigDict(extra="allow")

    nodeLabel: Optional[str] = None


def _install_type_stubs() -> Dict[str, Any]:
    """Install stub flowsint_types package modules; return registry."""
    registry: Dict[str, Any] = {}

    def flowsint_type(cls: Any) -> Any:
        registry[cls.__name__] = cls
        registry[cls.__name__.lower()] = cls
        return cls

    pkg = types.ModuleType("flowsint_types")
    pkg.__path__ = []  # type: ignore[attr-defined]
    base = types.ModuleType("flowsint_types.flowsint_base")
    base.FlowsintType = _StubFlowsintType  # type: ignore[attr-defined]
    reg = types.ModuleType("flowsint_types.registry")
    reg.flowsint_type = flowsint_type  # type: ignore[attr-defined]
    reg.TYPE_REGISTRY = registry  # type: ignore[attr-defined]
    sys.modules["flowsint_types"] = pkg
    sys.modules["flowsint_types.flowsint_base"] = base
    sys.modules["flowsint_types.registry"] = reg
    return registry


def _load_image_module() -> types.ModuleType:
    """Load image.py as flowsint_types.image against the stubs."""
    spec = importlib.util.spec_from_file_location(
        "flowsint_types.image", IMAGE_PY
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["flowsint_types.image"] = module
    spec.loader.exec_module(module)
    return module


REGISTRY = _install_type_stubs()
image_module = _load_image_module()
Image = image_module.Image


class ImageTypeTests(unittest.TestCase):
    """Registration, label, and detection behavior of Image."""

    def test_registered_by_decorator(self) -> None:
        self.assertIs(REGISTRY.get("Image"), Image)
        self.assertIs(REGISTRY.get("image"), Image)

    def test_url_is_primary_and_required(self) -> None:
        field = Image.model_fields["url"]
        self.assertTrue(field.is_required())
        self.assertEqual(
            (field.json_schema_extra or {}).get("primary"), True
        )
        with self.assertRaises(ValidationError):
            Image()  # type: ignore[call-arg]

    def test_label_uses_description_plus_phash_suffix(self) -> None:
        image = Image(
            url="https://example.com/a.jpg",
            description="Photo of Jane Doe",
            phash="a1b2c3d4e5f6",
        )
        self.assertEqual(image.nodeLabel, "Photo of Jane Doe [a1b2c3d4]")

    def test_label_falls_back_to_url_tail(self) -> None:
        image = Image(url="https://cdn.example.com/avatars/jane.png")
        self.assertEqual(image.nodeLabel, "jane.png")

    def test_label_distinguishes_distinct_photos(self) -> None:
        one = Image(
            url="https://example.com/1.jpg",
            description="Photo of Jane Doe", phash="111111111111",
        )
        two = Image(
            url="https://example.com/2.jpg",
            description="Photo of Jane Doe", phash="222222222222",
        )
        self.assertNotEqual(one.nodeLabel, two.nodeLabel)

    def test_label_stable_for_same_photo(self) -> None:
        one = Image(
            url="https://example.com/1.jpg",
            description="Photo of Jane Doe", phash="111111111111",
        )
        again = Image(
            url="https://mirror.example.com/1.jpg",
            description="Photo of Jane Doe", phash="111111111111",
        )
        self.assertEqual(one.nodeLabel, again.nodeLabel)

    def test_from_string_builds_image(self) -> None:
        image = Image.from_string("https://example.com/pic.webp")
        self.assertEqual(image.url, "https://example.com/pic.webp")
        self.assertEqual(image.source_url, "https://example.com/pic.webp")

    def test_detect_image_urls(self) -> None:
        self.assertTrue(Image.detect("https://example.com/a.jpg"))
        self.assertTrue(Image.detect("https://example.com/a.PNG?size=512"))
        self.assertTrue(
            Image.detect("https://www.gravatar.com/avatar/abc123?s=512&d=404")
        )
        self.assertFalse(Image.detect("https://example.com/page.html"))
        self.assertFalse(Image.detect("not a url"))
        self.assertFalse(Image.detect(""))

    def test_optional_fields_default_none(self) -> None:
        image = Image(url="https://example.com/a.jpg")
        self.assertIsNone(image.phash)
        self.assertIsNone(image.local_path)
        self.assertIsNone(image.duplicate_count)

    def test_extra_attrs_allowed_for_node_image(self) -> None:
        image = Image(url="https://example.com/a.jpg")
        image.nodeImage = "https://example.com/a.jpg"  # type: ignore[attr-defined]
        dumped = image.model_dump(mode="json")
        self.assertEqual(dumped.get("nodeImage"), "https://example.com/a.jpg")


class AutoDiscoveryTests(unittest.TestCase):
    """pkgutil discovery registers Image without an __init__ import."""

    def test_pkgutil_discovery_registers_image(self) -> None:
        script = textwrap.dedent(
            """
            import importlib
            import pkgutil
            import shutil
            import sys
            import tempfile
            from pathlib import Path

            tmp = Path(tempfile.mkdtemp())
            pkg_dir = tmp / "flowsint_types"
            pkg_dir.mkdir()
            (pkg_dir / "flowsint_base.py").write_text(
                "from typing import Optional\\n"
                "from pydantic import BaseModel, ConfigDict\\n"
                "class FlowsintType(BaseModel):\\n"
                "    model_config = ConfigDict(extra='allow')\\n"
                "    nodeLabel: Optional[str] = None\\n"
            )
            (pkg_dir / "registry.py").write_text(
                "import importlib, pkgutil\\n"
                "TYPE_REGISTRY = {}\\n"
                "def flowsint_type(cls):\\n"
                "    TYPE_REGISTRY[cls.__name__] = cls\\n"
                "    TYPE_REGISTRY[cls.__name__.lower()] = cls\\n"
                "    return cls\\n"
                "def load_all_types():\\n"
                "    pkg = importlib.import_module('flowsint_types')\\n"
                "    for mod in pkgutil.iter_modules(pkg.__path__):\\n"
                "        importlib.import_module(f'flowsint_types.{mod.name}')\\n"
            )
            (pkg_dir / "__init__.py").write_text(
                "from .flowsint_base import FlowsintType\\n"
                "from .registry import TYPE_REGISTRY, flowsint_type, load_all_types\\n"
                "load_all_types()\\n"
            )
            shutil.copy(sys.argv[1], pkg_dir / "image.py")
            sys.path.insert(0, str(tmp))
            import flowsint_types
            assert "image" in flowsint_types.TYPE_REGISTRY, flowsint_types.TYPE_REGISTRY
            cls = flowsint_types.TYPE_REGISTRY["image"]
            img = cls(url="https://example.com/x.jpg", phash="abcdef012345")
            assert img.nodeLabel == "x.jpg [abcdef01]", img.nodeLabel
            print("DISCOVERY-OK")
            """
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(IMAGE_PY)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(
            result.returncode, 0,
            f"discovery subprocess failed:\n{result.stdout}\n{result.stderr}",
        )
        self.assertIn("DISCOVERY-OK", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
