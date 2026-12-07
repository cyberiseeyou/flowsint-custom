"""Flowsint enricher: gift registries (T155).

Input: an Individual (primary subject or family member). Searches
The Knot (wedding registries) and The Bump (baby registries) by
name. A registry is a partner/maiden-name lead (Bazzell ch. 10):
it names the co-registrant, the wedding or due date, and often
the event city/state.

Fan-out discipline (namesakes are the norm — a common name
returns dozens to hundreds of registries): only registries the
host-side corroboration confirms (name agreement PLUS state or
city match, or a partner matching a known relative) fan out.
A corroborated registry creates the partner as a restricted
related Individual with a RELATED_TO edge flagged inferred +
needs_review and cited registry evidence — a registry alone
never asserts a spouse as fact — plus a Gift Registry Document
carrying the event date/location and registry URL. Wedding or
baby observations also land as subject properties for the
dossier/timeline. Uncorroborated same-name registries are
recorded in one review Document with their rejection reasons;
an honest no-match still records the sources checked.

Calls the Kali-local OSINT host API (/trigger-registries),
which drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    graph_subject_facts,
    host_api_post,
    mark_related,
    name_parts_for,
    note_direct_fetch,
    provenance,
    reject_suspect_url,
    residence_city_state,
    search_city_state,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-registries"
SOURCE = "registries"
ROLE_PARTNER = "registry_partner"


def _registry_location(registry: Dict[str, Any]) -> str:
    """Human-readable registry location from scraper fields."""
    raw = str(registry.get("location_raw") or "").strip()
    if raw and raw != "-":
        return raw
    city = str(registry.get("location_city") or "").strip()
    state = str(registry.get("location_state") or "").strip()
    return ", ".join(part for part in (city, state) if part)


@flowsint_enricher
class IndividualToRegistriesEnricher(Enricher):
    """[Gift Registries] The Knot + The Bump partner/event leads."""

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
        return "individual_to_registries"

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
        """Search The Knot + The Bump for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            parts = name_parts_for(individual)
            first, last = parts["first"], parts["last"]
            if not (first and last):
                enriched.append(individual)
                continue
            facts = graph_subject_facts(self, individual)
            city, state = search_city_state(individual, facts)
            stored_url = direct_url_for(
                individual,
                enricher="individual_to_registries",
                source=SOURCE,
            )
            payload = {
                "first": first,
                "last": last,
                "city": city,
                "state": state,
                "subject_facts": facts,
            }
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=420)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Gift Registries] failed for {first} {last}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            note_direct_fetch(self, result, source=SOURCE)
            corroborated = [
                r for r in result.get("registries") or []
                if r.get("corroborated")
            ]
            if result.get("direct_fetch"):
                verdict = result.get("direct_verdict") or {}
                direct_url = str(
                    result.get("direct_url") or stored_url or ""
                )
                if verdict.get("fetch_failed"):
                    # Fetch failure is not a contradiction: record
                    # the attempt, flag nothing suspect.
                    self._job_outcome = {
                        "status": "incomplete",
                        "reason": (
                            f"Gift registries direct fetch of "
                            f"{direct_url} for {first} {last} failed: "
                            f"{result.get('error') or 'fetch failed'}"
                        ),
                        "sources_checked": ["Gift registries"],
                        "sources_unchecked": [],
                        "suggested_prerequisites": [],
                        "direct_fetch": True,
                        "direct_url": direct_url,
                    }
                    enriched.append(individual)
                    continue
                if not corroborated:
                    verification = result.get("verification") or {
                        "detail_verdict": verdict,
                        "candidate_verdicts": [{
                            "reasons": list(verdict.get("reasons") or []),
                            "rejects": [
                                "direct registry failed corroboration"
                            ],
                        }],
                    }
                    self._job_outcome = reject_suspect_url(
                        self, individual, direct_url, SOURCE,
                        "Gift registries", verification,
                    )
                    enriched.append(individual)
                    continue
            uncorroborated = [
                r for r in result.get("registries") or []
                if not r.get("corroborated")
            ]
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Gift Registries] {first} {last}: "
                    f"{result.get('knot_count')} Knot + "
                    f"{result.get('bump_count')} Bump matches, "
                    f"{len(corroborated)} corroborated"
                )},
            )
            self._extracted_data.append({
                "individual": individual,
                "corroborated": corroborated,
                "uncorroborated": uncorroborated,
                "knot_count": result.get("knot_count"),
                "bump_count": result.get("bump_count"),
                "knot_search_url": result.get("knot_search_url"),
                "bump_search_url": result.get("bump_search_url"),
                "source_errors": result.get("source_errors") or {},
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Fan out corroborated registries; review-document the rest."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            src_key = f"person:{(individual.full_name or '').lower()}:"
            observations: List[Dict[str, Any]] = []

            for registry in extraction["corroborated"]:
                partner_name = registry.get("partner_name") or ""
                event_date = registry.get("event_date")
                registry_type = registry.get("registry_type") or ""
                observations.append({
                    "registry_type": registry_type,
                    "partner": partner_name,
                    "event_date": event_date,
                    "event_location": _registry_location(registry),
                    "registry_url": registry.get("registry_url"),
                })
                if partner_name:
                    partner = Individual.from_string(partner_name)
                    mark_related(partner, ROLE_PARTNER)
                    attach_record_url(
                        partner, registry.get("registry_url"),
                        source=SOURCE, own_record=False,
                    )
                    key = f"person:{partner_name.lower()}:"
                    if not tracker.node_seen(key):
                        tracker.mark_node(key)
                        self.create_node(stamp(partner, source=SOURCE))
                    if tracker.should_create_relationship(
                        src_key, key, "RELATED_TO"
                    ):
                        props = provenance(SOURCE)
                        props["information_classification"] = CLASS_INFERRED
                        props["needs_review"] = True
                        props["relationship"] = (
                            "spouse (candidate)"
                            if registry_type == "wedding"
                            else "co-parent (candidate)"
                        )
                        props["relationship_basis"] = "inferred"
                        props["inference_basis"] = (
                            f"{registry.get('source')} {registry_type} "
                            f"registry lists {partner_name} as "
                            f"{'co-registrant' if registry.get('subject_role') == 'registrant' else 'registrant'}"
                            + (
                                f"; event date {event_date}"
                                if event_date else ""
                            )
                            + (
                                f"; location {registry.get('location')}"
                                if _registry_location(registry) else ""
                            )
                        )
                        self.create_relationship(
                            individual, partner, "RELATED_TO",
                            properties=props,
                        )
                self._registry_document(individual, registry)

            # Subject observations for dossier/timeline consumption.
            weddings = [
                o for o in observations if o["registry_type"] == "wedding"
            ]
            babies = [
                o for o in observations if o["registry_type"] == "baby"
            ]
            changed = False
            if weddings:
                best = weddings[0]
                if best.get("event_date"):
                    individual.wedding_date = best["event_date"]
                    changed = True
                if best.get("partner"):
                    individual.registry_partner = best["partner"]
                    changed = True
            if babies and babies[0].get("event_date"):
                individual.baby_due_date = babies[0]["event_date"]
                changed = True
            if changed:
                self.create_node(stamp(individual, source=SOURCE))
            for registry in extraction["corroborated"]:
                attach_record_url(
                    individual, registry.get("registry_url"),
                    enricher="individual_to_registries", source=SOURCE,
                )
            if extraction["corroborated"]:
                self.create_node(stamp(individual, source=SOURCE))

            if extraction["uncorroborated"]:
                leads = extraction["uncorroborated"][:25]
                doc = Document(
                    title=(
                        f"Gift registry leads (uncorroborated): "
                        f"{individual.full_name}"
                    ),
                    description=json.dumps({
                        "note": "Same-name registries that failed "
                        "corroboration (no state/city match and no "
                        "partner matching a known relative). Recorded "
                        "as leads for investigator review; nothing "
                        "was graphed from them.",
                        "total_uncorroborated": len(extraction["uncorroborated"]),
                        "leads": [
                            {
                                "source": r.get("source"),
                                "registry_type": r.get("registry_type"),
                                "registrant": r.get("registrant"),
                                "co_registrant": r.get("co_registrant"),
                                "event_date": r.get("event_date"),
                                "location": _registry_location(r),
                                "registry_url": r.get("registry_url"),
                                "reasons": r.get("corroboration_reasons"),
                            }
                            for r in leads
                        ],
                    }, indent=1, default=str)[:8000],
                    doc_type="Gift Registry Review",
                    created_date=datetime.now(timezone.utc).isoformat(),
                    author="registries",
                    source_url=extraction.get("knot_search_url"),
                )
                self.create_node(stamp(doc, source=SOURCE))
                self.create_relationship(
                    individual, doc, "HAS_RECORD",
                    properties=provenance(SOURCE),
                )

            if not extraction["corroborated"] and not extraction["uncorroborated"]:
                doc = Document(
                    title=f"Gift registry search: {individual.full_name}",
                    description=json.dumps({
                        "note": "No gift registries found for this "
                        "name on either source at search time.",
                        "sources_checked": [
                            {
                                "source": "theknot",
                                "matches": extraction.get("knot_count"),
                                "search_url": extraction.get("knot_search_url"),
                            },
                            {
                                "source": "thebump",
                                "matches": extraction.get("bump_count"),
                                "search_url": extraction.get("bump_search_url"),
                            },
                        ],
                        "source_errors": extraction.get("source_errors"),
                    }, indent=1, default=str)[:8000],
                    doc_type="Gift Registry",
                    created_date=datetime.now(timezone.utc).isoformat(),
                    author="registries",
                    source_url=extraction.get("knot_search_url"),
                )
                self.create_node(stamp(doc, source=SOURCE))
                self.create_relationship(
                    individual, doc, "HAS_RECORD",
                    properties=provenance(SOURCE),
                )
        return results

    def _registry_document(
        self, individual: Individual, registry: Dict[str, Any]
    ) -> None:
        """Record one corroborated registry as a Document."""
        registry_type = registry.get("registry_type") or "gift"
        event_label = (
            "Wedding" if registry_type == "wedding"
            else "Baby due" if registry_type == "baby"
            else "Gift"
        )
        title_bits = [
            f"{event_label} registry: {registry.get('registrant')}"
        ]
        if registry.get("co_registrant"):
            title_bits.append(f"& {registry['co_registrant']}")
        if registry.get("event_date"):
            title_bits.append(str(registry["event_date"]))
        doc = Document(
            title=" ".join(title_bits),
            description=json.dumps({
                "registry_type": registry_type,
                "source": registry.get("source"),
                "registrant": registry.get("registrant"),
                "co_registrant": registry.get("co_registrant"),
                "subject_role": registry.get("subject_role"),
                "event_date": registry.get("event_date"),
                "event_location": _registry_location(registry),
                "state": registry.get("location_state"),
                "website_url": registry.get("website_url"),
                "registry_url": registry.get("registry_url"),
                "corroboration": registry.get("corroboration_reasons"),
                "note": "Registry evidence is a partner lead, not "
                "proof of marriage/parentage; the partner edge is "
                "flagged inferred for investigator confirmation "
                "(marriage license / MyCase remain authoritative).",
            }, indent=1, default=str)[:8000],
            doc_type="Gift Registry",
            created_date=datetime.now(timezone.utc).isoformat(),
            author="registries",
            source_url=registry.get("registry_url")
            or registry.get("website_url"),
        )
        self.create_node(stamp(doc, source=SOURCE))
        self.create_relationship(
            individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
        )
