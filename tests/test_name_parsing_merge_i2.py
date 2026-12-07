"""Regression tests for TRACK I2 name parsing + merge fixes.

Covers the initial+surname defect (``last_name="L Johnson"``),
marriage-license identity linking (the Denise Dunkley / Denise
Conder shape, synthetic data only), distinct-pair evidence
fingerprints, merge authorization semantics, and an end-to-end
candidate -> approve -> execute merge over a fake graph.

Run: python -m pytest tests/test_name_parsing_merge_i2.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)
SCRAPERS = ROOT / "scrapers"

_GRAPH_SERVICE: Dict[str, Any] = {"service": None}
_CANDIDATE_SERVICE: Dict[str, Any] = {"service": None}


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --- Host modules -----------------------------------------------------

NN = _load_module("name_normalization", SCRAPERS / "name_normalization.py")
ER = _load_module("entity_resolution_i2", SCRAPERS / "entity_resolution.py")
NV = _load_module("name_variants_i2", SCRAPERS / "name_variants.py")


# --- Core module stubs ------------------------------------------------


class _Column:
    """Column double: equality produces a dummy criterion."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __eq__(self, other: Any) -> Any:  # noqa: D105
        return ("eq", self.name, other)

    def __hash__(self) -> int:
        return hash(self.name)


class _Model:
    """Minimal ORM-row double accepting constructor kwargs."""

    def __init__(self, **kwargs: Any) -> None:
        self.id = kwargs.pop("id", uuid.uuid4())
        for key, value in kwargs.items():
            setattr(self, key, value)


def _model_class(name: str, columns: List[str]) -> type:
    """Build a stub model class with column doubles."""
    cls = type(name, (_Model,), {})
    for column in columns:
        setattr(cls, column, _Column(column))
    return cls


def _install_core_stubs() -> Dict[str, types.ModuleType]:
    """Stub the core package tree and load the I2 core modules."""
    for pkg_name in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.graph",
        "flowsint_core.core.services",
    ):
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg_name] = pkg

    _load_module("flowsint_core.core.enums", CORE / "enums.py")

    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.create_graph_service = (  # type: ignore[attr-defined]
        lambda **kw: _GRAPH_SERVICE["service"]
    )
    # Load the real graph types: other harnesses read GraphNode
    # from sys.modules after this installer runs.
    _load_module(
        "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
    )

    models = types.ModuleType("flowsint_core.core.models")
    models.MergeCandidate = _model_class(  # type: ignore[attr-defined]
        "MergeCandidate",
        ["sketch_id", "node_a_uuid", "node_b_uuid", "status"],
    )
    models.Observation = _model_class(  # type: ignore[attr-defined]
        "Observation",
        ["sketch_id", "node_uuid", "property_name", "value_text",
         "value_json", "source"],
    )
    models.PrimarySubject = _model_class(  # type: ignore[attr-defined]
        "PrimarySubject",
        ["sketch_id", "node_uuid", "role", "enrichment_allowed",
         "node_label", "designated_by", "investigation_id"],
    )
    models.CollectionMember = _model_class(  # type: ignore[attr-defined]
        "CollectionMember",
        ["collection_id", "member_type", "member_id", "added_by"],
    )
    models.RelationshipClassification = _model_class(  # type: ignore[attr-defined]
        "RelationshipClassification", ["relationship_uuid"]
    )
    sys.modules["flowsint_core.core.models"] = models

    repos = types.ModuleType("flowsint_core.core.repositories")
    for repo_name in (
        "SketchRepository", "MergeCandidateRepository",
        "InvestigationRepository", "CollectionSuggestionRepository",
        "ContradictionReviewRepository", "EnrichmentJobRepository",
        "ObservationRepository", "PrimarySubjectRepository",
        "SuggestionReviewRepository",
    ):
        setattr(repos, repo_name, type(repo_name, (), {}))
    sys.modules["flowsint_core.core.repositories"] = repos

    base = types.ModuleType("flowsint_core.core.services.base")

    class BaseService:
        """Base-service double: permissions and commits are no-ops."""

        def __init__(self, db: Any = None, *args: Any, **kw: Any) -> None:
            self._db = db

        def _check_permission(self, *a: Any, **kw: Any) -> None:
            return None

        def _commit(self) -> None:
            return None

        def _refresh(self, obj: Any) -> None:
            return None

    base.BaseService = BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    collection_base = types.ModuleType(
        "flowsint_core.core.services.collection_base"
    )

    class SketchScopedService:
        """Sketch-scoped base double with a test graph slot."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._db = args[0] if args else None
            self._graph_service_factory = kwargs.get(
                "graph_service_factory"
            )
            self._test_graph: Any = None

        def _get_sketch_with_permission(
            self, sketch_id: Any, user_id: Any, perms: Any
        ) -> None:
            return None

        def _graph_uuid_sets(self, sketch_id: Any) -> Any:
            graph = self._test_graph
            return (
                {n.uuid for n in graph.nodes if n.uuid},
                {e.uuid for e in graph.edges if e.uuid},
                graph,
            )

    collection_base.SketchScopedService = SketchScopedService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.collection_base"] = (
        collection_base
    )

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    for exc_name in ("NotFoundError", "ValidationError", "ConflictError"):
        setattr(exceptions, exc_name, type(exc_name, (Exception,), {}))
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = type("AuditService", (), {})  # type: ignore[attr-defined]
    audit.create_audit_service = (  # type: ignore[attr-defined]
        lambda db: SimpleNamespace(record=lambda **kw: None)
    )
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    activity = types.ModuleType(
        "flowsint_core.core.services.activity_service"
    )
    activity.record_activity = lambda *a, **kw: None  # type: ignore[attr-defined]
    activity.is_stop_requested = lambda *a, **kw: False  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    undo = types.ModuleType("flowsint_core.core.services.undo_service")
    undo.record_undo_action_safe = lambda *a, **kw: None  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.undo_service"] = undo

    phasing = types.ModuleType(
        "flowsint_core.core.services.enrichment_phasing"
    )
    phasing.ENTITY_TOOL_ORDER = []  # type: ignore[attr-defined]
    phasing.PERSON_TOOL_ORDER = []  # type: ignore[attr-defined]
    phasing.MIN_FACTS_FOR_SYNTHESIS = 8  # type: ignore[attr-defined]
    phasing.PROMOTION_LINK_THRESHOLD = 4  # type: ignore[attr-defined]
    phasing.address_relevance = lambda *a, **kw: {}  # type: ignore[attr-defined]
    phasing.enrich_title = lambda *a, **kw: ""  # type: ignore[attr-defined]
    phasing.link_strength = lambda *a, **kw: 0  # type: ignore[attr-defined]
    phasing.phase_label = lambda *a, **kw: ""  # type: ignore[attr-defined]
    phasing.rank_people = lambda *a, **kw: []  # type: ignore[attr-defined]
    phasing.tool_order_index = lambda *a, **kw: 0  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.enrichment_phasing"] = phasing

    projection = types.ModuleType("flowsint_core.core.custom_type_projection")
    projection.project_serialized_entity = lambda props: props  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.custom_type_projection"] = projection

    reconciliation = types.ModuleType(
        "flowsint_core.core.services.partial_reconciliation"
    )
    reconciliation.reconcile_sketch = (  # type: ignore[attr-defined]
        lambda *a, **kw: {
            "actions_applied": 0,
            "ambiguous": [],
            "warnings": [],
            "property_sync": {},
        }
    )
    sys.modules[
        "flowsint_core.core.services.partial_reconciliation"
    ] = reconciliation

    core_nn = _load_module(
        "flowsint_core.core.services.name_normalization",
        CORE / "services" / "name_normalization.py",
    )
    services_pkg = sys.modules["flowsint_core.core.services"]
    services_pkg.name_normalization = core_nn  # type: ignore[attr-defined]
    services_pkg.create_merge_candidate_service = (  # type: ignore[attr-defined]
        lambda db: _CANDIDATE_SERVICE["service"]
    )

    marriage = _load_module(
        "flowsint_core.core.services.marriage_linking",
        CORE / "services" / "marriage_linking.py",
    )
    candidate_service = _load_module(
        "flowsint_core.core.services.merge_candidate_service",
        CORE / "services" / "merge_candidate_service.py",
    )
    execution_service = _load_module(
        "flowsint_core.core.services.merge_execution_service",
        CORE / "services" / "merge_execution_service.py",
    )
    review_service = _load_module(
        "flowsint_core.core.services.review_service",
        CORE / "services" / "review_service.py",
    )
    return {
        "name_normalization": core_nn,
        "marriage_linking": marriage,
        "candidate_service": candidate_service,
        "execution_service": execution_service,
        "review_service": review_service,
    }


CORE_MODS = _install_core_stubs()
ML = CORE_MODS["marriage_linking"]
MCS = CORE_MODS["candidate_service"]
MES = CORE_MODS["execution_service"]
RS = CORE_MODS["review_service"]
MergeCandidateStatus = sys.modules[
    "flowsint_core.core.enums"
].MergeCandidateStatus


# --- Fakes ------------------------------------------------------------


class FakeAudit:
    """Audit double recording every event."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


class FakeSketchRepo:
    """Sketch repository double."""

    def __init__(self) -> None:
        self.investigation_id = uuid.uuid4()

    def get_by_id(self, sketch_id: Any) -> Any:
        return SimpleNamespace(
            id=sketch_id, investigation_id=self.investigation_id
        )


class FakeRepo:
    """Generic repository double returning fixed rows."""

    def __init__(self, rows: Optional[List[Any]] = None) -> None:
        self.rows = list(rows or [])

    def get_by_sketch(self, sketch_id: Any, **kwargs: Any) -> List[Any]:
        return list(self.rows)

    def get_pending(self, sketch_id: Any) -> List[Any]:
        return []


class FakeCandidateRepo:
    """In-memory MergeCandidateRepository double."""

    _OPEN = (
        MergeCandidateStatus.PROPOSED,
        MergeCandidateStatus.APPROVED,
        MergeCandidateStatus.FAILED,
        MergeCandidateStatus.PARTIAL_FAILURE,
    )

    def __init__(self) -> None:
        self.rows: List[Any] = []

    def add(self, candidate: Any) -> None:
        self.rows.append(candidate)

    def get_by_id(self, candidate_id: Any) -> Optional[Any]:
        for row in self.rows:
            if str(row.id) == str(candidate_id):
                return row
        return None

    def _pair_match(self, row: Any, sketch_id: Any, a: str, b: str) -> bool:
        return (
            str(row.sketch_id) == str(sketch_id)
            and {row.node_a_uuid, row.node_b_uuid} == {a, b}
        )

    def find_open_pair(
        self, sketch_id: Any, a: str, b: str
    ) -> Optional[Any]:
        for row in self.rows:
            if self._pair_match(row, sketch_id, a, b) and (
                row.status in self._OPEN
            ):
                return row
        return None

    def find_pair(self, sketch_id: Any, a: str, b: str) -> Optional[Any]:
        for row in self.rows:
            if self._pair_match(row, sketch_id, a, b):
                return row
        return None

    def find_open_touching(
        self, sketch_id: Any, node_uuid: str
    ) -> List[Any]:
        return [
            row for row in self.rows
            if str(row.sketch_id) == str(sketch_id)
            and row.status == MergeCandidateStatus.PROPOSED
            and node_uuid in (row.node_a_uuid, row.node_b_uuid)
        ]

    def get_by_sketch(
        self, sketch_id: Any, status: Any = None
    ) -> List[Any]:
        return [
            row for row in self.rows
            if str(row.sketch_id) == str(sketch_id)
            and (status is None or row.status == status)
        ]


class FakeQuery:
    """Query double: every filtered read is empty."""

    def __init__(self, model: Any) -> None:
        self.model = model

    def filter(self, *args: Any) -> "FakeQuery":
        return self

    def all(self) -> List[Any]:
        return []

    def first(self) -> None:
        return None


class FakeDB:
    """Session double for merge-execution record re-pointing."""

    def __init__(self) -> None:
        self.added: List[Any] = []
        self.deleted: List[Any] = []

    def query(self, model: Any) -> FakeQuery:
        return FakeQuery(model)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def commit(self) -> None:
        return None

    def refresh(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()

    def delete(self, obj: Any) -> None:
        self.deleted.append(obj)


class FakeGraphService:
    """Graph-service double with soft-delete semantics."""

    def __init__(self, nodes: List[Any], edges: List[Any]) -> None:
        self.nodes = {n.id: n for n in nodes}
        self.edges = {e.id: e for e in edges}
        self.deleted_node_ids: set = set()
        self._created_keys: Dict[Any, str] = {}

    def get_sketch_graph(self) -> Any:
        return SimpleNamespace(
            nodes=[
                n for n in self.nodes.values()
                if n.id not in self.deleted_node_ids
            ],
            edges=[
                e for e in self.edges.values()
                if e.source not in self.deleted_node_ids
                and e.target not in self.deleted_node_ids
            ],
        )

    def update_node(
        self, element_id: str, updates: Dict[str, Any]
    ) -> bool:
        node = self.nodes[element_id]
        node.nodeProperties.update(updates.get("nodeProperties") or {})
        return True

    def create_relationship_by_element_id(
        self,
        from_element_id: str,
        to_element_id: str,
        rel_label: str,
        properties: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        key = (from_element_id, to_element_id, rel_label.upper())
        existing_id = self._created_keys.get(key)
        if existing_id and existing_id in self.edges:
            edge = self.edges[existing_id]
            edge.properties = dict(properties or {})
            return {"uuid": edge.uuid, "id": edge.id}
        edge = SimpleNamespace(
            id=f"edge-{uuid.uuid4().hex[:8]}",
            uuid=str(uuid.uuid4()),
            source=from_element_id,
            target=to_element_id,
            label=rel_label,
            properties=dict(properties or {}),
        )
        self.edges[edge.id] = edge
        self._created_keys[key] = edge.id
        return {"uuid": edge.uuid, "id": edge.id}

    def update_relationship(
        self, element_id: str, properties: Dict[str, Any]
    ) -> bool:
        self.edges[element_id].properties = dict(properties or {})
        return True

    def delete_nodes(self, ids: List[str]) -> int:
        for node_id in ids:
            self.deleted_node_ids.add(node_id)
        return len(ids)


def make_core_node(
    node_type: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
    node_uuid: Optional[str] = None,
    node_id: Optional[str] = None,
) -> SimpleNamespace:
    """Build a fake core graph node."""
    return SimpleNamespace(
        id=node_id or f"el-{uuid.uuid4().hex[:8]}",
        uuid=node_uuid or str(uuid.uuid4()),
        nodeLabel=label,
        nodeType=node_type,
        nodeProperties=dict(props or {}),
        nodeImage=None,
    )


def make_core_edge(
    source: SimpleNamespace,
    target: SimpleNamespace,
    label: str,
    props: Optional[Dict[str, Any]] = None,
) -> SimpleNamespace:
    """Build a fake core graph edge."""
    return SimpleNamespace(
        id=f"edge-{uuid.uuid4().hex[:8]}",
        uuid=str(uuid.uuid4()),
        source=source.id,
        target=target.id,
        label=label,
        properties=dict(props or {}),
    )


def host_person(
    element_id: str, node_uuid: str, label: str, **props: Any
) -> Dict[str, Any]:
    """Build a host-side Individual property dict."""
    person: Dict[str, Any] = {
        "element_id": element_id,
        "node_uuid": node_uuid,
        "node_type": "Individual",
        "node_label": label,
        "full_name": label,
        "investigation_role": "family_member",
    }
    person.update(props)
    return person


def denise_host_fixture(
    review_strength: bool = False,
) -> Dict[str, Any]:
    """Synthetic Denise-shaped host graph (maiden/married + license)."""
    maiden = host_person(
        "el-maiden", "uuid-maiden",
        "Denise Dunkley" if review_strength else "Denise M Dunkley",
        first_name="Denise",
        middle_name="" if review_strength else "M",
        last_name="Dunkley",
        age=34,
    )
    married = host_person(
        "el-married", "uuid-married", "Denise Conder",
        first_name="Denise", last_name="Conder",
        age=41 if review_strength else 34,
    )
    spouse = host_person(
        "el-spouse", "uuid-spouse", "Mathew L Conder",
        first_name="Mathew", middle_name="L", last_name="Conder",
        age=35,
    )
    license_node = {
        "element_id": "el-license",
        "node_uuid": "uuid-license",
        "node_type": "License",
        "node_label": "Marriage License SYN-100",
        "license_number": "SYN-100",
        "license_type": "Marriage",
        "issued_date": "2015-06-01",
        "applicant_1": "DUNKLEY, DENISE M.",
        "applicant_2": "CONDER, MATHEW L.",
    }
    nodes = [maiden, married, spouse, license_node]
    edges = [
        {"source": "el-maiden", "target": "el-license",
         "label": "HOLDS_LICENSE"},
        {"source": "el-spouse", "target": "el-license",
         "label": "HOLDS_LICENSE"},
        {"source": "el-maiden", "target": "el-spouse",
         "label": "MARRIED_TO"},
    ]
    if review_strength:
        nodes.append(host_person(
            "el-denise3", "uuid-denise3", "Denise Smith",
            first_name="Denise", last_name="Smith", age=50,
        ))
    else:
        edges.append(
            {"source": "el-married", "target": "el-spouse",
             "label": "MARRIED_TO"}
        )
    links = ER.extract_marriage_links(nodes, edges)
    context = ER.build_graph_context(nodes, edges)
    return {
        "nodes": nodes, "edges": edges, "maiden": maiden,
        "married": married, "spouse": spouse, "links": links,
        "context": context,
    }


def denise_core_graph(
    birth_conflict: bool = False,
) -> Dict[str, Any]:
    """Synthetic Denise-shaped core graph (maiden/married + license)."""
    maiden = make_core_node(
        "Individual", "Denise M Dunkley",
        {
            "full_name": "Denise M Dunkley", "first_name": "Denise",
            "middle_name": "M", "last_name": "Dunkley",
            "investigation_role": "family_member",
            **(
                {"birth_date": "1990-04-01"} if birth_conflict
                else {"age": 34}
            ),
        },
        node_uuid="uuid-maiden", node_id="el-maiden",
    )
    married = make_core_node(
        "Individual", "Denise Conder",
        {
            "full_name": "Denise Conder", "first_name": "Denise",
            "last_name": "Conder",
            "investigation_role": "family_member",
            **(
                {"birth_date": "1988-04-01"} if birth_conflict
                else {"age": 34}
            ),
        },
        node_uuid="uuid-married", node_id="el-married",
    )
    spouse = make_core_node(
        "Individual", "Mathew L Conder",
        {
            "full_name": "Mathew L Conder", "first_name": "Mathew",
            "middle_name": "L", "last_name": "Conder", "age": 35,
            "investigation_role": "family_member",
        },
        node_uuid="uuid-spouse", node_id="el-spouse",
    )
    license_node = make_core_node(
        "License", "Marriage License SYN-100",
        {
            "license_number": "SYN-100", "license_type": "Marriage",
            "issued_date": "2015-06-01",
            "applicant_1": "DUNKLEY, DENISE M.",
            "applicant_2": "CONDER, MATHEW L.",
        },
        node_uuid="uuid-license", node_id="el-license",
    )
    graph = SimpleNamespace(
        nodes=[maiden, married, spouse, license_node],
        edges=[
            make_core_edge(maiden, license_node, "HOLDS_LICENSE"),
            make_core_edge(spouse, license_node, "HOLDS_LICENSE"),
            make_core_edge(maiden, spouse, "MARRIED_TO"),
            make_core_edge(married, spouse, "MARRIED_TO"),
        ],
    )
    return {
        "graph": graph, "maiden": maiden, "married": married,
        "spouse": spouse, "license": license_node,
    }


def build_review_service(
    candidate_repo: Optional[FakeCandidateRepo] = None,
) -> Any:
    """Construct a ReviewService wired to fakes."""
    return RS.ReviewService(
        db=FakeDB(),
        sketch_repo=FakeSketchRepo(),
        investigation_repo=FakeRepo(),
        observation_repo=FakeRepo([]),
        candidate_repo=candidate_repo or FakeCandidateRepo(),
        job_repo=FakeRepo(),
        subject_repo=FakeRepo(),
        suggestion_repo=FakeRepo(),
        audit_service=FakeAudit(),
        contradiction_review_repo=None,
    )


class FakeLLM:
    """LLM double capturing prompts and returning canned JSON."""

    def __init__(self, response_text: str) -> None:
        self.response_text = response_text
        self.calls: List[Dict[str, Any]] = []

    def chat_completion(
        self,
        system: str,
        user: str,
        max_tokens: Any = None,
        temperature: Any = None,
    ) -> str:
        self.calls.append({"system": system, "user": user})
        return self.response_text


def install_fake_llm(response_text: str) -> FakeLLM:
    """Install a fake ``llm`` module for host LLM review."""
    fake = FakeLLM(response_text)
    module = types.ModuleType("llm")
    module.chat_completion = fake.chat_completion  # type: ignore[attr-defined]
    sys.modules["llm"] = module
    return fake


# --- Name parsing -----------------------------------------------------


class NameNormalizationTests(unittest.TestCase):
    """Parser rules for the initial+surname defect."""

    def test_split_surname_field_observed_patterns(self) -> None:
        cases = [
            ("L Johnson", (["L"], "Johnson", "")),
            ("L. Johnson", (["L"], "Johnson", "")),
            ("M Dunkley", (["M"], "Dunkley", "")),
            ("M. Dunkley", (["M"], "Dunkley", "")),
            ("J R Smith", (["J", "R"], "Smith", "")),
            ("J. R. Smith", (["J", "R"], "Smith", "")),
            ("Johnson", ([], "Johnson", "")),
            ("O", ([], "O", "")),
            ("", ([], "", "")),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(NN.split_surname_field(raw), expected)

    def test_split_surname_field_multiword_and_suffix(self) -> None:
        for raw in ("Van Der Berg", "De La Cruz", "St John"):
            with self.subTest(raw=raw):
                middles, surname, suffix = NN.split_surname_field(raw)
                self.assertEqual(middles, [])
                self.assertEqual(surname, raw)
                self.assertEqual(suffix, "")
        self.assertEqual(
            NN.split_surname_field("Labaume Jr"), ([], "Labaume", "Jr")
        )
        self.assertEqual(
            NN.split_surname_field("A Labaume Sr"),
            (["A"], "Labaume", "Sr"),
        )
        self.assertEqual(
            NN.split_surname_field("Public-Smith"),
            ([], "Public-Smith", ""),
        )

    def test_parse_person_name_repairs_fields_and_comma_form(
        self,
    ) -> None:
        parsed = NN.parse_person_name(
            full_name="Farrah L Johnson", first_name="Farrah",
            last_name="L Johnson",
        )
        self.assertEqual(parsed["first_name"], "Farrah")
        self.assertEqual(parsed["middle_initial"], "L")
        self.assertEqual(parsed["last_name"], "Johnson")
        self.assertEqual(parsed["full_name"], "Farrah L Johnson")

        parsed = NN.parse_person_name(
            first_name="Denise", last_name="M Dunkley"
        )
        self.assertEqual(parsed["middle_initial"], "M")
        self.assertEqual(parsed["last_name"], "Dunkley")
        self.assertEqual(parsed["full_name"], "Denise M Dunkley")

        parsed = NN.parse_person_name(full_name="JOHNSON, FARRAH L.")
        self.assertEqual(parsed["first_name"], "Farrah")
        self.assertEqual(parsed["middle_initial"], "L")
        self.assertEqual(parsed["last_name"], "Johnson")
        self.assertEqual(parsed["full_name"], "Farrah L Johnson")

    def test_parse_person_name_suffix_and_defective_first_name(
        self,
    ) -> None:
        parsed = NN.parse_person_name(full_name="James A Labaume Jr")
        self.assertEqual(parsed["first_name"], "James")
        self.assertEqual(parsed["middle_initial"], "A")
        self.assertEqual(parsed["last_name"], "Labaume")
        self.assertEqual(parsed["suffix"], "Jr")
        self.assertEqual(parsed["full_name"], "James A Labaume Jr")

        parsed = NN.parse_person_name(
            first_name="Farrah L", last_name="Johnson"
        )
        self.assertEqual(parsed["first_name"], "Farrah")
        self.assertEqual(parsed["middle_initial"], "L")
        self.assertEqual(parsed["full_name"], "Farrah L Johnson")

        parsed = NN.parse_person_name(last_name="L Johnson")
        self.assertEqual(parsed["last_name"], "Johnson")
        self.assertEqual(parsed["middle_initial"], "L")
        self.assertEqual(parsed["full_name"], "")

    def test_normalize_fields_alias_provenance_idempotent(self) -> None:
        repaired, repairs = NN.normalize_person_name_fields({
            "full_name": "Farrah L Johnson",
            "first_name": "Farrah",
            "last_name": "L Johnson",
        })
        self.assertTrue(repairs)
        self.assertEqual(repaired["last_name"], "Johnson")
        self.assertEqual(repaired["middle_initial"], "L")
        self.assertEqual(repaired["full_name"], "Farrah L Johnson")
        self.assertIn("L Johnson", repaired["name_repair"])
        again, second_repairs = NN.normalize_person_name_fields(repaired)
        self.assertEqual(second_repairs, [])
        self.assertEqual(again["last_name"], "Johnson")

        repaired, repairs = NN.normalize_person_name_fields({
            "full_name": "Denise Dunkley",
            "first_name": "Denise",
            "last_name": "M Dunkley",
        })
        self.assertTrue(repairs)
        self.assertEqual(repaired["full_name"], "Denise M Dunkley")
        self.assertEqual(repaired["middle_initial"], "M")
        self.assertIn("Denise Dunkley", repaired["aliases"])
        self.assertIn("rebuilt", repaired["name_repair"])

    def test_repair_node_name_props_backfill(self) -> None:
        repaired, changed = NN.repair_node_name_props(
            {"last_name": "L Johnson"}
        )
        self.assertTrue(changed)
        self.assertEqual(repaired["last_name"], "Johnson")
        self.assertEqual(repaired["middle_initial"], "L")
        self.assertIn("L Johnson", repaired["aliases"])
        self.assertNotIn("full_name", repaired)

        repaired, changed = NN.repair_node_name_props({
            "first_name": "James", "last_name": "A Labaume Jr",
        })
        self.assertTrue(changed)
        self.assertEqual(repaired["last_name"], "Labaume")
        self.assertEqual(repaired["name_suffix"], "Jr")
        self.assertEqual(repaired["full_name"], "James A Labaume Jr")

        _repaired, changed = NN.repair_node_name_props({
            "full_name": "Anna Van Der Berg",
            "first_name": "Anna", "last_name": "Van Der Berg",
        })
        self.assertFalse(changed)

    def test_name_variants_split_name_delegates(self) -> None:
        self.assertEqual(
            NV.split_name("JOHNSON, FARRAH L."),
            {"first": "Farrah", "middle": "L", "last": "Johnson"},
        )
        parts = NV.split_name("James A Labaume Jr")
        self.assertEqual(parts["last"], "Labaume")
        self.assertEqual(parts["middle"], "A")


# --- Host marriage linking --------------------------------------------


class HostMarriageTests(unittest.TestCase):
    """Host entity-resolution marriage-license linking."""

    def test_license_extracts_and_scores_strong_candidate(self) -> None:
        fx = denise_host_fixture()
        self.assertTrue(
            any("SYN-100" in link["license_label"] for link in fx["links"])
        )
        evidence = ER.marriage_evidence_for_pair(
            fx["maiden"], fx["married"], fx["links"], fx["context"]
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["strength"], "strong")
        self.assertEqual(evidence["maiden_surname"], "dunkley")
        self.assertEqual(evidence["married_surname"], "conder")
        corroborators = " ".join(evidence["corroborators"])
        self.assertIn("ages agree", corroborators)
        self.assertIn("shared associate", corroborators)
        self.assertIn("first-name rarity", corroborators)

        result = ER.score_pair(fx["maiden"], fx["married"], evidence)
        self.assertEqual(result["verdict"], "merge")
        self.assertEqual(result["confidence"], 0.92)
        self.assertIn("SYN-100", " ".join(result["reasons"]))
        fields = [
            entry["field"] for entry in result["matching_identifiers"]
        ]
        self.assertIn("marriage_license", fields)
        conflict_fields = [
            entry["field"] for entry in result["conflicting_identifiers"]
        ]
        self.assertNotIn("full_name", conflict_fields)

    def test_without_license_pair_is_distinct(self) -> None:
        fx = denise_host_fixture()
        result = ER.score_pair(fx["maiden"], fx["married"])
        self.assertEqual(result["verdict"], "distinct")

    def test_resolve_individuals_propose_only_flags_candidate(
        self,
    ) -> None:
        fx = denise_host_fixture()
        individuals = [fx["maiden"], fx["married"], fx["spouse"]]
        authorized = {
            p["element_id"] for p in individuals
            if ER._is_merge_authorized(p)
        }
        outcome = ER.resolve_individuals(
            individuals, use_llm=False, authorized_ids=authorized,
            propose_only=True, marriage_links=fx["links"],
            graph_context=fx["context"],
        )
        self.assertEqual(outcome["merges"], [])
        marriage_flags = [
            flag for flag in outcome["flagged"]
            if flag.get("decision_source") == "marriage_license"
        ]
        self.assertEqual(len(marriage_flags), 1)
        flag = marriage_flags[0]
        self.assertEqual(
            {flag["a_id"], flag["b_id"]}, {"el-maiden", "el-married"}
        )
        self.assertEqual(flag["confidence"], 0.92)
        self.assertEqual(
            flag["marriage_evidence"]["strength"], "strong"
        )

    def test_review_strength_llm_prompt_and_same_person(self) -> None:
        fx = denise_host_fixture(review_strength=True)
        evidence = ER.marriage_evidence_for_pair(
            fx["maiden"], fx["married"], fx["links"], fx["context"]
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["strength"], "review")
        self.assertEqual(evidence["corroborators"], [])
        scored = ER.score_pair(fx["maiden"], fx["married"], evidence)
        self.assertEqual(scored["verdict"], "review")
        self.assertEqual(scored["confidence"], 0.7)

        fake = install_fake_llm(json.dumps({
            "same_person": True, "confidence": 0.91,
            "reasons": ["license links maiden and married names"],
        }))
        verdict = ER.llm_review_pair(
            fx["maiden"], fx["married"], scored["reasons"], evidence
        )
        self.assertIs(verdict["same_person"], True)
        self.assertEqual(verdict["confidence"], 0.91)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("MARRIAGE-LICENSE RULE", fake.calls[0]["system"])
        self.assertIn(
            "MARRIAGE-LICENSE EVIDENCE", fake.calls[0]["user"]
        )
        self.assertIn("SYN-100", fake.calls[0]["user"])
        self.assertIn("pre/post marriage", fake.calls[0]["user"])

        outcome = ER.resolve_individuals(
            [fx["maiden"], fx["married"]], use_llm=True,
            authorized_ids={"el-maiden", "el-married"},
            propose_only=True, marriage_links=fx["links"],
            graph_context=fx["context"],
        )
        self.assertEqual(len(outcome["flagged"]), 1)
        self.assertEqual(
            outcome["flagged"][0]["decision_source"], "local_llm"
        )
        self.assertIsNotNone(
            outcome["flagged"][0]["marriage_evidence"]
        )

    def test_llm_distinct_on_marriage_pair_flags_not_settles(
        self,
    ) -> None:
        fx = denise_host_fixture(review_strength=True)
        install_fake_llm(json.dumps({
            "same_person": False, "confidence": 0.95,
            "reasons": ["different surnames"],
        }))
        outcome = ER.resolve_individuals(
            [fx["maiden"], fx["married"]], use_llm=True,
            authorized_ids={"el-maiden", "el-married"},
            propose_only=True, marriage_links=fx["links"],
            graph_context=fx["context"],
        )
        self.assertEqual(outcome["distinct"], [])
        self.assertEqual(len(outcome["flagged"]), 1)
        flag = outcome["flagged"][0]
        self.assertEqual(flag["decision_source"], "marriage_license")
        self.assertIn(
            "LLM leaned different people", " ".join(flag["reasons"])
        )

    def test_birth_conflict_marriage_pair_reviews(self) -> None:
        fx = denise_host_fixture()
        maiden = dict(fx["maiden"], birth_date="1990-04-01")
        married = dict(fx["married"], birth_date="1988-04-01")
        maiden.pop("age", None)
        married.pop("age", None)
        evidence = ER.marriage_evidence_for_pair(
            maiden, married, fx["links"], fx["context"]
        )
        self.assertIsNotNone(evidence)
        result = ER.score_pair(maiden, married, evidence)
        self.assertEqual(result["verdict"], "review")
        self.assertEqual(result["confidence"], 0.6)
        self.assertIn("birth", " ".join(result["reasons"]))

    def test_distinct_fingerprint_reopens_when_license_arrives(
        self,
    ) -> None:
        fx = denise_host_fixture()
        maiden, married = fx["maiden"], fx["married"]
        evidence = ER.marriage_evidence_for_pair(
            maiden, married, fx["links"], fx["context"]
        )
        old_fingerprint = ER._pair_fingerprint(maiden, married, None)
        settled = dict(
            maiden,
            distinct_evidence=json.dumps(
                {married["element_id"]: old_fingerprint}
            ),
        )
        self.assertTrue(
            ER._was_reviewed_distinct(settled, married, None)
        )
        self.assertFalse(
            ER._was_reviewed_distinct(settled, married, evidence)
        )
        legacy = dict(maiden, distinct_from=[married["element_id"]])
        self.assertFalse(
            ER._was_reviewed_distinct(legacy, married, None)
        )

        outcome = ER.resolve_individuals(
            [settled, married, fx["spouse"]], use_llm=False,
            authorized_ids={"el-maiden", "el-married", "el-spouse"},
            propose_only=True, marriage_links=fx["links"],
            graph_context=fx["context"],
        )
        self.assertTrue(any(
            flag.get("decision_source") == "marriage_license"
            for flag in outcome["flagged"]
        ))

    def test_merge_authorization_semantics_and_generation(
        self,
    ) -> None:
        self.assertTrue(ER._is_merge_authorized(
            {"investigation_role": "family_member"}
        ))
        self.assertTrue(ER._is_merge_authorized(
            {"investigation_role": "primary_subject",
             "enrichment_allowed": True}
        ))
        for disallowed in (False, "false", "0", 0):
            with self.subTest(disallowed=disallowed):
                self.assertFalse(ER._is_merge_authorized({
                    "investigation_role": "family_member",
                    "enrichment_allowed": disallowed,
                }))
        self.assertFalse(ER._is_merge_authorized(
            {"investigation_role": "associate"}
        ))

        person_a = host_person(
            "el-a", "uuid-a", "Alex Morgan",
            first_name="Alex", last_name="Morgan",
            birth_date="1980-05-01", phones=["8125550100"],
        )
        person_b = host_person(
            "el-b", "uuid-b", "Alex M Morgan",
            first_name="Alex", middle_name="M", last_name="Morgan",
            birth_date="1980-05-01", phones=["8125550100"],
            investigation_role="associate",
        )
        authorized = {
            p["element_id"] for p in (person_a, person_b)
            if ER._is_merge_authorized(p)
        }
        self.assertEqual(authorized, {"el-a"})
        outcome = ER.resolve_individuals(
            [person_a, person_b], use_llm=False,
            authorized_ids=authorized, propose_only=True,
        )
        self.assertEqual(len(outcome["flagged"]), 1)
        starved = ER.resolve_individuals(
            [person_a, person_b], use_llm=False,
            authorized_ids=set(), propose_only=True,
        )
        self.assertEqual(starved["reviewed"], 0)
        self.assertEqual(starved["flagged"], [])

    def test_host_merge_properties_unions_json_aliases(self) -> None:
        merged, _changed = ER.merge_properties(
            {
                "full_name": "Alex Morgan",
                "aliases": '["Alex Morgan"]',
                "phones": ["8125550100"],
                "collected_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "full_name": "Alex M Morgan",
                "aliases": ["Al Morgan"],
                "phones": ["8125550199"],
                "collected_at": "2026-06-01T00:00:00+00:00",
            },
        )
        self.assertIn("Alex Morgan", merged["aliases"])
        self.assertIn("Al Morgan", merged["aliases"])
        self.assertNotIn('["Alex Morgan"]', merged["aliases"])


# --- Core marriage linking --------------------------------------------


class CoreMarriageTests(unittest.TestCase):
    """Core review-surface marriage-license linking."""

    def test_core_marriage_linked_pairs_strong(self) -> None:
        fx = denise_core_graph()
        pairs = ML.marriage_linked_pairs(fx["graph"])
        self.assertEqual(len(pairs), 1)
        node_a, node_b, evidence = pairs[0]
        self.assertEqual(
            {node_a.uuid, node_b.uuid}, {"uuid-maiden", "uuid-married"}
        )
        self.assertEqual(evidence["strength"], "strong")
        self.assertIn("SYN-100", evidence["license_label"])
        corroborators = " ".join(evidence["corroborators"])
        self.assertIn("ages agree", corroborators)
        self.assertIn("shared associate", corroborators)

    def test_review_prompt_and_deterministic_verdicts(self) -> None:
        self.assertIn("MARRIAGE-LICENSE RULE", RS._REVIEW_SYSTEM_PROMPT)
        self.assertIn("not different_people", RS._REVIEW_SYSTEM_PROMPT)
        evidence = {
            "license_label": "Marriage license SYN-100",
            "corroborators": ["ages agree (34 vs 34)"],
            "strength": "strong",
        }
        verdict = RS._deterministic_verdict(
            {"kind": "identity_conflict", "birth_year_gap": 2,
             "marriage_evidence": evidence},
            {"marriage_evidence": evidence, "shared_identifiers": []},
        )
        self.assertEqual(verdict["verdict"], "same_person")
        self.assertEqual(verdict["recommended_action"], "propose_merge")
        self.assertIn("marriage name change", verdict["reasoning"])

        verdict = RS._deterministic_verdict(
            {"kind": "identity_conflict", "birth_year_gap": 12,
             "marriage_evidence": evidence},
            {"marriage_evidence": evidence, "shared_identifiers": []},
        )
        self.assertEqual(verdict["verdict"], "ambiguous")
        self.assertEqual(
            verdict["recommended_action"], "investigator_decision"
        )

    def test_maybe_auto_resolve_never_marks_marriage_pair_distinct(
        self,
    ) -> None:
        service = build_review_service()
        calls: List[Any] = []
        service.resolve_contradiction = (  # type: ignore[method-assign]
            lambda *a, **kw: calls.append((a, kw))
        )
        row = SimpleNamespace(verdict={"verdict": "different_people"})
        service._maybe_auto_resolve(
            uuid.uuid4(), uuid.uuid4(),
            {
                "kind": "identity_conflict", "key": "k1",
                "birth_year_gap": 20,
                "marriage_evidence": {"license_label": "SYN-100"},
            },
            row,
        )
        self.assertEqual(calls, [])
        service._maybe_auto_resolve(
            uuid.uuid4(), uuid.uuid4(),
            {"kind": "identity_conflict", "key": "k2",
             "birth_year_gap": 20},
            row,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][3], "mark_distinct")

    def test_find_contradictions_surfaces_marriage_conflict(
        self,
    ) -> None:
        fx = denise_core_graph(birth_conflict=True)
        service = build_review_service()
        service._test_graph = fx["graph"]
        sketch_id, user_id = uuid.uuid4(), uuid.uuid4()
        contradictions = service.find_contradictions(
            sketch_id, user_id, _auto_review=False
        )
        identity = [
            c for c in contradictions
            if c.get("kind") == "identity_conflict"
        ]
        self.assertEqual(len(identity), 1)
        contradiction = identity[0]
        self.assertEqual(contradiction["birth_year_gap"], 2)
        self.assertIn(
            "SYN-100",
            contradiction["marriage_evidence"]["license_label"],
        )
        facts = service._contradiction_facts(
            sketch_id, contradiction, graph=fx["graph"],
            observations=[],
        )
        self.assertIsNotNone(facts["marriage_evidence"])
        self.assertTrue(
            facts["name_similarity"][
                "surname_change_explained_by_marriage"
            ]
        )
        self.assertTrue(facts["name_similarity"]["same_first_name"])
        self.assertFalse(facts["name_similarity"]["same_last_name"])

    def test_generate_marriage_candidates_strong_idempotent(
        self,
    ) -> None:
        fx = denise_core_graph()
        repo = FakeCandidateRepo()
        candidate_service = MCS.MergeCandidateService(
            db=FakeDB(), candidate_repo=repo,
            sketch_repo=FakeSketchRepo(), audit_service=FakeAudit(),
        )
        _CANDIDATE_SERVICE["service"] = candidate_service
        # Other test harnesses replace the services package module
        # at import time; rebind the factory on the live package.
        sys.modules["flowsint_core.core.services"].create_merge_candidate_service = (  # type: ignore[attr-defined]
            lambda db: candidate_service
        )
        service = build_review_service(candidate_repo=repo)
        service._test_graph = fx["graph"]
        sketch_id, user_id = uuid.uuid4(), uuid.uuid4()

        created = service.generate_marriage_candidates(
            sketch_id, user_id, graph=fx["graph"]
        )
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["confidence"], 0.92)
        self.assertEqual(len(repo.rows), 1)
        candidate = repo.rows[0]
        self.assertEqual(candidate.decision_source, "marriage_license")
        self.assertEqual(
            candidate.matching_identifiers[0]["field"],
            "marriage_license",
        )
        self.assertIn(
            "SYN-100", candidate.matching_identifiers[0]["license"]
        )
        self.assertIn("SYN-100", " ".join(candidate.reasons))

        again = service.generate_marriage_candidates(
            sketch_id, user_id, graph=fx["graph"]
        )
        self.assertEqual(again, [])
        self.assertEqual(len(repo.rows), 1)


# --- Core merge execution ---------------------------------------------


class CoreMergeEndToEndTests(unittest.TestCase):
    """Candidate -> approve -> execute over a fake graph."""

    @classmethod
    def setUpClass(cls) -> None:
        # Other test modules overwrite flowsint_core stubs at
        # collection time; reinstall this module's core stubs
        # and rebind the service globals before executing.
        global ML, MCS, MES
        mods = _install_core_stubs()
        ML = mods["marriage_linking"]
        MCS = mods["candidate_service"]
        MES = mods["execution_service"]

    @classmethod
    def tearDownClass(cls) -> None:
        # Restore the real partial_reconciliation module so
        # later test files don't inherit this suite's stub.
        _load_module(
            "flowsint_core.core.services.partial_reconciliation",
            CORE / "services" / "partial_reconciliation.py",
        )

    def test_duplicate_candidate_approve_execute_merges_graph(
        self,
    ) -> None:
        sketch_id, user_id = uuid.uuid4(), uuid.uuid4()
        a_uuid, b_uuid, c_uuid = (
            str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        )

        # Host candidate generation (propose-only).
        host_a = host_person(
            "el-a", a_uuid, "Alex Morgan",
            first_name="Alex", last_name="Morgan",
            birth_date="1980-05-01", phones=["8125550100"],
            aliases=["A. Morgan"], city="Terre Haute",
            collected_at="2026-01-01T00:00:00+00:00",
        )
        host_b = host_person(
            "el-b", b_uuid, "Alex M Morgan",
            first_name="Alex", middle_name="M", last_name="Morgan",
            birth_date="1980-05-01",
            phones=["8125550100", "8125550199"],
            investigation_role="associate",
            collected_at="2026-06-01T00:00:00+00:00",
        )
        outcome = ER.resolve_individuals(
            [host_a, host_b], use_llm=False,
            authorized_ids={"el-a"}, propose_only=True,
        )
        self.assertEqual(len(outcome["flagged"]), 1)
        flagged = outcome["flagged"][0]

        # Core graph mirroring the host pair plus a third person.
        node_a = make_core_node(
            "Individual", "Alex Morgan",
            {
                "full_name": "Alex Morgan", "first_name": "Alex",
                "last_name": "Morgan", "birth_date": "1980-05-01",
                "phones": ["8125550100"], "aliases": ["A. Morgan"],
                "city": "Terre Haute",
                "investigation_role": "family_member",
                "collected_at": "2026-01-01T00:00:00+00:00",
            },
            node_uuid=a_uuid, node_id="el-a",
        )
        node_b = make_core_node(
            "Individual", "Alex M Morgan",
            {
                "full_name": "Alex M Morgan", "first_name": "Alex",
                "middle_name": "M", "last_name": "Morgan",
                "birth_date": "1980-05-01",
                "phones": ["8125550100", "8125550199"],
                "emails": ["alex@example.test"],
                "aliases": ["Al Morgan"],
                "current_address": "1 Main St",
                "occupation": "Technician",
                "investigation_role": "associate",
                "collected_at": "2026-06-01T00:00:00+00:00",
            },
            node_uuid=b_uuid, node_id="el-b",
        )
        node_c = make_core_node(
            "Individual", "Casey Morgan",
            {
                "full_name": "Casey Morgan", "first_name": "Casey",
                "last_name": "Morgan",
                "investigation_role": "associate",
            },
            node_uuid=c_uuid, node_id="el-c",
        )
        phone = make_core_node(
            "Phone", "8125550100", {"phone_number": "8125550100"},
            node_id="el-phone",
        )
        location = make_core_node(
            "Location", "1 Main St", {"address": "1 Main St"},
            node_id="el-loc",
        )
        graph_service = FakeGraphService(
            [node_a, node_b, node_c, phone, location],
            [
                make_core_edge(
                    node_a, phone, "HAS_PHONE",
                    {"source": "people_search",
                     "collected_at": "2026-01-01T00:00:00+00:00"},
                ),
                make_core_edge(
                    node_b, phone, "HAS_PHONE",
                    {"source": "court",
                     "note": "duplicate phone evidence",
                     "collected_at": "2026-06-01T00:00:00+00:00"},
                ),
                make_core_edge(
                    node_b, location, "HAS_ADDRESS",
                    {"source": "court", "valid_from": "2020-01-01"},
                ),
                make_core_edge(node_a, node_b, "RELATED_TO"),
                make_core_edge(node_b, node_a, "NEEDS_REVIEW"),
            ],
        )
        _GRAPH_SERVICE["service"] = graph_service

        repo = FakeCandidateRepo()
        candidate_service = MCS.MergeCandidateService(
            db=FakeDB(), candidate_repo=repo,
            sketch_repo=FakeSketchRepo(), audit_service=FakeAudit(),
        )
        candidate = candidate_service.propose(
            sketch_id, flagged["a_uuid"], flagged["b_uuid"],
            node_a_label=flagged["a_label"],
            node_b_label=flagged["b_label"],
            confidence=flagged["confidence"],
            matching_identifiers=flagged["matching_identifiers"],
            conflicting_identifiers=flagged["conflicting_identifiers"],
            reasons=flagged["reasons"],
            decision_source=flagged["decision_source"],
        )
        sibling_duplicate = candidate_service.propose(
            sketch_id, b_uuid, c_uuid,
            node_a_label="Alex M Morgan", node_b_label="Casey Morgan",
            confidence=0.6, reasons=["possible duplicate"],
            decision_source="deterministic",
        )
        sibling_canonical = candidate_service.propose(
            sketch_id, a_uuid, c_uuid,
            node_a_label="Alex Morgan", node_b_label="Casey Morgan",
            confidence=0.6, reasons=["possible duplicate"],
            decision_source="deterministic",
        )

        decided = candidate_service.decide(candidate.id, True, user_id)
        self.assertEqual(decided.status, MergeCandidateStatus.APPROVED)

        execution_service = MES.MergeExecutionService(
            db=FakeDB(), sketch_repo=FakeSketchRepo(),
            audit_service=FakeAudit(),
        )
        report = execution_service.execute_candidate_merge(
            sketch_id, candidate.node_a_uuid, candidate.node_b_uuid,
            user_id,
        )
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["canonical_uuid"], a_uuid)
        self.assertEqual(report["duplicate_uuid"], b_uuid)
        self.assertTrue(report["duplicate_removed"])
        self.assertTrue(report["canonical_present"])
        self.assertEqual(report["edges_moved"], 1)
        self.assertEqual(report["edges_merged"], 1)
        self.assertEqual(report["snapshot"]["uuid"], b_uuid)
        self.assertEqual(
            report["snapshot"]["properties"]["occupation"], "Technician"
        )
        snapshot_labels = {
            rel["label"] for rel in report["snapshot"]["relationships"]
        }
        self.assertIn("HAS_PHONE", snapshot_labels)
        self.assertIn("HAS_ADDRESS", snapshot_labels)
        self.assertIn("el-b", graph_service.deleted_node_ids)

        after = graph_service.get_sketch_graph()
        after_uuids = {n.uuid for n in after.nodes}
        self.assertNotIn(b_uuid, after_uuids)
        self.assertIn(a_uuid, after_uuids)
        canonical = next(n for n in after.nodes if n.uuid == a_uuid)
        props = canonical.nodeProperties
        self.assertEqual(
            set(props["phones"]), {"8125550100", "8125550199"}
        )
        self.assertIn("alex@example.test", props["emails"])
        for alias in (
            "Alex Morgan", "Alex M Morgan", "Al Morgan", "A. Morgan"
        ):
            self.assertIn(alias, props["aliases"])
        self.assertEqual(props["current_address"], "1 Main St")
        self.assertEqual(props["occupation"], "Technician")
        self.assertEqual(props["middle_name"], "M")
        merged_from = json.loads(props["merged_from"])
        self.assertEqual(merged_from[0]["uuid"], b_uuid)

        active_edges = {
            (e.source, e.target, e.label): e for e in after.edges
        }
        self.assertFalse(any(
            "el-b" in (e.source, e.target) for e in after.edges
        ))
        phone_edge = active_edges[("el-a", "el-phone", "HAS_PHONE")]
        self.assertEqual(phone_edge.properties["source"], "court")
        self.assertEqual(
            phone_edge.properties["note"], "duplicate phone evidence"
        )
        address_edge = active_edges[("el-a", "el-loc", "HAS_ADDRESS")]
        self.assertEqual(address_edge.properties["valid_from"], "2020-01-01")

        recorded = candidate_service.record_execution(
            candidate.id, report, actor_id=user_id
        )
        self.assertEqual(recorded.status, MergeCandidateStatus.EXECUTED)
        self.assertEqual(
            sibling_duplicate.status, MergeCandidateStatus.SUPERSEDED
        )
        self.assertEqual(
            sibling_duplicate.execution_result[
                "superseded_by_candidate_id"
            ],
            str(candidate.id),
        )
        self.assertEqual(
            sibling_canonical.status, MergeCandidateStatus.PROPOSED
        )

    def test_merge_node_properties_repairs_defect(self) -> None:
        merged, changed = MES.merge_node_properties(
            {
                "full_name": "Farrah Johnson", "first_name": "Farrah",
                "last_name": "Johnson",
                "collected_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "full_name": "Farrah L Johnson",
                "first_name": "Farrah", "last_name": "L Johnson",
                "collected_at": "2026-06-01T00:00:00+00:00",
            },
        )
        self.assertEqual(merged["last_name"], "Johnson")
        self.assertEqual(merged["middle_initial"], "L")
        self.assertEqual(merged["full_name"], "Farrah L Johnson")
        self.assertIn("Farrah Johnson", merged["aliases"])
        self.assertIn("Farrah L Johnson", merged["aliases"])
        self.assertIn("last_name", changed)

    def test_pick_canonical_authorized_survives(self) -> None:
        authorized = make_core_node(
            "Individual", "Alex Morgan",
            {"full_name": "Alex Morgan",
             "investigation_role": "family_member"},
        )
        restricted_rich = make_core_node(
            "Individual", "Alex M Morgan",
            {
                "full_name": "Alex M Morgan",
                "investigation_role": "associate",
                "birth_date": "1980-05-01", "phone": "8125550100",
                "email": "alex@example.test", "age": 45,
                "phones": ["8125550100", "8125550199"],
            },
        )
        canonical, duplicate = MES.pick_canonical_node(
            restricted_rich, authorized
        )
        self.assertIs(canonical, authorized)
        self.assertIs(duplicate, restricted_rich)

        disallowed = make_core_node(
            "Individual", "Alex Morgan",
            {"full_name": "Alex Morgan",
             "investigation_role": "family_member",
             "enrichment_allowed": False},
        )
        canonical, _duplicate = MES.pick_canonical_node(
            disallowed, restricted_rich
        )
        self.assertIs(canonical, restricted_rich)


if __name__ == "__main__":
    unittest.main()
