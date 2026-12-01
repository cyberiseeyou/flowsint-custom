"""Central policy checks shared by custom Flowsint enrichers.

Enrichment is fail-closed with two authorized roles (Mat, 2026-12-01):

- ``primary_subject`` — the POI under investigation.
- ``family_member`` — relatives of a subject. Relatives are
  unrestricted: they may be enriched like a primary subject.

Every other role (associates, related people who are not family,
candidates, witnesses, organization contacts, co-owners, reverse
lookup discoveries, and legacy unclassified nodes) stays restricted:
graph evidence only, until an investigator explicitly designates the
node as a primary subject or family member.
"""
from __future__ import annotations

from typing import Any

#: Roles that may be enriched when enrichment_allowed is truthy.
ALLOWED_ROLES = {"primary_subject", "family_member"}

#: Roles that are always restricted, even if a stray
#: enrichment_allowed=true is present on the node.
RESTRICTED_ROLES = {
    "related_person",
    "candidate_subject",
    "associate",
    "witness",
    "organization_contact",
    "secondary_subject",
}


def _truthy(value: Any) -> bool:
    """Normalize enrichment_allowed across Neo4j/UI round trips.

    Accepts bool True, the strings "true"/"1"/"yes" (any case), and
    int 1. Everything else (False, "false", None, missing) is False.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return value == 1 and not isinstance(value, bool)


def _role_and_allowed(entity: Any) -> tuple[str, Any]:
    """Extract (normalized role, raw enrichment_allowed) from an entity."""
    if isinstance(entity, dict):
        role = entity.get("investigation_role")
        allowed = entity.get("enrichment_allowed")
    else:
        role = getattr(entity, "investigation_role", None)
        allowed = getattr(entity, "enrichment_allowed", None)
    return str(role or "").strip().lower(), allowed


def is_enrichment_allowed(entity: Any) -> bool:
    """True for authorized primary subjects and family members."""
    role, allowed = _role_and_allowed(entity)
    return _truthy(allowed) and role in ALLOWED_ROLES and role not in RESTRICTED_ROLES


def assert_enrichment_allowed(entity: Any) -> None:
    """Raise ValueError when an entity is not authorized for enrichment."""
    if isinstance(entity, dict):
        label = entity.get("full_name") or entity.get("name") or "entity"
    else:
        label = getattr(entity, "full_name", None) or "entity"
    role, allowed = _role_and_allowed(entity)
    if not is_enrichment_allowed(entity):
        raise ValueError(
            f"Enrichment is disabled for {label!r} "
            f"(investigation_role={role or 'unspecified'}, "
            f"enrichment_allowed={allowed!r}). "
            "An investigator must designate it as a primary_subject "
            "or family_member with enrichment_allowed=true first. "
            "Associates stay restricted."
        )
