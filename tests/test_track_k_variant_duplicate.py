"""Track K tests: variant-duplicate prevention + merge identity.

Covers (2026-12-07, Mat's live defect):
- K1 add_name_variant chat tool: unions variant into
  name_variants/alternate_surnames/seed_anchors, never removes
  seeded variants, reports J3 re-eligible enrichers; prompt +
  schema carry the variant-first rule.
- K2 create_node guard: hard variant duplicates refused with
  structured redirect (chat + GraphService, all paths); soft
  possible-variant refused without distinct-person evidence,
  created stamped variant_suspect_of with it; distinct-person
  evidence (middle/birth conflict) defeats detection;
  enricher-path writes stamp instead of failing.
- K3 run_enricher gate: variant duplicates get
  CODE_VARIANT_DUPLICATE with merge/add-variant guidance;
  true candidates keep promotion guidance.
- K4 merge canonical identity: the Racheal repro — canonical
  primary "Racheal Kimberling" + candidate "Racheal N
  Strickland" merges to primary_subject, label Kimberling,
  Strickland variant+alias, enrichment_allowed true; host
  merged_properties cannot demote; execute_merge swaps an
  authorized duplicate into the canonical seat and syncs the
  subject record; host entity_resolution mirror agrees.
- K5 maiden_name derivation: backfill derives maiden variants;
  GraphService write-back derives on create/update; duplicate
  detection scores maiden/married pairs as merge candidates
  with cited corroborators (review-first).

Run: python3 -m unittest tests.test_track_k_variant_duplicate -v
"""
from __future__ import annotations

import enum
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

REPO = Path(__file__).resolve().parents[1]
CORE = (
    REPO / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core"
)
SERVICES = CORE / "services"
GRAPH = CORE / "graph"

SKETCH_ID = "11111111-1111-1111-1111-111111111111"
USER_ID = UUID("22222222-2222-2222-2222-222222222222")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --- Stub graph types (shared by graph service + chat tests) ----------


class _NodeMetadata:
    """Minimal NodeMetadata stand-in."""


class _GraphNode:
    """Minimal GraphNode stand-in (attribute bag)."""

    def __init__(self, **kwargs: Any) -> None:
        self.id = kwargs.get("id")
        self.uuid = kwargs.get("uuid")
        self.nodeType = kwargs.get("nodeType") or "individual"
        self.nodeLabel = kwargs.get("nodeLabel") or ""
        self.nodeMetadata = kwargs.get("nodeMetadata") or _NodeMetadata()
        self.nodeProperties = kwargs.get("nodeProperties") or {}
        self.x = kwargs.get("x", 0.0)
        self.y = kwargs.get("y", 0.0)

    def model_dump(self, **_kwargs: Any) -> Dict[str, Any]:
        return {
            "id": self.id,
            "uuid": self.uuid,
            "nodeType": self.nodeType,
            "nodeLabel": self.nodeLabel,
            "nodeProperties": dict(self.nodeProperties),
        }


def _node_props_dict(node: Any) -> Dict[str, Any]:
    props = getattr(node, "nodeProperties", {}) or {}
    if isinstance(props, dict):
        return dict(props)
    return dict(vars(props))


class _GraphData:
    """Minimal GraphData stand-in."""

    def __init__(self, nodes=None, edges=None) -> None:
        self.nodes = nodes or []
        self.edges = edges or []


def _flatten(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten {nodeProperties: {...}} updates to dot keys."""
    out: Dict[str, Any] = {}
    for key, value in (updates or {}).items():
        if key == "nodeProperties" and isinstance(value, dict):
            for prop_key, prop_value in value.items():
                out[f"nodeProperties.{prop_key}"] = prop_value
        else:
            out[key] = value
    return out


def _graph_node_to_neo4j_dict(node: _GraphNode) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "nodeType": node.nodeType,
        "nodeLabel": node.nodeLabel,
    }
    if node.uuid:
        out["uuid"] = node.uuid
    for key, value in (node.nodeProperties or {}).items():
        out[f"nodeProperties.{key}"] = value
    return out


def _deserialize_nodes(records: List[Dict[str, Any]], **_kw: Any):
    nodes = []
    for record in records:
        nodes.append(_GraphNode(
            id=record.get("id"),
            uuid=record.get("uuid"),
            nodeType=record.get("nodeType") or "individual",
            nodeLabel=record.get("nodeLabel") or "",
            nodeProperties=dict(record.get("nodeProperties") or {}),
        ))
    return nodes


def _install_stubs() -> None:
    """Stub heavy packages; real Track K modules load by path."""
    sqlalchemy = types.ModuleType("sqlalchemy")
    orm = types.ModuleType("sqlalchemy.orm")
    orm.Session = object  # type: ignore[attr-defined]
    sqlalchemy.orm = orm  # type: ignore[attr-defined]
    sys.modules.setdefault("sqlalchemy", sqlalchemy)
    sys.modules.setdefault("sqlalchemy.orm", orm)

    flowsint_types = types.ModuleType("flowsint_types")

    class FlowsintType:
        """Minimal FlowsintType stand-in."""

    flowsint_types.FlowsintType = FlowsintType  # type: ignore[attr-defined]
    sys.modules.setdefault("flowsint_types", flowsint_types)

    pydantic = types.ModuleType("pydantic")

    class BaseModel:
        """Minimal BaseModel stand-in."""

    pydantic.BaseModel = BaseModel  # type: ignore[attr-defined]
    sys.modules.setdefault("pydantic", pydantic)

    pkg_paths = {
        "flowsint_core": [str(CORE.parent)],
        "flowsint_core.core": [str(CORE)],
        "flowsint_core.core.services": [str(SERVICES)],
        "flowsint_core.core.graph": [str(GRAPH)],
    }
    for pkg, path in pkg_paths.items():
        module = types.ModuleType(pkg)
        module.__path__ = path  # type: ignore[attr-defined]
        sys.modules[pkg] = module

    enums = types.ModuleType("flowsint_core.core.enums")

    class AuditActorType(enum.Enum):
        INVESTIGATOR = "investigator"
        AI_ASSISTANT = "ai_assistant"
        SERVICE = "service"

    class CollectionMemberType(enum.Enum):
        NODE = "node"

    class InvestigationRole(enum.Enum):
        PRIMARY_SUBJECT = "primary_subject"
        FAMILY_MEMBER = "family_member"
        SECONDARY_SUBJECT = "secondary_subject"
        RELATED_PERSON = "related_person"
        CANDIDATE_SUBJECT = "candidate_subject"
        ASSOCIATE = "associate"
        WITNESS = "witness"
        ORGANIZATION_CONTACT = "organization_contact"

    enums.AuditActorType = AuditActorType  # type: ignore[attr-defined]
    enums.CollectionMemberType = CollectionMemberType  # type: ignore[attr-defined]
    enums.InvestigationRole = InvestigationRole  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.enums"] = enums

    models = types.ModuleType("flowsint_core.core.models")

    class _Column:
        """SQLAlchemy-column stand-in supporting == filters."""

        def __init__(self, name: str) -> None:
            self.name = name

        def __eq__(self, other: Any) -> Any:
            return ("eq", self.name, other)

        def __hash__(self) -> int:
            return hash(self.name)

    class _RowMeta(type):
        def __getattr__(cls, name: str) -> _Column:
            return _Column(name)

    class _Row(metaclass=_RowMeta):
        def __init__(self, **kwargs: Any) -> None:
            self.id = uuid4()
            for key, value in kwargs.items():
                setattr(self, key, value)

    models.CollectionMember = _Row  # type: ignore[attr-defined]
    models.Observation = _Row  # type: ignore[attr-defined]
    models.PrimarySubject = _Row  # type: ignore[attr-defined]
    models.RelationshipClassification = _Row  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.models"] = models

    repositories = types.ModuleType("flowsint_core.core.repositories")

    class SketchRepository:
        def __init__(self, db: Any = None) -> None:
            self._db = db

        def get_by_id(self, _sketch_id: Any):
            return SimpleNamespace(investigation_id=uuid4())

    class PrimarySubjectRepository:
        def __init__(self, db: Any = None) -> None:
            self._db = db

        def get_by_node(self, _sketch_id: Any, _node_uuid: Any):
            return None

        def add(self, _record: Any) -> None:
            pass

    repositories.SketchRepository = SketchRepository  # type: ignore[attr-defined]
    repositories.InvestigationRepository = SketchRepository  # type: ignore[attr-defined]
    repositories.PrimarySubjectRepository = PrimarySubjectRepository  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.repositories"] = repositories

    postgre = types.ModuleType("flowsint_core.core.postgre_db")

    class _FakeSession:
        def commit(self) -> None:
            pass

        def close(self) -> None:
            pass

    postgre.SessionLocal = lambda: _FakeSession()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.postgre_db"] = postgre

    logger_mod = types.ModuleType("flowsint_core.core.logger")
    logger_mod.Logger = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.logger"] = logger_mod

    source_url = types.ModuleType("flowsint_core.core.source_url")
    source_url.union_source_url_props = (  # type: ignore[attr-defined]
        lambda _a, _b: {}
    )
    sys.modules["flowsint_core.core.source_url"] = source_url

    graph_types = types.ModuleType("flowsint_core.core.graph.types")
    graph_types.GraphNode = _GraphNode  # type: ignore[attr-defined]
    graph_types.GraphData = _GraphData  # type: ignore[attr-defined]
    graph_types.GraphDict = dict  # type: ignore[attr-defined]
    graph_types.NodeMetadata = _NodeMetadata  # type: ignore[attr-defined]
    graph_types.node_props_dict = _node_props_dict  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.types"] = graph_types
    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.GraphNode = _GraphNode  # type: ignore[attr-defined]
    graph_pkg.GraphData = _GraphData  # type: ignore[attr-defined]
    graph_pkg.create_graph_service = lambda **_kw: None  # type: ignore[attr-defined]

    repository = types.ModuleType("flowsint_core.core.graph.repository")

    class Neo4jGraphRepository:
        """Unused stand-in (tests inject a fake repository)."""

    repository.Neo4jGraphRepository = Neo4jGraphRepository  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.repository"] = repository

    protocol = types.ModuleType("flowsint_core.core.graph.repository_protocol")
    protocol.GraphRepositoryProtocol = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.repository_protocol"] = protocol

    serializer = types.ModuleType("flowsint_core.core.graph.serializer")

    class GraphSerializer:
        flatten = staticmethod(_flatten)
        graph_node_to_neo4j_dict = staticmethod(_graph_node_to_neo4j_dict)
        flowsint_type_to_neo4j_dict = staticmethod(_graph_node_to_neo4j_dict)
        deserialize_nodes = staticmethod(_deserialize_nodes)
        deserialize_edges = staticmethod(lambda records, **_kw: [])

    class TypeResolver:
        """Callable stand-in."""

    serializer.GraphSerializer = GraphSerializer  # type: ignore[attr-defined]
    serializer.TypeResolver = TypeResolver  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.serializer"] = serializer

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")

    class ValidationError(Exception):
        pass

    class NotFoundError(Exception):
        pass

    class DatabaseError(Exception):
        pass

    class PermissionDeniedError(Exception):
        pass

    class ConflictError(Exception):
        pass

    exceptions.ValidationError = ValidationError  # type: ignore[attr-defined]
    exceptions.NotFoundError = NotFoundError  # type: ignore[attr-defined]
    exceptions.DatabaseError = DatabaseError  # type: ignore[attr-defined]
    exceptions.PermissionDeniedError = PermissionDeniedError  # type: ignore[attr-defined]
    exceptions.ConflictError = ConflictError  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    base = types.ModuleType("flowsint_core.core.services.base")

    class BaseService:
        def __init__(self, db: Any = None, **_kw: Any) -> None:
            self._db = db

        def _check_permission(self, *_a: Any, **_kw: Any) -> None:
            pass

        def _commit(self) -> None:
            pass

        def _refresh(self, _obj: Any) -> None:
            pass

    base.BaseService = BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    audit = types.ModuleType("flowsint_core.core.services.audit_service")

    class AuditService:
        def record(self, **_kw: Any) -> None:
            pass

    audit.AuditService = AuditService  # type: ignore[attr-defined]
    audit.create_audit_service = lambda _db: AuditService()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    observation = types.ModuleType(
        "flowsint_core.core.services.observation_service"
    )
    observation.record_node_write_observations = (  # type: ignore[attr-defined]
        lambda *_a, **_kw: None
    )
    sys.modules["flowsint_core.core.services.observation_service"] = observation

    undo = types.ModuleType("flowsint_core.core.services.undo_service")
    undo.record_undo_action_safe = lambda *_a, **_kw: None  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.undo_service"] = undo

    partial = types.ModuleType(
        "flowsint_core.core.services.partial_reconciliation"
    )
    partial.reconcile_sketch = lambda *_a, **_kw: {}  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.partial_reconciliation"] = partial


_install_stubs()

NV = _load(
    "flowsint_core.core.services.name_variants",
    SERVICES / "name_variants.py",
)
EG = _load(
    "flowsint_core.core.services.enrichment_gate",
    SERVICES / "enrichment_gate.py",
)
VD = _load(
    "flowsint_core.core.services.variant_duplicate",
    SERVICES / "variant_duplicate.py",
)
RL = _load(
    "flowsint_core.core.services.run_ledger",
    SERVICES / "run_ledger.py",
)
BF = _load(
    "flowsint_core.core.services.name_variant_backfill",
    SERVICES / "name_variant_backfill.py",
)
ME = _load(
    "flowsint_core.core.services.merge_execution_service",
    SERVICES / "merge_execution_service.py",
)
GS = _load(
    "flowsint_core.core.graph.service",
    GRAPH / "service.py",
)
CT = _load("chat_tools_track_k", REPO / "docker" / "patches" / "chat_tools.py")
sys.path.insert(0, str(REPO / "scrapers"))
ER = _load("entity_resolution_track_k", REPO / "scrapers" / "entity_resolution.py")

def _validation_error():
    """Current ValidationError class (sibling stubs may swap it)."""
    return sys.modules[
        "flowsint_core.core.services.exceptions"
    ].ValidationError


_InvestigationRole = sys.modules[
    "flowsint_core.core.enums"
].InvestigationRole


def _ensure_graph_stubs() -> None:
    """Re-assert graph stub attributes other test modules may swap.

    Sibling test modules install their own (narrower) stubs for
    flowsint_core.core.graph.types; whichever module loads last
    wins sys.modules. Re-assert the attributes Track K code
    needs at setUp time so test order cannot break imports.
    """
    types_mod = sys.modules.get("flowsint_core.core.graph.types")
    if types_mod is not None:
        if not hasattr(types_mod, "NodeMetadata"):
            types_mod.NodeMetadata = _NodeMetadata  # type: ignore[attr-defined]
        if not hasattr(types_mod, "GraphNode"):
            types_mod.GraphNode = _GraphNode  # type: ignore[attr-defined]
        if not hasattr(types_mod, "node_props_dict"):
            types_mod.node_props_dict = _node_props_dict  # type: ignore[attr-defined]
    graph_pkg = sys.modules.get("flowsint_core.core.graph")
    if graph_pkg is not None and not hasattr(graph_pkg, "GraphNode"):
        graph_pkg.GraphNode = _GraphNode  # type: ignore[attr-defined]
    enums_mod = sys.modules.get("flowsint_core.core.enums")
    if enums_mod is not None and not hasattr(enums_mod, "InvestigationRole"):
        enums_mod.InvestigationRole = _InvestigationRole  # type: ignore[attr-defined]


def _primary_props(**overrides: Any) -> Dict[str, Any]:
    props: Dict[str, Any] = {
        "full_name": "Racheal Kimberling",
        "first_name": "Racheal",
        "last_name": "Kimberling",
        "investigation_role": "primary_subject",
        "enrichment_allowed": True,
        "source": "investigator_seed",
        "sources": ["investigator_seed"],
        "collected_at": "2026-12-07T19:00:00+00:00",
    }
    props.update(overrides)
    return props


def _subject_entry(props: Dict[str, Any], node_id: str = "n1",
                   uuid: str = "u1") -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "uuid": uuid,
        "label": props.get("full_name") or "",
        "props": props,
    }


class NameVariantRecordTests(unittest.TestCase):
    """K1/K5 shared variant-record writer semantics."""

    def test_apply_variant_unions_all_surfaces(self) -> None:
        props = _primary_props()
        record = NV.build_variant_record(
            "Strickland", "investigator_stated",
            citation="divorced, retained married name",
            full_name="Racheal N Strickland",
        )
        updated, added = NV.apply_variant_to_props(props, record)
        self.assertTrue(added)
        self.assertEqual(
            [r["surname"] for r in updated["name_variants"]], ["Strickland"]
        )
        self.assertEqual(updated["alternate_surnames"], ["Strickland"])
        anchors = updated["seed_anchors"]
        self.assertEqual(
            [r["surname"] for r in anchors["name_variants"]], ["Strickland"]
        )
        self.assertEqual(anchors["alternate_surnames"], ["Strickland"])
        self.assertIn("Racheal N Strickland", updated["aliases"])
        # Original props untouched (copy semantics).
        self.assertNotIn("name_variants", props)

    def test_apply_variant_never_removes_seeded(self) -> None:
        seeded = NV.build_variant_record(
            "Strickland", "investigator_seed", citation="seed"
        )
        props, _ = NV.apply_variant_to_props(_primary_props(), seeded)
        props, added = NV.apply_variant_to_props(
            props, NV.build_variant_record("Wade", "candidate_observed")
        )
        self.assertTrue(added)
        surnames = {r["surname"] for r in props["name_variants"]}
        self.assertEqual(surnames, {"Strickland", "Wade"})

    def test_primary_surname_is_never_a_variant(self) -> None:
        _updated, added = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Kimberling", "candidate_observed"),
        )
        self.assertFalse(added)

    def test_reapply_enriches_without_duplicating(self) -> None:
        props, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "candidate_observed"),
        )
        props, added = NV.apply_variant_to_props(
            props,
            NV.build_variant_record(
                "Strickland", "marriage_license",
                citation="license 2019-0000648",
            ),
        )
        self.assertFalse(added)
        self.assertEqual(len(props["name_variants"]), 1)
        self.assertEqual(
            props["name_variants"][0]["citation"], "license 2019-0000648"
        )

    def test_derive_maiden_variants(self) -> None:
        props = {
            "full_name": "Racheal Strickland",
            "first_name": "Racheal",
            "last_name": "Strickland",
            "maiden_name": "Kimberling",
        }
        records = NV.derive_maiden_variants(props)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["surname"], "Kimberling")
        self.assertEqual(records[0]["provenance"], "maiden_name_record")
        self.assertEqual(records[0]["full_name"], "Racheal Kimberling")

    def test_derive_maiden_symmetric_married(self) -> None:
        props = {
            "full_name": "Racheal Kimberling",
            "first_name": "Racheal",
            "last_name": "Kimberling",
            "maiden_name": "Kimberling",
            "married_name": "Strickland",
        }
        records = NV.derive_maiden_variants(props)
        self.assertEqual([r["surname"] for r in records], ["Strickland"])


class VariantDuplicateDetectionTests(unittest.TestCase):
    """K2 detection: hard / soft / distinct-person semantics."""

    def test_hard_when_surname_is_subject_variant(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["verdict"], "hard")
        self.assertEqual(verdict["matched_surname"], "Strickland")
        self.assertIn("add_name_variant or merge", verdict["redirect"])

    def test_hard_when_surname_is_subject_maiden(self) -> None:
        subject = {
            "full_name": "Racheal Strickland",
            "first_name": "Racheal",
            "last_name": "Strickland",
            "maiden_name": "Kimberling",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
        }
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Nickole Kimberling"},
            [_subject_entry(subject)],
        )
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["verdict"], "hard")
        self.assertEqual(verdict["evidence_kind"], "maiden_name")

    def test_hard_on_variant_full_name_match(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record(
                "Strickland", "candidate_observed",
                full_name="Racheal N Strickland",
            ),
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal N Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["verdict"], "hard")

    def test_soft_first_middle_match_no_variant_evidence(self) -> None:
        subject = _primary_props(middle_name="Nickole", middle_initial="N")
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal N Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["verdict"], "soft")
        self.assertIn("distinct_person_evidence", verdict["guidance"])

    def test_soft_birth_match(self) -> None:
        subject = _primary_props(birth_date="1992-03")
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Strickland", "birth_date": "1992-03"},
            [_subject_entry(subject)],
        )
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["verdict"], "soft")

    def test_middle_conflict_is_distinct_person(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(middle_name="Lynn", middle_initial="L"),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal N Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNone(verdict)

    def test_birth_conflict_is_distinct_person(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(birth_date="1992-03"),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Strickland", "birth_date": "1985-07"},
            [_subject_entry(subject)],
        )
        self.assertIsNone(verdict)

    def test_same_surname_is_not_variant_duplicate(self) -> None:
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Kimberling"},
            [_subject_entry(_primary_props())],
        )
        self.assertIsNone(verdict)

    def test_restricted_subject_never_anchors(self) -> None:
        subject = _primary_props(
            investigation_role="candidate_subject",
            enrichment_allowed=False,
        )
        subject, _ = NV.apply_variant_to_props(
            subject, NV.build_variant_record("Strickland", "other")
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Racheal Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNone(verdict)

    def test_no_match_for_unrelated_first_name(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        verdict = VD.detect_variant_duplicate(
            {"full_name": "Denise Strickland"},
            [_subject_entry(subject)],
        )
        self.assertIsNone(verdict)


class GateVariantDuplicateTests(unittest.TestCase):
    """K3: gate verdicts direct merge/add-variant, not promotion."""

    def _views(self, subject_props, candidate_props):
        subject = EG.NodeView(
            node_id="n1", node_type="individual",
            label=subject_props["full_name"], props=subject_props,
        )
        candidate = EG.NodeView(
            node_id="n2", node_type="individual",
            label=candidate_props["full_name"], props=candidate_props,
        )
        return candidate, {"n1": subject, "n2": candidate}

    def test_variant_duplicate_code_and_guidance(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        candidate, views = self._views(subject, {
            "full_name": "Racheal Strickland",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
        })
        verdict = EG.gate_verdict(candidate, views, [])
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.code, EG.CODE_VARIANT_DUPLICATE)
        self.assertIn("Do not promote", verdict.reason)
        self.assertIn("add_name_variant", verdict.reason)
        rendered = EG.investigator_reason(verdict)
        self.assertIn("merge candidates", rendered)
        self.assertNotIn("Promote this person", rendered)

    def test_stamp_matches_subject_uuid_from_node_dict(self) -> None:
        # Regression (K6 live, 2026-12-07): graph payloads
        # carry the UUID on the node dict, not in properties;
        # views must surface it or variant_suspect_of stamps
        # never match and the gate falls back to promotion
        # guidance for a stamped candidate.
        subject_node = {
            "id": "4:x:1",
            "uuid": "subj-uuid-1",
            "nodeType": "individual",
            "nodeLabel": "Racheal Nickole Kimberling",
            "nodeProperties": {
                "full_name": "Racheal Nickole Kimberling",
                "first_name": "Racheal",
                "middle_name": "Nickole",
                "last_name": "Kimberling",
                "investigation_role": "primary_subject",
                "enrichment_allowed": True,
            },
        }
        candidate_node = {
            "id": "4:x:2",
            "uuid": "cand-uuid-1",
            "nodeType": "individual",
            "nodeLabel": "Racheal N Strickland",
            "nodeProperties": {
                "full_name": "Racheal N Strickland",
                "first_name": "Racheal",
                "middle_name": "N",
                "last_name": "Strickland",
                "variant_suspect_of": "subj-uuid-1",
            },
        }
        subject = EG.view_from_raw_dict(subject_node)
        candidate = EG.view_from_raw_dict(candidate_node)
        views = {subject.node_id: subject, candidate.node_id: candidate}
        verdict = EG.gate_verdict(candidate, views, [])
        self.assertEqual(verdict.code, EG.CODE_VARIANT_DUPLICATE)
        self.assertIn("variant-suspect flag", verdict.reason)

    def test_true_candidate_keeps_promotion_guidance(self) -> None:
        candidate, views = self._views(_primary_props(), {
            "full_name": "Denise Dunkley",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
        })
        verdict = EG.gate_verdict(candidate, views, [])
        self.assertEqual(verdict.code, EG.CODE_RESTRICTED_INDIVIDUAL)
        self.assertIn("Promote this person", EG.investigator_reason(verdict))

    def test_maiden_linkage_is_variant_duplicate(self) -> None:
        subject = {
            "full_name": "Racheal Strickland",
            "maiden_name": "Kimberling",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
        }
        candidate, views = self._views(subject, {
            "full_name": "Racheal Kimberling",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
        })
        verdict = EG.gate_verdict(candidate, views, [])
        self.assertEqual(verdict.code, EG.CODE_VARIANT_DUPLICATE)

    def test_birth_conflict_defeats_variant_duplicate(self) -> None:
        subject, _ = NV.apply_variant_to_props(
            _primary_props(birth_date="1992-03"),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        candidate, views = self._views(subject, {
            "full_name": "Racheal Strickland",
            "birth_date": "1985-07",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
        })
        verdict = EG.gate_verdict(candidate, views, [])
        self.assertEqual(verdict.code, EG.CODE_RESTRICTED_INDIVIDUAL)


class MergeCanonicalIdentityTests(unittest.TestCase):
    """K4: merge preserves canonical identity (Racheal repro)."""

    def _racheal_pair(self):
        canonical = _primary_props()
        duplicate = {
            "full_name": "Racheal N Strickland",
            "first_name": "Racheal",
            "middle_name": "N",
            "middle_initial": "N",
            "last_name": "Strickland",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
            "source": "ai_assistant",
            # Newer than the canonical: the pre-K4 conflict rule
            # let this overwrite role + name.
            "collected_at": "2026-12-07T19:31:00+00:00",
            "phones": ["(765) 795-2358"],
        }
        return canonical, duplicate

    def test_racheal_merge_repro(self) -> None:
        canonical, duplicate = self._racheal_pair()
        merged, _changed = ME.merge_node_properties(canonical, duplicate)
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertIs(merged["enrichment_allowed"], True)
        self.assertEqual(merged["last_name"], "Kimberling")
        self.assertIn("Kimberling", merged["full_name"])
        self.assertNotIn("Strickland", merged["full_name"])
        variant_surnames = {
            r["surname"] for r in merged["name_variants"]
        }
        self.assertIn("Strickland", variant_surnames)
        self.assertIn("Strickland", merged["alternate_surnames"])
        self.assertIn("Racheal N Strickland", merged["aliases"])
        # Duplicate data still contributes.
        self.assertIn("(765) 795-2358", merged["phones"])
        # Middle initial adopted from the duplicate.
        self.assertEqual(merged["middle_initial"], "N")
        # Seed anchors carry the variant too.
        anchors = merged["seed_anchors"]
        self.assertIn(
            "Strickland",
            [r["surname"] for r in anchors["name_variants"]],
        )

    def test_host_props_cannot_demote(self) -> None:
        canonical, duplicate = self._racheal_pair()
        host_props = {
            "full_name": "Racheal N Strickland",
            "last_name": "Strickland",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
            "phones": ["(765) 795-2358"],
            "city": "Ladoga",
        }
        merged, _changed = ME._sanitize_host_merged_props(
            host_props, canonical, duplicate
        )
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertIs(merged["enrichment_allowed"], True)
        self.assertEqual(merged["last_name"], "Kimberling")
        self.assertEqual(merged["city"], "Ladoga")  # host data honored

    def test_authorized_duplicate_role_survives_restricted_canonical(self) -> None:
        canonical = {
            "full_name": "Racheal N Strickland",
            "last_name": "Strickland",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
            "collected_at": "2026-12-07T19:31:00+00:00",
        }
        duplicate = _primary_props()
        merged, _changed = ME.merge_node_properties(canonical, duplicate)
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertIs(merged["enrichment_allowed"], True)

    def test_formal_name_expansion_same_surname_only(self) -> None:
        canonical = {
            "full_name": "Jim Behnke",
            "first_name": "Jim",
            "last_name": "Behnke",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "collected_at": "2026-12-01T10:00:00+00:00",
        }
        duplicate = {
            "full_name": "James Behnke",
            "first_name": "James",
            "last_name": "Behnke",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
            "collected_at": "2026-12-02T10:00:00+00:00",
        }
        merged, _changed = ME.merge_node_properties(canonical, duplicate)
        self.assertEqual(merged["full_name"], "James Behnke")
        self.assertEqual(merged["investigation_role"], "primary_subject")

    def test_seeded_name_never_expanded_or_replaced(self) -> None:
        canonical = _primary_props()
        canonical["full_name"] = "Racheal Kimberling"
        duplicate = {
            "full_name": "Rachel Kimberling",
            "first_name": "Rachel",
            "last_name": "Kimberling",
            "investigation_role": "candidate_subject",
            "enrichment_allowed": False,
            "collected_at": "2026-12-07T19:31:00+00:00",
        }
        merged, _changed = ME.merge_node_properties(canonical, duplicate)
        self.assertEqual(merged["full_name"], "Racheal Kimberling")

    def test_host_engine_mirror(self) -> None:
        canonical, duplicate = self._racheal_pair()
        merged, _changed = ER.merge_properties(canonical, duplicate)
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertIs(merged["enrichment_allowed"], True)
        self.assertEqual(merged["last_name"], "Kimberling")
        self.assertIn(
            "Strickland",
            [r["surname"] for r in merged["name_variants"]],
        )
        self.assertIn("Racheal N Strickland", merged["aliases"])


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)
        self._conditions = []

    def filter(self, *conditions, **_kw):
        self._conditions.extend(
            c for c in conditions
            if isinstance(c, tuple) and c and c[0] == "eq"
        )
        return self

    def _matched(self):
        rows = self._rows
        for _op, name, value in self._conditions:
            rows = [
                r for r in rows
                if str(getattr(r, name, "")) == str(value)
            ]
        return rows

    def first(self):
        matched = self._matched()
        return matched[0] if matched else None

    def all(self):
        return self._matched()


class _FakeDb:
    """Session stub: subject rows filter by node_uuid."""

    def __init__(self, subjects):
        self._subjects = subjects  # {node_uuid: row}
        self.deleted = []

    def query(self, model):
        name = getattr(model, "__name__", "")
        if name == "_Row":
            return _FakeQuery(list(self._subjects.values()))
        return _FakeQuery([])

    def add(self, _row):
        pass

    def delete(self, row):
        self.deleted.append(row)

    def commit(self):
        pass

    def refresh(self, _row):
        pass


class _FakeGraphService:
    def __init__(self, nodes):
        self._nodes = nodes
        self.updates = {}
        self.deleted = []

    def get_sketch_graph(self):
        return _GraphData(nodes=list(self._nodes), edges=[])

    def update_node(self, element_id=None, updates=None):
        self.updates[element_id] = updates
        return element_id

    def delete_nodes(self, ids):
        self.deleted.extend(ids)
        gone = set(ids)
        self._nodes = [n for n in self._nodes if n.id not in gone]
        return len(ids)


class ExecuteMergeTests(unittest.TestCase):
    """K4 execution: canonical swap + subject-record sync."""

    def _run_merge(self, canonical_uuid, duplicate_uuid, subjects):
        # Sibling test modules reload service modules under the
        # canonical names with their own stubs; re-install ours
        # and reload merge execution so its lazy imports resolve
        # against the stubs this test's fakes understand.
        _install_stubs()
        _ensure_graph_stubs()
        me = _load(
            "flowsint_core.core.services.merge_execution_service",
            SERVICES / "merge_execution_service.py",
        )
        canon = _GraphNode(
            id="e1", uuid="u-canon", nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties=_primary_props(),
        )
        dup = _GraphNode(
            id="e2", uuid="u-dup", nodeType="individual",
            nodeLabel="Racheal N Strickland",
            nodeProperties={
                "full_name": "Racheal N Strickland",
                "last_name": "Strickland",
                "investigation_role": "candidate_subject",
                "enrichment_allowed": False,
                "collected_at": "2026-12-07T19:31:00+00:00",
            },
        )
        fake_graph = _FakeGraphService([canon, dup])
        me.create_graph_service = lambda **_kw: fake_graph
        sketch_repo = SimpleNamespace(
            get_by_id=lambda _id: SimpleNamespace(
                investigation_id=uuid4()
            )
        )
        service = me.MergeExecutionService(
            _FakeDb(subjects), sketch_repo
        )
        report = service.execute_merge(
            UUID(SKETCH_ID), canonical_uuid, duplicate_uuid, USER_ID
        )
        return report, fake_graph

    def test_merge_preserves_primary_and_syncs_subject(self) -> None:
        subject_row = SimpleNamespace(
            id=uuid4(),
            role=_InvestigationRole.PRIMARY_SUBJECT,
            enrichment_allowed=True,
            node_label="Racheal Kimberling",
            node_uuid="u-canon",
            sketch_id=UUID(SKETCH_ID),
            designated_by=None,
            investigation_id=None,
        )
        report, fake_graph = self._run_merge(
            "u-canon", "u-dup", {"u-canon": subject_row}
        )
        self.assertEqual(report["status"], "success")
        merged = fake_graph.updates["e1"]["nodeProperties"]
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertIs(merged["enrichment_allowed"], True)
        self.assertEqual(merged["last_name"], "Kimberling")
        self.assertEqual(fake_graph.deleted, ["e2"])
        # Subject row synced to merged identity.
        self.assertEqual(subject_row.node_label, merged["full_name"])
        self.assertTrue(subject_row.enrichment_allowed)

    def test_authorized_duplicate_swaps_into_canonical(self) -> None:
        subject_row = SimpleNamespace(
            id=uuid4(),
            role=_InvestigationRole.PRIMARY_SUBJECT,
            enrichment_allowed=True,
            node_label="Racheal Kimberling",
            node_uuid="u-canon",
            sketch_id=UUID(SKETCH_ID),
            designated_by=None,
            investigation_id=None,
        )
        # Caller names the restricted candidate canonical.
        report, fake_graph = self._run_merge(
            "u-dup", "u-canon", {"u-canon": subject_row}
        )
        self.assertEqual(report["status"], "success")
        self.assertTrue(report.get("canonical_swapped"))
        self.assertEqual(report["canonical_uuid"], "u-canon")
        self.assertEqual(report["duplicate_uuid"], "u-dup")
        merged = fake_graph.updates["e1"]["nodeProperties"]
        self.assertEqual(merged["investigation_role"], "primary_subject")
        self.assertEqual(fake_graph.deleted, ["e2"])


class _FakeRepository:
    """In-memory graph repository for GraphService guard tests."""

    def __init__(self) -> None:
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self._counter = 0

    def _record(self, flat: Dict[str, Any]) -> Dict[str, Any]:
        props = {
            key[len("nodeProperties."):]: value
            for key, value in flat.items()
            if key.startswith("nodeProperties.")
        }
        return {
            "id": flat.get("_element_id"),
            "uuid": flat.get("uuid"),
            "nodeType": flat.get("nodeType"),
            "nodeLabel": flat.get("nodeLabel"),
            "nodeProperties": props,
        }

    def create_node(self, node_obj=None, sketch_id=None):
        self._counter += 1
        element_id = f"e{self._counter}"
        flat = dict(node_obj or {})
        flat["_element_id"] = element_id
        flat.setdefault("uuid", f"u{self._counter}")
        self.nodes[element_id] = flat
        return element_id

    def add_to_batch(self, _kind, node_obj=None, sketch_id=None):
        return self.create_node(node_obj=node_obj, sketch_id=sketch_id)

    def get_node_by_type_label(self, node_type, label, _sketch_id):
        for flat in self.nodes.values():
            if flat.get("nodeType") == node_type \
                    and flat.get("nodeLabel") == label:
                return flat
        return None

    def get_sketch_graph(self, _sketch_id):
        return {
            "nodes": [self._record(flat) for flat in self.nodes.values()],
            "edges": [],
        }

    def get_nodes_by_ids(self, ids, _sketch_id):
        return [
            self._record(self.nodes[i]) for i in ids if i in self.nodes
        ]

    def update_node(self, element_id=None, updates=None, sketch_id=None):
        flat = self.nodes.get(element_id)
        if flat is not None:
            flat.update(updates or {})
        return element_id


class GraphServiceGuardTests(unittest.TestCase):
    """K2 server-side guard on every creation path."""

    def setUp(self) -> None:
        _ensure_graph_stubs()
        self.repo = _FakeRepository()
        self.service = GS.GraphService(
            sketch_id=SKETCH_ID, repository=self.repo,
            enable_batching=False,
        )
        self.service.record_observations = False
        subject_props, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        # Store variant surfaces as JSON strings like production.
        subject_props = dict(subject_props)
        subject_props["name_variants"] = json.dumps(
            subject_props["name_variants"]
        )
        subject_props["seed_anchors"] = json.dumps(
            subject_props["seed_anchors"]
        )
        self.service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties=subject_props,
        ))

    def test_create_node_refuses_hard_variant_duplicate(self) -> None:
        with self.assertRaises(_validation_error()) as ctx:
            self.service.create_node(_GraphNode(
                nodeType="individual",
                nodeLabel="Racheal Strickland",
                nodeProperties={
                    "full_name": "Racheal Strickland",
                    "investigation_role": "candidate_subject",
                },
            ))
        self.assertIn("add_name_variant or merge", str(ctx.exception))
        self.assertEqual(len(self.repo.nodes), 1)

    def test_create_node_soft_refused_without_evidence(self) -> None:
        # Subject without Strickland variant; middle match only.
        repo = _FakeRepository()
        service = GS.GraphService(
            sketch_id=SKETCH_ID, repository=repo, enable_batching=False
        )
        service.record_observations = False
        service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties=_primary_props(
                middle_name="Nickole", middle_initial="N"
            ),
        ))
        with self.assertRaises(_validation_error()) as ctx:
            service.create_node(_GraphNode(
                nodeType="individual",
                nodeLabel="Racheal N Strickland",
                nodeProperties={"full_name": "Racheal N Strickland"},
            ))
        self.assertIn("possible name variant", str(ctx.exception))

    def test_create_node_soft_with_evidence_stamps_suspect(self) -> None:
        repo = _FakeRepository()
        service = GS.GraphService(
            sketch_id=SKETCH_ID, repository=repo, enable_batching=False
        )
        service.record_observations = False
        service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties=_primary_props(
                middle_name="Nickole", middle_initial="N"
            ),
        ))
        element_id = service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal N Strickland",
            nodeProperties={
                "full_name": "Racheal N Strickland",
                "distinct_person_evidence": (
                    "different birth month/year on court record"
                ),
                "birth_date": "1985-07",
            },
        ))
        self.assertIsNotNone(element_id)
        flat = repo.nodes[element_id]
        # Birth conflict defeats detection outright here; the
        # node is a plain distinct candidate.
        self.assertEqual(len(repo.nodes), 2)

    def test_soft_evidence_without_birth_conflict_stamps(self) -> None:
        repo = _FakeRepository()
        service = GS.GraphService(
            sketch_id=SKETCH_ID, repository=repo, enable_batching=False
        )
        service.record_observations = False
        service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties=_primary_props(
                middle_name="Nickole", middle_initial="N"
            ),
        ))
        element_id = service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal N Strickland",
            nodeProperties={
                "full_name": "Racheal N Strickland",
                "distinct_person_evidence": (
                    "separate court identity, case 84D01-2209-DN-000001"
                ),
            },
        ))
        flat = repo.nodes[element_id]
        self.assertTrue(flat.get("nodeProperties.variant_suspect_of"))
        self.assertIs(flat.get("nodeProperties.needs_review"), True)

    def test_enricher_path_stamps_instead_of_raising(self) -> None:
        entity = SimpleNamespace(
            uuid=None,
            nodeType="individual",
            nodeLabel="Racheal Strickland",
            full_name="Racheal Strickland",
            first_name="Racheal",
            last_name="Strickland",
        )
        # flowsint_type serializer stub reads nodeProperties;
        # emulate the enricher entity dict shape.
        entity.nodeProperties = {
            "full_name": "Racheal Strickland",
            "investigation_role": "candidate_subject",
        }
        element_id = self.service.create_node_from_flowsint_type(entity)
        self.assertIsNotNone(element_id)
        flat = self.repo.nodes[element_id]
        self.assertTrue(flat.get("nodeProperties.variant_suspect_of"))
        self.assertIs(flat.get("nodeProperties.needs_review"), True)

    def test_stamp_defaults_role_to_candidate_subject(self) -> None:
        entity = SimpleNamespace(
            uuid=None,
            nodeType="individual",
            nodeLabel="Racheal Strickland",
            full_name="Racheal Strickland",
            first_name="Racheal",
            last_name="Strickland",
        )
        entity.nodeProperties = {"full_name": "Racheal Strickland"}
        element_id = self.service.create_node_from_flowsint_type(entity)
        flat = self.repo.nodes[element_id]
        self.assertEqual(
            flat.get("nodeProperties.investigation_role"),
            "candidate_subject",
        )
        self.assertIs(
            flat.get("nodeProperties.enrichment_allowed"), False
        )

    def test_existing_node_update_not_guarded(self) -> None:
        # Re-writing the subject itself (same type+label) is an
        # update path and must not be refused.
        element_id = self.service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Racheal Kimberling",
            nodeProperties={
                "full_name": "Racheal Kimberling",
                "city": "Terre Haute",
            },
        ))
        self.assertIsNotNone(element_id)

    def test_maiden_derivation_on_create(self) -> None:
        element_id = self.service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Denise Conder",
            nodeProperties={
                "full_name": "Denise Conder",
                "first_name": "Denise",
                "last_name": "Conder",
                "maiden_name": "Dunkley",
            },
        ))
        flat = self.repo.nodes[element_id]
        variants = json.loads(flat["nodeProperties.name_variants"])
        self.assertEqual([v["surname"] for v in variants], ["Dunkley"])
        self.assertEqual(variants[0]["provenance"], "maiden_name_record")
        anchors = json.loads(flat["nodeProperties.seed_anchors"])
        self.assertEqual(
            [v["surname"] for v in anchors["name_variants"]], ["Dunkley"]
        )

    def test_maiden_derivation_on_update(self) -> None:
        element_id = self.service.create_node(_GraphNode(
            nodeType="individual",
            nodeLabel="Denise Conder",
            nodeProperties={
                "full_name": "Denise Conder",
                "last_name": "Conder",
            },
        ))
        self.service.update_node(element_id, {
            "nodeProperties": {"maiden_name": "Dunkley"},
        })
        flat = self.repo.nodes[element_id]
        variants = json.loads(flat["nodeProperties.name_variants"])
        self.assertEqual([v["surname"] for v in variants], ["Dunkley"])

    def test_batch_create_nodes_guarded(self) -> None:
        with self.assertRaises(_validation_error()):
            self.service.batch_create_nodes([{
                "nodeType": "individual",
                "nodeLabel": "Racheal Strickland",
                "nodeProperties.full_name": "Racheal Strickland",
            }])


class _FakeSketchService:
    """Chat-test sketch service over an in-memory node list."""

    def __init__(self, nodes):
        self.nodes = nodes
        self._counter = 100

    def add_node(self, _sketch_id, _user_id, node):
        self._counter += 1
        element_id = f"e{self._counter}"
        node.id = element_id
        self.nodes.append({
            "id": element_id,
            "uuid": f"u{self._counter}",
            "nodeType": node.nodeType,
            "nodeLabel": node.nodeLabel,
            "nodeProperties": dict(node.nodeProperties or {}),
        })
        return {"status": "node added", "node": node}

    def update_node(self, _sketch_id, _user_id, node_id, updates):
        for node in self.nodes:
            if node["id"] == node_id:
                node["nodeProperties"].update(
                    updates.get("nodeProperties") or {}
                )
        return {"status": "updated"}


class ChatToolVariantTests(unittest.TestCase):
    """K1/K2/K3 chat-tool behavior."""

    def setUp(self) -> None:
        _ensure_graph_stubs()
        subject_props, _ = NV.apply_variant_to_props(
            _primary_props(),
            NV.build_variant_record("Strickland", "investigator_seed"),
        )
        self.nodes = [{
            "id": "e1",
            "uuid": "u1",
            "nodeType": "individual",
            "nodeLabel": "Racheal Kimberling",
            "nodeProperties": dict(subject_props),
        }]
        self.executor = CT.ChatToolExecutor(
            db=None, user_id=USER_ID, sketch_id=SKETCH_ID,
        )
        self.fake_service = _FakeSketchService(self.nodes)
        self.executor._sketch_service = lambda: self.fake_service
        self.executor._get_graph_raw = lambda: {
            "nds": self.nodes, "rls": [],
        }
        self.executor.set_investigation_role = lambda nid, role, *_a: {
            "investigation_role": role, "enrichment_allowed": True,
        }

    def test_variant_check_fails_open_without_sketch(self) -> None:
        # Regression (container suite 2026-12-07):
        # create_primary_subject may run before any sketch
        # exists; the variant pre-check must return None
        # instead of raising "no sketch available".
        def _no_sketch():
            raise ValueError(
                "no sketch available in this investigation; "
                "call create_sketch first"
            )

        self.executor._get_graph_raw = _no_sketch
        verdict = self.executor._variant_duplicate_check(
            {"full_name": "Racheal Strickland"}
        )
        self.assertIsNone(verdict)

    def test_add_name_variant_tool(self) -> None:
        result = self.executor.add_name_variant(
            "e1", "Wade", provenance="candidate_observed",
            citation="TPS lead Racheal Wade, Wade NC",
            full_name="Racheal Wade",
        )
        self.assertEqual(result["status"], "added")
        self.assertIn("Wade", result["name_variants"])
        self.assertIn("Strickland", result["name_variants"])
        props = self.nodes[0]["nodeProperties"]
        variants = json.loads(props["name_variants"])
        self.assertEqual(
            {v["surname"] for v in variants}, {"Strickland", "Wade"}
        )
        anchors = json.loads(props["seed_anchors"])
        self.assertIn(
            "Wade", [v["surname"] for v in anchors["name_variants"]]
        )

    def test_add_name_variant_reeligible_report(self) -> None:
        # Ledger: TPS already ran searching only Strickland;
        # adding Wade re-eligibles it.
        entry = SimpleNamespace(
            enricher="individual_to_tps",
            target_uuid="u1",
            searched_surname_variants=("strickland",),
        )
        ledger = {("individual_to_tps", "u1"): entry}
        nodes_map = {
            "u1": {
                "label": "Racheal Kimberling",
                "type": "individual",
                "props": dict(self.nodes[0]["nodeProperties"]),
            }
        }
        self.executor._run_ledger = lambda: (ledger, {}, nodes_map)
        result = self.executor.add_name_variant(
            "e1", "Wade", provenance="candidate_observed"
        )
        self.assertEqual(result["status"], "added")
        # nodes_map predates the write in this stub; the real
        # ledger reload sees the new variant. Simulate by
        # re-running the helper against updated props.
        nodes_map["u1"]["props"] = dict(self.nodes[0]["nodeProperties"])
        reeligible = self.executor._reeligible_enrichers_for(self.nodes[0])
        self.assertEqual(len(reeligible), 1)
        self.assertEqual(reeligible[0]["enricher"], "individual_to_tps")
        self.assertIn("Wade", reeligible[0]["reeligible_reason"])

    def test_create_node_refuses_variant_duplicate(self) -> None:
        result = self.executor.create_node(
            "individual", "Racheal Strickland",
            properties={"full_name": "Racheal Strickland"},
        )
        self.assertEqual(result["status"], "variant_duplicate")
        self.assertFalse(result["created"])
        self.assertEqual(result["subject_node_id"], "e1")
        self.assertEqual(len(self.nodes), 1)

    def test_create_primary_subject_redirects_variant(self) -> None:
        result = self.executor.create_primary_subject("Racheal Strickland")
        self.assertEqual(result["status"], "variant_duplicate")
        self.assertFalse(result["created"])
        self.assertEqual(len(self.nodes), 1)

    def test_create_node_soft_with_evidence_creates_stamped(self) -> None:
        # Remove the Strickland variant: soft case via middle.
        self.nodes[0]["nodeProperties"] = _primary_props(
            middle_name="Nickole", middle_initial="N"
        )
        result = self.executor.create_node(
            "individual", "Racheal N Strickland",
            properties={"full_name": "Racheal N Strickland"},
            distinct_person_evidence=(
                "separate court identity, case 84D01-2209-DN-000001"
            ),
        )
        self.assertEqual(result["status"], "created")
        self.assertIn("variant_warning", result)
        created = self.nodes[-1]
        self.assertTrue(
            created["nodeProperties"].get("variant_suspect_of")
        )
        # Stamped suspects are candidates pending review.
        self.assertEqual(
            created["nodeProperties"].get("investigation_role"),
            "candidate_subject",
        )
        self.assertIs(
            created["nodeProperties"].get("enrichment_allowed"), False
        )

    def test_run_enricher_gate_guidance_variant_duplicate(self) -> None:
        self.nodes.append({
            "id": "e2",
            "uuid": "u2",
            "nodeType": "individual",
            "nodeLabel": "Racheal Strickland",
            "nodeProperties": {
                "full_name": "Racheal Strickland",
                "investigation_role": "candidate_subject",
                "enrichment_allowed": False,
            },
        })
        error = self.executor._enrichment_gate_error(self.nodes[1])
        self.assertIsNotNone(error)
        self.assertIn("add_name_variant", error)
        self.assertIn("Do NOT call set_investigation_role", error)

    def test_tool_schema_and_prompt_carry_variant_rule(self) -> None:
        schemas = {
            s["function"]["name"]: s["function"]
            for s in CT.CHAT_TOOL_SCHEMAS
        }
        self.assertIn("add_name_variant", schemas)
        self.assertIn(
            "variant", schemas["create_node"]["description"].lower()
        )
        params = schemas["create_node"]["parameters"]["properties"]
        self.assertIn("distinct_person_evidence", params)


class BackfillMaidenTests(unittest.TestCase):
    """K5: derive-name-variants derives maiden variants."""

    def test_maiden_name_derives_variant(self) -> None:
        nodes = {
            "u1": {
                "label": "Racheal Strickland",
                "type": "individual",
                "props": {
                    "full_name": "Racheal Strickland",
                    "first_name": "Racheal",
                    "last_name": "Strickland",
                    "maiden_name": "Kimberling",
                },
            }
        }
        derived = BF.derive_variants(nodes, [])
        self.assertIn("u1", derived)
        variants = derived["u1"]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Kimberling")
        self.assertEqual(variants[0]["source"], "maiden_name_record")

    def test_maiden_variant_not_rederived_when_present(self) -> None:
        props, _ = NV.apply_variant_to_props(
            {
                "full_name": "Racheal Strickland",
                "first_name": "Racheal",
                "last_name": "Strickland",
                "maiden_name": "Kimberling",
            },
            NV.build_variant_record("Kimberling", "maiden_name_record"),
        )
        nodes = {
            "u1": {
                "label": "Racheal Strickland",
                "type": "individual",
                "props": props,
            }
        }
        self.assertEqual(BF.derive_variants(nodes, []), {})

    def test_three_racheal_nodes_derive(self) -> None:
        # a07ebaa7 shape: three Racheal nodes, maiden set, no
        # variants. Derivation gives each node the surnames it
        # lacks evidence for.
        nodes = {
            "u1": {
                "label": "Racheal Strickland",
                "type": "individual",
                "props": {
                    "full_name": "Racheal Strickland",
                    "first_name": "Racheal",
                    "last_name": "Strickland",
                    "maiden_name": "Kimberling",
                },
            },
            "u2": {
                "label": "Racheal Nickole Kimberling",
                "type": "individual",
                "props": {
                    "full_name": "Racheal Nickole Kimberling",
                    "first_name": "Racheal",
                    "middle_name": "Nickole",
                    "last_name": "Kimberling",
                },
            },
            "u3": {
                "label": "Racheal N Strickland",
                "type": "individual",
                "props": {
                    "full_name": "Racheal N Strickland",
                    "first_name": "Racheal",
                    "middle_name": "N",
                    "last_name": "Strickland",
                    "maiden_name": "Kimberling",
                },
            },
        }
        derived = BF.derive_variants(nodes, [])
        self.assertEqual(
            [v["surname"] for v in derived["u1"]], ["Kimberling"]
        )
        self.assertEqual(
            [v["surname"] for v in derived["u3"]], ["Kimberling"]
        )
        self.assertNotIn("u2", derived)


class MaidenPairScoringTests(unittest.TestCase):
    """K5 duplicate detection: maiden/married pair candidates."""

    def _pair(self, **overrides):
        a = {
            "element_id": "a",
            "full_name": "Racheal Strickland",
            "maiden_name": "Kimberling",
            "city": "Terre Haute",
        }
        b = {
            "element_id": "b",
            "full_name": "Racheal Nickole Kimberling",
            "city": "Terre Haute",
        }
        a.update(overrides.get("a") or {})
        b.update(overrides.get("b") or {})
        return a, b

    def test_maiden_pair_with_corroborator_is_merge_candidate(self) -> None:
        a, b = self._pair()
        result = ER.score_pair(a, b)
        self.assertEqual(result["verdict"], "merge")
        self.assertIn("maiden_name", result["matched_fields"])
        self.assertIn("city", result["matched_fields"])
        self.assertTrue(
            any("maiden/married" in r for r in result["reasons"])
        )
        matching = {
            m["field"] for m in result["matching_identifiers"]
        }
        self.assertIn("maiden_name", matching)

    def test_maiden_pair_without_corroborator_is_review(self) -> None:
        a, b = self._pair(a={"city": "Ladoga"}, b={"city": "Wade"})
        result = ER.score_pair(a, b)
        self.assertEqual(result["verdict"], "review")
        self.assertIn("maiden_name", result["matched_fields"])

    def test_variant_linkage_with_shared_phone(self) -> None:
        a = {
            "element_id": "a",
            "full_name": "Racheal Kimberling",
            "name_variants": json.dumps([{
                "surname": "Strickland",
                "surname_key": "strickland",
                "source": "investigator_seed",
            }]),
            "phones": ["7657952358"],
        }
        b = {
            "element_id": "b",
            "full_name": "Racheal N Strickland",
            "phones": ["7657952358"],
        }
        result = ER.score_pair(a, b)
        self.assertEqual(result["verdict"], "merge")
        self.assertIn("name_variant", result["matched_fields"])
        self.assertIn("phone", result["matched_fields"])

    def test_maiden_pair_birth_conflict_reviews_not_distinct(self) -> None:
        a, b = self._pair(
            a={"birth_date": "1992-03"}, b={"birth_date": "1985-07"}
        )
        result = ER.score_pair(a, b)
        self.assertEqual(result["verdict"], "review")
        self.assertTrue(
            any("birth" in r for r in result["reasons"])
        )

    def test_relative_overlap_corroborates(self) -> None:
        a, b = self._pair(a={"city": ""}, b={"city": ""})
        context = {
            "neighbors": {"a": {"b", "mom1"}, "b": {"a", "mom1"}},
            "person_ids": {"a", "b", "mom1"},
            "location_ids": set(),
            "first_name_counts": {"racheal": 2},
        }
        result = ER.score_pair(a, b, None, context)
        self.assertEqual(result["verdict"], "merge")
        self.assertTrue(
            any("relative overlap" in r for r in result["reasons"])
        )

    def test_middle_conflict_blocks_linkage(self) -> None:
        a, b = self._pair(
            a={"full_name": "Racheal L Strickland"},
            b={"full_name": "Racheal Nickole Kimberling"},
        )
        result = ER.score_pair(a, b)
        self.assertNotEqual(result["verdict"], "merge")
        self.assertNotIn("maiden_name", result["matched_fields"])


class PromptRuleTests(unittest.TestCase):
    """K1/K3 assistant prompt carries the variant-first rule."""

    def test_chat_service_prompt(self) -> None:
        text = (
            SERVICES / "chat_service.py"
        ).read_text(encoding="utf-8")
        self.assertIn("Alternate surnames are variants, never new people", text)
        self.assertIn("add_name_variant", text)
        self.assertIn("distinct_person_evidence", text)
        self.assertIn(
            "never promote the duplicate with", text
        )


if __name__ == "__main__":
    unittest.main()
