"""
Graph service for high-level graph operations.

This module provides a service layer for graph operations,
integrating repository and logging functionality.
"""

import logging
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Protocol

logger = logging.getLogger(__name__)

from flowsint_types import FlowsintType
from pydantic import BaseModel

from .hooks import (
    GlobalEntityRegistrar,
    ObservationRecorder,
    SubjectSync,
    normalize_repository_props,
)
from .repository import Neo4jGraphRepository
from .repository_protocol import GraphRepositoryProtocol
from .serializer import GraphSerializer, TypeResolver
from .types import GraphData, GraphDict, GraphNode

# Observation source for graph writes in the current execution
# context. The chat executor sets this to "ai_assistant" so AI-made
# writes are attributed to the assistant, not the investigator.
observation_source_context: ContextVar[str] = ContextVar(
    "observation_source_context", default="investigator"
)


class LoggerProtocol(Protocol):
    """Protocol for logger implementations."""

    @staticmethod
    def graph_append(sketch_id: str, message: Dict[str, Any]) -> None:
        """Log a graph append message."""
        ...


class GraphService:
    """
    High-level service for graph operations.

    This service provides a clean interface for enricher operations,
    handling both graph persistence and logging with proper separation of concerns.

    This service can support FlowsintType input or GraphNode input.
    """

    def __init__(
        self,
        sketch_id: str,
        repository: GraphRepositoryProtocol,
        logger: Optional[LoggerProtocol] = None,
        enable_batching: bool = False,
        type_resolver: Optional[TypeResolver] = None,
        db_session: Optional[Any] = None,
        session_factory: Optional[Any] = None,
        observation_recorder: Optional[ObservationRecorder] = None,
        subject_sync: Optional[SubjectSync] = None,
        global_entity_registrar: Optional[GlobalEntityRegistrar] = None,
    ):
        """
        Initialize the graph service.

        Args:
            sketch_id: Investigation sketch ID
            repository: Repository instance (required - dependency injection)
            logger: Optional logger instance
            enable_batching: Enable batch operations
            type_resolver: Optional callable to resolve custom types by name

        Raises:
            ValueError: If repository is not provided
        """
        if repository is None:
            raise ValueError(
                "repository is required. Use create_graph_service() factory "
                "or provide a GraphRepositoryProtocol implementation."
            )
        self._sketch_id = sketch_id
        self._repository = repository
        self._logger = logger
        self._enable_batching = enable_batching
        self._type_resolver = type_resolver
        # Source label recorded on observations for writes through this
        # service instance ("investigator" for UI/API, "ai_assistant"
        # for chat). Enricher runs record via the Celery task diff.
        self.observation_source = "investigator"
        self.record_observations = True
        # Track K: person writes made through this instance, so the
        # variant-duplicate guard sees subjects created earlier in
        # the same (possibly batched) unit of work.
        self._pending_person_writes: List[Dict[str, Any]] = []
        # Injected session (caller owns close) or factory for
        # post-write hooks; defaults preserve legacy behavior.
        self._db_session = db_session
        self._observation_recorder = observation_recorder or ObservationRecorder(
            db_session=db_session, session_factory=session_factory
        )
        self._subject_sync = subject_sync or SubjectSync(
            db_session=db_session, session_factory=session_factory
        )
        self._global_entity_registrar = (
            global_entity_registrar
            or GlobalEntityRegistrar(
                db_session=db_session, session_factory=session_factory
            )
        )

    def _effective_observation_source(self) -> str:
        if self.observation_source != "investigator":
            return self.observation_source
        return observation_source_context.get()

    # Identity fields an enricher write may never overwrite on an
    # investigator-seeded node. The investigator's stated identity
    # is authoritative; conflicting enricher values are recorded
    # as observations + a seed_conflicts entry instead (Farrah E
    # overwrite of the Farrah L seed node, 2026-12-02).
    _SEED_IDENTITY_FIELDS = (
        "full_name",
        "first_name",
        "middle_name",
        "last_name",
        "birth_date",
        "place_of_residence",
    )
    _SEED_IDENTITY_PREFIXES = ("current_address",)



    # --- Identity write guard (stub / resurrection / role) ---
    #
    # Enricher fan-out writes people by name copy: the subject
    # object an enricher re-emits carries a full_name form that
    # may differ from the stored nodeLabel, relatives arrive as
    # fresh Individuals with a restricted role, and merged
    # duplicates keep their old label. Label-keyed MERGE then
    # forked a subject stub, resurrected merged duplicates,
    # downgraded family members, and flipped relatives to
    # primary_subject (Scott Stevens sketch, 2026-12-19).
    # Every node write resolves identity here first:
    #
    # * by durable uuid when the write carries one (subject
    #   resolution is by uuid, never by name copy);
    # * else by (type, label), including soft-deleted nodes;
    # * a write addressed to a merged duplicate redirects to
    #   the canonical survivor (merged_into stamp, else the
    #   survivor's merged_from record, else an alias label);
    # * a soft-deleted node with no survivor stays deleted —
    #   enricher writes skip, investigator creates are refused
    #   with a restore/merge redirect;
    # * roles never downgrade and enrichment_allowed never
    #   flips true->false on a write; enricher writes never
    #   create or flip primary_subject (explicit designation
    #   goes through create_primary_subject /
    #   set_investigation_role, not fan-out);
    # * provenance sources union instead of narrowing.

    _ROLE_RANK = {
        "primary_subject": 50,
        "family_member": 40,
        "candidate_subject": 20,
        "related_person": 10,
        "associate": 10,
        "case_party": 10,
        "organization_contact": 10,
    }
    _PROTECTED_WRITE_KEYS = (
        "deleted_at", "merged_into",
        "nodeProperties.deleted_at", "nodeProperties.merged_into",
    )

    @staticmethod
    def _flat_prop(props: Dict[str, Any], name: str) -> Any:
        """Prop by bare or nodeProperties.-prefixed flat key."""
        if f"nodeProperties.{name}" in props:
            return props[f"nodeProperties.{name}"]
        return props.get(name)

    def _repo_lookup(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Repository identity lookup, tolerant of older repos."""
        lookup = getattr(self._repository, method, None)
        if lookup is None:
            return None
        try:
            result = lookup(*args, **kwargs)
            return result if isinstance(result, dict) else None
        except TypeError:
            kwargs.pop("include_deleted", None)
            try:
                result = lookup(*args, **kwargs)
                return result if isinstance(result, dict) else None
            except Exception:
                return None
        except Exception:
            return None

    def _canonical_for_deleted(
        self, existing: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Canonical survivor of a soft-deleted merged duplicate."""
        current = existing
        for _hop in range(5):
            merged_into = self._flat_prop(current, "merged_into")
            canonical = None
            if merged_into:
                canonical = self._repo_lookup(
                    "get_node_by_uuid", str(merged_into),
                    self._sketch_id, include_deleted=True,
                )
            if canonical is None:
                dup_uuid = current.get("uuid") or self._flat_prop(
                    current, "uuid"
                )
                if dup_uuid:
                    canonical = self._repo_lookup(
                        "find_canonical_for_merged", self._sketch_id,
                        duplicate_uuid=str(dup_uuid),
                    )
            if not canonical:
                return None
            if not canonical.get("deleted_at"):
                return canonical
            current = canonical
        return None

    def _protect_role_and_sources(
        self,
        neo4j_dict: Dict[str, Any],
        existing: Dict[str, Any],
        *,
        enricher_path: bool,
        entity: Optional[Any] = None,
    ) -> None:
        """Never downgrade role/enrichment; union provenance."""
        existing_role = str(
            self._flat_prop(existing, "investigation_role") or ""
        ).strip().lower()
        incoming_role = str(
            neo4j_dict.get("nodeProperties.investigation_role") or ""
        ).strip().lower()
        if existing_role and self._is_person_dict(neo4j_dict):
            keep_role: Optional[str] = None
            if (
                enricher_path
                and incoming_role == "primary_subject"
                and existing_role != "primary_subject"
            ):
                # Fan-out never flips a relative to primary.
                keep_role = existing_role
            elif self._ROLE_RANK.get(existing_role, 0) > (
                self._ROLE_RANK.get(incoming_role, 0)
            ):
                keep_role = existing_role
            if keep_role:
                neo4j_dict["nodeProperties.investigation_role"] = (
                    keep_role
                )
                if entity is not None and hasattr(
                    entity, "investigation_role"
                ):
                    try:
                        entity.investigation_role = keep_role
                    except Exception:
                        pass
        existing_allowed = self._flat_prop(
            existing, "enrichment_allowed"
        )
        incoming_allowed = neo4j_dict.get(
            "nodeProperties.enrichment_allowed"
        )
        if existing_allowed in (True, "true", "True", 1) and (
            incoming_allowed in (False, "false", "False", 0)
        ):
            neo4j_dict["nodeProperties.enrichment_allowed"] = True
            if entity is not None and hasattr(
                entity, "enrichment_allowed"
            ):
                try:
                    entity.enrichment_allowed = True
                except Exception:
                    pass
        # Provenance union: a parcel write must not narrow a
        # family member's sources to the parcel source alone.
        def _sources(props: Dict[str, Any]) -> List[str]:
            out: List[str] = []
            raw = self._flat_prop(props, "sources")
            if isinstance(raw, (list, tuple)):
                out.extend(str(v) for v in raw if v)
            single = self._flat_prop(props, "source")
            if single:
                out.append(str(single))
            return out

        merged_sources = sorted(
            set(_sources(existing)) | set(_sources(neo4j_dict))
        )
        if merged_sources:
            neo4j_dict["nodeProperties.sources"] = merged_sources
            if entity is not None and hasattr(entity, "sources"):
                try:
                    entity.sources = merged_sources
                except Exception:
                    pass

    def _apply_existing_identity(
        self,
        neo4j_dict: Dict[str, Any],
        existing: Dict[str, Any],
        *,
        enricher_path: bool,
        entity: Optional[Any] = None,
    ) -> None:
        """Address a write at the stored node it resolved to."""
        label = existing.get("nodeLabel")
        if label:
            neo4j_dict["nodeLabel"] = label
            if entity is not None:
                try:
                    entity.nodeLabel = label
                except Exception:
                    pass
        node_uuid = existing.get("uuid") or self._flat_prop(
            existing, "uuid"
        )
        if node_uuid:
            neo4j_dict["uuid"] = str(node_uuid)
            if entity is not None:
                try:
                    entity.uuid = str(node_uuid)
                except Exception:
                    pass
        self._protect_role_and_sources(
            neo4j_dict, existing,
            enricher_path=enricher_path, entity=entity,
        )

    def _resolve_write_target(
        self,
        neo4j_dict: Dict[str, Any],
        *,
        enricher_path: bool,
        entity: Optional[Any] = None,
    ) -> bool:
        """Resolve a node write's identity before it lands.

        Returns:
            True to proceed with the (possibly redirected)
            write, False to skip it because the addressed node
            is soft-deleted with no canonical survivor
            (enricher path).

        Raises:
            ValidationError: Investigator-path creation
                addressed to a soft-deleted node.
        """
        for key in self._PROTECTED_WRITE_KEYS:
            neo4j_dict.pop(key, None)
        node_type = neo4j_dict.get("nodeType")
        node_label = neo4j_dict.get("nodeLabel")
        incoming_uuid = neo4j_dict.get("uuid") or neo4j_dict.get(
            "nodeProperties.uuid"
        )
        existing: Optional[Dict[str, Any]] = None
        if incoming_uuid:
            existing = self._repo_lookup(
                "get_node_by_uuid", str(incoming_uuid),
                self._sketch_id, include_deleted=True,
            )
        if existing is None and node_type and node_label:
            existing = self._repo_lookup(
                "get_node_by_type_label", node_type, node_label,
                self._sketch_id, include_deleted=True,
            )
        if existing is None:
            # Fan-out relative under a merged duplicate's label
            # or a canonical alias, with no node at that label:
            # the canonical person already exists; write there
            # instead of forking a duplicate relative.
            if node_label and self._is_person_dict(neo4j_dict):
                canonical = self._repo_lookup(
                    "find_canonical_for_merged", self._sketch_id,
                    duplicate_label=str(node_label),
                )
                if canonical:
                    self._apply_existing_identity(
                        neo4j_dict, canonical,
                        enricher_path=enricher_path, entity=entity,
                    )
                    return True
            if enricher_path and self._is_person_dict(neo4j_dict):
                incoming_role = str(
                    neo4j_dict.get(
                        "nodeProperties.investigation_role"
                    ) or ""
                ).strip().lower()
                if incoming_role == "primary_subject":
                    # Enrichers never create a primary subject;
                    # designation is explicit. A subject write
                    # that resolved to no stored node is a
                    # name-copy stub until reviewed.
                    neo4j_dict[
                        "nodeProperties.investigation_role"
                    ] = "candidate_subject"
                    neo4j_dict[
                        "nodeProperties.enrichment_allowed"
                    ] = False
                    neo4j_dict["nodeProperties.needs_review"] = True
                    neo4j_dict["nodeProperties.review_reason"] = (
                        "enricher write marked a new node "
                        "primary_subject without resolving to a "
                        "stored subject; downgraded to candidate "
                        "pending investigator designation"
                    )
                    if entity is not None:
                        for attr, value in (
                            ("investigation_role", "candidate_subject"),
                            ("enrichment_allowed", False),
                        ):
                            if hasattr(entity, attr):
                                try:
                                    setattr(entity, attr, value)
                                except Exception:
                                    pass
            return True
        if not existing.get("deleted_at"):
            self._apply_existing_identity(
                neo4j_dict, existing,
                enricher_path=enricher_path, entity=entity,
            )
            return True
        canonical = self._canonical_for_deleted(existing)
        if canonical:
            logger.info(
                "graph write redirected from merged duplicate "
                "%s (%s) to canonical %s (%s) in sketch %s",
                existing.get("nodeLabel"),
                existing.get("uuid"),
                canonical.get("nodeLabel"),
                canonical.get("uuid"),
                self._sketch_id,
            )
            self._apply_existing_identity(
                neo4j_dict, canonical,
                enricher_path=enricher_path, entity=entity,
            )
            return True
        if enricher_path:
            logger.info(
                "graph write skipped: %s (%s) is soft-deleted "
                "with no canonical survivor in sketch %s; "
                "deleted stays deleted",
                existing.get("nodeLabel"),
                existing.get("uuid"),
                self._sketch_id,
            )
            return False
        from flowsint_core.core.services.exceptions import (
            ValidationError,
        )

        raise ValidationError(
            f"Node '{existing.get('nodeLabel')}' was deleted "
            "in this sketch and has no merged survivor. "
            "Restore it (undo) or merge into the surviving "
            "node instead of recreating it by name."
        )

    def _resolve_endpoint_label(
        self, obj: Any, node_type: str, node_label: str
    ) -> Optional[str]:
        """Stored label a relationship endpoint should address.

        Redirects merged-duplicate endpoints to the canonical
        survivor's label; returns None when the endpoint is
        soft-deleted with no survivor (edge is skipped, the
        deleted node regains no edges).
        """
        obj_uuid = getattr(obj, "uuid", None)
        existing: Optional[Dict[str, Any]] = None
        if obj_uuid:
            existing = self._repo_lookup(
                "get_node_by_uuid", str(obj_uuid),
                self._sketch_id, include_deleted=True,
            )
        if existing is None and node_type and node_label:
            existing = self._repo_lookup(
                "get_node_by_type_label", node_type, node_label,
                self._sketch_id, include_deleted=True,
            )
        if existing is None:
            return node_label
        if not existing.get("deleted_at"):
            return str(existing.get("nodeLabel") or node_label)
        canonical = self._canonical_for_deleted(existing)
        if canonical:
            return str(canonical.get("nodeLabel") or node_label)
        return None

    def _normalize_person_names(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Repair defective person name fields before a graph write.

        Entity-creation boundary (defense in depth): a surname
        carrying a glued middle initial (``last_name="L
        Johnson"``) is split into middle_initial + surname,
        the full name rebuilt, and the original form preserved
        as an alias with a ``name_repair`` note — no matter
        which parser produced the fields. When the node label
        equals the defective full name, the label follows the
        repair (labels are the dedupe key; a defective label
        forks duplicates). Best-effort: failures leave the
        write unchanged.
        """
        try:
            node_type = str(neo4j_dict.get("nodeType") or "").lower()
            base_type = str(
                neo4j_dict.get("nodeProperties.custom_base_type") or ""
            ).lower()
            if node_type != "individual" and base_type != "individual":
                return
            from flowsint_core.core.services import name_normalization as _nn

            props = {
                key: neo4j_dict.get(f"nodeProperties.{key}")
                for key in (
                    "full_name", "first_name", "middle_name",
                    "middle_initial", "last_name", "name_suffix",
                    "aliases", "name_repair",
                )
            }
            if not (props.get("last_name") or props.get("full_name")):
                return
            repaired, repairs = _nn.normalize_person_name_fields(props)
            if not repairs:
                return
            for key in (
                "full_name", "first_name", "middle_name",
                "middle_initial", "last_name", "name_suffix",
                "aliases", "name_repair",
            ):
                if key in repaired:
                    neo4j_dict[f"nodeProperties.{key}"] = repaired[key]
                    if entity is not None and hasattr(entity, key):
                        try:
                            setattr(entity, key, repaired[key])
                        except Exception:
                            pass
            old_full = str(props.get("full_name") or "")
            new_full = str(repaired.get("full_name") or "")
            if (
                new_full
                and old_full
                and new_full != old_full
                and str(neo4j_dict.get("nodeLabel") or "") == old_full
            ):
                neo4j_dict["nodeLabel"] = new_full
        except Exception:
            return


    def _ensure_document_content(
        self, neo4j_dict: Dict[str, Any]
    ) -> None:
        """Fill readable ``content`` on Document nodes.

        A Document node without rendered content is a stub
        the investigator cannot read; render its description
        payload (JSON or text) into Markdown at the write
        boundary so every writer produces a real document.
        Best-effort: failures leave the write unchanged.
        """
        try:
            node_type = str(neo4j_dict.get("nodeType") or "").lower()
            if node_type != "document":
                return
            if str(
                neo4j_dict.get("nodeProperties.content") or ""
            ).strip():
                return
            description = neo4j_dict.get(
                "nodeProperties.description"
            )
            if not str(description or "").strip():
                return
            from flowsint_core.core.services.document_render import (
                render_document_markdown,
            )

            title = str(
                neo4j_dict.get("nodeProperties.title")
                or neo4j_dict.get("nodeLabel")
                or "Document"
            )
            neo4j_dict["nodeProperties.content"] = (
                render_document_markdown(title, description)
            )
            neo4j_dict["nodeProperties.content_format"] = "markdown"
        except Exception:
            return

    def _normalize_person_name_updates(
        self, flatten_updates: Dict[str, Any]
    ) -> None:
        """Repair name fields inside a flattened node update.

        Only updates touching person name fields are examined;
        the repair runs on the update's own name props (a
        partial update carrying only ``last_name="L Johnson"``
        still splits correctly). Best-effort.
        """
        try:
            name_keys = (
                "full_name", "first_name", "middle_name",
                "middle_initial", "last_name", "name_suffix",
                "aliases", "name_repair",
            )
            props = {
                key: flatten_updates.get(f"nodeProperties.{key}")
                for key in name_keys
                if f"nodeProperties.{key}" in flatten_updates
            }
            if not (props.get("last_name") or props.get("full_name")):
                return
            from flowsint_core.core.services import name_normalization as _nn

            repaired, repairs = _nn.normalize_person_name_fields(props)
            if not repairs:
                return
            for key in name_keys:
                if key in repaired:
                    flatten_updates[f"nodeProperties.{key}"] = repaired[key]
        except Exception:
            return

    @staticmethod
    def _is_birth_date_extension(seed_value: str, incoming_value: str) -> bool:
        """True when incoming strictly extends seed birth-date precision.

        Both values must be normalized ``YYYY[-MM[-DD]]`` with
        valid month/day ranges, and incoming must start with the
        seed value on a ``-`` boundary (``1963`` -> ``1963-11``
        or ``1963-11-15``; ``1963-11`` -> ``1963-11-15``).
        Replacement (``1963`` -> ``1964-01-01``), downgrade, and
        malformed values are not extensions.
        """
        import calendar
        import re as _re

        pattern = r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$"
        seed_match = _re.match(pattern, seed_value.strip())
        incoming_match = _re.match(pattern, incoming_value.strip())
        if not seed_match or not incoming_match:
            return False
        seed_norm = seed_value.strip()
        incoming_norm = incoming_value.strip()
        if not incoming_norm.startswith(seed_norm + "-"):
            return False
        year = int(incoming_match.group(1))
        month = incoming_match.group(2)
        day = incoming_match.group(3)
        if month is not None and not (1 <= int(month) <= 12):
            return False
        if day is not None:
            if month is None:
                return False
            if not (1 <= int(day) <= calendar.monthrange(year, int(month))[1]):
                return False
        return True

    def _protect_seed_identity(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Restore investigator-seeded identity fields before a write.

        When the node being written already exists with
        ``investigator_seed`` provenance and the incoming write is
        not itself investigator-seeded, identity fields keep their
        seed values. Conflicting incoming values are preserved as
        observations (so contradiction review surfaces them) and
        appended to the node's ``seed_conflicts`` JSON prop.
        Best-effort: any failure leaves the write unchanged.
        """
        import json as _json
        from datetime import datetime, timezone

        try:
            node_type = neo4j_dict.get("nodeType")
            node_label = neo4j_dict.get("nodeLabel")
            if not node_type or not node_label:
                return
            lookup = getattr(
                self._repository, "get_node_by_type_label", None
            )
            if lookup is None:
                return
            existing = lookup(node_type, node_label, self._sketch_id)
            if not existing:
                return

            def _sources_of(props: Dict[str, Any]) -> List[str]:
                out: List[str] = []
                raw = props.get("nodeProperties.sources")
                if isinstance(raw, (list, tuple)):
                    out.extend(str(s) for s in raw if s)
                single = props.get("nodeProperties.source")
                if single:
                    out.append(str(single))
                return out

            existing_sources = _sources_of(existing)
            if "investigator_seed" not in existing_sources:
                return
            incoming_source = str(
                neo4j_dict.get("nodeProperties.source") or ""
            )
            if incoming_source == "investigator_seed":
                return

            now = datetime.now(timezone.utc).isoformat()
            conflicts: List[Dict[str, Any]] = []
            for field in self._SEED_IDENTITY_FIELDS:
                key = f"nodeProperties.{field}"
                seed_value = existing.get(key)
                incoming_value = neo4j_dict.get(key)
                if seed_value in (None, "") or incoming_value in (None, ""):
                    continue
                if str(seed_value) == str(incoming_value):
                    continue
                if field == "birth_date" and self._is_birth_date_extension(
                    str(seed_value), str(incoming_value)
                ):
                    # Precision extension is not a replacement:
                    # seed "1963" + enricher "1963-11-15" keeps
                    # the seed fact and adds month/day (Mat
                    # 2026-12-19 MyCase/FTN DOB defect). A
                    # differing year/month still reverts below.
                    continue
                neo4j_dict[key] = seed_value
                conflicts.append({
                    "field": field,
                    "seed_value": str(seed_value),
                    "incoming_value": str(incoming_value),
                    "source": incoming_source or "unknown",
                    "at": now,
                })
                if entity is not None and hasattr(entity, field):
                    try:
                        setattr(entity, field, seed_value)
                    except Exception:
                        pass
            for prefix in self._SEED_IDENTITY_PREFIXES:
                flat_prefix = f"nodeProperties.{prefix}"
                seed_group = {
                    k: v for k, v in existing.items()
                    if k == flat_prefix or k.startswith(flat_prefix + ".")
                }
                incoming_group = {
                    k: v for k, v in neo4j_dict.items()
                    if k == flat_prefix or k.startswith(flat_prefix + ".")
                }
                if not seed_group or not incoming_group:
                    continue
                if seed_group == incoming_group:
                    continue
                for key in list(neo4j_dict.keys()):
                    if key == flat_prefix or key.startswith(flat_prefix + "."):
                        del neo4j_dict[key]
                neo4j_dict.update(seed_group)
                conflicts.append({
                    "field": prefix,
                    "seed_value": _json.dumps(seed_group, default=str)[:500],
                    "incoming_value": _json.dumps(
                        incoming_group, default=str
                    )[:500],
                    "source": incoming_source or "unknown",
                    "at": now,
                })

            # Provenance union: a write must never drop the
            # investigator_seed marker from sources.
            merged_sources = sorted(
                set(existing_sources) | set(_sources_of(neo4j_dict))
            )
            if merged_sources:
                neo4j_dict["nodeProperties.sources"] = merged_sources
                if entity is not None and hasattr(entity, "sources"):
                    try:
                        entity.sources = merged_sources
                    except Exception:
                        pass

            # Surname-variant union (Track J): enrichers may ADD
            # variants with provenance, but a seeded variant is
            # never dropped by a write that omits it.
            self._union_seed_variants(existing, neo4j_dict, entity)

            if not conflicts:
                return
            prior_conflicts: List[Dict[str, Any]] = []
            raw_prior = existing.get("nodeProperties.seed_conflicts")
            if isinstance(raw_prior, str) and raw_prior.strip():
                try:
                    parsed = _json.loads(raw_prior)
                    if isinstance(parsed, list):
                        prior_conflicts = [
                            c for c in parsed if isinstance(c, dict)
                        ]
                except ValueError:
                    prior_conflicts = []
            neo4j_dict["nodeProperties.seed_conflicts"] = _json.dumps(
                (prior_conflicts + conflicts)[-50:], default=str
            )
            node_uuid = existing.get("uuid")
            if node_uuid and self.record_observations:
                try:
                    from flowsint_core.core.services.observation_service import (
                        record_node_write_observations,
                    )

                    observation_props: Dict[str, Any] = {
                        c["field"]: c["incoming_value"] for c in conflicts
                    }
                    observation_props["source"] = (
                        incoming_source
                        or self._effective_observation_source()
                    )
                    observation_props["collected_at"] = now
                    record_node_write_observations(
                        self._sketch_id,
                        str(node_uuid),
                        observation_props,
                        default_source=observation_props["source"],
                    )
                except Exception:
                    pass
        except Exception:
            # Seed protection is best-effort provenance safety; it
            # must never fail the graph write itself.
            return

    @staticmethod
    def _union_seed_variants(
        existing: Dict[str, Any],
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Union surname-variant props on a seeded node write.

        Existing variants come from the stored ``name_variants``
        prop and ``seed_anchors`` JSON; incoming variants (added
        by an enricher with provenance) merge in, winning per
        surname. ``alternate_surnames`` is rebuilt from the
        union. No-op when neither side carries variants.
        """
        import json as _json
        import re as _re

        def _entries(raw: Any) -> List[Dict[str, Any]]:
            if isinstance(raw, str):
                try:
                    raw = _json.loads(raw)
                except ValueError:
                    return []
            if not isinstance(raw, list):
                return []
            return [e for e in raw if isinstance(e, dict)]

        def _key(entry: Dict[str, Any]) -> str:
            key = str(entry.get("surname_key") or "")
            if key:
                return key
            tokens = _re.findall(
                r"[a-z]+", str(entry.get("surname") or "").lower()
            )
            return tokens[-1] if tokens else ""

        existing_entries = _entries(
            existing.get("nodeProperties.name_variants")
        )
        stored = existing.get("nodeProperties.seed_anchors")
        if isinstance(stored, str):
            try:
                stored = _json.loads(stored)
            except ValueError:
                stored = {}
        if isinstance(stored, dict):
            existing_entries.extend(_entries(stored.get("name_variants")))
        incoming_entries = _entries(
            neo4j_dict.get("nodeProperties.name_variants")
        )
        if not existing_entries and not incoming_entries:
            return
        by_key: Dict[str, Dict[str, Any]] = {}
        for entry in existing_entries:
            key = _key(entry)
            if key:
                by_key[key] = entry
        for entry in incoming_entries:
            key = _key(entry)
            if key:
                by_key[key] = entry
        union = [by_key[key] for key in sorted(by_key)]
        neo4j_dict["nodeProperties.name_variants"] = _json.dumps(union)
        surnames = [
            str(e.get("surname") or "") for e in union if e.get("surname")
        ]
        neo4j_dict["nodeProperties.alternate_surnames"] = surnames
        if entity is not None:
            for attr, value in (
                ("name_variants", _json.dumps(union)),
                ("alternate_surnames", surnames),
            ):
                if hasattr(entity, attr):
                    try:
                        setattr(entity, attr, value)
                    except Exception:
                        pass

    _SOURCE_URL_FLAT_KEYS = (
        "source_url", "source_urls", "source_url_by_enricher",
        "source_url_suspect", "source_url_suspect_url",
        "source_url_suspect_reason", "source_url_suspect_at",
    )

    def _union_source_urls(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Union source-record URLs with the stored node's, pre-write.

        Node writes MERGE by (type, label) with ``SET n += $props``,
        so an incoming ``source_urls`` list would replace the
        stored one and drop record URLs earlier enrichers
        attached. Union them here (lists merge, by-enricher maps
        merge, suspect flags survive) so URL provenance only
        ever grows. Best-effort: any failure leaves the write
        unchanged.
        """
        try:
            from flowsint_core.core.source_url import union_source_url_props

            node_type = neo4j_dict.get("nodeType")
            node_label = neo4j_dict.get("nodeLabel")
            if not node_type or not node_label:
                return
            lookup = getattr(
                self._repository, "get_node_by_type_label", None
            )
            if lookup is None:
                return
            existing = lookup(node_type, node_label, self._sketch_id)
            if not existing:
                return

            def _props_of(flat: Dict[str, Any]) -> Dict[str, Any]:
                return {
                    key: flat.get(f"nodeProperties.{key}")
                    for key in self._SOURCE_URL_FLAT_KEYS
                }

            merged = union_source_url_props(
                _props_of(existing), _props_of(neo4j_dict)
            )
            for key, value in merged.items():
                neo4j_dict[f"nodeProperties.{key}"] = value
                if entity is not None and hasattr(entity, key):
                    try:
                        setattr(entity, key, value)
                    except Exception:
                        pass
        except Exception:
            # URL union is provenance safety; it must never fail
            # the graph write itself.
            return

    # --- Track K: variant-duplicate guard + maiden derivation ---

    _MAIDEN_PROP_KEYS = (
        "maiden_name", "maiden_surname", "birth_surname", "nee",
        "married_name", "married_surname", "current_surname",
    )

    def _bare_props(self, neo4j_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Bare node properties from a flattened neo4j dict.

        Dot-flattened nested props (``nodeProperties.seed_anchors
        .name_variants``) are reconstructed into nested dicts so
        variant detection sees the same shape as a graph read.
        """
        props: Dict[str, Any] = {}
        for key, value in neo4j_dict.items():
            if not key.startswith("nodeProperties."):
                continue
            rest = key[len("nodeProperties."):]
            if "." not in rest:
                props[rest] = value
                continue
            head, tail = rest.split(".", 1)
            nested = props.get(head)
            if not isinstance(nested, dict):
                nested = {}
                props[head] = nested
            nested[tail] = value
        return props

    def _is_person_dict(self, neo4j_dict: Dict[str, Any]) -> bool:
        """True when a flattened dict is an Individual(-derived) node."""
        node_type = str(neo4j_dict.get("nodeType") or "").lower()
        base_type = str(
            neo4j_dict.get("nodeProperties.custom_base_type") or ""
        ).lower()
        return node_type == "individual" or base_type == "individual"

    def _authorized_subject_entries(self) -> List[Dict[str, Any]]:
        """Person entries for variant-duplicate detection.

        Loads the sketch graph and returns every person node as
        ``{node_id, uuid, label, props}`` (detection filters to
        authorized subjects), plus person writes pending through
        this instance (batched creates not yet flushed).
        """
        entries: List[Dict[str, Any]] = []
        try:
            from .types import node_props_dict

            graph = self.get_sketch_graph()
            for node in graph.nodes:
                props = node_props_dict(node)
                node_type = str(getattr(node, "nodeType", "") or "").lower()
                base_type = str(props.get("custom_base_type") or "").lower()
                if node_type != "individual" and base_type != "individual":
                    continue
                entries.append({
                    "node_id": str(node.id or ""),
                    "uuid": str(node.uuid or ""),
                    "label": str(
                        props.get("full_name") or node.nodeLabel or ""
                    ),
                    "props": props,
                })
        except Exception:
            pass
        entries.extend(self._pending_person_writes)
        return entries

    def _stamp_variant_suspect(
        self, neo4j_dict: Dict[str, Any], verdict: Dict[str, Any]
    ) -> None:
        """Stamp variant-suspect review markers onto a node write."""
        neo4j_dict["nodeProperties.variant_suspect_of"] = (
            verdict.get("subject_uuid") or verdict.get("subject_node_id") or ""
        )
        neo4j_dict["nodeProperties.variant_suspect_reason"] = (
            verdict.get("redirect") or ""
        )
        neo4j_dict["nodeProperties.needs_review"] = True
        neo4j_dict["nodeProperties.review_reason"] = (
            verdict.get("redirect") or ""
        )
        # A variant-suspect is a candidate pending review: if
        # the write carries no role, default it to
        # candidate_subject (never an authorized role).
        if not neo4j_dict.get("nodeProperties.investigation_role"):
            neo4j_dict["nodeProperties.investigation_role"] = (
                "candidate_subject"
            )
            neo4j_dict.setdefault(
                "nodeProperties.enrichment_allowed", False
            )

    def _guard_variant_duplicate(
        self, neo4j_dict: Dict[str, Any], *, enricher_path: bool
    ) -> None:
        """Refuse/stamp variant duplicates at person creation (K2).

        A new Individual that is a surname-variant duplicate of
        an authorized subject (see services/variant_duplicate)
        is refused on investigator paths (API/UI/chat funnel
        through ``create_node``) with a structured redirect to
        add_name_variant/merge. The softer possible-variant
        case is refused with a propose-variant response unless
        the write carries ``distinct_person_evidence``, in
        which case the node is created as a candidate stamped
        ``variant_suspect_of`` for review. Enricher writes
        (``create_node_from_flowsint_type``) never fail the job:
        suspected duplicates are stamped and proceed as
        candidates; post-enrichment review surfaces the merge
        candidate. Writes to an existing node (same type+label)
        are updates, not creations, and are never guarded —
        investigator repairs through nodes/edit stay possible.

        Raises:
            ValidationError: On investigator paths when the
                creation is a variant duplicate without
                distinct-person evidence.
        """
        if not self._is_person_dict(neo4j_dict):
            return
        node_type = neo4j_dict.get("nodeType")
        node_label = neo4j_dict.get("nodeLabel")
        lookup = getattr(self._repository, "get_node_by_type_label", None)
        if lookup is not None and node_type and node_label:
            try:
                if lookup(node_type, node_label, self._sketch_id):
                    return  # existing node: update, not creation
            except Exception:
                pass
        if node_label and any(
            pending.get("label") == node_label
            for pending in self._pending_person_writes
        ):
            return
        props = self._bare_props(neo4j_dict)
        try:
            from flowsint_core.core.services.variant_duplicate import (
                VERDICT_HARD,
                detect_variant_duplicate,
                distinct_person_evidence_of,
            )

            verdict = detect_variant_duplicate(
                props, self._authorized_subject_entries()
            )
        except Exception:
            # Detection is layered defense (chat pre-check, gate
            # K3, merge candidates); an internal detection error
            # must not break unrelated person creation.
            return
        if verdict is None:
            return
        if enricher_path:
            self._stamp_variant_suspect(neo4j_dict, verdict)
            return
        evidence = distinct_person_evidence_of(props)
        if verdict["verdict"] != VERDICT_HARD and evidence:
            self._stamp_variant_suspect(neo4j_dict, verdict)
            return
        from flowsint_core.core.services.exceptions import ValidationError

        raise ValidationError(
            f"{verdict['redirect']}. {verdict['guidance']}"
        )

    def _track_pending_person_write(self, neo4j_dict: Dict[str, Any]) -> None:
        """Remember a person write for later guard checks."""
        if not self._is_person_dict(neo4j_dict):
            return
        props = self._bare_props(neo4j_dict)
        self._pending_person_writes.append({
            "node_id": "",
            "uuid": str(props.get("uuid") or ""),
            "label": str(
                props.get("full_name") or neo4j_dict.get("nodeLabel") or ""
            ),
            "props": props,
        })

    def _derive_maiden_variants_flat(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Derive maiden-name variants on a person write (K5).

        Enricher write-back and investigator creates carrying
        ``maiden_name`` (or a recorded married surname) derive
        that surname as a variant with provenance
        ``maiden_name_record``, written consistently to
        name_variants / alternate_surnames / seed_anchors.
        Best-effort: failures leave the write unchanged.
        """
        if not self._is_person_dict(neo4j_dict):
            return
        props = self._bare_props(neo4j_dict)
        if not any(props.get(key) for key in self._MAIDEN_PROP_KEYS):
            return
        try:
            import json as _json

            from flowsint_core.core.services.name_variants import (
                apply_variants_to_props,
                derive_maiden_variants,
            )

            records = derive_maiden_variants(props)
            if not records:
                return
            updated, _added = apply_variants_to_props(props, records)
            neo4j_dict["nodeProperties.name_variants"] = _json.dumps(
                updated.get("name_variants") or []
            )
            neo4j_dict["nodeProperties.alternate_surnames"] = (
                updated.get("alternate_surnames") or []
            )
            neo4j_dict["nodeProperties.seed_anchors"] = _json.dumps(
                updated.get("seed_anchors") or {}
            )
            if updated.get("aliases"):
                neo4j_dict["nodeProperties.aliases"] = updated["aliases"]
            if entity is not None:
                for attr, value in (
                    ("name_variants", neo4j_dict["nodeProperties.name_variants"]),
                    ("alternate_surnames", updated.get("alternate_surnames") or []),
                    ("seed_anchors", neo4j_dict["nodeProperties.seed_anchors"]),
                ):
                    if hasattr(entity, attr):
                        try:
                            setattr(entity, attr, value)
                        except Exception:
                            pass
        except Exception:
            return

    def _derive_maiden_variants_update(
        self, element_id: str, flatten_updates: Dict[str, Any]
    ) -> None:
        """Derive maiden variants when an update sets maiden props.

        Reads the stored node, overlays the update, and folds
        derived variant surfaces into the same update (no
        recursive write). Best-effort.
        """
        if not any(
            f"nodeProperties.{key}" in flatten_updates
            for key in self._MAIDEN_PROP_KEYS
        ):
            return
        try:
            import json as _json

            from flowsint_core.core.services.name_variants import (
                apply_variants_to_props,
                derive_maiden_variants,
            )

            from .types import node_props_dict

            nodes = self.get_nodes_by_ids([element_id])
            if not nodes:
                return
            props = node_props_dict(nodes[0])
            for key, value in flatten_updates.items():
                if key.startswith("nodeProperties."):
                    props[key[len("nodeProperties."):]] = value
            records = derive_maiden_variants(props)
            if not records:
                return
            updated, _added = apply_variants_to_props(props, records)
            flatten_updates["nodeProperties.name_variants"] = _json.dumps(
                updated.get("name_variants") or []
            )
            flatten_updates["nodeProperties.alternate_surnames"] = (
                updated.get("alternate_surnames") or []
            )
            flatten_updates["nodeProperties.seed_anchors"] = _json.dumps(
                updated.get("seed_anchors") or {}
            )
            if updated.get("aliases"):
                flatten_updates["nodeProperties.aliases"] = updated["aliases"]
        except Exception:
            return

    def _after_node_write(self, element_id: Optional[str]) -> None:
        """Best-effort provenance recording after a non-batched write.

        Records observations for the node's data properties and syncs
        the primary-subject record when role properties are present.
        Never raises into the graph write path.
        """
        if not element_id:
            return
        try:
            rows = self._repository.get_nodes_by_ids([element_id], self._sketch_id)
            if not rows:
                return
            props = rows[0].get("data") or rows[0]
            node_uuid = props.get("uuid")
            if not node_uuid:
                return
            # Repository rows carry flattened storage keys
            # (nodeProperties.<name>); normalize to bare names. The
            # nested entity keys are authoritative: overlay them
            # after top-level duplicates so a stale top-level mirror
            # value can never win over the entity value.
            props = normalize_repository_props(props)
            if self.record_observations:
                self._observation_recorder.record(
                    self._sketch_id, str(node_uuid), props,
                    source=self._effective_observation_source(),
                )
                if "investigation_role" in props:
                    self._sync_subject_record(str(node_uuid), props)
            # Global-entity registry: cross-investigation leads
            # only, never an auto-merge. Runs even when
            # observation recording is disabled for this instance.
            self._global_entity_registrar.register_node_write(
                self._sketch_id, str(node_uuid), props
            )
        except Exception:
            # Provenance recording must never fail a graph write.
            pass

    def _sync_subject_record(self, node_uuid: str, props: Dict[str, Any]) -> None:
        """Mirror role properties into the primary_subjects record."""
        self._subject_sync.sync(self._sketch_id, node_uuid, props)

    @property
    def sketch_id(self) -> str:
        """Get the sketch ID."""
        return self._sketch_id

    @property
    def repository(self) -> GraphRepositoryProtocol:
        """Get the underlying repository."""
        return self._repository

    def create_node(self, node_obj: GraphNode) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - GraphNode object: create_node(obj)

        Args:
            node_obj: a GraphNode object
        """

        if isinstance(node_obj, FlowsintType):
            raise Exception(
                "create_node method takes a GraphNode as input. If you want to insert a node from a FlowsintType, please use create_node_from_flowsint_type method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.graph_node_to_neo4j_dict(node_obj)
        self._normalize_person_names(neo4j_node_dict)
        self._ensure_document_content(neo4j_node_dict)
        # Identity guard: uuid/label resolution, merged-
        # duplicate redirect, deleted-stays-deleted, role
        # protection. Runs before the variant guard so a
        # redirected write is an update, not a creation.
        if not self._resolve_write_target(
            neo4j_node_dict, enricher_path=False
        ):
            return None
        # Track K2: investigator-path creation of a variant
        # duplicate is refused with a redirect.
        self._guard_variant_duplicate(neo4j_node_dict, enricher_path=False)
        self._protect_seed_identity(neo4j_node_dict)
        self._derive_maiden_variants_flat(neo4j_node_dict)
        self._union_source_urls(neo4j_node_dict)
        self._track_pending_person_write(neo4j_node_dict)

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def create_node_from_flowsint_type(self, node_obj: FlowsintType) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - FlowsintType object: create_node(obj)

        Args:
            node_obj: a FlowsintType object
        """

        if isinstance(node_obj, GraphNode):
            raise Exception(
                "create_node_from_flowsint_type method takes a FlowsintType as input. If you want to insert a node from a GraphNode, please use create_node method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.flowsint_type_to_neo4j_dict(
            node_obj
        )
        self._normalize_person_names(neo4j_node_dict, entity=node_obj)
        self._ensure_document_content(neo4j_node_dict)
        # Identity guard (see _resolve_write_target): subject
        # writes attach to the stored subject by uuid/label,
        # merged duplicates redirect to the survivor, deleted
        # nodes stay deleted, roles never downgrade/flip.
        if not self._resolve_write_target(
            neo4j_node_dict, enricher_path=True, entity=node_obj
        ):
            return None
        # Track K2: enricher writes stamp suspected variant
        # duplicates for review instead of failing the job.
        self._guard_variant_duplicate(neo4j_node_dict, enricher_path=True)
        self._protect_seed_identity(neo4j_node_dict, entity=node_obj)
        self._derive_maiden_variants_flat(neo4j_node_dict, entity=node_obj)
        self._union_source_urls(neo4j_node_dict, entity=node_obj)
        self._track_pending_person_write(neo4j_node_dict)

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def get_sketch_graph(self) -> GraphData:
        graph_data = self.repository.get_sketch_graph(self.sketch_id)
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def get_nodes_by_ids(self, node_ids: List[str]) -> List[GraphNode]:
        nodes = self.repository.get_nodes_by_ids(node_ids, self.sketch_id)
        return GraphSerializer.deserialize_nodes(
            nodes, type_resolver=self._type_resolver
        )

    def get_nodes_by_ids_for_task(self, node_ids: List[str]) -> List[BaseModel]:
        nodes = self.get_nodes_by_ids(node_ids)
        entities: List[BaseModel] = []
        for node in nodes:
            entity = GraphSerializer.graph_node_to_flowsint_type(node)
            # Enricher inputs must carry the stored identity:
            # without uuid + nodeLabel, a subject write-back
            # resolves by name copy and forks a stub whenever
            # full_name differs from the stored label.
            try:
                if node.uuid:
                    entity.uuid = str(node.uuid)  # type: ignore[attr-defined]
                if node.nodeLabel:
                    entity.nodeLabel = node.nodeLabel
            except Exception:
                pass
            entities.append(entity)
        return entities

    def create_relationship(
        self,
        from_obj: BaseModel,
        to_obj: BaseModel,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Create a relationship between two nodes.

        Supports 1 signature:
         - Pydantic objects: create_relationship(obj1, obj2, "rel_label")

        Args:
            from_obj: A GraphNode object (source)
            to_obj: A GraphNode object (target)
            rel_label: Relationship label (ex: "IS_CONNECTED_TO")
            **properties: Additional relationship properties
        """

        neo4j_rel_dict: GraphDict = GraphSerializer.graph_edge_to_neo4j_dict(
            from_obj, to_obj, rel_label, properties=properties
        )
        # Endpoint identity: merged-duplicate endpoints
        # redirect to the canonical survivor; a soft-deleted
        # endpoint with no survivor takes no new edges.
        from_label = self._resolve_endpoint_label(
            from_obj,
            str(neo4j_rel_dict.get("from_type") or ""),
            str(neo4j_rel_dict.get("from_label") or ""),
        )
        to_label = self._resolve_endpoint_label(
            to_obj,
            str(neo4j_rel_dict.get("to_type") or ""),
            str(neo4j_rel_dict.get("to_label") or ""),
        )
        if from_label is None or to_label is None:
            logger.info(
                "relationship %s skipped: soft-deleted endpoint "
                "with no canonical survivor in sketch %s",
                rel_label, self._sketch_id,
            )
            return
        neo4j_rel_dict["from_label"] = from_label
        neo4j_rel_dict["to_label"] = to_label
        for obj, label in ((from_obj, from_label), (to_obj, to_label)):
            try:
                obj.nodeLabel = label
            except Exception:
                pass

        if self._enable_batching:
            self._repository.add_to_batch(
                "relationship",
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )
        else:
            self._repository.create_relationship(
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )

    def create_relationship_by_element_id(
        self,
        from_element_id: str,
        to_element_id: str,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ):
        return self._repository.create_relationship_by_element_id(
            from_element_id=from_element_id,
            to_element_id=to_element_id,
            rel_label=rel_label,
            sketch_id=self._sketch_id,
            properties=properties,
        )

    def get_neighbors(self, node_id: str) -> GraphData:
        graph_data = self._repository.get_neighbors(
            node_id=node_id,
            sketch_id=self._sketch_id,
        )
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def update_node(
        self,
        element_id: str,
        updates: Dict[str, Any],
        *,
        allow_identity_markers: bool = False,
    ) -> str | None:
        flatten_updates = GraphSerializer.flatten(updates)
        if not allow_identity_markers:
            # deleted_at/merged_into are lifecycle markers
            # owned by delete/restore and merge execution;
            # ordinary updates never clear or set them. Merge
            # execution stamps merged_into explicitly.
            for key in self._PROTECTED_WRITE_KEYS:
                flatten_updates.pop(key, None)
        # A write addressed to a merged duplicate lands on the
        # canonical survivor; a deleted node with no survivor
        # stays deleted (repository update already no-ops).
        existing = self._repo_lookup(
            "get_node_by_element_id", element_id,
            self._sketch_id, include_deleted=True,
        )
        if existing and existing.get("deleted_at"):
            canonical = self._canonical_for_deleted(existing)
            if canonical and canonical.get("_element_id"):
                element_id = str(canonical["_element_id"])
        self._normalize_person_name_updates(flatten_updates)
        # Track K5: maiden-name updates derive variants in the
        # same write. (Creation is guarded; updates are the
        # investigator's repair path and stay unguarded.)
        self._derive_maiden_variants_update(element_id, flatten_updates)
        """Update a node by its element ID."""
        result = self._repository.update_node(
            element_id=element_id,
            updates=flatten_updates,
            sketch_id=self._sketch_id,
        )
        self._after_node_write(element_id)
        return result

    def update_nodes_positions(self, positions: List[Dict[str, Any]]) -> int:
        """Update positions (x, y) for multiple nodes in batch."""
        return self._repository.update_nodes_positions(
            positions=positions,
            sketch_id=self._sketch_id,
        )

    def delete_nodes(self, node_ids: List[str]) -> int:
        """Delete nodes by their element IDs."""
        return self._repository.delete_nodes(
            node_ids=node_ids,
            sketch_id=self._sketch_id,
        )

    def delete_relationships(self, relationship_ids: List[str]) -> int:
        """Delete relationships by their element IDs."""
        return self._repository.delete_relationships(
            relationship_ids=relationship_ids,
            sketch_id=self._sketch_id,
        )

    def restore_nodes(self, node_ids: List[str]) -> int:
        """Undo a soft delete of nodes (clear deleted_at)."""
        restore = getattr(self._repository, "restore_nodes", None)
        if restore is None:
            return 0
        return restore(node_ids=node_ids, sketch_id=self._sketch_id)

    def restore_relationships(self, relationship_ids: List[str]) -> int:
        """Undo a soft delete of relationships (clear deleted_at)."""
        restore = getattr(self._repository, "restore_relationships", None)
        if restore is None:
            return 0
        return restore(
            relationship_ids=relationship_ids, sketch_id=self._sketch_id
        )

    def delete_all_sketch_nodes(self) -> int:
        """Delete all nodes and relationships for the sketch."""
        return self._repository.delete_all_sketch_nodes(
            sketch_id=self._sketch_id,
        )

    def update_relationship(
        self, element_id: str, properties: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """Update a relationship by its element ID."""
        return self._repository.update_relationship(
            element_id=element_id,
            rel_obj=properties,
            sketch_id=self._sketch_id,
        )

    def merge_nodes(
        self,
        old_node_ids: List[str],
        new_node_data: Dict[str, Any],
        new_node_id: str | None = None,
    ) -> str | None:
        """Merge multiple nodes into one, transferring all relationships."""
        return self._repository.merge_nodes(
            old_node_ids=old_node_ids,
            new_node_data=new_node_data,
            new_node_id=new_node_id,
            sketch_id=self._sketch_id,
        )

    def batch_create_nodes(self, nodes: List[GraphDict]) -> Dict[str, Any]:
        """Create multiple nodes in a single batch transaction.

        Track K2/K5 apply per node (name repair, variant-
        duplicate guard, maiden derivation) before the batch
        write; a refused node raises ValidationError and the
        batch does not proceed.
        """
        kept: List[GraphDict] = []
        skipped_deleted: List[str] = []
        for node_dict in nodes:
            self._normalize_person_names(node_dict)
            try:
                proceed = self._resolve_write_target(
                    node_dict, enricher_path=False
                )
            except Exception as exc:
                # Batch import of a previously deleted node:
                # skip it (deleted stays deleted) rather than
                # failing the whole batch or resurrecting it.
                logger.info(
                    "batch node %s skipped: %s",
                    node_dict.get("nodeLabel"), exc,
                )
                proceed = False
            if not proceed:
                skipped_deleted.append(
                    str(node_dict.get("nodeLabel") or "")
                )
                continue
            self._guard_variant_duplicate(node_dict, enricher_path=False)
            self._derive_maiden_variants_flat(node_dict)
            self._track_pending_person_write(node_dict)
            kept.append(node_dict)
        result = self._repository.batch_create_nodes(
            nodes=kept,
            sketch_id=self._sketch_id,
        )
        if skipped_deleted:
            result = dict(result)
            result["skipped_deleted"] = skipped_deleted
        return result

    def batch_create_edges_by_element_id(
        self, edges: List[GraphDict]
    ) -> Dict[str, Any]:
        """Create multiple edges using element IDs in a single batch transaction."""
        return self._repository.batch_create_edges_by_element_id(
            edges=edges,
            sketch_id=self._sketch_id,
        )

    def log_graph_message(self, message: str) -> None:
        """
        Log a graph operation message.

        Args:
            message: Message to log
        """
        if self._logger:
            self._logger.graph_append(self._sketch_id, {"message": message})

    def flush(self) -> None:
        """Flush any pending batch operations."""
        if self._enable_batching:
            self._repository.flush_batch()

    def query(self, cypher: str, parameters: Dict[str, Any] = None) -> list:
        """
        Execute a custom Cypher query.

        Args:
            cypher: Cypher query string
            parameters: Query parameters

        Returns:
            List of result records
        """
        return self._repository.query(cypher, parameters)

    def set_batch_size(self, size: int) -> None:
        """
        Set the batch size for operations.

        Args:
            size: Number of operations to batch
        """
        self._repository.set_batch_size(size)

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - auto-flush batch."""
        if exc_type is None:
            self.flush()


def create_graph_service(
    sketch_id: str,
    enable_batching: bool = True,
    type_resolver: Optional[TypeResolver] = None,
    db_session: Optional[Any] = None,
    session_factory: Optional[Any] = None,
) -> GraphService:
    """
    Factory function to create a GraphService instance with Neo4j repository.

    This is the recommended way to create a GraphService for production use.
    For testing, inject an InMemoryGraphRepository or mock directly into GraphService.

    Args:
        sketch_id: Investigation sketch ID
        enable_batching: Enable batch operations
        type_resolver: Optional callable to resolve custom types by name

    Returns:
        Configured GraphService instance
    """
    # Import Logger here to avoid circular imports
    from flowsint_core.core.logger import Logger

    # Neo4jGraphRepository uses Neo4jConnection.get_instance() singleton
    repository = Neo4jGraphRepository()

    return GraphService(
        sketch_id=sketch_id,
        repository=repository,
        logger=Logger,
        enable_batching=enable_batching,
        type_resolver=type_resolver,
        db_session=db_session,
        session_factory=session_factory,
    )
