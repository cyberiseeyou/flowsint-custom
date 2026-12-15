"""Stub harness for unit-testing enrichers outside the Flowsint tree.

Installs lightweight stand-ins for flowsint_types, flowsint_core's
Enricher base and Logger, and the flowsint_enrichers package (the
real osint_common/osint_policy/host_api_client modules loaded from
this repo), so each enricher module can be imported and executed
with host-API and LLM calls mocked at the osint_common boundary.

The stub Enricher records create_node/create_relationship calls
instead of writing to Neo4j, mirroring the real base's contract:
execute() runs preprocess -> scan -> postprocess.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]


class StubType:
    """Generic FlowsintType stand-in: kwargs become attributes.

    Mirrors live pydantic required-field validation for types whose
    missing-field failures have bitten in production (Location
    requires address/city/state/zip/country — a missing country
    silently killed Wave 1/2 people-search enrichers live while
    stubbed tests passed, 2026-12-01).
    """

    _REQUIRED_FIELDS = {
        "Location": ("address", "city", "state", "zip", "country"),
        "Image": ("url",),
    }

    def __init__(self, **kwargs: Any) -> None:
        required = self._REQUIRED_FIELDS.get(type(self).__name__, ())
        missing = [field for field in required if field not in kwargs]
        if missing:
            raise ValueError(
                f"{type(self).__name__} missing required field(s): {missing}"
            )
        self.__dict__.update(kwargs)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return None

    def model_dump(self, mode: str | None = None, **_kw: Any) -> Dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_string(cls, value: str) -> "StubType":
        value = (value or "").strip()
        if cls.__name__ == "Individual":
            parts = value.split()
            return cls(
                full_name=value,
                first_name=parts[0] if parts else "",
                last_name=parts[-1] if len(parts) > 1 else "",
                middle_name=" ".join(parts[1:-1]) if len(parts) > 2 else "",
            )
        if cls.__name__ == "Location":
            return cls(address=value, city="", state="", zip="", country="")
        if cls.__name__ == "Phone":
            return cls(number=value)
        if cls.__name__ == "Email":
            return cls(email=value)
        if cls.__name__ == "Username":
            return cls(username=value)
        return cls(name=value)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"{type(self).__name__}({self.__dict__!r})"


def _make_type(name: str) -> type:
    return type(name, (StubType,), {})


TYPE_NAMES = [
    "Individual", "Phone", "Email", "Location", "Username", "Website",
    "CourtCase", "Document", "SocialAccount", "License", "Organization",
    "Image",
]


class StubGraphService:
    """Graph service stand-in for enrichers that read the sketch graph."""

    def query(self, cypher: str, params: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
        return [
            {"props": {"number": "8125550100"}, "type": ["Phone"], "rel": "HAS_PHONE"},
            {"props": {"address": "1 Main St"}, "type": ["Location"], "rel": "LIVES_AT"},
        ]

    def get_sketch_graph(self) -> Any:
        return types.SimpleNamespace(nodes=[], edges=[])


class StubEnricher:
    """Recording stand-in for flowsint_core's Enricher base."""

    InputType = StubType
    OutputType = StubType
    # Mirrors the real base: enrichers set this to an incomplete
    # outcome dict; None means a normal succeeded close.
    _job_outcome = None

    def __init__(
        self,
        sketch_id: str | None = None,
        scan_id: str | None = None,
        params_schema: Any = None,
        vault: Any = None,
        params: Dict[str, Any] | None = None,
        graph_service: Any = None,
    ) -> None:
        self.sketch_id = sketch_id or "test-sketch"
        self.scan_id = scan_id or "test-scan"
        self.vault = vault
        self.params = params or {}
        self._graph_service = graph_service or StubGraphService()
        self.created_nodes: List[Any] = []
        self.created_relationships: List[Dict[str, Any]] = []
        self.graph_messages: List[str] = []

    def get_secret(self, key_name: str, default: Any = None) -> Any:
        """Mirror the real base: secrets resolve from params."""
        value = self.params.get(key_name, default)
        return value if value is not None else default

    def create_node(self, node_obj: Any) -> None:
        self.created_nodes.append(node_obj)

    def create_relationship(
        self,
        from_obj: Any,
        to_obj: Any,
        rel_label: str = "IS_RELATED_TO",
        properties: Dict[str, Any] | None = None,
    ) -> None:
        self.created_relationships.append(
            {"from": from_obj, "to": to_obj, "label": rel_label,
             "properties": properties or {}}
        )

    def log_graph_message(self, message: str) -> None:
        self.graph_messages.append(message)

    def record_direct_fetch(
        self, url: str, source: str | None = None, verified: bool = False
    ) -> None:
        """Mirror the real base's direct-fetch audit recording."""
        events = getattr(self, "_direct_fetch_events", None)
        if events is None:
            events = []
            self._direct_fetch_events = events
        events.append({
            "direct_fetch": True, "url": url,
            "source": source, "verified": bool(verified),
        })

    # Primary-value attributes per stub type, mirroring the real
    # base's empty-primary partition (enricher_base.execute).
    _PRIMARY_ATTRS = {
        "Username": ("value", "username"),
        "Email": ("email", "value"),
        "Phone": ("number", "value"),
        "Location": ("address",),
        "Individual": ("full_name",),
        "Document": ("title",),
        "Image": ("url",),
    }

    def _stub_primary_value(self, item: Any) -> Any:
        """Primary value of a stub input (str/dict/object safe)."""
        if isinstance(item, str):
            return item
        attrs = self._PRIMARY_ATTRS.get(type(self).InputType.__name__, ())
        if not attrs:
            # Unmapped input type: mirror the real base's
            # no-primary-field pass-through.
            return "usable"
        if isinstance(item, dict):
            props = item.get("nodeProperties") or item
            for attr in attrs:
                if props.get(attr):
                    return props.get(attr)
            return None
        for attr in attrs:
            value = item.__dict__.get(attr)
            if value:
                return value
        if type(self).InputType.__name__ == "Individual":
            parts = [
                str(item.__dict__.get(part) or "").strip()
                for part in ("first_name", "middle_name", "last_name")
            ]
            joined = " ".join(part for part in parts if part)
            if joined:
                return joined
        return None

    async def execute(self, values: List[Any]) -> List[Any]:
        data = self.preprocess(values)
        usable = [
            item for item in data
            if str(self._stub_primary_value(item) or "").strip()
        ]
        dropped = len(data) - len(usable)
        if not usable:
            reasons = []
            if not values:
                reasons.append("no input nodes were provided")
            if dropped:
                reasons.append(
                    f"{dropped} input node(s) had an empty primary value"
                )
            if not reasons:
                reasons.append(
                    "no valid input nodes remained after preprocessing"
                )
            self._job_outcome = {
                "status": "incomplete",
                "reason": (
                    f"enricher {type(self).name()} did not run: "
                    + "; ".join(reasons)
                ),
                "sources_checked": [],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
            return []
        results = await self.scan(usable)
        processed = self.postprocess(results, usable)
        # Mirror the real base: fold direct-fetch events into the
        # job outcome when the enricher set one.
        events = getattr(self, "_direct_fetch_events", None) or []
        if events and isinstance(self._job_outcome, dict):
            self._job_outcome.setdefault("direct_fetch", True)
            self._job_outcome.setdefault("direct_url", events[-1].get("url"))
            self._job_outcome.setdefault("direct_fetch_events", events)
        elif events:
            self._job_outcome = {
                "status": "succeeded",
                "direct_fetch": True,
                "direct_url": events[-1].get("url"),
                "direct_fetch_events": events,
            }
        return processed


class _Logger:
    @staticmethod
    def info(*_a: Any, **_k: Any) -> None:
        pass

    @staticmethod
    def error(*_a: Any, **_k: Any) -> None:
        pass

    @staticmethod
    def warning(*_a: Any, **_k: Any) -> None:
        pass


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_INSTALLED_HANDLES: Optional[Dict[str, Any]] = None


def install_stubs() -> Dict[str, Any]:
    """Install stub packages; returns handles for test patching.

    Idempotent: the stub type classes are created once so class
    identity stays stable across test modules (enrichers isinstance
    -check against them). Repeat calls only re-point sys.modules
    at the harness modules, undoing replacements by other test
    files that install their own stubs.
    """
    global _INSTALLED_HANDLES
    if _INSTALLED_HANDLES is not None:
        for name, module in _INSTALLED_HANDLES["_modules"].items():
            sys.modules[name] = module
        return _INSTALLED_HANDLES

    # flowsint_types
    types_mod = types.ModuleType("flowsint_types")
    type_classes = {}
    for name in TYPE_NAMES:
        cls = _make_type(name)
        type_classes[name] = cls
        setattr(types_mod, name, cls)
    types_mod.FlowsintType = StubType
    sys.modules["flowsint_types"] = types_mod

    # flowsint_core.core.enricher_base + logger
    core = types.ModuleType("flowsint_core")
    # Real __path__ so co-collected tests can still import real
    # submodules (services.address_verdict etc.); the stub modules
    # registered below shadow only enricher_base/logger.
    core.__path__ = [str(ROOT / "flowsint-core" / "src" / "flowsint_core")]
    core_pkg = types.ModuleType("flowsint_core.core")
    core_pkg.__path__ = [
        str(ROOT / "flowsint-core" / "src" / "flowsint_core" / "core")
    ]
    core.core = core_pkg
    base_mod = types.ModuleType("flowsint_core.core.enricher_base")
    base_mod.Enricher = StubEnricher
    logger_mod = types.ModuleType("flowsint_core.core.logger")
    logger_mod.Logger = _Logger
    sys.modules["flowsint_core"] = core
    sys.modules["flowsint_core.core"] = core_pkg
    sys.modules["flowsint_core.core.enricher_base"] = base_mod
    sys.modules["flowsint_core.core.logger"] = logger_mod
    # Real core source_url module (pure stdlib): osint_common's
    # URL helpers delegate to it, so tests exercise production
    # logic rather than a stub.
    source_url_mod = _load_module(
        "flowsint_core.core.source_url",
        ROOT / "docker" / "patches" / "collections" / "flowsint-core"
        / "src" / "flowsint_core" / "core" / "source_url.py",
    )
    core_pkg.source_url = source_url_mod

    # flowsint_enrichers package with the real helper modules
    pkg = types.ModuleType("flowsint_enrichers")
    # Real __path__: stub-registered helpers win via sys.modules,
    # other submodules (usps_address, location.*) resolve to the
    # production package for co-collected tests.
    pkg.__path__ = [
        str(ROOT / "flowsint-enrichers" / "src" / "flowsint_enrichers")
    ]
    sys.modules["flowsint_enrichers"] = pkg
    registry = types.ModuleType("flowsint_enrichers.registry")
    registry.flowsint_enricher = lambda cls: cls
    sys.modules["flowsint_enrichers.registry"] = registry
    osint_policy = _load_module(
        "flowsint_enrichers.osint_policy", ROOT / "enrichers" / "osint_policy.py"
    )
    host_api_client = _load_module(
        "flowsint_enrichers.host_api_client",
        ROOT / "enrichers" / "host_api_client.py",
    )
    partial_identifiers = _load_module(
        "flowsint_enrichers.partial_identifiers",
        ROOT / "enrichers" / "partial_identifiers.py",
    )
    temporal_relevance = _load_module(
        "flowsint_enrichers.temporal_relevance",
        ROOT / "enrichers" / "temporal_relevance.py",
    )
    osint_common = _load_module(
        "flowsint_enrichers.osint_common", ROOT / "enrichers" / "osint_common.py"
    )
    report_builder = _load_module(
        "flowsint_enrichers.report_builder",
        ROOT / "enrichers" / "report_builder.py",
    )
    geocoding = _load_module(
        "flowsint_enrichers.geocoding",
        ROOT / "enrichers" / "geocoding.py",
    )
    parcel_indiana = _load_module(
        "flowsint_enrichers.parcel_indiana",
        ROOT / "enrichers" / "parcel_indiana.py",
    )
    _INSTALLED_HANDLES = {
        "types": type_classes,
        "osint_common": osint_common,
        "osint_policy": osint_policy,
        "host_api_client": host_api_client,
        "report_builder": report_builder,
        "geocoding": geocoding,
        "parcel_indiana": parcel_indiana,
        "partial_identifiers": partial_identifiers,
        "temporal_relevance": temporal_relevance,
        "_modules": {
            "flowsint_types": types_mod,
            "flowsint_core": core,
            "flowsint_core.core": core_pkg,
            "flowsint_core.core.enricher_base": base_mod,
            "flowsint_core.core.logger": logger_mod,
            "flowsint_core.core.source_url": source_url_mod,
            "flowsint_enrichers": pkg,
            "flowsint_enrichers.registry": registry,
            "flowsint_enrichers.osint_policy": osint_policy,
            "flowsint_enrichers.host_api_client": host_api_client,
            "flowsint_enrichers.partial_identifiers": partial_identifiers,
            "flowsint_enrichers.temporal_relevance": temporal_relevance,
            "flowsint_enrichers.osint_common": osint_common,
            "flowsint_enrichers.report_builder": report_builder,
            "flowsint_enrichers.geocoding": geocoding,
            "flowsint_enrichers.parcel_indiana": parcel_indiana,
        },
    }
    return _INSTALLED_HANDLES


def load_enricher(relative_path: str):
    """Load one enricher module by repo-relative path; return its class."""
    install_stubs()  # restore harness modules if another test file replaced them
    # location_to_beacon imports helpers from the deployed package path
    # flowsint_enrichers.individual.to_beacon; alias the repo module.
    if "flowsint_enrichers.individual.to_beacon" not in sys.modules:
        if "flowsint_enrichers.individual" not in sys.modules:
            individual_pkg = types.ModuleType(
                "flowsint_enrichers.individual"
            )
            individual_pkg.__path__ = [str(
                ROOT / "flowsint-enrichers" / "src"
                / "flowsint_enrichers" / "individual"
            )]
            sys.modules["flowsint_enrichers.individual"] = individual_pkg
        _load_module(
            "flowsint_enrichers.individual.to_beacon",
            ROOT / "enrichers" / "individual" / "individual_to_beacon.py",
        )
    # location_to_imagery imports the geocode enricher's apply
    # helper from the deployed package path; alias it the same way.
    # Indiana parcel enrichers import the Beacon helpers and the
    # location parcel enricher by their deployed package paths.
    if "flowsint_enrichers.individual.individual_to_beacon" not in sys.modules:
        if "flowsint_enrichers.individual" not in sys.modules:
            individual_pkg = types.ModuleType(
                "flowsint_enrichers.individual"
            )
            individual_pkg.__path__ = [str(
                ROOT / "flowsint-enrichers" / "src"
                / "flowsint_enrichers" / "individual"
            )]
            sys.modules["flowsint_enrichers.individual"] = individual_pkg
        _load_module(
            "flowsint_enrichers.individual.individual_to_beacon",
            ROOT / "enrichers" / "individual" / "individual_to_beacon.py",
        )
    if "flowsint_enrichers.location.location_to_indiana_parcel" not in sys.modules:
        if "flowsint_enrichers.location" not in sys.modules:
            location_pkg = types.ModuleType("flowsint_enrichers.location")
            location_pkg.__path__ = [str(
                ROOT / "flowsint-enrichers" / "src"
                / "flowsint_enrichers" / "location"
            )]
            sys.modules["flowsint_enrichers.location"] = location_pkg
        _load_module(
            "flowsint_enrichers.location.location_to_indiana_parcel",
            ROOT / "enrichers" / "location" / "location_to_indiana_parcel.py",
        )
    if "flowsint_enrichers.location.location_to_geocode" not in sys.modules:
        if "flowsint_enrichers.location" not in sys.modules:
            location_pkg = types.ModuleType("flowsint_enrichers.location")
            location_pkg.__path__ = [str(
                ROOT / "flowsint-enrichers" / "src"
                / "flowsint_enrichers" / "location"
            )]
            sys.modules["flowsint_enrichers.location"] = location_pkg
        _load_module(
            "flowsint_enrichers.location.location_to_geocode",
            ROOT / "enrichers" / "location" / "location_to_geocode.py",
        )
    path = ROOT / relative_path
    module_name = "test_enricher_" + path.stem
    module = _load_module(module_name, path)
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, StubEnricher) \
                and value is not StubEnricher \
                and value.__module__ == module_name:
            return value
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, StubEnricher) \
                and value is not StubEnricher:
            return value
    raise AssertionError(f"no enricher class in {relative_path}")
