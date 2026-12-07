"""Flowsint enricher: search-engine dork runner (T30).

Input: an Individual (primary subject or family member). Builds
dork targets from the graph — the subject's name plus linked
emails, phones, and usernames — runs templated queries across
DuckDuckGo/Bing/Google/Yandex from Mat's real Chrome, and stores
result pages as Website evidence nodes (FOUND_ON) with the query
and engine recorded. A Document summarizes the run including
per-engine blocks (captcha/consent walls are reported, not
hidden).

Calls the Kali-local OSINT host API (/trigger-dorks).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    mark_subject,
    provenance,
    stamp,
    variant_name_forms_for,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import find_anchor, normalize_graph

API_PATH = "/trigger-dorks"
SOURCE = "dork-runner"


@flowsint_enricher
class IndividualToDorksEnricher(Enricher):
    """[Dorks] Templated search-engine evidence sweep for a subject."""

    InputType = Individual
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
                "name": "engines",
                "type": "string",
                "description": "Comma-separated engines: duckduckgo,bing,google,yandex (blank = all)",
                "required": False,
                "default": "",
            },
            {
                "name": "max_dorks",
                "type": "number",
                "description": "Max templated queries per target",
                "required": False,
                "default": 3,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_dorks"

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

    def _targets_for(self, individual: Individual) -> List[Dict[str, str]]:
        """Build dork targets: name + graph-linked identifiers.

        Track J: every surname-variant name form (maiden/married
        names) is its own name target — pages indexed under the
        other surname are otherwise invisible to the sweep.
        """
        targets: List[Dict[str, str]] = []
        name = individual.full_name or ""
        if name:
            targets.append({"kind": "name", "target": name})
        for form in variant_name_forms_for(individual):
            if form and form.lower() != name.lower():
                targets.append({"kind": "name", "target": form})
        if not self._graph_service:
            return targets
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Dorks] graph read failed: {exc}"})
            return targets
        anchor = find_anchor(
            nodes, name,
            birth_date=individual.birth_date, age=individual.age,
        )
        if not anchor:
            return targets
        by_id = {n["id"]: n for n in nodes}
        for edge in edges:
            if edge["source"] != anchor["id"]:
                continue
            other = by_id.get(edge["target"])
            if not other:
                continue
            props = other["props"]
            if "email" in other["type"] and props.get("email"):
                targets.append({"kind": "email", "target": str(props["email"])})
            elif "phone" in other["type"] and props.get("number"):
                targets.append({"kind": "phone", "target": str(props["number"])})
            elif "username" in other["type"] and props.get("value"):
                targets.append({"kind": "username", "target": str(props["value"])})
            elif "location" in other["type"] and props.get("address"):
                addr = ", ".join(
                    str(props.get(k)) for k in ("address", "city", "state")
                    if props.get(k)
                )
                targets.append({"kind": "address", "target": addr})
        # Dedupe, cap at 8 targets to bound runtime.
        seen: set = set()
        deduped: List[Dict[str, str]] = []
        for t in targets:
            key = (t["kind"], t["target"].lower())
            if key not in seen:
                seen.add(key)
                deduped.append(t)
        return deduped[:8]

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Run dorks for each authorized individual."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        engines: Optional[List[str]] = None
        max_dorks = 3
        if self.params:
            raw = str(self.params.get("engines") or "").strip()
            if raw:
                engines = [e.strip().lower() for e in raw.split(",") if e.strip()]
            try:
                max_dorks = int(self.params.get("max_dorks") or 3)
            except (TypeError, ValueError):
                max_dorks = 3
        for individual in data:
            targets = self._targets_for(individual)
            if not targets:
                continue
            payload = {
                "targets": targets,
                "engines": engines,
                "max_dorks_per_target": max_dorks,
            }
            status, result = host_api_post(API_PATH, payload, timeout=900)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Dorks] failed for {individual.full_name}: {result.get('error', status)}"},
                )
                continue
            mark_subject(individual)
            sites: List[Website] = []
            for hit in result.get("results") or []:
                url = str(hit.get("url") or "")
                if not url:
                    continue
                site = Website(url=url)
                for key in ("title", "snippet", "engine", "query",
                            "target_kind", "target"):
                    if hit.get(key):
                        try:
                            setattr(site, key, hit[key])
                        except Exception:
                            pass
                sites.append(site)
            Logger.info(
                self.sketch_id,
                {"message": f"[Dorks] {individual.full_name}: {len(sites)} result(s) from {result.get('queries_run')} queries; errors={result.get('errors')}"},
            )
            self._extracted_data.append({
                "individual": individual, "sites": sites,
                "result": result, "targets": targets,
            })
            enriched.extend(sites)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create Website evidence nodes + the run Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"
            for site in extraction["sites"]:
                site_key = f"website:{site.url}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(src_key, site_key, "FOUND_ON"):
                    props = provenance(SOURCE)
                    props["engine"] = getattr(site, "engine", "") or ""
                    props["query"] = getattr(site, "query", "") or ""
                    self.create_relationship(
                        individual, site, "FOUND_ON", properties=props
                    )
            doc = Document(
                title=f"Dork sweep: {individual.full_name}",
                description=json.dumps({
                    "targets": extraction["targets"],
                    "queries_run": result.get("queries_run"),
                    "results": len(extraction["sites"]),
                    "engine_errors": result.get("errors"),
                }, indent=1, default=str)[:8000],
                doc_type="Search Evidence",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="dork-runner",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
