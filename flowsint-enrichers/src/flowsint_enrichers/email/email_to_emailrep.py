"""Flowsint enricher: EmailRep reputation + profiles (T162).

Input: an Email node. Queries EmailRep (emailrep.io) for the
address reputation, first/last seen (account-age signal),
breach/leak flags, SPF/DMARC/disposable/deliverable signals,
and linked profiles. Writes the signals onto the Email node,
creates Website nodes (REGISTERED_ON) for platform-only
profiles and SocialAccount nodes (HAS_ACCOUNT, candidate) where
a concrete username/URL is present, plus a summary Document.

Access reality (verified 2026-12-02): EmailRep disabled its
unauthenticated API — unauthenticated calls return 429 with
"the unauthenticated API is currently disabled. please use an
API key". A free key requires registration, which Mat's
no-registration rule excludes as a requirement, so the key is
optional: it resolves vault-first (Settings → Vault, key name
``EMAILREP_API_KEY``) with an environment fallback of the same
name, and is sent as the ``Key`` header. Without a key the
enricher closes INCOMPLETE with the exact reason instead of
fabricating data. Rate limiting (429) is handled the same way —
polite spacing, no retry loop.

Container-side HTTP (no bot wall on the API itself).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote

import requests

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, SocialAccount, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    mark_url_suspect,
    provenance,
    set_node_prop,
    stamp,
)

SOURCE = "emailrep"
API_BASE = "https://emailrep.io"
USER_AGENT = "flowsint-osint/1.0 (+local investigator tooling)"
REQUEST_SPACING_SECONDS = 1.5

# EmailRep profile platform names -> canonical site URL. Only
# platforms with an unambiguous public domain become Website
# nodes; anything else stays in the Document.
PLATFORM_URLS = {
    "twitter": "https://twitter.com",
    "github": "https://github.com",
    "gitlab": "https://gitlab.com",
    "bitbucket": "https://bitbucket.org",
    "linkedin": "https://www.linkedin.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "spotify": "https://open.spotify.com",
    "wordpress": "https://wordpress.com",
    "gravatar": "https://gravatar.com",
    "pinterest": "https://www.pinterest.com",
    "reddit": "https://www.reddit.com",
    "youtube": "https://www.youtube.com",
    "twitch": "https://www.twitch.tv",
    "discord": "https://discord.com",
    "telegram": "https://telegram.org",
    "whatsapp": "https://www.whatsapp.com",
    "skype": "https://www.skype.com",
    "amazon": "https://www.amazon.com",
    "apple": "https://appleid.apple.com",
    "google": "https://www.google.com",
    "microsoft": "https://www.microsoft.com",
    "netflix": "https://www.netflix.com",
    "paypal": "https://www.paypal.com",
    "ebay": "https://www.ebay.com",
    "etsy": "https://www.etsy.com",
    "medium": "https://medium.com",
    "stackoverflow": "https://stackoverflow.com",
    "quora": "https://www.quora.com",
    "tumblr": "https://www.tumblr.com",
    "flickr": "https://www.flickr.com",
    "vimeo": "https://vimeo.com",
    "soundcloud": "https://soundcloud.com",
    "lastfm": "https://www.last.fm",
    "yelp": "https://www.yelp.com",
    "tripadvisor": "https://www.tripadvisor.com",
    "booking": "https://www.booking.com",
    "airbnb": "https://www.airbnb.com",
    "uber": "https://www.uber.com",
    "venmo": "https://venmo.com",
    "tiktok": "https://www.tiktok.com",
    "snapchat": "https://www.snapchat.com",
    "onlyfans": "https://onlyfans.com",
    "myspace": "https://myspace.com",
    "foursquare": "https://foursquare.com",
}


def fetch_emailrep(
    email: str,
    api_key: Optional[str] = None,
    timeout: int = 30,
    url: Optional[str] = None,
) -> Dict[str, Any]:
    """One EmailRep API call.

    Args:
        email: Address to look up.
        api_key: Resolved EmailRep key (vault-first, env
            fallback), or None for a keyless call. Never logged.
        timeout: HTTP timeout in seconds.
        url: Stored record URL to fetch directly (Track I1
            direct-fetch); defaults to the canonical per-email
            endpoint.

    Returns:
        ``{"ok": True, "data": {...}}`` on success, or
        ``{"ok": False, "status": int, "reason": str}`` — the
        429 disabled-API and rate-limit cases are distinguished
        so the enricher can close incomplete with the real cause.
    """
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    key = (api_key or "").strip()
    if key:
        headers["Key"] = key
    try:
        response = requests.get(
            url or f"{API_BASE}/{quote(email, safe='@.')}",
            headers=headers,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "reason": f"request failed: {exc}"}
    try:
        payload = response.json()
    except Exception:
        payload = {}
    if response.status_code == 200 and payload.get("status") == "success":
        return {"ok": True, "data": payload}
    reason = str(payload.get("reason") or f"HTTP {response.status_code}")
    return {"ok": False, "status": response.status_code, "reason": reason}


def parse_emailrep(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Map an EmailRep success payload to node-ready fields.

    Profiles arrive as platform name strings (registration
    signals) and occasionally as dicts; dicts carrying a
    username or URL become concrete account candidates, plain
    platform names become Website registrations.
    """
    details = payload.get("details") or {}
    profiles_raw = details.get("profiles") or []
    websites: List[Dict[str, str]] = []
    accounts: List[Dict[str, str]] = []
    unmapped: List[str] = []
    for entry in profiles_raw:
        if isinstance(entry, dict):
            platform = str(entry.get("platform") or entry.get("site") or "").strip()
            username = str(entry.get("username") or "").strip()
            url = str(entry.get("url") or entry.get("profile_url") or "").strip()
            if username or url:
                accounts.append({
                    "platform": platform or "unknown",
                    "username": username,
                    "url": url,
                })
                continue
            entry = platform
        platform = str(entry or "").strip().lower()
        if not platform:
            continue
        url = PLATFORM_URLS.get(platform)
        if url:
            websites.append({"platform": platform, "url": url})
        else:
            unmapped.append(platform)
    return {
        "reputation": payload.get("reputation"),
        "suspicious": payload.get("suspicious"),
        "references": payload.get("references"),
        "blacklisted": details.get("blacklisted"),
        "malicious_activity": details.get("malicious_activity"),
        "malicious_activity_recent": details.get("malicious_activity_recent"),
        "credentials_leaked": details.get("credentials_leaked"),
        "credentials_leaked_recent": details.get("credentials_leaked_recent"),
        "data_breach": details.get("data_breach"),
        "first_seen": details.get("first_seen"),
        "last_seen": details.get("last_seen"),
        "domain_exists": details.get("domain_exists"),
        "domain_reputation": details.get("domain_reputation"),
        "new_domain": details.get("new_domain"),
        "days_since_domain_creation": details.get("days_since_domain_creation"),
        "suspicious_tld": details.get("suspicious_tld"),
        "spam": details.get("spam"),
        "free_provider": details.get("free_provider"),
        "disposable": details.get("disposable"),
        "deliverable": details.get("deliverable"),
        "accept_all": details.get("accept_all"),
        "valid_mx": details.get("valid_mx"),
        "primary_mx": details.get("primary_mx"),
        "spf_strict": details.get("spf_strict"),
        "dmarc_enforced": details.get("dmarc_enforced"),
        "websites": websites,
        "accounts": accounts,
        "unmapped_profiles": unmapped,
    }


@flowsint_enricher
class EmailToEmailrepEnricher(Enricher):
    """[EmailRep] Reputation, age signals, and linked profiles."""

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
        return [
            {
                "name": "EMAILREP_API_KEY",
                "type": "vaultSecret",
                "description": (
                    "EmailRep API key (optional; without it the "
                    "enricher closes incomplete because EmailRep "
                    "disabled its unauthenticated API)"
                ),
                "default": None,
                "required": False,
                "provider": "EmailRep",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "email_to_emailrep"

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
            elif isinstance(item, str) and item.strip():
                cleaned.append(Email(email=item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Query EmailRep for each email; 429 stops the batch."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        api_key = self.get_secret("EMAILREP_API_KEY")
        for index, email in enumerate(data):
            if index:
                time.sleep(REQUEST_SPACING_SECONDS)
            stored_url = direct_url_for(
                email, enricher="email_to_emailrep", source=SOURCE
            )
            record_url = stored_url or f"{API_BASE}/{quote(email.email, safe='@.')}"
            outcome = fetch_emailrep(
                email.email, api_key=api_key, url=stored_url
            )
            if stored_url:
                payload_email = str(
                    (outcome.get("data") or {}).get("email") or ""
                ).strip().lower()
                verified = bool(
                    outcome["ok"]
                    and (
                        not payload_email
                        or payload_email == email.email.strip().lower()
                    )
                )
                self.record_direct_fetch(
                    stored_url, source=SOURCE, verified=verified
                )
                if outcome["ok"] and not verified:
                    # The stored record now describes a different
                    # address: flag it suspect, fan out nothing.
                    reason = (
                        f"EmailRep direct fetch of {stored_url} "
                        f"returned data for {payload_email}, not "
                        f"{email.email}; stored URL flagged suspect"
                    )
                    mark_url_suspect(email, stored_url, reason)
                    try:
                        self.create_node(stamp(email, source=SOURCE))
                    except Exception:
                        pass
                    failures.append(reason)
                    continue
            if not outcome["ok"]:
                status = outcome["status"]
                reason = outcome["reason"]
                if status == 429 and "disabled" in reason.lower():
                    failures.append(
                        f"{email.email}: EmailRep unauthenticated API is "
                        "disabled (API key required; free key is "
                        "registration-gated) — add an EMAILREP_API_KEY "
                        "under Settings → Vault to enable"
                    )
                elif status == 429:
                    failures.append(
                        f"{email.email}: EmailRep rate limit reached ({reason})"
                    )
                else:
                    failures.append(f"{email.email}: EmailRep lookup failed ({reason})")
                # A 429 will not clear inside this run; stop here
                # instead of burning the remaining inputs.
                if status == 429:
                    remaining = len(data) - index - 1
                    if remaining:
                        failures.append(
                            f"{remaining} further email(s) not queried (rate limit)"
                        )
                    break
                continue
            parsed = parse_emailrep(outcome["data"])
            self._extracted_data.append({
                "email": email, "parsed": parsed, "raw": outcome["data"],
                "record_url": record_url,
            })
            for site in parsed["websites"]:
                enriched.append(Website(url=site["url"]))
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[EmailRep] {email.email}: reputation="
                    f"{parsed['reputation']}, first_seen={parsed['first_seen']}, "
                    f"{len(parsed['websites'])} profile site(s), "
                    f"{len(parsed['accounts'])} account candidate(s)"
                )},
            )
        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "EmailRep lookup incomplete: " + "; ".join(failures),
                "sources_checked": ["emailrep"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write Email props, profile nodes, and the summary Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        prop_fields = (
            "reputation", "suspicious", "references", "blacklisted",
            "malicious_activity", "malicious_activity_recent",
            "credentials_leaked", "credentials_leaked_recent",
            "data_breach", "first_seen", "last_seen", "domain_exists",
            "domain_reputation", "new_domain",
            "days_since_domain_creation", "suspicious_tld", "spam",
            "free_provider", "disposable", "deliverable", "accept_all",
            "valid_mx", "primary_mx", "spf_strict", "dmarc_enforced",
        )
        for extraction in self._extracted_data:
            email = extraction["email"]
            parsed = extraction["parsed"]
            record_url = extraction.get("record_url")
            attach_record_url(
                email, record_url,
                enricher="email_to_emailrep", source=SOURCE,
            )
            for field in prop_fields:
                value = parsed.get(field)
                if value is not None:
                    set_node_prop(email, f"emailrep_{field}", value)
            set_node_prop(
                email, "emailrep_checked_at",
                datetime.now(timezone.utc).isoformat(),
            )
            self.create_node(stamp(email, source=SOURCE))
            email_key = f"email:{email.email}"
            for site in parsed["websites"]:
                website = Website(url=site["url"])
                attach_record_url(
                    website, record_url, source=SOURCE, own_record=False
                )
                key = f"website:{site['url']}"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(website, source=SOURCE))
                if tracker.should_create_relationship(email_key, key, "REGISTERED_ON"):
                    self.create_relationship(
                        email, website, "REGISTERED_ON",
                        properties=provenance(SOURCE),
                    )
            for account in parsed["accounts"]:
                acct = SocialAccount(
                    username=account["username"] or None,
                    platform=account["platform"],
                    profile_url=account["url"] or None,
                )
                attach_record_url(
                    acct, record_url, source=SOURCE, own_record=False
                )
                set_node_prop(acct, "candidate", True)
                key = f"account:{account['platform']}:{account['username'] or account['url']}"
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(acct, source=SOURCE))
                if tracker.should_create_relationship(email_key, key, "HAS_ACCOUNT"):
                    props = provenance(SOURCE)
                    props["candidate"] = True
                    self.create_relationship(
                        email, acct, "HAS_ACCOUNT", properties=props
                    )
            doc = Document(
                title=f"EmailRep: {email.email}",
                description=json.dumps(
                    extraction["raw"], indent=1, default=str
                )[:8000],
                doc_type="Email Reputation",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="emailrep",
                source_url=record_url or f"https://emailrep.io/{email.email}",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                email, doc, "HAS_REPUTATION", properties=provenance(SOURCE)
            )
        return results
