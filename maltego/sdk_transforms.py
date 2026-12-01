#!/usr/bin/env python3
"""Maltego transforms (maltego-transforms SDK) — TruePeopleSearch, Indiana MyCase and Indiana marriage licenses.

Eleven transforms share one lookup/detail engine and one fan-out:

TruePeopleSearch (transform set ``TruePeopleSearch``):

- ``TPS Person Search`` — input ``maltego.Person``. Name from
  ``person.fullname`` / ``person.name`` / the entity value; location
  from ``person.location`` / ``location.full``; age from ``person.age``.
  The standard Person entity has no location or age field, so in
  practice this usually runs as a name-only search.
- ``TPS Individual Search`` — input ``flowsint.Individual`` (see
  ``flowsint_entities.py``). Name, place of residence and age are
  first-class fields on the entity, so the lookup is location- and
  age-filtered whenever they are filled in. This is the precise path:
  use it when the correct person matters.
- ``TPS Person Detail`` / ``TPS Individual Detail`` — input a Person
  or Individual that carries a ``tps.detail_url`` property (i.e. a
  candidate returned by one of the search transforms). Opens that
  candidate's TPS detail profile and fans out its addresses, phones,
  emails, relatives and associates — without re-running the search.
  Use this when a search returned candidates but the detail fetch
  failed (``detail_error``), or when you want one specific
  candidate's full profile instead of the auto-selected one.
- ``TPS Phone Search`` — input ``flowsint.Phone``. Reverse phone
  lookup: the people TPS associates with the number (owner first),
  then the selected person's full detail fan-out.
- ``TPS Email Search`` — input ``flowsint.Email``. Same, by email
  address. TPS email coverage is sparse: a no-match is an honest
  no-match, not an error.
- ``TPS Address Search`` — input ``flowsint.Location``. Fans an
  address out to its current and prior residents (each a
  ``flowsint.Individual`` carrying ``tps.detail_url``, so the
  detail transforms can open them) and its neighboring addresses
  as Location nodes; property and tax facts go in the log message.

Indiana MyCase (transform set ``Indiana MyCase``):

- ``Indiana MyCase Search`` — input ``flowsint.Individual``. Searches
  Indiana's statewide court records (MyCase) by party name and emits
  one ``flowsint.CourtCase`` node per case plus the other parties as
  Individuals. Pages through all results (cap 50) instead of
  stopping at the first page, and applies a DOB filter when the
  input Individual carries a birth_date (a month range, e.g. October
  1991 → 10/01/1991–10/31/1991) to separate same-name parties. Each
  case carries the full charge record (original vs amended charge,
  dates, degree, disposition), party flags (active warrants,
  attorneys), status date, subtype, county, cross-references and
  document metadata; the full chronological docket is the node note
  and the complete structured case JSON is saved on the Kali host
  (``mycase.json_file``). Public MyCase users cannot download the
  case PDFs (CanDown is false), so only the document metadata is
  recorded. Reuses the ``MyCaseIndiana`` library (see README for the
  install path) — pure HTTP against
  the public MyCase JSON endpoints, no browser. The library does not
  bypass CAPTCHA: if MyCase answers with a CAPTCHA/access block the
  transform reports it instead of returning an empty result.

Indiana marriage licenses (transform set ``Indiana Marriage Licenses``):

- ``Indiana Marriage License Search`` — input ``flowsint.Individual``.
  Searches the Indiana Marriage License Public Lookup (MLPL,
  1993-present, all 92 counties) by applicant last name and emits the
  spouse of each matching license as an Individual, with the marriage
  date, county, license ID, book/page and officiant as properties.
  Implemented in ``mlpl.py`` — pure HTTP (session POST, results
  paging, detail fetch), no browser, no login.

LLM Enrichment (transform set ``LLM Enrichment``) — local
qwen3.5:9b on Kali via FLM (``llm.py``). Small, specialized
prompts only; deterministic parsing does everything it can first.
Everything the LLM produces is candidate data for the investigator
to review, stamped with the model and prompt version.

- ``LLM Docket Summary`` — input ``flowsint.CourtCase``. Re-fetches
  the case by number and asks the model for a short factual summary
  of the docket. Returns the case (same value, so Maltego merges it
  into the existing node) with ``mycase.docket_summary`` set.
- ``LLM Relationship Inference`` — input a ``flowsint.Individual``
  carrying ``tps.detail_url``. Opens the TPS detail profile and asks
  the model to infer each related person's relationship (spouse,
  sibling, parent, child) from names, ages and addresses, emitting
  ``flowsint.FamilyRelationship`` candidate nodes with the evidence
  cited. Inferences naming people who are not on the profile are
  dropped; "relative"/"associate" (no new information) is skipped.

Only the *default* (person) flow of tps.py is used here for the
person path. Phone / address / email reverse lookups use tps.py's
own ``phone_lookup`` / ``email_lookup`` / ``address_lookup``.

The lookup/detail work runs the blocking calls in a worker thread
via asyncio.to_thread.

Env vars (all optional):
  TPS_CAPTURE_DIR   capture/profile dir        (default: ~/.maltego/tps)
  TPS_HEADLESS      "0" → visible browser      (default: headless)
  TPS_REAL_CHROME   "0" → bundled browser      (default: installed Chrome)
  TPS_TIMEOUT_MS    navigation timeout         (default: 60000)
  TPS_MANUAL_WAIT   manual-CAPTCHA wait (s)    (default: 120)
  TPS_SAVE_HTML     "1" → dump HTML snapshots  (default: off)
  TPS_MIN_SCORE     drop candidates below this (default: 0 = keep all)
  TPS_EMIT_ALL_CANDIDATES
                  "1" → emit every candidate to the graph (default: off —
                  only the verified, selected candidate is emitted,
                  plus its detail fan-out; candidate cards still emit
                  unselected when no candidate verifies)
  MYCASE_MAX_CASES  max cases per MyCase run, paging (default: 50)
  MYCASE_DATA_DIR   where full case JSON is saved (default:
                    .../tps_project/data/mycase)
  MLPL_MAX_RESULTS  max licenses per MLPL run  (default: 20)
  LLM_BASE_URL      llama-server base URL (default:
                    http://100.113.80.121:52625/v1)
  LLM_MODEL         LLM model alias (default: qwen3.5:9b)
  LLM_TIMEOUT       LLM HTTP timeout in seconds (default: 300)

By default the search transforms emit only the selected candidate
and its detail fan-out. Selection is gated by person verification
(name agreement + corroboration): when no candidate verifies, or
two verify within the ambiguity margin, nothing is auto-selected
and no detail fans out. The other candidates are scored but not
returned to the graph. Set TPS_EMIT_ALL_CANDIDATES=1 to restore
the old behaviour of emitting every candidate above TPS_MIN_SCORE
(candidate cards emit unselected even when none verifies).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import List, Union

from maltego.entities import EmailAddress, Location, Person, PhoneNumber
from maltego.model.entity import MaltegoEntity
from maltego.model.exception import MaltegoException
from maltego.model.types import MATCHING_RULE_LOOSE, MATCHING_RULE_STRICT
from maltego.server import MaltegoContext, register_transform

from flowsint_entities import (
    CourtCase as FlowsintCourtCase,
)
from flowsint_entities import (
    Email as FlowsintEmail,
)
from flowsint_entities import (
    FamilyRelationship as FlowsintFamilyRelationship,
)
from flowsint_entities import (
    Individual as FlowsintIndividual,
)
from flowsint_entities import (
    Location as FlowsintLocation,
)
from flowsint_entities import (
    Phone as FlowsintPhone,
)
from llm import (
    DOCKET_SUMMARY_PROMPT_VERSION,
    DOCUMENT_SUMMARY_PROMPT_VERSION,
    PROFILE_SUMMARY_PROMPT_VERSION,
    RELATIONSHIP_PROMPT_VERSION,
    LLM_MODEL,
    LLMError,
    build_docket_summary_prompt,
    build_document_summary_prompt,
    build_profile_summary_prompt,
    build_relationship_prompt,
    chat_completion,
    parse_relationship_json,
)
from mlpl import MLPLError, record_spouse, search_licenses
from tps import (
    AddressOutcome,
    EmailOutcome,
    LookupOutcome,
    PhoneOutcome,
    TruePeopleSearch,
)

TRANSFORM_SET = "TruePeopleSearch"
MYCASE_SET = "Indiana MyCase"
MLPL_SET = "Indiana Marriage Licenses"
LLM_SET = "LLM Enrichment"

# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _clean_str(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _int_or_none(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _format_address(addr: dict | None) -> str | None:
    """Render an address record as 'Street, City, ST 12345'."""
    if not isinstance(addr, dict):
        return None

    street = _clean_str(addr.get("street"))
    city = _clean_str(addr.get("city"))
    state = _clean_str(addr.get("state"))
    zipc = _clean_str(addr.get("zip"))

    if not any((street, city, state, zipc)):
        return None

    tail = " ".join(p for p in (state, zipc) if p)  # "IN 47805"
    line2 = ", ".join(p for p in (city, tail) if p)  # "Terre Haute, IN 47805"
    if street and line2:
        return f"{street}, {line2}"
    return street or line2


def _add_address_props(ent: MaltegoEntity, addr: dict) -> None:
    for fld, disp, key in (
        ("location.street", "Street", "street"),
        ("location.city", "City", "city"),
        ("location.state", "State", "state"),
        ("location.zip", "ZIP", "zip"),
        ("location.county", "County", "county"),
    ):
        v = _clean_str(addr.get(key))
        if v:
            ent.set_property(fld, v, display_name=disp,
                             matching_rule=MATCHING_RULE_STRICT)


# ---------------------------------------------------------------------------
# blocking TPS work (runs in a worker thread)
# ---------------------------------------------------------------------------


def _build_client() -> TruePeopleSearch:
    """Build the TPS client from env config (shared by search + detail)."""
    capture_dir = Path(
        os.environ.get("TPS_CAPTURE_DIR", "~/.maltego/tps")
    ).expanduser()
    headless = os.environ.get("TPS_HEADLESS", "1") != "0"
    real_chrome = os.environ.get("TPS_REAL_CHROME", "1") != "0"
    save_html = os.environ.get("TPS_SAVE_HTML", "0") == "1"
    timeout_ms = int(os.environ.get("TPS_TIMEOUT_MS", "60000"))
    manual_wait = int(os.environ.get("TPS_MANUAL_WAIT", "120"))

    return TruePeopleSearch(
        capture_dir=capture_dir,
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait,
        save_html=save_html,
    )


def _run_lookup(
    name: str,
    location: str | None,
    query_age: int | None,
) -> LookupOutcome:
    """Run a person lookup (search + score + select + detail)."""
    tps = _build_client()
    return tps.lookup(
        subject_name=name,
        citystatezip=location,
        query_age=query_age,
        auto_select_best=True,
        interactive=False,
        prompt_for_missing=False,
        display_candidates=False,
        list_only=False,
    )


def _run_detail(name: str, detail_url: str):
    """Fetch one candidate's TPS detail profile by URL.

    Returns the RawResult from ``TruePeopleSearch.fetch_detail``:
    ``.ok`` and ``.structured["person"]`` on success, ``.error`` on
    failure. The caller decides how to report the failure.
    """
    tps = _build_client()
    return tps.fetch_detail(detail_url, subject_name=name)


def _run_phone_lookup(phone: str) -> PhoneOutcome:
    """Reverse phone lookup: people associated with ``phone``.

    Auto-selects the first candidate (TPS orders phone results by
    relevance, owner first) and attaches its detail page.
    """
    tps = _build_client()
    return tps.phone_lookup(phone, auto_select_best=True)


def _run_email_lookup(email: str) -> EmailOutcome:
    """Reverse email lookup: people associated with ``email``.

    Auto-selects the first candidate (TPS orders email results by
    relevance) and attaches its detail page.
    """
    tps = _build_client()
    return tps.email_lookup(email, auto_select_best=True)


def _run_address_lookup(
    address: str, citystatezip: str | None
) -> AddressOutcome:
    """Address lookup: residents + property details for ``address``."""
    tps = _build_client()
    return tps.address_lookup(address, citystatezip=citystatezip)


def _run_mycase_search(
    first: str | None,
    last: str,
    *,
    dob_start: str | None = None,
    dob_end: str | None = None,
    max_cases: int = 50,
) -> list[dict]:
    """Search Indiana MyCase by party name, paging through all results.

    Reuses Mat's ``MyCaseIndiana`` library (pure HTTP against the
    public MyCase JSON endpoints). The import is lazy so a missing
    install only breaks this transform, with a clear error.

    Pages with ``skip``/``take`` (20 per page, the library default)
    until a page comes back short or ``max_cases`` is reached, so a
    common name does not silently truncate at the first page.

    Args:
        first: First name, or None for last-name-only.
        last: Last name.
        dob_start: Optional DOB lower bound (MM/DD/YYYY — the format
            the MyCase website's date fields use).
        dob_end: Optional DOB upper bound (MM/DD/YYYY).
        max_cases: Hard cap on cases fetched (default 50).

    Returns:
        List of ``{case_token, detail_url, search_row, summary}``
        dicts from ``MyCaseClient.search_case_summaries``.
    """
    try:
        from mycase_indiana import MyCaseClient, MyCaseSearchQuery
    except ImportError as exc:
        raise RuntimeError(
            "mycase_indiana is not installed in the transform venv; "
            "run: pip install -e /path/to/MyCaseIndiana (see README)"
        ) from exc

    client = MyCaseClient()
    page_size = 20
    cases: list[dict] = []
    skip = 0
    while len(cases) < max_cases:
        query = MyCaseSearchQuery(
            first=first,
            last=last,
            skip=skip,
            take=min(page_size, max_cases - len(cases)),
            dob_start=dob_start,
            dob_end=dob_end,
        )
        page = client.search_case_summaries(query)
        if not page:
            break
        cases.extend(page)
        if len(page) < page_size:
            break
        skip += len(page)
    return cases[:max_cases]


def _dob_range_from_birth_date(
    birth_date: str | None,
) -> tuple[str | None, str | None]:
    """Turn a birth_date into a MyCase DOB filter range (MM/DD/YYYY).

    Accepts the forms the transform actually sees: ``October 1991``
    or ``Oct 1991`` (month + year → the whole month), ``1991-10`` or
    ``10/1991`` (same), ``1991`` (the whole year), and an exact
    ``MM/DD/YYYY`` date (start == end == that date). Returns
    ``(None, None)`` when the value does not parse, so the caller
    simply runs without a DOB filter.
    """
    import calendar
    import re
    from datetime import datetime

    if not birth_date:
        return None, None
    text = birth_date.strip()
    if not text:
        return None, None

    month_year = re.match(
        r"^(?:(\d{4})-(\d{1,2})|(\d{1,2})/(\d{4})|([A-Za-z]+)\s+(\d{4}))$",
        text,
    )
    if month_year:
        if month_year.group(1):
            year, month = int(month_year.group(1)), int(month_year.group(2))
        elif month_year.group(3):
            month, year = int(month_year.group(3)), int(month_year.group(4))
        else:
            try:
                month = datetime.strptime(month_year.group(5), "%B").month
            except ValueError:
                try:
                    month = datetime.strptime(month_year.group(5), "%b").month
                except ValueError:
                    return None, None
            year = int(month_year.group(6))
        if not 1 <= month <= 12 or not 1900 <= year <= 2100:
            return None, None
        last_day = calendar.monthrange(year, month)[1]
        return f"{month:02d}/01/{year}", f"{month:02d}/{last_day}/{year}"

    if re.match(r"^\d{4}$", text):
        year = int(text)
        if 1900 <= year <= 2100:
            return f"01/01/{year}", f"12/31/{year}"
        return None, None

    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
        try:
            when = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        stamp = when.strftime("%m/%d/%Y")
        return stamp, stamp
    return None, None


def _format_charge(charge: dict) -> str | None:
    """One charge as a single line: description, statute, degree,
    offense/arrest dates and disposition, plus the original charge
    when the case was amended (that distinction matters)."""
    desc = _clean_str(charge.get("OffenseDescription"))
    if not desc:
        return None
    bits = [desc]
    statute = _clean_str(charge.get("OffenseStatute"))
    if statute:
        bits[0] = f"{desc} ({statute})"
    degree = _clean_str(
        charge.get("OffenseDegree") or charge.get("OrigOffenseDegree")
    )
    if degree:
        bits.append(f"degree {degree}")
    offense_date = _clean_str(charge.get("OffenseDate"))
    if offense_date:
        bits.append(f"offense {offense_date}")
    arrest_date = _clean_str(charge.get("ArrestDate"))
    if arrest_date:
        bits.append(f"arrest {arrest_date}")
    disposition = _clean_str(charge.get("Disposition"))
    if disposition:
        bits.append(f"disposition: {disposition}")
    orig_desc = _clean_str(charge.get("OrigOffenseDescription"))
    orig_statute = _clean_str(charge.get("OrigOffenseStatute"))
    if orig_desc and orig_desc.casefold() != desc.casefold():
        orig = orig_desc
        if orig_statute:
            orig = f"{orig_desc} ({orig_statute})"
        bits.append(f"originally: {orig}")
    return " — ".join(bits)


def _format_docket(events: list, documents_note: str | None = None) -> str:
    """The full chronological docket as plain text for the case note.

    One line per event: date, type, description, comment, judge.
    Capped at ~6000 characters with a truncation marker — the full
    structured record lives in the saved case JSON.
    """
    lines = []
    for event in events:
        if not isinstance(event, dict):
            continue
        date = _clean_str(event.get("EventDate")) or ""
        etype = _clean_str(event.get("EventType")) or ""
        desc = _clean_str(event.get("Description")) or ""
        case_event = event.get("CaseEvent") or {}
        comment = (
            _clean_str(case_event.get("Comment"))
            if isinstance(case_event, dict)
            else None
        )
        judge = _clean_str(event.get("Judge")) or ""
        parts = [p for p in (date, etype, desc) if p]
        if comment:
            parts.append(f"({comment})")
        if judge:
            parts.append(f"Judge: {judge}")
        if parts:
            lines.append(" — ".join(parts))
    text = "\n".join(lines)
    if documents_note:
        text = f"{text}\n\nDocuments:\n{documents_note}" if text else (
            f"Documents:\n{documents_note}"
        )
    if len(text) > 6000:
        text = text[:6000].rstrip() + "\n… (truncated — see the full case JSON)"
    return text


def _save_case_json(case: dict, case_number: str) -> str | None:
    """Save the full structured case record on the Kali host and
    return its path, or None when the write fails (logged, never
    fatal — the graph still carries the summary)."""
    import json

    data_dir = Path(
        os.environ.get(
            "MYCASE_DATA_DIR",
            str(Path(__file__).resolve().parent / "data" / "mycase"),
        )
    )
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in case_number)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / f"{safe}.json"
        path.write_text(
            json.dumps(case, indent=2, default=str), encoding="utf-8"
        )
        return str(path)
    except OSError:
        return None


def _run_mlpl_search(
    last_name: str, first_name: str | None, max_results: int
) -> list:
    """Search the Indiana Marriage License Public Lookup by name."""
    return search_licenses(
        last_name,
        first_name,
        max_results=max_results,
        fetch_detail=True,
    )


def _first_names_match(a: str | None, b: str | None) -> bool:
    """First-name match tolerant of spelling variants (Mathew vs
    Matthew): equal, one a prefix of the other, or a high string
    similarity (difflib ratio >= 0.8) for names of 4+ letters.
    Used to recognise the subject among MyCase party names, where
    the same person can be spelled either way."""
    if not a or not b:
        return False
    a, b = a.casefold(), b.casefold()
    if a == b:
        return True
    if a.startswith(b) or b.startswith(a):
        return True
    if len(a) >= 4 and len(b) >= 4:
        import difflib

        return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8
    return False


def _split_full_name(full_name: str) -> tuple[str | None, str | None]:
    """Split a person's name into (first, last).

    Handles both ``First M. Last [Suffix]`` and ``Last, First M.``
    (the form MyCase party names arrive in).

    Args:
        full_name: A person's full name.

    Returns:
        Tuple of (first name, last name); either may be None when
        the input has too few parts.
    """
    raw = (full_name or "").strip()
    if "," in raw:
        last, rest = raw.split(",", 1)
        first = rest.strip().split()[0] if rest.strip() else ""
        return (first or None, last.strip() or None)
    parts = raw.split()
    if parts and parts[-1].strip(".,").casefold() in {
        "jr", "sr", "ii", "iii", "iv", "v",
    }:
        parts = parts[:-1]
    if not parts:
        return None, None
    if len(parts) == 1:
        return None, parts[0]
    return parts[0], parts[-1]


def _display_person_name(raw_name: str) -> str:
    """Render a raw person name as 'First M. Last'.

    Args:
        raw_name: A name in ``First M. Last`` or ``Last, First M.``
            form (any case).

    Returns:
        The name in First-Last order, or the input unchanged when it
        cannot be parsed.
    """
    if "," in raw_name:
        return _mlpl_display_name(raw_name)
    return raw_name.strip()


def _mlpl_display_name(raw_name: str) -> str:
    """Render an MLPL 'LAST, FIRST M.' name as 'First M. Last'.

    Args:
        raw_name: Applicant name as shown by MLPL.

    Returns:
        The name in First-Last order, or the input unchanged when it
        is not in 'LAST, FIRST' form.
    """
    if "," not in raw_name:
        return raw_name.strip()
    last, rest = raw_name.split(",", 1)
    first = rest.strip()
    if not first:
        return last.strip().title()
    return f"{first.title()} {last.strip().title()}"


def _middle_name_from_aliases(
    name: str | None, aliases: list[str]
) -> str | None:
    """Derive a middle name from TPS aliases.

    The person dict carries no middle-name field, but an alias often
    holds the full legal name ('Mathew Logan Conder' for subject
    'Mathew Conder'). A full middle name beats a bare initial.

    Args:
        name: The subject's display name.
        aliases: Alias strings from the person dict.

    Returns:
        The middle name, or None when no alias yields one.
    """
    first, last = _split_full_name(name or "")
    if not first or not last:
        return None
    best: str | None = None
    for alias in aliases:
        a_first, a_last = _split_full_name(alias)
        if not a_first or not a_last:
            continue
        if (
            a_first.casefold() != first.casefold()
            or a_last.casefold() != last.casefold()
        ):
            continue
        parts = alias.strip().split()
        if parts and parts[-1].strip(".,").casefold() in {
            "jr", "sr", "ii", "iii", "iv", "v",
        }:
            parts = parts[:-1]
        if len(parts) == 3:
            middle = parts[1].strip(".,")
            if len(middle) > 1:
                return middle
            if best is None:
                best = middle
    return best


# Property names for the identity fields a TPS person dict can fill,
# per entity class. The standard Person has no birth-date / middle-
# name / aliases property, so invented-but-readable names are used
# (set_property accepts undeclared properties — the tps.* properties
# on Person already rely on that).
INDIVIDUAL_IDENTITY_PROPS = {
    "first": "individual.first_name",
    "middle": "individual.middle_name",
    "last": "individual.last_name",
    "birth": "individual.birth_date",
    "aliases": "individual.aliases",
    "residence": "individual.place_of_residence",
}
PERSON_IDENTITY_PROPS = {
    "first": "person.firstnames",
    "middle": "person.middlename",
    "last": "person.lastname",
    "birth": "person.birthdate",
    "aliases": "person.aliases",
    "residence": "person.location",
}


def _enrich_person_entity(
    ent: MaltegoEntity,
    person: dict,
    identity_props: dict[str, str],
) -> None:
    """Fill a person entity from a TPS person detail dict.

    The search-result candidate card carries only name, age, city,
    state and detail URL. Everything below comes from the detail
    page and was previously dropped: birth month/year (``born`` —
    TPS gives month + year only, e.g. 'October 1991'), aliases, the
    first/middle/last name split, and the place of residence from
    the current address. The middle name is derived from the aliases
    (see :func:`_middle_name_from_aliases`).

    Args:
        ent: The person entity to enrich (candidate or reverse-lookup
            match).
        person: The person detail dict.
        identity_props: Property names for the identity fields, per
            the entity class (see ``*_IDENTITY_PROPS``).
    """
    born = _clean_str(person.get("born"))
    if born:
        ent.set_property(
            identity_props["birth"], born,
            display_name="Date of Birth",
            matching_rule=MATCHING_RULE_STRICT,
        )
    aliases = [
        str(a).strip() for a in (person.get("aliases") or [])
        if str(a).strip()
    ]
    if aliases:
        ent.set_property(
            identity_props["aliases"], "; ".join(aliases),
            display_name="Aliases",
            matching_rule=MATCHING_RULE_LOOSE,
        )
    name = _clean_str(
        person.get("name") or person.get("canonical_name")
    )
    if name:
        first, last = _split_full_name(name)
        if first:
            ent.set_property(
                identity_props["first"], first,
                display_name="First Name",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if last:
            ent.set_property(
                identity_props["last"], last,
                display_name="Last Name",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        middle = _middle_name_from_aliases(name, aliases)
        if middle:
            ent.set_property(
                identity_props["middle"], middle,
                display_name="Middle Name",
                matching_rule=MATCHING_RULE_LOOSE,
            )
    current = person.get("current_address")
    if isinstance(current, dict):
        city = _clean_str(current.get("city"))
        state = _clean_str(current.get("state"))
        if city or state:
            ent.set_property(
                identity_props["residence"],
                ", ".join(p for p in (city, state) if p),
                display_name="Place of Residence",
                matching_rule=MATCHING_RULE_LOOSE,
            )


# ---------------------------------------------------------------------------
# shared fan-out
# ---------------------------------------------------------------------------

# Entity types the fan-out can emit (standard + flowsint).
FanoutEntity = Union[
    Person, Location, PhoneNumber, EmailAddress,
    FlowsintIndividual, FlowsintLocation, FlowsintPhone, FlowsintEmail,
    FlowsintCourtCase,
]


def _emit_detail(
    person: dict,
    *,
    location_cls: type,
    phone_cls: type,
    email_cls: type,
    person_cls: type,
    age_prop: str,
    source_name: str | None = None,
    source_url: str | None = None,
) -> tuple[List[FanoutEntity], int, int, int, int]:
    """Build the detail fan-out for one person's TPS detail document.

    Emits the current address, previous addresses, phones, emails,
    possible relatives and possible associates from ``person`` (the
    ``person`` dict of a TPS structured detail document, i.e.
    ``LookupOutcome.person`` or ``fetch_detail(...).structured``).

    Args:
        person: The person detail dict.
        location_cls: Entity class for addresses.
        phone_cls: Entity class for phone numbers.
        email_cls: Entity class for email addresses.
        person_cls: Entity class for related people
            (``maltego.Person`` or ``flowsint.Individual``).
        age_prop: Property name for a related person's age.
        source_name: When given, every emitted entity gets
            ``flowsint.source`` set to it.
        source_url: When given, every emitted entity gets
            ``flowsint.source_url`` set to it (the detail page URL).

    Returns:
        Tuple of (entities, address count, phone count, email count,
        related-person count).
    """
    def _provenance(ent: MaltegoEntity) -> None:
        if source_name is None:
            return
        ent.set_property(
            "flowsint.source", source_name,
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        if source_url:
            ent.set_property(
                "flowsint.source_url", source_url,
                display_name="Source URL", matching_rule=MATCHING_RULE_LOOSE,
            )

    results: List[FanoutEntity] = []

    # ---------------------------------------------------------------
    # current address
    # ---------------------------------------------------------------
    current_addr = person.get("current_address")
    current_val = _format_address(current_addr)
    seen_addresses: set[str] = set()

    if current_val:
        seen_addresses.add(current_val.casefold())
        ent = location_cls(current_val, weight=90, link_label="Current address")
        _add_address_props(ent, current_addr or {})
        _provenance(ent)
        results.append(ent)

    # ---------------------------------------------------------------
    # previous addresses (dedupe against current)
    # ---------------------------------------------------------------
    for prev in person.get("previous_addresses", []) or []:
        value = _format_address(prev)
        if not value:
            continue
        key = value.casefold()
        if key in seen_addresses:
            continue
        seen_addresses.add(key)

        ent = location_cls(value, weight=60, link_label="Previous address")
        _add_address_props(ent, prev)

        period = prev.get("reported_period") or {}
        raw_period = _clean_str(period.get("raw"))
        if raw_period:
            ent.set_property(
                "tps.reported_period", raw_period,
                display_name="Reported period",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        _provenance(ent)
        results.append(ent)

    # ---------------------------------------------------------------
    # phones
    # ---------------------------------------------------------------
    seen_phones: set[str] = set()
    for phone in person.get("phones", []) or []:
        number = _clean_str(phone.get("number"))
        if not number:
            continue
        norm = number.lower()
        if norm in seen_phones:
            continue
        seen_phones.add(norm)

        ent = phone_cls(
            number,
            weight=85 if phone.get("possible_primary") else 70,
            link_label=(
                f"Phone ({phone['type']})" if phone.get("type") else "Phone"
            ),
        )
        if phone.get("type"):
            ent.set_property(
                "phone.type", phone["type"],
                display_name="Type",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if phone.get("carrier"):
            ent.set_property(
                "phone.carrier", phone["carrier"],
                display_name="Carrier",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if phone.get("last_reported"):
            ent.set_property(
                "tps.last_reported", phone["last_reported"],
                display_name="Last reported",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        ent.set_property(
            "tps.possible_primary",
            "true" if phone.get("possible_primary") else "false",
            display_name="Possible primary",
            matching_rule=MATCHING_RULE_STRICT,
        )
        if phone.get("url"):
            ent.set_property(
                "tps.detail_url", phone["url"],
                display_name="TPS Detail URL",
                matching_rule=MATCHING_RULE_STRICT,
            )
        _provenance(ent)
        results.append(ent)

    # ---------------------------------------------------------------
    # emails
    # ---------------------------------------------------------------
    seen_emails: set[str] = set()
    for email in person.get("emails", []) or []:
        value = _clean_str(email)
        if not value:
            continue
        norm = value.lower()
        if norm in seen_emails:
            continue
        seen_emails.add(norm)

        ent = email_cls(value, weight=60, link_label="Email")
        _provenance(ent)
        results.append(ent)

    # ---------------------------------------------------------------
    # relatives + associates (dedupe by name; a person in BOTH lists
    # gets one node whose relationship carries both values)
    # ---------------------------------------------------------------
    related_nodes: dict[str, MaltegoEntity] = {}
    related_rels: dict[str, str] = {}
    for section, label, rel_label, default_weight in (
        ("possible_relatives", "Possible relative", "relative", 40),
        ("possible_associates", "Possible associate", "associate", 30),
    ):
        for rel in person.get(section, []) or []:
            rel_name = _clean_str(rel.get("name"))
            if not rel_name:
                continue

            name_key = rel_name.casefold()
            if name_key in related_nodes:
                current = related_rels[name_key]
                if rel_label not in current.split(", "):
                    combined = f"{current}, {rel_label}"
                    related_rels[name_key] = combined
                    related_nodes[name_key].set_property(
                        "tps.relationship", combined,
                        display_name="Relationship",
                        matching_rule=MATCHING_RULE_STRICT,
                    )
                continue

            ent = person_cls(rel_name, weight=default_weight, link_label=label)
            age = _int_or_none(rel.get("age"))
            if age is not None:
                ent.set_property(
                    age_prop, age,
                    display_name="Age",
                    matching_rule=MATCHING_RULE_STRICT,
                )
            if rel.get("url"):
                ent.set_property(
                    "tps.detail_url", rel["url"],
                    display_name="TPS Detail URL",
                    matching_rule=MATCHING_RULE_STRICT,
                )
            ent.set_property(
                "tps.relationship", rel_label,
                display_name="Relationship",
                matching_rule=MATCHING_RULE_STRICT,
            )
            _provenance(ent)
            results.append(ent)
            related_nodes[name_key] = ent
            related_rels[name_key] = rel_label

    return results, len(seen_addresses), len(seen_phones), len(seen_emails), len(related_nodes)


def _emit_fanout(
    outcome: LookupOutcome,
    min_score: int,
    *,
    person_cls: type,
    location_cls: type,
    phone_cls: type,
    email_cls: type,
    age_prop: str,
    city_prop: str,
    state_prop: str,
    source_name: str | None = None,
    emit_all_candidates: bool = False,
    identity_props: dict[str, str] | None = None,
) -> tuple[List[FanoutEntity], int, int, int, int, int]:
    """Build the full fan-out for a lookup outcome.

    The selected (best-scoring) candidate only, unless
    ``emit_all_candidates`` is set — then every candidate above
    ``min_score`` is emitted, deduped by detail URL. Either way the
    selected candidate's detail is then fanned out via
    :func:`_emit_detail`.

    Args:
        outcome: LookupOutcome from tps.py (candidates + selected detail).
        min_score: Drop non-selected candidates below this score
            (only used when ``emit_all_candidates`` is set).
        person_cls: Entity class for candidates and related people
            (``maltego.Person`` or ``flowsint.Individual``).
        location_cls: Entity class for addresses.
        phone_cls: Entity class for phone numbers.
        email_cls: Entity class for email addresses.
        age_prop: Property name for a person's age on ``person_cls``.
        city_prop: Property name for a person's current city.
        state_prop: Property name for a person's current state.
        source_name: When given, every emitted entity gets
            ``flowsint.source`` set to it, and detail-derived entities
            get ``flowsint.source_url`` set to the selected candidate's
            TPS detail URL. Pass None to leave provenance off (the
            standard-entity transform keeps its original output).
        emit_all_candidates: When True, emit every scored candidate
            instead of only the selected one.
        identity_props: When given, the selected candidate is enriched
            from the detail dict (birth month/year, aliases, name
            parts, place of residence) via
            :func:`_enrich_person_entity`.

    Returns:
        Tuple of (entities, candidate count, address count, phone
        count, email count, related-person count).
    """
    person = outcome.person or {}
    selected_index = outcome.selected_index
    selected_detail_url: str | None = None
    for score in outcome.candidate_scores:
        if score.index == selected_index and score.candidate.detail_url:
            selected_detail_url = score.candidate.detail_url
            break

    def _provenance(ent: MaltegoEntity, source_url: str | None) -> None:
        if source_name is None:
            return
        ent.set_property(
            "flowsint.source", source_name,
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        if source_url:
            ent.set_property(
                "flowsint.source_url", source_url,
                display_name="Source URL", matching_rule=MATCHING_RULE_LOOSE,
            )

    results: List[FanoutEntity] = []

    # ---------------------------------------------------------------
    # candidate fan-out: the selected candidate only, unless the
    # operator asked for all candidates (TPS_EMIT_ALL_CANDIDATES=1).
    # Dedupe by detail URL, honour min_score in all-candidates mode.
    # ---------------------------------------------------------------
    seen_candidate_urls: set[str] = set()
    emitted_candidates = 0

    for score in outcome.candidate_scores:
        cand = score.candidate

        if not _clean_str(cand.name):
            continue
        if not emit_all_candidates and score.index != selected_index:
            continue
        if score.score < min_score and score.index != selected_index:
            continue
        if cand.detail_url in seen_candidate_urls:
            continue
        seen_candidate_urls.add(cand.detail_url)

        is_selected = score.index == selected_index
        ent = person_cls(
            cand.name,
            weight=100 if is_selected else max(20, min(80, 20 + score.score // 5)),
            link_label=f"TPS candidate (score {score.score})",
        )
        if cand.detail_url:
            ent.set_property(
                "tps.detail_url", cand.detail_url,
                display_name="TPS Detail URL",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if cand.age is not None:
            ent.set_property(
                age_prop, cand.age,
                display_name="Age",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if cand.current_city:
            ent.set_property(
                city_prop, cand.current_city,
                display_name="City",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if cand.current_state:
            ent.set_property(
                state_prop, cand.current_state,
                display_name="State",
                matching_rule=MATCHING_RULE_STRICT,
            )
        ent.set_property(
            "tps.score", str(score.score),
            display_name="TPS Score",
            matching_rule=MATCHING_RULE_LOOSE,
        )
        ent.set_property(
            "tps.match", "true" if is_selected else "false",
            display_name="Selected",
            matching_rule=MATCHING_RULE_STRICT,
        )
        if score.reasons:
            ent.set_property(
                "tps.score_reasons", "; ".join(score.reasons),
                display_name="Score reasons",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if is_selected:
            bg = _clean_str(person.get("background_profile"))
            if bg:
                ent.note = bg[:500]
            # The candidate card carries only name/age/city/state;
            # the detail dict fills in birth month/year, aliases,
            # name parts and place of residence.
            if identity_props is not None:
                _enrich_person_entity(ent, person, identity_props)
        _provenance(ent, cand.detail_url)
        results.append(ent)
        emitted_candidates += 1

    # ---------------------------------------------------------------
    # selected candidate's detail (addresses, phones, emails, people)
    # ---------------------------------------------------------------
    detail_results, n_addr, n_phone, n_email, n_people = _emit_detail(
        person,
        location_cls=location_cls,
        phone_cls=phone_cls,
        email_cls=email_cls,
        person_cls=person_cls,
        age_prop=age_prop,
        source_name=source_name,
        source_url=selected_detail_url,
    )
    results.extend(detail_results)

    return results, emitted_candidates, n_addr, n_phone, n_email, n_people


def _emit_reverse_fanout(
    outcome: Union[PhoneOutcome, EmailOutcome],
    *,
    person_cls: type,
    location_cls: type,
    phone_cls: type,
    email_cls: type,
    age_prop: str,
    city_prop: str,
    state_prop: str,
    source_name: str | None = None,
    match_label: str = "TPS match",
    identity_props: dict[str, str] | None = None,
) -> tuple[List[FanoutEntity], int, int, int, int, int]:
    """Build the fan-out for a reverse phone/email lookup outcome.

    Phone/Email outcomes mirror ``LookupOutcome`` but carry no
    candidate scores, and ``selected_index`` is 0-based. Only the
    selected (first, most relevant) candidate is emitted, plus its
    detail fan-out via :func:`_emit_detail`. When the detail fetch
    failed (``detail_error``) the candidate is still emitted alone,
    so the detail transforms can open it later.

    Args:
        outcome: PhoneOutcome or EmailOutcome from tps.py.
        person_cls: Entity class for the matched person and related
            people (``flowsint.Individual``).
        location_cls: Entity class for addresses.
        phone_cls: Entity class for phone numbers.
        email_cls: Entity class for email addresses.
        age_prop: Property name for a person's age on ``person_cls``.
        city_prop: Property name for a person's current city.
        state_prop: Property name for a person's current state.
        source_name: When given, every emitted entity gets
            ``flowsint.source`` set to it, and detail-derived entities
            get ``flowsint.source_url`` set to the selected
            candidate's TPS detail URL.
        match_label: Link label for the matched person.
        identity_props: When given, the matched person is enriched
            from the detail dict (birth month/year, aliases, name
            parts, place of residence) via
            :func:`_enrich_person_entity`.

    Returns:
        Tuple of (entities, candidate count, address count, phone
        count, email count, related-person count).

    Raises:
        MaltegoException: The lookup input was invalid.
    """
    if outcome.match_status == "invalid_input":
        raise MaltegoException(outcome.error or "invalid lookup input")

    person = outcome.person or {}
    selected = outcome.selected_candidate
    if selected is None and outcome.candidates:
        selected = outcome.candidates[0]

    results: List[FanoutEntity] = []
    if selected is None or not _clean_str(selected.name):
        return results, 0, 0, 0, 0, 0

    def _provenance(ent: MaltegoEntity, source_url: str | None) -> None:
        if source_name is None:
            return
        ent.set_property(
            "flowsint.source", source_name,
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        if source_url:
            ent.set_property(
                "flowsint.source_url", source_url,
                display_name="Source URL", matching_rule=MATCHING_RULE_LOOSE,
            )

    ent = person_cls(
        selected.name, weight=100, link_label=match_label,
    )
    if selected.detail_url:
        ent.set_property(
            "tps.detail_url", selected.detail_url,
            display_name="TPS Detail URL",
            matching_rule=MATCHING_RULE_STRICT,
        )
    if selected.age is not None:
        ent.set_property(
            age_prop, selected.age,
            display_name="Age",
            matching_rule=MATCHING_RULE_STRICT,
        )
    if selected.current_city:
        ent.set_property(
            city_prop, selected.current_city,
            display_name="City",
            matching_rule=MATCHING_RULE_STRICT,
        )
    if selected.current_state:
        ent.set_property(
            state_prop, selected.current_state,
            display_name="State",
            matching_rule=MATCHING_RULE_STRICT,
        )
    ent.set_property(
        "tps.match", "true",
        display_name="Selected",
        matching_rule=MATCHING_RULE_STRICT,
    )
    if person:
        bg = _clean_str(person.get("background_profile"))
        if bg:
            ent.note = bg[:500]
        # The candidate card carries only name/age/city/state; the
        # detail dict fills in birth month/year, aliases, name parts
        # and place of residence.
        if identity_props is not None:
            _enrich_person_entity(ent, person, identity_props)
    _provenance(ent, selected.detail_url)
    results.append(ent)

    detail_results, n_addr, n_phone, n_email, n_people = _emit_detail(
        person,
        location_cls=location_cls,
        phone_cls=phone_cls,
        email_cls=email_cls,
        person_cls=person_cls,
        age_prop=age_prop,
        source_name=source_name,
        source_url=selected.detail_url,
    )
    results.extend(detail_results)

    return results, 1, n_addr, n_phone, n_email, n_people


def _emit_address_fanout(
    outcome: AddressOutcome,
    *,
    person_cls: type,
    location_cls: type,
    age_prop: str,
    source_name: str | None = None,
) -> tuple[List[FanoutEntity], int, str]:
    """Build the fan-out for an address lookup outcome.

    Emits every resident (current and prior — TPS does not
    distinguish them in the parsed data) as a person entity carrying
    ``tps.detail_url``, so the detail transforms can open each one.
    Neighboring addresses from the parsed data are emitted as
    Location entities (weight 20, link "Neighboring address") with
    their property facts in the note. Property and tax facts are
    returned as a one-line summary for the log message: the input
    Location already is the address.

    Args:
        outcome: AddressOutcome from tps.py.
        person_cls: Entity class for residents
            (``flowsint.Individual``).
        location_cls: Entity class for neighboring addresses
            (``flowsint.Location``).
        age_prop: Property name for a person's age on ``person_cls``.
        source_name: When given, every emitted entity gets
            ``flowsint.source`` set to it and ``flowsint.source_url``
            set to the address page URL.

    Returns:
        Tuple of (entities, resident count, property summary string).

    Raises:
        MaltegoException: The address lookup failed.
    """
    if not outcome.ok:
        raise MaltegoException(outcome.error or "address lookup failed")

    def _provenance(ent: MaltegoEntity) -> None:
        if source_name is None:
            return
        ent.set_property(
            "flowsint.source", source_name,
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        if outcome.address_url:
            ent.set_property(
                "flowsint.source_url", outcome.address_url,
                display_name="Source URL", matching_rule=MATCHING_RULE_LOOSE,
            )

    results: List[FanoutEntity] = []
    seen: set[str] = set()
    for resident in outcome.residents or []:
        name = _clean_str(resident.get("name"))
        if not name:
            continue
        key = (_clean_str(resident.get("detail_url")) or name).casefold()
        if key in seen:
            continue
        seen.add(key)

        ent = person_cls(name, weight=70, link_label="Resident")
        if resident.get("detail_url"):
            ent.set_property(
                "tps.detail_url", resident["detail_url"],
                display_name="TPS Detail URL",
                matching_rule=MATCHING_RULE_STRICT,
            )
        age = _int_or_none(resident.get("age"))
        if age is not None:
            ent.set_property(
                age_prop, age,
                display_name="Age",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if resident.get("current_city"):
            ent.set_property(
                "individual.city", resident["current_city"],
                display_name="City",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if resident.get("current_state"):
            ent.set_property(
                "individual.state", resident["current_state"],
                display_name="State",
                matching_rule=MATCHING_RULE_STRICT,
            )
        _provenance(ent)
        results.append(ent)

    n_residents = len(results)

    prop = outcome.property or {}
    bits = []
    if prop.get("bedrooms") is not None:
        bits.append(f"{prop['bedrooms']} bed")
    if prop.get("bathrooms") is not None:
        bits.append(f"{prop['bathrooms']} bath")
    if prop.get("square_feet"):
        bits.append(f"{prop['square_feet']} sq ft")
    if prop.get("year_built"):
        bits.append(f"built {prop['year_built']}")
    summary = ", ".join(bits) if bits else "no property details parsed"

    # Tax history (latest assessment / estimated value) goes in the
    # log summary; neighbors become Location nodes so nothing the
    # parser returned is dropped.
    structured = getattr(outcome, "structured_document", None) or {}
    if not isinstance(structured, dict):
        structured = {}
    tax = structured.get("tax_history") or {}
    if isinstance(tax, dict):
        assessments = tax.get("tax_assessments") or []
        if assessments:
            latest = assessments[-1]
            if isinstance(latest, dict) and latest.get("tax_amount"):
                summary += (
                    f"; tax {latest.get('year')}: "
                    f"${latest['tax_amount']:,}"
                )
        values = tax.get("value_history") or []
        if values:
            latest = values[-1]
            if isinstance(latest, dict) and latest.get("estimated_value"):
                summary += (
                    f"; est. value {latest.get('year')}: "
                    f"${latest['estimated_value']:,}"
                )

    n_neighbors = 0
    seen_addr: set[str] = set()
    for neighbor in structured.get("neighbors") or []:
        if not isinstance(neighbor, dict):
            continue
        address = _clean_str(neighbor.get("address"))
        if not address:
            continue
        location = _clean_str(neighbor.get("location"))
        value = f"{address}, {location}" if location else address
        key = value.casefold()
        if key in seen_addr:
            continue
        seen_addr.add(key)
        facts = []
        size = neighbor.get("size") or {}
        if isinstance(size, dict):
            if size.get("bedrooms") is not None:
                facts.append(f"{size['bedrooms']} bed")
            if size.get("bathrooms") is not None:
                facts.append(f"{size['bathrooms']} bath")
            if size.get("square_feet"):
                facts.append(f"{size['square_feet']} sq ft")
        if neighbor.get("estimated_value"):
            facts.append(f"est. value ${neighbor['estimated_value']:,}")
        last_sold = neighbor.get("last_sold") or {}
        if isinstance(last_sold, dict) and last_sold.get("price"):
            facts.append(
                f"last sold ${last_sold['price']:,}"
                + (f" ({last_sold.get('date')})" if last_sold.get("date") else "")
            )
        nent = location_cls(
            value,
            weight=20,
            link_label="Neighboring address",
            note="; ".join(facts) if facts else None,
        )
        _provenance(nent)
        results.append(nent)
        n_neighbors += 1
    if n_neighbors:
        summary += f"; {n_neighbors} neighboring address(es)"

    return results, n_residents, summary


# ---------------------------------------------------------------------------
# shared detail-transform runner
# ---------------------------------------------------------------------------


async def _run_detail_transform(
    input_entity,
    context: MaltegoContext,
    *,
    name_props: tuple[str, ...],
    person_cls: type,
    location_cls: type,
    phone_cls: type,
    email_cls: type,
    age_prop: str,
    source_name: str | None,
) -> List[FanoutEntity]:
    """Run a detail transform: open one candidate's TPS profile.

    Reads the name (first non-empty of ``name_props`` or the entity
    value) and the ``tps.detail_url`` property, fetches that detail
    page, and returns its fan-out (addresses, phones, emails,
    relatives, associates). Raises MaltegoException when the input
    has no detail URL or the fetch fails.
    """
    name: str | None = None
    for prop in name_props:
        name = _clean_str(input_entity.get_property(prop))
        if name:
            break
    if not name:
        name = _clean_str(input_entity.value)

    detail_url = _clean_str(input_entity.get_property("tps.detail_url"))

    if not name:
        raise MaltegoException(
            "No person name in input. Set the name property or provide "
            "the name as the entity value."
        )
    if not detail_url:
        raise MaltegoException(
            "This entity has no tps.detail_url property, so there is no "
            "TPS profile to open. Run TPS Individual Search (or TPS "
            "Person Search) first, then run this transform on one of "
            "the candidate entities it returned."
        )

    try:
        detail = await asyncio.to_thread(_run_detail, name, detail_url)
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"TPS detail fetch failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"TPS detail fetch failed: {type(exc).__name__}: {exc}"
        ) from exc

    if not detail.ok:
        context.log.partial(
            f"TPS detail fetch failed: {detail.error or 'unknown error'}"
        )
        raise MaltegoException(
            f"TPS detail fetch failed: {detail.error or 'unknown error'}"
        )

    structured = detail.structured or {}
    person = structured.get("person") or {}
    if not person:
        raise MaltegoException(
            "TPS detail page loaded but contained no person data."
        )

    results, n_addr, n_phone, n_email, n_people = _emit_detail(
        person,
        location_cls=location_cls,
        phone_cls=phone_cls,
        email_cls=email_cls,
        person_cls=person_cls,
        age_prop=age_prop,
        source_name=source_name,
        source_url=detail.url or detail_url,
    )
    context.log.inform(
        f"Detail extracted: {n_addr} address(es), {n_phone} phone(s), "
        f"{n_email} email(s), {n_people} related person(s)."
    )
    return results


# ---------------------------------------------------------------------------
# transforms
# ---------------------------------------------------------------------------


@register_transform(
    display_name="TPS Person Search",
    description="Search TruePeopleSearch for a person and fan out the best-matching candidate's addresses, phones, emails, relatives and associates. Only the selected candidate is returned to the graph.",
    transform_set=TRANSFORM_SET,
)
async def tps_person_search(
    input_entity: Person, context: MaltegoContext
) -> List[Union[Person, Location, PhoneNumber, EmailAddress]]:
    # --- inputs --------------------------------------------------------
    name = (
        _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    location = _clean_str(input_entity.get_property("person.location")) or _clean_str(
        input_entity.get_property("location.full")
    )
    query_age = _int_or_none(input_entity.get_property("person.age"))
    min_score = int(os.environ.get("TPS_MIN_SCORE", "0"))

    if not name:
        raise MaltegoException(
            "No person name in input. Set person.fullname / person.name "
            "or provide the name as the entity value."
        )

    # --- lookup (blocking browser work runs off the event loop) -------
    try:
        outcome = await asyncio.to_thread(_run_lookup, name, location, query_age)
    except Exception as exc:  # noqa: BLE001
        context.log.partial(f"TPS lookup failed: {type(exc).__name__}: {exc}")
        raise MaltegoException(
            f"TPS lookup failed: {type(exc).__name__}: {exc}"
        ) from exc

    context.log.inform(
        f"Search status: {outcome.match_status} "
        f"({len(outcome.candidates)} candidate(s) from results page)"
    )

    # Person verification gates auto-selection: without a verified
    # candidate there is no match and no detail fan-out. In
    # emit-all mode the candidate cards still emit (unselected)
    # so the operator can pick manually.
    emit_all = os.environ.get("TPS_EMIT_ALL_CANDIDATES", "0") == "1"
    if not outcome.match_found:
        verification = outcome.verification or {}
        if verification.get("ambiguous"):
            context.log.partial(
                "Multiple TPS candidates verified within the ambiguity "
                "margin — none auto-selected. Review the candidates "
                "and pick manually."
            )
        elif outcome.candidates:
            context.log.partial(
                "No TPS candidate passed person verification (name "
                "agreement + corroboration) — none auto-selected."
            )
        if not emit_all:
            return []

    results, n_cand, n_addr, n_phone, n_email, n_people = _emit_fanout(
        outcome,
        min_score,
        person_cls=Person,
        location_cls=Location,
        phone_cls=PhoneNumber,
        email_cls=EmailAddress,
        age_prop="person.age",
        city_prop="location.city",
        state_prop="location.state",
        emit_all_candidates=emit_all,
        identity_props=PERSON_IDENTITY_PROPS,
    )
    context.log.inform(
        f"Emitted {n_cand} candidate(s), "
        f"{n_addr} address(es), "
        f"{n_phone} phone(s), "
        f"{n_email} email(s), "
        f"{n_people} related person(s)."
    )
    return results


@register_transform(
    display_name="TPS Individual Search",
    description="Search TruePeopleSearch for a flowsint Individual (name, place of residence and age as first-class fields) and fan out the best-matching candidate's addresses, phones, emails, relatives and associates. Only the selected candidate is returned to the graph.",
    transform_set=TRANSFORM_SET,
)
async def tps_individual_search(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[
    Union[FlowsintIndividual, FlowsintLocation, FlowsintPhone, FlowsintEmail]
]:
    # --- inputs --------------------------------------------------------
    # The Individual entity carries name, residence and age as visible
    # fields, so a location/age-filtered lookup is the normal case.
    # Fall back to the standard Person property names so an Individual
    # built from a Person keeps working.
    name = (
        _clean_str(input_entity.get_property("individual.full_name"))
        or _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    location = (
        _clean_str(input_entity.get_property("individual.place_of_residence"))
        or _clean_str(input_entity.get_property("person.location"))
        or _clean_str(input_entity.get_property("location.full"))
    )
    query_age = _int_or_none(
        input_entity.get_property("individual.age")
    ) or _int_or_none(input_entity.get_property("person.age"))
    min_score = int(os.environ.get("TPS_MIN_SCORE", "0"))

    if not name:
        raise MaltegoException(
            "No person name in input. Set individual.full_name on the "
            "Individual entity or provide the name as the entity value."
        )

    if not location:
        # A name-only search is the weak path: say so instead of
        # silently returning unfiltered candidates.
        context.log.partial(
            "No place of residence on the input Individual — searching "
            "by name only. Fill in individual.place_of_residence "
            "(e.g. 'Terre Haute, IN') for a location-filtered search."
        )

    # --- lookup (blocking browser work runs off the event loop) -------
    try:
        outcome = await asyncio.to_thread(_run_lookup, name, location, query_age)
    except Exception as exc:  # noqa: BLE001
        context.log.partial(f"TPS lookup failed: {type(exc).__name__}: {exc}")
        raise MaltegoException(
            f"TPS lookup failed: {type(exc).__name__}: {exc}"
        ) from exc

    context.log.inform(
        f"Search status: {outcome.match_status} "
        f"({len(outcome.candidates)} candidate(s) from results page)"
    )

    # Person verification gates auto-selection: without a verified
    # candidate there is no match and no detail fan-out. In
    # emit-all mode the candidate cards still emit (unselected)
    # so the operator can pick manually.
    emit_all = os.environ.get("TPS_EMIT_ALL_CANDIDATES", "0") == "1"
    if not outcome.match_found:
        verification = outcome.verification or {}
        if verification.get("ambiguous"):
            context.log.partial(
                "Multiple TPS candidates verified within the ambiguity "
                "margin — none auto-selected. Review the candidates "
                "and pick manually."
            )
        elif outcome.candidates:
            context.log.partial(
                "No TPS candidate passed person verification (name "
                "agreement + corroboration) — none auto-selected."
            )
        if not emit_all:
            return []

    results, n_cand, n_addr, n_phone, n_email, n_people = _emit_fanout(
        outcome,
        min_score,
        person_cls=FlowsintIndividual,
        location_cls=FlowsintLocation,
        phone_cls=FlowsintPhone,
        email_cls=FlowsintEmail,
        age_prop="individual.age",
        city_prop="individual.city",
        state_prop="individual.state",
        source_name="TruePeopleSearch",
        emit_all_candidates=emit_all,
        identity_props=INDIVIDUAL_IDENTITY_PROPS,
    )
    context.log.inform(
        f"Emitted {n_cand} candidate(s), "
        f"{n_addr} address(es), "
        f"{n_phone} phone(s), "
        f"{n_email} email(s), "
        f"{n_people} related person(s)."
    )
    return results


@register_transform(
    display_name="TPS Person Detail",
    description="Open a TPS candidate's detail profile (from its tps.detail_url property) and fan out its addresses, phones, emails, relatives and associates. Run this on a candidate returned by TPS Person Search.",
    transform_set=TRANSFORM_SET,
)
async def tps_person_detail(
    input_entity: Person, context: MaltegoContext
) -> List[Union[Person, Location, PhoneNumber, EmailAddress]]:
    return await _run_detail_transform(
        input_entity,
        context,
        name_props=("person.fullname", "person.name"),
        person_cls=Person,
        location_cls=Location,
        phone_cls=PhoneNumber,
        email_cls=EmailAddress,
        age_prop="person.age",
        source_name=None,
    )


@register_transform(
    display_name="TPS Individual Detail",
    description="Open a TPS candidate's detail profile (from its tps.detail_url property) and fan out its addresses, phones, emails, relatives and associates. Run this on a candidate returned by TPS Individual Search.",
    transform_set=TRANSFORM_SET,
)
async def tps_individual_detail(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[
    Union[FlowsintIndividual, FlowsintLocation, FlowsintPhone, FlowsintEmail]
]:
    return await _run_detail_transform(
        input_entity,
        context,
        name_props=("individual.full_name", "person.fullname", "person.name"),
        person_cls=FlowsintIndividual,
        location_cls=FlowsintLocation,
        phone_cls=FlowsintPhone,
        email_cls=FlowsintEmail,
        age_prop="individual.age",
        source_name="TruePeopleSearch",
    )


@register_transform(
    display_name="TPS Phone Search",
    description="Reverse phone lookup on TruePeopleSearch: the people associated with the number (owner first) and the selected person's addresses, phones, emails, relatives and associates.",
    transform_set=TRANSFORM_SET,
)
async def tps_phone_search(
    input_entity: FlowsintPhone, context: MaltegoContext
) -> List[
    Union[FlowsintIndividual, FlowsintLocation, FlowsintPhone, FlowsintEmail]
]:
    number = (
        _clean_str(input_entity.get_property("phone.number"))
        or _clean_str(input_entity.value)
    )
    if not number:
        raise MaltegoException(
            "No phone number in input. Set phone.number on the Phone "
            "entity or provide the number as the entity value."
        )

    try:
        outcome = await asyncio.to_thread(_run_phone_lookup, number)
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"TPS phone lookup failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"TPS phone lookup failed: {type(exc).__name__}: {exc}"
        ) from exc

    context.log.inform(
        f"Search status: {outcome.match_status} "
        f"({len(outcome.candidates)} candidate(s) from results page)"
    )

    if outcome.match_status == "search_error":
        raise MaltegoException(
            f"TPS phone search failed: {outcome.error or 'unknown error'}"
        )
    if not outcome.candidates:
        return []

    results, n_cand, n_addr, n_phone, n_email, n_people = _emit_reverse_fanout(
        outcome,
        person_cls=FlowsintIndividual,
        location_cls=FlowsintLocation,
        phone_cls=FlowsintPhone,
        email_cls=FlowsintEmail,
        age_prop="individual.age",
        city_prop="individual.city",
        state_prop="individual.state",
        source_name="TruePeopleSearch",
        match_label="TPS phone match (owner)",
        identity_props=INDIVIDUAL_IDENTITY_PROPS,
    )
    context.log.inform(
        f"Emitted {n_cand} person(s), "
        f"{n_addr} address(es), "
        f"{n_phone} phone(s), "
        f"{n_email} email(s), "
        f"{n_people} related person(s)."
    )
    return results


@register_transform(
    display_name="TPS Email Search",
    description="Reverse email lookup on TruePeopleSearch: the people associated with the address and the selected person's addresses, phones, emails, relatives and associates. TPS email coverage is sparse — a no-match is an honest no-match, not an error.",
    transform_set=TRANSFORM_SET,
)
async def tps_email_search(
    input_entity: FlowsintEmail, context: MaltegoContext
) -> List[
    Union[FlowsintIndividual, FlowsintLocation, FlowsintPhone, FlowsintEmail]
]:
    email = (
        _clean_str(input_entity.get_property("email.address"))
        or _clean_str(input_entity.value)
    )
    if not email:
        raise MaltegoException(
            "No email address in input. Set email.address on the Email "
            "entity or provide the address as the entity value."
        )

    try:
        outcome = await asyncio.to_thread(_run_email_lookup, email)
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"TPS email lookup failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"TPS email lookup failed: {type(exc).__name__}: {exc}"
        ) from exc

    context.log.inform(
        f"Search status: {outcome.match_status} "
        f"({len(outcome.candidates)} candidate(s) from results page)"
    )

    if outcome.match_status == "search_error":
        raise MaltegoException(
            f"TPS email search failed: {outcome.error or 'unknown error'}"
        )
    if not outcome.candidates:
        return []

    results, n_cand, n_addr, n_phone, n_email, n_people = _emit_reverse_fanout(
        outcome,
        person_cls=FlowsintIndividual,
        location_cls=FlowsintLocation,
        phone_cls=FlowsintPhone,
        email_cls=FlowsintEmail,
        age_prop="individual.age",
        city_prop="individual.city",
        state_prop="individual.state",
        source_name="TruePeopleSearch",
        match_label="TPS email match",
        identity_props=INDIVIDUAL_IDENTITY_PROPS,
    )
    context.log.inform(
        f"Emitted {n_cand} person(s), "
        f"{n_addr} address(es), "
        f"{n_phone} phone(s), "
        f"{n_email} email(s), "
        f"{n_people} related person(s)."
    )
    return results


@register_transform(
    display_name="TPS Address Search",
    description="Address lookup on TruePeopleSearch: fans an address out to its current and prior residents, each carrying a TPS detail URL for the detail transforms.",
    transform_set=TRANSFORM_SET,
)
async def tps_address_search(
    input_entity: FlowsintLocation, context: MaltegoContext
) -> List[Union[FlowsintIndividual, FlowsintLocation]]:
    address = (
        _clean_str(input_entity.get_property("location.full"))
        or _clean_str(input_entity.value)
    )
    citystatezip: str | None = None

    if not address:
        # Compose from the structured fields: street as the address,
        # city/state/ZIP as the citystatezip filter.
        street = _clean_str(input_entity.get_property("location.street"))
        city = _clean_str(input_entity.get_property("location.city"))
        state = _clean_str(input_entity.get_property("location.state"))
        zipc = _clean_str(input_entity.get_property("location.zip"))
        if street and (city or state):
            address = street
            csz_parts = []
            if city:
                csz_parts.append(city)
            st_zip = " ".join(p for p in (state, zipc) if p)
            if st_zip:
                csz_parts.append(st_zip)
            citystatezip = ", ".join(csz_parts)

    if not address:
        raise MaltegoException(
            "No address in input. Set location.full on the Location "
            "entity (e.g. '1911 Spang Ave, Terre Haute, IN 47805') or "
            "provide the address as the entity value."
        )

    try:
        outcome = await asyncio.to_thread(
            _run_address_lookup, address, citystatezip
        )
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"TPS address lookup failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"TPS address lookup failed: {type(exc).__name__}: {exc}"
        ) from exc

    results, n_residents, prop_summary = _emit_address_fanout(
        outcome,
        person_cls=FlowsintIndividual,
        location_cls=FlowsintLocation,
        age_prop="individual.age",
        source_name="TruePeopleSearch",
    )
    context.log.inform(
        f"Emitted {n_residents} resident(s). "
        f"Property: {prop_summary}."
    )
    return results


@register_transform(
    display_name="Indiana MyCase Search",
    description="Search Indiana's statewide court records (MyCase) by party name and fan out one CourtCase node per case plus the other parties as Individuals.",
    transform_set=MYCASE_SET,
)
async def mycase_search(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[Union[FlowsintIndividual, FlowsintCourtCase]]:
    name = (
        _clean_str(input_entity.get_property("individual.full_name"))
        or _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    if not name:
        raise MaltegoException(
            "No person name in input. Set individual.full_name on the "
            "Individual entity or provide the name as the entity value."
        )
    first, last = _split_full_name(name)
    if not last:
        raise MaltegoException(
            f"Could not split a last name from {name!r}."
        )
    max_cases = int(os.environ.get("MYCASE_MAX_CASES", "50"))

    # DOB filter (Oct 1991 → 10/01/1991–10/31/1991): separates the
    # subject from a same-name party in another county. The filter
    # only applies when the input Individual carries a birth_date.
    birth_date = (
        _clean_str(input_entity.get_property("individual.birth_date"))
        or _clean_str(input_entity.get_property("person.birthdate"))
    )
    dob_start, dob_end = _dob_range_from_birth_date(birth_date)

    async def _search(dob: tuple[str | None, str | None]) -> list[dict]:
        return await asyncio.to_thread(
            _run_mycase_search,
            first,
            last,
            dob_start=dob[0],
            dob_end=dob[1],
            max_cases=max_cases,
        )

    try:
        cases = await _search((dob_start, dob_end))
    except RuntimeError as exc:
        raise MaltegoException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"MyCase search failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"MyCase search failed: {type(exc).__name__}: {exc}"
        ) from exc

    if not cases and dob_start:
        # A DOB filter that returns nothing may mean the date format
        # is wrong rather than no cases existing — retry unfiltered
        # and say so, instead of reporting an empty result.
        context.log.partial(
            "MyCase DOB filter returned no cases — retrying without "
            "it; the filter may not match this person's records."
        )
        try:
            cases = await _search((None, None))
        except Exception as exc:  # noqa: BLE001
            raise MaltegoException(
                f"MyCase search failed: {type(exc).__name__}: {exc}"
            ) from exc

    if not cases:
        context.log.inform(f"No MyCase records found for {name}.")
        return []

    results: List[Union[FlowsintIndividual, FlowsintCourtCase]] = []
    n_cases = 0
    n_parties = 0
    n_blocked = 0

    for case in cases:
        summary = case.get("summary") or {}
        row = case.get("search_row") or {}

        # CAPTCHA / access markers come back as plain JSON — never
        # a silent empty result.
        if (
            summary.get("CaptchaKey")
            or summary.get("AccessDenied")
            or summary.get("InvalidToken")
            or summary.get("CaseNotFound")
        ):
            n_blocked += 1
            continue

        case_number = _clean_str(
            summary.get("CaseNumber") or row.get("CaseNumber")
        )
        if not case_number:
            continue

        # Verification (logic borrowed from the bridge tool): the case
        # must actually involve the searched name, in its style or
        # among its parties.
        style = _clean_str(
            summary.get("Style") or row.get("Style")
        ) or ""
        parties = summary.get("Parties") or []
        party_names = [
            _clean_str(p.get("Name")) or ""
            for p in parties
            if isinstance(p, dict)
        ]
        if last.casefold() not in style.casefold() and not any(
            last.casefold() in pn.casefold() for pn in party_names
        ):
            context.log.partial(
                f"Skipping case {case_number}: no party matches {last}."
            )
            continue

        case_type = _clean_str(
            summary.get("CaseType") or row.get("CaseType")
        )
        detail_url = case.get("detail_url") or ""
        charges = summary.get("Charges") or []
        charge_texts = [
            text
            for text in (
                _format_charge(c) for c in charges if isinstance(c, dict)
            )
            if text
        ]

        events = summary.get("Events") or []

        # Documents attach to docket events. Public MyCase users
        # cannot download the PDFs (CanDown is false on every one
        # checked), so the metadata is recorded and the full record
        # is saved as JSON — the content itself is not retrievable
        # through the public portal.
        doc_bits = []
        for event in events:
            if not isinstance(event, dict):
                continue
            for doc in event.get("EventDocuments") or []:
                if not isinstance(doc, dict):
                    continue
                dname = _clean_str(
                    doc.get("Name") or doc.get("Filename") or "Document"
                )
                parts = [dname]
                if doc.get("PageCount"):
                    parts.append(f"{doc['PageCount']} pp")
                if doc.get("EffectiveDate"):
                    parts.append(str(doc["EffectiveDate"])[:10])
                doc_bits.append(" ".join(parts))
        top_docs = summary.get("Documents") or []
        for doc in top_docs:
            if not isinstance(doc, dict):
                continue
            dname = _clean_str(
                doc.get("Description") or doc.get("DocumentType") or "Document"
            )
            if dname:
                doc_bits.append(dname)
        documents_text = "; ".join(doc_bits) if doc_bits else None

        docket_text = _format_docket(events, documents_text)
        json_file = await asyncio.to_thread(_save_case_json, case, case_number)

        cross_refs = summary.get("CrossRefs") or []
        cross_bits = []
        for ref in cross_refs:
            if not isinstance(ref, dict):
                continue
            items = ref.get("Items") or []
            for item in items:
                if isinstance(item, dict) and item.get("Value"):
                    rtype = _clean_str(ref.get("Type")) or "Cross-ref"
                    cross_bits.append(f"{rtype}: {item['Value']}")
        cross_text = "; ".join(cross_bits) if cross_bits else None

        ent = FlowsintCourtCase(
            case_number,
            weight=70,
            link_label=f"MyCase {case_type}" if case_type else "MyCase case",
            note=docket_text or None,
        )
        for fld, disp, value in (
            ("court_case.status", "Status",
             _clean_str(summary.get("CaseStatus") or row.get("CaseStatus"))),
            ("court_case.court", "Court",
             _clean_str(summary.get("Court") or row.get("Court"))),
            ("court_case.filing_date", "Filing Date",
             _clean_str(summary.get("FileDate") or row.get("FileDate"))),
            ("court_case.case_type", "Case Type", case_type),
            ("court_case.parties", "Parties",
             "; ".join(pn for pn in party_names if pn) or None),
            ("court_case.charges", "Charges",
             "; ".join(charge_texts) or None),
            ("court_case.url", "URL", detail_url or None),
            ("mycase.style", "Case Style", style or None),
            ("mycase.status_date", "Status Date",
             _clean_str(summary.get("CaseStatusDate"))),
            ("mycase.subtype", "Case Subtype",
             _clean_str(summary.get("CaseSubType"))),
            ("mycase.county_code", "County Code",
             _clean_str(summary.get("CountyCode"))),
            ("mycase.cross_refs", "Cross References", cross_text),
            ("mycase.documents", "Case Documents", documents_text),
            ("mycase.json_file", "Full Case JSON", json_file),
        ):
            if value:
                ent.set_property(
                    fld, value, display_name=disp,
                    matching_rule=MATCHING_RULE_LOOSE,
                )
        if events:
            ent.set_property(
                "mycase.docket_events", len(events),
                display_name="Docket Events",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        ent.set_property(
            "flowsint.source", "Indiana MyCase",
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        if detail_url:
            ent.set_property(
                "flowsint.source_url", detail_url,
                display_name="Source URL",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        results.append(ent)
        n_cases += 1

        # Other parties as Individuals (the subject is the input node).
        for party in parties:
            if not isinstance(party, dict):
                continue
            pname = _clean_str(party.get("Name"))
            if not pname:
                continue
            p_first, p_last = _split_full_name(pname)
            if (
                p_last
                and p_last.casefold() == last.casefold()
                and (not first or _first_names_match(p_first, first))
            ):
                continue

            pent = FlowsintIndividual(
                _display_person_name(pname),
                weight=50,
                link_label=_clean_str(party.get("PartyType")) or "Party",
            )
            pent.set_property(
                "mycase.party_type",
                _clean_str(party.get("PartyType")) or "Party",
                display_name="MyCase Party Type",
                matching_rule=MATCHING_RULE_STRICT,
            )
            pent.set_property(
                "mycase.case_number", case_number,
                display_name="MyCase Case Number",
                matching_rule=MATCHING_RULE_STRICT,
            )
            dob = _clean_str(party.get("DOB"))
            if dob:
                pent.set_property(
                    "individual.birth_date", dob,
                    display_name="Date of Birth",
                    matching_rule=MATCHING_RULE_STRICT,
                )
            addr = party.get("Address") or {}
            if isinstance(addr, dict):
                if addr.get("City"):
                    pent.set_property(
                        "individual.city", addr["City"],
                        display_name="Current City",
                        matching_rule=MATCHING_RULE_STRICT,
                    )
                if addr.get("State"):
                    pent.set_property(
                        "individual.state", addr["State"],
                        display_name="Current State",
                        matching_rule=MATCHING_RULE_STRICT,
                    )
            warrants = party.get("ActiveWarrants")
            if isinstance(warrants, int) and warrants > 0:
                pent.set_property(
                    "mycase.warrants", warrants,
                    display_name="MyCase Active Warrants",
                    matching_rule=MATCHING_RULE_STRICT,
                )
            attorneys = party.get("Attorneys") or []
            attorney_names = [
                _clean_str(a.get("Name"))
                for a in attorneys
                if isinstance(a, dict) and a.get("Name")
            ]
            if attorney_names:
                pent.set_property(
                    "mycase.attorneys", "; ".join(attorney_names),
                    display_name="MyCase Attorneys",
                    matching_rule=MATCHING_RULE_LOOSE,
                )
            pent.set_property(
                "flowsint.source", "Indiana MyCase",
                display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
            )
            if detail_url:
                pent.set_property(
                    "flowsint.source_url", detail_url,
                    display_name="Source URL",
                    matching_rule=MATCHING_RULE_LOOSE,
                )
            results.append(pent)
            n_parties += 1

    if n_blocked and n_cases == 0:
        raise MaltegoException(
            "MyCase returned a CAPTCHA/access block for every case — "
            "retry later or check the cases by hand at mycase.in.gov."
        )
    if n_blocked:
        context.log.partial(
            f"{n_blocked} case(s) skipped: MyCase returned a "
            "CAPTCHA/access block."
        )
    context.log.inform(
        f"Emitted {n_cases} case(s) and {n_parties} other partie(s)."
    )
    return results


@register_transform(
    display_name="Indiana Marriage License Search",
    description="Search the Indiana Marriage License Public Lookup (MLPL, 1993-present, all 92 counties) by applicant name and fan out the spouse of each matching license.",
    transform_set=MLPL_SET,
)
async def mlpl_search(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[FlowsintIndividual]:
    name = (
        _clean_str(input_entity.get_property("individual.full_name"))
        or _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    if not name:
        raise MaltegoException(
            "No person name in input. Set individual.full_name on the "
            "Individual entity or provide the name as the entity value."
        )
    first, last = _split_full_name(name)
    if not last:
        raise MaltegoException(
            f"Could not split a last name from {name!r}."
        )
    max_results = int(os.environ.get("MLPL_MAX_RESULTS", "20"))

    try:
        records = await asyncio.to_thread(
            _run_mlpl_search, last, first, max_results
        )
    except MLPLError as exc:
        raise MaltegoException(f"MLPL search failed: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        context.log.partial(
            f"MLPL search failed: {type(exc).__name__}: {exc}"
        )
        raise MaltegoException(
            f"MLPL search failed: {type(exc).__name__}: {exc}"
        ) from exc

    if not records:
        context.log.inform(f"No marriage licenses found for {name}.")
        return []

    from mlpl import record_spouse

    results: List[FlowsintIndividual] = []
    seen: set[str] = set()
    for record in records:
        spouse_raw = record_spouse(record, last, first)
        if spouse_raw is None:
            continue
        # MLPL lists the same marriage twice sometimes — dedupe on
        # spouse + date + county.
        key = (
            spouse_raw.casefold(),
            record.marriage_date or "",
            record.county or "",
        )
        if key in seen:
            continue
        seen.add(key)

        spouse_name = _mlpl_display_name(spouse_raw)
        link_bits = [
            p for p in (record.marriage_date, record.county) if p
        ]
        link_label = (
            f"Spouse (married {', '.join(link_bits)})"
            if link_bits
            else "Spouse"
        )
        ent = FlowsintIndividual(
            spouse_name, weight=60, link_label=link_label
        )
        ent.set_property(
            "mlpl.relationship", "spouse",
            display_name="Marriage Relationship",
            matching_rule=MATCHING_RULE_STRICT,
        )
        if record.marriage_date:
            ent.set_property(
                "mlpl.marriage_date", record.marriage_date,
                display_name="Marriage Date",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if record.county:
            ent.set_property(
                "mlpl.county", record.county,
                display_name="Marriage County",
                matching_rule=MATCHING_RULE_STRICT,
            )
        ent.set_property(
            "mlpl.license_id", record.license_id,
            display_name="Marriage License ID",
            matching_rule=MATCHING_RULE_STRICT,
        )
        ent.set_property(
            "mlpl.detail_url", record.detail_url,
            display_name="MLPL Detail URL",
            matching_rule=MATCHING_RULE_STRICT,
        )
        if record.license_number:
            ent.set_property(
                "mlpl.license_number", record.license_number,
                display_name="Marriage License No.",
                matching_rule=MATCHING_RULE_STRICT,
            )
        if record.officiant:
            ent.set_property(
                "mlpl.officiant", record.officiant,
                display_name="Marriage Officiant",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if record.book:
            ent.set_property(
                "mlpl.book", record.book,
                display_name="Marriage Book",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        if record.page:
            ent.set_property(
                "mlpl.page", record.page,
                display_name="Marriage Page",
                matching_rule=MATCHING_RULE_LOOSE,
            )
        ent.set_property(
            "flowsint.source", "Indiana Marriage License Public Lookup",
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        ent.set_property(
            "flowsint.source_url", record.detail_url,
            display_name="Source URL", matching_rule=MATCHING_RULE_LOOSE,
        )
        results.append(ent)

    context.log.inform(
        f"Emitted {len(results)} spouse(s) from "
        f"{len(records)} license(s)."
    )
    return results


def _mlpl_spouses_for(
    first: str | None, last: str | None
) -> list[dict]:
    """Marriage records for one person, as spouse entries.

    Each entry carries the spouse's display name, marriage date,
    county and license id. Raises nothing — an MLPL failure returns
    [] so the caller can carry on without marriage data (and say so).
    """
    if not last:
        return []
    try:
        records = _run_mlpl_search(last, first, max_results=20)
    except MLPLError:
        return []
    out: list[dict] = []
    for record in records:
        spouse_raw = record_spouse(record, last, first)
        if not spouse_raw:
            continue
        out.append(
            {
                "spouse": _mlpl_display_name(spouse_raw),
                "spouse_raw": spouse_raw,
                "marriage_date": record.marriage_date,
                "county": record.county,
                "license_id": record.license_id,
            }
        )
    return out


def _middle_initial(name: str) -> str | None:
    """The middle initial of a name, or None.

    Works for both "First M. Last" and "LAST, FIRST M." forms.
    """
    raw = name or ""
    parts = raw.replace(",", " ").split()
    if not parts:
        return None
    if "," in raw:
        cand = parts[2] if len(parts) >= 3 else None
    else:
        cand = parts[1] if len(parts) >= 3 else None
    if not cand:
        return None
    cand = cand.strip(".").upper()
    if len(cand) == 1 and cand.isalpha():
        return cand
    return None


def _spouse_name_matches(tps_name: str, spouse_name: str) -> bool:
    """Does a TPS profile name name the same person as an MLPL spouse?

    The spouse may appear under a married name on the profile
    ("Denise M Conder") and under a maiden name on the license
    ("Denise M. Dunkley"), so a plain equality check fails. Match on
    first name (spelling-tolerant) plus either the same last name
    or the same middle initial.
    """
    t_first, t_last = _split_full_name(tps_name)
    s_first, s_last = _split_full_name(spouse_name)
    if not t_first or not s_first:
        return False
    if not _first_names_match(t_first, s_first):
        return False
    if t_last and s_last and t_last.casefold() == s_last.casefold():
        return True
    t_mid = _middle_initial(tps_name)
    s_mid = _middle_initial(spouse_name)
    return bool(t_mid and s_mid and t_mid == s_mid)


def _apply_spouse_overrides(
    inferences: list[dict],
    spouses: list[dict],
    known: dict,
    subject_name: str,
) -> list[dict]:
    """Force marriage-record spouses to be spouses, deterministically.

    A marriage record is a fact, not a model guess: if the model
    called a spouse a sibling (or omitted them), correct it here.
    Only people on the TPS profile (``known``) are touched, so the
    "no invented people" rule still holds. The evidence cites the
    license, so the investigator can see why the call was made.
    """
    # Map each spouse record onto the profile person it names.
    spouse_for: dict[str, dict] = {}
    for spouse in spouses:
        for key, slot in known.items():
            if _spouse_name_matches(slot["name"], spouse["spouse"]):
                spouse_for[key] = spouse
                break
    if not spouse_for:
        return inferences

    def citation(spouse: dict) -> str:
        text = (
            f"Indiana marriage license: {subject_name} married "
            f"{spouse['spouse']}"
        )
        if spouse.get("marriage_date"):
            text += f" on {spouse['marriage_date']}"
        if spouse.get("county"):
            text += f" ({spouse['county']} County)"
        text += "."
        return text

    out: list[dict] = []
    seen: set[str] = set()
    for inf in inferences:
        key = (inf.get("name") or "").casefold()
        spouse = spouse_for.get(key)
        if spouse is not None:
            out.append(
                {
                    "name": inf["name"],
                    "relationship": "spouse",
                    "evidence": citation(spouse),
                }
            )
        else:
            out.append(inf)
        seen.add(key)
    for key, spouse in spouse_for.items():
        if key in seen:
            continue
        out.append(
            {
                "name": known[key]["name"],
                "relationship": "spouse",
                "evidence": citation(spouse),
            }
        )
    return out


def _parse_case_style_name(style: str | None) -> tuple[str | None, str | None]:
    """Parse a MyCase case style into the subject's (first, last).

    Styles look like "State of Indiana v. Mathew L Conder" or
    "Mathew Conder v. Berkshire Hathaway". The subject is the party
    that is not "State of Indiana".
    """
    import re

    if not style:
        return None, None
    parts = re.split(r"\s+v\.?\s+", style, flags=re.IGNORECASE)
    if len(parts) < 2:
        return _split_full_name(style)
    for part in parts:
        if part.strip().casefold() == "state of indiana":
            continue
        first, last = _split_full_name(part.strip())
        if first and last:
            return first, last
    return None, None


def _fetch_case_with_docs(case_number: str) -> dict | None:
    """Fetch one case by number and extract its documents — Kali-local.

    Re-fetches the case through the clean MyCase library, then
    downloads and extracts each event document with
    ``mycase_docs`` (the portal's DownUrl serves the PDF directly;
    no bridge, no session cookies needed). Returns a case dict
    shaped like the old bridge reply — ``{"CaseNumber", "Style",
    "documents": [...]}`` — so ``_extract_document_texts`` works
    unchanged. Returns None when the case number finds nothing.

    Raises:
        RuntimeError: The MyCase fetch failed.
    """
    case = _run_mycase_by_number(case_number)
    if not case:
        return None
    summary = case.get("summary") or {}
    try:
        from mycase_docs import extract_case_documents
    except ImportError as exc:
        raise RuntimeError(
            "mycase_docs is not available in the transform venv; "
            "it lives in the project dir alongside sdk_transforms.py."
        ) from exc
    docs = extract_case_documents(summary)
    return {
        "CaseNumber": summary.get("CaseNumber") or case_number,
        "Style": summary.get("Style"),
        "documents": docs,
    }


def _extract_document_texts(case: dict) -> list[dict]:
    """Pull the extracted document texts out of a bridge case dict."""
    docs = case.get("documents") or []
    out: list[dict] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        text = (
            doc.get("extracted_text")
            or doc.get("text")
            or doc.get("content")
            or ""
        )
        text = (text or "").strip()
        if not text:
            continue
        filename = (
            doc.get("filename")
            or doc.get("file")
            or doc.get("name")
            or doc.get("title")
            or "document"
        )
        out.append({"filename": str(filename), "text": text})
    return out


def _format_documents(docs: list[dict]) -> str:
    """Render extracted case documents as prompt text (capped)."""
    chunks: list[str] = []
    total = 0
    for doc in docs:
        chunk = f"--- {doc['filename']} ---\n{doc['text'][:1500]}"
        if total + len(chunk) > 6000 and chunks:
            chunks.append("[Further documents omitted for length.]")
            break
        chunks.append(chunk)
        total += len(chunk)
    return "\n\n".join(chunks)


def _format_person_profile(person: dict) -> str:
    """Render a TPS person dict as prompt text for a profile brief."""
    lines: list[str] = []
    if person.get("aliases"):
        lines.append(f"Aliases: {'; '.join(person['aliases'])}")
    if person.get("born"):
        lines.append(f"Born: {person['born']}")
    if person.get("age") is not None:
        lines.append(f"Age: {person['age']}")
    current = person.get("current_address") or {}
    if isinstance(current, dict):
        bits = [
            current.get("street"),
            current.get("city"),
            current.get("state"),
            current.get("zip"),
        ]
        addr = ", ".join(p for p in bits if p)
        if addr:
            lines.append(f"Current address: {addr}")
    prev = person.get("previous_addresses") or []
    prev_addrs = []
    for addr in prev:
        if isinstance(addr, dict):
            bits = [
                addr.get("street"),
                addr.get("city"),
                addr.get("state"),
                addr.get("zip"),
            ]
            text = ", ".join(p for p in bits if p)
            if text:
                prev_addrs.append(text)
    if prev_addrs:
        lines.append("Previous addresses: " + "; ".join(prev_addrs))
    phones = person.get("phones") or []
    if phones:
        lines.append("Phones: " + "; ".join(str(p) for p in phones))
    emails = person.get("emails") or []
    if emails:
        lines.append("Emails: " + "; ".join(str(e) for e in emails))
    if person.get("background_profile"):
        lines.append(
            f"Background profile: {person['background_profile'][:1000]}"
        )
    for label, key in (
        ("Possible relatives", "possible_relatives"),
        ("Possible associates", "possible_associates"),
    ):
        items = person.get(key) or []
        names = []
        for item in items:
            if isinstance(item, dict) and item.get("name"):
                text = item["name"]
                if item.get("age") is not None:
                    text += f" (age {item['age']})"
                names.append(text)
        if names:
            lines.append(f"{label} ({len(names)}): " + "; ".join(names))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# LLM Enrichment transforms (local qwen3.5:9b on Kali via FLM)
# ---------------------------------------------------------------------------


def _llm_provenance(ent: MaltegoEntity, prompt_version: str) -> None:
    """Stamp an entity with the LLM that produced an enrichment."""
    from datetime import datetime, timezone

    ent.set_property(
        "llm.model", LLM_MODEL,
        display_name="LLM model", matching_rule=MATCHING_RULE_LOOSE,
    )
    ent.set_property(
        "llm.prompt_version", prompt_version,
        display_name="LLM prompt version",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    ent.set_property(
        "llm.enriched_at",
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        display_name="LLM enriched at",
        matching_rule=MATCHING_RULE_LOOSE,
    )


def _run_mycase_by_number(case_number: str) -> dict | None:
    """Re-fetch one case by number (MyCase ByCase mode)."""
    try:
        from mycase_indiana import MyCaseClient, MyCaseSearchQuery
    except ImportError as exc:
        raise RuntimeError(
            "mycase_indiana is not installed in the transform venv; "
            "run: pip install -e /path/to/MyCaseIndiana (see README)"
        ) from exc

    client = MyCaseClient()
    query = MyCaseSearchQuery(mode="ByCase", case_num=case_number, take=1)
    cases = client.search_case_summaries(query)
    return cases[0] if cases else None


@register_transform(
    display_name="LLM Docket Summary",
    description="Summarize a MyCase docket with the local LLM (qwen3.5:9b): re-fetches the case by number, sends its events to the model, and returns the case with an LLM docket summary property. The summary is candidate data for investigator review.",
    transform_set=LLM_SET,
)
async def llm_docket_summary(
    input_entity: FlowsintCourtCase, context: MaltegoContext
) -> List[FlowsintCourtCase]:
    case_number = (
        _clean_str(input_entity.get_property("court_case.case_number"))
        or _clean_str(input_entity.value)
    )
    if not case_number:
        raise MaltegoException(
            "No case number on the CourtCase entity."
        )
    style = _clean_str(input_entity.get_property("mycase.style"))
    case_type = _clean_str(input_entity.get_property("court_case.case_type"))

    try:
        case = await asyncio.to_thread(_run_mycase_by_number, case_number)
    except RuntimeError as exc:
        raise MaltegoException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise MaltegoException(
            f"MyCase re-fetch failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not case:
        raise MaltegoException(
            f"MyCase could not re-fetch case {case_number} by number."
        )
    summary = case.get("summary") or {}
    if (
        summary.get("CaptchaKey")
        or summary.get("AccessDenied")
        or summary.get("InvalidToken")
        or summary.get("CaseNotFound")
    ):
        raise MaltegoException(
            "MyCase returned a CAPTCHA/access block for this case — "
            "retry later."
        )
    events = summary.get("Events") or []
    if not events:
        raise MaltegoException(
            f"Case {case_number} has no docket events to summarize."
        )

    docket_text = _format_docket(events)
    system, user = build_docket_summary_prompt(
        case_number, style, case_type, docket_text
    )
    try:
        summary_text = await asyncio.to_thread(
            chat_completion, system, user, max_tokens=400
        )
    except LLMError as exc:
        raise MaltegoException(str(exc)) from exc

    # Same case number value as the input node, so Maltego merges
    # this result into the existing CourtCase and the summary lands
    # on it as a property. The docket note from the search transform
    # is left untouched.
    ent = FlowsintCourtCase(
        case_number, weight=70, link_label="LLM docket summary"
    )
    ent.set_property(
        "mycase.docket_summary", summary_text,
        display_name="Docket Summary (LLM)",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    ent.set_property(
        "flowsint.evidence",
        "LLM docket summary — candidate data, needs investigator review.",
        display_name="Evidence", matching_rule=MATCHING_RULE_LOOSE,
    )
    _llm_provenance(ent, DOCKET_SUMMARY_PROMPT_VERSION)
    context.log.inform(
        f"Docket summary generated for {case_number} "
        f"({len(events)} events, model {LLM_MODEL}). Candidate data — "
        "review before relying on it."
    )
    return [ent]


@register_transform(
    display_name="LLM Relationship Inference",
    description="Infer family relationships with the local LLM (qwen3.5:9b): opens an Individual's TPS detail profile, sends its relatives/associates/addresses plus Indiana marriage records to the model, and emits FamilyRelationship candidate nodes (spouse, sibling, parent, child) with the evidence cited. Marriage records are authoritative — a spouse is never called a sibling. Inferences are candidates for investigator review.",
    transform_set=LLM_SET,
)
async def llm_relationship_inference(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[FlowsintFamilyRelationship]:
    name = (
        _clean_str(input_entity.get_property("individual.full_name"))
        or _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    if not name:
        raise MaltegoException(
            "No person name in input. Set individual.full_name on the "
            "Individual entity or provide the name as the entity value."
        )
    detail_url = _clean_str(input_entity.get_property("tps.detail_url"))
    if not detail_url:
        raise MaltegoException(
            "This Individual has no tps.detail_url property. Run TPS "
            "Individual Search first, then run this on a candidate it "
            "returned."
        )

    try:
        result = await asyncio.to_thread(_run_detail, name, detail_url)
    except Exception as exc:  # noqa: BLE001
        raise MaltegoException(
            f"TPS detail fetch failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not result.ok:
        raise MaltegoException(
            f"TPS detail fetch failed: {result.error or 'unknown error'} "
            "— retry later; the detail page may be challenging the "
            "browser."
        )
    person = (result.structured or {}).get("person") or {}

    # Known people, deduped by name (a person in both lists keeps
    # the combined label, matching the detail fan-out).
    known: dict[str, dict] = {}
    for label, key in (
        ("relative", "possible_relatives"),
        ("associate", "possible_associates"),
    ):
        for item in person.get(key) or []:
            if not isinstance(item, dict):
                continue
            pname = _clean_str(item.get("name"))
            if not pname:
                continue
            slot = known.setdefault(
                pname.casefold(),
                {"name": pname, "age": _int_or_none(item.get("age")),
                 "labels": set()},
            )
            slot["labels"].add(label)
    if not known:
        context.log.inform(f"No related people on {name}'s TPS profile.")
        return []

    current = person.get("current_address") or {}
    previous = person.get("previous_addresses") or []
    addr_bits = []
    if isinstance(current, dict):
        city = _clean_str(current.get("city"))
        state = _clean_str(current.get("state"))
        if city or state:
            addr_bits.append(f"Current: {', '.join(p for p in (city, state) if p)}")
    prev_cities = []
    for addr in previous:
        if isinstance(addr, dict):
            city = _clean_str(addr.get("city"))
            state = _clean_str(addr.get("state"))
            if city or state:
                prev_cities.append(", ".join(p for p in (city, state) if p))
    if prev_cities:
        addr_bits.append(f"Previous: {'; '.join(prev_cities)}")
    subject_facts = []
    if person.get("age") is not None:
        subject_facts.append(f"Age: {person['age']}")
    if person.get("born"):
        subject_facts.append(f"Born: {person['born']}")
    if person.get("aliases"):
        subject_facts.append(
            f"Aliases: {'; '.join(person['aliases'])}"
        )
    if addr_bits:
        subject_facts.append(" | ".join(addr_bits))
    if person.get("background_profile"):
        subject_facts.append(
            f"Background profile: {person['background_profile'][:800]}"
        )

    people_lines = []
    for slot in known.values():
        labels = ", ".join(sorted(slot["labels"]))
        line = f"- {slot['name']}"
        if slot["age"] is not None:
            line += f" (age {slot['age']})"
        line += f", TPS: {labels}"
        people_lines.append(line)

    # Marriage records are authoritative for the spouse question:
    # TPS lists a spouse under their married name, which the
    # surname rules misread as a sibling (Denise M. Dunkley, married
    # 11/01/2014, appears on the profile as "Denise M Conder").
    first, last = _split_full_name(name)
    spouses: list[dict] = []
    if last:
        try:
            spouses = await asyncio.to_thread(
                _mlpl_spouses_for, first, last
            )
        except Exception as exc:  # noqa: BLE001
            context.log.partial(
                f"MLPL marriage lookup failed ({exc}); continuing "
                "without marriage data."
            )
    marriage_text = ""
    if spouses:
        lines = []
        for sp in spouses:
            line = f"- Spouse: {sp['spouse']}"
            if sp.get("marriage_date"):
                line += f", married {sp['marriage_date']}"
            if sp.get("county"):
                line += f" ({sp['county']} County)"
            lines.append(line)
        marriage_text = "\n".join(lines)

    system, user = build_relationship_prompt(
        name,
        "\n".join(subject_facts),
        "\n".join(people_lines),
        marriage_text=marriage_text or None,
        subject_age=person.get("age"),
    )
    try:
        reply = await asyncio.to_thread(
            chat_completion, system, user, max_tokens=1200
        )
    except LLMError as exc:
        raise MaltegoException(str(exc)) from exc

    inferences = parse_relationship_json(reply)
    # Deterministic guard: a marriage record beats the model. If the
    # model still called a spouse a sibling (or omitted them), fix it
    # from the record — the record is a fact, not an inference.
    if spouses:
        inferences = _apply_spouse_overrides(
            inferences, spouses, known, name
        )
    results: List[FlowsintFamilyRelationship] = []
    seen: set[tuple[str, str]] = set()
    n_dropped = 0
    for inf in inferences:
        # The model must not invent people: every inferred name has
        # to match a name from the detail profile.
        slot = known.get(inf["name"].casefold())
        if slot is None:
            n_dropped += 1
            continue
        relationship = inf["relationship"]
        # "relative"/"associate" restates what TPS already said —
        # only a more specific relationship is new information.
        if relationship in ("relative", "associate"):
            continue
        key = (slot["name"].casefold(), relationship)
        if key in seen:
            continue
        seen.add(key)
        label = f"{name} - {relationship} - {slot['name']}"
        ent = FlowsintFamilyRelationship(
            label, weight=50, link_label=f"LLM: {relationship}"
        )
        ent.set_property(
            "family_relationship.person_a", name,
            display_name="Person A", matching_rule=MATCHING_RULE_STRICT,
        )
        ent.set_property(
            "family_relationship.person_b", slot["name"],
            display_name="Person B", matching_rule=MATCHING_RULE_STRICT,
        )
        ent.set_property(
            "family_relationship.relationship", relationship,
            display_name="Relationship Type",
            matching_rule=MATCHING_RULE_STRICT,
        )
        ent.set_property(
            "family_relationship.status", "candidate",
            display_name="Status", matching_rule=MATCHING_RULE_STRICT,
        )
        evidence = inf["evidence"] or "No evidence cited by the model."
        ent.set_property(
            "family_relationship.confidence_basis", evidence,
            display_name="Confidence Basis",
            matching_rule=MATCHING_RULE_LOOSE,
        )
        ent.set_property(
            "flowsint.evidence",
            f"LLM inference ({LLM_MODEL}): {evidence}",
            display_name="Evidence", matching_rule=MATCHING_RULE_LOOSE,
        )
        ent.set_property(
            "flowsint.source", f"LLM inference ({LLM_MODEL})",
            display_name="Source", matching_rule=MATCHING_RULE_LOOSE,
        )
        _llm_provenance(ent, RELATIONSHIP_PROMPT_VERSION)
        results.append(ent)

    if n_dropped:
        context.log.partial(
            f"Dropped {n_dropped} inference(s) naming people who are "
            "not on the TPS profile."
        )
    context.log.inform(
        f"Emitted {len(results)} relationship inference(s) for {name} "
        f"(model {LLM_MODEL}). Candidate data — review before relying "
        "on it."
    )
    return results


@register_transform(
    display_name="LLM Document Summary",
    description="Summarize a MyCase case's documents with the local LLM (qwen3.5:9b): re-fetches the case by number, downloads and extracts its PDFs on Kali (the portal's document URLs serve the PDFs directly), sends the document text to the model, and returns the case with an LLM document summary property. The summary is candidate data for investigator review.",
    transform_set=LLM_SET,
)
async def llm_document_summary(
    input_entity: FlowsintCourtCase, context: MaltegoContext
) -> List[FlowsintCourtCase]:
    case_number = (
        _clean_str(input_entity.get_property("court_case.case_number"))
        or _clean_str(input_entity.value)
    )
    if not case_number:
        raise MaltegoException(
            "No case number on the CourtCase entity."
        )
    style = _clean_str(input_entity.get_property("mycase.style"))
    try:
        case = await asyncio.to_thread(_fetch_case_with_docs, case_number)
    except RuntimeError as exc:
        raise MaltegoException(str(exc)) from exc
    if not case:
        raise MaltegoException(
            f"MyCase returned no case {case_number}."
        )
    # The style comes from the input when present, else from the
    # case just fetched — the name is only needed for the prompt.
    style = style or _clean_str(case.get("Style"))
    docs = _extract_document_texts(case)
    if not docs:
        raise MaltegoException(
            f"Case {case_number} has no downloadable documents with "
            "extracted text. Either the case has no document "
            "attachments, or the portal refused the downloads."
        )

    documents_text = _format_documents(docs)
    system, user = build_document_summary_prompt(
        case_number, style, documents_text
    )
    try:
        summary_text = await asyncio.to_thread(
            chat_completion, system, user, max_tokens=600
        )
    except LLMError as exc:
        raise MaltegoException(str(exc)) from exc

    ent = FlowsintCourtCase(
        case_number, weight=70, link_label="LLM document summary"
    )
    ent.set_property(
        "mycase.document_summary", summary_text,
        display_name="Document Summary (LLM)",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    ent.set_property(
        "flowsint.evidence",
        "LLM document summary — candidate data, needs investigator review.",
        display_name="Evidence", matching_rule=MATCHING_RULE_LOOSE,
    )
    _llm_provenance(ent, DOCUMENT_SUMMARY_PROMPT_VERSION)
    context.log.inform(
        f"Document summary generated for {case_number} "
        f"({len(docs)} document(s), model {LLM_MODEL}). Candidate "
        "data — review before relying on it."
    )
    return [ent]


@register_transform(
    display_name="LLM Person Profile Summary",
    description="Write an investigator brief for a person with the local LLM (qwen3.5:9b): opens an Individual's TPS detail profile and turns it into a concise brief — identity, whereabouts, contacts, family and associates. The brief is candidate data for investigator review.",
    transform_set=LLM_SET,
)
async def llm_profile_summary(
    input_entity: FlowsintIndividual, context: MaltegoContext
) -> List[FlowsintIndividual]:
    name = (
        _clean_str(input_entity.get_property("individual.full_name"))
        or _clean_str(input_entity.get_property("person.fullname"))
        or _clean_str(input_entity.get_property("person.name"))
        or _clean_str(input_entity.value)
    )
    if not name:
        raise MaltegoException(
            "No person name in input. Set individual.full_name on the "
            "Individual entity or provide the name as the entity value."
        )
    detail_url = _clean_str(input_entity.get_property("tps.detail_url"))
    if not detail_url:
        raise MaltegoException(
            "This Individual has no tps.detail_url property. Run TPS "
            "Individual Search first, then run this on a candidate it "
            "returned."
        )

    try:
        result = await asyncio.to_thread(_run_detail, name, detail_url)
    except Exception as exc:  # noqa: BLE001
        raise MaltegoException(
            f"TPS detail fetch failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not result.ok:
        raise MaltegoException(
            f"TPS detail fetch failed: {result.error or 'unknown error'} "
            "— retry later; the detail page may be challenging the "
            "browser."
        )
    person = (result.structured or {}).get("person") or {}
    if not person:
        raise MaltegoException(
            f"TPS detail page for {name} returned no person data."
        )

    profile_text = _format_person_profile(person)
    if not profile_text:
        raise MaltegoException(
            f"TPS detail page for {name} had no profile content to "
            "summarize."
        )
    system, user = build_profile_summary_prompt(name, profile_text)
    try:
        brief = await asyncio.to_thread(
            chat_completion, system, user, max_tokens=600
        )
    except LLMError as exc:
        raise MaltegoException(str(exc)) from exc

    # Same full-name value as the input node, so Maltego merges this
    # result into the existing Individual and the brief lands on it
    # as a property.
    ent = FlowsintIndividual(
        name, weight=70, link_label="LLM profile summary"
    )
    ent.set_property(
        "tps.profile_summary", brief,
        display_name="Profile Summary (LLM)",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    ent.set_property(
        "flowsint.evidence",
        "LLM profile summary — candidate data, needs investigator review.",
        display_name="Evidence", matching_rule=MATCHING_RULE_LOOSE,
    )
    _llm_provenance(ent, PROFILE_SUMMARY_PROMPT_VERSION)
    context.log.inform(
        f"Profile summary generated for {name} "
        f"(model {LLM_MODEL}). Candidate data — review before relying "
        "on it."
    )
    return [ent]
