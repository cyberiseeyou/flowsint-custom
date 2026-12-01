"""Flowsint enricher: SocialScan email registration signals (T02).

Input: an Email node. Output: a Document listing free
registration signals for the address (Gravatar profile, GitHub
account linkage) and Username nodes for handles those signals
expose. Native implementation — the classic SocialScan email
endpoints now require auth and are not used; coverage is stated
plainly in the Document.

Calls the Kali-local OSINT host API (/trigger-socialscan).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, Username

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-socialscan"
SOURCE = "socialscan"


@flowsint_enricher
class EmailToSocialScanEnricher(Enricher):
    """[SocialScan] Registration signals for an email address."""

    InputType = Email
    OutputType = Document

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
        return "email_to_socialscan"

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
        """Check registration signals for each email."""
        docs: List[OutputType] = []
        self._extracted_data = []
        for email in data:
            value = (email.email or "").strip()
            status, result = host_api_post(
                API_PATH, {"email": value}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[SocialScan] failed for {value}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[SocialScan] {value}: {result['error']}"},
                )
                continue
            doc = Document(
                title=f"SocialScan registration: {value}",
                description=json.dumps({
                    "registered": result.get("registered"),
                    "details": result.get("details"),
                    "coverage": "Gravatar + GitHub free signals only; auth-gated platform endpoints not used.",
                }, indent=1, default=str)[:8000],
                doc_type="Email Profile",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="socialscan",
            )
            self._extracted_data.append({
                "email": email, "doc": doc, "result": result,
            })
            docs.append(doc)
        return docs

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Link the Document and any exposed Username nodes."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            email = extraction["email"]
            doc = extraction["doc"]
            result = extraction["result"]
            self.create_node(stamp(email, source=SOURCE))
            doc_key = f"document:{doc.title}"
            if not tracker.node_seen(doc_key):
                tracker.mark_node(doc_key)
                self.create_node(stamp(doc, source=SOURCE))
            if tracker.should_create_relationship(
                f"email:{email.email}", doc_key, "HAS_PROFILE"
            ):
                self.create_relationship(
                    email, doc, "HAS_PROFILE", properties=provenance(SOURCE)
                )
            handles: List[str] = []
            gravatar = (result.get("details") or {}).get("gravatar") or {}
            if gravatar.get("username"):
                handles.append(gravatar["username"])
            for gh in (result.get("details") or {}).get("github") or []:
                if gh.get("login"):
                    handles.append(gh["login"])
            for handle in dict.fromkeys(handles):
                user = Username(value=handle)
                user_key = f"username:{handle.lower()}"
                if not tracker.node_seen(user_key):
                    tracker.mark_node(user_key)
                    self.create_node(stamp(user, source=SOURCE))
                if tracker.should_create_relationship(
                    f"email:{email.email}", user_key, "HAS_USERNAME"
                ):
                    self.create_relationship(
                        email, user, "HAS_USERNAME", properties=provenance(SOURCE)
                    )
        return results
