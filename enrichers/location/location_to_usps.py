"""Flowsint enricher: USPS address validation for a Location.

Input: a Location node. Output: the same Location carrying a
standardized-address observation in ``usps_*`` props (standardized
address, ZIP+4 when USPS supplied one, DPV/delivery-point
indicators, evidence SHA-256, collected_at).

Access gate (verified 2026-12-15): USPS retired the Web Tools
XML APIs 2026-01-25; the Addresses API v3 requires a registered
developer app (Consumer Key/Secret, OAuth, CRID/MID claims, and
per secondary 2026 reporting a signed license + fees). The
public ZIP Code Lookup page is a manual consumer tool and is
NOT automated here (no scraping/CDP against USPS). Registration
needs Mat's approval, so credentials are optional vault config:
without them this enricher writes deterministic local USPS-style
standardization (formatting only, no invented ZIP+4, no
deliverability claim) and closes INCOMPLETE with cause
``usps_registration_required``. With Mat-approved credentials in
the vault it performs the real v3 validation.

Semantics: validation proves a delivery point exists, NOT that
anyone resides there. The observation is therefore never stamped
into the node's ``source``/``sources`` (which the address-verdict
service reads as residency evidence); it lives only in
``usps_deliverability_*`` props, and the verdict service also
filters deliverability sources defensively.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Location

from flowsint_enrichers import usps_address as usps
from flowsint_enrichers.osint_common import set_node_prop
from flowsint_enrichers.registry import flowsint_enricher


@flowsint_enricher
class LocationToUspsEnricher(Enricher):
    """[USPS] Standardize/validate an address (deliverability)."""

    InputType = Location
    OutputType = Location

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault: Any = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        """Credentials are optional (registration needs approval)."""
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        """Optional USPS credentials + environment selection."""
        return [
            {
                "name": "USPS_CONSUMER_KEY",
                "type": "vaultSecret",
                "description": (
                    "USPS developer Consumer Key (optional; "
                    "registration/license require Mat approval — "
                    "without it the enricher does local "
                    "standardization and closes incomplete "
                    "usps_registration_required)"
                ),
                "default": None,
                "required": False,
                "provider": "USPS",
            },
            {
                "name": "USPS_CONSUMER_SECRET",
                "type": "vaultSecret",
                "description": (
                    "USPS developer Consumer Secret (optional; "
                    "see USPS_CONSUMER_KEY)"
                ),
                "default": None,
                "required": False,
                "provider": "USPS",
            },
            {
                "name": "usps_environment",
                "type": "string",
                "default": "production",
                "description": (
                    "USPS API environment: production "
                    "(apis.usps.com) or test (apis-tem.usps.com)."
                ),
            },
        ]

    @classmethod
    def name(cls) -> str:
        """Registry name."""
        return "location_to_usps"

    @classmethod
    def category(cls) -> str:
        """Registry category."""
        return "Location"

    @classmethod
    def key(cls) -> str:
        """Input key field."""
        return "address"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep Location inputs (dicts/strings coerced like geocode)."""
        if not isinstance(data, list):
            raise ValueError(
                f"Expected list input, got {type(data).__name__}"
            )
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Location):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(
                    Location(
                        **{
                            "city": "",
                            "state": "",
                            "zip": "",
                            "country": "US",
                            **item,
                        }
                    )
                )
            elif isinstance(item, str) and item.strip():
                cleaned.append(
                    Location(
                        address=item.strip(),
                        city="",
                        state="",
                        zip="",
                        country="US",
                    )
                )
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[USPS] The input type did not match."},
            )
        return cleaned

    @staticmethod
    def _input_dict(loc: Location) -> Dict[str, Any]:
        """Raw Location fields for the observation record."""
        return {
            "address": loc.address or "",
            "city": loc.city or "",
            "state": str(getattr(loc, "state", "") or ""),
            "zip": loc.zip or "",
            "country": loc.country or "",
        }

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Standardize each Location; validate via USPS if configured.

        Fail-closed: every non-validated outcome records a named
        cause and the job closes incomplete; local standardization
        is still written so the run returns actual information.
        A USPS 429 stops the batch (hard stop, no retry).
        """
        consumer_key = str(
            self.get_secret("USPS_CONSUMER_KEY") or ""
        ).strip()
        consumer_secret = str(
            self.get_secret("USPS_CONSUMER_SECRET") or ""
        ).strip()
        environment = str(
            self.params.get("usps_environment") or "production"
        )
        base_url = usps.api_base_for(environment)

        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        causes: List[str] = []
        access_token = ""
        token_failure: Optional[Dict[str, Any]] = None
        rate_limited = False

        for loc in data:
            label = loc.nodeLabel or loc.address or "location"
            raw = self._input_dict(loc)
            local = usps.standardize_local(
                raw["address"],
                city=raw["city"],
                state=raw["state"],
                zip_code=raw["zip"],
                country=raw["country"],
            )

            def record(
                status: str,
                cause: str = "",
                parsed: Optional[Dict[str, Any]] = None,
                evidence_hash: str = "",
            ) -> None:
                """Append one observation for this Location."""
                observation = usps.build_observation(
                    input_address=raw,
                    local=local,
                    status=status,
                    cause=cause,
                    usps=parsed,
                    evidence_hash=evidence_hash,
                )
                self._extracted_data.append(
                    {"location": loc, "observation": observation}
                )
                enriched.append(loc)
                if cause:
                    causes.append(cause)
                    failures.append(f"{label}: {cause}")

            if not usps.is_us_country(
                raw["country"], raw["state"], raw["zip"]
            ):
                record("not_checked", usps.CAUSE_NON_US)
                Logger.info(
                    self.sketch_id,
                    {
                        "message": (
                            f"[USPS] {label}: non-US address, "
                            "USPS validation not applicable"
                        )
                    },
                )
                continue
            if not local["street_address"] or (
                not local["has_house_number"] and not local["is_po_box"]
            ):
                record(
                    "local_standardization_only",
                    usps.CAUSE_INPUT_TOO_VAGUE,
                )
                Logger.info(
                    self.sketch_id,
                    {
                        "message": (
                            f"[USPS] {label}: no house number / "
                            "PO Box; too vague to validate"
                        )
                    },
                )
                continue
            if rate_limited:
                record(
                    "local_standardization_only",
                    usps.CAUSE_RATE_LIMITED,
                )
                continue
            if not (consumer_key and consumer_secret):
                record(
                    "local_standardization_only",
                    usps.CAUSE_REGISTRATION_REQUIRED,
                )
                Logger.info(
                    self.sketch_id,
                    {
                        "message": (
                            f"[USPS] {label} -> "
                            f"{local['one_line']} (local "
                            "standardization only; USPS API "
                            "registration required for validation)"
                        )
                    },
                )
                continue
            if base_url is None:
                record(
                    "local_standardization_only",
                    usps.CAUSE_INVALID_INPUT,
                )
                failures[-1] = (
                    f"{label}: {usps.CAUSE_INVALID_INPUT} "
                    f"(unknown usps_environment {environment!r})"
                )
                continue
            if token_failure is not None:
                record(
                    "local_standardization_only",
                    str(token_failure["cause"]),
                )
                continue
            if not access_token:
                token = usps.fetch_oauth_token(
                    consumer_key, consumer_secret, base_url=base_url
                )
                if not token["ok"]:
                    token_failure = token
                    if token["cause"] == usps.CAUSE_RATE_LIMITED:
                        rate_limited = True
                    record(
                        "local_standardization_only",
                        str(token["cause"]),
                    )
                    Logger.info(
                        self.sketch_id,
                        {
                            "message": (
                                f"[USPS] {label}: {token['reason']}"
                            )
                        },
                    )
                    continue
                access_token = str(token["access_token"])

            outcome = usps.fetch_usps_validation(
                local, access_token=access_token, base_url=base_url
            )
            if not outcome["ok"]:
                if outcome["cause"] == usps.CAUSE_RATE_LIMITED:
                    rate_limited = True
                record(
                    "local_standardization_only",
                    str(outcome["cause"]),
                )
                Logger.info(
                    self.sketch_id,
                    {
                        "message": (
                            f"[USPS] {label}: {outcome['reason']}"
                        )
                    },
                )
                continue

            parsed = outcome["parsed"]
            dpv = parsed.get("dpv_confirmation") or ""
            if dpv == "N":
                record(
                    "usps_not_confirmed",
                    usps.CAUSE_DPV_NOT_CONFIRMED,
                    parsed=parsed,
                    evidence_hash=outcome["evidence_sha256"],
                )
            else:
                record(
                    "usps_validated",
                    parsed=parsed,
                    evidence_hash=outcome["evidence_sha256"],
                )
            Logger.info(
                self.sketch_id,
                {
                    "message": (
                        f"[USPS] {label} -> {parsed['one_line']} "
                        f"DPV={dpv or '?'} "
                        f"({parsed.get('dpv_meaning') or 'unknown'})"
                    )
                },
            )

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": (
                    "USPS address validation incomplete ["
                    + ", ".join(sorted(set(causes)))
                    + "]: "
                    + "; ".join(failures)
                ),
                "sources_checked": [
                    usps.SOURCE_LOCAL
                    if usps.CAUSE_REGISTRATION_REQUIRED in causes
                    else usps.SOURCE_USPS
                ],
                "sources_unchecked": (
                    [usps.SOURCE_USPS]
                    if usps.CAUSE_REGISTRATION_REQUIRED in causes
                    else []
                ),
                "suggested_prerequisites": (
                    [
                        "Mat-approved USPS developer registration "
                        "(Consumer Key/Secret in Settings -> Vault "
                        "as USPS_CONSUMER_KEY / "
                        "USPS_CONSUMER_SECRET; confirm Addresses "
                        "API license/fees first)"
                    ]
                    if usps.CAUSE_REGISTRATION_REQUIRED in causes
                    else []
                ),
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the observation onto each Location node.

        Only ``usps_*`` props change (plus a missing ZIP filled
        from a USPS-validated ZIP5, mirroring geocode). Address/
        city/state/country feed the node label and are never
        rewritten, and ``source``/``sources`` are never stamped:
        deliverability is not residency evidence.
        """
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            loc = extraction["location"]
            obs = extraction["observation"]
            set_node_prop(
                loc, "usps_standardized_address",
                obs["standardized_address"],
            )
            set_node_prop(
                loc, "usps_deliverability_status", obs["status"]
            )
            set_node_prop(
                loc, "usps_deliverability_source", obs["source"]
            )
            set_node_prop(
                loc, "usps_deliverability_cause", obs["cause"]
            )
            set_node_prop(loc, "usps_zip_plus4", obs["zip_plus4"])
            set_node_prop(
                loc, "usps_zip_plus4_verified",
                obs["zip_plus4_verified"],
            )
            set_node_prop(
                loc, "usps_dpv_confirmation", obs["dpv_confirmation"]
            )
            set_node_prop(loc, "usps_dpv_cmra", obs["dpv_cmra"])
            set_node_prop(loc, "usps_business", obs["business"])
            set_node_prop(loc, "usps_vacant", obs["vacant"])
            set_node_prop(
                loc, "usps_delivery_point", obs["delivery_point"]
            )
            set_node_prop(
                loc, "usps_carrier_route", obs["carrier_route"]
            )
            set_node_prop(
                loc, "usps_evidence_sha256", obs["evidence_sha256"]
            )
            set_node_prop(loc, "usps_collected_at", obs["collected_at"])
            set_node_prop(
                loc,
                "usps_deliverability_observation",
                json.dumps(obs, sort_keys=True, default=str),
            )
            if (
                obs["status"] == "usps_validated"
                and not (loc.zip or "").strip()
                and obs["zip5"]
            ):
                loc.zip = obs["zip5"]
            self.create_node(loc)
        return results
