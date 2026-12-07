"""Flowsint enricher: IDCrawl people/username search (T84).

Input: an Individual (primary subject or family member). Only
when the host-side person-verification gate confirms an IDCrawl
background record is the correct person (name agreement +
corroboration against known subject facts) does anything fan
out: age and name variants onto the subject, city-level Location
nodes for lived-in places, listed relatives as unrestricted
family members, and name-matched social/LinkedIn profile
candidates as SocialAccounts flagged candidate + needs_review
(IDCrawl matches by name, not identity). Harvested username
candidates become Username nodes flagged as candidates. Masked
public records (email/phone/street prefixes) stay in a Document
as partial evidence. Unverified or ambiguous records write
nothing — including the candidate accounts — and the rejection
reasons are logged for review.

Calls the Kali-local OSINT host API (/trigger-idcrawl), which
drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, SocialAccount, Username

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    note_direct_fetch,
    note_host_failure,
    note_unverified,
    record_url_from_result,
    reject_suspect_url,
    search_city_state,
    fan_out_family,
    graph_subject_facts,
    host_api_post,
    mark_subject,
    name_parts_for,
    provenance,
    reconcile_partials_with_graph,
    stamp,
    write_address_reconciled,
    unverified_message,
    verification_ok,
    verification_summary,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-idcrawl"
SOURCE = "idcrawl"


@flowsint_enricher
class IndividualToIdcrawlEnricher(Enricher):
    """[IDCrawl] Background record, relatives, profile/username candidates."""

    InputType = Individual
    OutputType = Individual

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
        return "individual_to_idcrawl"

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
        """Search IDCrawl for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            # Normalized name parts: a surname carrying a middle
            # initial ("A Labaume") searches under the real
            # surname, the initial kept as a middle token.
            _parts = name_parts_for(individual)
            first, last = _parts["first"], _parts["last"]
            if not (first and last):
                enriched.append(individual)
                continue
            # City AND state from seed anchors / known addresses
            # (Track I1): a name-only search is how same-name
            # strangers enter the candidate pool.
            facts = graph_subject_facts(self, individual)
            city, state = search_city_state(individual, facts)
            payload = {
                "first": first, "last": last,
                "age": individual.age, "city": city, "state": state,
                # Full subject facts (graph locations, relatives,
                # identifiers) drive the person-verification gate.
                "subject_facts": facts,
            }
            stored_url = direct_url_for(
                individual, enricher="individual_to_idcrawl", source=SOURCE
            )
            if stored_url:
                payload["direct_url"] = stored_url
                # IDCrawl records share one page URL; the record
                # fingerprint pins direct-fetch to the same record.
                stored_key = getattr(individual, "idcrawl_record_key", None)
                if stored_key:
                    payload["direct_record_key"] = stored_key
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[IDCrawl] failed for {first} {last}: {result.get('error', status)}"},
                )
                note_host_failure(
                    self, "IDCrawl", f"{first} {last}",
                    status, result.get("error"),
                )
                enriched.append(individual)
                continue
            note_direct_fetch(self, result, source=SOURCE)
            chosen = result.get("chosen")
            # Defense in depth: never trust a chosen record the
            # verification gate did not confirm — no subject stamp,
            # no field writes, nothing for postprocess to fan out
            # (candidate accounts included).
            if not chosen or not verification_ok(result):
                if result.get("direct_fetch") and result.get("verification"):
                    self._job_outcome = reject_suspect_url(
                        self, individual,
                        str(result.get("direct_url") or ""),
                        SOURCE, "IDCrawl", result.get("verification"),
                    )
                Logger.info(
                    self.sketch_id,
                    {"message": unverified_message("IDCrawl", f"{first} {last}", result)},
                )
                if not (result.get("direct_fetch") and result.get("verification")):
                    note_unverified(
                        self, individual, "IDCrawl", SOURCE,
                        result.get("verification"),
                    )
                enriched.append(individual)
                continue
            mark_subject(individual)
            record_url = record_url_from_result(result)
            if record_url:
                attach_record_url(
                    individual, record_url,
                    enricher="individual_to_idcrawl", source=SOURCE,
                )
            if chosen.get("age") is not None and individual.age is None:
                individual.age = chosen["age"]
            if chosen.get("record_key"):
                try:
                    individual.idcrawl_record_key = chosen["record_key"]
                except Exception:
                    pass
            self._extracted_data.append({
                "individual": individual,
                "result": result,
                "record_url": record_url,
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write places, relatives, candidate accounts, and the Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            chosen = result.get("chosen") or {}
            # Re-check the gate before any graph write: scan()
            # already filtered, but postprocess must never fan out
            # an unverified record.
            if not verification_ok(result):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[IDCrawl] Skipping unverified record for {individual.full_name}"},
                )
                continue
            reconcile_partials_with_graph(self, individual, SOURCE)
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            places: List[Dict[str, Any]] = []
            if chosen.get("city"):
                places.append({
                    "city": chosen["city"], "state": chosen.get("state") or "",
                    "current": True,
                })
            for place in chosen.get("lived_in") or []:
                places.append({"city": place, "state": "", "current": False})
            for place in places:
                # Track I4: city-level partials. When the subject
                # has exactly one full address in that city, the
                # place attaches to it as evidence; otherwise it
                # stays a flagged city-level partial node.
                rel = "LIVES_AT" if place["current"] else "LIVED_AT"
                _outcome, loc = write_address_reconciled(
                    self, individual,
                    {
                        "street": "",
                        "city": place["city"],
                        "state": place["state"],
                        "zip": "",
                        "country": "US",
                    },
                    rel, SOURCE, tracker, force_partial=True,
                    record_url=extraction.get("record_url"),
                )

            people = [
                {"name": name, "relationship": "relative", "basis": "stated"}
                for name in chosen.get("relatives") or []
            ]
            fan_out_family(
                self, individual, people, SOURCE, tracker,
                record_url=extraction.get("record_url"),
            )

            candidate_props = provenance(SOURCE)
            candidate_props["information_classification"] = CLASS_INFERRED
            candidate_props["needs_review"] = True
            candidate_props["candidate_basis"] = "IDCrawl name match (unverified)"

            profiles = list(result.get("social_profiles") or []) + list(
                result.get("linkedin_profiles") or []
            )
            for profile in profiles:
                url = profile.get("url") or ""
                if not url:
                    continue
                acct = SocialAccount(
                    username=profile.get("handle") or "",
                    platform=profile.get("platform") or "",
                    profile_url=url,
                )
                attach_record_url(
                    acct, url, enricher="individual_to_idcrawl",
                    source=SOURCE,
                )
                for key, value in (
                    ("display_name", profile.get("display_name")),
                    ("candidate", True),
                    ("needs_review", True),
                    ("context", profile.get("context")),
                ):
                    if value:
                        try:
                            setattr(acct, key, value)
                        except Exception:
                            pass
                acct_key = f"account:{url}"
                if not tracker.node_seen(acct_key):
                    tracker.mark_node(acct_key)
                    self.create_node(stamp(acct, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(src_key, acct_key, "HAS_ACCOUNT"):
                    self.create_relationship(
                        individual, acct, "HAS_ACCOUNT", properties=candidate_props
                    )

            for handle in result.get("usernames") or []:
                user = Username(value=handle)
                attach_record_url(
                    user, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
                try:
                    user.candidate = True
                    user.needs_review = True
                except Exception:
                    pass
                user_key = f"username:{handle.lower()}"
                if not tracker.node_seen(user_key):
                    tracker.mark_node(user_key)
                    self.create_node(stamp(user, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(src_key, user_key, "HAS_USERNAME"):
                    self.create_relationship(
                        individual, user, "HAS_USERNAME", properties=candidate_props
                    )

            doc = Document(
                title=f"IDCrawl record: {chosen.get('name') or individual.full_name}",
                description=json.dumps({
                    "identity_verification": verification_summary(
                        result.get("verification")
                    ),
                    "match_score": chosen.get("score"),
                    "people_found": result.get("people_found"),
                    "background_records": len(result.get("background_records") or []),
                    "public_records_partial": result.get("public_records"),
                    "image_sources": result.get("image_sources"),
                    "social_profile_candidates": len(profiles),
                    "username_candidates": len(result.get("usernames") or []),
                }, indent=1, default=str)[:8000],
                doc_type="People Search Record",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="idcrawl",
                source_url=extraction.get("record_url") or result.get("search_url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
