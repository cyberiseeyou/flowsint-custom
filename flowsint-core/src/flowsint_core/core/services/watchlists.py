"""Watchlists: identifier monitors with snapshot diffing.

A watchlist is a set of normalized identifiers of one kind. Each
check snapshots where those identifiers currently occur (via the
global-entity registry) and diffs against the previous snapshot;
new occurrences are the alert. The Celery beat entry ships
DISABLED — enabling is an explicit investigator/config decision,
and per-watchlist ``enabled`` defaults False as a second gate.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional, Sequence
from uuid import UUID

from .global_entities import normalize_identifier

# Beat schedule entry. Disabled unless FLOWSINT_WATCHLISTS_ENABLED=1
# is set in the worker environment; merge into celery beat_schedule
# via watchlist_beat_schedule() so the default stays off.
WATCHLIST_TASK_NAME = "flowsint_core.tasks.watchlist.check_watchlists"


def watchlists_enabled() -> bool:
    """Return True only when explicitly enabled via environment.

    Returns:
        Whether the watchlist beat task may run.
    """
    return os.environ.get("FLOWSINT_WATCHLISTS_ENABLED", "").strip() in (
        "1", "true", "yes",
    )


def watchlist_beat_schedule(interval_seconds: int = 3600) -> Dict[str, Any]:
    """Build the Celery beat schedule entry for watchlist checks.

    Args:
        interval_seconds: Beat interval when enabled.

    Returns:
        Schedule dict; empty when disabled (the default), so merging
        it into ``beat_schedule`` is always safe.
    """
    if not watchlists_enabled():
        return {}
    return {
        "watchlist-checks": {
            "task": WATCHLIST_TASK_NAME,
            "schedule": float(interval_seconds),
        }
    }


def normalize_watchlist_identifiers(
    kind: str, values: Sequence[str]
) -> List[str]:
    """Normalize and dedupe watchlist identifier values.

    Args:
        kind: Identifier kind.
        values: Raw values.

    Returns:
        Sorted unique normalized identifiers (empties dropped).
    """
    return sorted({
        normalized
        for normalized in (normalize_identifier(kind, v) for v in values or [])
        if normalized
    })


def diff_snapshots(
    previous: Optional[Mapping[str, Sequence[str]]],
    current: Mapping[str, Sequence[str]],
) -> Dict[str, Any]:
    """Diff two occurrence snapshots (identifier -> occurrence refs).

    Args:
        previous: Prior snapshot, or None for the first check
            (everything counts as new but is flagged ``first_check``
            so callers can suppress alert noise).
        current: Current snapshot.

    Returns:
        ``{first_check, new_identifiers, removed_identifiers,
        new_occurrences: {identifier: [refs]}, changed}``.
    """
    prev = {k: set(v or []) for k, v in (previous or {}).items()}
    curr = {k: set(v or []) for k, v in (current or {}).items()}
    new_occurrences = {
        ident: sorted(refs - prev.get(ident, set()))
        for ident, refs in curr.items()
        if refs - prev.get(ident, set())
    }
    return {
        "first_check": previous is None,
        "new_identifiers": sorted(set(curr) - set(prev)),
        "removed_identifiers": sorted(set(prev) - set(curr)),
        "new_occurrences": new_occurrences,
        "changed": bool(new_occurrences or set(prev) != set(curr)),
    }


class WatchlistService:
    """CRUD + check operations over Watchlist rows."""

    def __init__(self, db: Any) -> None:
        """Initialize with a SQLAlchemy session.

        Args:
            db: SQLAlchemy session.
        """
        self._db = db

    def create(
        self,
        owner_id: UUID,
        name: str,
        kind: str,
        identifiers: Sequence[str],
        investigation_id: Optional[UUID] = None,
        enabled: bool = False,
    ) -> Any:
        """Create a watchlist (disabled unless explicitly enabled).

        Args:
            owner_id: Owning user.
            name: Display name.
            kind: Identifier kind.
            identifiers: Raw identifier values (normalized here).
            investigation_id: Optional scoping investigation.
            enabled: Start enabled; default False.

        Returns:
            The created Watchlist row (committed).
        """
        from ..models import Watchlist

        row = Watchlist(
            owner_id=owner_id,
            investigation_id=investigation_id,
            name=name,
            identifier_kind=(kind or "name").strip().lower(),
            identifiers=normalize_watchlist_identifiers(kind, identifiers),
            enabled=bool(enabled),
        )
        self._db.add(row)
        self._db.commit()
        self._db.refresh(row)
        return row

    def list_for_owner(self, owner_id: UUID) -> List[Any]:
        """List a user's watchlists.

        Args:
            owner_id: Owning user.

        Returns:
            Watchlist rows, newest first.
        """
        from ..models import Watchlist

        return (
            self._db.query(Watchlist)
            .filter_by(owner_id=owner_id)
            .order_by(Watchlist.created_at.desc())
            .all()
        )

    def snapshot(self, watchlist: Any) -> Dict[str, List[str]]:
        """Snapshot current occurrences of a watchlist's identifiers.

        Occurrence refs are ``sketch_id:node_uuid`` strings from the
        global-entity registry.

        Args:
            watchlist: Watchlist row.

        Returns:
            Mapping normalized identifier -> sorted occurrence refs
            (only identifiers with at least one occurrence).
        """
        from ..models import GlobalEntity, InvestigationEntity

        out: Dict[str, List[str]] = {}
        for normalized in watchlist.identifiers or []:
            entity = (
                self._db.query(GlobalEntity)
                .filter_by(
                    identifier_kind=watchlist.identifier_kind,
                    normalized_identifier=normalized,
                )
                .first()
            )
            if entity is None:
                continue
            refs = sorted(
                f"{row.sketch_id}:{row.node_uuid or ''}"
                for row in self._db.query(InvestigationEntity)
                .filter_by(global_entity_id=entity.id).all()
            )
            if refs:
                out[normalized] = refs
        return out

    def check(self, watchlist: Any, commit: bool = True) -> Dict[str, Any]:
        """Run one check: snapshot, diff, persist as the new baseline.

        Args:
            watchlist: Watchlist row.
            commit: Persist snapshot/last_checked_at when True.

        Returns:
            Diff dict from :func:`diff_snapshots` plus watchlist id.
        """
        from datetime import datetime, timezone

        current = self.snapshot(watchlist)
        diff = diff_snapshots(watchlist.last_snapshot, current)
        watchlist.last_snapshot = current
        watchlist.last_checked_at = datetime.now(timezone.utc)
        if commit:
            self._db.commit()
        return {"watchlist_id": str(watchlist.id), **diff}
