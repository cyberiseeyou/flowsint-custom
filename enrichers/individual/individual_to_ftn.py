"""Flowsint enricher: person search on FamilyTreeNow.

Input: an Individual node. Output: the enriched Individual plus the full
FTN fan-out — current + past addresses (Location), phone numbers (Phone),
and relatives/associates (Individual) — only when the host-side
person-verification gate confirms the FTN profile is the correct
person (name agreement + corroboration against known subject
facts, re-verified against the profile). Unverified or ambiguous
candidates write nothing; the rejection reasons are logged.

Calls the host API bridge (/trigger-ftn), which wraps ftn.py.

Investigation-role rules: the seed Individual (and its FTN profile,
linked SAME_AS) is the primary subject. Relatives and associates are
related people with enrichment blocked.
"""

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Location, Phone

from flowsint_enrichers.osint_common import (
    ROLE_ASSOCIATE,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    age_from_yyyy_mm,
    graph_subject_facts,
    host_api_post,
    mark_family,
    mark_related,
    mark_subject,
    names_match,
    person_key,
    provenance,
    stamp,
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
        """Split the Individual's name into first/middle/last."""
        first = (ind.first_name or "").strip()
        middle = (ind.middle_name or "").strip()
        last = (ind.last_name or "").strip()
        if not first and not last and ind.full_name:
            parts = ind.full_name.strip().split()
            if parts:
                first = parts[0]
                last = parts[-1] if len(parts) > 1 else ""
                if len(parts) > 2:
                    middle = " ".join(parts[1:-1])
        return {"first": first, "middle": middle, "last": last}

    def __run_on_host(self, ind: Individual) -> Optional[Dict[str, Any]]:
        """Call the host API FamilyTreeNow endpoint."""
        parts = self._name_parts(ind)
        if not parts["first"] or not parts["last"]:
            return None
        body: Dict[str, Any] = {
            "first": parts["first"],
            "middle": parts["middle"],
            "last": parts["last"],
            "citystatezip": (ind.place_of_residence or "").strip(),
            # Full subject facts (graph locations, relatives,
            # identifiers) drive the person-verification gate.
            "subject_facts": graph_subject_facts(self, ind),
        }
        if ind.age is not None:
            body["age"] = ind.age
        Logger.info(
            self.sketch_id,
            {"message": f"[FTN] Searching {parts['first']} {parts['last']}..."},
        )
        status, data = host_api_post("/trigger-ftn", body, timeout=300)
        if status == 200:
            if data.get("status") == "error":
                Logger.error(
                    self.sketch_id,
                    {"message": f"[FTN] API returned error: {data.get('error')}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[FTN] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    def _person_to_individual(self, person: Dict[str, Any]) -> Individual:
        """Build an Individual from an FTN person dict."""
        name = person.get("name") or ""
        ind = Individual.from_string(name) if name else Individual(full_name=name)
        if person.get("age"):
            try:
                ind.age = int(person["age"])
            except (TypeError, ValueError):
                pass
        # Birth date: FTN gives birth month + year; store as "YYYY-MM".
        born_month = person.get("birth_month")
        born_year = person.get("birth_year")
        if born_year:
            months = {
                "january": "01", "february": "02", "march": "03", "april": "04",
                "may": "05", "june": "06", "july": "07", "august": "08",
                "september": "09", "october": "10", "november": "11", "december": "12",
                "jan": "01", "feb": "02", "mar": "03", "apr": "04",
                "jun": "06", "jul": "07", "aug": "08", "sep": "09",
                "oct": "10", "nov": "11", "dec": "12",
            }
            mm = months.get(str(born_month).lower(), "") if born_month else ""
            ind.birth_date = f"{born_year}-{mm}" if mm else str(born_year)
            if not ind.age and mm:
                computed = age_from_yyyy_mm(ind.birth_date)
                if computed is not None:
                    ind.age = computed
        return ind

    def _addr_to_location(self, addr: Dict[str, Any]) -> Location:
        return Location(
            address=addr.get("street", ""),
            city=addr.get("city", ""),
            state=addr.get("state", ""),
            zip=addr.get("zip", ""),
            country="US",
        )

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search individuals on FamilyTreeNow."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for ind in data:
            outcome = self.__run_on_host(ind)
            if not outcome:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[FTN] No match for {ind.full_name or ind.first_name}"},
                )
                continue
            # Defense in depth: a "success" the verification gate
            # did not confirm must not fan out (no subject stamp,
            # no name rewrite, nothing for postprocess).
            if outcome.get("status") != "success" or not verification_ok(outcome):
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
            enriched_ind = self._person_to_individual(person)
            mark_subject(enriched_ind)
            # Name-variant update: if FTN found a different (formal) name
            # than the seed (e.g. seed "Jim Behnke", found "James Behnke"),
            # update the seed node to the formal name and keep the seed
            # name as an alias instead of creating a duplicate node.
            found_name = (person.get("name") or "").strip()
            seed_name = (ind.full_name or "").strip()
            if found_name and seed_name and not names_match(found_name, seed_name):
                if ind.aliases is None:
                    ind.aliases = []
                if seed_name not in ind.aliases:
                    ind.aliases.append(seed_name)
                ind.full_name = found_name
                parts = found_name.split()
                if len(parts) >= 2:
                    ind.first_name = parts[0]
                    ind.last_name = parts[-1]
                    ind.middle_name = " ".join(parts[1:-1])
            # Audit trail: record how identity was verified on the
            # enriched profile node.
            try:
                enriched_ind.identity_verification = json.dumps(
                    verification_summary(outcome.get("verification"))
                )
            except Exception:
                pass
            self._extracted_data.append(
                {
                    "individual": ind,
                    "enriched": enriched_ind,
                    "person": person,
                    "verification": outcome.get("verification"),
                }
            )
            enriched.append(stamp(enriched_ind, source=SOURCE))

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
            enriched = extraction["enriched"]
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
            self.create_node(stamp(enriched, source=SOURCE))
            src_key = person_key(
                enriched.full_name or "", getattr(enriched, "age", None)
            )
            seed_key = person_key(ind.full_name or "", getattr(ind, "age", None))
            if tracker.should_create_relationship(src_key, seed_key, "SAME_AS"):
                self.create_relationship(
                    enriched, ind, "SAME_AS", properties=prov
                )

            curr = person.get("current_address") or {}
            if curr.get("street"):
                loc = self._addr_to_location(curr)
                key = f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(loc, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "LIVES_AT"):
                    self.create_relationship(
                        enriched, loc, "LIVES_AT", properties=prov
                    )

            for addr in person.get("past_addresses", []):
                if not addr.get("street"):
                    continue
                loc = self._addr_to_location(addr)
                key = f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(loc, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "LIVED_AT"):
                    self.create_relationship(
                        enriched, loc, "LIVED_AT", properties=prov
                    )

            for phone_info in person.get("phones", []):
                num = phone_info.get("number")
                if not num:
                    continue
                key = f"phone:{num}"
                phone_obj = Phone(number=num)
                if not tracker.node_seen(key):
                    tracker.mark_node(key)
                    self.create_node(stamp(phone_obj, source=SOURCE))
                if tracker.should_create_relationship(src_key, key, "HAS_PHONE"):
                    self.create_relationship(
                        enriched, phone_obj, "HAS_PHONE", properties=prov
                    )

            for category, rel_type, is_family in [
                ("relatives", "RELATED_TO", True),
                ("associates", "ASSOCIATED_WITH", False),
            ]:
                for rel in person.get(category, []):
                    name = rel.get("name")
                    if not name:
                        continue
                    rel_ind = self._person_to_individual(rel)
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
                            enriched, rel_ind, rel_type, properties=prov
                        )

        return results
