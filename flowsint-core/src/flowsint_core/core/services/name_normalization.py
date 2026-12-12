"""Re-export shim: the canonical name parser lives in
flowsint_types.name_normalization (shared by types, core,
enrichers, and the host scrapers' synced copy). Existing
imports of this module keep working unchanged.
"""
from flowsint_types.name_normalization import (  # noqa: F401
    normalize_person_name_fields,
    parse_person_name,
    repair_node_name_props,
    split_surname_field,
    surname_of,
)

__all__ = [
    "normalize_person_name_fields",
    "parse_person_name",
    "repair_node_name_props",
    "split_surname_field",
    "surname_of",
]
