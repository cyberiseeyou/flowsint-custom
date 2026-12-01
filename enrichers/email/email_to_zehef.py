"""Flowsint enricher: Zehef email profile aggregation (T88).

Input: an Email node. Output: Website nodes for the profiles tied
to the address (Gravatar profile + its linked accounts, GitHub
profiles), Username nodes for discovered handles, and a Document
with breach exposure, pastes, and profile details (names, photos,
locations) from the free public sources.

Calls the Kali-local OSINT host API (/trigger-zehef).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, Username, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-zehef"
SOURCE = "zehef"


@flowsint_enricher
class EmailToZehefEnricher(Enricher):
    """[Zehef] Gravatar/GitHub profiles, breaches, and pastes for an email."""

    InputType = Email
    OutputType = Website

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
        return "email_to_zehef"

    @classmethod
    def category(cls) -> str:
        return "Email"

    @classmethod
    def key(cls) -> str:
        return "email"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep email inputs with an address."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Email) and item.email:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("email"):
                cleaned.append(Email(**item))
            elif isinstance(item, str) and "@" in item:
                cleaned.append(Email(email=item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Profile each email through the host API."""
        websites: List[OutputType] = []
        self._extracted_data = []
        for email in data:
            value = (email.email or "").strip()
            status, result = host_api_post(
                API_PATH, {"email": value}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Zehef] failed for {value}: {result.get('error', status)}"},
                )
                continue
            self._extracted_data.append({"email": email, "result": result})
            gravatar = result.get("gravatar") or {}
            if gravatar.get("profile_url"):
                websites.append(Website(url=gravatar["profile_url"]))
            for acct in gravatar.get("accounts") or []:
                if acct.get("url"):
                    websites.append(Website(url=acct["url"]))
            for gh in result.get("github") or []:
                if gh.get("url"):
                    websites.append(Website(url=gh["url"]))
        return websites

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write profile Websites, Username nodes, and the profile Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            email = extraction["email"]
            result = extraction["result"]
            self.create_node(stamp(email, source=SOURCE))
            email_key = f"email:{email.email}"
            gravatar = result.get("gravatar") or {}

            def add_site(url: str, title: str, extra: Dict[str, Any]) -> None:
                site = Website(url=url)
                for key, value in (("title", title),) + tuple(extra.items()):
                    if value:
                        try:
                            setattr(site, key, value)
                        except Exception:
                            pass
                site_key = f"website:{url}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(email_key, site_key, "REGISTERED_ON"):
                    self.create_relationship(email, site, "REGISTERED_ON", properties=provenance(SOURCE))

            if gravatar.get("profile_url"):
                add_site(gravatar["profile_url"], "Gravatar", {
                    "display_name": gravatar.get("display_name"),
                    "username": gravatar.get("preferred_username"),
                    "photo_url": (gravatar.get("photos") or [None])[0],
                    "location": gravatar.get("location"),
                })
            for acct in gravatar.get("accounts") or []:
                if acct.get("url"):
                    add_site(acct["url"], acct.get("domain") or "account", {
                        "username": acct.get("username"),
                    })
            for gh in result.get("github") or []:
                if gh.get("url"):
                    add_site(gh["url"], "GitHub", {
                        "username": gh.get("login"),
                        "display_name": gh.get("name"),
                        "photo_url": gh.get("avatar_url"),
                        "location": gh.get("location"),
                        "company": gh.get("company"),
                    })

            usernames: List[str] = []
            if gravatar.get("preferred_username"):
                usernames.append(gravatar["preferred_username"])
            for acct in gravatar.get("accounts") or []:
                if acct.get("username"):
                    usernames.append(acct["username"])
            for gh in result.get("github") or []:
                if gh.get("login"):
                    usernames.append(gh["login"])
            for handle in dict.fromkeys(usernames):
                user = Username(value=handle)
                user_key = f"username:{handle.lower()}"
                if not tracker.node_seen(user_key):
                    tracker.mark_node(user_key)
                    self.create_node(stamp(user, source=SOURCE))
                if tracker.should_create_relationship(email_key, user_key, "HAS_USERNAME"):
                    self.create_relationship(email, user, "HAS_USERNAME", properties=provenance(SOURCE))

            doc = Document(
                title=f"Zehef profile: {email.email}",
                description=json.dumps({
                    "gravatar": gravatar or None,
                    "github": result.get("github"),
                    "breaches": result.get("breaches"),
                    "pastes": result.get("pastes"),
                    "errors": result.get("errors"),
                }, indent=1, default=str)[:8000],
                doc_type="Email Profile",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="zehef",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                email, doc, "HAS_PROFILE", properties=provenance(SOURCE)
            )
        return results
