"""Post-write hooks for GraphService: observations, subject sync,
global-entity registration.

Extracted from GraphService (review P2.6 session slice) so the
session lifecycle is injectable: pass ``db_session`` to share the
caller's session (caller owns close), pass ``session_factory`` to
control creation, or neither for the legacy SessionLocal behavior.
Hooks are best-effort by contract: provenance recording must never
fail a graph write.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional


def _default_session_factory() -> Any:
    """Create a session from the app SessionLocal (lazy import)."""
    from flowsint_core.core.postgre_db import SessionLocal

    return SessionLocal()


class ObservationRecorder:
    """Records node-write observations after a graph write."""

    def __init__(
        self,
        db_session: Optional[Any] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        recorder: Optional[Callable[..., None]] = None,
    ) -> None:
        """Initialize the recorder.

        Args:
            db_session: Shared session (caller owns its lifecycle);
                when set, observations are written through it.
            session_factory: Factory for a short-lived session.
            recorder: Override callable (tests); defaults to
                observation_service.record_node_write_observations
                when no session is injected.
        """
        self._db_session = db_session
        self._session_factory = session_factory
        self._recorder = recorder

    def record(
        self, sketch_id: str, node_uuid: str, props: Dict[str, Any],
        source: str = "investigator",
    ) -> None:
        """Record observations for one node write; never raises.

        Args:
            sketch_id: Sketch containing the node.
            node_uuid: Durable node uuid.
            props: Normalized (bare-name) node properties.
            source: Observation source label.
        """
        try:
            if self._recorder is not None:
                self._recorder(
                    sketch_id, node_uuid, props, default_source=source
                )
                return
            if self._db_session is None and self._session_factory is None:
                from flowsint_core.core.services.observation_service import (
                    record_node_write_observations,
                )

                record_node_write_observations(
                    sketch_id, node_uuid, props, default_source=source
                )
                return
            from uuid import UUID

            from flowsint_core.core.services.observation_service import (
                create_observation_service,
            )

            session = self._db_session or self._session_factory()  # type: ignore[misc]
            try:
                create_observation_service(session).record_node_properties(
                    UUID(str(sketch_id)), node_uuid, props,
                    default_source=source,
                )
            finally:
                if self._db_session is None:
                    session.close()
        except Exception:
            pass


class SubjectSync:
    """Mirrors investigation_role props into primary_subjects."""

    def __init__(
        self,
        db_session: Optional[Any] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        """Initialize the sync hook.

        Args:
            db_session: Shared session (caller owns close; sync
                still commits its own unit of work).
            session_factory: Factory for a short-lived session;
                defaults to SessionLocal.
        """
        self._db_session = db_session
        self._session_factory = session_factory or _default_session_factory

    def sync(self, sketch_id: str, node_uuid: str, props: Dict[str, Any]) -> None:
        """Sync the primary-subject record for a role-carrying node.

        Args:
            sketch_id: Sketch containing the node.
            node_uuid: Durable node uuid.
            props: Normalized node properties incl. investigation_role.
        """
        from uuid import UUID as _UUID

        from flowsint_core.core.enums import InvestigationRole
        from flowsint_core.core.models import PrimarySubject
        from flowsint_core.core.repositories import (
            PrimarySubjectRepository,
            SketchRepository,
        )

        role_raw = str(props.get("investigation_role") or "").lower()
        try:
            role = InvestigationRole(role_raw)
        except ValueError:
            return
        allowed_raw = props.get("enrichment_allowed")
        allowed = allowed_raw is True or (
            isinstance(allowed_raw, str)
            and allowed_raw.strip().lower() in {"true", "1", "yes"}
        ) or allowed_raw == 1
        allowed = allowed and role in (
            InvestigationRole.PRIMARY_SUBJECT,
            InvestigationRole.FAMILY_MEMBER,
        )
        session = self._db_session or self._session_factory()
        try:
            sketch_uuid = _UUID(str(sketch_id))
            repo = PrimarySubjectRepository(session)
            record = repo.get_by_node(sketch_uuid, node_uuid)
            if record is None:
                sketch = SketchRepository(session).get_by_id(sketch_uuid)
                record = PrimarySubject(
                    investigation_id=sketch.investigation_id if sketch else None,
                    sketch_id=sketch_uuid,
                    node_uuid=node_uuid,
                    designated_via="graph_write",
                )
                repo.add(record)
            record.node_label = props.get("nodeLabel") or record.node_label
            record.role = role
            record.enrichment_allowed = allowed
            session.commit()
        finally:
            if self._db_session is None:
                session.close()


class GlobalEntityRegistrar:
    """Registers node identifiers in the global-entity registry.

    Cross-investigation "previously seen" leads only: registration
    never merges nodes or entities (merges stay review-first).
    Best-effort like the other hooks -- a registry failure must
    never fail a graph write. Kill switch:
    ``FLOWSINT_GLOBAL_ENTITY_HOOK=0``.
    """

    def __init__(
        self,
        db_session: Optional[Any] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        register: Optional[Callable[..., Any]] = None,
    ) -> None:
        """Initialize the registrar.

        Args:
            db_session: Shared session (caller owns close; the
                registrar commits its own unit of work).
            session_factory: Factory for a short-lived session;
                defaults to SessionLocal.
            register: Override callable (tests) receiving
                ``(node_dict, sketch_id, investigation_id)``.
        """
        self._db_session = db_session
        self._session_factory = session_factory or _default_session_factory
        self._register = register

    @staticmethod
    def node_dict(node_uuid: str, props: Dict[str, Any]) -> Dict[str, Any]:
        """Build the normalized node dict register_node expects.

        Args:
            node_uuid: Durable node uuid.
            props: Normalized (bare-name) node properties.

        Returns:
            ``{uuid, label, type, props}`` dict.
        """
        label = (
            props.get("nodeLabel") or props.get("full_name")
            or props.get("label") or ""
        )
        node_type = props.get("nodeType") or props.get("type") or ""
        return {
            "uuid": node_uuid,
            "label": str(label),
            "type": str(node_type),
            "props": props,
        }

    def register_node_write(
        self, sketch_id: str, node_uuid: str, props: Dict[str, Any]
    ) -> None:
        """Register one written node's identifiers; never raises.

        Skips soft-deleted and merged-away nodes so the registry
        tracks live occurrences only.

        Args:
            sketch_id: Sketch containing the node.
            node_uuid: Durable node uuid.
            props: Normalized node properties.
        """
        import os

        if os.environ.get("FLOWSINT_GLOBAL_ENTITY_HOOK", "1") == "0":
            return
        if props.get("deleted_at") or props.get("merged_into"):
            return
        if str(props.get("status") or "").lower() == "merged":
            return
        node = self.node_dict(node_uuid, props)
        try:
            if self._register is not None:
                self._register(node, sketch_id, None)
                return
            from uuid import UUID

            from flowsint_core.core.models import Sketch
            from flowsint_core.core.services.global_entities import (
                GlobalEntityService,
            )

            sketch_uuid = UUID(str(sketch_id))
            session = self._db_session or self._session_factory()
            try:
                sketch = (
                    session.query(Sketch)
                    .filter(Sketch.id == sketch_uuid)
                    .first()
                )
                if sketch is None:
                    return
                GlobalEntityService(session).register_node(
                    node, sketch_uuid,
                    investigation_id=sketch.investigation_id,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                if self._db_session is None:
                    session.close()
        except Exception:
            pass


def normalize_repository_props(props: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten repository row props to bare property names.

    Repository rows carry ``nodeProperties.<name>`` keys; the nested
    entity keys are authoritative, so they overlay top-level
    duplicates. ``nodeMetadata.*`` keys are dropped.

    Args:
        props: Raw repository property dict.

    Returns:
        Normalized property dict.
    """
    normalized: Dict[str, Any] = {}
    for key, value in props.items():
        if key.startswith("nodeMetadata."):
            continue
        if not key.startswith("nodeProperties."):
            normalized[key] = value
    for key, value in props.items():
        if key.startswith("nodeProperties."):
            normalized[key[len("nodeProperties."):]] = value
    return normalized
