"""
Enricher service for managing enricher operations.
"""

from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..repositories import (
    CustomTypeRepository,
    EnricherTemplateRepository,
    KeyRepository,
)
from .base import BaseService
from .key_providers import annotate_required_keys


class EnricherService(BaseService):
    """
    Service for enricher operations and listing.
    """

    def __init__(
        self,
        db: Session,
        custom_type_repo: CustomTypeRepository,
        enricher_template_repo: EnricherTemplateRepository,
        key_repo: Optional[KeyRepository] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._custom_type_repo = custom_type_repo
        self._enricher_template_repo = enricher_template_repo
        self._key_repo = key_repo or KeyRepository(db)

    def get_enrichers(
        self, category: Optional[str], user_id: UUID, enricher_registry
    ) -> List[Dict[str, Any]]:
        """List enrichers applicable to a node type category.

        Code types match enrichers declaring that input type. A
        custom type inherits its base type's enrichers (annotated
        ``inherited_via``); a custom type without a base gets only
        enrichers accepting any input.

        Args:
            category: Node type name (code or custom), or None
                for the full registry.
            user_id: User whose custom-type visibility applies.
            enricher_registry: Enricher registry to query.

        Returns:
            Applicable enricher metadata dicts.
        """
        if not category or category.lower() == "undefined":
            return enricher_registry.list(exclude=["n8n_connector"])

        custom_type = self._custom_type_repo.get_visible_published_by_name(
            category, user_id
        )

        if custom_type:
            base_type = getattr(custom_type, "base_type", None)
            if base_type:
                inherited = enricher_registry.list_by_input_type(
                    base_type, exclude=["n8n_connector"]
                )
                annotated: List[Dict[str, Any]] = []
                for enricher in inherited:
                    entry = dict(enricher)
                    entry["inherited_via"] = base_type
                    entry["custom_type"] = custom_type.name
                    annotated.append(entry)
                return annotated
            return [
                dict(enricher)
                for enricher in enricher_registry.list(
                    exclude=["n8n_connector"]
                )
                if str(
                    (enricher.get("inputs") or {}).get("type") or ""
                ).lower()
                == "any"
            ]

        return enricher_registry.list_by_input_type(category, exclude=["n8n_connector"])

    def get_all_enrichers(
        self, category: Optional[str], user_id: UUID, enricher_registry
    ) -> list:
        base_enrichers = self.get_enrichers(category, user_id, enricher_registry)
        template_enrichers = self._enricher_template_repo.get_by_owner(
            user_id, category
        )
        self._annotate_key_status(base_enrichers, user_id)
        return [*base_enrichers, *template_enrichers]

    def _annotate_key_status(
        self, enrichers: List[Dict[str, Any]], user_id: UUID
    ) -> None:
        """Attach ``required_keys`` with per-user configured status.

        Derived from each enricher's declared ``vaultSecret``
        params; status mirrors runtime resolution (vault first,
        environment fallback) so the launch dialog can warn
        before a run instead of failing inside it.

        Args:
            enrichers: Registry metadata dicts (mutated in place).
            user_id: User whose vault decides configured status.
        """
        try:
            vault_names = [
                key.name for key in self._key_repo.get_by_owner(user_id)
            ]
        except Exception:  # noqa: BLE001 - status is advisory
            vault_names = []
        for enricher in enrichers:
            if isinstance(enricher, dict):
                enricher["required_keys"] = annotate_required_keys(
                    enricher.get("params_schema"), vault_names
                )


def create_enricher_service(db: Session) -> EnricherService:
    return EnricherService(
        db=db,
        custom_type_repo=CustomTypeRepository(db),
        enricher_template_repo=EnricherTemplateRepository(db),
    )
