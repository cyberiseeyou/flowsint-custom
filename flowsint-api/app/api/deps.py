"""FastAPI dependencies: authentication and sketch access control."""
from typing import Optional, Sequence
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session
from flowsint_core.core.auth import ALGORITHM, AUTH_SECRET
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.models import (
    InvestigationUserRole,
    Profile,
    Sketch,
    SketchesProfiles,
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")
oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl="token", auto_error=False
)

# Role -> permitted actions, mirroring BaseService._can_user in
# flowsint-core so API dependencies and services agree.
_ROLE_ACTIONS = {
    "owner": {"read", "create", "update", "manage", "delete"},
    "admin": {"read", "create", "update", "manage"},
    "editor": {"read", "create", "update"},
    "viewer": {"read"},
}


def get_current_user(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> Profile:
    """Resolve the bearer token to a Profile or raise 401.

    Args:
        token: OAuth2 bearer token from the Authorization header.
        db: Database session.

    Returns:
        The authenticated profile.

    Raises:
        HTTPException: 401 when the token is invalid or unknown.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, AUTH_SECRET, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    user = db.query(Profile).filter(Profile.email == email).first()
    if user is None:
        raise credentials_exception
    return user


def get_current_user_optional(
    token: Optional[str] = Depends(oauth2_scheme_optional),
    db: Session = Depends(get_db),
) -> Optional[Profile]:
    """Authenticated user when a valid token is present, else None.

    For capability-URL routes (signed media links) where the
    signature is the primary credential and a session is an
    accepted alternative. Never raises.
    """
    if not token:
        return None
    try:
        payload = jwt.decode(token, AUTH_SECRET, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            return None
    except JWTError:
        return None
    return db.query(Profile).filter(Profile.email == email).first()


def _role_allows(role: object, actions: Sequence[str]) -> bool:
    """Whether one stored role value permits any requested action.

    Args:
        role: Role enum member or plain string from the database.
        actions: Requested actions, e.g. ["read"].

    Returns:
        True only for a known role permitting a requested action;
        unknown roles fail closed.
    """
    name = str(getattr(role, "value", role)).strip().lower()
    allowed = _ROLE_ACTIONS.get(name, set())
    return any(action in allowed for action in actions)


def has_sketch_access(
    db: Session,
    user_id: UUID,
    sketch_id: UUID,
    actions: Sequence[str] = ("read",),
) -> bool:
    """Whether a user may act on a sketch.

    Access comes from sketch ownership, a direct SketchesProfiles
    grant, or an InvestigationUserRole on the sketch's
    investigation -- the same investigation-role mechanism the
    sketch services enforce. Anything else fails closed.

    Args:
        db: Database session.
        user_id: Profile id of the caller.
        sketch_id: Sketch being accessed.
        actions: Actions the caller needs, e.g. ("read",).

    Returns:
        True when access is granted, False otherwise (including a
        nonexistent sketch).
    """
    sketch = db.query(Sketch).filter(Sketch.id == sketch_id).first()
    if sketch is None:
        return False
    if sketch.owner_id is not None and sketch.owner_id == user_id:
        return True
    grant = (
        db.query(SketchesProfiles)
        .filter(
            SketchesProfiles.profile_id == user_id,
            SketchesProfiles.sketch_id == sketch_id,
        )
        .first()
    )
    if grant is not None and _role_allows(grant.role, actions):
        return True
    if sketch.investigation_id is None:
        return False
    role_entry = (
        db.query(InvestigationUserRole)
        .filter(
            InvestigationUserRole.user_id == user_id,
            InvestigationUserRole.investigation_id
            == sketch.investigation_id,
        )
        .first()
    )
    if role_entry is None:
        return False
    return any(
        _role_allows(role, actions) for role in (role_entry.roles or [])
    )


def enforce_sketch_access(
    db: Session,
    user_id: UUID,
    sketch_id: UUID,
    actions: Sequence[str] = ("read",),
) -> Sketch:
    """Enforce sketch access for payload-carried sketch ids.

    Route handlers whose sketch id arrives in the request body
    (enricher/flow launch, analysis generation, chat stream)
    cannot use the path-parameter dependency; they call this
    before touching graph data. Same verdict as
    ``require_sketch_access``: 404 missing sketch, 403 no access.

    Args:
        db: Database session.
        user_id: Profile id of the caller.
        sketch_id: Sketch being accessed.
        actions: Actions the caller needs, e.g. ("update",).

    Returns:
        The Sketch when access is granted.
    """
    sketch = db.query(Sketch).filter(Sketch.id == sketch_id).first()
    if sketch is None:
        raise HTTPException(status_code=404, detail="Sketch not found")
    if not has_sketch_access(db, user_id, sketch_id, actions):
        raise HTTPException(status_code=403, detail="Forbidden")
    return sketch


def require_sketch_access(actions: Sequence[str] = ("read",)):
    """Build a dependency requiring authenticated sketch access.

    Usage: ``sketch: Sketch = Depends(require_sketch_access())`` on
    a route with a ``sketch_id`` path parameter.

    Args:
        actions: Actions the caller must be permitted.

    Returns:
        A FastAPI dependency returning the Sketch, raising 404 for
        a missing sketch and 403 when the caller lacks access.
    """

    def dependency(
        sketch_id: UUID,
        current_user: Profile = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> Sketch:
        """Resolve the sketch and enforce the caller's access."""
        return enforce_sketch_access(
            db, current_user.id, sketch_id, actions
        )

    return dependency


def get_optional_sketch_access(
    sketch_id: UUID,
    current_user: Optional[Profile] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> bool:
    """Sketch-access verdict for capability-URL routes.

    Signed media URLs authorize without a session, so this never
    raises: it reports whether the (optional) session user has
    sketch read access and lets the route combine that with the
    signature check.

    Args:
        sketch_id: Sketch id from the route path.
        current_user: Session user when a valid token was sent.
        db: Database session.

    Returns:
        True only when a session user with sketch access is present.
    """
    if current_user is None:
        return False
    return has_sketch_access(db, current_user.id, sketch_id, ("read",))
