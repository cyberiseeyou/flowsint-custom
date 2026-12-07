"""Flowsint enricher: Bluesky/ATProto public profile (T102).

Input: a Username node (Bluesky handle, with or without the
.bsky.social suffix). Output: a SocialAccount with DID, display
name, bio, counts, account creation date, and avatar URL, plus a
Document with recent posts — all from the ATProto public API
(no auth). When the exact handle does not resolve, actor-search
candidates are recorded in the Document as candidates only; no
account is created from a search guess.

Calls the Kali-local OSINT host API (/trigger-bluesky).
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
    RelationshipTracker,
    attach_record_url,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-bluesky"
SOURCE = "bluesky"
PLATFORM = "Bluesky"


@flowsint_enricher
class UsernameToBlueskyEnricher(Enricher):
    """[Bluesky] ATProto profile + posts for a handle (public API)."""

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
        return "username_to_bluesky"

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
        """Fetch the Bluesky profile for each handle."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for username in data:
            handle = (username.value or "").strip().lstrip("@")
            if not handle:
                continue
            status, result = host_api_post(
                API_PATH, {"handle": handle}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Bluesky] failed for {handle}: {result.get('error', status)}"},
                )
                continue
            acct = None
            if result.get("found"):
                acct = SocialAccount(
                    username=result.get("handle") or handle,
                    platform=PLATFORM,
                    profile_url=result.get("url") or f"https://bsky.app/profile/{handle}",
                )
                for key in ("display_name", "bio", "did", "followers",
                            "following", "post_count", "created_at",
                            "avatar_url", "banner_url"):
                    if result.get(key) is not None:
                        try:
                            setattr(acct, key, result[key])
                        except Exception:
                            pass
                if result.get("avatar_url"):
                    try:
                        acct.photo_url = result["avatar_url"]
                    except Exception:
                        pass
                attach_record_url(
                    acct, acct.profile_url,
                    enricher="username_to_bluesky", source=SOURCE,
                )
                attach_record_url(
                    username, acct.profile_url,
                    source=SOURCE, own_record=False,
                )
                enriched.append(acct)
            else:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Bluesky] {handle}: {result.get('error') or 'not found'}; {len(result.get('candidates') or [])} search candidate(s)"},
                )
            self._extracted_data.append({
                "username": username, "account": acct, "result": result,
            })
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the SocialAccount (when found) + profile Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            username = extraction["username"]
            acct = extraction["account"]
            result = extraction["result"]
            self.create_node(stamp(username, source=SOURCE))
            anchor = username
            if acct is not None:
                key = f"account:{acct.profile_url}"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(acct, source=SOURCE))
                if tracker.should_create_relationship(
                    f"username:{username.value}", key, "HAS_ACCOUNT"
                ):
                    self.create_relationship(
                        username, acct, "HAS_ACCOUNT", properties=provenance(SOURCE)
                    )
                anchor = acct
            doc = Document(
                title=f"Bluesky profile: {result.get('handle') or username.value}",
                description=json.dumps({
                    "found": bool(result.get("found")),
                    "did": result.get("did"),
                    "display_name": result.get("display_name"),
                    "bio": result.get("bio"),
                    "followers": result.get("followers"),
                    "following": result.get("following"),
                    "post_count": result.get("post_count"),
                    "created_at": result.get("created_at"),
                    "posts": result.get("posts"),
                    "search_candidates": result.get("candidates"),
                }, indent=1, default=str)[:8000],
                doc_type="Social Profile",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="bluesky",
                source_url=result.get("url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                anchor, doc, "HAS_PROFILE", properties=provenance(SOURCE)
            )
        return results
