"""Flowsint enricher: TruePeopleSearch person enrichment.

Input: an Individual (the investigation subject). Output: the same
Individual enriched with phones, emails, addresses, relatives, and
associates from TruePeopleSearch, via the host API bridge — only
when the host-side person-verification gate confirms the TPS
candidate is the correct person (name agreement + corroboration
against known subject facts, re-verified against the detail
page). Unverified or ambiguous candidates (match_status
"selection_required") write nothing; the rejection reasons are
logged for review.

Investigation-role rules: the Individual this enricher runs on is
marked primary_subject (the investigator explicitly chose to enrich
them). Relatives and associates are created as related people with
enrichment blocked — relationship evidence, not new targets.
"""

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual

from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    _set_prop,
    age_from_yyyy_mm,
    attach_record_url,
    born_to_yyyy_mm,
    extract_tps_url,
    fan_out_tps_person,
    graph_subject_facts,
    host_api_post,
    mark_subject,
    names_match,
    normalize_tps_url,
    note_direct_fetch,
    note_host_failure,
    record_url_from_result,
    reject_suspect_url,
    search_city_state,
    stamp,
    unverified_message,
    unverified_outcome,
    verification_ok,
    verification_summary,
    write_leads_document,
    individual_from_name_string,
    name_parts_for,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "truepeoplesearch"


@flowsint_enricher
class IndividualToTpsEnricher(Enricher):
    """[TPS] Takes an individual and searches TruePeopleSearch to enrich phones, emails, and addresses."""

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
                "description": "Location (City, State) to refine the TruePeopleSearch. E.g., 'Indianapolis, IN'.",
                "required": False,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_tps"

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
                parts = item.strip().split()
                if len(parts) >= 2:
                    # Shared parser: "Farrah L Johnson" must not
                    # become last_name="L Johnson".
                    cleaned.append(individual_from_name_string(item))
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[INDIVIDUAL_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(
        self,
        individual: Individual,
        location: Optional[str] = None,
        age: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Run the TPS lookup through the authenticated host API.

        The subject's age is passed through so the lookup can
        corroborate same-name candidates, and the full subject
        facts (graph locations, relatives, identifiers) drive the
        host-side person-verification gate.
        """
        city = ""
        state = ""
        if location:
            parts = [p.strip() for p in location.split(",")]
            if len(parts) >= 2:
                city = parts[0]
                state = parts[1]

        facts = graph_subject_facts(self, individual)
        if not city and not state:
            # Anchor-aware fallback: seed anchors / graph places
            # beat a name-only search (wrong-person pool).
            found_city, found_state = search_city_state(individual, facts)
            city = found_city or ""
            state = found_state or ""
        payload: Dict[str, Any] = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": city,
            "state": state,
            "age": age,
            "subject_facts": facts,
        }
        direct_url = extract_tps_url(individual)
        if direct_url:
            payload["detail_url"] = direct_url
            payload["direct_url"] = direct_url
        if not payload["first"] or not payload["last"]:
            # Repaired name parts: a glued middle initial must
            # never reach the host search as the surname.
            parts = name_parts_for(individual)
            payload["first"] = payload["first"] or parts["first"]
            payload["last"] = payload["last"] or parts["last"]

        if direct_url:
            Logger.info(
                self.sketch_id,
                {"message": f"[TPS] Using preserved profile URL for {payload['first']} {payload['last']}: {direct_url}"},
            )
        else:
            Logger.info(
                self.sketch_id,
                {"message": f"[TPS] Triggering TPS API for {payload['first']} {payload['last']}..."},
            )
        # TPS lookups run headful Chrome and can take over 2 minutes.
        status, data = host_api_post("/trigger-tps", payload, timeout=300)
        if status == 200:
            note_direct_fetch(self, data, source=SOURCE)
            # A verification block means the lookup ran and the
            # gate decided (possibly no_match with an explanatory
            # error string); return it so scan() can log the
            # rejection reasons instead of a bare failure.
            if data.get("error") and not data.get("verification"):
                Logger.error(self.sketch_id, {"message": f"[TPS] API returned error: {data['error']}"})
                return {"host_error": data.get("error"), "host_status": status}
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[TPS] API request failed with status {status}: {data.get('error', '')}"},
        )
        return {"host_error": data.get("error"), "host_status": status}

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Enrich individuals using TruePeopleSearch."""
        enriched_individuals: List[OutputType] = []
        self._extracted_data = []
        self._unverified_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue

            location_param = self.params.get("location") if self.params else None
            if not location_param:
                if individual.place_of_residence:
                    location_param = individual.place_of_residence
                elif individual.current_address and getattr(individual.current_address, "city", None) and getattr(individual.current_address, "state", None):
                    location_param = f"{individual.current_address.city}, {individual.current_address.state}"

            outcome = self.__run_tps_on_host(
                individual, location_param, age=getattr(individual, "age", None)
            )
            if outcome and "host_status" in outcome:
                # Host lookup failed: source unchecked, job ends
                # incomplete — never a silent "no match".
                note_host_failure(
                    self, "TPS", individual.full_name or "",
                    outcome.get("host_status"), outcome.get("host_error"),
                )
                enriched_individuals.append(individual)
                continue
            # Defense in depth: fan out only a verified selection.
            # match_found alone is not enough — the host must
            # report match_status "selected" with a verified
            # person-verification block.
            verified = bool(
                outcome
                and outcome.get("match_found")
                and outcome.get("match_status") == "selected"
                and verification_ok(outcome)
            )
            if not verified:
                if outcome and outcome.get("direct_fetch") and outcome.get("verification"):
                    # The stored record no longer verifies as this
                    # person: flag the URL suspect, persist the
                    # flag, and fan out nothing.
                    suspect_outcome = reject_suspect_url(
                        self, individual,
                        str(outcome.get("direct_url") or ""),
                        SOURCE, "TPS", outcome.get("verification"),
                    )
                    self._unverified_data.append({
                        "individual": individual,
                        "verification": outcome.get("verification"),
                        "job_outcome": suspect_outcome,
                        "leads_written": True,
                    })
                elif outcome and outcome.get("verification"):
                    Logger.info(
                        self.sketch_id,
                        {"message": unverified_message("TPS", individual.full_name or "", outcome)},
                    )
                    # Leads are evidence, not fan-out: postprocess
                    # records their scorecards on a Document and
                    # the job ends incomplete.
                    self._unverified_data.append({
                        "individual": individual,
                        "verification": outcome.get("verification"),
                    })
                else:
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[TPS] No match found for {individual.full_name}"},
                    )
                    # No verification block: fail closed — the run
                    # ends incomplete, never a silent success.
                    self._unverified_data.append({
                        "individual": individual,
                        "verification": (outcome or {}).get("verification"),
                    })
                enriched_individuals.append(individual)
                continue

            person_data = outcome.get("person", {})
            if not person_data:
                enriched_individuals.append(individual)
                continue

            resolved_url = normalize_tps_url(
                record_url_from_result(outcome)
                or outcome.get("detail_url")
                or person_data.get("detail_url")
            )
            if resolved_url:
                person_data.setdefault("detail_url", resolved_url)
                person_data.setdefault("record_url", resolved_url)
                _set_prop(individual, "tps_url", resolved_url)
                attach_record_url(
                    individual, resolved_url,
                    enricher="individual_to_tps", source=SOURCE,
                )

            # The investigator ran enrichment on this person: they are a
            # primary subject of the investigation.
            mark_subject(individual)

            # Birth date: TPS gives month + year only ("January 1956");
            # store as "YYYY-MM" and set age (from TPS, else computed).
            born = person_data.get("born")
            yyyy_mm = born_to_yyyy_mm(born) if born else None
            # Seed birth_date is authoritative; only fill it when
            # the seed has none (the graph layer enforces this too).
            if yyyy_mm and not individual.birth_date:
                individual.birth_date = yyyy_mm
            age_val = person_data.get("age")
            if age_val:
                try:
                    individual.age = int(age_val)
                except (TypeError, ValueError):
                    pass
            elif yyyy_mm:
                computed = age_from_yyyy_mm(yyyy_mm)
                if computed is not None:
                    individual.age = computed

            # Name-variant update: if TPS found a different (formal) name
            # than the seed (e.g. seed "Jim Behnke", found "James Behnke"),
            # update the seed node to the formal name and keep the seed
            # name as an alias instead of creating a duplicate node.
            # Investigator-seeded identity is never overwritten: the
            # found name becomes an alias and the graph layer records
            # the conflict as an observation (Farrah E overwrite,
            # 2026-12-02).
            found_name = (
                person_data.get("canonical_name")
                or person_data.get("name")
                or ""
            )
            seed_name = (individual.full_name or "").strip()
            investigator_seeded = "investigator_seed" in (
                getattr(individual, "sources", None) or []
            )
            if found_name and seed_name and not names_match(found_name, seed_name):
                if individual.aliases is None:
                    individual.aliases = []
                if investigator_seeded:
                    if found_name not in individual.aliases:
                        individual.aliases.append(found_name)
                else:
                    if seed_name not in individual.aliases:
                        individual.aliases.append(seed_name)
                    individual.full_name = found_name
                    parts = found_name.split()
                    if len(parts) >= 2:
                        individual.first_name = parts[0]
                        individual.last_name = parts[-1]
                        individual.middle_name = " ".join(parts[1:-1])
            if person_data.get("aliases"):
                if individual.aliases is None:
                    individual.aliases = []
                individual.aliases.extend(
                    [a for a in person_data["aliases"] if a not in individual.aliases]
                )

            # Audit trail: record how identity was verified.
            try:
                individual.identity_verification = json.dumps(
                    verification_summary(outcome.get("verification"))
                )
            except Exception:
                pass

            self._extracted_data.append(
                {
                    "individual": individual,
                    "tps_data": person_data,
                    "verification": outcome.get("verification"),
                    "match_status": outcome.get("match_status"),
                }
            )
            enriched_individuals.append(individual)

        return enriched_individuals

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create Neo4j nodes and relationships from the TPS extracted data."""
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]
            # Re-check the gate before any graph write: scan()
            # already filtered, but postprocess must never fan out
            # an unverified record.
            if extraction.get("match_status") != "selected" or not verification_ok(
                {"verification": extraction.get("verification")}
            ):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] Skipping unverified record for {individual.full_name}"},
                )
                continue

            self.create_node(stamp(individual, source=SOURCE))
            # Verified subject record: full fan-out, relatives are
            # family of an authorized subject.
            fan_out_tps_person(
                self,
                individual,
                tps_data,
                tracker,
                source=SOURCE,
                fan_out_level="full",
                subject_authorized=True,
            )

            self.log_graph_message(
                f"Processed TPS data for individual {individual.full_name}"
            )

        # Unverified subjects: record candidate scorecards as a
        # leads Document (no fan-out) and end the job incomplete
        # so the Review tab surfaces the leads instead of a
        # silent success.
        unverified_outcomes = []
        for entry in getattr(self, "_unverified_data", []):
            individual = entry["individual"]
            verification = entry.get("verification")
            if not entry.get("leads_written"):
                write_leads_document(self, individual, "TPS", SOURCE, verification)
            unverified_outcomes.append(
                entry.get("job_outcome")
                or unverified_outcome("TPS", individual.full_name or "", verification)
            )
        if unverified_outcomes:
            if len(unverified_outcomes) == 1 and not self._extracted_data:
                self._job_outcome = unverified_outcomes[0]
            else:
                self._job_outcome = {
                    "status": "incomplete",
                    "reason": "; ".join(o["reason"] for o in unverified_outcomes),
                    "sources_checked": ["TPS"],
                    "sources_unchecked": [],
                    "suggested_prerequisites": [],
                    "subjects": unverified_outcomes,
                }

        return results
