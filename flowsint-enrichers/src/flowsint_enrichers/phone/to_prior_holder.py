"""Flowsint enricher: phone prior-holder co-residence flagger (T29).

Input: a Phone node. TruePeopleSearch reverse phone returns
every person associated with the number (current holder first,
prior/associated holders after). This enricher compares each
non-POI holder against the POI's graph footprint — shared
current/prior cities, appearance among the POI's relatives or
associates, or the POI named in the holder's relatives preview —
and flags possible connections as inferred, needs_review edges
plus a Document. Holders are reverse-lookup discoveries: they
stay restricted (related_person) until promoted.

Calls the Kali-local OSINT host API (/trigger-tps-phone).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    host_api_post,
    mark_related,
    names_match,
    person_key,
    provenance,
    stamp,
)
from flowsint_enrichers.report_builder import normalize_graph

API_PATH = "/trigger-tps-phone"
SOURCE = "prior-holder"


def _digits(value: str) -> str:
    """Digits-only form of a phone number (last 10)."""
    return re.sub(r"\D", "", value or "")[-10:]


def _place_key(city: str, state: str) -> str:
    """Normalized city/state key for overlap checks."""
    return f"{(city or '').strip().lower()}|{(state or '').strip().upper()}"


def _parse_place(text: str) -> str:
    """Normalize a 'City, ST' string to a place key."""
    m = re.match(r"^\s*(.+?),\s*([A-Za-z]{2})\s*$", text or "")
    if not m:
        return (text or "").strip().lower() + "|"
    return _place_key(m.group(1), m.group(2))


@flowsint_enricher
class PhoneToPriorHolderEnricher(Enricher):
    """[Prior Holders] Flag phone holders connected to the POI's places."""

    InputType = Phone
    OutputType = Document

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
        return "phone_to_prior_holder"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep phone inputs with a number."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str) and item.strip():
                cleaned.append(Phone(number=item.strip()))
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, Phone) and item.number:
                cleaned.append(item)
        return cleaned

    def _poi_context(self, phone: Phone) -> Dict[str, Any]:
        """Find the POI for this phone in the graph + their footprint."""
        context: Dict[str, Any] = {
            "poi": None, "poi_name": "", "places": set(),
            "streets": set(), "known_people": set(),
        }
        if not self._graph_service:
            return context
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Prior Holders] graph read failed: {exc}"})
            return context
        by_id = {n["id"]: n for n in nodes}
        target = _digits(phone.number or "")
        poi_id: Optional[str] = None
        for edge in edges:
            if edge["label"] != "HAS_PHONE":
                continue
            other = by_id.get(edge["target"])
            if other and "phone" in other["type"] and _digits(str(other["props"].get("number") or "")) == target:
                poi_id = edge["source"]
                break
        if not poi_id:
            return context
        poi = by_id.get(poi_id)
        if not poi:
            return context
        context["poi_name"] = str(poi["props"].get("full_name") or "")
        context["poi"] = Individual.from_string(context["poi_name"])
        for edge in edges:
            if edge["source"] != poi_id and edge["target"] != poi_id:
                continue
            other_id = edge["target"] if edge["source"] == poi_id else edge["source"]
            other = by_id.get(other_id)
            if not other:
                continue
            if "location" in other["type"]:
                context["places"].add(_place_key(
                    str(other["props"].get("city") or ""),
                    str(other["props"].get("state") or ""),
                ))
                street = str(other["props"].get("address") or "").strip().lower()
                if street:
                    context["streets"].add(street)
            elif "individual" in other["type"]:
                name = str(other["props"].get("full_name") or "").strip().lower()
                if name:
                    context["known_people"].add(name)
        return context

    def _connection_basis(
        self, candidate: Dict[str, Any], context: Dict[str, Any]
    ) -> List[str]:
        """Reasons this holder may connect to the POI (empty = none)."""
        reasons: List[str] = []
        places: Set[str] = context.get("places") or set()
        cand_places = {
            _place_key(candidate.get("current_city") or "", candidate.get("current_state") or "")
        }
        for prior in candidate.get("prior_locations") or []:
            cand_places.add(_parse_place(str(prior)))
        shared = {p for p in cand_places & places if p.strip("|")}
        if shared:
            pretty = ", ".join(
                f"{p.split('|')[0].title()}, {p.split('|')[1]}"
                for p in sorted(shared)
            )
            reasons.append(f"shared place(s) with POI: {pretty}")
        cand_name = str(candidate.get("name") or "").strip().lower()
        if cand_name and cand_name in (context.get("known_people") or set()):
            reasons.append("already in POI graph as relative/associate")
        poi_name = (context.get("poi_name") or "").lower()
        for rel in candidate.get("relatives_preview") or []:
            if poi_name and names_match(str(rel), context["poi_name"]):
                reasons.append("POI named in holder's relatives preview")
                break
        return reasons

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Flag prior/associated holders for each phone."""
        docs: List[OutputType] = []
        self._extracted_data = []
        for phone in data:
            number = (phone.number or "").strip()
            if not number:
                continue
            status, result = host_api_post(
                API_PATH, {"phone": number}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Prior Holders] failed for {number}: {result.get('error', status)}"},
                )
                continue
            candidates = result.get("candidates") or []
            if not candidates:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Prior Holders] No TPS holders for {number}"},
                )
                continue
            context = self._poi_context(phone)
            holders: List[Dict[str, Any]] = []
            for idx, cand in enumerate(candidates):
                name = str(cand.get("name") or "").strip()
                if not name:
                    continue
                if context["poi_name"] and names_match(name, context["poi_name"]):
                    continue  # the POI themself
                holders.append({
                    "candidate": cand,
                    "holder_kind": "current" if idx == 0 else "prior_or_associated",
                    "reasons": self._connection_basis(cand, context),
                })
            doc = Document(
                title=f"Phone holders: {number}",
                description=json.dumps({
                    "poi": context["poi_name"] or None,
                    "holders": [
                        {
                            "name": h["candidate"].get("name"),
                            "age": h["candidate"].get("age"),
                            "holder_kind": h["holder_kind"],
                            "current_city": h["candidate"].get("current_city"),
                            "current_state": h["candidate"].get("current_state"),
                            "prior_locations": h["candidate"].get("prior_locations"),
                            "connection_reasons": h["reasons"],
                        }
                        for h in holders
                    ],
                }, indent=1, default=str)[:8000],
                doc_type="Phone Holder Report",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="prior-holder",
            )
            self._extracted_data.append({
                "phone": phone, "holders": holders,
                "context": context, "doc": doc,
            })
            docs.append(doc)
            flagged = sum(1 for h in holders if h["reasons"])
            Logger.info(
                self.sketch_id,
                {"message": f"[Prior Holders] {number}: {len(holders)} holder(s), {flagged} flagged"},
            )
        return docs

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create restricted holder nodes + inferred connection edges."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            context = extraction["context"]
            doc = extraction["doc"]
            self.create_node(stamp(phone, source=SOURCE))
            phone_key = f"phone:{_digits(phone.number or '')}"
            poi = context.get("poi")
            poi_key = person_key(context.get("poi_name") or "", None)

            for holder in extraction["holders"]:
                cand = holder["candidate"]
                name = str(cand.get("name") or "").strip()
                person = Individual.from_string(name)
                if cand.get("age") is not None:
                    try:
                        person.age = int(cand["age"])
                    except (TypeError, ValueError):
                        pass
                try:
                    person.holder_kind = holder["holder_kind"]
                except Exception:
                    pass
                mark_related(person, ROLE_RELATED_PERSON)
                key = person_key(name, cand.get("age"))
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(person, source=SOURCE))
                if tracker.should_create_relationship(key, phone_key, "HAS_PHONE"):
                    props = provenance(SOURCE)
                    props["holder_kind"] = holder["holder_kind"]
                    self.create_relationship(person, phone, "HAS_PHONE", properties=props)
                if poi is not None and holder["reasons"]:
                    if tracker.should_create_relationship(poi_key, key, "POSSIBLE_CONNECTION"):
                        props = provenance(SOURCE)
                        props["information_classification"] = CLASS_INFERRED
                        props["needs_review"] = True
                        props["connection_basis"] = "; ".join(holder["reasons"])
                        props["via_phone"] = phone.number
                        self.create_relationship(
                            poi, person, "POSSIBLE_CONNECTION", properties=props
                        )

            doc_key = f"document:{doc.title}"
            if not tracker.node_seen(doc_key):
                tracker.mark_node(doc_key)
                self.create_node(stamp(doc, source=SOURCE))
            if tracker.should_create_relationship(phone_key, doc_key, "HAS_RECORD"):
                self.create_relationship(
                    phone, doc, "HAS_RECORD", properties=provenance(SOURCE)
                )
        return results
