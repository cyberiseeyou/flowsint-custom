"""Flowsint enricher: WhatsMyName username search (T01).

Input: a Username node. Output: one SocialAccount node per site
where the handle exists, verified with WhatsMyName's
existence/missing string checks (~690 sites) — complementary to
Sherlock/Maigret because it confirms profile-page markers rather
than status codes alone.

Calls the Kali-local OSINT host API (/trigger-whatsmyname).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import SocialAccount, Username

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-whatsmyname"
SOURCE = "whatsmyname"


@flowsint_enricher
class UsernameToWhatsMyNameEnricher(Enricher):
    """[WhatsMyName] Find accounts for a username across ~690 sites."""

    InputType = Username
    OutputType = SocialAccount

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault=None,
        params: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "name": "max_sites",
                "type": "number",
                "description": "Cap on sites checked (0 = all ~690)",
                "required": False,
                "default": 0,
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "username_to_whatsmyname"

    @classmethod
    def category(cls) -> str:
        return "Username"

    @classmethod
    def key(cls) -> str:
        return "value"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep username inputs with a value."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Username) and item.value:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("value"):
                cleaned.append(Username(**item))
            elif isinstance(item, str) and item.strip():
                cleaned.append(Username(value=item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search each username through the host API."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        max_sites = 0
        if self.params:
            try:
                max_sites = int(self.params.get("max_sites") or 0)
            except (TypeError, ValueError):
                max_sites = 0
        for username in data:
            value = (username.value or "").strip()
            if not value:
                continue
            status, result = host_api_post(
                API_PATH, {"username": value, "max_sites": max_sites}, timeout=600
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[WhatsMyName] failed for {value}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[WhatsMyName] {value}: {result['error']}"},
                )
                continue
            accounts: List[SocialAccount] = []
            for hit in result.get("found") or []:
                url = str(hit.get("url") or "")
                if not url:
                    continue
                acct = SocialAccount(
                    username=value,
                    platform=str(hit.get("site") or url),
                    profile_url=url,
                )
                if hit.get("category"):
                    try:
                        acct.category = hit["category"]
                    except Exception:
                        pass
                accounts.append(acct)
            Logger.info(
                self.sketch_id,
                {"message": f"[WhatsMyName] {value}: {len(accounts)} account(s) in {result.get('checked')} checks"},
            )
            if accounts:
                self._extracted_data.append(
                    {"username": username, "accounts": accounts}
                )
                enriched.extend(accounts)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create SocialAccount nodes linked to the Username."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            username = extraction["username"]
            self.create_node(stamp(username, source=SOURCE))
            for acct in extraction["accounts"]:
                key = f"account:{acct.id or acct.profile_url or ''}"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(acct, source=SOURCE))
                if tracker.should_create_relationship(
                    f"username:{username.value}", key, "HAS_ACCOUNT"
                ):
                    self.create_relationship(
                        username, acct, "HAS_ACCOUNT", properties=provenance(SOURCE)
                    )
        return results
