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
    NICKNAME_TO_FORMAL,
    ROLE_ORGANIZATION_CONTACT,
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    add_name_variant,
    alternate_surnames_for,
    attach_record_url,
    direct_url_for,
    graph_subject_facts,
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
    variant_name_forms_for,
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


def _first_agrees(a: str, b: str) -> bool:
    """First-name agreement: exact, nickname-equivalent, or initial."""
    a = (a or "").strip().lower()
    b = (b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) == 1 and b.startswith(a):
        return True
    if len(b) == 1 and a.startswith(b):
        return True
    formal_a = str(NICKNAME_TO_FORMAL.get(a) or a).lower()
    formal_b = str(NICKNAME_TO_FORMAL.get(b) or b).lower()
    return formal_a == formal_b


def _applicant_parts(name: str) -> tuple:
    """(first, surname) display tokens of an MLPL applicant name."""
    tokens = _normalize_name(name).split()
    if not tokens:
        return "", ""
    first = tokens[0].title()
    surname = tokens[-1].title() if len(tokens) > 1 else ""
    return first, surname


def _subject_surnames(individual: Any, record: Dict[str, Any]) -> Dict[str, int]:
    """Subject surname keys ranked for applicant identification.

    Primary surname outranks the surname whose search produced
    the record, which outranks stored variants and alias
    surnames. Values are ranks (higher = stronger claim).
    """
    parts = name_parts_for(individual)
    subject_first = parts.get("first") or ""
    ranked: Dict[str, int] = {}

    def _add(surname: str, rank: int) -> None:
        key = (surname or "").strip().lower()
        if key and ranked.get(key, -1) < rank:
            ranked[key] = rank

    _add(parts.get("last") or "", 3)
    _add(str(record.get("searched_surname") or ""), 2)
    for surname in alternate_surnames_for(individual):
        _add(surname, 1)
    for form in variant_name_forms_for(individual):
        _add(_applicant_parts(form)[1], 1)
    aliases = getattr(individual, "aliases", None) or []
    if isinstance(aliases, (list, tuple)):
        for alias in aliases:
            a_first, a_surname = _applicant_parts(str(alias))
            if a_surname and _first_agrees(a_first, subject_first):
                _add(a_surname, 1)
    return ranked


def _identify_applicants(
    record: Dict[str, Any], individual: Any
) -> tuple:
    """(subject applicant, spouse applicant) raw names, either may be None.

    Variant-aware (Track J): the subject may be an applicant
    under a maiden/married/former surname, not only the primary
    surname. An applicant is the subject when their surname is
    a known subject surname AND their first name agrees. The
    spouse is the other applicant. When no applicant qualifies,
    the host-computed ``spouse`` field is trusted only if it
    names one of the applicants; otherwise both are None and
    no spouse is guessed (a guessed spouse can be the subject
    under a variant surname — a self-marriage edge).
    """
    applicants = [
        a for a in (record.get("applicant_1"), record.get("applicant_2")) if a
    ]
    parts = name_parts_for(individual)
    subject_first = parts.get("first") or ""
    ranked = _subject_surnames(individual, record)
    best: Optional[tuple] = None
    for applicant in applicants:
        a_first, a_surname = _applicant_parts(applicant)
        rank = ranked.get(a_surname.lower())
        if rank is None:
            continue
        if not _first_agrees(a_first, subject_first):
            continue
        if best is None or rank > best[0]:
            best = (rank, applicant)
    if best is not None:
        subject_applicant = best[1]
        spouse = next((a for a in applicants if a != subject_applicant), None)
        return subject_applicant, spouse
    host_spouse = record.get("spouse") or ""
    if host_spouse:
        for applicant in applicants:
            if _normalize_name(applicant) == _normalize_name(host_spouse):
                return None, applicant
    return None, None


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

        # Subject facts carry surname variants so the host
        # searches every known surname form (Track J).
        payload["subject_facts"] = graph_subject_facts(self, individual)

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
                # Track J: record which surname form produced
                # this license (variant-search evidence trail).
                if record.get("searched_surname"):
                    license_obj.searched_surname = str(
                        record["searched_surname"]
                    )
                if record.get("variant_source"):
                    license_obj.variant_source = str(
                        record["variant_source"]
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

    def _note_variant_added(self, note: Dict[str, Any]) -> None:
        """Record a newly added surname variant for the job outcome."""
        added = getattr(self, "_name_variants_added", None)
        if added is None:
            added = []
            self._name_variants_added = added
        added.append(note)
        Logger.info(
            self.sketch_id,
            {"message": (
                f"[IMLL] Added surname variant {note['surname']!r} "
                f"({note['source']}"
                f"{', inferred' if note.get('inferred') else ''}): "
                f"{note['citation']}"
            )},
        )

    def _record_variant_outcome(self) -> None:
        """Fold added surname variants into the job outcome notes."""
        added = getattr(self, "_name_variants_added", None) or []
        if not added:
            return
        summary = "; ".join(
            f"{n['surname']} ({n['source']}"
            f"{', inferred' if n.get('inferred') else ''})"
            for n in added
        )
        existing = getattr(self, "_job_outcome", None)
        if isinstance(existing, dict):
            existing.setdefault("name_variants_added", []).extend(added)
            reason = str(existing.get("reason") or "")
            existing["reason"] = (
                f"{reason}; surname variant(s) added: {summary}"
                if reason else f"surname variant(s) added: {summary}"
            )
        else:
            self._job_outcome = {
                "status": "succeeded",
                "reason": f"surname variant(s) added: {summary}",
                "name_variants_added": added,
                "sources_checked": [SOURCE],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }

    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        variant_writeback: Dict[str, Any] = {}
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

            # Identify the subject applicant (variant-aware: the
            # subject may appear under a maiden/married surname)
            # and the spouse as the other applicant.
            subject_applicant, other_applicant = _identify_applicants(
                record, individual
            )
            record_url = (
                record.get("record_url") or record.get("detail_url") or ""
            )
            license_ref = (
                record.get("license_number")
                or record.get("license_id")
                or license_obj.license_number
            )
            if subject_applicant:
                # A marriage license records both applicants'
                # legal names — source of truth for legal name.
                set_legal_name(
                    individual,
                    _display_name(subject_applicant),
                    "marriage_license",
                )
                primary_surname = name_parts_for(individual).get("last") or ""
                _subj_first, subj_surname = _applicant_parts(subject_applicant)
                # The subject as an applicant under another
                # surname is direct evidence of that variant.
                if subj_surname and subj_surname.lower() != primary_surname.lower():
                    citation = (
                        f"Indiana marriage license {license_ref} lists "
                        f"the subject as applicant "
                        f"'{_display_name(subject_applicant)}'"
                    )
                    if add_name_variant(
                        individual,
                        subj_surname,
                        "marriage_license",
                        full_name=_display_name(subject_applicant),
                        source_url=record_url,
                        citation=citation,
                        inferred=False,
                    ):
                        self._note_variant_added({
                            "surname": subj_surname,
                            "source": "marriage_license",
                            "inferred": False,
                            "citation": citation,
                            "license_number": str(license_ref),
                        })
                        if tracker.node_seen(seed_key):
                            variant_writeback[seed_key] = individual
                # The spouse's surname is the subject's likely
                # married name, but a license alone does not
                # prove a name change: inferred variant (it
                # widens search; the gate still decides).
                if other_applicant:
                    _sp_first, spouse_surname = _applicant_parts(other_applicant)
                    if spouse_surname and spouse_surname.lower() != primary_surname.lower():
                        citation = (
                            f"Spouse surname from Indiana marriage "
                            f"license {license_ref} (spouse applicant "
                            f"'{_display_name(other_applicant)}'); a "
                            f"license alone does not prove the subject "
                            f"took this name"
                        )
                        subject_first = (
                            name_parts_for(individual).get("first") or ""
                        )
                        if add_name_variant(
                            individual,
                            spouse_surname,
                            "marriage_license",
                            full_name=f"{subject_first} {spouse_surname}".strip(),
                            source_url=record_url,
                            citation=citation,
                            inferred=True,
                        ):
                            self._note_variant_added({
                                "surname": spouse_surname,
                                "source": "marriage_license",
                                "inferred": True,
                                "citation": citation,
                                "license_number": str(license_ref),
                            })
                            if tracker.node_seen(seed_key):
                                variant_writeback[seed_key] = individual
            else:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[IMLL] No applicant on license {license_ref} "
                        f"identified as the subject; no surname "
                        f"variant inferred"
                    )},
                )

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

        # Write back subjects whose surname variants changed
        # after their node was first created, so the variant
        # props persist; then note the additions in the outcome.
        for individual in variant_writeback.values():
            self.create_node(stamp(individual, source=SOURCE))
        self._record_variant_outcome()

        return results
