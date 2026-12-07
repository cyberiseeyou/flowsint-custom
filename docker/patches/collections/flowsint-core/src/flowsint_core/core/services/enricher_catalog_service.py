"""Enricher catalog: registry metadata enriched for browsing.

The catalog powers the Enrichers registry browser. Each entry
combines:

- registry metadata (name, description, input/output schemas,
  params schema) from ``ENRICHER_REGISTRY``;
- an OPSEC posture label from the curated table in
  ``enricher_posture``;
- structured AI-facing guidance from ``enricher_guidance``
  (purpose, required inputs, expected outputs, when to use /
  not use, prerequisites) so tool selection — by the assistant
  or the investigator — is by fit to the goal;
- a ``source`` classification: ``host`` when the enricher
  delegates collection to the host OSINT API (its module calls
  ``host_api_post``), ``core`` when it runs entirely inside the
  Flowsint containers, ``template`` for user-defined template
  enrichers;
- required API keys (``vaultSecret`` params) with per-user
  configured status, delegated to ``key_providers.key_status``
  (vault first, environment fallback) so the registry browser
  and the Vault page always agree.
- run statistics aggregated from ``enrichment_jobs`` (runs,
  success rate, average created nodes from recorded graph
  deltas, average duration, last run). Statistics are scoped
  to jobs in investigations the user can read, plus jobs the
  user launched themselves.
"""
from __future__ import annotations

import importlib
import inspect
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..enums import EnrichmentJobStatus
from ..models import EnrichmentJob, InvestigationUserRole
from ..repositories import EnricherTemplateRepository
from .base import BaseService
from .enricher_guidance import guidance_for
from .enricher_posture import posture_for
from .exceptions import NotFoundError

# Module-source cache for host/core classification: module name
# -> True when the module delegates to the host OSINT API.
_HOST_MODULE_CACHE: Dict[str, bool] = {}

# Enrichers present in the catalog (discoverable, with guidance)
# but excluded from per-node launch lists: ``n8n_connector`` takes
# Any input and needs an investigator-configured webhook workflow,
# so it is launched through workflow configuration, not the
# per-node-type launch picker (enricher_service excludes it from
# launch lists). The catalog documents the exclusion per entry
# instead of silently dropping the enricher (the 115-vs-116 gap).
LAUNCH_EXCLUDED_ENRICHERS: Dict[str, str] = {
    "n8n_connector": (
        "Any-input webhook connector: launched via an "
        "investigator-configured n8n workflow (webhook_url param), "
        "not from the per-node launch picker; excluded from "
        "per-node launch lists, included in the catalog with "
        "guidance."
    ),
}

_TERMINAL_STATUSES = (
    EnrichmentJobStatus.SUCCEEDED,
    EnrichmentJobStatus.INCOMPLETE,
    EnrichmentJobStatus.FAILED,
    EnrichmentJobStatus.CANCELLED,
)


def _module_is_host_backed(module_name: str, class_name: str) -> bool:
    """True when an enricher module delegates to the host API.

    The check reads the enricher class's source file once per
    module (cached) and looks for the ``host_api_post`` helper
    every host-backed enricher calls. Any inspection failure
    classifies as core — the label is informational, never a
    gate.

    Args:
        module_name: Dotted module path of the enricher class.
        class_name: Enricher class name within the module.

    Returns:
        True for host-backed enrichers, False otherwise.
    """
    cached = _HOST_MODULE_CACHE.get(module_name)
    if cached is not None:
        return cached
    is_host = False
    try:
        module = importlib.import_module(module_name)
        cls = getattr(module, class_name, None)
        source_file = inspect.getsourcefile(cls) if cls else None
        if source_file:
            with open(source_file, "r", encoding="utf-8", errors="ignore") as fh:
                is_host = "host_api_post" in fh.read()
    except Exception:
        is_host = False
    _HOST_MODULE_CACHE[module_name] = is_host
    return is_host


def _job_created_nodes(job: EnrichmentJob) -> Optional[int]:
    """Nodes one job created, from its recorded graph delta.

    Prefers the exact ``graph_delta`` recorded at finalize time;
    falls back to the before/after count difference for jobs
    recorded before deltas existed.

    Args:
        job: The enrichment job to measure.

    Returns:
        Created-node count, or None when unmeasurable.
    """
    outcome = job.outcome or {}
    delta = outcome.get("graph_delta") or {}
    created = delta.get("created_node_ids")
    if isinstance(created, list):
        return len(created)
    if job.nodes_before is not None and job.nodes_after is not None:
        return max(job.nodes_after - job.nodes_before, 0)
    return None


def _job_duration_seconds(job: EnrichmentJob) -> Optional[float]:
    """Wall-clock seconds between job start and completion."""
    if job.started_at and job.completed_at:
        return round((job.completed_at - job.started_at).total_seconds(), 1)
    return None


class EnricherCatalogService(BaseService):
    """Builds browsable catalog entries for all enrichers."""

    def __init__(
        self,
        db: Session,
        template_repo: Optional[EnricherTemplateRepository] = None,
        key_service: Any = None,
        custom_type_repo: Any = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._template_repo = template_repo or EnricherTemplateRepository(db)
        self._key_service = key_service
        if custom_type_repo is None:
            from ..repositories import CustomTypeRepository

            custom_type_repo = CustomTypeRepository(db)
        self._custom_type_repo = custom_type_repo

    def _inherited_custom_types(
        self, user_id: UUID
    ) -> Dict[str, List[Dict[str, str]]]:
        """Custom types inheriting each base type's enrichers.

        Args:
            user_id: User whose custom-type visibility applies.

        Returns:
            ``{base_lower: [{name, via}]}`` for visible published
            custom types that extend a base.
        """
        inherited: Dict[str, List[Dict[str, str]]] = {}
        try:
            custom_types = self._custom_type_repo.list_visible_published(
                user_id
            )
        except Exception:  # noqa: BLE001 - catalog annotation is advisory
            return inherited
        for custom_type in custom_types:
            base = getattr(custom_type, "base_type", None)
            if base:
                inherited.setdefault(str(base).lower(), []).append(
                    {"name": custom_type.name, "via": str(base)}
                )
        return inherited

    # ----------------------------------------------------------
    # Public API
    # ----------------------------------------------------------

    def build_catalog(self, user_id: UUID, enricher_registry) -> List[Dict[str, Any]]:
        """Build the full catalog for one user.

        Every registered enricher appears — including
        ``n8n_connector``, which per-node launch lists exclude
        (see :data:`LAUNCH_EXCLUDED_ENRICHERS`). Catalog inclusion
        is about discoverability and guidance; launchability is
        carried per entry (``launchable`` /
        ``launch_exclusion_reason``) so the registry count and
        the catalog count always agree.

        Args:
            user_id: User whose vault keys and job visibility
                scope the key-status and stats fields.
            enricher_registry: The ENRICHER_REGISTRY singleton.

        Returns:
            Catalog entries sorted by name: every registered
            enricher plus the user's template enrichers.
        """
        vault_key_names = self._vault_key_names(user_id)
        stats = self._run_stats(user_id)
        inherited = self._inherited_custom_types(user_id)
        entries: List[Dict[str, Any]] = []
        for meta in enricher_registry.list():
            entries.append(
                self._registry_entry(meta, vault_key_names, stats, inherited)
            )
        for template in self._template_repo.get_by_owner(user_id):
            entries.append(self._template_entry(template, stats))
        entries.sort(key=lambda e: e["name"])
        return entries

    def catalog_metadata(self, enricher_registry) -> Dict[str, Any]:
        """Catalog coverage metadata (registry vs catalog counts).

        Args:
            enricher_registry: The ENRICHER_REGISTRY singleton.

        Returns:
            Dict with ``registry_total`` (registered enrichers),
            ``catalog_total`` (registry entries in the catalog —
            always equal to ``registry_total``; templates are
            per-user additions on top), ``guidance_total``
            (curated guidance entries), and ``launch_excluded``
            (name → reason for enrichers excluded from per-node
            launch lists but present in the catalog).
        """
        from .enricher_guidance import GUIDANCE

        registry_names = [m["name"] for m in enricher_registry.list()]
        return {
            "registry_total": len(registry_names),
            "catalog_total": len(registry_names),
            "guidance_total": len(GUIDANCE),
            "launch_excluded": dict(LAUNCH_EXCLUDED_ENRICHERS),
        }

    def get_detail(
        self, name: str, user_id: UUID, enricher_registry
    ) -> Dict[str, Any]:
        """Catalog entry plus recent runs for one enricher.

        Args:
            name: Registry (or template) enricher name.
            user_id: User scoping key status and run visibility.
            enricher_registry: The ENRICHER_REGISTRY singleton.

        Returns:
            The catalog entry with a ``recent_runs`` list.

        Raises:
            NotFoundError: When no enricher has that name.
        """
        catalog = self.build_catalog(user_id, enricher_registry)
        entry = next((e for e in catalog if e["name"] == name), None)
        if entry is None:
            raise NotFoundError(f"Enricher '{name}' not found")
        entry = dict(entry)
        entry["recent_runs"] = self._recent_runs(name, user_id)
        return entry

    # ----------------------------------------------------------
    # Entry construction
    # ----------------------------------------------------------

    def _registry_entry(
        self,
        meta: Dict[str, Any],
        vault_key_names: set,
        stats: Dict[str, Dict[str, Any]],
        inherited: Optional[Dict[str, List[Dict[str, str]]]] = None,
    ) -> Dict[str, Any]:
        """Enrich one registry metadata dict into a catalog entry."""
        name = meta.get("name", "")
        posture = posture_for(name)
        required_keys = self._required_keys(
            meta.get("params_schema") or [], vault_key_names
        )
        input_type = str((meta.get("inputs") or {}).get("type") or "")
        inherited_types = (inherited or {}).get(input_type.lower(), [])
        return {
            "name": name,
            "class_name": meta.get("class_name"),
            "module": meta.get("module"),
            "description": meta.get("description"),
            "documentation": meta.get("documentation"),
            "category": meta.get("category"),
            "inputs": meta.get("inputs"),
            "outputs": meta.get("outputs"),
            "params_schema": meta.get("params_schema") or [],
            "required_params": meta.get("required_params"),
            "icon": meta.get("icon"),
            "source": (
                "host"
                if _module_is_host_backed(
                    meta.get("module") or "", meta.get("class_name") or ""
                )
                else "core"
            ),
            "posture": posture["posture"],
            "posture_rationale": posture["rationale"],
            "posture_reviewed": posture["reviewed"] == "true",
            "guidance": guidance_for(name, meta),
            "required_keys": required_keys,
            "key_status": self._key_status(required_keys),
            "inherited_custom_types": inherited_types,
            "stats": stats.get(name, self._empty_stats()),
            "catalog_included": True,
            "launchable": name not in LAUNCH_EXCLUDED_ENRICHERS,
            "launch_exclusion_reason": LAUNCH_EXCLUDED_ENRICHERS.get(name),
        }

    def _template_entry(
        self, template: Any, stats: Dict[str, Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Catalog entry for a user-defined template enricher."""
        content = template.content or {}
        inputs = content.get("inputs") if isinstance(content, dict) else None
        outputs = content.get("outputs") if isinstance(content, dict) else None
        return {
            "name": template.name,
            "class_name": None,
            "module": None,
            "description": (
                content.get("description") if isinstance(content, dict) else None
            ),
            "documentation": None,
            "category": template.category,
            "inputs": inputs if isinstance(inputs, dict) else {"type": "Any", "properties": []},
            "outputs": outputs if isinstance(outputs, dict) else {"type": "Any", "properties": []},
            "params_schema": [],
            "required_params": False,
            "icon": None,
            "source": "template",
            "posture": "standard",
            "posture_rationale": (
                "User-defined template; posture depends on the "
                "endpoint the template calls."
            ),
            "posture_reviewed": False,
            "guidance": guidance_for(
                template.name,
                {
                    "description": (
                        content.get("description")
                        if isinstance(content, dict)
                        else None
                    ),
                    "category": template.category,
                    "inputs": (
                        inputs
                        if isinstance(inputs, dict)
                        else {"type": "Any", "properties": []}
                    ),
                    "outputs": (
                        outputs
                        if isinstance(outputs, dict)
                        else {"type": "Any", "properties": []}
                    ),
                    "params_schema": [],
                },
            ),
            "required_keys": [],
            "key_status": "no_key_needed",
            "stats": stats.get(template.name, self._empty_stats()),
            "catalog_included": True,
            "launchable": True,
            "launch_exclusion_reason": None,
        }

    def _required_keys(
        self, params_schema: List[Dict[str, Any]], vault_key_names: set
    ) -> List[Dict[str, Any]]:
        """Vault-secret params with per-user configured status.

        Configured status delegates to ``key_providers.key_status``
        (vault first, environment fallback — the same resolution
        order enrichers use at runtime), so the registry browser
        and the Vault page never disagree.
        """
        from .key_providers import key_status

        keys: List[Dict[str, Any]] = []
        for param in params_schema:
            if not isinstance(param, dict) or param.get("type") != "vaultSecret":
                continue
            key_name = param.get("name") or ""
            configured, source = key_status(
                key_name, key_name in vault_key_names
            )
            keys.append(
                {
                    "name": key_name,
                    "description": param.get("description"),
                    "required": bool(param.get("required", True)),
                    "configured": configured,
                    "configured_via": source if configured else None,
                }
            )
        return keys

    @staticmethod
    def _key_status(required_keys: List[Dict[str, Any]]) -> str:
        """Roll required keys up into one readiness label."""
        if not required_keys:
            return "no_key_needed"
        missing_required = [
            k for k in required_keys if k["required"] and not k["configured"]
        ]
        return "missing_key" if missing_required else "ready"

    # ----------------------------------------------------------
    # Vault + stats
    # ----------------------------------------------------------

    def _vault_key_names(self, user_id: UUID) -> set:
        """Names of the user's vault keys (values never leave)."""
        try:
            key_service = self._key_service
            if key_service is None:
                from .key_service import create_key_service

                key_service = create_key_service(self._db)
            vault_key_names = getattr(key_service, "vault_key_names", None)
            if callable(vault_key_names):
                return set(vault_key_names(user_id))
            return {k.name for k in key_service.get_keys_for_user(user_id)}
        except Exception:
            return set()

    def _visible_jobs_query(self, user_id: UUID):
        """Base query for jobs the user may see in statistics.

        A job is visible when its investigation is one the user
        belongs to, or when the user launched it themselves.
        """
        read_roles = {"owner", "admin", "editor", "viewer"}
        accessible = {
            row.investigation_id
            for row in self._db.query(InvestigationUserRole)
            .filter(InvestigationUserRole.user_id == user_id)
            .all()
            if read_roles & {str(getattr(r, "value", r)) for r in (row.roles or [])}
        }
        conditions = [EnrichmentJob.created_by == user_id]
        if accessible:
            conditions.append(EnrichmentJob.investigation_id.in_(accessible))
        return self._db.query(EnrichmentJob).filter(or_(*conditions))

    @staticmethod
    def _empty_stats() -> Dict[str, Any]:
        """Zeroed stats block for enrichers that never ran."""
        return {
            "runs": 0,
            "succeeded": 0,
            "incomplete": 0,
            "failed": 0,
            "cancelled": 0,
            "success_rate": None,
            "avg_created_nodes": None,
            "avg_duration_seconds": None,
            "last_run_at": None,
            "last_status": None,
        }

    def _run_stats(self, user_id: UUID) -> Dict[str, Dict[str, Any]]:
        """Aggregate per-enricher run statistics from jobs.

        Success rate counts succeeded + incomplete over all
        terminal non-cancelled runs (an incomplete run executed
        cleanly; it is not a failure). Average created nodes
        uses recorded graph deltas where available.
        """
        jobs = (
            self._visible_jobs_query(user_id)
            .filter(EnrichmentJob.status.in_(_TERMINAL_STATUSES))
            .order_by(
                EnrichmentJob.created_at.asc(),
                EnrichmentJob.started_at.asc(),
            )
            .all()
        )
        grouped: Dict[str, List[EnrichmentJob]] = {}
        for job in jobs:
            grouped.setdefault(job.enricher_name, []).append(job)

        stats: Dict[str, Dict[str, Any]] = {}
        for name, rows in grouped.items():
            succeeded = sum(
                1 for j in rows if j.status == EnrichmentJobStatus.SUCCEEDED
            )
            incomplete = sum(
                1 for j in rows if j.status == EnrichmentJobStatus.INCOMPLETE
            )
            failed = sum(
                1 for j in rows if j.status == EnrichmentJobStatus.FAILED
            )
            cancelled = sum(
                1 for j in rows if j.status == EnrichmentJobStatus.CANCELLED
            )
            terminal = succeeded + incomplete + failed
            created_counts = [
                c
                for c in (_job_created_nodes(j) for j in rows)
                if c is not None
            ]
            durations = [
                d
                for d in (_job_duration_seconds(j) for j in rows)
                if d is not None
            ]
            last = max(
                rows,
                key=lambda j: (
                    j.completed_at or j.created_at,
                    j.started_at or j.created_at,
                ),
            )
            stats[name] = {
                "runs": len(rows),
                "succeeded": succeeded,
                "incomplete": incomplete,
                "failed": failed,
                "cancelled": cancelled,
                "success_rate": (
                    round((succeeded + incomplete) / terminal, 3)
                    if terminal
                    else None
                ),
                "avg_created_nodes": (
                    round(sum(created_counts) / len(created_counts), 1)
                    if created_counts
                    else None
                ),
                "avg_duration_seconds": (
                    round(sum(durations) / len(durations), 1)
                    if durations
                    else None
                ),
                "last_run_at": (
                    last.completed_at.isoformat()
                    if last.completed_at
                    else (last.created_at.isoformat() if last.created_at else None)
                ),
                "last_status": str(getattr(last.status, "value", last.status)),
            }
        return stats

    def _recent_runs(
        self, enricher_name: str, user_id: UUID, limit: int = 15
    ) -> List[Dict[str, Any]]:
        """Most recent visible runs of one enricher, newest first."""
        jobs = (
            self._visible_jobs_query(user_id)
            .filter(EnrichmentJob.enricher_name == enricher_name)
            .order_by(
                EnrichmentJob.created_at.desc(),
                EnrichmentJob.started_at.desc(),
            )
            .limit(limit)
            .all()
        )
        runs: List[Dict[str, Any]] = []
        for job in jobs:
            runs.append(
                {
                    "job_id": str(job.id),
                    "sketch_id": str(job.sketch_id) if job.sketch_id else None,
                    "investigation_id": (
                        str(job.investigation_id) if job.investigation_id else None
                    ),
                    "status": str(getattr(job.status, "value", job.status)),
                    "records_returned": job.records_returned,
                    "created_nodes": _job_created_nodes(job),
                    "duration_seconds": _job_duration_seconds(job),
                    "target_labels": list(job.target_labels or []),
                    "error": (job.error or "")[:300] or None,
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "completed_at": (
                        job.completed_at.isoformat() if job.completed_at else None
                    ),
                    "created_at": job.created_at.isoformat() if job.created_at else None,
                }
            )
        return runs


def create_enricher_catalog_service(db: Session) -> EnricherCatalogService:
    """Factory mirroring the other service factories."""
    return EnricherCatalogService(
        db=db, template_repo=EnricherTemplateRepository(db)
    )
