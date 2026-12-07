"""Flowsint enricher: Indiana MyCase court-record search.

Input: an Individual (the investigation subject). Output: CourtCase
nodes for the subject's cases, linked INVOLVED_IN. Other case parties
become related-person Individual nodes (enrichment blocked); attorneys
become organization contacts. A dissolution/divorce case yields an
inferred MARRIED_TO edge to the other party (former-spouse inference,
marked classification=inferred — an inference, not an observed fact).

Calls the host API bridge (/trigger-mycase).

Children inference (T28): a dissolution case whose type code is
DC (dissolution with children), whose type text says "with
children", or whose docket mentions minor children / custody /
child support / parenting time yields a possible-minor-children
Document (inferred, needs_review) and a possible_children flag on
the inferred marriage edge. Child names are never invented; only
a party MyCase itself lists with a child role becomes a
restricted child node.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import CourtCase, Document, Individual

from flowsint_enrichers.osint_common import (
    CLASS_INFERRED,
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
    NICKNAME_TO_FORMAL,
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

SOURCE = "indiana_mycase"
_DISSOLUTION_HINTS = ("dissolution", "divorce", "marriage")
_CHILDREN_TEXT_HINTS = (
    "minor child", "minor children", "child support", "custody",
    "parenting time", "visitation", "dependent child", "children of the marriage",
)


def _children_indicators(case_data: Dict[str, Any]) -> List[str]:
    """Evidence that a dissolution case involves minor children (T28).

    Indiana case numbers encode the type: DC = dissolution with
    children, DN = dissolution without children. Docket text and
    party roles are secondary indicators. Returns the matched
    indicator strings (empty = no evidence).
    """
    indicators: List[str] = []
    case_number = str(case_data.get("case_number") or "")
    parts = case_number.split("-")
    if len(parts) >= 3 and parts[2].upper() == "DC":
        indicators.append("case type code DC (dissolution with children)")
    type_text = (
        f"{case_data.get('case_type') or ''} {case_data.get('subtype') or ''}"
    ).lower()
    if "with children" in type_text:
        indicators.append("case type states 'with children'")
    docket = str(case_data.get("docket_text") or "").lower()
    for hint in _CHILDREN_TEXT_HINTS:
        if hint in docket:
            indicators.append(f"docket mentions '{hint}'")
    for party in case_data.get("party_details") or []:
        role = str(party.get("role") or "").lower()
        if "child" in role or "minor" in role:
            indicators.append(f"party listed with role '{party.get('role')}'")
    return indicators


def _normalize_party_name(name: str) -> str:
    """Normalize a MyCase party name ("LAST, FIRST MIDDLE") to "First Last"."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if "," in name:
        last, _, rest = name.partition(",")
        name = f"{rest.strip()} {last.strip()}".strip()
    return name.title() if name.isupper() else name


_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
_ORG_HINTS = (
    "state of", "city of", "county", "bank", "llc", "inc", "corp",
    "department", "university", "hospital", "credit union",
    "association", "company", "trust", "estate of",
)


def _same_person(a: str, b: str) -> bool:
    """Same-person check on normalized names.

    Surname (last token) must match, first names must agree
    exactly or through the nickname map ("Kenny" ~ "Kenneth"),
    and generational suffixes must not conflict: "Kenneth Ingram
    Jr." is not assumed to be "Kenneth R Ingram" — a suffix on
    one side only means a possibly different generation, so the
    party stays its own node for investigator review.
    """
    def parts(s: str) -> tuple:
        tokens = re.findall(r"[a-z]+", _normalize_party_name(s).lower())
        suffix = tokens[-1] if tokens and tokens[-1] in _NAME_SUFFIXES else ""
        core = [t for t in tokens if t not in _NAME_SUFFIXES]
        if not core:
            return "", "", suffix
        return core[0], core[-1], suffix

    fa, la, sa = parts(a)
    fb, lb, sb = parts(b)
    if not fa or not fb or la != lb:
        return False
    if sa != sb:
        return False
    if fa == fb:
        return True
    # Nickname map values are capitalized formal names; compare
    # casefolded (the raw comparison never fired).
    formal_a = str(NICKNAME_TO_FORMAL.get(fa) or fa).lower()
    formal_b = str(NICKNAME_TO_FORMAL.get(fb) or fb).lower()
    return formal_a == formal_b


def _party_name_parts(name: str) -> tuple:
    """(first, surname, suffix) lowercase tokens of a party name."""
    tokens = re.findall(r"[a-z]+", _normalize_party_name(name).lower())
    suffix = tokens[-1] if tokens and tokens[-1] in _NAME_SUFFIXES else ""
    core = [t for t in tokens if t not in _NAME_SUFFIXES]
    if not core:
        return "", "", suffix
    return core[0], core[-1], suffix


def _first_agrees(a: str, b: str) -> bool:
    """First-name agreement: exact or nickname-equivalent."""
    if not a or not b:
        return False
    if a == b:
        return True
    formal_a = str(NICKNAME_TO_FORMAL.get(a) or a).lower()
    formal_b = str(NICKNAME_TO_FORMAL.get(b) or b).lower()
    return formal_a == formal_b


def _subject_surname_keys(
    individual: Any, case_data: Dict[str, Any]
) -> set:
    """Surname keys the subject is known by (variants + searched).

    Excludes the primary surname (handled by _same_person).
    Includes stored variants, variant name forms, alias
    surnames whose first name agrees, and the surname whose
    host search produced this case.
    """
    parts = name_parts_for(individual)
    subject_first = (parts.get("first") or "").lower()
    primary = (parts.get("last") or "").lower()
    keys: set = set()

    def _add(surname: str) -> None:
        key = (surname or "").strip().lower()
        if key and key != primary:
            keys.add(key)

    for surname in alternate_surnames_for(individual):
        _add(surname)
    for form in variant_name_forms_for(individual):
        _add(_party_name_parts(form)[1])
    _add(str(case_data.get("searched_surname") or ""))
    aliases = getattr(individual, "aliases", None) or []
    if isinstance(aliases, (list, tuple)):
        for alias in aliases:
            a_first, a_surname, _sfx = _party_name_parts(str(alias))
            if a_surname and _first_agrees(a_first, subject_first):
                _add(a_surname)
    return keys


def _identify_subject_party(
    case_data: Dict[str, Any],
    individual: Any,
    is_dissolution_or_marriage: bool,
) -> tuple:
    """(subject party raw name, basis) or (None, "").

    Bases, strongest first:
    - "primary": _same_person (surname + first + suffix rules).
    - "variant": first-name agreement + a known variant /
      searched surname, suffix-compatible.
    - "dissolution_context": in a dissolution/marriage case
      with no primary/variant match, the unique party whose
      first name agrees (suffix-compatible) under a different
      surname — the subject's own party entry under a married
      or former name (e.g. seeded "Racheal Kimberling", party
      "STRICKLAND, RACHEAL" in "Strickland v. Strickland").
      The counterparty alone never identifies the subject:
      this basis requires the party's own first name to agree.
    """
    subject_name = individual.full_name or ""
    parties = [
        str(p.get("name") or "")
        for p in case_data.get("party_details") or []
        if p.get("name")
    ]
    for raw in parties:
        if _same_person(raw, subject_name):
            return raw, "primary"
    parts = name_parts_for(individual)
    subject_first = (parts.get("first") or "").lower()
    _sf, _sl, subject_suffix = _party_name_parts(subject_name)
    variant_keys = _subject_surname_keys(individual, case_data)
    for raw in parties:
        p_first, p_surname, p_suffix = _party_name_parts(raw)
        if p_surname not in variant_keys:
            continue
        if p_suffix != subject_suffix:
            continue
        if _first_agrees(p_first, subject_first):
            return raw, "variant"
    if is_dissolution_or_marriage:
        primary = (parts.get("last") or "").lower()
        candidates = []
        for raw in parties:
            if not _looks_like_person(raw):
                continue
            p_first, p_surname, p_suffix = _party_name_parts(raw)
            if not p_surname or p_surname == primary:
                continue
            if p_suffix != subject_suffix:
                continue
            if _first_agrees(p_first, subject_first):
                candidates.append(raw)
        if len(candidates) == 1:
            return candidates[0], "dissolution_context"
    return None, ""


def _looks_like_person(name: str) -> bool:
    """False for organization party names (no legal name to record)."""
    lowered = (name or "").lower()
    return not any(hint in lowered for hint in _ORG_HINTS)


@flowsint_enricher
class IndividualToMyCaseEnricher(Enricher):
    """[Indiana Courts] Takes an individual and searches Indiana courts (mycase.in.gov)."""

    InputType = Individual
    OutputType = CourtCase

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
                "description": "Location (City, State) to refine the search. E.g., 'Indianapolis, IN'.",
                "required": False,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_mycase"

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
            Logger.error(self.sketch_id, {"message": "[INDIVIDUAL_TO_MYCASE] The input type did not match."})
        return cleaned

    def __run_on_host(
        self, individual: Individual, location: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        city = ""
        state = ""
        if location:
            parts = [p.strip() for p in location.split(",")]
            if len(parts) >= 2:
                city = parts[0]
                state = parts[1]

        payload = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": city,
            "state": state,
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
            individual, enricher="individual_to_mycase", source=SOURCE
        )
        if stored_url:
            payload["direct_url"] = stored_url

        Logger.info(
            self.sketch_id,
            {"message": f"[MyCase] Triggering MyCase API for {payload['first']} {payload['last']}..."},
        )
        status, data = host_api_post("/trigger-mycase", payload, timeout=300)
        if status == 200:
            note_direct_fetch(self, data, source=SOURCE)
            if data.get("error"):
                Logger.error(self.sketch_id, {"message": f"[MyCase] API returned error: {data['error']}"})
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[MyCase] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        cases: List[OutputType] = []
        self._extracted_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue

            location_param = self.params.get("location") if self.params else None
            if not location_param:
                if individual.place_of_residence:
                    location_param = individual.place_of_residence
                elif individual.current_address and getattr(individual.current_address, "city", None) and getattr(individual.current_address, "state", None):
                    location_param = f"{individual.current_address.city}, {individual.current_address.state}"

            outcome = self.__run_on_host(individual, location_param)
            if outcome and outcome.get("direct_fetch") and not outcome.get("processed"):
                # The stored case no longer names the subject as
                # a party: flag the URL suspect, graph nothing.
                self._job_outcome = reject_suspect_url(
                    self, individual,
                    str(outcome.get("direct_url") or ""),
                    SOURCE, "MyCase", None,
                )
                continue
            if not outcome or not outcome.get("processed"):
                Logger.info(self.sketch_id, {"message": f"[MyCase] No match found for {individual.full_name}"})
                continue

            mark_subject(individual)
            for case_data in outcome.get("processed", []):
                case_num = case_data.get("case_number")
                if not case_num:
                    continue
                case_obj = CourtCase(
                    case_number=case_num,
                    status=case_data.get("status") or "",
                    court=case_data.get("court") or "",
                    filing_date=case_data.get("filing_date") or "",
                    case_type=case_data.get("case_type") or "",
                    parties=case_data.get("parties") or [],
                    charges=case_data.get("charges") or [],
                    url=case_data.get("detail_url") or "",
                )
                attach_record_url(
                    case_obj,
                    case_data.get("record_url") or case_data.get("detail_url"),
                    enricher="individual_to_mycase", source=SOURCE,
                )
                attach_record_url(
                    individual,
                    case_data.get("record_url") or case_data.get("detail_url"),
                    source=SOURCE, own_record=False,
                )
                # Full docket text goes in the evidence field so the
                # investigator can read the whole case from the node.
                docket_text = case_data.get("docket_text") or ""
                if docket_text:
                    case_obj.evidence = docket_text[:6000]
                stamp(
                    case_obj,
                    source=SOURCE,
                    source_reported_at=case_data.get("filing_date") or None,
                )
                # Track J: record which surname form produced
                # this case so the evidence trail shows the
                # variant search that found it.
                if case_data.get("searched_surname"):
                    case_obj.searched_surname = str(
                        case_data["searched_surname"]
                    )
                if case_data.get("variant_source"):
                    case_obj.variant_source = str(
                        case_data["variant_source"]
                    )
                cases.append(case_obj)
                self._extracted_data.append(
                    {
                        "individual": individual,
                        "case": case_obj,
                        "case_data": case_data,
                    }
                )

        return cases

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
                f"[MyCase] Added surname variant {note['surname']!r} "
                f"({note['source']}): {note['citation']}"
            )},
        )

    def _record_variant_outcome(self) -> None:
        """Fold added surname variants into the job outcome notes."""
        added = getattr(self, "_name_variants_added", None) or []
        if not added:
            return
        summary = "; ".join(
            f"{n['surname']} ({n['source']})" for n in added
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
        prov = provenance(SOURCE)
        variant_writeback: Dict[str, Any] = {}
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            case = extraction["case"]
            case_data = extraction["case_data"]

            seed_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            case_key = f"case:{case.case_number}"
            case_type_text = (
                f"{case_data.get('case_type') or ''} {case_data.get('subtype') or ''}"
            ).lower()
            is_dissolution = any(h in case_type_text for h in _DISSOLUTION_HINTS)
            # Identify the subject's own party entry (variant-
            # aware: the entry may carry a married/former
            # surname). Court records are the source of truth
            # for legal name: the subject's party entry carries it.
            subject_party, party_basis = _identify_subject_party(
                case_data, individual, is_dissolution
            )
            if subject_party:
                set_legal_name(
                    individual,
                    _normalize_party_name(subject_party),
                    "mycase",
                )
                # Automatic variant discovery (Track J): in a
                # dissolution/divorce or marriage case, the
                # subject's own party entry under a different
                # surname is direct evidence of that variant.
                # The counterparty's surname alone never adds
                # one — the subject's party entry is the evidence.
                _pf, party_surname_key, _ps = _party_name_parts(subject_party)
                primary_surname = (
                    name_parts_for(individual).get("last") or ""
                )
                if (
                    is_dissolution
                    and party_surname_key
                    and party_surname_key != primary_surname.lower()
                ):
                    if "dissolution" in case_type_text or "divorce" in case_type_text:
                        variant_source = "mycase_dissolution"
                    else:
                        variant_source = "mycase_marriage"
                    party_display = _normalize_party_name(subject_party)
                    _df, party_surname, _ds = _party_name_parts(party_display)
                    party_surname = party_surname.title()
                    citation = (
                        f"MyCase case {case.case_number} "
                        f"({case_data.get('case_type') or 'court case'}) "
                        f"lists the subject as party '{party_display}'"
                    )
                    if add_name_variant(
                        individual,
                        party_surname,
                        variant_source,
                        full_name=party_display,
                        source_url=(
                            case_data.get("record_url")
                            or case_data.get("detail_url")
                            or ""
                        ),
                        citation=citation,
                        inferred=False,
                    ):
                        self._note_variant_added({
                            "surname": party_surname,
                            "source": variant_source,
                            "inferred": False,
                            "citation": citation,
                            "case_number": str(case.case_number),
                            "identification_basis": party_basis,
                        })
                        if tracker.node_seen(seed_key):
                            variant_writeback[seed_key] = individual
            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(individual, source=SOURCE))
            if not tracker.node_seen(case_key):
                tracker.mark_node(case_key)
                self.create_node(case)
            if tracker.should_create_relationship(seed_key, case_key, "INVOLVED_IN"):
                self.create_relationship(
                    individual, case, "INVOLVED_IN", properties=prov
                )

            # Other parties become related people (attorneys are
            # organization contacts), each linked to the case.
            subject_name = individual.full_name or ""
            subject_party_norm = (
                _normalize_party_name(subject_party) if subject_party else ""
            )
            children_indicators = (
                _children_indicators(case_data) if is_dissolution else []
            )
            spouse_key: Optional[str] = None
            for party in case_data.get("party_details") or []:
                raw_name = party.get("name") or ""
                if not raw_name or _same_person(raw_name, subject_name):
                    continue
                # The subject's own party entry under a variant
                # surname is the subject, not a related person.
                if subject_party and (
                    _normalize_party_name(raw_name) == subject_party_norm
                    or _same_person(raw_name, subject_party)
                ):
                    continue
                party_name = _normalize_party_name(raw_name)
                party_role = (party.get("role") or "").lower()
                # A party MyCase itself lists as a child becomes a
                # restricted child node with inferred parent edges.
                # Names come only from the record — never invented.
                if "child" in party_role or "minor" in party_role:
                    child = Individual.from_string(party_name)
                    attach_record_url(
                        child,
                        case_data.get("record_url") or case_data.get("detail_url"),
                        source=SOURCE, own_record=False,
                    )
                    set_legal_name(child, party_name, "mycase")
                    mark_related(child, ROLE_RELATED_PERSON)
                    try:
                        child.is_minor = True
                    except Exception:
                        pass
                    ckey = person_key(party_name, None)
                    if not tracker.node_seen(ckey):
                        tracker.mark_node(ckey)
                        self.create_node(stamp(child, source=SOURCE))
                    if tracker.should_create_relationship(ckey, case_key, "INVOLVED_IN"):
                        self.create_relationship(
                            child, case, "INVOLVED_IN", properties=prov
                        )
                    if tracker.should_create_relationship(seed_key, ckey, "RELATED_TO"):
                        child_props = dict(prov)
                        child_props["information_classification"] = CLASS_INFERRED
                        child_props["needs_review"] = True
                        child_props["relationship"] = "child"
                        child_props["relationship_basis"] = "inferred"
                        child_props["inference_basis"] = (
                            f"listed as child party in case {case.case_number}"
                        )
                        self.create_relationship(
                            individual, child, "RELATED_TO", properties=child_props
                        )
                    continue
                role = (
                    ROLE_ORGANIZATION_CONTACT
                    if "attorney" in party_role or "counsel" in party_role
                    else ROLE_RELATED_PERSON
                )
                party_ind = Individual.from_string(party_name)
                attach_record_url(
                    party_ind,
                    case_data.get("record_url") or case_data.get("detail_url"),
                    source=SOURCE, own_record=False,
                )
                # The party name on a court record is that person's
                # legal name as recorded by the court (organizations
                # have no legal name to record).
                if _looks_like_person(party_name):
                    set_legal_name(party_ind, party_name, "mycase")
                # A dissolution counterparty is a former spouse —
                # family, unrestricted. Other parties stay restricted.
                if is_dissolution and role == ROLE_RELATED_PERSON:
                    mark_family(party_ind)
                    spouse_key = person_key(party_name, None)
                else:
                    mark_related(party_ind, role)
                pkey = person_key(party_name, None)
                if not tracker.node_seen(pkey):
                    tracker.mark_node(pkey)
                    self.create_node(stamp(party_ind, source=SOURCE))
                if tracker.should_create_relationship(pkey, case_key, "INVOLVED_IN"):
                    self.create_relationship(
                        party_ind, case, "INVOLVED_IN", properties=prov
                    )
                # A dissolution case between the subject and this party
                # implies a former marriage — an inference, labeled as one.
                if is_dissolution and role == ROLE_RELATED_PERSON:
                    inferred = dict(prov)
                    inferred["information_classification"] = CLASS_INFERRED
                    inferred["inference_basis"] = (
                        f"party to dissolution case {case.case_number}"
                    )
                    if children_indicators:
                        inferred["possible_children"] = True
                        inferred["needs_review"] = True
                    if tracker.should_create_relationship(
                        seed_key, pkey, "MARRIED_TO"
                    ):
                        self.create_relationship(
                            individual,
                            party_ind,
                            "MARRIED_TO",
                            properties=inferred,
                        )

            # T28: possible minor children — flag + Document, no
            # invented child nodes.
            if is_dissolution and children_indicators:
                try:
                    case.possible_minor_children = True
                except Exception:
                    pass
                doc = Document(
                    title=f"Possible minor children: case {case.case_number}",
                    description=json.dumps({
                        "case_number": case.case_number,
                        "case_type": case_data.get("case_type"),
                        "indicators": children_indicators,
                        "spouse_known": spouse_key is not None,
                        "note": (
                            "Inference from case type/docket only. No child "
                            "names are known or invented; verify via the "
                            "case file or family sources."
                        ),
                    }, indent=1, default=str)[:4000],
                    doc_type="Children Inference",
                    created_date=datetime.now(timezone.utc).isoformat(),
                    author="indiana_mycase",
                    source_url=case_data.get("detail_url") or "",
                )
                doc_key = f"document:children:{case.case_number}"
                if not tracker.node_seen(doc_key):
                    tracker.mark_node(doc_key)
                    self.create_node(stamp(doc, source=SOURCE, classification=CLASS_INFERRED))
                if tracker.should_create_relationship(seed_key, doc_key, "HAS_CHILDREN_INFERENCE"):
                    props = dict(prov)
                    props["information_classification"] = CLASS_INFERRED
                    props["needs_review"] = True
                    self.create_relationship(
                        individual, doc, "HAS_CHILDREN_INFERENCE", properties=props
                    )
                if tracker.should_create_relationship(doc_key, case_key, "DOCUMENTS"):
                    self.create_relationship(
                        doc, case, "DOCUMENTS", properties=prov
                    )

        # Write back subjects whose surname variants changed
        # after their node was first created, so the variant
        # props persist; then note the additions in the outcome.
        for individual in variant_writeback.values():
            self.create_node(stamp(individual, source=SOURCE))
        self._record_variant_outcome()

        return results
