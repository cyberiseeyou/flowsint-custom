"""Flowsint enricher: email permutation generator + checker (T10).

Input: an Individual (primary subject or family member).
Generates candidate addresses from the person's name (common
patterns, major domains, birth-year suffixes when known) and
batch-checks them against free existence signals (Gravatar
profile, optionally XposedOrNot breach presence). Validated
candidates become Email nodes flagged candidate + needs_review —
a signal proves the address exists somewhere, not that it
belongs to the subject. Unvalidated permutations stay in the
Document as leads.

Calls the Kali-local OSINT host API (/trigger-email-permutations).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    alternate_surnames_for,
    host_api_post,
    mark_subject,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-email-permutations"
SOURCE = "email-permutations"


def _year_of(value: Optional[str]) -> Optional[int]:
    """Extract a 4-digit year from a date string, if present."""
    if not value:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


@flowsint_enricher
class IndividualToEmailPermutationsEnricher(Enricher):
    """[Permutations] Candidate emails from a name, batch-checked."""

    InputType = Individual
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
        return [
            {
                "name": "domains",
                "type": "string",
                "description": "Comma-separated domains (blank = major free providers)",
                "required": False,
                "default": "",
            },
            {
                "name": "use_breach_check",
                "type": "boolean",
                "description": "Also check XposedOrNot breach presence (slower)",
                "required": False,
                "default": False,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_email_permutations"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep only authorized subjects/family members with a name."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, Individual):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(Individual.from_string(item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Generate + check permutations for each individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        domains: Optional[List[str]] = None
        use_breach = False
        if self.params:
            raw_domains = str(self.params.get("domains") or "").strip()
            if raw_domains:
                domains = [d.strip() for d in raw_domains.split(",") if d.strip()]
            raw_breach = self.params.get("use_breach_check")
            use_breach = (
                raw_breach.strip().lower() in {"true", "1", "yes"}
                if isinstance(raw_breach, str)
                else bool(raw_breach)
            )
        for individual in data:
            first = individual.first_name or ""
            last = individual.last_name or ""
            middle = individual.middle_name or ""
            if not (first and last) and individual.full_name:
                parts = individual.full_name.split()
                if len(parts) >= 2:
                    from flowsint_types.name_normalization import (
                        parse_person_name as _parse_perm,
                    )

                    _perm = _parse_perm(full_name=" ".join(parts))
                    first = _perm["first_name"] or parts[0]
                    last = _perm["last_name"] or parts[-1]
                    middle = " ".join(parts[1:-1])
            if not (first and last):
                continue
            # Track J: permutations run per surname variant —
            # an address built on a maiden/married surname is a
            # different candidate set. Pool validated results,
            # dedupe by address, keep the producing surname.
            surnames = [last] + [
                s for s in alternate_surnames_for(individual)
                if s.lower() != last.lower()
            ]
            emails: List[Email] = []
            seen_addrs: set = set()
            checked_total = 0
            last_result: Dict[str, Any] = {}
            any_ok = False
            for surname in surnames:
                payload = {
                    "first": first, "last": surname, "middle": middle,
                    "domains": domains,
                    "birth_year": _year_of(individual.birth_date),
                    "use_breach_check": use_breach,
                }
                status, result = host_api_post(API_PATH, payload, timeout=600)
                if status != 200:
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Permutations] failed for {first} {surname}: {result.get('error', status)}"},
                    )
                    continue
                if result.get("error"):
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Permutations] {first} {surname}: {result['error']}"},
                    )
                    continue
                any_ok = True
                last_result = result
                try:
                    checked_total += int(result.get("checked") or 0)
                except (TypeError, ValueError):
                    pass
                for entry in result.get("validated") or []:
                    addr = str(entry.get("email") or "")
                    if not addr or addr.lower() in seen_addrs:
                        continue
                    seen_addrs.add(addr.lower())
                    email = Email(email=addr)
                    for key, val in (
                        ("candidate", True),
                        ("needs_review", True),
                        ("validation_signals", entry.get("signals")),
                        ("breach_count", entry.get("breach_count")),
                        ("surname_variant", surname),
                    ):
                        if val:
                            try:
                                setattr(email, key, val)
                            except Exception:
                                pass
                    emails.append(email)
            if not any_ok:
                continue
            mark_subject(individual)
            Logger.info(
                self.sketch_id,
                {"message": f"[Permutations] {first} {last}: {len(emails)} validated of {checked_total} checked across surnames {surnames}"},
            )
            self._extracted_data.append({
                "individual": individual, "emails": emails,
                "result": {**last_result, "checked": checked_total,
                           "searched_surnames": surnames},
            })
            enriched.extend(emails)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create candidate Email nodes + the permutation Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"
            props = provenance(SOURCE)
            props["information_classification"] = CLASS_INFERRED
            props["needs_review"] = True
            props["candidate_basis"] = "permutation + existence signal (ownership unverified)"
            for email in extraction["emails"]:
                email_key = f"email:{email.email.lower()}"
                if not tracker.node_seen(email_key):
                    tracker.mark_node(email_key)
                    self.create_node(stamp(email, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(src_key, email_key, "HAS_EMAIL"):
                    self.create_relationship(
                        individual, email, "HAS_EMAIL", properties=props
                    )
            doc = Document(
                title=f"Email permutations: {individual.full_name}",
                description=json.dumps({
                    "generated": result.get("generated"),
                    "checked": result.get("checked"),
                    "validated": result.get("validated"),
                    "unvalidated_leads": result.get("unvalidated"),
                }, indent=1, default=str)[:8000],
                doc_type="Email Discovery",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="email-permutations",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
