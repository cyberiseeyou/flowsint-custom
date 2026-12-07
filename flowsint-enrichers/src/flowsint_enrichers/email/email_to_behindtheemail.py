"""Flowsint enricher: Behind the Email reverse-email profile (T87).

Input: an Email node. Output: one Website node per account service
the address is tied to (GitHub, LinkedIn, Google, Microsoft, ...),
carrying the free-tier account fields (joined/last-active dates,
account type, visible name/location/role details), plus a profile
Document with the merged names, locations, activity dates, masked
counts, and photo count.

Calls the Kali-local OSINT host API (/trigger-behindtheemail),
which drives Mat's real Chrome via CDP. Free tier masks usernames,
phone numbers, and links — those are recorded as masked counts in
the Document, never invented.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-behindtheemail"
SOURCE = "behindtheemail"


@flowsint_enricher
class EmailToBehindTheEmailEnricher(Enricher):
    """[Behind the Email] Accounts, names, locations tied to an email."""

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
        return "email_to_behindtheemail"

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
        """Look up each email through the host API."""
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
                    {"message": f"[Behind the Email] failed for {value}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Behind the Email] {value}: {result['error']}"},
                )
            services = result.get("services") or []
            has_accounts = result.get("has_accounts") or []
            if not services and not has_accounts:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Behind the Email] No accounts found for {value}"},
                )
                continue
            self._extracted_data.append({"email": email, "result": result})
            for svc in services:
                if svc.get("url"):
                    websites.append(Website(url=svc["url"]))
            for acct in has_accounts:
                if isinstance(acct, dict) and acct.get("url"):
                    websites.append(Website(url=acct["url"]))
        return websites

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write service Websites + the merged profile Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            email = extraction["email"]
            result = extraction["result"]
            attach_record_url(
                email, "https://behindtheemail.com/",
                enricher="email_to_behindtheemail", source=SOURCE,
                primary=False,
            )
            self.create_node(stamp(email, source=SOURCE))
            email_key = f"email:{email.email}"

            for svc in result.get("services") or []:
                url = svc.get("url")
                if not url:
                    continue
                site = Website(url=url)
                for key, value in (
                    ("title", svc.get("service")),
                    ("category", svc.get("category")),
                    ("account_fields", json.dumps(svc.get("fields") or {})),
                    ("account_details", "; ".join(svc.get("details") or [])),
                ):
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
                    props = provenance(SOURCE)
                    props["service"] = svc.get("service") or ""
                    self.create_relationship(email, site, "REGISTERED_ON", properties=props)

            for acct in result.get("has_accounts") or []:
                if not isinstance(acct, dict) or not acct.get("url"):
                    continue
                site = Website(url=acct["url"])
                try:
                    site.title = acct.get("service") or ""
                except Exception:
                    pass
                site_key = f"website:{acct['url']}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(email_key, site_key, "REGISTERED_ON"):
                    props = provenance(SOURCE)
                    props["service"] = acct.get("service") or ""
                    self.create_relationship(email, site, "REGISTERED_ON", properties=props)

            doc = Document(
                title=f"Behind the Email profile: {email.email}",
                description=json.dumps({
                    "display_name": result.get("display_name"),
                    "accounts_found": result.get("accounts_found"),
                    "active_since": result.get("active_since"),
                    "latest_activity": result.get("latest_activity"),
                    "names": result.get("names"),
                    "locations": result.get("locations"),
                    "dates": result.get("dates"),
                    "has_accounts": result.get("has_accounts"),
                    "services": result.get("services"),
                    "masked": result.get("masked"),
                    "photo_count": result.get("photo_count"),
                }, indent=1, default=str)[:8000],
                doc_type="Email Profile",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="behindtheemail",
                source_url="https://behindtheemail.com/",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                email, doc, "HAS_PROFILE", properties=provenance(SOURCE)
            )
        return results
