"""Tests for sketch-wide commands (sketch_commands_service.py).

Loads the service from the collections patch tree with stub
modules for its upstream dependencies, mirroring
``tests/test_next_steps.py``. The real ``enums.py`` and
``graph/types.py`` are loaded so enum values and
``node_props_dict`` behave exactly as in production. Host merge
calls, job launches, the stop flag, and activity recording are
injected fakes — no Neo4j, Celery, or host API needed.

Run: python -m pytest tests/test_sketch_commands.py -q
"""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import sys
import types
import unittest
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_stubs() -> types.ModuleType:
    """Install stub packages and load sketch_commands_service.

    Prior ``sys.modules`` entries are restored after loading so
    this harness cannot leak stub modules into other test files
    that resolve service dependencies lazily.
    """
    # Package chain stays registered: loaded service modules
    # resolve relative imports at call time.
    touched = (
        "flowsint_core.core.enums",
        "flowsint_core.core.graph.types",
        "flowsint_core.core.services.exceptions",
        "flowsint_core.core.services.collection_base",
    )
    prior = {name: sys.modules.get(name) for name in touched}
    try:
        return _install_stubs_inner()
    finally:
        for name, module in prior.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def _install_stubs_inner() -> types.ModuleType:
    """Install stub packages and load sketch_commands_service."""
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
    _load_module(
        "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
    )
    # No-rerun guard modules: loaded for real; kept registered
    # (not in the restore list) because the service imports
    # them at call time.
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    _load_module(
        "flowsint_core.core.services.execution_guard",
        CORE / "services" / "execution_guard.py",
    )

    repos = types.ModuleType("flowsint_core.core.repositories")
    for repo_name in (
        "EnrichmentJobRepository",
        "InvestigationRepository",
        "MergeCandidateRepository",
        "SketchRepository",
    ):
        setattr(repos, repo_name, type(repo_name, (), {}))
    sys.modules["flowsint_core.core.repositories"] = repos

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    for exc_name in (
        "NotFoundError",
        "ValidationError",
        "PermissionDeniedError",
        "DatabaseError",
        "ConflictError",
    ):
        setattr(exceptions, exc_name, type(exc_name, (Exception,), {}))
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    base = types.ModuleType("flowsint_core.core.services.collection_base")

    class SketchScopedService:
        """Minimal base: permission check passes, graph is injected."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._db = args[0] if args else None
            self._graph_service_factory = kwargs.get("graph_service_factory")
            self._test_graph: Any = None
            self._test_investigation_id = uuid.uuid4()

        def _get_sketch_with_permission(
            self, sketch_id: Any, user_id: Any, perms: Any
        ) -> Any:
            return SimpleNamespace(
                id=sketch_id, investigation_id=self._test_investigation_id
            )

        def _get_graph(self, sketch_id: Any) -> Any:
            return self._test_graph

    base.SketchScopedService = SketchScopedService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.collection_base"] = base

    return _load_module(
        "flowsint_core.core.services.sketch_commands_service",
        CORE / "services" / "sketch_commands_service.py",
    )


scs = _install_stubs()
# _install_stubs restores sys.modules; reload graph types for
# direct use by the fakes below.
graph_types = sys.modules.get("flowsint_core.core.graph.types")
if graph_types is None or not hasattr(graph_types, "GraphNode"):
    graph_types = _load_module(
        "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
    )
GraphNode = graph_types.GraphNode
GraphEdge = graph_types.GraphEdge
GraphData = graph_types.GraphData
NodeMetadata = graph_types.NodeMetadata

SKETCH_ID = uuid.uuid4()
USER_ID = uuid.uuid4()


def _node(
    element_id: str,
    node_type: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
    node_uuid: Optional[str] = None,
) -> Any:
    """Build one GraphNode with dict properties."""
    return GraphNode(
        id=element_id,
        uuid=node_uuid or str(uuid.uuid4()),
        nodeLabel=label,
        nodeType=node_type,
        nodeMetadata=NodeMetadata(),
        nodeProperties=props or {},
    )


def _edge(source: str, target: str, label: str) -> Any:
    """Build one GraphEdge."""
    return GraphEdge(
        id=f"e-{source}-{target}-{label}",
        uuid=str(uuid.uuid4()),
        source=source,
        target=target,
        label=label,
        properties={"source": "test", "collected_at": "2026-12-02T00:00:00Z"},
    )


class _FakeJobRepo:
    """EnrichmentJobRepository double returning preset jobs."""

    def __init__(self, jobs: Optional[List[Any]] = None) -> None:
        self._jobs = jobs or []

    def get_by_sketch(self, sketch_id: Any, limit: int = 100) -> List[Any]:
        return list(self._jobs)


class _FakeCandidateRepo:
    """MergeCandidateRepository double returning preset open pairs."""

    def __init__(self, open_pairs: Optional[List[Any]] = None) -> None:
        self._open = open_pairs or []

    def get_by_sketch(self, sketch_id: Any, status: Any = None) -> List[Any]:
        return list(self._open)


def _make_service(graph: Any, **seams: Any) -> Any:
    """Build the service with injected fakes around a test graph."""
    activity_rows: List[Dict[str, Any]] = []

    def recorder(sketch_id: Any, kind: Any, actor: Any, title: Any, **kw: Any) -> None:
        activity_rows.append(
            {"kind": kind, "actor": actor, "title": title, **kw}
        )

    service = scs.SketchCommandsService(
        db=None,
        sketch_repo=SimpleNamespace(),
        investigation_repo=SimpleNamespace(),
        merge_candidate_repo=seams.pop("merge_candidate_repo", _FakeCandidateRepo()),
        activity_recorder=seams.pop("activity_recorder", recorder),
        job_repo=seams.pop("job_repo", _FakeJobRepo()),
        **seams,
    )
    service._test_graph = graph
    service._activity_rows = activity_rows
    return service


def _duplicate_people_graph() -> Any:
    """Two John Smiths (one primary) plus an unrelated Jane Doe."""
    john_a = _node(
        "n1", "individual", "John Smith",
        {
            "full_name": "John Smith",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "phones": ["(812) 555-0100"],
            "birth_date": "1990-05",
            "source": "truepeoplesearch",
            "collected_at": "2026-12-01T00:00:00Z",
        },
        node_uuid="uuid-john-a",
    )
    john_b = _node(
        "n2", "individual", "John Smith",
        {
            "full_name": "John Smith",
            "investigation_role": "related_person",
            "phones": ["(812) 555-0100"],
            "age": 36,
        },
        node_uuid="uuid-john-b",
    )
    jane = _node(
        "n3", "individual", "Jane Doe",
        {"full_name": "Jane Doe", "investigation_role": "family_member",
         "enrichment_allowed": True},
        node_uuid="uuid-jane",
    )
    return GraphData(nodes=[john_b, jane, john_a], edges=[])


def _flagging_host(calls: List[str]) -> Any:
    """Host caller double: flags the John Smith pair from either anchor."""

    def call(sketch_id: str, node_id: str) -> Dict[str, Any]:
        calls.append(node_id)
        if node_id in ("n1", "n2"):
            return {
                "status": "review_required",
                "merges": [],
                "flagged": [
                    {
                        "a_id": "n1",
                        "b_id": "n2",
                        "a_uuid": "uuid-john-a",
                        "b_uuid": "uuid-john-b",
                        "a_label": "John Smith",
                        "b_label": "John Smith",
                        "reasons": ["name agrees and phone (812) 555-0100 matches"],
                        "confidence": 0.9,
                        "candidate_id": "cand-1",
                    }
                ],
                "distinct": [],
                "reviewed": 2,
            }
        return {"status": "success", "merges": [], "flagged": [],
                "distinct": [], "reviewed": 2}

    return call


class ResolveAllMergesTests(unittest.TestCase):
    """Resolve-all: candidate generation, ordering, stop, errors."""

    def test_creates_candidate_once_and_counts_existing(self) -> None:
        calls: List[str] = []
        service = _make_service(
            _duplicate_people_graph(), host_merge_caller=_flagging_host(calls)
        )
        summary = service.resolve_all_merges(SKETCH_ID, USER_ID)
        self.assertEqual(summary["individuals_checked"], 3)
        self.assertEqual(summary["individuals_total"], 3)
        self.assertEqual(summary["candidates_created"], 1)
        # The pair is re-flagged from the second anchor but the
        # open-pair snapshot dedupes it to "existing".
        self.assertEqual(summary["candidates_existing"], 1)
        self.assertEqual(summary["errors"], [])
        self.assertFalse(summary["stopped"])
        # Authorized-first: primary subject anchor runs first.
        self.assertEqual(calls[0], "n1")
        titles = [r["title"] for r in service._activity_rows]
        self.assertTrue(any("started" in t for t in titles))
        self.assertTrue(any("Merge candidate" in t for t in titles))
        self.assertTrue(any("finished" in t for t in titles))

    def test_existing_open_pair_counts_as_existing(self) -> None:
        open_pair = SimpleNamespace(
            node_a_uuid="uuid-john-b", node_b_uuid="uuid-john-a"
        )
        service = _make_service(
            _duplicate_people_graph(),
            host_merge_caller=_flagging_host([]),
            merge_candidate_repo=_FakeCandidateRepo([open_pair]),
        )
        summary = service.resolve_all_merges(SKETCH_ID, USER_ID)
        self.assertEqual(summary["candidates_created"], 0)
        self.assertEqual(summary["candidates_existing"], 2)

    def test_stop_flag_halts_between_individuals(self) -> None:
        state = {"checks": 0}

        def stop_checker(sketch_id: Any) -> bool:
            state["checks"] += 1
            return state["checks"] > 1

        service = _make_service(
            _duplicate_people_graph(),
            host_merge_caller=_flagging_host([]),
            stop_checker=stop_checker,
            stop_clearer=lambda sketch_id: None,
        )
        summary = service.resolve_all_merges(SKETCH_ID, USER_ID)
        self.assertTrue(summary["stopped"])
        self.assertEqual(summary["individuals_checked"], 1)

    def test_host_error_is_recorded_and_run_continues(self) -> None:
        def failing_host(sketch_id: str, node_id: str) -> Dict[str, Any]:
            if node_id == "n1":
                return {"status": "error", "error": "host down"}
            return {"status": "success", "merges": [], "flagged": [],
                    "distinct": [], "reviewed": 1}

        service = _make_service(
            _duplicate_people_graph(), host_merge_caller=failing_host
        )
        summary = service.resolve_all_merges(SKETCH_ID, USER_ID)
        self.assertEqual(summary["individuals_checked"], 3)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(summary["errors"][0]["error"], "host down")

    def test_host_executing_merge_is_surfaced_as_error(self) -> None:
        def merging_host(sketch_id: str, node_id: str) -> Dict[str, Any]:
            return {
                "status": "success",
                "merges": [{"canonical_id": "n1", "duplicate_id": "n2"}],
                "flagged": [],
                "distinct": [],
                "reviewed": 1,
            }

        service = _make_service(
            _duplicate_people_graph(), host_merge_caller=merging_host
        )
        summary = service.resolve_all_merges(SKETCH_ID, USER_ID)
        self.assertTrue(
            any("propose_only" in e["error"] for e in summary["errors"])
        )


def _locations_graph() -> Any:
    """Locations: geocoded, ungeocoded, imagery-complete, no address."""
    geocoded = _node(
        "l1", "location", "1 Main St, Brazil, US",
        {"address": "1 Main St", "city": "Brazil", "country": "US",
         "zip": "47834", "latitude": 39.5, "longitude": -87.1},
    )
    plain = _node(
        "l2", "location", "2 Oak St, Brazil, US",
        {"address": "2 Oak St", "city": "Brazil", "country": "US",
         "zip": "47834"},
    )
    imaged = _node(
        "l3", "location", "3 Pine St, Brazil, US",
        {"address": "3 Pine St", "city": "Brazil", "country": "US",
         "zip": "47834", "latitude": 39.6, "longitude": -87.2},
    )
    no_address = _node(
        "l4", "location", "Brazil, US",
        {"address": "", "city": "Brazil", "country": "US", "zip": "47834"},
    )
    images = [
        _node("i1", "image", "Satellite overhead of 3 Pine St",
              {"url": "https://example.test/sat.jpg", "source": "google_maps",
               "image_kind": "satellite"}),
        _node("i2", "image", "Map overhead of 3 Pine St",
              {"url": "https://example.test/map.png", "source": "google_maps",
               "image_kind": "map"}),
        _node("i3", "image", "Street View of 3 Pine St",
              {"url": "https://example.test/sv.jpg", "source": "google_maps",
               "image_kind": "street_view"}),
    ]
    edges = [
        _edge("l3", "i1", "HAS_IMAGE"),
        _edge("l3", "i2", "HAS_IMAGE"),
        _edge("l3", "i3", "HAS_IMAGE"),
    ]
    return GraphData(
        nodes=[geocoded, plain, imaged, no_address] + images, edges=edges
    )


class BatchLaunchTests(unittest.TestCase):
    """Geocode-all / imagery-all skip logic and launch counting."""

    def _launcher(self, launched: List[str], duplicate_ids: Any = ()) -> Any:
        def launch(sketch_id: Any, enricher: str, node: Any, user_id: Any) -> Dict[str, Any]:
            launched.append(f"{enricher}:{node.id}")
            return {
                "job_id": f"job-{node.id}",
                "duplicate": node.id in duplicate_ids,
            }

        return launch

    def test_geocode_skips_already_geocoded(self) -> None:
        launched: List[str] = []
        service = _make_service(
            _locations_graph(), job_launcher=self._launcher(launched)
        )
        summary = service.geocode_all(SKETCH_ID, USER_ID)
        # l2 and l4 lack coordinates; l1/l3 are already geocoded.
        self.assertEqual(summary["launched"], 2)
        self.assertEqual(summary["skipped_already_done"], 2)
        self.assertEqual(
            sorted(launched),
            ["location_to_geocode:l2", "location_to_geocode:l4"],
        )
        self.assertEqual(len(summary["job_ids"]), 2)

    def test_duplicate_launch_counts_as_skipped(self) -> None:
        launched: List[str] = []
        service = _make_service(
            _locations_graph(),
            job_launcher=self._launcher(launched, duplicate_ids={"l2"}),
        )
        summary = service.geocode_all(SKETCH_ID, USER_ID)
        self.assertEqual(summary["launched"], 1)
        self.assertEqual(summary["skipped_duplicate"], 1)
        self.assertEqual(summary["skipped"], 3)

    def test_imagery_skips_complete_and_addressless(self) -> None:
        launched: List[str] = []
        service = _make_service(
            _locations_graph(), job_launcher=self._launcher(launched)
        )
        summary = service.imagery_all(SKETCH_ID, USER_ID)
        # l3 has all three kinds; l4 has no street address.
        self.assertEqual(summary["launched"], 2)
        self.assertEqual(summary["skipped_already_done"], 1)
        self.assertEqual(summary["skipped_no_address"], 1)
        self.assertEqual(
            sorted(launched),
            ["location_to_imagery:l1", "location_to_imagery:l2"],
        )

    def test_batch_skips_already_executed_pairs(self) -> None:
        # No-rerun rule: a cancelled geocode job on l2 settles
        # the pair; the batch launches only l4.
        graph = _locations_graph()
        l2 = next(n for n in graph.nodes if n.id == "l2")
        job = SimpleNamespace(
            id="job-old",
            enricher_name="location_to_geocode",
            target_node_uuids=[l2.uuid],
            status="cancelled",
            outcome=None,
            created_at="2026-12-01T10:00:00+00:00",
            updated_at="2026-12-01T10:05:00+00:00",
            completed_at="2026-12-01T10:05:00+00:00",
        )
        launched: List[str] = []
        service = _make_service(
            graph,
            job_launcher=self._launcher(launched),
            job_repo=_FakeJobRepo([job]),
        )
        summary = service.geocode_all(SKETCH_ID, USER_ID)
        self.assertEqual(summary["launched"], 1)
        self.assertEqual(summary["skipped_already_executed"], 1)
        self.assertEqual(launched, ["location_to_geocode:l4"])
        self.assertEqual(
            summary["already_executed"][0]["last_status"], "cancelled"
        )

    def test_missing_enricher_raises_validation_error(self) -> None:
        service = _make_service(
            _locations_graph(),
            job_launcher=self._launcher([]),
            enricher_checker=lambda name: False,
        )
        with self.assertRaises(Exception) as ctx:
            service.geocode_all(SKETCH_ID, USER_ID)
        self.assertIn("location_to_geocode", str(ctx.exception))

    def test_stop_flag_halts_batch(self) -> None:
        launched: List[str] = []
        state = {"checks": 0}

        def stop_checker(sketch_id: Any) -> bool:
            state["checks"] += 1
            return state["checks"] > 1

        service = _make_service(
            _locations_graph(),
            job_launcher=self._launcher(launched),
            stop_checker=stop_checker,
            stop_clearer=lambda sketch_id: None,
        )
        summary = service.geocode_all(SKETCH_ID, USER_ID)
        self.assertTrue(summary["stopped"])
        self.assertEqual(summary["launched"], 1)


class ExportTests(unittest.TestCase):
    """Structured export shape (JSON buckets + CSV zip)."""

    def _export_graph(self) -> Any:
        person = _node(
            "p1", "individual", "John Smith",
            {"full_name": "John Smith", "birth_date": "1990-05",
             "source": "truepeoplesearch",
             "collected_at": "2026-12-01T00:00:00Z",
             "information_classification": "observed",
             "current_address": {"address": "1 Main St", "city": "Brazil"}},
        )
        phone = _node("ph1", "phone", "+18125550100", {"number": "+18125550100"})
        location = _node(
            "l1", "location", "1 Main St, Brazil, US",
            {"address": "1 Main St", "city": "Brazil", "country": "US",
             "zip": "47834", "latitude": 39.5, "longitude": -87.1},
        )
        case = _node("c1", "courtcase", "11D01-2401-CC-000001",
                     {"case_number": "11D01-2401-CC-000001"})
        edges = [
            _edge("p1", "ph1", "HAS_PHONE"),
            _edge("p1", "l1", "LIVES_AT"),
        ]
        return GraphData(nodes=[person, phone, location, case], edges=edges)

    def test_export_buckets_and_provenance(self) -> None:
        service = _make_service(self._export_graph())
        export = service.build_export(SKETCH_ID, USER_ID)
        self.assertEqual(export["counts"]["people"], 1)
        self.assertEqual(export["counts"]["phones"], 1)
        self.assertEqual(export["counts"]["locations"], 1)
        self.assertEqual(export["counts"]["court_cases"], 1)
        self.assertEqual(export["counts"]["relationships"], 2)
        person = export["entities"]["people"][0]
        self.assertEqual(person["label"], "John Smith")
        self.assertEqual(person["provenance"]["source"], "truepeoplesearch")
        self.assertEqual(
            person["provenance"]["information_classification"], "observed"
        )
        rel = export["relationships"][0]
        self.assertIn(rel["label"], ("HAS_PHONE", "LIVES_AT"))
        self.assertTrue(rel["source_label"])
        self.assertTrue(rel["target_label"])
        json.dumps(export)  # must be JSON-serializable

    def test_csv_zip_contents(self) -> None:
        service = _make_service(self._export_graph())
        payload, filename = service.export_csv_zip(SKETCH_ID, USER_ID)
        self.assertTrue(filename.endswith(".zip"))
        archive = zipfile.ZipFile(io.BytesIO(payload))
        names = set(archive.namelist())
        self.assertIn("manifest.json", names)
        self.assertIn("people.csv", names)
        self.assertIn("relationships.csv", names)
        manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual(manifest["counts"]["people"], 1)
        people_csv = archive.read("people.csv").decode("utf-8")
        rows = list(csv.DictReader(io.StringIO(people_csv)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["full_name"], "John Smith")
        # Nested property values are JSON-encoded in CSV cells.
        self.assertIn("1 Main St", rows[0]["current_address"])
        rel_rows = list(
            csv.DictReader(
                io.StringIO(archive.read("relationships.csv").decode("utf-8"))
            )
        )
        self.assertEqual(len(rel_rows), 2)


# ---------------------------------------------------------------------------
# Track I4: dedup_partials + resync_properties commands
# ---------------------------------------------------------------------------

def _load_i4_modules() -> None:
    """Register partial_identifiers + I4 core services for commands."""
    pkg = types.ModuleType("flowsint_enrichers")
    pkg.__path__ = []
    sys.modules.setdefault("flowsint_enrichers", pkg)
    _load_module(
        "flowsint_enrichers.partial_identifiers",
        ROOT / "enrichers" / "partial_identifiers.py",
    )
    _load_module(
        "flowsint_core.core.services.property_sync",
        CORE / "services" / "property_sync.py",
    )
    _load_module(
        "flowsint_core.core.services.partial_reconciliation",
        CORE / "services" / "partial_reconciliation.py",
    )


_load_i4_modules()


class _WritableFakeGraph:
    """Writable graph-service double over real GraphNode objects."""

    def __init__(self, graph: Any) -> None:
        self._nodes = {n.id: n for n in graph.nodes}
        self._edges = list(graph.edges)
        self.deleted: set = set()
        self.update_calls: List[Any] = []
        self._seq = 0

    def get_sketch_graph(self) -> Any:
        nodes = [n for n in self._nodes.values() if n.id not in self.deleted]
        edges = [
            e for e in self._edges
            if e.source not in self.deleted and e.target not in self.deleted
        ]
        return GraphData(nodes=nodes, edges=edges)

    def update_node(self, element_id: str, updates: Dict[str, Any]) -> None:
        self.update_calls.append((element_id, updates))
        node = self._nodes[element_id]
        props = dict(node.nodeProperties or {})
        props.update(updates.get("nodeProperties") or {})
        node.nodeProperties = props
        if updates.get("nodeLabel"):
            node.nodeLabel = updates["nodeLabel"]

    def create_relationship_by_element_id(
        self, from_element_id: str, to_element_id: str,
        rel_label: str, properties: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self._seq += 1
        edge = GraphEdge(
            id=f"e-new-{self._seq}", uuid=str(uuid.uuid4()),
            source=from_element_id, target=to_element_id,
            label=rel_label, properties=properties or {},
        )
        self._edges.append(edge)
        return {"id": edge.id, "uuid": edge.uuid}

    def update_relationship(
        self, element_id: str, properties: Dict[str, Any]
    ) -> None:
        for edge in self._edges:
            if edge.id == element_id:
                edge.properties = dict(properties)

    def delete_nodes(self, element_ids: List[str]) -> int:
        count = 0
        for nid in element_ids:
            if nid not in self.deleted:
                self.deleted.add(nid)
                count += 1
        return count


def _i4_graph() -> Any:
    """Farrah + full/partial 1501 locations + duplicate phones."""
    person = _node(
        "p1", "individual", "Farrah Johnson",
        {"full_name": "Farrah Johnson", "phones": [], "emails": [],
         "aliases": []},
        node_uuid="uuid-farrah",
    )
    full = _node(
        "l-full", "location", "1501 5th Ave, Terre Haute, IN 47805",
        {"address": "1501 5th Ave", "city": "Terre Haute", "state": "IN",
         "zip": "47805", "country": "US"},
        node_uuid="uuid-loc-full",
    )
    partial = _node(
        "l-part", "location", "1501 xxx xxx, Terre Haute",
        {"address": "1501 xxx xxx", "city": "Terre Haute", "state": "IN",
         "zip": "", "country": "US", "address_partial": True},
        node_uuid="uuid-loc-part",
    )
    phone_a = _node("ph1", "phone", "8122978184",
                    {"number": "8122978184"}, node_uuid="uuid-ph1")
    phone_b = _node("ph2", "phone", "(812) 297-8184",
                    {"number": "(812) 297-8184"}, node_uuid="uuid-ph2")
    edges = [
        _edge("p1", "l-full", "LIVES_AT"),
        _edge("p1", "l-part", "LIVES_AT"),
        _edge("p1", "ph1", "HAS_PHONE"),
        _edge("p1", "ph2", "HAS_PHONE"),
    ]
    return GraphData(
        nodes=[person, full, partial, phone_a, phone_b], edges=edges
    )


def _i4_service(fake: _WritableFakeGraph) -> Any:
    """SketchCommandsService wired to the writable fake graph."""
    return _make_service(
        fake.get_sketch_graph(),
        graph_service_factory=lambda **_kw: fake,
    )


class DedupPartialsCommandTests(unittest.TestCase):
    """dedup_partials dry-run/apply + resync_properties (Track I4)."""

    def test_dedup_dry_run_writes_nothing(self) -> None:
        fake = _WritableFakeGraph(_i4_graph())
        service = _i4_service(fake)
        summary = service.dedup_partials(SKETCH_ID, USER_ID, dry_run=True)
        self.assertTrue(summary["dry_run"])
        self.assertGreaterEqual(summary["actions_planned"], 2)
        self.assertEqual(fake.deleted, set())
        self.assertEqual(fake.update_calls, [])
        titles = [r["title"] for r in service._activity_rows]
        self.assertTrue(any("dry run" in t for t in titles))

    def test_dedup_apply_merges_and_resyncs(self) -> None:
        fake = _WritableFakeGraph(_i4_graph())
        service = _i4_service(fake)
        summary = service.dedup_partials(SKETCH_ID, USER_ID, dry_run=False)
        self.assertFalse(summary["dry_run"])
        self.assertGreaterEqual(summary["actions_applied"], 2)
        self.assertIn("merge_location_node", summary["actions_by_kind"])
        self.assertIn("merge_phone_node", summary["actions_by_kind"])
        self.assertIn("l-part", fake.deleted)
        person = fake._nodes["p1"].nodeProperties
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")
        self.assertEqual(person["phones"], ["8122978184"])
        evidence = json.loads(
            fake._nodes["l-full"].nodeProperties["address_evidence"]
        )
        self.assertTrue(evidence)

    def test_resync_properties_without_merging(self) -> None:
        fake = _WritableFakeGraph(_i4_graph())
        service = _i4_service(fake)
        summary = service.resync_properties(SKETCH_ID, USER_ID)
        self.assertGreaterEqual(summary["people_changed"], 1)
        self.assertEqual(fake.deleted, set())  # resync never merges
        person = fake._nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184"])
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")


if __name__ == "__main__":
    unittest.main()
