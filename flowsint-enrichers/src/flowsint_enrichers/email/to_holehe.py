"""Flowsint enricher: email registration check with Holehe.

Input: an Email node. Output: one Website node per site where the email
address is registered (Holehe checks ~120 sites).

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-holehe).
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

API_URL = "http://host.docker.internal:8000/trigger-holehe"


@flowsint_enricher
class EmailToHoleheEnricher(Enricher):
    """[Holehe] Takes an email and finds the sites it is registered on."""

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
        return "email_to_holehe"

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
                {"message": "[HOLEHE] The input type did not match."},
            )
        return cleaned

    def __run_on_host(self, email: Email) -> Optional[Dict[str, Any]]:
        """Call the host API Holehe endpoint."""
        value = (email.email or "").strip()
        if not value:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[Holehe] Checking email {value}..."},
        )
        try:
            response = requests.post(
                API_URL, json={"email": value}, timeout=300
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Holehe] API returned error: {data['error']}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[Holehe] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[Holehe] Exception triggering API: {exc}"}
            )
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Check emails with Holehe."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for email in data:
            value = (email.email or "").strip()
            if not value:
                continue
            outcome = self.__run_on_host(email)
            if not outcome:
                continue
            registered = outcome.get("registered") or []
            if not registered:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Holehe] Email {value} not registered anywhere checked"},
                )
                continue
            sites: List[Website] = []
            for item in registered:
                site = str(item.get("site") or "").strip()
                if not site:
                    continue
                url = site if site.startswith("http") else f"https://{site}"
                sites.append(Website(url=url))
            if sites:
                self._extracted_data.append(
                    {"email": email, "sites": sites}
                )
                enriched.extend(sites)

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the Website nodes, linked to the Email via REGISTERED_ON."""
        if not self._graph_service:
            return results

        seen: Set[str] = set()
        for extraction in self._extracted_data:
            email = extraction["email"]
            self.create_node(stamp(email))
            for site in extraction["sites"]:
                key = str(site.url)
                if key in seen:
                    continue
                seen.add(key)
                self.create_node(stamp(site))
                self.create_relationship(email, site, "REGISTERED_ON")

        return results
