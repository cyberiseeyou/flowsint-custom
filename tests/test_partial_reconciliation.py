"""Track I4 tests: partial-data reconciliation + node property sync.

Covers:
- Partial street-address parsing/matching (Mat's 1501 shape),
  completion, assembled completions, ambiguity refusal.
- The core reconciliation pass (plan/apply/reconcile_sketch)
  over a fake graph service: partial+full merge to evidence,
  in-place completion, equivalent-full merge, phone/email node
  dedup, prop partial completion/demotion, dry-run purity,
  person scoping.
- Property sync: current vs past address by validity period,
  residence-edge gating (OWNS parcels are not residences),
  identifier derivation, alias union, seed protection, masked
  preservation on standalone resync, sync after merge.
- Enricher write-time prevention (write_address_reconciled):
  evidence-only partials, in-place completion, per-person
  tracker isolation.
- Entity-resolution address corroboration + merge union.

Run: python3 -m unittest tests.test_partial_reconciliation
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "tests"))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
pi = HANDLES["partial_identifiers"]
oc = HANDLES["osint_common"]
T = HANDLES["types"]

import entity_resolution as er  # noqa: E402


def _load_core_service(name: str, filename: str) -> Any:
    """Load a flowsint_core service module under stub packages."""
    services_pkg = sys.modules.get("flowsint_core.core.services")
    if services_pkg is None:
        services_pkg = types.ModuleType("flowsint_core.core.services")
        services_pkg.__path__ = []
        sys.modules["flowsint_core.core.services"] = services_pkg
    path = (
        ROOT / "docker" / "patches" / "collections" / "flowsint-core"
        / "src" / "flowsint_core" / "core" / "services" / filename
    )
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ps = _load_core_service(
    "flowsint_core.core.services.property_sync", "property_sync.py"
)
pr = _load_core_service(
    "flowsint_core.core.services.partial_reconciliation",
    "partial_reconciliation.py",
)

FULL_1501 = {"street": "1501 5th Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47805"}


# ---------------------------------------------------------------------------
# Fake graph service (core seams: get_sketch_graph / update_node /
# create_relationship_by_element_id / update_relationship / delete_nodes)
# ---------------------------------------------------------------------------

class FakeNode:
    """GraphNode stand-in with dict nodeProperties."""

    def __init__(self, nid: str, uuid: str, ntype: str, label: str,
                 props: Dict[str, Any]) -> None:
        self.id = nid
        self.uuid = uuid
        self.nodeType = ntype
        self.nodeLabel = label
        self.nodeProperties = dict(props)
        self.deleted = False


class FakeGraphService:
    """In-memory graph service honoring soft-delete semantics."""

    def __init__(self) -> None:
        self.nodes: Dict[str, FakeNode] = {}
        self.edges: List[Dict[str, Any]] = []
        self._edge_seq = 0
        self.update_calls: List[Any] = []

    def add_node(self, node: FakeNode) -> FakeNode:
        self.nodes[node.id] = node
        return node

    def add_edge(self, source: str, target: str, label: str,
                 properties: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self._edge_seq += 1
        edge = {
            "id": f"e{self._edge_seq}",
            "uuid": f"edge-uuid-{self._edge_seq}",
            "source": source, "target": target, "label": label,
            "properties": dict(properties or {}),
            "deleted": False,
        }
        edge["properties"].setdefault("uuid", edge["uuid"])
        self.edges.append(edge)
        return edge

    def get_sketch_graph(self) -> Any:
        live_nodes = [n for n in self.nodes.values() if not n.deleted]
        live_edges = [
            types.SimpleNamespace(
                id=e["id"], uuid=e["uuid"], source=e["source"],
                target=e["target"], label=e["label"],
                properties=dict(e["properties"]),
            )
            for e in self.edges
            if not e["deleted"]
            and not self.nodes[e["source"]].deleted
            and not self.nodes[e["target"]].deleted
        ]
        return types.SimpleNamespace(nodes=live_nodes, edges=live_edges)

    def update_node(self, element_id: str, updates: Dict[str, Any]) -> None:
        self.update_calls.append((element_id, updates))
        node = self.nodes[element_id]
        props = updates.get("nodeProperties") or {}
        node.nodeProperties.update(props)
        if updates.get("nodeLabel"):
            node.nodeLabel = updates["nodeLabel"]

    def create_relationship_by_element_id(
        self, from_element_id: str, to_element_id: str,
        rel_label: str, properties: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        edge = self.add_edge(from_element_id, to_element_id, rel_label, properties)
        return {"id": edge["id"], "uuid": edge["uuid"]}

    def update_relationship(self, element_id: str, properties: Dict[str, Any]) -> None:
        for edge in self.edges:
            if edge["id"] == element_id:
                edge["properties"] = dict(properties)

    def delete_nodes(self, element_ids: List[str]) -> int:
        count = 0
        for nid in element_ids:
            if nid in self.nodes and not self.nodes[nid].deleted:
                self.nodes[nid].deleted = True
                count += 1
        return count

    # -- assertion helpers --
    def live_locations(self) -> List[FakeNode]:
        return [n for n in self.nodes.values()
                if n.nodeType == "Location" and not n.deleted]

    def live_edges_between(self, a: str, b: str, label: str) -> List[Dict[str, Any]]:
        return [e for e in self.edges
                if not e["deleted"] and e["label"] == label
                and {e["source"], e["target"]} == {a, b}
                and not self.nodes[e["source"]].deleted
                and not self.nodes[e["target"]].deleted]


def person_node(nid: str = "p1", uuid: str = "person-1",
                name: str = "Farrah Johnson",
                **props: Any) -> FakeNode:
    base: Dict[str, Any] = {"full_name": name, "phones": [], "emails": [],
                            "aliases": []}
    base.update(props)
    return FakeNode(nid, uuid, "Individual", name, base)


def location_node(nid: str, uuid: str, address: str, city: str = "Terre Haute",
                  state: str = "IN", zip_code: str = "47805",
                  **props: Any) -> FakeNode:
    base: Dict[str, Any] = {"address": address, "city": city, "state": state,
                            "zip": zip_code, "country": "US"}
    base.update(props)
    label = f"{address}, {city}, {state} {zip_code}".strip()
    return FakeNode(nid, uuid, "Location", label, base)


def phone_node(nid: str, uuid: str, number: str, **props: Any) -> FakeNode:
    base: Dict[str, Any] = {"number": number}
    base.update(props)
    return FakeNode(nid, uuid, "Phone", number, base)


def email_node(nid: str, uuid: str, email: str, **props: Any) -> FakeNode:
    base: Dict[str, Any] = {"email": email}
    base.update(props)
    return FakeNode(nid, uuid, "Email", email, base)


# ---------------------------------------------------------------------------
# 1. Address partial parsing / matching
# ---------------------------------------------------------------------------

class TestAddressMatching(unittest.TestCase):
    """Mat's 1501 shape and the matching rules around it."""

    def test_mat_1501_partial_matches_full_strong(self) -> None:
        partial = pi.parse_address_components("1501 xxx xxx Terre Haute")
        full = pi.parse_address_components(FULL_1501)
        check = pi.address_partial_check(partial, full)
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "strong")

    def test_wrong_house_number_rejected(self) -> None:
        partial = pi.parse_address_components("1502 xxx xxx, Terre Haute, IN")
        full = pi.parse_address_components(FULL_1501)
        self.assertEqual(
            pi.address_partial_check(partial, full)["verdict"], "inconsistent"
        )

    def test_wrong_street_token_rejected(self) -> None:
        partial = pi.parse_address_components("1501 6th Ave, Terre Haute, IN")
        full = pi.parse_address_components(FULL_1501)
        self.assertEqual(
            pi.address_partial_check(partial, full)["verdict"], "inconsistent"
        )

    def test_suffix_and_case_equivalence(self) -> None:
        a = pi.parse_address_components(FULL_1501)
        b = pi.parse_address_components(
            {"street": "1501 5TH AVENUE", "city": "terre haute",
             "state": "IN", "zip": "47805"}
        )
        self.assertTrue(pi.addresses_equivalent(a, b))

    def test_ordinal_word_equivalence(self) -> None:
        a = pi.parse_address_components(FULL_1501)
        b = pi.parse_address_components(
            {"street": "1501 Fifth Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47805"}
        )
        self.assertTrue(pi.addresses_equivalent(a, b))

    def test_zip_conflict_blocks_equivalence(self) -> None:
        a = pi.parse_address_components(FULL_1501)
        b = pi.parse_address_components(
            {"street": "1501 5th Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47804"}
        )
        self.assertFalse(pi.addresses_equivalent(a, b))

    def test_street_only_partial_is_weak(self) -> None:
        partial = pi.parse_address_components(
            {"street": "5th Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47805"}
        )
        full = pi.parse_address_components(FULL_1501)
        check = pi.address_partial_check(partial, full)
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "weak")

    def test_city_only_partial_unique_vs_ambiguous(self) -> None:
        partial = pi.parse_address_components(
            {"street": "", "city": "Terre Haute", "state": "IN"}
        )
        full_a = pi.parse_address_components(FULL_1501)
        full_b = pi.parse_address_components(
            {"street": "22 Oak St", "city": "Terre Haute",
             "state": "IN", "zip": "47807"}
        )
        unique = pi.find_address_match(partial, [("a", full_a)])
        self.assertEqual(unique["match"], "a")
        both = pi.find_address_match(partial, [("a", full_a), ("b", full_b)])
        self.assertIsNone(both["match"])
        self.assertTrue(both["ambiguous"])

    def test_partial_covers(self) -> None:
        fuller = pi.parse_address_components(
            {"street": "1501 5th Ave", "city": "Terre Haute", "state": "IN"}
        )
        fuller["complete"] = False
        lesser = pi.parse_address_components("1501 xxx xxx Terre Haute")
        self.assertTrue(pi.address_partial_covers(fuller, lesser))
        self.assertFalse(pi.address_partial_covers(lesser, fuller))

    def test_completion_record(self) -> None:
        partial = pi.parse_address_components("1501 xxx xxx Terre Haute")
        full = pi.parse_address_components(FULL_1501)
        record = pi.complete_address_partial(partial, full, "test")
        self.assertIsNotNone(record)
        self.assertEqual(record["kind"], "address")
        self.assertIn("1501 5th Ave", record["full"])

    def test_assembled_completion_from_masks(self) -> None:
        house_mask = pi.parse_address_components("1501 xxx xxx Terre Haute")
        street_mask = pi.parse_address_components(
            {"street": "5th Ave", "city": "Terre Haute", "state": "IN"}
        )
        merged = pi.merge_address_partials(
            [], [house_mask, street_mask], "test", "2026-12-07T00:00:00Z"
        )
        assembled = [m for m in merged if m.get("complete")]
        self.assertEqual(len(assembled), 1)
        self.assertTrue(assembled[0].get("assembled"))
        self.assertEqual(assembled[0]["house_number"], "1501")

    def test_format_address_ordinal(self) -> None:
        full = pi.parse_address_components(FULL_1501)
        self.assertEqual(
            pi.format_address(full), "1501 5th Ave, Terre Haute, IN 47805"
        )


# ---------------------------------------------------------------------------
# 2. Core reconciliation pass
# ---------------------------------------------------------------------------

class TestReconcile(unittest.TestCase):
    """Plan/apply/reconcile_sketch over the fake graph."""

    def _mat_graph(self) -> FakeGraphService:
        """Person + full 1501 5th Ave + partial 1501 xxx xxx."""
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(location_node("l-full", "loc-full", "1501 5th Ave"))
        graph.add_node(location_node(
            "l-part", "loc-part", "1501 xxx xxx", zip_code="",
            address_partial=True,
        ))
        graph.add_edge("p1", "l-full", "LIVES_AT",
                       {"valid_from": "2022-01", "source": "tps"})
        graph.add_edge("p1", "l-part", "LIVES_AT",
                       {"valid_from": "2021-06", "source": "thatsthem"})
        return graph

    def test_partial_becomes_evidence_one_address(self) -> None:
        graph = self._mat_graph()
        result = pr.reconcile_sketch(graph, actor="test")
        locations = graph.live_locations()
        self.assertEqual(len(locations), 1)
        survivor = locations[0]
        self.assertEqual(survivor.id, "l-full")
        evidence = json.loads(survivor.nodeProperties["address_evidence"])
        self.assertTrue(any("1501" in str(e.get("partial_raw")) for e in evidence))
        self.assertTrue(graph.nodes["l-part"].deleted)
        # Residence edge survives with unioned validity (earliest from).
        edges = graph.live_edges_between("p1", "l-full", "LIVES_AT")
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["properties"]["valid_from"], "2021-06")
        # Property sync ran: current_address is the full address.
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")
        self.assertGreaterEqual(result["actions_applied"], 1)

    def test_partial_first_full_later_completes_in_place(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node(current_address=dict(
            address="1501 5th Ave", city="Terre Haute", state="IN",
            zip="47805", country="US",
        )))
        graph.add_node(location_node(
            "l-part", "loc-part", "5th Ave", address_partial=True,
        ))
        graph.add_edge("p1", "l-part", "LIVES_AT", {"valid_from": "2023-03"})
        result = pr.reconcile_sketch(graph, actor="test")
        locations = graph.live_locations()
        self.assertEqual(len(locations), 1)
        node = locations[0]
        self.assertEqual(node.id, "l-part")
        self.assertEqual(node.nodeProperties["address"], "1501 5th Ave")
        self.assertFalse(node.nodeProperties["address_partial"])
        self.assertEqual(node.nodeProperties["partial_address"], "")
        completed = json.loads(node.nodeProperties["completed_partials"])
        self.assertEqual(completed[0]["kind"], "address")
        kinds = [a["kind"] for a in result["applied"] if a.get("applied")]
        self.assertIn("complete_location_in_place", kinds)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")

    def test_equivalent_fulls_merge(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(location_node("l1", "loc-1", "1501 5th Ave"))
        graph.add_node(location_node("l2", "loc-2", "1501 5TH AVENUE"))
        graph.add_edge("p1", "l1", "LIVES_AT", {"valid_from": "2020-01"})
        graph.add_edge("p1", "l2", "LIVED_AT",
                       {"valid_from": "2019-01", "valid_until": "2020-01"})
        pr.reconcile_sketch(graph, actor="test")
        self.assertEqual(len(graph.live_locations()), 1)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["previous_addresses"], [])

    def test_duplicate_and_masked_phone_nodes_merge(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(phone_node("ph1", "phone-1", "8122978184"))
        graph.add_node(phone_node("ph2", "phone-2", "(812) 297-8184"))
        graph.add_node(phone_node("ph3", "phone-3", "812-297-****"))
        for nid in ("ph1", "ph2", "ph3"):
            graph.add_edge("p1", nid, "HAS_PHONE", {"source": "tps"})
        result = pr.reconcile_sketch(graph, actor="test")
        live = [n for n in graph.nodes.values()
                if n.nodeType == "Phone" and not n.deleted]
        self.assertEqual(len(live), 1)
        evidence = json.loads(live[0].nodeProperties["identifier_evidence"])
        self.assertGreaterEqual(len(evidence), 2)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184"])
        kinds = [a["kind"] for a in result["applied"] if a.get("applied")]
        self.assertEqual(kinds.count("merge_phone_node"), 2)

    def test_prop_partial_completes_and_masked_demotes(self) -> None:
        graph = FakeGraphService()
        partial = pi.parse_partial_phone("812-297-****")
        graph.add_node(person_node(
            partial_phones=json.dumps([partial]),
            phones=["812-297-****"],
            emails=["f***@example.com", "farrah@example.com"],
        ))
        graph.add_node(phone_node("ph1", "phone-1", "8122978184"))
        graph.add_edge("p1", "ph1", "HAS_PHONE", {})
        pr.reconcile_sketch(graph, actor="test")
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184"])
        self.assertEqual(json.loads(person["partial_phones"]), [])
        self.assertEqual(person["emails"], ["farrah@example.com"])
        completed = json.loads(person["completed_partials"])
        kinds = {c["kind"] for c in completed}
        self.assertIn("phone", kinds)

    def test_ambiguous_partial_never_guessed(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(location_node("l1", "loc-1", "1501 5th Ave"))
        graph.add_node(location_node("l2", "loc-2", "22 Oak St", zip_code="47807"))
        graph.add_node(location_node("lc", "loc-city", "", zip_code="",
                                     address_partial=True))
        graph.add_edge("p1", "l1", "LIVES_AT", {})
        graph.add_edge("p1", "l2", "LIVED_AT", {"valid_until": "2020-01"})
        graph.add_edge("p1", "lc", "LIVED_AT", {})
        result = pr.reconcile_sketch(graph, actor="test")
        self.assertFalse(graph.nodes["lc"].deleted)
        ambiguous = [a for a in result["ambiguous"]
                     if a["kind"] == "ambiguous_partial_address"]
        self.assertTrue(ambiguous)

    def test_dry_run_writes_nothing(self) -> None:
        graph = self._mat_graph()
        result = pr.reconcile_sketch(graph, dry_run=True, actor="test")
        self.assertGreaterEqual(result["actions_planned"], 1)
        self.assertFalse(graph.nodes["l-part"].deleted)
        self.assertEqual(graph.update_calls, [])
        self.assertNotIn("current_address", graph.nodes["p1"].nodeProperties)

    def test_scoped_run_leaves_other_people_alone(self) -> None:
        graph = self._mat_graph()
        graph.add_node(person_node("p2", "person-2", "Other Person"))
        graph.add_node(phone_node("ph-a", "phone-a", "8125550100"))
        graph.add_node(phone_node("ph-b", "phone-b", "(812) 555-0100"))
        graph.add_edge("p2", "ph-a", "HAS_PHONE", {})
        graph.add_edge("p2", "ph-b", "HAS_PHONE", {})
        pr.reconcile_sketch(graph, person_uuids=["person-1"], actor="test")
        # Scoped person's duplicate merged; other person's untouched.
        self.assertTrue(graph.nodes["l-part"].deleted)
        self.assertFalse(graph.nodes["ph-a"].deleted)
        self.assertFalse(graph.nodes["ph-b"].deleted)

    def test_seeded_duplicate_dataset_counts(self) -> None:
        graph = self._mat_graph()
        graph.add_node(phone_node("ph1", "phone-1", "8122978184"))
        graph.add_node(phone_node("ph2", "phone-2", "8122978184"))
        graph.add_node(email_node("em1", "email-1", "Farrah@Example.com"))
        graph.add_node(email_node("em2", "email-2", "farrah@example.com"))
        for nid, label in (("ph1", "HAS_PHONE"), ("ph2", "HAS_PHONE"),
                           ("em1", "HAS_EMAIL"), ("em2", "HAS_EMAIL")):
            graph.add_edge("p1", nid, label, {})
        nodes, edges = ps.normalize_graph(graph.get_sketch_graph())
        plan = pr.plan_reconciliation(nodes, edges)
        kinds: Dict[str, int] = {}
        for action in plan["actions"]:
            kinds[action["kind"]] = kinds.get(action["kind"], 0) + 1
        self.assertEqual(kinds.get("merge_location_node"), 1)
        self.assertEqual(kinds.get("merge_phone_node"), 1)
        self.assertEqual(kinds.get("merge_email_node"), 1)
        result = pr.reconcile_sketch(graph, actor="test")
        self.assertEqual(result["actions_applied"], result["actions_planned"])
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184"])
        self.assertEqual(person["emails"], ["farrah@example.com"])


# ---------------------------------------------------------------------------
# 3. Property sync
# ---------------------------------------------------------------------------

class TestPropertySync(unittest.TestCase):
    """Derived props recomputed from the graph."""

    def _sync(self, graph: FakeGraphService) -> Dict[str, Any]:
        return ps.sync_sketch_properties(graph, actor="test")

    def test_current_vs_past_by_period(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(location_node("l-old", "loc-old", "22 Oak St",
                                     zip_code="47807"))
        graph.add_node(location_node("l-mid", "loc-mid", "9 Pine Rd",
                                     zip_code="47803"))
        graph.add_node(location_node("l-cur", "loc-cur", "1501 5th Ave"))
        graph.add_edge("p1", "l-old", "LIVED_AT",
                       {"valid_from": "2015-01", "valid_until": "2019-06"})
        graph.add_edge("p1", "l-mid", "LIVED_AT",
                       {"valid_from": "2019-07", "valid_until": "2024-02"})
        graph.add_edge("p1", "l-cur", "LIVES_AT", {"valid_from": "2022-01"})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        # Open-ended LIVES_AT outranks a closed period ending later.
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")
        past = [p["address"] for p in person["previous_addresses"]]
        self.assertEqual(past, ["9 Pine Rd", "22 Oak St"])
        self.assertEqual(person["place_of_residence"], "Terre Haute, IN")

    def test_owns_parcel_is_not_a_residence(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node())
        graph.add_node(location_node("l-parcel", "loc-parcel", "1501 5th Ave",
                                     parcel_id="84-06-02-154-003.000-002"))
        graph.add_edge("p1", "l-parcel", "OWNS", {})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertNotIn("current_address", person)

    def test_identifiers_derive_and_dedupe(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node(phones=["(812) 297-8184"]))
        graph.add_node(phone_node("ph1", "phone-1", "8122978184"))
        graph.add_node(phone_node("ph2", "phone-2", "8125550100"))
        graph.add_node(email_node("em1", "email-1", "Farrah@Example.com"))
        graph.add_node(FakeNode("u1", "user-1", "Username", "farrah88",
                                {"username": "farrah88"}))
        graph.add_edge("p1", "ph1", "HAS_PHONE", {"possible_primary": True})
        graph.add_edge("p1", "ph2", "HAS_PHONE", {})
        graph.add_edge("p1", "em1", "HAS_EMAIL", {})
        graph.add_edge("p1", "u1", "HAS_USERNAME", {})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184", "8125550100"])
        self.assertEqual(person["emails"], ["farrah@example.com"])
        self.assertEqual(person["usernames"], ["farrah88"])

    def test_aliases_union_redundant_removed(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node(
            aliases=["Farrah Johnson", "Farrah L Johnson"],
            legal_name="Farrah Marie Johnson",
        ))
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(
            person["aliases"], ["Farrah L Johnson", "Farrah Marie Johnson"]
        )
        record = json.loads(person["property_sync"])
        self.assertEqual(
            record["provenance"]["aliases_removed_redundant"],
            ["Farrah Johnson"],
        )

    def test_seed_conflict_keeps_seeded_address(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node(
            sources=["investigator_seed"],
            current_address=dict(address="1 Seed St", city="Terre Haute",
                                 state="IN", zip="47801", country="US"),
        ))
        graph.add_node(location_node("l1", "loc-1", "1501 5th Ave"))
        graph.add_edge("p1", "l1", "LIVES_AT", {"valid_from": "2023-01"})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["current_address"]["address"], "1 Seed St")
        self.assertEqual(
            person["derived_current_address"]["address"], "1501 5th Ave"
        )
        conflicts = json.loads(person["seed_conflicts"])
        self.assertEqual(conflicts[-1]["field"], "current_address")

    def test_standalone_sync_preserves_masked(self) -> None:
        graph = FakeGraphService()
        graph.add_node(person_node(
            phones=["812-297-****", "812-555-****"],
            emails=["f***@example.com"],
        ))
        graph.add_node(phone_node("ph1", "phone-1", "8122978184"))
        graph.add_edge("p1", "ph1", "HAS_PHONE", {})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["phones"], ["8122978184"])
        # Satisfied mask completed; unsatisfied masks preserved.
        remaining = json.loads(person["partial_phones"])
        self.assertEqual([p["raw"] for p in remaining], ["812-555-****"])
        completed = json.loads(person["completed_partials"])
        self.assertTrue(any(c["full"] == "8122978184" for c in completed))
        remaining_e = json.loads(person["partial_emails"])
        self.assertEqual(len(remaining_e), 1)

    def test_sync_after_merge(self) -> None:
        canonical = {
            "full_name": "Farrah Johnson",
            "current_address": {"address": "1501 5th Ave",
                                "city": "Terre Haute", "state": "IN",
                                "zip": "47805"},
            "phones": ["8122978184"], "emails": [], "aliases": [],
            "collected_at": "2026-12-01T00:00:00Z",
        }
        duplicate = {
            "full_name": "Farrah Johnson",
            "partial_addresses": json.dumps([
                pi.parse_address_components("1501 xxx xxx Terre Haute")
            ]),
            "phones": [], "emails": ["farrah@example.com"],
            "aliases": ["Farrah L Johnson"],
            "collected_at": "2026-12-02T00:00:00Z",
        }
        merged, _changed = er.merge_properties(canonical, duplicate)
        self.assertEqual(json.loads(merged["partial_addresses"]), [])
        graph = FakeGraphService()
        graph.add_node(FakeNode("p1", "person-1", "Individual",
                                "Farrah Johnson", merged))
        graph.add_node(location_node("l1", "loc-1", "1501 5th Ave"))
        graph.add_edge("p1", "l1", "LIVES_AT", {"valid_from": "2022-01"})
        self._sync(graph)
        person = graph.nodes["p1"].nodeProperties
        self.assertEqual(person["current_address"]["address"], "1501 5th Ave")
        self.assertEqual(person["phones"], ["8122978184"])
        self.assertEqual(person["emails"], ["farrah@example.com"])


# ---------------------------------------------------------------------------
# 4. Enricher write-time prevention
# ---------------------------------------------------------------------------

class _RecordingEnricher:
    """Minimal enricher stand-in for write_address_reconciled."""

    def __init__(self, graph_service: Any) -> None:
        self._graph_service = graph_service
        self.sketch_id = "test-sketch"
        self.created_nodes: List[Any] = []
        self.created_relationships: List[Dict[str, Any]] = []

    def create_node(self, node: Any) -> None:
        self.created_nodes.append(node)

    def create_relationship(self, from_obj: Any, to_obj: Any, label: str,
                            properties: Optional[Dict[str, Any]] = None) -> None:
        self.created_relationships.append({
            "from": from_obj, "to": to_obj, "label": label,
            "properties": properties or {},
        })


class _DictGraphService:
    """Graph service returning report_builder-shaped dict graph."""

    def __init__(self, nodes: List[Dict[str, Any]],
                 edges: List[Dict[str, Any]]) -> None:
        self._nodes = nodes
        self._edges = edges
        self.update_calls: List[Any] = []
        self.rel_calls: List[Any] = []

    def get_sketch_graph(self) -> Any:
        return types.SimpleNamespace(nodes=self._nodes, edges=self._edges)

    def update_node(self, element_id: str, updates: Dict[str, Any]) -> None:
        self.update_calls.append((element_id, updates))

    def create_relationship_by_element_id(self, **kwargs: Any) -> Dict[str, Any]:
        self.rel_calls.append(kwargs)
        return {"id": "new-edge", "uuid": "new-edge-uuid"}


def _graph_dict_person_full() -> _DictGraphService:
    """Graph dicts: Farrah + full 1501 5th Ave Location."""
    nodes = [
        {"id": "p1", "type": "individual",
         "props": {"full_name": "Farrah Johnson", "birth_date": "1976-03"}},
        {"id": "l1", "type": "location",
         "props": {"address": "1501 5th Ave", "city": "Terre Haute",
                   "state": "IN", "zip": "47805", "country": "US"}},
    ]
    edges = [{"source": "p1", "target": "l1", "label": "LIVES_AT",
              "properties": {"valid_from": "2022-01"}}]
    return _DictGraphService(nodes, edges)


class TestEnricherWritePath(unittest.TestCase):
    """write_address_reconciled prevents duplicate writes."""

    def _individual(self, name: str = "Farrah Johnson") -> Any:
        return T["Individual"](full_name=name, birth_date="1976-03")

    def test_partial_becomes_evidence_only(self) -> None:
        enricher = _RecordingEnricher(_graph_dict_person_full())
        tracker = oc.RelationshipTracker()
        outcome, loc = oc.write_address_reconciled(
            enricher, self._individual(),
            {"street": "5th Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47805"},
            "LIVES_AT", "thatsthem", tracker, force_partial=True,
        )
        self.assertEqual(outcome, "evidence")
        locations = [n for n in enricher.created_nodes
                     if type(n).__name__ == "Location"]
        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0].address, "1501 5th Ave")
        evidence = json.loads(locations[0].address_evidence)
        self.assertTrue(any("5th Ave" in str(e.get("partial_raw"))
                            for e in evidence))
        rels = [r for r in enricher.created_relationships
                if r["label"] == "LIVES_AT"]
        self.assertEqual(len(rels), 1)
        self.assertEqual(rels[0]["properties"].get("partial_evidence"), "true")

    def test_full_completes_partial_in_place(self) -> None:
        nodes = [
            {"id": "p1", "type": "individual",
             "props": {"full_name": "Farrah Johnson", "birth_date": "1976-03"}},
            {"id": "l1", "type": "location",
             "props": {"address": "5th Ave", "city": "Terre Haute",
                       "state": "IN", "zip": "47805", "country": "US",
                       "address_partial": True}},
        ]
        edges = [{"source": "p1", "target": "l1", "label": "LIVES_AT",
                  "properties": {}}]
        graph_service = _DictGraphService(nodes, edges)
        enricher = _RecordingEnricher(graph_service)
        tracker = oc.RelationshipTracker()
        outcome, _loc = oc.write_address_reconciled(
            enricher, self._individual(), dict(FULL_1501),
            "LIVES_AT", "fastpeoplesearch", tracker,
        )
        self.assertEqual(outcome, "completed_in_place")
        self.assertEqual(len(graph_service.update_calls), 1)
        element_id, updates = graph_service.update_calls[0]
        self.assertEqual(element_id, "l1")
        self.assertEqual(updates["nodeProperties"]["address"], "1501 5th Ave")
        self.assertFalse(updates["nodeProperties"]["address_partial"])
        self.assertEqual(len(graph_service.rel_calls), 1)
        self.assertEqual(graph_service.rel_calls[0]["to_element_id"], "l1")

    def test_tracker_isolation_between_people(self) -> None:
        enricher = _RecordingEnricher(_graph_dict_person_full())
        tracker = oc.RelationshipTracker()
        farrah = self._individual("Farrah Johnson")
        other = self._individual("Other Person")
        # Farrah: full known -> duplicate.
        outcome_a, _ = oc.write_address_reconciled(
            enricher, farrah, dict(FULL_1501),
            "LIVES_AT", "tps", tracker,
        )
        self.assertEqual(outcome_a, "duplicate")
        # Other person: Farrah's full must not absorb their partial.
        outcome_b, _ = oc.write_address_reconciled(
            enricher, other,
            {"street": "5th Ave", "city": "Terre Haute",
             "state": "IN", "zip": "47805"},
            "LIVES_AT", "thatsthem", tracker, force_partial=True,
        )
        self.assertEqual(outcome_b, "partial")
        # Other person's own full then completes their partial.
        outcome_c, _ = oc.write_address_reconciled(
            enricher, other, dict(FULL_1501),
            "LIVES_AT", "tps", tracker,
        )
        self.assertIn(outcome_c, ("completed", "completed_in_place"))

    def test_merge_partial_identifiers_no_duplicate(self) -> None:
        ind = T["Individual"](full_name="Farrah Johnson",
                              phones=["8122978184"])
        merged_p, _merged_e = oc.merge_partial_identifiers(
            ind, [pi.parse_partial_phone("812-297-****")], [], "thatsthem"
        )
        self.assertEqual(merged_p, [])
        completed = json.loads(ind.completed_partials)
        self.assertTrue(any(c["full"] == "8122978184" for c in completed))


# ---------------------------------------------------------------------------
# 5. Entity resolution address corroboration
# ---------------------------------------------------------------------------

class TestEntityResolutionAddresses(unittest.TestCase):
    """Address partials corroborate; merges complete them."""

    def test_address_partial_strong_corroboration(self) -> None:
        a = {"full_name": "Farrah Johnson",
             "partial_addresses": json.dumps([
                 pi.parse_address_components("1501 xxx xxx Terre Haute")
             ])}
        b = {"full_name": "Farrah Johnson",
             "current_address": {"address": "1501 5th Ave",
                                 "city": "Terre Haute", "state": "IN",
                                 "zip": "47805"}}
        result = er.score_pair(a, b)
        self.assertEqual(result["verdict"], "merge")
        self.assertIn("partial_identifier", result["matched_fields"])

    def test_equivalent_addresses_share(self) -> None:
        a = {"full_name": "Farrah Johnson",
             "addresses": ["1501 5th Ave, Terre Haute, IN 47805"]}
        b = {"full_name": "Farrah Johnson",
             "addresses": ["1501 5TH AVENUE, Terre Haute, IN 47805"]}
        result = er.score_pair(a, b)
        self.assertIn(result["verdict"], ("merge", "review"))
        self.assertIn("address", result["matched_fields"])

    def test_merge_completes_address_partial(self) -> None:
        canonical = {"full_name": "Farrah Johnson",
                     "addresses": ["1501 5th Ave, Terre Haute, IN 47805"],
                     "collected_at": "2026-12-01T00:00:00Z"}
        duplicate = {"full_name": "Farrah Johnson",
                     "partial_addresses": json.dumps([
                         pi.parse_address_components(
                             "1501 xxx xxx Terre Haute")
                     ]),
                     "collected_at": "2026-12-02T00:00:00Z"}
        merged, _changed = er.merge_properties(canonical, duplicate)
        self.assertEqual(json.loads(merged["partial_addresses"]), [])
        completed = json.loads(merged["completed_partials"])
        self.assertTrue(any(c["kind"] == "address" for c in completed))


if __name__ == "__main__":
    unittest.main()
