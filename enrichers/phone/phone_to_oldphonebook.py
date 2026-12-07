"""Flowsint enricher: historic landline holders (T161).

Input: a Phone node. Reconstructs who held the number, at what
address, in what year — the Old Phone Book evidence (1994–2014
white-pages listings). oldphonebook.com is defunct, so the host
scraper rebuilds listings from Wayback, the LOC telephone
directory collection, and archive.org directories
(/trigger-oldphonebook).

Temporal discipline (Mat, 2026-12-01): a historic listing is
temporal evidence, not a connection. Each listing produces a
Location node with a dated period; the holder gets an annotated
HAS_PHONE edge carrying a temporal-relevance verdict against
the subject (overlap / no_overlap / unknown with basis) and a
LIVED_AT edge for the listing year. Holders matching an
existing Individual corroborate that person's timeline; new
holder names become restricted related_person nodes — no
fan-out, no person-person edge. A 2005 listing at an address
the subject occupied in 2005 corroborates; a 1998 holder
elsewhere is a prior-holder note.

When no archive returns a listing, the job closes INCOMPLETE
naming the sources checked and the defunct-site status.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers import temporal_relevance as tr
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    mark_related,
    names_match,
    place_key,
    provenance,
    set_node_prop,
    stamp,
)
from flowsint_enrichers.report_builder import normalize_graph

API_PATH = "/trigger-oldphonebook"
SOURCE = "oldphonebook"


def _digits(value: str) -> str:
    """Digits-only form of a phone number (last 10)."""
    return re.sub(r"\D", "", value or "")[-10:]


def _listing_period(year: Optional[int]) -> tr.Period:
    """Month-precision period covering a listing year."""
    if not year:
        return tr.Period()
    return tr.Period(
        start=tr.month_index(year, 1),
        end=tr.month_index(year, 12),
        current=False,
    )


@flowsint_enricher
class PhoneToOldphonebookEnricher(Enricher):
    """[Old Phone Book] Historic landline holders by year."""

    InputType = Phone
    OutputType = Phone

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
        return "phone_to_oldphonebook"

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
            if isinstance(item, Phone) and item.number:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, str) and item.strip():
                cleaned.append(Phone(number=item.strip()))
        return cleaned

    def _graph_context(self, phone: Phone) -> Dict[str, Any]:
        """Subject context: POI, residence periods, known individuals."""
        context: Dict[str, Any] = {
            "poi_name": "",
            "poi_phone_last_reported": None,
            "poi_phone_current": False,
            "residence_periods": [],
            "individuals": {},  # normalized name -> full name
            "city_hint": "",
            "state_hint": "",
        }
        if not self._graph_service:
            return context
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(
                self.sketch_id,
                {"message": f"[OldPhoneBook] graph read failed: {exc}"},
            )
            return context
        by_id = {n["id"]: n for n in nodes}
        for node in nodes:
            if "individual" in node["type"]:
                full_name = str(node["props"].get("full_name") or "").strip()
                if full_name:
                    context["individuals"][full_name.lower()] = full_name
        target = _digits(phone.number or "")
        poi_candidates: List[Tuple[int, str, Dict[str, Any]]] = []
        for edge in edges:
            if edge["label"] != "HAS_PHONE":
                continue
            other = by_id.get(edge["target"])
            if not other or "phone" not in other["type"]:
                continue
            if _digits(str(other["props"].get("number") or "")) != target:
                continue
            source_node = by_id.get(edge["source"]) or {}
            if "individual" not in str(source_node.get("type") or ""):
                continue
            role = str(
                (source_node.get("props") or {}).get("investigation_role") or ""
            )
            rank = {"primary_subject": 0, "family_member": 1}.get(role, 2)
            poi_candidates.append((rank, edge["source"], edge))
        if not poi_candidates:
            return context
        poi_candidates.sort(key=lambda item: item[0])
        poi_id = poi_candidates[0][1]
        poi_edge_props = (
            poi_candidates[0][2].get("properties")
            or poi_candidates[0][2].get("props")
            or {}
        )
        context["poi_phone_last_reported"] = poi_edge_props.get("last_reported")
        context["poi_phone_current"] = bool(poi_edge_props.get("is_current"))
        poi = by_id.get(poi_id) or {}
        context["poi_name"] = str((poi.get("props") or {}).get("full_name") or "")
        for edge in edges:
            if edge["source"] != poi_id and edge["target"] != poi_id:
                continue
            other_id = edge["target"] if edge["source"] == poi_id else edge["source"]
            other = by_id.get(other_id)
            if not other or "location" not in other["type"]:
                continue
            city = str(other["props"].get("city") or "")
            state = str(other["props"].get("state") or "")
            key = place_key(city, state)
            if edge["label"] in ("LIVES_AT", "LIVED_AT") and key:
                edge_props = edge.get("properties") or edge.get("props") or {}
                context["residence_periods"].append((
                    key,
                    tr.Period(
                        start=tr.parse_month(edge_props.get("valid_from")),
                        end=tr.parse_month(edge_props.get("valid_until")),
                        current=bool(
                            edge_props.get("is_current")
                            or edge["label"] == "LIVES_AT"
                        ),
                    ),
                ))
                if not context["city_hint"] and city:
                    context["city_hint"] = city
                    context["state_hint"] = state
        return context

    def _holder_verdict(
        self, context: Dict[str, Any], listing: Dict[str, Any]
    ) -> Dict[str, str]:
        """Temporal verdict for one historic holder vs the subject."""
        year = listing.get("year")
        phone_verdict, phone_basis = tr.phone_tenure_verdict(
            context.get("poi_phone_last_reported"),
            f"{year}-12" if year else None,
            holder_current=False,
            subject_current=bool(context.get("poi_phone_current")),
        )
        holder_periods = [(
            place_key(listing.get("city"), listing.get("state")),
            _listing_period(year),
        )]
        residence_verdict, residence_basis = tr.residence_overlap_verdict(
            context.get("residence_periods") or [], holder_periods
        )
        return tr.holder_verdict(
            phone_verdict, phone_basis, residence_verdict, residence_basis
        )

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Fetch historic listings for each phone through the host API."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        for phone in data:
            context = self._graph_context(phone)
            status, result = host_api_post(
                API_PATH,
                {
                    "phone": phone.number,
                    "city": context.get("city_hint") or "",
                    "state": context.get("state_hint") or "",
                },
                timeout=900,
            )
            if status != 200:
                failures.append(
                    f"{phone.number}: host historic lookup failed (status {status})"
                )
                enriched.append(phone)
                continue
            listings = result.get("listings") or []
            set_node_prop(
                phone, "oldphonebook_checked_at",
                datetime.now(timezone.utc).isoformat(),
            )
            if listings:
                years = sorted({
                    listing.get("year") for listing in listings
                    if listing.get("year")
                })
                set_node_prop(
                    phone, "historic_listing_years",
                    ", ".join(str(y) for y in years),
                )
                set_node_prop(
                    phone, "historic_holders",
                    "; ".join(
                        f"{listing.get('name')} ({listing.get('year')})"
                        for listing in listings[:10]
                    ),
                )
            else:
                sources = ", ".join(result.get("sources_checked") or ["none"])
                failures.append(
                    f"{phone.number}: no historic listings found "
                    f"(sources checked: {sources}; "
                    "oldphonebook.com defunct — see Document)"
                )
            self._extracted_data.append({
                "phone": phone, "result": result, "context": context,
            })
            enriched.append(phone)
        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "historic holder lookup incomplete: " + "; ".join(failures),
                "sources_checked": [
                    "oldphonebook_wayback",
                    "loc_telephone_directories",
                    "archive_org_directories",
                ],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write listings as dated Locations + annotated holder edges."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            result = extraction["result"]
            context = extraction["context"]
            self.create_node(stamp(phone, source=SOURCE))
            listings = result.get("listings") or []
            for listing in listings:
                self._write_listing(phone, listing, context, tracker)
            doc = Document(
                title=f"Historic landline listings: {phone.number}",
                description=(
                    (result.get("site_status") or "")
                    + f"\n\nListings found: {len(listings)}.\n\n"
                    + json.dumps(result, indent=1, default=str)[:7000]
                ),
                doc_type="Historic Phone Listings",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="oldphonebook",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                phone, doc, "HAS_HISTORIC_LISTINGS", properties=provenance(SOURCE)
            )
        return results

    def _write_listing(
        self,
        phone: Phone,
        listing: Dict[str, Any],
        context: Dict[str, Any],
        tracker: RelationshipTracker,
    ) -> None:
        """Persist one listing: Location + holder edges with verdict."""
        year = listing.get("year")
        period = _listing_period(year)
        location = Location(
            address=listing.get("address") or "",
            city=listing.get("city") or "",
            country="US",
            zip=listing.get("zip") or "",
        )
        if listing.get("state"):
            set_node_prop(location, "state", listing["state"])
        set_node_prop(location, "listing_year", year)
        set_node_prop(location, "historic_listing", True)
        if listing.get("raw_line"):
            set_node_prop(location, "listing_raw_line", listing["raw_line"][:500])
        loc_key = (
            f"location:{(listing.get('address') or '').lower()}:"
            f"{(listing.get('city') or '').lower()}:{year}"
        )
        if not tracker.node_seen(loc_key):
            tracker.mark_node(loc_key)
            self.create_node(stamp(
                location, source=listing.get("source") or SOURCE,
                source_reported_at=f"{year}-01-01" if year else None,
            ))

        holder_name = (listing.get("name") or "").strip()
        if not holder_name:
            return
        verdict = self._holder_verdict(context, listing)
        known = context.get("individuals") or {}
        matched_name = None
        for normalized_name, full_name in known.items():
            if names_match(holder_name, full_name) or (
                set(re.findall(r"[a-z]+", holder_name.lower()))
                == set(re.findall(r"[a-z]+", normalized_name))
            ):
                matched_name = full_name
                break
        holder = Individual.from_string(matched_name or holder_name)
        if not matched_name:
            mark_related(holder)
        set_node_prop(holder, "holder_kind", "historic_listing")
        set_node_prop(holder, "temporal_relevance", verdict["verdict"])
        set_node_prop(holder, "temporal_basis", verdict["basis"])
        holder_key = f"person:{holder_name.lower()}"
        if not tracker.node_seen(holder_key):
            tracker.mark_node(holder_key)
            self.create_node(stamp(
                holder, source=listing.get("source") or SOURCE,
                source_reported_at=f"{year}-01-01" if year else None,
            ))

        edge_props = provenance(listing.get("source") or SOURCE)
        edge_props.update({
            "holder_kind": "historic_listing",
            "listing_year": year,
            "valid_from": tr.format_month_index(period.start),
            "valid_until": tr.format_month_index(period.end),
            "is_current": False,
            "temporal_relevance": verdict["verdict"],
            "temporal_basis": verdict["basis"],
            "corroborates_existing": bool(matched_name),
        })
        if tracker.should_create_relationship(holder_key, f"phone:{_digits(phone.number or '')}", "HAS_PHONE"):
            self.create_relationship(holder, phone, "HAS_PHONE", properties=edge_props)
        if tracker.should_create_relationship(holder_key, loc_key, "LIVED_AT"):
            self.create_relationship(holder, location, "LIVED_AT", properties=edge_props)
