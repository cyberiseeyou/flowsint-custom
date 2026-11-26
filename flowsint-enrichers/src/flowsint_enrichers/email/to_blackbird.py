"""Flowsint enricher: email search with Blackbird.

Input: an Email node. Output: one SocialAccount node per site where the
email address has an account (Blackbird checks 16 email-capable sites).

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-blackbird).
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, SocialAccount

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

API_URL = "http://host.docker.internal:8000/trigger-blackbird"


@flowsint_enricher
class EmailToBlackbirdEnricher(Enricher):
    """[Blackbird] Takes an email and finds the accounts registered to it."""

    InputType = Email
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
        return "email_to_blackbird"

    @classmethod
    def category(cls) -> str:
        return "Email"

    @classmethod
    def key(cls) -> str:
        return "email"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Email(email=item.strip()))
            elif isinstance(item, dict) and item.get("email"):
                cleaned.append(Email(**item))
            elif isinstance(item, Email):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[BLACKBIRD] The input type did not match."},
            )
        return cleaned

    def __run_on_host(self, email: Email) -> Optional[Dict[str, Any]]:
        """Call the host API Blackbird endpoint (email mode)."""
        value = (email.email or "").strip()
        if not value:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[Blackbird] Searching email {value}..."},
        )
        try:
            response = requests.post(
                API_URL, json={"mode": "email", "email": value}, timeout=400
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Blackbird] API returned error: {data['error']}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[Blackbird] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[Blackbird] Exception triggering API: {exc}"}
            )
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search emails with Blackbird."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for email in data:
            value = (email.email or "").strip()
            if not value:
                continue
            outcome = self.__run_on_host(email)
            if not outcome:
                continue
            found = outcome.get("found") or []
            if not found:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Blackbird] No accounts found for {value}"},
                )
                continue
            accounts: List[SocialAccount] = []
            for item in found:
                url = str(item.get("url") or "")
                site = str(item.get("site") or "")
                if not url:
                    continue
                acct = SocialAccount(
                    username=value,
                    platform=site or url,
                    profile_url=url,
                )
                accounts.append(acct)
            if accounts:
                self._extracted_data.append(
                    {"email": email, "accounts": accounts}
                )
                enriched.extend(accounts)

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the found SocialAccount nodes, linked to the Email."""
        if not self._graph_service:
            return results

        seen: Set[str] = set()
        for extraction in self._extracted_data:
            email = extraction["email"]
            self.create_node(stamp(email))
            for acct in extraction["accounts"]:
                key = acct.id or acct.profile_url or ""
                if key and key in seen:
                    continue
                seen.add(key)
                self.create_node(stamp(acct))
                self.create_relationship(email, acct, "HAS_ACCOUNT")

        return results
