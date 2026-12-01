"""Central policy checks shared by custom Flowsint enrichers.

Enrichment is fail-closed. Only an entity explicitly designated as a
primary_subject with enrichment_allowed=True can be enriched. Related people,
candidates, witnesses and legacy unclassified nodes require investigator
promotion before any source lookup.
"""
from __future__ import annotations

from typing import Any

_RESTRICTED_ROLES = {
    "related_person",
    "candidate_subject",
    "associate",
    "witness",
    "organization_contact",
    "family_member",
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


def is_enrichment_allowed(entity: Any) -> bool:
    """True only for an explicitly authorized primary subject."""
    if isinstance(entity, dict):
        role = entity.get("investigation_role")
        allowed = entity.get("enrichment_allowed")
    else:
        role = getattr(entity, "investigation_role", None)
        allowed = getattr(entity, "enrichment_allowed", None)
    normalized_role = str(role or "").strip().lower()
    return (
        _truthy(allowed)
        and normalized_role == "primary_subject"
        and normalized_role not in _RESTRICTED_ROLES
    )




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


def is_enrichment_allowed(entity: Any) -> bool:
    """True only for an explicitly authorized primary subject."""
    if isinstance(entity, dict):
        role = entity.get("investigation_role")
        allowed = entity.get("enrichment_allowed")
    else:
        role = getattr(entity, "investigation_role", None)
        allowed = getattr(entity, "enrichment_allowed", None)
    normalized_role = str(role or "").strip().lower()
    return (
        _truthy(allowed)
        and normalized_role == "primary_subject"
        and normalized_role not in _RESTRICTED_ROLES
    )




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


def is_enrichment_allowed(entity: Any) -> bool:
    """True only for an explicitly authorized primary subject."""
    if isinstance(entity, dict):
        role = entity.get("investigation_role")
        allowed = entity.get("enrichment_allowed")
    else:
        role = getattr(entity, "investigation_role", None)
        allowed = getattr(entity, "enrichment_allowed", None)
    normalized_role = str(role or "").strip().lower()
    return (
        _truthy(allowed)
        and normalized_role == "primary_subject"
        and normalized_role not in _RESTRICTED_ROLES
    )


def assert_enrichment_allowed(entity: Any) -> None:
    """Raise ValueError when an entity is not authorized for enrichment."""
    if isinstance(entity, dict):
        role = entity.get("investigation_role")
        allowed = entity.get("enrichment_allowed")
        label = entity.get("full_name") or entity.get("name") or "entity"
    else:
        role = getattr(entity, "investigation_role", None)
        allowed = getattr(entity, "enrichment_allowed", None)
        label = getattr(entity, "full_name", None) or "entity"

    normalized_role = str(role or "").strip().lower()
    if not is_enrichment_allowed(entity):
        raise ValueError(
            f"Enrichment is disabled for {label!r} "
            f"(investigation_role={normalized_role or 'unspecified'}, "
            f"enrichment_allowed={allowed!r}). "
            "An investigator must explicitly designate it as a primary_subject "
            "and set enrichment_allowed=true first."
        )
