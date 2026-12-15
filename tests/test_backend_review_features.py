"""Pure-unit tests for review backend features (2026-12-15).

Covers pathfinding, exports (GraphML XML / STIX JSON / HTML / PDF),
identifier normalization, evidence hashing, watchlist diffing,
RBAC role checks, and the batched-search Cypher builders. No DB,
Neo4j, or network required. Modules are loaded by file path (the
repo test pattern) to avoid package-init side effects.
"""
import importlib.util
import json
import sys
import types
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SVC = ROOT / "flowsint-core" / "src" / "flowsint_core" / "core" / "services"


def _package(name):
    """Register a stub package so relative imports resolve."""
    pkg = types.ModuleType(name)
    pkg.__path__ = []
    sys.modules[name] = pkg
    return pkg


def _load(name, filename):
    """Load a service module by path under its canonical name."""
    spec = importlib.util.spec_from_file_location(name, SVC / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_SAVED_MODULES = {k: sys.modules.get(k) for k in list(sys.modules)}
_package("flowsint_core")
_package("flowsint_core.core")
_package("flowsint_core.core.services")
# Stubs for search_service's heavy relative imports (not under test).
_proj = _package("flowsint_core.core.custom_type_projection")
_proj.project_serialized_entity = lambda props: props
_graph = _package("flowsint_core.core.graph")
_graph.create_graph_service = lambda **kw: None
_repos = _package("flowsint_core.core.repositories")
_repos.InvestigationRepository = object
_repos.SketchRepository = object
_base = _package("flowsint_core.core.services.base")
_base.BaseService = object
_lineage = _package("flowsint_core.core.services.lineage_service")
_lineage.normalize_graph = lambda graph: ([], [])

access_control = _load("flowsint_core.core.services.access_control", "access_control.py")
evidence_archive = _load("flowsint_core.core.services.evidence_archive", "evidence_archive.py")
global_entities = _load("flowsint_core.core.services.global_entities", "global_entities.py")
pathfinding = _load("flowsint_core.core.services.pathfinding", "pathfinding.py")
report_export = _load("flowsint_core.core.services.report_export", "report_export.py")
search_service = _load("flowsint_core.core.services.search_service", "search_service.py")
watchlists = _load("flowsint_core.core.services.watchlists", "watchlists.py")

RoleDeniedError = access_control.RoleDeniedError
effective_role = access_control.effective_role
require_role = access_control.require_role
role_allows = access_control.role_allows
build_archive_manifest = evidence_archive.build_archive_manifest
build_evidence_archive = evidence_archive.build_evidence_archive
hash_payload = evidence_archive.hash_payload
stamp_evidence_hash = evidence_archive.stamp_evidence_hash
verify_evidence_hash = evidence_archive.verify_evidence_hash
identifiers_from_node = global_entities.identifiers_from_node
infer_kind = global_entities.infer_kind
normalize_identifier = global_entities.normalize_identifier
normalize_name = global_entities.normalize_name
normalize_phone = global_entities.normalize_phone
bfs_shortest_path = pathfinding.bfs_shortest_path
build_adjacency = pathfinding.build_adjacency
k_shortest_paths = pathfinding.k_shortest_paths
shared_neighbors = pathfinding.shared_neighbors
shortest_path_cypher = pathfinding.shortest_path_cypher
to_graphml = report_export.to_graphml
to_html_report = report_export.to_html_report
to_pdf_report = report_export.to_pdf_report
to_stix_bundle = report_export.to_stix_bundle
build_search_cypher = search_service.build_search_cypher
ensure_fulltext_indexes = search_service.ensure_fulltext_indexes
fulltext_index_statements = search_service.fulltext_index_statements
normalize_search_row = search_service.normalize_search_row
phone_digit_regex = search_service.phone_digit_regex
diff_snapshots = watchlists.diff_snapshots
normalize_watchlist_identifiers = watchlists.normalize_watchlist_identifiers
watchlist_beat_schedule = watchlists.watchlist_beat_schedule

# Restore sys.modules so stub packages never pollute other test
# modules collected in the same run (loaded modules above keep
# their already-resolved references).
for _name in list(sys.modules):
    if _name not in _SAVED_MODULES:
        del sys.modules[_name]
for _name, _module in _SAVED_MODULES.items():
    if _module is not None:
        sys.modules[_name] = _module
del _SAVED_MODULES

NODES = [
    {"uuid": "a", "label": "Alice <Admin>", "type": "Individual",
     "props": {"full_name": "Alice A", "phones": ["(812) 555-0100"]}},
    {"uuid": "b", "label": "8125550100", "type": "Phone", "props": {}},
    {"uuid": "c", "label": "Bob", "type": "Individual", "props": {}},
    {"uuid": "d", "label": "alice@example.com", "type": "Email", "props": {}},
]
EDGES = [
    {"id": "e1", "source": "a", "target": "b", "label": "HAS_PHONE", "props": {}},
    {"id": "e2", "source": "c", "target": "b", "label": "HAS_PHONE", "props": {}},
    {"id": "e3", "source": "a", "target": "d", "label": "HAS_EMAIL", "props": {}},
    {"id": "e4", "source": "a", "target": "c", "label": "KNOWS", "props": {}},
]


def test_pathfinding_bfs_and_k_shortest():
    adj = build_adjacency(NODES, EDGES)
    assert bfs_shortest_path(adj, "a", "c") == ["a", "c"]
    assert bfs_shortest_path(adj, "a", "missing") is None
    paths = k_shortest_paths(adj, "a", "c", k=3)
    assert paths[0] == ["a", "c"]
    assert ["a", "b", "c"] in paths
    assert all(len(p) == len(set(p)) for p in paths)  # simple paths
    assert k_shortest_paths(adj, "a", "a") == [["a"]]


def test_shared_neighbors():
    adj = build_adjacency(NODES, EDGES)
    shared = shared_neighbors(adj, "a", "c")
    assert [s["node_id"] for s in shared] == ["b"]
    assert shared[0]["labels_from_a"] == ["HAS_PHONE"]


def test_shortest_path_cypher_scoped():
    cypher = shortest_path_cypher(4)
    assert "shortestPath" in cypher and "[*..4]" in cypher
    assert "sketch_id = $sketch_id" in cypher
    assert "deleted_at IS NULL" in cypher
    try:
        shortest_path_cypher(99)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_graphml_is_valid_xml():
    root = ET.fromstring(to_graphml(NODES, EDGES, "test"))
    ns = "{http://graphml.graphdrawing.org/xmlns}"
    assert len(root.findall(f".//{ns}node")) == 4
    assert len(root.findall(f".//{ns}edge")) == 4


def test_stix_bundle_shape():
    bundle = to_stix_bundle(NODES, EDGES, "case")
    assert bundle["type"] == "bundle"
    types = [o["type"] for o in bundle["objects"]]
    assert types.count("identity") == 2
    assert "email-addr" in types and "relationship" in types
    assert "report" in types
    json.dumps(bundle)  # serializable
    # Deterministic ids across re-exports.
    again = to_stix_bundle(NODES, EDGES, "case")
    assert [o["id"] for o in bundle["objects"]] == [o["id"] for o in again["objects"]]


def test_html_escapes_and_pdf_valid():
    page = to_html_report(NODES, EDGES, "Case <1>")
    assert "Alice &lt;Admin&gt;" in page and "<Admin>" not in page
    pdf = to_pdf_report(NODES, EDGES, "Case")
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in pdf


def test_normalization():
    assert normalize_phone("+1 (812) 555-0100") == "8125550100"
    assert normalize_phone("812.555.0100") == "8125550100"
    assert normalize_identifier("email", " Alice@Example.COM ") == "alice@example.com"
    assert normalize_name("José  O'Brien-Smith") == "jose o brien smith"
    assert normalize_identifier("username", "@Alice") == "alice"
    assert normalize_identifier("domain", "https://www.Example.com/x") == "example.com"
    assert infer_kind("(812) 555-0100") == "phone"
    assert infer_kind("a@b.com") == "email"


def test_identifiers_from_node():
    idents = identifiers_from_node(NODES[0])
    kinds = {(i["kind"], i["normalized"]) for i in idents}
    assert ("name", "alice a") in kinds
    assert ("phone", "8125550100") in kinds


def test_evidence_hashing_round_trip():
    record = {"title": "Doc", "source_url": "https://x.test", "outcome": {"status": "succeeded"}}
    digest = stamp_evidence_hash(record)
    assert len(digest) == 64
    assert verify_evidence_hash(record) is True
    record["title"] = "Tampered"
    assert verify_evidence_hash(record) is False
    assert verify_evidence_hash({"title": "legacy"}) is None
    assert hash_payload({"b": 1, "a": 2}) == hash_payload({"a": 2, "b": 1})


def test_evidence_archive_manifest():
    records = [{"id": "1", "title": "A"}, {"id": "2", "title": "B"}]
    manifest = build_archive_manifest(records)
    assert manifest["count"] == 2 and len(manifest["manifest_sha256"]) == 64
    archive = build_evidence_archive(records)
    assert archive[:2] == b"PK"  # zip


def test_watchlist_diff():
    first = diff_snapshots(None, {"alice": ["s1:n1"]})
    assert first["first_check"] is True and first["changed"] is True
    diff = diff_snapshots({"alice": ["s1:n1"]}, {"alice": ["s1:n1", "s2:n2"], "bob": ["s1:n3"]})
    assert diff["new_identifiers"] == ["bob"]
    assert diff["new_occurrences"]["alice"] == ["s2:n2"]
    assert diff_snapshots({"a": ["x"]}, {"a": ["x"]})["changed"] is False
    assert normalize_watchlist_identifiers("phone", ["(812) 555-0100", "8125550100"]) == ["8125550100"]
    # Beat schedule ships disabled.
    assert watchlist_beat_schedule() == {}


def test_rbac_roles():
    assert effective_role(["viewer", "editor"]) == "editor"
    assert role_allows("viewer", "read") is True
    assert role_allows("viewer", "update") is False
    assert role_allows("owner", "delete") is True
    assert role_allows(None, "read") is False
    assert role_allows("admin", "bogus-action") is False
    assert require_role(["viewer", "admin"], "manage") == "admin"
    try:
        require_role("viewer", "update")
        raise AssertionError("expected RoleDeniedError")
    except RoleDeniedError:
        pass


def test_search_cypher_and_helpers():
    cypher = build_search_cypher()
    assert "n.sketch_id IN $sketch_ids" in cypher
    assert "n.deleted_at IS NULL" in cypher
    assert "CONTAINS $q" in cypher
    assert phone_digit_regex("812") == r".*8\D*1\D*2.*"
    statements = fulltext_index_statements(["Individual"])
    assert "IF NOT EXISTS" in statements[0]
    ran = []
    done = ensure_fulltext_indexes(lambda c, p: ran.append(c))
    assert len(done) == len(ran) > 0
    # Failing runner: helper swallows, CONTAINS fallback unaffected.
    def boom(c, p):
        raise RuntimeError("no fulltext")
    assert ensure_fulltext_indexes(boom) == []


def test_normalize_search_row():
    node = normalize_search_row({
        "sketch_id": "s1", "element_id": "4:x:1", "labels": ["Individual"],
        "data": {"uuid": "u1", "nodeLabel": "Alice", "nodeType": "Individual",
                 "sketch_id": "s1", "nodeProperties.full_name": "Alice A",
                 "nodeMetadata.x": 1},
    })
    assert node["uuid"] == "u1" and node["label"] == "Alice"
    assert node["props"]["full_name"] == "Alice A"
    assert "nodeMetadata.x" not in node["props"]
