"""RBAC groundwork: role ranking and require-role helpers.

Single source for role ordering (viewer < editor < admin < owner).
Works against both the existing ``InvestigationUserRole`` rows
(list of Role) and the new ``InvestigationMember`` rows (single
role string): the effective role is the max of both, so groundwork
can be adopted without a flag day. Deny by default.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence
from uuid import UUID

ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3, "owner": 4}
# Minimum role per action, mirroring BaseService._can_user.
ACTION_MIN_ROLE = {
    "read": "viewer",
    "create": "editor",
    "update": "editor",
    "manage": "admin",
    "delete": "owner",
}


class RoleDeniedError(PermissionError):
    """Raised when a user lacks the required investigation role."""


def normalize_role(role: Any) -> Optional[str]:
    """Normalize a role value (enum or string) to its lowercase name.

    Args:
        role: Role enum, string, or None.

    Returns:
        Canonical role name, or None when unknown/empty.
    """
    value = getattr(role, "value", role)
    name = str(value or "").strip().lower()
    return name if name in ROLE_RANK else None


def effective_role(roles: Iterable[Any]) -> Optional[str]:
    """Return the highest-ranked role from an iterable of role values.

    Args:
        roles: Role enums/strings (unknown values ignored).

    Returns:
        Highest role name, or None when none are recognized.
    """
    known = [r for r in (normalize_role(r) for r in roles or []) if r]
    return max(known, key=lambda r: ROLE_RANK[r]) if known else None


def role_allows(role: Any, action: str) -> bool:
    """Check whether a role permits an action.

    Args:
        role: Role enum/string or iterable of them.
        action: One of read/create/update/manage/delete.

    Returns:
        True only when the effective role meets the action minimum.
        Unknown actions and unknown roles deny (fail closed).
    """
    minimum = ACTION_MIN_ROLE.get(str(action or "").strip().lower())
    if minimum is None:
        return False
    if isinstance(role, (list, tuple, set)):
        role = effective_role(role)
    else:
        role = normalize_role(role)
    return role is not None and ROLE_RANK[role] >= ROLE_RANK[minimum]


def require_role(role: Any, action: str) -> str:
    """Require a role to permit an action, raising when it does not.

    Args:
        role: Role enum/string or iterable of them.
        action: Action being attempted.

    Returns:
        The effective role name.

    Raises:
        RoleDeniedError: When the role is missing or insufficient.
    """
    effective = (
        effective_role(role)
        if isinstance(role, (list, tuple, set))
        else normalize_role(role)
    )
    if not role_allows(effective, action):
        raise RoleDeniedError(
            f"role {effective or 'none'} may not perform '{action}'"
        )
    return effective  # type: ignore[return-value]


def user_investigation_role(db: Any, user_id: UUID, investigation_id: UUID) -> Optional[str]:
    """Resolve a user's effective role on an investigation from the DB.

    Checks InvestigationMember first, then the legacy
    InvestigationUserRole list; returns the higher of the two.
    Investigation owners (``investigations.owner_id``) are owners.

    Args:
        db: SQLAlchemy session.
        user_id: User profile id.
        investigation_id: Investigation id.

    Returns:
        Effective role name or None (no access).
    """
    from ..models import Investigation, InvestigationMember, InvestigationUserRole

    roles: list[Any] = []
    investigation = db.query(Investigation).filter_by(id=investigation_id).first()
    if investigation is not None and investigation.owner_id == user_id:
        roles.append("owner")
    member = (
        db.query(InvestigationMember)
        .filter_by(user_id=user_id, investigation_id=investigation_id)
        .first()
    )
    if member is not None:
        roles.append(member.role)
    legacy = (
        db.query(InvestigationUserRole)
        .filter_by(user_id=user_id, investigation_id=investigation_id)
        .first()
    )
    if legacy is not None:
        roles.extend(legacy.roles or [])
    return effective_role(roles)


def require_investigation_role(
    db: Any, user_id: UUID, investigation_id: UUID, action: str = "read"
) -> str:
    """DB-backed require-role check for API routes/services.

    Args:
        db: SQLAlchemy session.
        user_id: User profile id.
        investigation_id: Investigation id.
        action: Action being attempted.

    Returns:
        Effective role name.

    Raises:
        RoleDeniedError: When access is denied.
    """
    return require_role(
        user_investigation_role(db, user_id, investigation_id), action
    )
