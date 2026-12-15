"""Flowsint enricher: Indiana voter-registration lookup.

Input: an Individual. Output: the registration residence
Location (when the portal returns a parseable address), plus a
record Document and voter-registration props on the subject.

The IndianaVoters portal (indianavoters.in.gov, "Check Your
Registration Record") is an exact-match identity gate, verified
live 2026-12-15: first name + last name + FULL date of birth +
county of current registration are all required; there is no
name-only or partial-DOB search. This enricher is therefore
seed-gated:

* it runs only when a full ``birth_date`` is already on the
  Individual node — birth year/month alone ends the job
  incomplete (``missing_full_dob``), and a birth date is never
  guessed, derived, or brute-forced;
* the county comes from the node/graph (explicit county prop,
  seed anchors, a graph Location neighbor, or a small
  deterministic Indiana city->county map) or an investigator
  ``county`` launch param — exactly one county is submitted,
  never a sweep across counties;
* the DOB is sent only to the host API for the portal form; it
  is never logged, stored on a node/Document, or returned.

A found record is tier-1 official evidence for the
current-address verdict: source ``indiana_voter_registration``
(classifies tier 1 via the ``voter`` marker), the Location edge
carries ``valid_from``/``source_reported_at`` = registration
date when the portal reports one, and ``last_reported`` = the
collection date only when the registration status is Active
(the portal asserting a current registration today), otherwise
the registration date. ``is_current`` is set only for Active
registrations, with its basis stated on the edge: a
registration address is not proof of residence.

Calls the host API bridge (/trigger-indiana-voter), which drives
Mat's real Chrome via CDP. A CAPTCHA/challenge ends the job
incomplete (``blocked``); challenges are never bypassed.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    alternate_surnames_for,
    attach_record_url,
    host_api_post,
    individual_from_name_string,
    mark_subject,
    name_parts_for,
    note_host_failure,
    person_key,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "indiana_voter_registration"
SOURCE_LABEL = "Indiana voter registration"
PORTAL_URL = "https://indianavoters.in.gov/"

# Deterministic Indiana city -> county-seat county map, used
# only when no explicit county is in the graph. A wrong county
# can only produce a portal no-match (the DOB gate prevents a
# wrong-person record); it can never fan out bad data.
_CITY_COUNTY: Dict[str, str] = {
    "terre haute": "Vigo",
    "indianapolis": "Marion",
    "fort wayne": "Allen",
    "evansville": "Vanderburgh",
    "south bend": "St. Joseph",
    "bloomington": "Monroe",
    "lafayette": "Tippecanoe",
    "west lafayette": "Tippecanoe",
    "muncie": "Delaware",
    "anderson": "Madison",
    "kokomo": "Howard",
    "richmond": "Wayne",
    "columbus": "Bartholomew",
    "gary": "Lake",
    "hammond": "Lake",
    "michigan city": "LaPorte",
    "la porte": "LaPorte",
    "laporte": "LaPorte",
    "valparaiso": "Porter",
    "elkhart": "Elkhart",
    "goshen": "Elkhart",
    "mishawaka": "St. Joseph",
    "carmel": "Hamilton",
    "noblesville": "Hamilton",
    "fishers": "Hamilton",
    "greenwood": "Johnson",
    "franklin": "Johnson",
    "shelbyville": "Shelby",
    "greensburg": "Decatur",
    "madison": "Jefferson",
    "new albany": "Floyd",
    "jeffersonville": "Clark",
    "clarksville": "Clark",
    "seymour": "Jackson",
    "bedford": "Lawrence",
    "jasper": "Dubois",
    "vincennes": "Knox",
    "washington": "Daviess",
    "princeton": "Gibson",
    "mount vernon": "Posey",
    "boonville": "Warrick",
    "newburgh": "Warrick",
    "crawfordsville": "Montgomery",
    "greencastle": "Putnam",
    "brazil": "Clay",
    "sullivan": "Sullivan",
    "linton": "Greene",
    "bloomfield": "Greene",
    "spencer": "Owen",
    "martinsville": "Morgan",
    "mooresville": "Morgan",
    "danville": "Hendricks",
    "avon": "Hendricks",
    "brownsburg": "Hendricks",
    "lebanon": "Boone",
    "zionsville": "Boone",
    "frankfort": "Clinton",
    "logansport": "Cass",
    "peru": "Miami",
    "wabash": "Wabash",
    "huntington": "Huntington",
    "marion": "Grant",
    "bluffton": "Wells",
    "decatur": "Adams",
    "auburn": "DeKalb",
    "angola": "Steuben",
    "kendallville": "Noble",
    "albion": "Noble",
    "columbia city": "Whitley",
    "warsaw": "Kosciusko",
    "plymouth": "Marshall",
    "rochester": "Fulton",
    "monticello": "White",
    "rensselaer": "Jasper",
    "crown point": "Lake",
    "merrillville": "Lake",
    "portage": "Porter",
    "chesterton": "Porter",
    "connersville": "Fayette",
    "rushville": "Rush",
    "greensburg ": "Decatur",
    "batesville": "Ripley",
    "versailles": "Ripley",
    "lawrenceburg": "Dearborn",
    "aurora": "Dearborn",
    "rising sun": "Ohio",
    "vevay": "Switzerland",
    "scottsburg": "Scott",
    "salem": "Washington",
    "corydon": "Harrison",
    "paoli": "Orange",
    "french lick": "Orange",
    "tell city": "Perry",
    "rockport": "Spencer",
    "petersburg": "Pike",
    "loogootee": "Martin",
    "shoals": "Martin",
}

_FULL_DOB_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\s*$"
)


def full_dob_from_individual(individual: Any) -> Optional[str]:
    """Full birth date already on the node, or ``None``.

    Only a complete ``birth_date`` (ISO or ``MM/DD/YYYY``)
    qualifies. ``birth_year``/age/partial dates deliberately
    do not: the portal gate needs the full date and it is
    never completed by guessing.

    Args:
        individual: The Individual node object.

    Returns:
        The birth-date string as stored, or ``None``.
    """
    raw = getattr(individual, "birth_date", None)
    if raw and _FULL_DOB_RE.match(str(raw)):
        return str(raw).strip()
    return None


def _county_from_text(value: Any) -> Optional[str]:
    """Canonical county from free text, via the city map/county.

    Args:
        value: County or city text.

    Returns:
        County name when the text is a known Indiana city or
        ends in a recognizable ``<name> County``; else ``None``.
        Bare county names pass through title-cased only when
        they are not a mapped city (the host validates against
        the 92-county list and rejects anything else).
    """
    text = " ".join(str(value or "").split()).strip()
    if not text:
        return None
    city = _CITY_COUNTY.get(text.lower())
    if city:
        return city
    match = re.match(r"^(.+?)\s+county$", text, flags=re.I)
    if match:
        return match.group(1).strip().title()
    return None


def county_for_individual(
    individual: Any, param_county: Optional[str] = None
) -> Tuple[Optional[str], str]:
    """Registration county from node/seed data, with its basis.

    Priority: investigator launch param, explicit county props,
    seed-anchor addresses/prior cities, ``place_of_residence``
    city. Graph Location neighbors are checked separately by
    the enricher (they need the graph service).

    Args:
        individual: The Individual node object.
        param_county: Optional investigator-supplied county.

    Returns:
        ``(county, basis)``; county is ``None`` when nothing in
        the seed data determines it (never guessed).
    """
    if param_county:
        county = _county_from_text(param_county) or str(
            param_county
        ).strip().title()
        return county, "investigator launch param"
    for prop in (
        "voter_registration_county",
        "registration_county",
        "county",
    ):
        value = getattr(individual, prop, None)
        if value:
            county = _county_from_text(value) or str(value).strip()
            return county, f"node prop {prop}"
    anchors_raw = getattr(individual, "seed_anchors", None)
    anchors: Dict[str, Any] = {}
    if isinstance(anchors_raw, dict):
        anchors = anchors_raw
    elif isinstance(anchors_raw, str) and anchors_raw.strip():
        try:
            parsed = json.loads(anchors_raw)
            anchors = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            anchors = {}
    for key in ("county", "registration_county"):
        if anchors.get(key):
            return (
                _county_from_text(anchors[key])
                or str(anchors[key]).strip(),
                "seed anchors",
            )
    for entry in (
        list(anchors.get("addresses") or [])
        + list(anchors.get("known_addresses") or [])
        + list(anchors.get("prior_cities") or [])
    ):
        if not isinstance(entry, dict):
            continue
        if entry.get("county"):
            return (
                _county_from_text(entry["county"])
                or str(entry["county"]).strip(),
                "seed anchor address county",
            )
        state = str(entry.get("state") or "").upper()
        if entry.get("city") and state in ("", "IN", "INDIANA"):
            county = _CITY_COUNTY.get(
                str(entry["city"]).strip().lower()
            )
            if county:
                return county, "seed anchor city (city->county map)"
    residence = str(
        getattr(individual, "place_of_residence", "") or ""
    )
    if residence:
        # "Terre Haute, IN" / "123 Main St, Terre Haute, IN 47801"
        parts = [p.strip() for p in residence.split(",")]
        for part in parts:
            county = _CITY_COUNTY.get(part.lower())
            if county:
                return county, "place_of_residence city (city->county map)"
    return None, ""


@flowsint_enricher
class IndividualToIndianaVoterEnricher(Enricher):
    """[Indiana Voter] Takes an individual and checks Indiana voter registration (seed-gated: full DOB + county required)."""

    InputType = Individual
    OutputType = Location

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
                "name": "county",
                "type": "string",
                "required": False,
                "description": (
                    "County of current registration (Indiana), "
                    "when the investigator knows it and the graph "
                    "does not carry it. One county only; the "
                    "portal is never swept across counties."
                ),
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_indiana_voter"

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
            raise ValueError(
                f"Expected list input, got {type(data).__name__}"
            )
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, str):
                if len(item.strip().split()) >= 2:
                    cleaned.append(individual_from_name_string(item))
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[INDIANA_VOTER] The input type did not match."},
            )
        return cleaned

    def _incomplete(
        self,
        cause: str,
        reason: str,
        prerequisites: Optional[List[str]] = None,
        checked: bool = False,
    ) -> None:
        """Record an incomplete job outcome with a named cause."""
        outcome = {
            "status": "incomplete",
            "cause": cause,
            "reason": reason,
            "sources_checked": [SOURCE] if checked else [],
            "sources_unchecked": [] if checked else [SOURCE],
            "suggested_prerequisites": prerequisites or [],
        }
        existing = getattr(self, "_job_outcome", None)
        if isinstance(existing, dict) and existing.get("status") == "incomplete":
            existing["reason"] = (
                f"{existing.get('reason', '')}; {reason}"
            )
            existing.setdefault("causes", []).append(cause)
            return
        outcome["causes"] = [cause]
        self._job_outcome = outcome

    def _graph_county(
        self, individual: Individual
    ) -> Tuple[Optional[str], str]:
        """County from graph Location neighbors, when available."""
        graph_service = getattr(self, "_graph_service", None)
        if graph_service is None:
            return None, ""
        try:
            from flowsint_enrichers.report_builder import normalize_graph

            nodes, edges = normalize_graph(
                graph_service.get_sketch_graph()
            )
        except Exception as exc:  # noqa: BLE001 - best-effort
            Logger.info(
                self.sketch_id,
                {"message": f"[INDIANA_VOTER] graph read failed: {exc}"},
            )
            return None, ""
        full_name = str(
            getattr(individual, "full_name", "") or ""
        ).strip().lower()
        by_id = {n["id"]: n for n in nodes}
        anchor_ids = {
            n["id"]
            for n in nodes
            if "individual" in str(n.get("type", ""))
            and str(n["props"].get("full_name") or "").strip().lower()
            == full_name
            and full_name
        }
        for edge in edges:
            if edge["source"] in anchor_ids:
                other = by_id.get(edge["target"])
            elif edge["target"] in anchor_ids:
                other = by_id.get(edge["source"])
            else:
                continue
            if not other or "location" not in str(other.get("type", "")):
                continue
            props = other["props"]
            if props.get("county"):
                return (
                    _county_from_text(props["county"])
                    or str(props["county"]).strip(),
                    "graph Location neighbor county",
                )
            state = str(props.get("state") or "").upper()
            if props.get("city") and state in ("", "IN", "INDIANA"):
                county = _CITY_COUNTY.get(
                    str(props["city"]).strip().lower()
                )
                if county:
                    return county, "graph Location city (city->county map)"
        return None, ""

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        locations: List[OutputType] = []
        self._extracted_data = []
        param_county = None
        if self.params:
            param_county = (
                str(self.params.get("county") or "").strip() or None
            )
        for individual in data:
            parts = name_parts_for(individual)
            first = parts.get("first") or ""
            last = parts.get("last") or ""
            subject = (
                getattr(individual, "full_name", None)
                or f"{first} {last}".strip()
            )
            if not first or not last:
                self._incomplete(
                    "missing_name",
                    f"{SOURCE_LABEL}: full first and last name "
                    f"required for {subject or 'subject'}",
                )
                continue
            dob = full_dob_from_individual(individual)
            if not dob:
                self._incomplete(
                    "missing_full_dob",
                    f"{SOURCE_LABEL}: no full birth_date on the "
                    f"node for {subject}; the portal requires "
                    "first name + last name + full DOB + county "
                    "and has no partial-DOB mode — seed the full "
                    "birth date from a verified source first "
                    "(never guessed)",
                    prerequisites=[
                        "seed full birth_date (YYYY-MM-DD) on the "
                        "Individual from a verified source"
                    ],
                )
                continue
            county, county_basis = county_for_individual(
                individual, param_county
            )
            if not county:
                county, county_basis = self._graph_county(individual)
            if not county:
                self._incomplete(
                    "missing_county",
                    f"{SOURCE_LABEL}: county of current "
                    f"registration unknown for {subject}; seed a "
                    "county/address or pass the county launch "
                    "param — counties are never guessed or swept",
                    prerequisites=[
                        "seed county or Indiana city/address, or "
                        "pass county launch param"
                    ],
                )
                continue
            # Primary surname first, then known variants (a
            # registration may sit under a former surname). The
            # DOB+county gate makes a wrong-person hit
            # effectively impossible; stop at the first record.
            surnames = [last]
            for surname in alternate_surnames_for(individual):
                if surname and surname.lower() not in [
                    s.lower() for s in surnames
                ]:
                    surnames.append(surname)
            outcome: Optional[Dict[str, Any]] = None
            for surname in surnames[:4]:
                payload = {
                    "first": first,
                    "last": surname,
                    "date_of_birth": dob,
                    "county": county,
                }
                Logger.info(
                    self.sketch_id,
                    {
                        "message": (
                            f"[INDIANA_VOTER] Checking registration "
                            f"for {first} {surname} ({county} county)"
                        )
                    },
                )
                status, result = host_api_post(
                    "/trigger-indiana-voter", payload, timeout=300
                )
                if status != 200:
                    note_host_failure(
                        self, SOURCE_LABEL, subject, status,
                        result.get("error", ""),
                    )
                    outcome = None
                    break
                outcome = result
                if result.get("status") == "found":
                    outcome["searched_surname"] = surname
                    break
                if result.get("status") in ("blocked", "rejected"):
                    break
            if outcome is None:
                continue
            outcome["county_basis"] = county_basis
            result_status = str(outcome.get("status") or "")
            if result_status == "blocked":
                self._incomplete(
                    "blocked",
                    f"{SOURCE_LABEL}: portal presented a "
                    f"challenge/block for {subject}; not bypassed "
                    "— retry later in Mat's Chrome session",
                    checked=True,
                )
                continue
            if result_status == "rejected":
                rejects = "; ".join(
                    (outcome.get("verification") or {}).get("rejects")
                    or []
                )
                self._incomplete(
                    "wrong_person_guard",
                    f"{SOURCE_LABEL}: returned record rejected "
                    f"for {subject}: {rejects}",
                    checked=True,
                )
                continue
            if result_status == "incomplete":
                self._incomplete(
                    str(outcome.get("cause") or "host_incomplete"),
                    f"{SOURCE_LABEL}: "
                    f"{outcome.get('error') or 'host reported incomplete'} "
                    f"for {subject}",
                    checked=False,
                )
                continue
            if result_status != "found":
                self._incomplete(
                    "no_match",
                    f"{SOURCE_LABEL}: no registration record "
                    f"matched the exact name + DOB + {county} "
                    f"county for {subject} (name form, county, "
                    "or DOB may differ from the registration; "
                    "absence is not proof of non-registration "
                    "elsewhere)",
                    checked=True,
                )
                continue
            mark_subject(individual)
            record = outcome.get("record") or {}
            address_parts = outcome.get("address_parts") or {}
            location: Optional[Location] = None
            if (
                address_parts.get("street")
                and address_parts.get("city")
                and address_parts.get("zip")
            ):
                location = Location(
                    address=address_parts["street"],
                    city=address_parts["city"],
                    state=address_parts.get("state") or "IN",
                    country="US",
                    zip=address_parts["zip"],
                )
                stamp(
                    location,
                    source=SOURCE,
                    source_reported_at=record.get(
                        "registration_date"
                    )
                    or None,
                )
                attach_record_url(
                    location, PORTAL_URL,
                    enricher="individual_to_indiana_voter",
                    source=SOURCE,
                )
                locations.append(location)
            self._extracted_data.append(
                {
                    "individual": individual,
                    "location": location,
                    "outcome": outcome,
                }
            )
        return locations

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            location = extraction["location"]
            outcome = extraction["outcome"]
            record = outcome.get("record") or {}
            collected_at = outcome.get("collected_at") or datetime.now(
                timezone.utc
            ).isoformat()
            status_text = str(
                record.get("registration_status") or ""
            ).strip()
            is_active = status_text.lower().startswith("active")
            registration_date = record.get("registration_date") or None

            # Voter props on the subject (new props only; seeded
            # identity fields are never overwritten).
            for prop, value in (
                ("voter_registration_status", status_text or None),
                ("voter_registration_county", record.get("county")),
                ("voter_registration_date", registration_date),
                ("voter_precinct", record.get("precinct")),
                (
                    "voter_residence_address",
                    record.get("residence_address"),
                ),
                ("voter_registration_checked_at", collected_at),
                (
                    "voter_evidence_sha256",
                    outcome.get("evidence_sha256") or None,
                ),
            ):
                if value:
                    setattr(individual, prop, value)
            seed_key = person_key(
                individual.full_name or "",
                getattr(individual, "age", None),
            )
            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(individual, source=SOURCE))

            # Record Document with the evidence hash. The DOB
            # is not in the record by construction.
            doc = Document(
                title=(
                    "Indiana voter registration: "
                    f"{individual.full_name or 'subject'}"
                ),
                description=json.dumps(
                    {
                        "record": record,
                        "extra_fields": outcome.get("extra_fields")
                        or {},
                        "verification": outcome.get("verification")
                        or {},
                        "evidence_sha256": outcome.get(
                            "evidence_sha256"
                        ),
                        "county_basis": outcome.get("county_basis"),
                        "searched_surname": outcome.get(
                            "searched_surname"
                        ),
                        "collected_at": collected_at,
                        "note": (
                            "Exact-match portal record (name + "
                            "full DOB + county gate). Registration "
                            "address is the address on the "
                            "registration, not proof of current "
                            "residence."
                        ),
                    },
                    indent=1,
                    default=str,
                )[:12000],
                doc_type="Voter Registration Record",
                created_date=collected_at,
                author=SOURCE,
                hash_sha256=outcome.get("evidence_sha256") or None,
                source_url=PORTAL_URL,
            )
            stamp(
                doc, source=SOURCE,
                source_reported_at=registration_date,
            )
            self.create_node(doc)
            self.create_relationship(
                individual, doc, "HAS_RECORD",
                properties=provenance(SOURCE),
            )

            if location is not None:
                loc_key = (
                    "location:"
                    f"{location.address}|{location.city}|{location.zip}"
                    .lower()
                )
                if not tracker.node_seen(loc_key):
                    tracker.mark_node(loc_key)
                    self.create_node(location)
                if tracker.should_create_relationship(
                    seed_key, loc_key, "REGISTERED_AT"
                ):
                    prov = provenance(SOURCE)
                    # Address-verdict evidence dates: registration
                    # date anchors valid_from/source_reported_at;
                    # an Active status means the portal asserts
                    # this registration today, so last_reported
                    # is the collection date. Inactive records
                    # report only as of their registration date.
                    if registration_date:
                        prov["valid_from"] = str(registration_date)
                        prov["source_reported_at"] = str(
                            registration_date
                        )
                    prov["last_reported"] = (
                        str(collected_at)[:10]
                        if is_active
                        else str(registration_date or "") or None
                    )
                    prov["is_current"] = bool(is_active)
                    prov["is_current_basis"] = (
                        "active voter registration confirmed on "
                        "portal at collection; registration "
                        "address, not proven residence"
                        if is_active
                        else "registration not Active; address "
                        "reported as of registration date only"
                    )
                    prov["registration_status"] = status_text
                    prov["county"] = record.get("county") or ""
                    prov["evidence_sha256"] = (
                        outcome.get("evidence_sha256") or ""
                    )
                    self.create_relationship(
                        individual, location, "REGISTERED_AT",
                        properties={
                            k: v for k, v in prov.items()
                            if v is not None
                        },
                    )
            if not (
                isinstance(getattr(self, "_job_outcome", None), dict)
                and self._job_outcome.get("status") == "incomplete"
            ):
                self._job_outcome = {
                    "status": "succeeded",
                    "reason": (
                        f"{SOURCE_LABEL}: "
                        f"{status_text or 'record found'} in "
                        f"{record.get('county') or ''} county"
                        + (
                            f", registered {registration_date}"
                            if registration_date
                            else ""
                        )
                        + (
                            f", residence "
                            f"{record.get('residence_address')}"
                            if record.get("residence_address")
                            else ", no parseable residence address"
                        )
                    ),
                    "sources_checked": [SOURCE],
                    "sources_unchecked": [],
                    "suggested_prerequisites": [],
                }
        return results
