"""Flowsint enricher: person search on FamilyTreeNow.

Input: an Individual node. Output: the enriched Individual plus the full
FTN fan-out — current + past addresses (Location), phone numbers (Phone),
and relatives/associates (Individual) — only when the host-side
person-verification gate confirms the FTN profile is the correct
person (name agreement + corroboration against known subject
facts, re-verified against the profile). Unverified or ambiguous
candidates write nothing; the rejection reasons are logged.

Calls the host API bridge (/trigger-ftn), which wraps ftn.py.

Investigation-role rules: the seed Individual is the primary
subject and the verified FTN profile folds onto it (no duplicate
profile node). Relatives are family members; associates are
related people with enrichment blocked.
"""

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Phone

from flowsint_enrichers.osint_common import (
    apply_found_name,
    ROLE_ASSOCIATE,
    RelationshipTracker,
    age_from_yyyy_mm,
    attach_record_url,
    birth_date_from_parts,
    merge_birth_date_into,
    normalize_birth_date,
    direct_url_for,
    graph_subject_facts,
    host_api_post,
    mark_family,
    mark_related,
    mark_subject,
    name_parts_for,
    names_match,
    note_direct_fetch,
    note_host_failure,
    note_unverified,
    person_key,
    provenance,
    reconcile_partials_with_graph,
    record_url_from_result,
    reject_suspect_url,
    search_city_state,
    set_node_prop,
    stamp,
    write_address_reconciled,
    unverified_message,
    verification_ok,
    verification_summary,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "familytreenow"


@flowsint_enricher
class IndividualToFtnEnricher(Enricher):
    """[FamilyTreeNow] Takes a person and finds their FTN profile data."""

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
        return "individual_to_ftn"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue

            if isinstance(item, str):
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[FTN] The input type did not match."},
            )
        return cleaned

    def _name_parts(self, ind: Individual) -> Dict[str, str]:
        """Split the Individual's name into first/middle/last.

        Delegates to name_parts_for so the bad surname shape
        ("A Labaume") searches under the real surname.
        """
        parts = name_parts_for(ind)
        return {
            "first": parts["first"],
            "middle": " ".join(
                m.title() if len(m) > 1 else m.upper()
                for m in parts.get("middles") or []
            ),
            "last": parts["last"],
        }

    def __run_on_host(self, ind: Individual) -> Optional[Dict[str, Any]]:
        """Call the host API FamilyTreeNow endpoint."""
        parts = self._name_parts(ind)
        if not parts["first"] or not parts["last"]:
            return None
        facts = graph_subject_facts(self, ind)
        city, state = search_city_state(ind, facts)
        citystatezip = (ind.place_of_residence or "").strip()
        if city and state:
            # City AND state from seed anchors / known addresses
            # (Track I1) beat a bare residence string.
            citystatezip = f"{city}, {state}"
        body: Dict[str, Any] = {
            "first": parts["first"],
            "middle": parts["middle"],
            "last": parts["last"],
            "citystatezip": citystatezip,
            # Full subject facts (graph locations, relatives,
            # identifiers) drive the person-verification gate.
            "subject_facts": facts,
        }
        stored_url = direct_url_for(
            ind, enricher="individual_to_ftn", source=SOURCE
        )
        if stored_url:
            body["direct_url"] = stored_url
        if ind.age is not None:
            body["age"] = ind.age
        Logger.info(
            self.sketch_id,
            {"message": f"[FTN] Searching {parts['first']} {parts['last']}..."},
        )
        status, data = host_api_post("/trigger-ftn", body, timeout=300)
        if status == 200:
            note_direct_fetch(self, data, source=SOURCE)
            if data.get("status") == "error":
                Logger.error(
                    self.sketch_id,
                    {"message": f"[FTN] API returned error: {data.get('error')}"},
                )
                return {"host_error": data.get("error"), "host_status": status}
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[FTN] API request failed with status {status}: {data.get('error', '')}"},
        )
        return {"host_error": data.get("error"), "host_status": status}

    def _person_to_individual(self, person: Dict[str, Any]) -> Individual:
        """Build an Individual from an FTN person dict."""
        name = person.get("name") or ""
        ind = Individual.from_string(name) if name else Individual(full_name=name)
        if person.get("age"):
            try:
                ind.age = int(person["age"])
            except (TypeError, ValueError):
                pass
        # Birth date: FTN gives birth month + year today
        # ("YYYY-MM"); compose YYYY-MM-DD when the source ever
        # prints a day, and stay partial otherwise — precision
        # is never fabricated (Mat 2026-12-19).
        composed = birth_date_from_parts(
            person.get("birth_year"),
            person.get("birth_month"),
            person.get("birth_day"),
        ) or normalize_birth_date(person.get("birth_date"))
        if composed:
            ind.birth_date = composed
            if not ind.age and len(composed) >= 7:
                computed = age_from_yyyy_mm(composed[:7])
                if computed is not None:
                    ind.age = computed
        return ind

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search individuals on FamilyTreeNow."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for ind in data:
            outcome = self.__run_on_host(ind)
            if outcome and "host_status" in outcome:
                note_host_failure(
                    self, "FTN", ind.full_name or ind.first_name or "",
                    outcome.get("host_status"), outcome.get("host_error"),
                )
                continue
            if not outcome:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[FTN] No match for {ind.full_name or ind.first_name}"},
                )
                note_unverified(
                    self, ind, "FTN", SOURCE, None,
                )
                continue
            # Defense in depth: a "success" the verification gate
            # did not confirm must not fan out (no subject stamp,
            # no name rewrite, nothing for postprocess).
            if outcome.get("status") != "success" or not verification_ok(outcome):
                if outcome.get("direct_fetch") and outcome.get("verification"):
                    self._job_outcome = reject_suspect_url(
                        self, ind,
                        str(outcome.get("direct_url") or ""),
                        SOURCE, "FTN", outcome.get("verification"),
                    )
                else:
                    note_unverified(
                        self, ind, "FTN", SOURCE,
                        outcome.get("verification"),
                    )
                if outcome.get("status") == "no_verified_match" or outcome.get("verification"):
                    Logger.info(
                        self.sketch_id,
                        {"message": unverified_message("FTN", ind.full_name or ind.first_name or "", outcome)},
                    )
                else:
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[FTN] No match for {ind.full_name or ind.first_name}"},
                    )
                continue
            person = outcome.get("person", {})
            if not person:
                continue
            # The seed is the subject; its FTN profile is the same person.
            mark_subject(ind)
            record_url = record_url_from_result(outcome) or (
                person.get("url") if isinstance(person, dict) else None
            )
            if record_url:
                attach_record_url(
                    ind, record_url,
                    enricher="individual_to_ftn", source=SOURCE,
                )
            # The gate verified this profile AS the seed subject,
            # so its facts fold onto the subject node (Track K
            # variant-first doctrine): no duplicate "enriched"
            # person under the record's surname form.
            profile_ind = self._person_to_individual(person)
            if profile_ind.age and not ind.age:
                ind.age = profile_ind.age
            if profile_ind.birth_date:
                # Precision upgrade, not fill-only: seed "1963"
                # + FTN "1963-11" extends to "1963-11"; a
                # conflict records seed_conflicts, never
                # overwrites (Mat 2026-12-19).
                merge_birth_date_into(
                    ind, profile_ind.birth_date, source=SOURCE
                )
            found_name = (person.get("name") or "").strip()
            seed_name = (ind.full_name or "").strip()
            if ind.aliases is None:
                ind.aliases = []
            # Associated names + the profile's own name form are
            # aliases of the subject, never separate people.
            for alias in [found_name, *(person.get("aliases") or [])]:
                alias = str(alias or "").strip()
                if alias and alias != seed_name and alias not in ind.aliases:
                    ind.aliases.append(alias)
            # Middle name from the fullest name form seen
            # ("Nickole" beats the initial "N").
            from flowsint_types.name_normalization import (
                parse_person_name as _parse_mid,
            )

            middles = [
                _parse_mid(full_name=str(c or ""))["middle_name"]
                for c in [found_name, *(person.get("aliases") or [])]
                if len(str(c or "").split()) >= 3
            ]
            if middles:
                fullest = max(middles, key=len)
                if len(fullest) > len(ind.middle_name or ""):
                    ind.middle_name = fullest
            # Rename only for same-surname formal expansion
            # (seed "Jim Behnke", found "James Behnke"): a
            # variant surname is an alias, never a rename.
            if found_name and seed_name and not names_match(found_name, seed_name):
                # Parsed surnames: a suffix is never the
                # surname on either side of the comparison.
                from flowsint_types.name_normalization import (
                    parse_person_name as _parse_name,
                )

                found_last = _parse_name(full_name=found_name)["last_name"]
                seed_last = _parse_name(full_name=seed_name)["last_name"]
                same_surname = (
                    bool(found_last) and bool(seed_last)
                    and found_last.lower() == seed_last.lower()
                )
                if same_surname:
                    if seed_name not in ind.aliases:
                        ind.aliases.append(seed_name)
                    apply_found_name(ind, found_name)
            # Audit trail: record how identity was verified.
            try:
                ind.identity_verification = json.dumps(
                    verification_summary(outcome.get("verification"))
                )
            except Exception:
                pass
            self._extracted_data.append(
                {
                    "individual": ind,
                    "person": person,
                    "record_url": record_url,
                    "verification": outcome.get("verification"),
                }
            )
            enriched.append(stamp(ind, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the FTN fan-out: addresses, phones, relatives, associates.

        Nodes dedupe by key; relationships dedupe by (source, target,
        type) — a person who is a relative of one subject and an
        associate of another keeps both edges.
        """
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        prov = provenance(SOURCE)
        for extraction in self._extracted_data:
            ind = extraction["individual"]
            person = extraction["person"]
            # Re-check the gate before any graph write: scan()
            # already filtered, but postprocess must never fan out
            # an unverified profile.
            if not verification_ok({"verification": extraction.get("verification")}):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[FTN] Skipping unverified profile for {ind.full_name}"},
                )
                continue

            self.create_node(stamp(ind, source=SOURCE))
            reconcile_partials_with_graph(self, ind, SOURCE)
            src_key = person_key(
                ind.full_name or "", getattr(ind, "age", None)
            )

            # Track I4: reconciled writes against the subject's
            # known addresses, with the reported residence
            # period on the edge and county/property facts on
            # the Location (mirrors the TPS fan-out).
            from flowsint_enrichers import temporal_relevance as _tr

            def _period_props(addr: Dict[str, Any], current: bool) -> Dict[str, Any]:
                props: Dict[str, Any] = {}
                if current:
                    props["is_current"] = True
                raw = str(addr.get("date_range") or "").strip()
                period = _tr.period_from_reported(raw)
                valid_from = _tr.format_month_index(period.start)
                valid_until = _tr.format_month_index(period.end)
                if valid_from:
                    props["valid_from"] = valid_from
                if valid_until:
                    props["valid_until"] = valid_until
                if raw:
                    props["reported_period_raw"] = raw
                return props

            def _location_props(addr: Dict[str, Any]) -> Dict[str, Any]:
                props: Dict[str, Any] = {}
                if addr.get("county"):
                    props["county"] = str(addr["county"])
                if addr.get("property"):
                    props["property_summary"] = str(addr["property"])
                record = addr.get("property_record") or {}
                for key, value in record.items():
                    if value not in (None, ""):
                        props[f"property_{key}"] = str(value)
                return props

            curr = person.get("current_address") or {}
            if curr.get("street"):
                _outcome, loc = write_address_reconciled(
                    self, ind, curr, "LIVES_AT", SOURCE, tracker,
                    edge_props=_period_props(curr, current=True),
                    extra_node_props=_location_props(curr),
                    src_key=src_key,
                    record_url=extraction.get("record_url"),
                )
                ind.current_address = loc

            for addr in person.get("past_addresses", []):
                if not addr.get("street"):
                    continue
                _outcome, loc = write_address_reconciled(
                    self, ind, addr, "LIVED_AT", SOURCE, tracker,
                    edge_props=_period_props(addr, current=False),
                    extra_node_props=_location_props(addr),
                    src_key=src_key,
                    record_url=extraction.get("record_url"),
                )

            for phone_info in person.get("phones", []):
                num = phone_info.get("number")
                if not num:
                    continue
                key = f"phone:{num}"
                phone_obj = Phone(
                    number=num,
                    carrier=(phone_info.get("carrier") or None),
                )
                if phone_info.get("type"):
                    set_node_prop(
                        phone_obj, "line_type", str(phone_info["type"])
                    )
                attach_record_url(
                    phone_obj, extraction.get("record_url"),
                    source=SOURCE, own_record=False,
                )
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(phone_obj, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "HAS_PHONE"):
                    phone_props = provenance(SOURCE)
                    last_reported = phone_info.get("last_reported")
                    if last_reported:
                        normalized = _tr.format_month_index(
                            _tr.parse_month(last_reported)
                        )
                        phone_props["last_reported"] = (
                            normalized or str(last_reported)
                        )
                    if phone_info.get("is_primary"):
                        phone_props["possible_primary"] = True
                    self.create_relationship(
                        ind, phone_obj, "HAS_PHONE", properties=phone_props
                    )
                if not ind.phone_numbers:
                    ind.phone_numbers = []
                if phone_obj not in ind.phone_numbers:
                    ind.phone_numbers.append(phone_obj)

            for category, rel_type, is_family in [
                ("relatives", "RELATED_TO", True),
                ("associates", "ASSOCIATED_WITH", False),
            ]:
                for rel in person.get(category, []):
                    name = rel.get("name")
                    if not name:
                        continue
                    rel_ind = self._person_to_individual(rel)
                    if rel.get("url"):
                        # The relative's own FTN profile: a later
                        # FTN run on them direct-fetches it.
                        attach_record_url(
                            rel_ind, rel["url"],
                            enricher="individual_to_ftn", source=SOURCE,
                        )
                    else:
                        attach_record_url(
                            rel_ind, extraction.get("record_url"),
                            source=SOURCE, own_record=False,
                        )
                    if is_family:
                        mark_family(rel_ind)
                    else:
                        mark_related(rel_ind, ROLE_ASSOCIATE)
                    key = person_key(name, getattr(rel_ind, "age", None))
                    if not tracker.node_seen(key):
                        tracker.mark_node(key)
                        self.create_node(stamp(rel_ind, source=SOURCE))
                    if tracker.should_create_relationship(src_key, key, rel_type):
                        self.create_relationship(
                            ind, rel_ind, rel_type, properties=prov
                        )

        return results
