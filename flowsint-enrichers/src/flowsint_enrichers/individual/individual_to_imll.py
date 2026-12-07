"""Flowsint enricher: Indiana marriage-license search.

Input: an Individual (the investigation subject). Output: License
nodes for the subject's marriage licenses, the spouse as a related
person (enrichment blocked), and the officiant as an organization
contact. The MARRIED_TO edge carries the license date as its
source-reported date.

Calls the host API bridge (/trigger-imll).
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, License

from flowsint_enrichers.osint_common import (
    ROLE_ORGANIZATION_CONTACT,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    host_api_post,
    mark_family,
    mark_related,
    mark_subject,
    note_direct_fetch,
    person_key,
    provenance,
    reject_suspect_url,
    set_legal_name,
    stamp,
    individual_from_name_string,
    name_parts_for,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "indiana_marriage_licenses"


def _normalize_name(name: str) -> str:
    """Normalize a person name for comparison.

    The MLPL source returns names as "LAST, FIRST M." while Flowsint
    individuals carry "First M. Last". This folds both to the same
    lowercase "first last" form so the subject can be told apart from
    the spouse. Returns "" for an empty name.
    """
    name = (name or "").strip().lower()
    if not name:
        return ""
    if "," in name:
        last, _, rest = name.partition(",")
        rest = rest.strip()
        parts = rest.split()
        first = parts[0] if parts else ""
        middle = parts[1] if len(parts) > 1 else ""
        out = " ".join(p for p in (first, middle, last.strip()) if p)
        return out
    return " ".join(name.replace(".", "").split())


def _display_name(name: str) -> str:
    """Convert an MLPL "LAST, FIRST M." name to "First M. Last" display form."""
    normalized = _normalize_name(name)
    return normalized.title() if normalized else (name or "").strip()


@flowsint_enricher
class IndividualToIMLLEnricher(Enricher):
    """[Indiana Marriage] Takes an individual and searches Indiana Marriage Licenses."""

    InputType = Individual
    OutputType = License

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
        return "individual_to_imll"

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
            Logger.error(self.sketch_id, {"message": "[INDIVIDUAL_TO_IMLL] The input type did not match."})
        return cleaned

    def __run_on_host(self, individual: Individual) -> Optional[Dict[str, Any]]:
        payload = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": "",
            "state": "",
        }
        if not payload["first"] or not payload["last"]:
            # Repaired name parts: a glued middle initial must
            # never reach the host search as the surname.
            parts = name_parts_for(individual)
            payload["first"] = payload["first"] or parts["first"]
            payload["last"] = payload["last"] or parts["last"]

        stored_url = direct_url_for(
            individual, enricher="individual_to_imll", source=SOURCE
        )
        if stored_url:
            payload["direct_url"] = stored_url

        Logger.info(
            self.sketch_id,
            {"message": f"[IMLL] Triggering IMLL API for {payload['first']} {payload['last']}..."},
        )
        status, data = host_api_post("/trigger-imll", payload, timeout=300)
        if status == 200:
            note_direct_fetch(self, data, source=SOURCE)
            if data.get("error"):
                Logger.error(self.sketch_id, {"message": f"[IMLL] API returned error: {data['error']}"})
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[IMLL] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        licenses: List[OutputType] = []
        self._extracted_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue

            outcome = self.__run_on_host(individual)
            if outcome and outcome.get("direct_fetch") and not outcome.get("records"):
                # The stored license no longer names the subject
                # as an applicant: flag the URL suspect.
                self._job_outcome = reject_suspect_url(
                    self, individual,
                    str(outcome.get("direct_url") or ""),
                    SOURCE, "IMLL", None,
                )
                continue
            if not outcome or not outcome.get("records"):
                Logger.info(self.sketch_id, {"message": f"[IMLL] No match found for {individual.full_name}"})
                continue

            mark_subject(individual)
            for record in outcome.get("records", []):
                license_num = record.get("license_number") or record.get("license_id")
                if not license_num:
                    continue
                license_obj = License(
                    license_number=license_num,
                    license_type="Marriage",
                    issued_date=record.get("marriage_date"),
                    state_or_county=record.get("issuing_county"),
                    applicant_1=record.get("applicant_1") or None,
                    applicant_2=record.get("applicant_2") or None,
                    officiant=record.get("officiant") or None,
                )
                attach_record_url(
                    license_obj,
                    record.get("record_url") or record.get("detail_url"),
                    enricher="individual_to_imll", source=SOURCE,
                )
                attach_record_url(
                    individual,
                    record.get("record_url") or record.get("detail_url"),
                    enricher="individual_to_imll", source=SOURCE,
                )
                stamp(
                    license_obj,
                    source=SOURCE,
                    source_reported_at=record.get("marriage_date") or None,
                )
                licenses.append(license_obj)
                self._extracted_data.append(
                    {
                        "individual": individual,
                        "license": license_obj,
                        "record": record,
                    }
                )

        return licenses

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            license_obj = extraction["license"]
            record = extraction["record"]

            seed_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            lic_key = f"license:{license_obj.license_number}"
            prov = provenance(SOURCE)
            if record.get("marriage_date"):
                prov["source_reported_at"] = str(record["marriage_date"])

            # A marriage license records both applicants' legal
            # names — source of truth for legal name.
            subj_norm = _normalize_name(individual.full_name or "")
            for applicant in (record.get("applicant_1"), record.get("applicant_2")):
                if applicant and _normalize_name(applicant) == subj_norm:
                    set_legal_name(
                        individual, _display_name(applicant), "marriage_license"
                    )
                    break

            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(individual, source=SOURCE))
            if not tracker.node_seen(lic_key):
                tracker.mark_node(lic_key)
                self.create_node(license_obj)
            if tracker.should_create_relationship(seed_key, lic_key, "HOLDS_LICENSE"):
                self.create_relationship(
                    individual, license_obj, "HOLDS_LICENSE", properties=prov
                )

            # The other applicant (the spouse). The host API computes this
            # with mlpl.record_spouse, which understands the "LAST, FIRST"
            # name format the source returns. Fall back to a normalized
            # comparison: the old naive compare ("conder, mathew l." !=
            # "mathew conder") mis-identified the subject as the spouse and
            # created a MARRIED_TO edge to himself.
            other_applicant = record.get("spouse") or None
            if not other_applicant:
                app1 = record.get("applicant_1") or ""
                app2 = record.get("applicant_2") or ""
                subj = _normalize_name(individual.full_name or "")
                if app1 and _normalize_name(app1) != subj:
                    other_applicant = app1
                elif app2 and _normalize_name(app2) != subj:
                    other_applicant = app2

            if other_applicant:
                spouse_name = _display_name(other_applicant)
                spouse_ind = Individual.from_string(spouse_name)
                attach_record_url(
                    spouse_ind,
                    record.get("record_url") or record.get("detail_url"),
                    source=SOURCE, own_record=False,
                )
                set_legal_name(spouse_ind, spouse_name, "marriage_license")
                # A spouse is family: unrestricted (Mat, 2026-12-01).
                mark_family(spouse_ind)
                skey = person_key(spouse_name, None)
                if not tracker.node_seen(skey):
                    tracker.mark_node(skey)
                    self.create_node(stamp(spouse_ind, source=SOURCE))
                if tracker.should_create_relationship(skey, lic_key, "HOLDS_LICENSE"):
                    self.create_relationship(
                        spouse_ind, license_obj, "HOLDS_LICENSE", properties=prov
                    )
                if tracker.should_create_relationship(seed_key, skey, "MARRIED_TO"):
                    self.create_relationship(
                        individual, spouse_ind, "MARRIED_TO", properties=prov
                    )

            # The officiant is a professional contact, not a subject.
            officiant = record.get("officiant") or ""
            if officiant:
                off_name = _display_name(officiant)
                if _normalize_name(off_name) != _normalize_name(
                    individual.full_name or ""
                ):
                    off_ind = Individual.from_string(off_name)
                    mark_related(off_ind, ROLE_ORGANIZATION_CONTACT)
                    attach_record_url(
                        off_ind,
                        record.get("record_url") or record.get("detail_url"),
                        source=SOURCE, own_record=False,
                    )
                    okey = person_key(off_name, None)
                    if not tracker.node_seen(okey):
                        tracker.mark_node(okey)
                        self.create_node(stamp(off_ind, source=SOURCE))
                    if tracker.should_create_relationship(
                        okey, lic_key, "OFFICIATED"
                    ):
                        self.create_relationship(
                            off_ind, license_obj, "OFFICIATED", properties=prov
                        )

        return results
