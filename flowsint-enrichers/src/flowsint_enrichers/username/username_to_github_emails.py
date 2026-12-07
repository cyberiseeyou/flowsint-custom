"""Flowsint enricher: GitHub email finder (T93).

Input: a Username node (GitHub login). Output: Email nodes for
addresses the account has published publicly (profile email,
commit author/committer emails from public events and own
repos), a GitHub SocialAccount carrying the profile summary, and
a Document with per-email sources. ``@users.noreply.github.com``
addresses become Email nodes flagged noreply — they identify the
account but are not mailboxes.

Calls the Kali-local OSINT host API (/trigger-github-emails),
which uses the unauthenticated GitHub API.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, SocialAccount, Username

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-github-emails"
SOURCE = "github"


@flowsint_enricher
class UsernameToGithubEmailsEnricher(Enricher):
    """[GitHub] Published emails + profile for a GitHub login."""

    InputType = Username
    OutputType = Email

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
        return "username_to_github_emails"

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
        """Find published emails for each GitHub login."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for username in data:
            login = (username.value or "").strip().lstrip("@")
            if not login:
                continue
            status, result = host_api_post(
                API_PATH, {"username": login}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[GitHub] failed for {login}: {result.get('error', status)}"},
                )
                continue
            if not result.get("profile"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[GitHub] {login}: {(result.get('errors') or {}).get('profile', 'not found')}"},
                )
                continue
            emails: List[Email] = []
            for entry in (result.get("emails") or []) + (result.get("noreply_emails") or []):
                addr = str(entry.get("email") or "")
                if not addr:
                    continue
                email = Email(email=addr)
                for key, val in (
                    ("noreply", bool(entry.get("noreply"))),
                    ("discovery_source", entry.get("source")),
                    ("commit_name", entry.get("name")),
                ):
                    if val:
                        try:
                            setattr(email, key, val)
                        except Exception:
                            pass
                emails.append(email)
            self._extracted_data.append({
                "username": username, "emails": emails, "result": result,
            })
            enriched.extend(emails)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the GitHub account, Email nodes, and the Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            username = extraction["username"]
            result = extraction["result"]
            profile = result.get("profile") or {}
            self.create_node(stamp(username, source=SOURCE))

            acct = SocialAccount(
                username=profile.get("login") or username.value,
                platform="GitHub",
                profile_url=profile.get("url") or f"https://github.com/{username.value}",
            )
            for key in ("display_name", "bio", "company", "location",
                        "blog", "public_repos", "followers", "created_at",
                        "avatar_url"):
                source_key = "name" if key == "display_name" else key
                if profile.get(source_key) is not None:
                    try:
                        setattr(acct, key, profile[source_key])
                    except Exception:
                        pass
            if profile.get("avatar_url"):
                try:
                    acct.photo_url = profile["avatar_url"]
                except Exception:
                    pass
            acct_key = f"account:{acct.profile_url}"
            if not tracker.node_seen(acct_key):
                tracker.mark_node(acct_key)
                self.create_node(stamp(acct, source=SOURCE))
            if tracker.should_create_relationship(
                f"username:{username.value}", acct_key, "HAS_ACCOUNT"
            ):
                self.create_relationship(
                    username, acct, "HAS_ACCOUNT", properties=provenance(SOURCE)
                )

            for email in extraction["emails"]:
                email_key = f"email:{email.email.lower()}"
                if not tracker.node_seen(email_key):
                    tracker.mark_node(email_key)
                    self.create_node(stamp(email, source=SOURCE))
                if tracker.should_create_relationship(acct_key, email_key, "HAS_EMAIL"):
                    self.create_relationship(
                        acct, email, "HAS_EMAIL", properties=provenance(SOURCE)
                    )

            doc = Document(
                title=f"GitHub emails: {profile.get('login') or username.value}",
                description=json.dumps({
                    "profile": profile,
                    "emails": result.get("emails"),
                    "noreply_emails": result.get("noreply_emails"),
                    "errors": result.get("errors"),
                }, indent=1, default=str)[:8000],
                doc_type="Email Discovery",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="github",
                source_url=profile.get("url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                acct, doc, "HAS_PROFILE", properties=provenance(SOURCE)
            )
        return results
