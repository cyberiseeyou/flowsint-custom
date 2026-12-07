"""Flowsint enricher: Legacy obituary aggregator (T145).

Input: an Individual (primary subject or family member). Searches
Legacy.com for the person's obituary (and, through the POI-relative
labels, obituaries that name the POI as a survivor), stores the
obituary text as a Document, and fans the parsed family structure
into the graph: the deceased and every survivor/predeceased
relative become unrestricted family members, with inferred edges
flagged for review. Truncated newspaper obituaries are kept and
flagged — the snippet often still names survivors.

Calls the Kali-local OSINT host API (/trigger-legacy), which runs
the Legacy search and the T144 obituary parser.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    fan_out_obituary,
    graph_subject_facts,
    host_api_post,
    mark_subject,
    name_parts_for,
    note_direct_fetch,
    provenance,
    record_url_from_result,
    reject_suspect_url,
    residence_city_state,
    search_city_state,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-legacy"
SOURCE = "legacy"


@flowsint_enricher
class IndividualToLegacyEnricher(Enricher):
    """[Legacy] Find obituaries and fan out the family structure."""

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
        return [
            {
                "name": "death_year",
                "type": "number",
                "description": "Known death year to sharpen matching (0 = unknown)",
                "required": False,
                "default": 0,
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_legacy"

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
        """Search Legacy for each authorized individual's obituary."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        death_year = 0
        if self.params:
            try:
                death_year = int(self.params.get("death_year") or 0)
            except (TypeError, ValueError):
                death_year = 0
        for individual in data:
            parts = name_parts_for(individual)
            first, last = parts["first"], parts["last"]
            if not (first and last):
                enriched.append(individual)
                continue
            city, state = search_city_state(
                individual, graph_subject_facts(self, individual)
            )
            birth_year = None
            if individual.birth_date:
                digits = "".join(
                    ch for ch in str(individual.birth_date) if ch.isdigit())
                birth_year = int(digits[:4]) if len(digits) >= 4 else None
            payload = {
                "first": first, "last": last,
                "full_name": individual.full_name or parts["full"],
                "aliases": parts["variants"],
                "city": city, "state": state,
                "birth_year": birth_year,
                "death_year": death_year or None,
                "poi_name": individual.full_name or f"{first} {last}",
                # Track J: surname variants ride in subject_facts
                # so obituary search tests maiden/married names.
                "subject_facts": graph_subject_facts(self, individual),
            }
            stored_url = direct_url_for(
                individual, enricher="individual_to_legacy", source=SOURCE
            )
            if stored_url:
                payload["direct_url"] = stored_url
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Legacy] failed for {first} {last}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            note_direct_fetch(self, result, source=SOURCE)
            chosen = result.get("chosen")
            if result.get("direct_fetch") and not chosen:
                # The stored obituary no longer corroborates:
                # flag the URL suspect, graph nothing.
                self._job_outcome = reject_suspect_url(
                    self, individual,
                    str(result.get("direct_url") or ""),
                    SOURCE, "Legacy", None,
                )
                enriched.append(individual)
                continue
            if not chosen:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Legacy] No confident obituary for {first} {last} ({len(result.get('candidates') or [])} candidates)"},
                )
                # Record the negative check so downstream photo
                # collection knows the memorial source was checked.
                self._extracted_data.append({
                    "individual": individual,
                    "result": result,
                    "checked_no_match": True,
                })
                enriched.append(individual)
                continue
            mark_subject(individual)
            record_url = record_url_from_result(result) or chosen.get("url")
            if record_url:
                attach_record_url(
                    individual, record_url,
                    enricher="individual_to_legacy", source=SOURCE,
                )
            # Fill vital facts the obituary states and the graph
            # does not yet hold (never overwrite known values).
            detail = chosen.get("detail") or {}
            if detail.get("birth_date"):
                current_birth = str(individual.birth_date or "")
                detail_birth = str(detail["birth_date"])
                if not current_birth or (
                    len(detail_birth) > len(current_birth)
                    and detail_birth.startswith(current_birth)
                ):
                    try:
                        individual.birth_date = detail_birth
                    except Exception:
                        pass
            if detail.get("death_date") and not getattr(individual, "death_date", None):
                try:
                    individual.death_date = detail["death_date"]
                    individual.is_deceased = True
                except Exception:
                    pass
            chosen_name = str(detail.get("name") or chosen.get("name") or "")
            if chosen_name:
                c_parts = name_parts_for({"full_name": chosen_name})
                if c_parts["last"] and individual.last_name != c_parts["last"]:
                    try:
                        individual.last_name = c_parts["last"]
                    except Exception:
                        pass
                if c_parts["middles"] and not getattr(individual, "middle_name", None):
                    try:
                        individual.middle_name = " ".join(
                            m.title() if len(m) > 1 else m.upper()
                            for m in c_parts["middles"]
                        )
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
        """Store the obituary Document and fan out the family."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            if extraction.get("checked_no_match"):
                doc = Document(
                    title=(
                        f"Legacy check: {individual.full_name} "
                        "— no confident obituary"
                    ),
                    description=(
                        "Legacy.com was searched and no obituary "
                        "met the confidence threshold. "
                        f"Candidates considered: "
                        f"{len(result.get('candidates') or [])}."
                    ),
                    doc_type="legacy_check",
                    created_date=datetime.now(timezone.utc).isoformat(),
                    author="legacy",
                )
                self.create_node(stamp(doc, source=SOURCE))
                self.create_relationship(
                    individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
                )
                continue
            chosen = result.get("chosen") or {}
            detail = chosen.get("detail") or {}
            self.create_node(stamp(individual, source=SOURCE))

            obituary_text = (
                detail.get("obituary_text") or chosen.get("snippet") or ""
            )
            doc = Document(
                title=f"Obituary: {detail.get('name') or chosen.get('name') or individual.full_name}",
                description=obituary_text[:12000],
                doc_type="Obituary",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="legacy",
                source_url=extraction.get("record_url") or chosen.get("url"),
            )
            try:
                doc.truncated = bool(detail.get("truncated"))
                doc.death_date = detail.get("death_date") or chosen.get("death_date") or ""
                doc.funeral_home = detail.get("funeral_home") or ""
                doc.match_score = chosen.get("score")
            except Exception:
                pass
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_OBITUARY", properties=provenance(SOURCE)
            )

            parsed = result.get("obituary") or {}
            if parsed.get("deceased") or parsed.get("survivors"):
                outcome = fan_out_obituary(
                    self, parsed, SOURCE, tracker,
                    poi=individual,
                    poi_relationships=result.get("poi_relationships"),
                    record_url=extraction.get("record_url"),
                    enricher_name="individual_to_legacy",
                )
                deceased = outcome.get("deceased")
                if deceased is not None:
                    self.create_relationship(
                        doc, deceased, "DOCUMENTS", properties=provenance(SOURCE)
                    )
            Logger.info(
                self.sketch_id,
                {"message": f"[Legacy] Obituary stored for {individual.full_name} (truncated={bool(detail.get('truncated'))})"},
            )
        return results
