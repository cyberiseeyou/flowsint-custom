"""Tests for the enricher catalog (registry browser backend)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers

from flowsint_core.core.enums import EnrichmentJobStatus
from flowsint_core.core.models import (
    EnrichmentJob,
    Investigation,
    InvestigationUserRole,
    Profile,
    Sketch,
)
from flowsint_core.core.services.enricher_catalog_service import (
    EnricherCatalogService,
)
from flowsint_core.core.services.enricher_posture import (
    posture_for,
    unreviewed_enrichers,
)
from flowsint_core.core.types import Role


def test_posture_table_covers_every_registered_enricher():
    """Adding an enricher without a posture decision must fail."""
    load_all_enrichers()
    names = [meta["name"] for meta in ENRICHER_REGISTRY.list()]
    assert unreviewed_enrichers(names) == []


def test_posture_defaults_to_standard_for_unknown_enricher():
    result = posture_for("brand_new_enricher")
    assert result["posture"] == "standard"
    assert result["reviewed"] == "false"


def test_posture_labels_match_mechanism():
    assert posture_for("domain_to_whois")["posture"] == "passive"
    assert posture_for("domain_to_tls")["posture"] == "active"
    assert posture_for("username_to_sherlock")["posture"] == "active"
    assert posture_for("image_to_yandex")["posture"] == "standard"
    assert posture_for("individual_to_tps")["posture"] == "passive"


class _FakeRegistry:
    """Registry stand-in returning fixed metadata."""

    def __init__(self, metas):
        self._metas = metas

    def list(self, exclude=None):
        return [m for m in self._metas if m["name"] not in (exclude or [])]


class _FakeKeyService:
    def __init__(self, names):
        self._names = names

    def get_keys_for_user(self, user_id):
        return [SimpleNamespace(name=n) for n in self._names]


def _meta(name, params_schema):
    return {
        "name": name,
        "class_name": "FakeEnricher",
        "module": "nonexistent.module",
        "description": f"{name} description",
        "documentation": "",
        "category": "Domain",
        "inputs": {"type": "Domain", "properties": []},
        "outputs": {"type": "Ip", "properties": []},
        "params_schema": params_schema,
        "required_params": False,
        "icon": None,
    }


def test_catalog_key_status_and_posture(db_session):
    registry = _FakeRegistry(
        [
            _meta(
                "email_to_breaches",
                [
                    {
                        "name": "HIBP_API_KEY",
                        "type": "vaultSecret",
                        "description": "key",
                        "required": True,
                    }
                ],
            ),
            _meta(
                "domain_to_dns",
                [
                    {
                        "name": "PDCP_API_KEY",
                        "type": "vaultSecret",
                        "description": "optional key",
                        "required": False,
                    }
                ],
            ),
            _meta("domain_to_tls", []),
        ]
    )
    service = EnricherCatalogService(
        db=db_session, key_service=_FakeKeyService(["PDCP_API_KEY"])
    )
    user = Profile(email="catalog@test.local", hashed_password="x")
    db_session.add(user)
    db_session.commit()

    catalog = service.build_catalog(user.id, registry)
    by_name = {entry["name"]: entry for entry in catalog}

    breaches = by_name["email_to_breaches"]
    assert breaches["key_status"] == "missing_key"
    assert breaches["required_keys"][0]["configured"] is False
    assert breaches["posture"] == "passive"

    dns = by_name["domain_to_dns"]
    # Optional key configured via vault; nothing required missing.
    assert dns["key_status"] == "ready"
    assert dns["required_keys"][0]["configured_via"] == "vault"

    tls = by_name["domain_to_tls"]
    assert tls["key_status"] == "no_key_needed"
    assert tls["posture"] == "active"
    assert tls["source"] == "core"
    assert tls["stats"]["runs"] == 0
    assert tls["stats"]["success_rate"] is None


def _make_job(db, sketch, investigation, name, status, *, delta_nodes=None,
              minutes=1, created_by=None, error=None):
    started = datetime.now(timezone.utc) - timedelta(minutes=minutes + 1)
    outcome = None
    if delta_nodes is not None:
        outcome = {
            "graph_delta": {
                "created_node_ids": [f"n{i}" for i in range(delta_nodes)],
                "created_edge_ids": [],
                "changed_node_ids": [],
            }
        }
    job = EnrichmentJob(
        investigation_id=investigation.id,
        sketch_id=sketch.id,
        enricher_name=name,
        target_node_uuids=[],
        target_labels=["example.com"],
        status=status,
        records_returned=3,
        outcome=outcome,
        error=error,
        created_by=created_by,
        started_at=started,
        completed_at=started + timedelta(seconds=30),
    )
    db.add(job)
    db.commit()
    return job


def test_catalog_run_stats_aggregation(db_session):
    user = Profile(email="stats@test.local", hashed_password="x")
    other = Profile(email="other@test.local", hashed_password="x")
    db_session.add_all([user, other])
    db_session.commit()

    investigation = Investigation(name="Stats inv", owner_id=user.id)
    db_session.add(investigation)
    db_session.commit()
    db_session.add(
        InvestigationUserRole(
            user_id=user.id,
            investigation_id=investigation.id,
            roles=[Role.OWNER],
        )
    )
    sketch = Sketch(title="Stats sketch", investigation_id=investigation.id)
    db_session.add(sketch)
    db_session.commit()

    _make_job(db_session, sketch, investigation, "domain_to_whois",
              EnrichmentJobStatus.SUCCEEDED, delta_nodes=2, minutes=30)
    _make_job(db_session, sketch, investigation, "domain_to_whois",
              EnrichmentJobStatus.SUCCEEDED, delta_nodes=4, minutes=20)
    _make_job(db_session, sketch, investigation, "domain_to_whois",
              EnrichmentJobStatus.FAILED, minutes=10, error="boom")
    _make_job(db_session, sketch, investigation, "domain_to_whois",
              EnrichmentJobStatus.INCOMPLETE, delta_nodes=1, minutes=5)

    # A job in an investigation the user cannot read must not count.
    hidden_inv = Investigation(name="Hidden", owner_id=other.id)
    db_session.add(hidden_inv)
    db_session.commit()
    hidden_sketch = Sketch(title="Hidden sketch", investigation_id=hidden_inv.id)
    db_session.add(hidden_sketch)
    db_session.commit()
    _make_job(db_session, hidden_sketch, hidden_inv, "domain_to_whois",
              EnrichmentJobStatus.SUCCEEDED, delta_nodes=99, minutes=1,
              created_by=other.id)

    registry = _FakeRegistry([_meta("domain_to_whois", [])])
    service = EnricherCatalogService(
        db=db_session, key_service=_FakeKeyService([])
    )
    catalog = service.build_catalog(user.id, registry)
    stats = catalog[0]["stats"]

    assert stats["runs"] == 4
    assert stats["succeeded"] == 2
    assert stats["failed"] == 1
    assert stats["incomplete"] == 1
    # (2 succeeded + 1 incomplete) / 4 terminal
    assert stats["success_rate"] == 0.75
    # (2 + 4 + 1) / 3 jobs with deltas
    assert stats["avg_created_nodes"] == round(7 / 3, 1)
    assert stats["avg_duration_seconds"] == 30.0
    assert stats["last_status"] == "incomplete"

    detail = service.get_detail("domain_to_whois", user.id, registry)
    assert len(detail["recent_runs"]) == 4
    assert detail["recent_runs"][0]["status"] == "incomplete"
    failed_run = next(r for r in detail["recent_runs"] if r["status"] == "failed")
    assert failed_run["error"] == "boom"
