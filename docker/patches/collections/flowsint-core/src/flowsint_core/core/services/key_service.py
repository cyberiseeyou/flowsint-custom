"""
API key management service with Vault integration.
"""

import os
from typing import Any, Dict, Iterable, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..models import Key
from ..repositories import KeyRepository
from .base import BaseService
from .exceptions import DatabaseError, NotFoundError
from .key_providers import build_provider_catalog, key_status, validate_key


class keyService(BaseService):
    """
    Service for API key management with encryption via Vault.
    """

    def __init__(self, db: Session, key_repo: KeyRepository, vault_service, **kwargs):
        super().__init__(db, **kwargs)
        self._key_repo = key_repo
        self._vault_service = vault_service

    def get_keys_for_user(self, user_id: UUID) -> List[Key]:
        return self._key_repo.get_by_owner(user_id)

    def get_key_by_owner_and_name(self, user_id: UUID, name: str) -> Key | None:
        return self._key_repo.get_by_name_and_owner(user_id, name)

    def get_key_by_id(self, key_id: UUID, user_id: UUID) -> Key:
        key = self._key_repo.get_by_id_and_owner(key_id, user_id)
        if not key:
            raise NotFoundError("Key not found")
        return key

    def create_key(self, name: str, key_value: str, user_id: UUID) -> Key:
        try:
            key = self._vault_service.set_secret(
                user_id, vault_ref=name, plain_key=key_value
            )
            if not key:
                raise DatabaseError("An error occurred creating the key")
            return key
        except Exception as e:
            raise DatabaseError(f"An error occurred creating the key: {e}")

    def delete_key(self, key_id: UUID, user_id: UUID) -> None:
        key = self.get_key_by_id(key_id, user_id)
        self._key_repo.delete(key)
        self._commit()

    def get_decrypted_key(self, name_or_id: str, user_id: UUID) -> Optional[str]:
        return self._vault_service.get_secret(user_id, name_or_id)

    def chat_key_exist(self, user_id: UUID) -> bool:
        if self._key_repo.chat_key_exist(user_id):
            return True
        # The chat provider resolves its key from the vault first, then
        # from the environment (see llm factory). A key supplied via env
        # for the configured provider (e.g. OPENAI_API_KEY for a local
        # OpenAI-compatible model) counts as an available chat key, so the
        # UI does not demand a vault entry that is not needed.
        provider = os.environ.get("LLM_PROVIDER", "mistral")
        env_var = {
            "mistral": "MISTRAL_API_KEY",
            "openai": "OPENAI_API_KEY",
        }.get(provider)
        return bool(env_var and os.environ.get(env_var))

    def vault_key_names(self, user_id: UUID) -> List[str]:
        """Names of keys in the user's vault (never values).

        Args:
            user_id: Vault owner.

        Returns:
            Key names present in the vault.
        """
        return [key.name for key in self._key_repo.get_by_owner(user_id)]

    def get_provider_catalog(
        self, user_id: UUID, enricher_metadata: Iterable[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Provider catalog with per-user configured status.

        Derived from the enrichers' declared ``vaultSecret``
        params; status mirrors runtime resolution (vault first,
        environment fallback).

        Args:
            user_id: Vault owner.
            enricher_metadata: Enricher metadata dicts with
                ``name`` and ``params_schema``.

        Returns:
            Catalog entries (see ``key_providers``).
        """
        return build_provider_catalog(
            enricher_metadata, self.vault_key_names(user_id)
        )

    def test_key(self, user_id: UUID, key_name: str) -> Dict[str, Any]:
        """Test a configured key against its provider.

        Resolves the value vault-first, then environment — the
        same order enrichers use — and runs the provider's cheap
        validation probe when one exists. The value is never
        logged or returned.

        Args:
            user_id: Vault owner.
            key_name: Key name to test.

        Returns:
            ``{key_name, configured, source, supported, valid,
            detail}``; ``valid`` is None when the probe is
            inconclusive or unsupported.
        """
        in_vault = (
            self._key_repo.get_by_name_and_owner(user_id, key_name) is not None
        )
        configured, source = key_status(key_name, in_vault)
        if not configured:
            return {
                "key_name": key_name,
                "configured": False,
                "source": source,
                "supported": False,
                "valid": None,
                "detail": (
                    f"No '{key_name}' key is configured in the "
                    "vault or environment."
                ),
            }
        value = self.get_decrypted_key(key_name, user_id) or os.environ.get(
            key_name
        )
        result = validate_key(key_name, value or "")
        return {
            "key_name": key_name,
            "configured": True,
            "source": source,
            **result,
        }


def create_key_service(db: Session) -> keyService:
    from .vault_service import VaultService

    return keyService(
        db=db,
        key_repo=KeyRepository(db),
        vault_service=VaultService(db=db),
    )
