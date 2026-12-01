"""Flowsint enricher: Find a Grave memorial + family extraction (T20).

Input: an Individual (primary subject or family member). Searches
Find a Grave for the person's memorial; on a confident match, writes
birth/death data onto the subject, creates the cemetery Location,
fans out stated family links (parents/spouse/children/siblings) as
unrestricted family members, stores memorial photos for the photo
collector, and parses the memorial biography as an obituary (T144)
for survivor relationships.

Calls the Kali-local OSINT host API (/trigger-findagrave), which
drives Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    RelationshipTracker,
    fan_out_family,
    fan_out_obituary,
    host_api_post,
    mark_subject,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed

API_PATH = "/trigger-findagrave"
SOURCE = "findagrave"


def _year_of(value: Optional[str]) -> Optional[int]:
    """Extract a 4-digit year from a date string, if present."""
    if not value:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


@flowsint_enricher
class IndividualToFindAGraveEnricher(Enricher):
    """[Find a Grave] Memorial, cemetery, family links, and obituary survivors."""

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
                "name": "location",
                "type": "string",
                "description": "Optional place filter (city/state) for the memorial search",
                "required": False,
                "default": "",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_findagrave"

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

    def _run_on_host(self, individual: Individual) -> Optional[Dict[str, Any]]:
        """Call the host API Find a Grave endpoint."""
        first = individual.first_name or ""
        last = individual.last_name or ""
        if not (first and last) and individual.full_name:
            parts = individual.full_name.split()
            if len(parts) >= 2:
                first, last = parts[0], parts[-1]
        if not (first and last):
            return None
        location = ""
        if self.params:
            location = str(self.params.get("location") or "")
        if not location and individual.place_of_residence:
            location = individual.place_of_residence
        payload = {
            "first": first,
            "last": last,
            "birth_year": _year_of(individual.birth_date),
            "death_year": _year_of(getattr(individual, "death_date", None)),
            "location": location or None,
        }
        Logger.info(
            self.sketch_id,
            {"message": f"[Find a Grave] Searching memorial for {first} {last}..."},
        )
        status, data = host_api_post(API_PATH, payload, timeout=300)
        if status == 200:
            if data.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Find a Grave] API error: {data['error']}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[Find a Grave] API failed {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search Find a Grave for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for individual in data:
            outcome = self._run_on_host(individual)
            if not outcome or not outcome.get("chosen"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Find a Grave] No confident memorial for {individual.full_name}"},
                )
                enriched.append(individual)
                continue
            memorial = outcome["chosen"]
            mark_subject(individual)
            if memorial.get("birth_date") and not individual.birth_date:
                individual.birth_date = memorial["birth_date"][:7]
            if memorial.get("death_date"):
                individual.death_date = memorial["death_date"]
                individual.is_deceased = True
            if memorial.get("death_place"):
                individual.death_place = memorial["death_place"]
            if memorial.get("birth_place"):
                individual.birth_place = memorial["birth_place"]
            photos = memorial.get("photos") or []
            if photos:
                try:
                    individual.photo_url = photos[0]
                except Exception:
                    pass
            self._extracted_data.append({
                "individual": individual,
                "memorial": memorial,
                "candidates": outcome.get("candidates") or [],
                "obituary": outcome.get("obituary") or {},
            })
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write memorial, cemetery, family, and obituary data to the graph."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            memorial = extraction["memorial"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"

            cemetery = memorial.get("cemetery") or {}
            if cemetery.get("name"):
                loc = Location(
                    address=cemetery["name"], city="", state="", zip="",
                    country="US",
                )
                loc_key = f"cemetery:{cemetery.get('cemetery_id') or cemetery['name']}"
                if not tracker.node_seen(loc_key):
                    tracker.mark_node(loc_key)
                    self.create_node(stamp(loc, source=SOURCE))
                if tracker.should_create_relationship(src_key, loc_key, "BURIED_AT"):
                    self.create_relationship(
                        individual, loc, "BURIED_AT", properties=provenance(SOURCE)
                    )

            people: List[Dict[str, Any]] = []
            for group, members in (memorial.get("family") or {}).items():
                for member in members:
                    entry = dict(member)
                    entry["relationship"] = group
                    people.append(entry)
            fan_out_family(self, individual, people, SOURCE, tracker)

            obituary = extraction.get("obituary") or {}
            if obituary.get("survivors") or obituary.get("predeceased"):
                fan_out_obituary(
                    self, obituary, SOURCE, tracker,
                    poi=individual,
                    poi_relationships=obituary.get("poi_relationships"),
                )

            doc = Document(
                title=f"Find a Grave memorial: {memorial.get('name') or individual.full_name}",
                description=(
                    (memorial.get("bio_text") or "")[:8000]
                    + "\n\n---\nMemorial: "
                    + str(memorial.get("url") or "")
                    + f"\nMatch score: {memorial.get('score')}"
                    + f"\nCandidates considered: {len(extraction.get('candidates') or [])}"
                    + "\nFamily counts: "
                    + json.dumps({
                        k: len(v) for k, v in (memorial.get("family") or {}).items()
                    })
                ),
                doc_type="Memorial",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="findagrave",
                source_url=memorial.get("url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_MEMORIAL", properties=provenance(SOURCE)
            )
        return results
