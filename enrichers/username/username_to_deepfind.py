"""Flowsint enricher: DeepFind.Me username search (T86).

Input: a Username node. Output: one SocialAccount per platform
where DeepFind reports "Profile Found" (with its category), each
flagged as a presence-only candidate — DeepFind confirms a handle
exists on a platform, not that it belongs to the subject — plus a
Document summarizing the sweep.

Calls the Kali-local OSINT host API (/trigger-deepfind), which
drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, SocialAccount, Username

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-deepfind"
SOURCE = "deepfind"


@flowsint_enricher
class UsernameToDeepFindEnricher(Enricher):
    """[DeepFind] Categorized profile-presence sweep for a username."""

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
        return []

    @classmethod
    def name(cls) -> str:
        return "username_to_deepfind"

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
        """Run DeepFind for each username."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for username in data:
            value = (username.value or "").strip()
            if not value:
                continue
            status, result = host_api_post(
                API_PATH, {"username": value}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[DeepFind] failed for {value}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[DeepFind] {value}: {result['error']}"},
                )
                continue
            accounts: List[SocialAccount] = []
            for hit in result.get("found") or []:
                url = str(hit.get("url") or "")
                if not url:
                    continue
                acct = SocialAccount(
                    username=value,
                    platform=str(hit.get("platform") or url),
                    profile_url=url,
                )
                for key, val in (
                    ("category", hit.get("category")),
                    ("candidate", True),
                    ("needs_review", True),
                ):
                    if val:
                        try:
                            setattr(acct, key, val)
                        except Exception:
                            pass
                accounts.append(acct)
            Logger.info(
                self.sketch_id,
                {"message": f"[DeepFind] {value}: {len(accounts)} profile(s) found"},
            )
            self._extracted_data.append({
                "username": username, "accounts": accounts, "result": result,
            })
            enriched.extend(accounts)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create candidate SocialAccounts + the sweep Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            username = extraction["username"]
            self.create_node(stamp(username, source=SOURCE))
            props = provenance(SOURCE)
            props["information_classification"] = CLASS_INFERRED
            props["needs_review"] = True
            props["candidate_basis"] = "DeepFind presence check (unverified)"
            for acct in extraction["accounts"]:
                key = f"account:{acct.profile_url or ''}"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(acct, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(
                    f"username:{username.value}", key, "HAS_ACCOUNT"
                ):
                    self.create_relationship(
                        username, acct, "HAS_ACCOUNT", properties=props
                    )
            doc = Document(
                title=f"DeepFind sweep: {username.value}",
                description=json.dumps({
                    "found": extraction["result"].get("found"),
                    "note": "Presence-only: handle exists on platform; ownership unverified.",
                }, indent=1, default=str)[:8000],
                doc_type="Username Sweep",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="deepfind",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                username, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
