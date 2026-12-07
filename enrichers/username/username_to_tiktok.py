"""Flowsint enricher: TikTok public profile (T96).

Input: a Username node (TikTok handle). Output: a SocialAccount
with display name, bio, follower/like/video counts, verified
flag, and avatar URL, plus a Document with recent video links.
The profile is read from the page's embedded rehydration JSON in
Mat's real Chrome via CDP — actual profile data, not a presence
guess. A missing account is logged as not found.

Calls the Kali-local OSINT host API (/trigger-social-profile).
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

API_PATH = "/trigger-social-profile"
SOURCE = "tiktok"
PLATFORM = "TikTok"


@flowsint_enricher
class UsernameToTikTokEnricher(Enricher):
    """[TikTok] Public profile: bio, counts, videos for a handle."""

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
        return "username_to_tiktok"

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
        """Fetch the TikTok profile for each handle."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for username in data:
            handle = (username.value or "").strip().lstrip("@")
            if not handle:
                continue
            status, result = host_api_post(
                API_PATH, {"platform": "tiktok", "handle": handle}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[TikTok] failed for {handle}: {result.get('error', status)}"},
                )
                continue
            if not result.get("found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TikTok] @{handle}: {result.get('error') or 'not found'}"},
                )
                continue
            acct = SocialAccount(
                username=result.get("handle") or handle,
                platform=PLATFORM,
                profile_url=result.get("url") or f"https://www.tiktok.com/@{handle}",
            )
            for key in ("display_name", "bio", "bio_link", "verified",
                        "followers", "following", "likes", "video_count",
                        "avatar_url"):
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
                enricher="username_to_tiktok", source=SOURCE,
            )
            attach_record_url(
                username, acct.profile_url,
                source=SOURCE, own_record=False,
            )
            self._extracted_data.append({
                "username": username, "account": acct, "result": result,
            })
            enriched.append(acct)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the SocialAccount + profile Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            username = extraction["username"]
            acct = extraction["account"]
            result = extraction["result"]
            self.create_node(stamp(username, source=SOURCE))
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
            doc = Document(
                title=f"TikTok profile: @{result.get('handle')}",
                description=json.dumps({
                    "display_name": result.get("display_name"),
                    "bio": result.get("bio"),
                    "bio_link": result.get("bio_link"),
                    "verified": result.get("verified"),
                    "followers": result.get("followers"),
                    "following": result.get("following"),
                    "likes": result.get("likes"),
                    "video_count": result.get("video_count"),
                    "videos": result.get("videos"),
                }, indent=1, default=str)[:8000],
                doc_type="Social Profile",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="tiktok",
                source_url=result.get("url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                acct, doc, "HAS_PROFILE", properties=provenance(SOURCE)
            )
        return results
