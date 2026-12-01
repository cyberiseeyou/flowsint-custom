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

Temporal relevance: a shared number only implies a possible
connection when the two holdings overlap in time. Each holder
gets a temporal verdict (see temporal_relevance.py) from the
POI's reported residence periods in shared places; candidate
cards carry no holder tenure dates, so phone-tenure analysis
runs in phone_to_tps, which fetches the selected holder's
detail. A holder proven non-overlapping earns no
POSSIBLE_CONNECTION edge — number reuse is annotated, not
treated as a connection.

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
from flowsint_enrichers import temporal_relevance as tr
from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    host_api_post,
    mark_related,
    names_match,
    person_key,
    place_key,
    provenance,
    set_node_prop,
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
    """Normalize a 'City, ST' or 'City ST' string to a place key."""
    m = re.match(r"^\s*(.+?)[,\s]+([A-Za-z]{2})\s*$", text or "")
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
            "residence_periods": [], "phone_last_reported": None,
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
        # The POI is the subject-side owner of the number. Several
        # people may hold HAS_PHONE edges to it (holders included);
        # prefer primary_subject, then family_member, then first.
        poi_candidates: List[Tuple[int, str, Dict[str, Any]]] = []
        for edge in edges:
            if edge["label"] != "HAS_PHONE":
                continue
            other = by_id.get(edge["target"])
            if other and "phone" in other["type"] and _digits(str(other["props"].get("number") or "")) == target:
                source_node = by_id.get(edge["source"]) or {}
                role = str(
                    (source_node.get("props") or {}).get("investigation_role") or ""
                )
                rank = {"primary_subject": 0, "family_member": 1}.get(role, 2)
                poi_candidates.append((rank, edge["source"], edge))
        poi_id: Optional[str] = None
        if poi_candidates:
            poi_candidates.sort(key=lambda item: item[0])
            poi_id = poi_candidates[0][1]
            context["phone_last_reported"] = (
                poi_candidates[0][2].get("properties")
                or poi_candidates[0][2].get("props")
                or {}
            ).get("last_reported")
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
                key = place_key(
                    str(other["props"].get("city") or ""),
                    str(other["props"].get("state") or ""),
                )
                context["places"].add(_place_key(
                    str(other["props"].get("city") or ""),
                    str(other["props"].get("state") or ""),
                ))
                street = str(other["props"].get("address") or "").strip().lower()
                if street:
                    context["streets"].add(street)
                if edge["label"] in ("LIVES_AT", "LIVED_AT") and key:
                    edge_props = edge.get("properties") or edge.get("props") or {}
                    context["residence_periods"].append(
                        (
                            key,
                            tr.Period(
                                start=tr.parse_month(edge_props.get("valid_from")),
                                end=tr.parse_month(edge_props.get("valid_until")),
                                current=bool(
                                    edge_props.get("is_current")
                                    or edge["label"] == "LIVES_AT"
                                ),
                            ),
                        )
                    )
            elif "individual" in other["type"]:
                name = str(other["props"].get("full_name") or "").strip().lower()
                if name:
                    context["known_people"].add(name)
        return context

    def _existing_detail_verdicts(self) -> Dict[str, str]:
        """Temporal verdicts already on graph holder nodes.

        phone_to_tps computes verdicts from the holder's full TPS
        detail (tenure dates, residence periods). This enricher
        works from candidate cards, which carry neither, so a
        detail-based verdict already in the graph outranks the
        candidate-level one computed here.
        """
        verdicts: Dict[str, str] = {}
        if not self._graph_service:
            return verdicts
        try:
            nodes, _edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception:  # noqa: BLE001
            return verdicts
        for node in nodes:
            if "individual" not in str(node.get("type") or ""):
                continue
            props = node.get("props") or {}
            verdict = props.get("temporal_relevance")
            basis = str(props.get("temporal_basis") or "")
            name = str(props.get("full_name") or "").strip().lower()
            # Candidate-card verdicts (this enricher's own earlier
            # output) are not detail-based and must not block a
            # later detail verdict from phone_to_tps.
            if verdict and name and "candidate card" not in basis:
                verdicts[name] = str(verdict)
        return verdicts

    def _holder_periods(
        self, candidate: Dict[str, Any]
    ) -> List[Any]:
        """Holder residence periods from candidate-card places.

        Candidate cards carry places without dates: the current
        city is a current period, prior cities are unknown-bound
        periods. Timing verdicts therefore stay honest about what
        the card cannot prove.
        """
        periods: List[Any] = []
        current_key = place_key(
            candidate.get("current_city"), candidate.get("current_state")
        )
        if current_key:
            periods.append((current_key, tr.Period(current=True)))
        for prior in candidate.get("prior_locations") or []:
            m = re.match(r"^\s*(.+?)[,\s]+([A-Za-z]{2})\s*$", str(prior))
            if m:
                periods.append((place_key(m.group(1), m.group(2)), tr.Period()))
        return periods

    def _connection_basis(
        self, candidate: Dict[str, Any], context: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Connection reasons + temporal verdict for one holder.

        Returns ``{"reasons": [...], "verdict": ..., "basis": ...}``.
        Direct reasons (known people, relatives preview) stand on
        their own; a shared place only supports a connection when
        residence periods overlap or timing is unknown -- proven
        disjoint periods make the holder non-overlapping.
        """
        reasons: List[str] = []
        places: Set[str] = context.get("places") or set()
        cand_places = {
            _place_key(candidate.get("current_city") or "", candidate.get("current_state") or "")
        }
        for prior in candidate.get("prior_locations") or []:
            cand_places.add(_parse_place(str(prior)))
        shared = {p for p in cand_places & places if p.strip("|")}
        residence_verdict, residence_basis = tr.residence_overlap_verdict(
            context.get("residence_periods") or [],
            self._holder_periods(candidate),
        )
        if shared:
            pretty = ", ".join(
                f"{p.split('|')[0].title()}, {p.split('|')[1]}"
                for p in sorted(shared)
            )
            if residence_verdict == tr.VERDICT_OVERLAP:
                reasons.append(
                    f"shared place(s) with overlapping residence: {pretty}"
                )
            elif residence_verdict == tr.VERDICT_UNKNOWN:
                reasons.append(
                    f"shared place(s) with POI (timing unknown): {pretty}"
                )
        direct: List[str] = []
        cand_name = str(candidate.get("name") or "").strip().lower()
        if cand_name and cand_name in (context.get("known_people") or set()):
            direct.append("already in POI graph as relative/associate")
        poi_name = (context.get("poi_name") or "").lower()
        for rel in candidate.get("relatives_preview") or []:
            if poi_name and names_match(str(rel), context["poi_name"]):
                direct.append("POI named in holder's relatives preview")
                break
        reasons.extend(direct)
        verdict = tr.holder_verdict(
            tr.VERDICT_UNKNOWN,
            "holder tenure dates not on candidate card",
            residence_verdict,
            residence_basis,
            direct_reasons=direct,
        )
        return {
            "reasons": reasons,
            "verdict": verdict["verdict"],
            "basis": verdict["basis"],
        }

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
            detail_verdicts = self._existing_detail_verdicts()
            holders: List[Dict[str, Any]] = []
            for idx, cand in enumerate(candidates):
                name = str(cand.get("name") or "").strip()
                if not name:
                    continue
                if context["poi_name"] and names_match(name, context["poi_name"]):
                    continue  # the POI themself
                basis = self._connection_basis(cand, context)
                detail_verdict = detail_verdicts.get(name.strip().lower())
                holders.append({
                    "candidate": cand,
                    "holder_kind": "current" if idx == 0 else "prior_or_associated",
                    "reasons": basis["reasons"],
                    "verdict": basis["verdict"],
                    "basis": basis["basis"],
                    "detail_verdict": detail_verdict,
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
                            "temporal_relevance": h["verdict"],
                            "temporal_basis": h["basis"],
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
                set_node_prop(person, "holder_kind", holder["holder_kind"])
                # A detail-based verdict from phone_to_tps outranks
                # this candidate-level one; never overwrite it.
                if not holder.get("detail_verdict"):
                    set_node_prop(person, "temporal_relevance", holder["verdict"])
                    set_node_prop(person, "temporal_basis", holder["basis"])
                mark_related(person, ROLE_RELATED_PERSON)
                key = person_key(name, cand.get("age"))
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(person, source=SOURCE))
                if tracker.should_create_relationship(key, phone_key, "HAS_PHONE"):
                    props = provenance(SOURCE)
                    props["holder_kind"] = holder["holder_kind"]
                    if not holder.get("detail_verdict"):
                        props["temporal_relevance"] = holder["verdict"]
                    self.create_relationship(person, phone, "HAS_PHONE", properties=props)
                # Non-overlapping holders are number reuse, not a
                # connection: annotate only, no possible-connection edge.
                effective_verdict = holder.get("detail_verdict") or holder["verdict"]
                if (
                    poi is not None
                    and holder["reasons"]
                    and effective_verdict != tr.VERDICT_NO_OVERLAP
                ):
                    if tracker.should_create_relationship(poi_key, key, "POSSIBLE_CONNECTION"):
                        props = provenance(SOURCE)
                        props["information_classification"] = CLASS_INFERRED
                        props["needs_review"] = True
                        props["connection_basis"] = "; ".join(holder["reasons"])
                        props["temporal_relevance"] = effective_verdict
                        props["temporal_basis"] = holder["basis"]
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
