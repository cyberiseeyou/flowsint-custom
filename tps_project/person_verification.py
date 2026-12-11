"""Person-identity verification gate for people-search enrichers.

People-search sources (AnyWho, That's Them, IDCrawl, FamilyTreeNow,
Nuwber, TruePeopleSearch, FastPeopleSearch) return same-name
candidates. Picking the best-scoring card by name + age alone fans
the WRONG person's data into the investigation graph — the Farrah
Johnson failure (2026-12-02) matched a Madison, WI namesake to a
Terre Haute subject because the seed's street address, prior city,
and employment were stored as prose the gate never read, the
middle-initial conflict (L vs E) was ignored, and one weak
corroborator (age ±1) sufficed. This module is the deterministic
gate every people-search selection must pass before any person
data is written:

* Investigator seed facts are structured ANCHORS (see
  :func:`seed_anchors`): middle name, birth date/age, known street
  addresses, prior cities, employment, descriptors, identifiers,
  relatives. The gate checks candidates against ALL of them.
* Name agreement is REQUIRED and is judged on the PRIMARY names.
  A middle-name conflict (seed middle known, candidate middle
  known, incompatible) hard-rejects — candidate aliases never
  explain it away. Alias-only agreement is the weakest tier and
  needs strong corroboration.
* Corroboration is tiered. STRONG: street-address match, exact
  birth year/month, full/strong-partial identifier match,
  employment match, prior-city match, relative overlap. WEAK:
  age ±2, city/state match, sex match, weak partials. When the
  seed carries strong anchors, a candidate matching none of them
  is a lead, never a verification.
* Anchor contradictions block verification: middle conflict,
  birth-year conflict, and a candidate whose address history
  shares no state with the seed's states.
* Investigator exclusions ("wrong person") are checked first: an
  excluded fingerprint can never verify again.
* Ambiguity blocks selection: when two candidates verify within a
  small score margin, neither is chosen — the investigator decides.
* Every verdict carries a scorecard (anchors matched /
  contradicted / unchecked) so rejections are auditable and
  unverified candidates surface as leads with reasons.

Verification is rule-based; the 0..1 score only ranks verified
candidates. No LLM is involved.

Subject facts are a plain dict (see :class:`SubjectFacts`) so they
can cross the host-API boundary as JSON. Candidate dicts are
normalized by small per-scraper adapters into the fields documented
on :func:`verify_candidate`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import partial_identifiers as pi
from name_variants import NICKNAME_TO_FORMAL

try:  # Semantic projection for custom types extending Individual.
    import semantic_projection as _sp
except Exception:  # noqa: BLE001 - projection is additive, never fatal
    _sp = None  # type: ignore[assignment]

# Two verified candidates closer than this score margin are ambiguous.
AMBIGUITY_MARGIN = 0.15

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "esq", "dds"}

# Street suffix canonicalization for address comparison.
_STREET_SUFFIXES = {
    "st": "street", "street": "street", "str": "street",
    "ave": "avenue", "avenue": "avenue", "av": "avenue",
    "blvd": "boulevard", "boulevard": "boulevard",
    "rd": "road", "road": "road",
    "dr": "drive", "drive": "drive",
    "ln": "lane", "lane": "lane",
    "ct": "court", "court": "court",
    "pl": "place", "place": "place",
    "hwy": "highway", "highway": "highway",
    "trl": "trail", "trail": "trail",
    "cir": "circle", "circle": "circle",
    "pkwy": "parkway", "parkway": "parkway",
    "aly": "alley", "alley": "alley",
    "ter": "terrace", "terrace": "terrace",
    "sq": "square", "square": "square",
    "n": "north", "north": "north",
    "s": "south", "south": "south",
    "e": "east", "east": "east",
    "w": "west", "west": "west",
    "ne": "northeast", "northeast": "northeast",
    "nw": "northwest", "northwest": "northwest",
    "se": "southeast", "southeast": "southeast",
    "sw": "southwest", "southwest": "southwest",
}

# --- Surname variants (Track J, 2026-12-07) ---------------------------------
#
# A subject's records may sit under a surname other than the seed
# surname: maiden vs married names, a name kept after divorce, a
# former legal name. Variants are structured, provenance-carrying
# alternate surnames. They widen SEARCHING (every people-search
# runs each variant surname) and name AGREEMENT (a candidate
# matching a variant surname agrees on name), but corroboration
# tiers are unchanged: a variant match with zero corroborators
# still does not verify.

#: Human labels for variant provenance sources (scorecards).
VARIANT_SOURCE_LABELS = {
    "investigator_seed": "investigator-seeded",
    "investigator": "investigator-seeded",
    "marriage_license": "marriage license",
    "mycase_dissolution": "MyCase dissolution",
    "mycase_marriage": "MyCase marriage case",
    "mycase_party": "MyCase party record",
    "obituary_inferred": "obituary (inferred)",
    "obituary": "obituary",
    "candidate_alias": "candidate alias",
    "alternate_surname": "seeded alternate surname",
}


def variant_source_label(source: Any) -> str:
    """Human-readable provenance label for one variant source."""
    key = str(source or "").strip().lower()
    return VARIANT_SOURCE_LABELS.get(key, key or "unspecified source")


def _surname_key(surname: Any) -> str:
    """Normalized comparison key for one surname string."""
    tokens = _name_tokens(str(surname or ""))
    return tokens[-1] if tokens else ""


def normalize_name_variant(
    entry: Any, default_source: str = "investigator_seed"
) -> Optional[Dict[str, Any]]:
    """Normalize one raw variant entry to the canonical dict shape.

    Accepts a bare surname string or a dict with ``surname`` /
    ``last_name`` / ``name`` plus optional ``full_name``,
    ``source``, ``source_url``, ``collected_at``, ``inferred``,
    and ``citation``. Returns None when no surname survives.
    """
    if entry is None:
        return None
    if isinstance(entry, str):
        entry = {"surname": entry}
    if not isinstance(entry, dict):
        return None
    surname_raw = str(
        entry.get("surname") or entry.get("last_name")
        or entry.get("name") or ""
    ).strip()
    full_name = str(entry.get("full_name") or "").strip()
    if not surname_raw and full_name:
        tokens = _name_tokens(full_name)
        surname_raw = tokens[-1].title() if tokens else ""
    key = _surname_key(surname_raw)
    if not key:
        return None
    surname_tokens = _name_tokens(surname_raw)
    surname = " ".join(
        t.title() if len(t) > 1 else t.upper() for t in surname_tokens
    ) or surname_raw
    source = str(entry.get("source") or default_source).strip()
    return {
        "surname": surname,
        "surname_key": key,
        "full_name": full_name,
        "source": source,
        "source_url": str(entry.get("source_url") or "").strip(),
        "collected_at": str(entry.get("collected_at") or "").strip(),
        "inferred": bool(entry.get("inferred"))
        or source.endswith("_inferred"),
        "citation": str(entry.get("citation") or "").strip(),
    }


def parse_name_variants(
    *sources: Any, primary_surname: str = ""
) -> List[Dict[str, Any]]:
    """Collect normalized surname variants from raw variant sources.

    Each source may be a list of entries (dicts or surname
    strings), a JSON string of such a list, or a single entry.
    Entries are deduped by surname key; on collision the richer
    provenance wins (a cited record beats a bare surname, an
    investigator seed beats an inference). A variant equal to
    the primary surname is dropped — it is the primary name,
    not an alternate, and must never read as a "new variant".
    """
    primary_key = _surname_key(primary_surname)
    by_key: Dict[str, Dict[str, Any]] = {}

    def _richness(variant: Dict[str, Any]) -> Tuple[int, int, int]:
        # Evidence first: a cited record (even an inferred one)
        # outranks a bare surname whose "investigator_seed"
        # source is only the flat-list default — otherwise the
        # bare alternate_surnames entry would relabel a cited
        # inference as seed-authoritative and drop its citation.
        # Among evidenced entries, a non-inferred seed/record
        # beats an inference.
        return (
            1 if variant["citation"] or variant["source_url"] else 0,
            0 if variant["inferred"] else 1,
            1 if variant["full_name"] else 0,
        )

    for source in sources:
        if source is None:
            continue
        if isinstance(source, str) and source.strip().startswith("["):
            source = _parse_json_list(source)
        entries = source if isinstance(source, (list, tuple)) else [source]
        for raw in entries:
            variant = normalize_name_variant(raw)
            if variant is None:
                continue
            key = variant["surname_key"]
            if primary_key and key == primary_key:
                continue
            existing = by_key.get(key)
            if existing is None or _richness(variant) > _richness(existing):
                by_key[key] = variant
    return [by_key[key] for key in sorted(by_key)]


@dataclass
class SubjectFacts:
    """Known facts about the person a search must verify against.

    Built from a plain dict (enricher payloads cross the host-API
    boundary as JSON). Every field is optional; missing facts simply
    cannot corroborate, which makes verification stricter, never
    looser.

    The anchor fields (``middle_names``, ``addresses``,
    ``prior_cities``, ``employment``, ``descriptors``) carry the
    investigator's structured seed facts. ``birth_year_exact`` is
    True only when the birth year comes from a stated birth date;
    an age-derived year is approximate and corroborates weakly.
    ``exclusions`` holds investigator wrong-person fingerprints.
    """

    first: str = ""
    last: str = ""
    middle_names: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    # Alternate surnames the subject is known by (maiden/married/
    # former names), each a normalized variant dict from
    # parse_name_variants: {surname, surname_key, full_name,
    # source, source_url, collected_at, inferred, citation}.
    # Variants widen searching and name agreement; they never
    # lower the corroboration bar (Track J, 2026-12-07).
    name_variants: List[Dict[str, Any]] = field(default_factory=list)
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    birth_year_exact: bool = False
    age: Optional[int] = None
    cities: List[str] = field(default_factory=list)
    states: List[str] = field(default_factory=list)
    streets: List[str] = field(default_factory=list)
    addresses: List[Dict[str, Any]] = field(default_factory=list)
    prior_cities: List[Dict[str, Any]] = field(default_factory=list)
    employment: List[Dict[str, Any]] = field(default_factory=list)
    descriptors: Dict[str, Any] = field(default_factory=dict)
    phones: List[str] = field(default_factory=list)
    emails: List[str] = field(default_factory=list)
    partial_phones: List[Dict[str, Any]] = field(default_factory=list)
    partial_emails: List[Dict[str, Any]] = field(default_factory=list)
    relative_names: List[str] = field(default_factory=list)
    exclusions: List[Dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SubjectFacts":
        """Build facts from a dict, tolerating legacy key spellings.

        Accepts the canonical field names, the ``known_*``
        identifier keys enrichers already send, ``city``/``state``
        singulars, a ``full_name`` when first/last are absent, an
        ``anchors`` dict (see :func:`seed_anchors`), and raw node
        props (``current_address``, ``place_of_residence``,
        ``middle_name``) so a subject node dict can be passed
        directly. Unknown keys are ignored; malformed values
        degrade to empty.

        Custom types extending Individual are projected first:
        semantically mapped fields (``dob`` -> birth_date,
        ``cell`` -> phone, street/city/state -> address anchor)
        fill the canonical keys below, so derived persons get the
        full gate with anchors from their mapped fields. Unmapped
        fields never become anchors.
        """
        data = dict(data or {})
        if _sp is not None and (
            data.get("semantic_map") or data.get("custom_base_type")
        ):
            try:
                data = _sp.project_serialized_entity(data)
            except Exception:  # noqa: BLE001 - gate must not crash
                pass

        def _str_list(*keys: str) -> List[str]:
            out: List[str] = []
            for key in keys:
                value = data.get(key)
                if isinstance(value, (list, tuple)):
                    out.extend(str(v).strip() for v in value if str(v).strip())
                elif isinstance(value, str) and value.strip():
                    out.append(value.strip())
            return out

        def _dict_list(*keys: str) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            for key in keys:
                value = data.get(key)
                if isinstance(value, list):
                    out.extend(v for v in value if isinstance(v, dict))
                elif isinstance(value, str) and value.strip():
                    parsed = _parse_json_list(value)
                    out.extend(v for v in parsed if isinstance(v, dict))
            return out

        def _int_or_none(value: Any) -> Optional[int]:
            try:
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        anchors = data.get("anchors") or data.get("seed_anchors")
        if isinstance(anchors, str):
            anchors = _parse_json_obj(anchors)
        if not isinstance(anchors, dict):
            anchors = {}

        def _anchor(key: str) -> Any:
            return anchors.get(key, data.get(key))

        first = str(data.get("first") or anchors.get("first") or "").strip()
        last = str(data.get("last") or anchors.get("last") or "").strip()
        full = str(
            data.get("full_name") or anchors.get("full_name") or ""
        ).strip()
        tokens = _name_tokens(full)
        if not (first and last) and tokens:
            first = first or tokens[0].title()
            last = last or (tokens[-1].title() if len(tokens) > 1 else "")

        middle_names = _str_list("middle_names", "middle_name", "middle")
        if not middle_names:
            raw_mid = anchors.get("middle_names") or anchors.get("middle_name")
            if isinstance(raw_mid, (list, tuple)):
                middle_names = [str(v).strip() for v in raw_mid if str(v).strip()]
            elif isinstance(raw_mid, str) and raw_mid.strip():
                middle_names = [raw_mid.strip()]
        if not middle_names and len(tokens) >= 3:
            middle_names = [t.title() if len(t) > 1 else t.upper()
                            for t in tokens[1:-1]]

        birth_date = data.get("birth_date") or anchors.get("birth_date")
        birth_year = _int_or_none(data.get("birth_year"))
        if birth_year is None:
            birth_year = _int_or_none(anchors.get("birth_year"))
        birth_year_exact = bool(
            data.get("birth_year_exact") or anchors.get("birth_year_exact")
        )
        if birth_year is None and birth_date:
            birth_year = _year_of(birth_date)
            birth_year_exact = birth_year is not None
        elif birth_date and _year_of(birth_date) == birth_year:
            birth_year_exact = True
        birth_month = _int_or_none(data.get("birth_month"))
        if birth_month is None:
            birth_month = _int_or_none(anchors.get("birth_month"))
        if birth_month is None and birth_date:
            birth_month = _month_of(birth_date)

        addresses = _dict_list("addresses", "known_addresses")
        if not addresses:
            raw_addr = anchors.get("addresses") or anchors.get("known_addresses")
            if isinstance(raw_addr, list):
                addresses = [v for v in raw_addr if isinstance(v, dict)]
        prior_cities = _dict_list("prior_cities")
        if not prior_cities and isinstance(anchors.get("prior_cities"), list):
            prior_cities = [
                v for v in anchors["prior_cities"] if isinstance(v, dict)
            ]
        employment = _dict_list("employment")
        if not employment and isinstance(anchors.get("employment"), list):
            employment = [v for v in anchors["employment"] if isinstance(v, dict)]
        descriptors: Dict[str, Any] = {}
        for source in (anchors.get("descriptors"), data.get("descriptors")):
            if isinstance(source, dict):
                descriptors.update(source)
        for key in ("sex", "gender", "height", "weight", "ethnicity"):
            if data.get(key) and key not in descriptors:
                descriptors[key] = data[key]

        # Node-props fallbacks: a raw subject node dict carries its
        # residence in current_address / place_of_residence.
        if not addresses:
            current = data.get("current_address")
            if isinstance(current, dict) and current:
                addresses = [{
                    "street": current.get("address") or current.get("street"),
                    "city": current.get("city"),
                    "state": current.get("state"),
                    "zip": current.get("zip"),
                    "kind": "current",
                }]
            elif isinstance(current, str) and current.strip():
                addresses = [_parse_place_text(current, kind="current")]
        residence = data.get("place_of_residence")
        if isinstance(residence, str) and residence.strip() and not addresses:
            addresses = [_parse_place_text(residence, kind="current")]

        cities = _str_list("cities", "city")
        states = _str_list("states", "state")
        streets = _str_list("streets", "street")
        for addr in addresses:
            if addr.get("street"):
                streets.append(str(addr["street"]))
            if addr.get("city"):
                cities.append(str(addr["city"]))
            if addr.get("state"):
                states.append(str(addr["state"]))
        for prior in prior_cities:
            if prior.get("city"):
                cities.append(str(prior["city"]))
            if prior.get("state"):
                states.append(str(prior["state"]))

        exclusions = _dict_list("exclusions")

        # Harvest canonical identifier lists (projected custom-type
        # nodes and raw Individual props carry phone_numbers /
        # email_addresses as [{number}] / [{email}] dicts).
        phones = _str_list("phones", "known_phones")
        for item in data.get("phone_numbers") or []:
            if isinstance(item, dict):
                value = str(item.get("number") or "").strip()
            else:
                value = str(item or "").strip()
            if value and value not in phones:
                phones.append(value)
        emails = _str_list("emails", "known_emails")
        for item in data.get("email_addresses") or []:
            if isinstance(item, dict):
                value = str(item.get("email") or "").strip()
            else:
                value = str(item or "").strip()
            if value and value not in emails:
                emails.append(value)

        return cls(
            first=first,
            last=last,
            middle_names=middle_names,
            aliases=_str_list("aliases"),
            name_variants=parse_name_variants(
                data.get("name_variants"),
                anchors.get("name_variants"),
                data.get("alternate_surnames"),
                anchors.get("alternate_surnames"),
                primary_surname=last,
            ),
            birth_year=birth_year,
            birth_month=birth_month,
            birth_year_exact=birth_year_exact,
            age=_int_or_none(data.get("age")) or _int_or_none(anchors.get("age")),
            cities=cities,
            states=states,
            streets=streets,
            addresses=addresses,
            prior_cities=prior_cities,
            employment=employment,
            descriptors=descriptors,
            phones=phones,
            emails=emails,
            partial_phones=_dict_list(
                "partial_phones", "known_partial_phones"
            ),
            partial_emails=_dict_list(
                "partial_emails", "known_partial_emails"
            ),
            relative_names=_str_list("relative_names", "relatives"),
            exclusions=exclusions,
        )

    def surname_variants(self) -> List[Dict[str, Any]]:
        """Normalized alternate-surname variants (never the primary)."""
        return parse_name_variants(
            self.name_variants, primary_surname=self.last
        )

    def variant_name_forms(self) -> List[Tuple[str, Dict[str, Any]]]:
        """(full name form, variant) for each surname variant.

        The form is the variant's recorded full name when known,
        else the subject's first + middle names under the variant
        surname — the name records are actually filed under.
        """
        forms: List[Tuple[str, Dict[str, Any]]] = []
        for variant in self.surname_variants():
            full = str(variant.get("full_name") or "").strip()
            if not full:
                parts = [self.first] + list(self.middle_names) + [
                    variant["surname"]
                ]
                full = " ".join(p for p in parts if p and p.strip()).strip()
            if full:
                forms.append((full, variant))
        return forms

    def search_surnames(self) -> List[Dict[str, Any]]:
        """Ordered surnames to search: primary first, then variants.

        Each entry: {surname, full_name, source, source_url,
        is_primary}. People-search scrapers run one search per
        entry and pool the candidates (Track J).
        """
        out: List[Dict[str, Any]] = []
        if self.last:
            out.append({
                "surname": self.last,
                "full_name": self.primary_name(),
                "source": "primary",
                "source_url": "",
                "is_primary": True,
            })
        for form, variant in self.variant_name_forms():
            out.append({
                "surname": variant["surname"],
                "full_name": form,
                "source": variant["source"],
                "source_url": variant["source_url"],
                "is_primary": False,
            })
        return out

    def subject_names(self) -> List[str]:
        """All name forms the subject is known by.

        Primary name first, then surname-variant forms (structured
        seed anchors — authoritative), then aliases.
        """
        names = []
        primary = self.primary_name()
        if primary:
            names.append(primary)
        for form, _variant in self.variant_name_forms():
            if form not in names:
                names.append(form)
        names.extend(a for a in self.aliases if a.strip())
        return names

    def primary_name(self) -> str:
        """The subject's primary name including middle names."""
        parts = [self.first] + list(self.middle_names) + [self.last]
        return " ".join(p for p in parts if p and p.strip()).strip()

    def effective_age(self) -> Optional[int]:
        """Age from the age field, else derived from birth_year."""
        if self.age is not None:
            return self.age
        if self.birth_year is not None:
            return datetime.now(timezone.utc).year - self.birth_year
        return None

    def seed_states(self) -> set:
        """All states the seed ties the subject to (current + prior)."""
        states = {_norm_place(s) for s in self.states if _norm_place(s)}
        for addr in self.addresses:
            if addr.get("state"):
                states.add(_norm_place(addr["state"]))
        for prior in self.prior_cities:
            if prior.get("state"):
                states.add(_norm_place(prior["state"]))
        return {s for s in states if s}

    def has_strong_anchors(self) -> bool:
        """True when the seed carries anchors a match must hit.

        Strong anchors: a street address with house number (a
        numberless street name can only ever match weakly), an
        exact birth year, a full phone/email (or strong partial),
        employment, a prior city, or known relatives. With strong
        anchors present, a candidate matching none of them is a
        lead, never verified.
        """
        street_values = [str(a.get("street") or "") for a in self.addresses]
        street_values += list(self.streets)
        if any(_street_key(s)[0] for s in street_values if s.strip()):
            return True
        if self.birth_year_exact and self.birth_year is not None:
            return True
        if self.phones or self.emails:
            return True
        if self.employment or self.prior_cities or self.relative_names:
            return True
        corr = partial_corroboration(
            self.partial_phones, self.partial_emails, self
        )
        return corr["tier"] == "strong"


def _parse_json_obj(value: Any) -> Dict[str, Any]:
    """Parse a JSON object string, else {}."""
    try:
        parsed = json.loads(str(value))
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_json_list(value: Any) -> List[Any]:
    """Parse a JSON list string, else []."""
    try:
        parsed = json.loads(str(value))
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _month_of(value: Any) -> Optional[int]:
    """Extract a month (1-12) from a YYYY-MM[-DD] value, else None."""
    m = re.search(r"(?:1[89]\d{2}|20\d{2})[-/](0?[1-9]|1[0-2])\b", str(value or ""))
    return int(m.group(1)) if m else None


def _parse_place_text(text: str, kind: str = "known") -> Dict[str, Any]:
    """Parse "Street, City, ST ZIP" / "City, ST" into an address dict."""
    parts = [p.strip() for p in str(text or "").split(",") if p.strip()]
    street = city = state = zip_code = None
    for i, part in enumerate(parts):
        m = re.match(r"^([A-Za-z]{2})\b\s*(\d{5})?", part)
        if m and len(part) <= 14:
            state = m.group(1).upper()
            zip_code = m.group(2)
            if i > 0:
                city = parts[i - 1]
            if i >= 2:
                street = parts[0]
            break
    if city is None and parts:
        city = parts[0]
    return {"street": street, "city": city, "state": state,
            "zip": zip_code, "kind": kind}


def seed_anchors(node: Any) -> Dict[str, Any]:
    """Extract structured seed anchors from a subject node.

    The single extraction point shared by the verification gate and
    TPS candidate scoring. Reads the ``seed_anchors`` JSON prop when
    present (written by create_primary_subject / create_node), then
    falls back to the node's structured fields: name parts,
    birth_date/age, current_address, place_of_residence, city/state,
    phones/emails, and relatives. Investigator prose
    (``investigator_notes``) is deliberately NOT parsed here — seed
    facts must be structured to be checkable; the chat layer
    extracts them into anchor props at seed time.

    Args:
        node: A graph node dict (``{"nodeProperties": {...}}``), a
            bare props dict, or an Individual-like dict.

    Returns:
        Anchors dict: first, last, middle_names, full_name,
        birth_year, birth_month, birth_year_exact, age, addresses,
        prior_cities, employment, descriptors, phones, emails,
        relative_names, aliases.
    """
    props: Dict[str, Any] = {}
    if isinstance(node, dict):
        props = node.get("nodeProperties") or node
    stored = props.get("seed_anchors")
    if isinstance(stored, str):
        stored = _parse_json_obj(stored)
    stored = stored if isinstance(stored, dict) else {}

    def _pick(key: str) -> Any:
        return stored.get(key, props.get(key))

    full_name = str(_pick("full_name") or "").strip()
    tokens = _name_tokens(full_name)
    first = str(_pick("first") or props.get("first_name") or "").strip()
    last = str(_pick("last") or props.get("last_name") or "").strip()
    if tokens:
        first = first or tokens[0].title()
        last = last or (tokens[-1].title() if len(tokens) > 1 else "")
    middles_raw = _pick("middle_names") or props.get("middle_name")
    middle_names: List[str] = []
    if isinstance(middles_raw, (list, tuple)):
        middle_names = [str(v).strip() for v in middles_raw if str(v).strip()]
    elif isinstance(middles_raw, str) and middles_raw.strip():
        middle_names = [t.title() if len(t) > 1 else t.upper()
                        for t in _name_tokens(middles_raw)]
    if not middle_names and len(tokens) >= 3:
        middle_names = [t.title() if len(t) > 1 else t.upper()
                        for t in tokens[1:-1]]

    birth_date = _pick("birth_date")
    birth_year = _pick("birth_year")
    try:
        birth_year = int(birth_year) if birth_year is not None else None
    except (TypeError, ValueError):
        birth_year = None
    birth_year_exact = bool(_pick("birth_year_exact"))
    if birth_year is None and birth_date:
        birth_year = _year_of(birth_date)
        birth_year_exact = birth_year is not None
    birth_month = _pick("birth_month")
    try:
        birth_month = int(birth_month) if birth_month is not None else None
    except (TypeError, ValueError):
        birth_month = None
    if birth_month is None and birth_date:
        birth_month = _month_of(birth_date)

    addresses: List[Dict[str, Any]] = []
    raw_addresses = _pick("addresses") or _pick("known_addresses")
    if isinstance(raw_addresses, str):
        raw_addresses = _parse_json_list(raw_addresses)
    if isinstance(raw_addresses, list):
        addresses = [a for a in raw_addresses if isinstance(a, dict)]
    if not addresses:
        current = props.get("current_address")
        if isinstance(current, dict) and current:
            addresses = [{
                "street": current.get("address") or current.get("street"),
                "city": current.get("city"),
                "state": current.get("state"),
                "zip": current.get("zip"),
                "kind": "current",
            }]
        elif isinstance(current, str) and current.strip():
            addresses = [_parse_place_text(current, kind="current")]
    residence = props.get("place_of_residence")
    if isinstance(residence, str) and residence.strip() and not addresses:
        addresses = [_parse_place_text(residence, kind="current")]
    if not addresses and (props.get("city") or props.get("state")):
        addresses = [{
            "street": None, "city": props.get("city"),
            "state": props.get("state"), "zip": props.get("zip"),
            "kind": "current",
        }]

    prior_cities: List[Dict[str, Any]] = []
    raw_prior = _pick("prior_cities")
    if isinstance(raw_prior, str):
        raw_prior = _parse_json_list(raw_prior)
    if isinstance(raw_prior, list):
        prior_cities = [p for p in raw_prior if isinstance(p, dict)]

    employment: List[Dict[str, Any]] = []
    raw_emp = _pick("employment")
    if isinstance(raw_emp, str):
        raw_emp = _parse_json_list(raw_emp)
    if isinstance(raw_emp, list):
        employment = [e for e in raw_emp if isinstance(e, dict)]

    descriptors: Dict[str, Any] = {}
    raw_desc = _pick("descriptors")
    if isinstance(raw_desc, str):
        raw_desc = _parse_json_obj(raw_desc)
    if isinstance(raw_desc, dict):
        descriptors.update(raw_desc)
    for key in ("sex", "gender", "height", "weight", "ethnicity"):
        if props.get(key) and key not in descriptors:
            descriptors[key] = props[key]

    def _strings(value: Any) -> List[str]:
        if isinstance(value, (list, tuple)):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []

    age_raw = _pick("age")
    try:
        age = int(age_raw) if age_raw is not None else None
    except (TypeError, ValueError):
        age = None
    return {
        "first": first,
        "last": last,
        "middle_names": middle_names,
        "full_name": full_name,
        "birth_year": birth_year,
        "birth_month": birth_month,
        "birth_year_exact": birth_year_exact,
        "age": age,
        "addresses": addresses,
        "prior_cities": prior_cities,
        "employment": employment,
        "descriptors": descriptors,
        "phones": _strings(_pick("phones")),
        "emails": _strings(_pick("emails")),
        "relative_names": _strings(_pick("relative_names")),
        "aliases": _strings(_pick("aliases")),
        "name_variants": parse_name_variants(
            _pick("name_variants"),
            _pick("alternate_surnames"),
            props.get("name_variants"),
            props.get("alternate_surnames"),
            primary_surname=last,
        ),
        "alternate_surnames": [
            v["surname"]
            for v in parse_name_variants(
                _pick("name_variants"),
                _pick("alternate_surnames"),
                props.get("name_variants"),
                props.get("alternate_surnames"),
                primary_surname=last,
            )
        ],
    }


def _year_of(value: Any) -> Optional[int]:
    """Extract a 4-digit year from a date-ish value, else None."""
    m = re.search(r"(1[89]\d{2}|20\d{2})", str(value or ""))
    return int(m.group(1)) if m else None


def _name_tokens(name: Any) -> List[str]:
    """Normalize a person name to lowercase tokens.

    Handles "Last, First" comma form, strips punctuation and
    generational suffixes (Jr/Sr/II/...), and splits hyphens so
    "Smith-Jones" tokenizes as two surname tokens.
    """
    text = str(name or "").strip().lower()
    if not text:
        return []
    if "," in text:
        parts = [p.strip() for p in text.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            text = f"{parts[1]} {parts[0]}"
    text = re.sub(r"[^a-z\s'-]", " ", text)
    text = text.replace("-", " ").replace("'", "")
    tokens = [t for t in text.split() if t and t not in _NAME_SUFFIXES]
    return tokens


def _first_and_surnames(tokens: List[str]) -> Tuple[str, List[str]]:
    """Split name tokens into (first, surname tokens).

    Middle initials (single letters) are dropped from the surname
    side so "Jane Q Public" and "Jane Public" agree. When every
    trailing token is an initial, they are kept (a name like
    "J R Smith" still yields surname "smith").
    """
    if not tokens:
        return "", []
    first = tokens[0]
    rest = tokens[1:]
    surnames = [t for t in rest if len(t) > 1] or rest
    return first, surnames


def _formal_first(first: str) -> str:
    """Formal form of a first name (itself when not a nickname)."""
    return NICKNAME_TO_FORMAL.get(first, first).lower()


def _first_names_equivalent(a: str, b: str) -> bool:
    """True when two first names are the same or nickname-equivalent."""
    if not a or not b:
        return False
    if a == b:
        return True
    return _formal_first(a) == _formal_first(b)


def _surname_agrees(a: List[str], b: List[str]) -> bool:
    """True when two surname token lists agree.

    Agreement means the last surname tokens are equal, or one side's
    last token appears in the other side's surname tokens (handles
    "Smith-Jones" vs "Jones" / "Smith"). A shared middle token
    alone (e.g. both "Mary Ann ...") does not count.
    """
    if not a or not b:
        return False
    if a[-1] == b[-1]:
        return True
    return a[-1] in b or b[-1] in a


_AGREEMENT_RANK = {"none": 0, "alias": 1, "nickname": 2, "first_last": 3, "exact": 4}


def _surname_tokens_of(names: Sequence[str]) -> set:
    """Last-token surnames across a set of name forms."""
    out = set()
    for name in names or []:
        tokens = _name_tokens(name)
        if tokens:
            out.add(tokens[-1])
    return out


def _middle_tokens(name: str, surname_tokens: Optional[set] = None) -> List[str]:
    """Middle-name tokens of one name form.

    Tokens strictly between the first token and the final surname
    token, excluding tokens that serve as surnames in the person's
    other name forms (a maiden surname in middle position, e.g.
    "Farrah E Lott Johnson", is surname-side, not a middle name).
    """
    tokens = _name_tokens(name)
    if len(tokens) < 3:
        return []
    exclude = set(surname_tokens or set())
    exclude.discard(tokens[-1])
    return [t for t in tokens[1:-1] if t not in exclude]


def _middles_compatible(a: str, b: str) -> bool:
    """True when two middle tokens can be the same middle name."""
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) == 1 and b.startswith(a):
        return True
    if len(b) == 1 and a.startswith(b):
        return True
    return False


def _middle_conflict(
    subject_middles: Sequence[str], candidate_middles: Sequence[str]
) -> bool:
    """True when known middles on both sides cannot be reconciled.

    A conflict requires middles known on BOTH sides with no
    compatible pair (initial vs full name compares by initial).
    An unknown middle on either side is not a conflict.
    """
    s = [t for t in subject_middles if t]
    c = [t for t in candidate_middles if t]
    if not s or not c:
        return False
    return not any(_middles_compatible(sm, cm) for sm in s for cm in c)


def _pair_level(
    subject_name: str,
    candidate_name: str,
    subject_middles: Sequence[str],
    candidate_middles: Sequence[str],
) -> str:
    """Agreement level between two primary name forms.

    Returns "exact", "first_last", "nickname", or "none". Middle
    compatibility is judged by the caller (conflict is a reject,
    not a level); "exact" requires middles to be present-and-
    compatible on both sides or absent on both.
    """
    s_tokens = _name_tokens(subject_name)
    c_tokens = _name_tokens(candidate_name)
    if not s_tokens or not c_tokens:
        return "none"
    s_first, s_surnames = _first_and_surnames(s_tokens)
    c_first, c_surnames = _first_and_surnames(c_tokens)
    if not _surname_agrees(s_surnames, c_surnames):
        return "none"
    if s_first == c_first:
        s_mid = [t for t in subject_middles if t]
        c_mid = [t for t in candidate_middles if t]
        if s_tokens == c_tokens:
            return "exact"
        if s_mid and c_mid:
            return "exact"
        if not s_mid and not c_mid:
            return "exact"
        return "first_last"
    if _first_names_equivalent(s_first, c_first):
        return "nickname"
    return "none"


def _name_verdict(
    facts: SubjectFacts, candidate: Dict[str, Any]
) -> Dict[str, Any]:
    """Name agreement + middle-conflict verdict for one candidate.

    Agreement is judged on the PRIMARY names first. Investigator
    (subject) aliases are authoritative alternate names; candidate
    aliases are source assertions and can only reach the weak
    "alias" tier. A primary-name middle conflict rejects outright
    — no alias agreement overrides it (the Farrah E failure mode:
    the wrong candidate's alias list contained the subject's name).
    """
    cand_primary = str(candidate.get("name") or "")
    cand_aliases = [str(a) for a in candidate.get("aliases") or [] if str(a).strip()]
    cand_names = [cand_primary] + cand_aliases
    subj_primary = facts.primary_name() or (
        f"{facts.first} {facts.last}".strip()
    )
    subj_aliases = [a for a in facts.aliases if a.strip()]

    cand_surnames = _surname_tokens_of(cand_names)
    cand_middles = _middle_tokens(cand_primary, cand_surnames)
    extra_middles = candidate.get("middle_names") or []
    if isinstance(extra_middles, (list, tuple)):
        for tok in extra_middles:
            for t in _name_tokens(str(tok)):
                if t not in cand_middles and t not in cand_surnames:
                    cand_middles.append(t)
    subj_surnames = _surname_tokens_of([subj_primary] + subj_aliases)
    # Surname-variant tokens are surname-side too: a candidate
    # "Racheal Kimberling Strickland" carries the maiden surname
    # in middle position, not a middle name.
    variant_forms = facts.variant_name_forms()
    for _form, variant in variant_forms:
        subj_surnames.add(variant["surname_key"])
    # A maiden surname in middle position ("Jane Public-Smith" for
    # subject Jane Public) is surname-side, not a middle name: the
    # subject's surnames are excluded from candidate middles too.
    cand_middles = [
        t for t in cand_middles if t not in subj_surnames
    ]
    subj_middles = [
        t for name in facts.middle_names for t in _name_tokens(name)
    ] or _middle_tokens(subj_primary, subj_surnames)

    conflict = _middle_conflict(subj_middles, cand_middles)
    level = _pair_level(subj_primary, cand_primary, subj_middles, cand_middles)
    basis = "primary"
    matched_variant: Optional[Dict[str, Any]] = None
    if level == "none" and not conflict:
        # Surname variant (maiden/married/former name): a
        # structured seed anchor, authoritative like the primary
        # name. The variant form's own middles must also be
        # compatible — a variant never explains away a middle
        # conflict.
        for form, variant in variant_forms:
            form_middles = (
                _middle_tokens(form, subj_surnames)
                if variant.get("full_name") else subj_middles
            )
            pair = _pair_level(form, cand_primary, form_middles, cand_middles)
            if pair != "none" and not _middle_conflict(
                form_middles, cand_middles
            ):
                level = "first_last" if pair == "exact" else pair
                basis = "surname_variant"
                matched_variant = variant
                break
    if level == "none" and not conflict:
        # Investigator-known alternate name (e.g. maiden name)
        # against the candidate's primary name: authoritative.
        for alias in subj_aliases:
            alias_middles = _middle_tokens(alias, subj_surnames)
            pair = _pair_level(alias, cand_primary, alias_middles, cand_middles)
            if pair != "none" and not _middle_conflict(alias_middles, cand_middles):
                level = "first_last" if pair == "exact" else pair
                basis = "subject_alias"
                break
    if level == "none" and not conflict:
        # Candidate-asserted aliases only: weak evidence.
        for alias in cand_aliases:
            alias_middles = _middle_tokens(alias, cand_surnames)
            if _pair_level(subj_primary, alias, subj_middles, alias_middles) != "none":
                level = "alias"
                basis = "candidate_alias"
                break
        if level == "none":
            for s_alias in subj_aliases:
                for c_alias in cand_aliases:
                    if _pair_level(
                        s_alias, c_alias,
                        _middle_tokens(s_alias, subj_surnames),
                        _middle_tokens(c_alias, cand_surnames),
                    ) != "none":
                        level = "alias"
                        basis = "alias_pair"
                        break
                if level != "none":
                    break
    return {
        "level": "none" if conflict else level,
        "middle_conflict": conflict,
        "subject_middles": subj_middles,
        "candidate_middles": cand_middles,
        "basis": basis,
        "matched_variant": matched_variant,
    }


def name_agreement(
    subject_names: Sequence[str], candidate_names: Sequence[str]
) -> str:
    """Best name agreement across subject/candidate name forms.

    The first entry of each list is the primary name; the rest are
    aliases. A primary-name middle conflict yields "none" — alias
    agreement never overrides it.

    Args:
        subject_names: Subject primary name plus known aliases.
        candidate_names: Candidate name plus candidate aliases.

    Returns:
        One of "exact", "first_last", "nickname", "alias", "none".
    """
    subject_names = [str(n) for n in subject_names or [] if str(n).strip()]
    candidate_names = [str(n) for n in candidate_names or [] if str(n).strip()]
    if not subject_names or not candidate_names:
        return "none"
    subj_primary = subject_names[0]
    cand_primary = candidate_names[0]
    subj_middles = _middle_tokens(
        subj_primary, _surname_tokens_of(subject_names)
    )
    cand_middles = [
        t
        for t in _middle_tokens(
            cand_primary, _surname_tokens_of(candidate_names)
        )
        if t not in _surname_tokens_of(subject_names)
    ]
    if _middle_conflict(subj_middles, cand_middles):
        return "none"
    level = _pair_level(subj_primary, cand_primary, subj_middles, cand_middles)
    if level != "none":
        return level
    for alias in subject_names[1:]:
        pair = _pair_level(
            alias, cand_primary,
            _middle_tokens(alias, _surname_tokens_of(subject_names)),
            cand_middles,
        )
        if pair != "none":
            return "first_last" if pair == "exact" else pair
    for alias in candidate_names[1:]:
        if _pair_level(
            subj_primary, alias, subj_middles,
            _middle_tokens(alias, _surname_tokens_of(candidate_names)),
        ) != "none":
            return "alias"
    return "none"


def normalize_name_parts(
    first: Any = "",
    last: Any = "",
    full_name: Any = "",
    aliases: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Normalize a person's name into first/middle/last + variants.

    People-search fan-out sometimes stores a middle initial inside
    the surname field (``last_name="A Labaume"`` for James A
    Labaume). Searches built from that raw surname miss every
    record filed under the real surname, and substring scoring
    against "James Arthur Labaume" never reaches threshold. This
    helper repairs that shape deterministically:

    * a leading single-letter token in ``last`` becomes a middle
      initial, the remainder is the surname;
    * a 3+ token ``full_name`` splits first / middles / surname
      (last token);
    * aliases that agree on first + surname contribute fuller
      variants (e.g. "James Arthur Labaume" from a record title).

    Args:
        first: First name as stored (may be empty).
        last: Surname as stored (may carry a leading initial).
        full_name: Full display name, when known.
        aliases: Other known name forms for the person.

    Returns:
        Dict with ``first``, ``last`` (surname), ``middles``
        (lowercase middle tokens), ``full`` (best full form), and
        ``variants`` (deduped full-name forms, fullest first).
    """
    first_t = _name_tokens(first)
    last_t = _name_tokens(last)
    full_t = _name_tokens(full_name)

    middles: List[str] = []
    if len(full_t) >= 2:
        first_tok = full_t[0]
        surname = full_t[-1]
        middles = full_t[1:-1]
    else:
        first_tok = first_t[0] if first_t else ""
        middles = first_t[1:]
        surname_tokens = list(last_t)
        while len(surname_tokens) >= 2 and len(surname_tokens[0]) == 1:
            middles.append(surname_tokens.pop(0))
        surname = surname_tokens[-1] if surname_tokens else ""
        if len(surname_tokens) > 1:
            middles.extend(surname_tokens[:-1])

    def _display(tokens: List[str]) -> str:
        return " ".join(t.title() if len(t) > 1 else t.upper() for t in tokens)

    variants: List[str] = []

    def _add_variant(tokens: List[str]) -> None:
        if len(tokens) >= 2:
            form = _display(tokens)
            if form and form not in variants:
                variants.append(form)

    if first_tok and surname:
        _add_variant([first_tok] + middles + [surname])
    for alias in aliases or []:
        a_tokens = _name_tokens(alias)
        if len(a_tokens) < 2:
            continue
        a_first, a_surnames = _first_and_surnames(a_tokens)
        if (
            first_tok and surname
            and _first_names_equivalent(a_first, first_tok)
            and _surname_agrees(a_surnames, [surname])
        ):
            _add_variant(a_tokens)
            for tok in a_tokens[1:-1]:
                if tok not in middles:
                    middles.append(tok)
    if first_tok and surname:
        _add_variant([first_tok, surname])
    variants.sort(key=lambda v: len(v.split()), reverse=True)
    return {
        "first": _display([first_tok]) if first_tok else "",
        "last": _display([surname]) if surname else "",
        "middles": middles,
        "full": variants[0] if variants else _display(full_t),
        "variants": variants,
    }


def name_parts_of(facts: SubjectFacts) -> Dict[str, Any]:
    """Name parts for a SubjectFacts, including surname variants.

    Wraps :func:`normalize_name_parts` over the subject's primary
    name and aliases, then attaches ``surname_variants`` (variant
    surname keys + display forms) so :func:`name_match` agrees
    via any known surname — used by record-party checks (MyCase
    direct-fetch) where the subject may be a party under a
    married/maiden name.
    """
    parts = normalize_name_parts(
        first=facts.first,
        last=facts.last,
        full_name=facts.primary_name(),
        aliases=facts.aliases,
    )
    variants = facts.surname_variants()
    parts["surname_variants"] = [v["surname"] for v in variants]
    parts["variant_forms"] = [form for form, _v in facts.variant_name_forms()]
    return parts


def name_match(
    candidate_name: Any, parts: Dict[str, Any]
) -> Dict[str, Any]:
    """Token-based name agreement + score for one candidate name.

    Args:
        candidate_name: Candidate display name.
        parts: Output of :func:`normalize_name_parts` (optionally
            carrying ``surname_variants`` from
            :func:`name_parts_of`).

    Returns:
        Dict with ``agrees`` (first + surname token agreement,
        surname matched against the primary surname or any
        surname variant), ``middle_match`` (a subject middle
        token matches a candidate middle token or its initial),
        ``matched_surname`` (the surname that agreed, primary
        first), and ``score`` (0..0.75 name-only component:
        surname 0.35, first 0.25, middle 0.15).
    """
    c_tokens = _name_tokens(candidate_name)
    if not c_tokens or not parts.get("first") or not parts.get("last"):
        return {
            "agrees": False, "middle_match": False,
            "matched_surname": "", "score": 0.0,
        }
    c_first, c_surnames = _first_and_surnames(c_tokens)
    matched_surname = ""
    if _surname_agrees(c_surnames, _name_tokens(parts["last"])):
        matched_surname = str(parts["last"])
    else:
        for variant_surname in parts.get("surname_variants") or []:
            if _surname_agrees(
                c_surnames, _name_tokens(str(variant_surname))
            ):
                matched_surname = str(variant_surname)
                break
    surname_ok = bool(matched_surname)
    first_ok = _first_names_equivalent(
        c_first, _name_tokens(parts["first"])[0]
    )
    c_middles = c_tokens[1:-1] if len(c_tokens) > 2 else []
    middle_match = False
    for m in parts.get("middles") or []:
        for cm in c_middles:
            if m == cm or (len(m) == 1 and cm.startswith(m)) or (
                len(cm) == 1 and m.startswith(cm)
            ):
                middle_match = True
    score = 0.0
    if surname_ok:
        score += 0.35
    if first_ok:
        score += 0.25
    if middle_match:
        score += 0.15
    return {
        "agrees": bool(surname_ok and first_ok),
        "middle_match": middle_match,
        "matched_surname": matched_surname,
        "score": round(score, 3),
    }


def search_name_forms(
    first: str,
    last: str,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Ordered name forms a people search must run (Track J).

    The primary name first, then one form per surname variant
    known for the subject (from ``subject_facts``). Each form:
    {first, last, full_name, surname, source, source_url,
    is_primary}. Scrapers search every form with the same
    city/state, annotate candidates with the form's surname,
    pool, and score once — records filed under a married or
    maiden name are found instead of missed.
    """
    facts = SubjectFacts.from_dict(subject_facts or {})
    if not (facts.first and facts.last):
        facts.first = facts.first or str(first or "").strip()
        facts.last = facts.last or str(last or "").strip()
    forms: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for entry in facts.search_surnames():
        key = _surname_key(entry["surname"])
        if not key or key in seen:
            continue
        seen.add(key)
        forms.append({
            "first": facts.first or str(first or "").strip(),
            "last": entry["surname"],
            "full_name": entry["full_name"],
            "surname": entry["surname"],
            "source": entry["source"],
            "source_url": entry.get("source_url") or "",
            "is_primary": bool(entry.get("is_primary")),
        })
    if not forms and (first or last):
        forms.append({
            "first": str(first or "").strip(),
            "last": str(last or "").strip(),
            "full_name": f"{first} {last}".strip(),
            "surname": str(last or "").strip(),
            "source": "primary",
            "source_url": "",
            "is_primary": True,
        })
    return forms


def dedupe_pooled_candidates(
    candidates: List[Dict[str, Any]],
    key_fields: Sequence[str] = ("record_url", "detail_url", "name", "age"),
) -> List[Dict[str, Any]]:
    """Dedupe pooled candidates across surname-variant searches.

    The same record can surface under two surname searches
    (e.g. a profile listing both names). Identity is the
    record/detail URL when present, else name + age + city.
    The first occurrence wins (primary-surname searches run
    first), but a later duplicate's searched_surname is kept
    in ``also_found_via`` so provenance is not lost.
    """
    seen: Dict[str, Dict[str, Any]] = {}
    pooled: List[Dict[str, Any]] = []
    for cand in candidates or []:
        url = str(cand.get("record_url") or cand.get("detail_url") or "")
        if url:
            # URL + age: the same record under two surname
            # searches carries the same age; distinct cards
            # sharing a URL with different ages stay distinct
            # so gate ambiguity is preserved.
            key = f"url:{url}|{cand.get('age') or ''}"
        else:
            key = "nc:" + "|".join(
                _norm_place(cand.get(field)) if field != "age"
                else str(cand.get(field) or "")
                for field in ("name", "age", "city", "current_city")
            )
        existing = seen.get(key)
        if existing is None:
            seen[key] = cand
            pooled.append(cand)
            continue
        via = str(cand.get("searched_surname") or "")
        if via and via != str(existing.get("searched_surname") or ""):
            also = existing.setdefault("also_found_via", [])
            if via not in also:
                also.append(via)
    return pooled


def _norm_place(value: Any) -> str:
    """Normalize a city/state string for comparison."""
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _street_key(street: Any) -> Tuple[str, Tuple[str, ...]]:
    """Split a street address into (house number, core name tokens).

    Directionals and suffixes are canonicalized ("1911 Spang Ave"
    and "1911 Spang Avenue" agree). Unit designators (apt/ste/#)
    and everything after them are dropped.
    """
    text = re.sub(r"[^a-z0-9\s#]", " ", str(street or "").lower())
    tokens = text.split()
    core: List[str] = []
    for tok in tokens:
        if tok in ("apt", "apartment", "ste", "suite", "unit", "#"):
            break
        core.append(_STREET_SUFFIXES.get(tok, tok))
    number = ""
    if core and core[0].isdigit():
        number = core[0]
        core = core[1:]
    return number, tuple(core)


def _streets_overlap(
    candidate_streets: Sequence[str],
    subject_streets: Sequence[str],
    city_match: bool,
) -> bool:
    """True when a candidate street overlaps a known subject street.

    Full overlap: equal house numbers and equal core name tokens.
    Partial addresses (no house number, common on people-search
    free tiers) overlap only when the core name tokens are equal
    AND the city also matches — a street name alone is too common
    to corroborate identity.
    """
    for cand in candidate_streets or []:
        c_num, c_core = _street_key(cand)
        if not c_core:
            continue
        for subj in subject_streets or []:
            s_num, s_core = _street_key(subj)
            if not s_core or c_core != s_core:
                continue
            if c_num and s_num:
                if c_num == s_num:
                    return True
            elif city_match:
                return True
    return False


def _email_partials_consistent(
    a: Dict[str, Any], b: Dict[str, Any]
) -> Optional[str]:
    """Mask-vs-mask email consistency: "strong", "weak", or None.

    Two masks of the same address share a domain and agree on every
    visible local-part character (one visible prefix extends the
    other; suffixes likewise). Strength follows the total distinct
    visible local characters, mirroring partial_identifiers.
    """
    domain_a = str(a.get("domain") or "").lower()
    domain_b = str(b.get("domain") or "").lower()
    if not domain_a or domain_a != domain_b:
        return None
    prefix_a = str(a.get("local_prefix") or "").lower()
    prefix_b = str(b.get("local_prefix") or "").lower()
    suffix_a = str(a.get("local_suffix") or "").lower()
    suffix_b = str(b.get("local_suffix") or "").lower()
    if not (prefix_a.startswith(prefix_b) or prefix_b.startswith(prefix_a)):
        return None
    if not (suffix_a.endswith(suffix_b) or suffix_b.endswith(suffix_a)):
        return None
    visible = len(prefix_a) + len(suffix_a) + len(prefix_b) + len(suffix_b)
    shared = max(len(prefix_a), len(prefix_b)) + max(len(suffix_a), len(suffix_b))
    if shared >= pi.EMAIL_STRONG_VISIBLE or visible >= 2 * pi.EMAIL_STRONG_VISIBLE:
        return "strong"
    return "weak"


def partial_corroboration(
    partial_phones: Sequence[Dict[str, Any]],
    partial_emails: Sequence[Dict[str, Any]],
    facts: SubjectFacts,
) -> Dict[str, Any]:
    """Corroboration tier of candidate masks against subject facts.

    Checks candidate partials against the subject's full values
    (via partial_identifiers.corroborate) and against the subject's
    stored partials (mask-vs-mask agreement). Returns the same
    {tier, evidence, conflicts} shape as pi.corroborate.
    """
    result = pi.corroborate(
        list(partial_phones or []),
        list(partial_emails or []),
        facts.phones,
        facts.emails,
    )
    tiers = [result["tier"]]
    for cp in partial_phones or []:
        for kp in facts.partial_phones:
            check = pi.phone_partials_check(cp, kp)
            if check["verdict"] == "consistent":
                tiers.append(check["strength"])
                result["evidence"].append(
                    f"phone partial {cp.get('raw')} agrees with stored "
                    f"partial {kp.get('raw')} on overlapping digits"
                )
    for ce in partial_emails or []:
        for ke in facts.partial_emails:
            strength = _email_partials_consistent(ce, ke)
            if strength:
                tiers.append(strength)
                result["evidence"].append(
                    f"email partial {ce.get('raw')} agrees with stored "
                    f"partial {ke.get('raw')}"
                )
    if "strong" in tiers or tiers.count("weak") >= 2:
        result["tier"] = "strong"
    elif "weak" in tiers:
        result["tier"] = "weak"
    return result


def _candidate_age(candidate: Dict[str, Any]) -> Optional[int]:
    """Candidate age from age or birth_year fields, else None."""
    age = candidate.get("age")
    try:
        if age is not None:
            return int(age)
    except (TypeError, ValueError):
        pass
    birth_year = candidate.get("birth_year")
    try:
        if birth_year is not None:
            return datetime.now(timezone.utc).year - int(birth_year)
    except (TypeError, ValueError):
        pass
    return None


_EMPLOYER_GENERIC_TOKENS = {
    "inc", "llc", "corp", "co", "company", "the", "and", "of", "at",
    "store", "shop", "salon", "cut", "color", "center", "centre",
    "services", "service", "group", "enterprises", "salons",
}

_SEX_ALIASES = {
    "f": "female", "female": "female", "woman": "female", "women": "female",
    "m": "male", "male": "male", "man": "male", "men": "male",
}


def _norm_sex(value: Any) -> Optional[str]:
    """Normalize a sex/gender value to "female"/"male", else None."""
    return _SEX_ALIASES.get(str(value or "").strip().lower())


def _employer_tokens(value: Any) -> set:
    """Distinctive employer-name tokens for overlap comparison."""
    tokens = re.sub(r"[^a-z0-9\s]", " ", str(value or "").lower()).split()
    return {t for t in tokens if t not in _EMPLOYER_GENERIC_TOKENS}


def _employment_match(
    subject_employment: Sequence[Dict[str, Any]],
    candidate_employment: Sequence[Any],
) -> Optional[str]:
    """Evidence string when an employer matches, else None.

    A match needs at least two overlapping distinctive tokens (or
    exact normalized equality), so "Fantastic Sams" matches
    "Fantastic Sams Cut and Color" but not "Sam's Club".
    """
    cand_employers: List[str] = []
    for item in candidate_employment or []:
        if isinstance(item, dict):
            name = item.get("employer") or item.get("name") or ""
        else:
            name = str(item or "")
        if str(name).strip():
            cand_employers.append(str(name).strip())
    for subj in subject_employment or []:
        subj_name = str(subj.get("employer") or subj.get("name") or "").strip()
        if not subj_name:
            continue
        subj_tokens = _employer_tokens(subj_name)
        for cand_name in cand_employers:
            cand_tokens = _employer_tokens(cand_name)
            overlap = subj_tokens & cand_tokens
            if len(overlap) >= 2 or (
                subj_tokens and subj_tokens == cand_tokens
            ):
                return (
                    f"employer {cand_name!r} matches known employer "
                    f"{subj_name!r} (tokens: {', '.join(sorted(overlap))})"
                )
    return None


def _candidate_places(candidate: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Paired city/state places from a candidate dict.

    Prefers explicit ``places`` / ``addresses`` entries; falls back
    to zipping nothing (unpaired city/state lists stay unpaired and
    are handled by the caller as sets).
    """
    places: List[Dict[str, Any]] = []
    for key in ("places", "addresses"):
        for item in candidate.get(key) or []:
            if isinstance(item, dict) and (item.get("city") or item.get("state")):
                places.append({
                    "city": _norm_place(item.get("city")),
                    "state": _norm_place(item.get("state")),
                    "street": item.get("street") or item.get("address"),
                })
    return places


def _candidate_birth(candidate: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """Candidate (birth_year, birth_month) from any birth field."""
    year = candidate.get("birth_year")
    try:
        year = int(year) if year is not None else None
    except (TypeError, ValueError):
        year = None
    month = candidate.get("birth_month")
    try:
        month = int(month) if month is not None else None
    except (TypeError, ValueError):
        month = None
    if year is None:
        for key in ("birth_date", "born", "dob"):
            if candidate.get(key):
                year = _year_of(candidate[key])
                if month is None:
                    month = _month_of(candidate[key])
                if year is not None:
                    break
    if month is None and candidate.get("born"):
        month = _month_of(candidate["born"])
        if month is None:
            m = re.search(
                r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
                str(candidate["born"]).lower(),
            )
            if m:
                month = {
                    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5,
                    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
                    "nov": 11, "dec": 12,
                }[m.group(1)]
    return year, month


def exclusion_fingerprint(
    name: str,
    *,
    birth_year: Optional[int] = None,
    birth_month: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    reason: str = "",
) -> Dict[str, Any]:
    """Build a wrong-person exclusion fingerprint for a candidate.

    The fingerprint captures enough identity to block the same
    wrong person on future runs without blocking the real subject:
    first/last name, middle tokens, birth year/month, and
    city/state when known.
    """
    tokens = _name_tokens(name)
    return {
        "name": str(name or "").strip(),
        "first": tokens[0] if tokens else "",
        "last": tokens[-1] if len(tokens) > 1 else "",
        "middles": _middle_tokens(name, _surname_tokens_of([name])),
        "birth_year": birth_year,
        "birth_month": birth_month,
        "city": _norm_place(city),
        "state": _norm_place(state),
        "reason": reason,
    }


def _exclusion_matches(
    fingerprint: Dict[str, Any], candidate: Dict[str, Any]
) -> bool:
    """True when a candidate matches an investigator exclusion.

    Name (first + surname) must agree, every comparable fingerprint
    field must agree (middle compatibility, birth year within 1,
    state, city), and at least one discriminating field beyond the
    name must actually compare — a bare same-name candidate with no
    other data is not excluded on name alone.
    """
    cand_name = str(candidate.get("name") or "")
    c_tokens = _name_tokens(cand_name)
    if not c_tokens:
        return False
    fp_first = str(fingerprint.get("first") or "")
    fp_last = str(fingerprint.get("last") or "")
    if not fp_first and fingerprint.get("name"):
        fp_tokens = _name_tokens(fingerprint["name"])
        fp_first = fp_tokens[0] if fp_tokens else ""
        fp_last = fp_tokens[-1] if len(fp_tokens) > 1 else ""
    c_first, c_surnames = _first_and_surnames(c_tokens)
    if not _first_names_equivalent(fp_first, c_first):
        return False
    if not _surname_agrees(c_surnames, [fp_last] if fp_last else []):
        return False
    discriminating = 0
    fp_middles = [str(m) for m in fingerprint.get("middles") or [] if str(m)]
    cand_middles = _middle_tokens(
        cand_name,
        _surname_tokens_of(
            [cand_name] + [str(a) for a in candidate.get("aliases") or []]
        ),
    )
    if fp_middles and cand_middles:
        if _middle_conflict(fp_middles, cand_middles):
            return False
        discriminating += 1
    fp_year = fingerprint.get("birth_year")
    cand_year, _ = _candidate_birth(candidate)
    if fp_year is not None and cand_year is not None:
        if abs(int(fp_year) - cand_year) > 1:
            return False
        discriminating += 1
    fp_state = _norm_place(fingerprint.get("state"))
    cand_states = {
        _norm_place(s) for s in candidate.get("states") or [] if _norm_place(s)
    }
    cand_states |= {p["state"] for p in _candidate_places(candidate) if p["state"]}
    if fp_state and cand_states:
        if fp_state not in cand_states:
            return False
        discriminating += 1
    fp_city = _norm_place(fingerprint.get("city"))
    cand_cities = {
        _norm_place(c) for c in candidate.get("cities") or [] if _norm_place(c)
    }
    cand_cities |= {p["city"] for p in _candidate_places(candidate) if p["city"]}
    if fp_city and cand_cities:
        if fp_city not in cand_cities:
            return False
        discriminating += 1
    return discriminating >= 1


def verify_candidate(
    facts: SubjectFacts, candidate: Dict[str, Any]
) -> Dict[str, Any]:
    """Verify one candidate against subject facts and seed anchors.

    Args:
        facts: Known facts about the subject (see
            :class:`SubjectFacts`; anchors + exclusions included).
        candidate: Normalized candidate dict with keys ``name``,
            ``aliases``, ``middle_names``, ``age``, ``birth_year``,
            ``birth_month``, ``cities``, ``states``, ``streets``,
            ``places`` ([{city, state}]), ``addresses``
            ([{street, city, state, zip}]), ``phones`` (full
            values), ``emails`` (full values), ``partial_phones``,
            ``partial_emails``, ``relatives`` (names),
            ``employment`` ([{employer}] or [str]), ``sex``.
            Missing keys are unknown, never agreement.

    Returns:
        Verdict dict: ``verified``, ``score`` (0..1 ranking score),
        ``name_agreement`` ("exact"|"first_last"|"nickname"|
        "alias"|"none"), ``tier`` ("strong"|"weak"|"none"),
        ``strong_count``, ``weak_count``, ``corroborators``
        (labels), ``anchors_matched`` / ``anchors_contradicted``
        ([{anchor, tier?, evidence}]), ``anchors_unchecked``
        ([anchor names]), ``rejects`` (hard-reject labels),
        ``contradictions`` (blocking-but-not-hard labels),
        ``reasons`` (human-readable audit lines).
    """
    reasons: List[str] = []
    rejects: List[str] = []
    contradictions: List[str] = []
    corroborators: List[str] = []
    matched: List[Dict[str, Any]] = []
    contradicted: List[Dict[str, Any]] = []
    unchecked: List[str] = []

    def _match(anchor: str, tier: str, evidence: str, label: str) -> None:
        matched.append({"anchor": anchor, "tier": tier, "evidence": evidence})
        if label not in corroborators:
            corroborators.append(label)
        reasons.append(evidence)

    def _contradict(anchor: str, evidence: str, label: str) -> None:
        contradicted.append({"anchor": anchor, "evidence": evidence})
        if label not in contradictions:
            contradictions.append(label)
        reasons.append(evidence)

    # --- Investigator exclusions first: an excluded wrong person
    # can never verify again, whatever the source returns.
    for fingerprint in facts.exclusions or []:
        if _exclusion_matches(fingerprint, candidate):
            reason = str(fingerprint.get("reason") or "").strip()
            rejects.append("excluded_by_investigator")
            reasons.append(
                "candidate matches an investigator wrong-person "
                f"exclusion ({fingerprint.get('name') or 'unnamed'}"
                + (f": {reason}" if reason else "") + ")"
            )
            return {
                "verified": False,
                "score": 0.0,
                "name_agreement": "none",
                "name_basis": "excluded",
                "matched_variant": None,
                "searched_surname": str(
                    candidate.get("searched_surname") or ""
                ),
                "tier": "none",
                "strong_count": 0,
                "weak_count": 0,
                "corroborators": [],
                "anchors_matched": [],
                "anchors_contradicted": [{
                    "anchor": "exclusion",
                    "evidence": reasons[-1],
                }],
                "anchors_unchecked": [],
                "rejects": rejects,
                "contradictions": [],
                "reasons": reasons,
            }

    # --- Name agreement on primary names, middle conflict rejects.
    name_verdict = _name_verdict(facts, candidate)
    agreement = name_verdict["level"]
    name_base = {
        "exact": 0.45, "first_last": 0.42, "nickname": 0.40,
        "alias": 0.25, "none": 0.0,
    }[agreement]
    if name_verdict["middle_conflict"]:
        rejects.append("middle_name_conflict")
        _contradict(
            "middle_name",
            "middle name conflict: subject middle "
            f"{name_verdict['subject_middles']} vs candidate middle "
            f"{name_verdict['candidate_middles']} — different person",
            "middle_name_conflict",
        )
    elif agreement == "exact":
        reasons.append("name matches exactly (including middle name)")
    elif agreement == "first_last":
        reasons.append("first and last name match")
    elif agreement == "nickname":
        reasons.append("first name is a nickname/formal equivalent")
    elif agreement == "alias":
        reasons.append(
            "name agrees only via a candidate alias (weak name evidence)"
        )
    else:
        rejects.append("name_mismatch")
        reasons.append(
            f"candidate name {candidate.get('name')!r} does not agree "
            f"with subject {facts.primary_name()}"
        )
    matched_variant = name_verdict.get("matched_variant")
    if matched_variant and agreement != "none":
        reasons.append(
            "matched via alternate surname: "
            f"{matched_variant['surname']} "
            f"({variant_source_label(matched_variant.get('source'))})"
        )

    # --- Birth / age.
    cand_year, cand_month = _candidate_birth(candidate)
    cand_age = _candidate_age(candidate)
    subject_age = facts.effective_age()
    birth_checked = False
    if facts.birth_year is not None and cand_year is not None:
        birth_checked = True
        diff = abs(facts.birth_year - cand_year)
        if facts.birth_year_exact:
            if diff == 0:
                if (
                    facts.birth_month is not None
                    and cand_month is not None
                    and facts.birth_month != cand_month
                ):
                    _match(
                        "birth", "weak",
                        f"birth year {cand_year} matches but birth month "
                        f"{cand_month} differs from known {facts.birth_month}",
                        "birth_year",
                    )
                else:
                    _match(
                        "birth", "strong",
                        f"birth year {cand_year} matches"
                        + (" (month agrees)" if cand_month is not None
                           and facts.birth_month is not None else ""),
                        "birth_year",
                    )
            elif diff <= 2:
                _match(
                    "birth", "weak",
                    f"birth year {cand_year} within {diff} of known "
                    f"{facts.birth_year}",
                    "birth_year_near",
                )
            else:
                rejects.append("birth_year_conflict")
                _contradict(
                    "birth",
                    f"birth year {cand_year} conflicts with known "
                    f"{facts.birth_year}",
                    "birth_year_conflict",
                )
        else:
            if diff <= 1:
                _match(
                    "birth", "weak",
                    f"birth year {cand_year} agrees with approximate "
                    f"known {facts.birth_year}",
                    "age",
                )
            elif diff > 2:
                rejects.append("birth_year_conflict")
                _contradict(
                    "birth",
                    f"birth year {cand_year} conflicts with approximate "
                    f"known {facts.birth_year} (diff {diff} > 2)",
                    "birth_year_conflict",
                )
            else:
                reasons.append(
                    f"birth year {cand_year} is {diff} years from "
                    f"approximate known {facts.birth_year} (not corroboration)"
                )
    if not birth_checked and subject_age is not None and cand_age is not None:
        birth_checked = True
        diff = abs(subject_age - cand_age)
        if diff <= 2:
            _match(
                "birth", "weak",
                f"age {cand_age} agrees with known {subject_age}",
                "age",
            )
        elif diff > 3:
            rejects.append("age_conflict")
            _contradict(
                "birth",
                f"age {cand_age} conflicts with known {subject_age}",
                "age_conflict",
            )
        else:
            reasons.append(
                f"age {cand_age} is 3 years from known {subject_age} "
                "(not corroboration)"
            )
    if (facts.birth_year is not None or facts.age is not None) and not birth_checked:
        unchecked.append("birth")

    # --- Places: city/state, prior cities, state contradiction.
    cand_places = _candidate_places(candidate)
    cand_cities = {
        _norm_place(c) for c in candidate.get("cities") or [] if _norm_place(c)
    } | {p["city"] for p in cand_places if p["city"]}
    cand_states = {
        _norm_place(s) for s in candidate.get("states") or [] if _norm_place(s)
    } | {p["state"] for p in cand_places if p["state"]}
    subject_cities = {_norm_place(c) for c in facts.cities if _norm_place(c)}
    subject_states = facts.seed_states()
    city_match = bool(subject_cities & cand_cities)
    state_overlap = bool(subject_states & cand_states)
    if city_match:
        if state_overlap:
            # City and state are separate weak corroborators: a
            # name+location query (no strong anchors) verifies on
            # both agreeing, while state alone never corroborates.
            _match("place", "weak", "known city matches", "city_state")
            _match("place", "weak", "known state matches", "city_state")
        else:
            _match("place", "weak", "known city matches", "city")

    prior_hit = None
    for prior in facts.prior_cities or []:
        p_city = _norm_place(prior.get("city"))
        p_state = _norm_place(prior.get("state"))
        if not p_city:
            continue
        paired = any(
            p["city"] == p_city and (not p_state or p["state"] == p_state)
            for p in cand_places
        )
        if paired:
            prior_hit = f"{prior.get('city')}, {prior.get('state') or ''}".strip(", ")
            break
        if not cand_places and p_city in cand_cities and (
            not p_state or p_state in cand_states
        ):
            prior_hit = f"{prior.get('city')}, {prior.get('state') or ''}".strip(", ")
            break
    if prior_hit:
        _match(
            "prior_city", "strong",
            f"candidate address history includes seed prior city {prior_hit}",
            "prior_city",
        )
    elif facts.prior_cities and not cand_places and not cand_cities:
        unchecked.append("prior_city")

    cand_streets = [str(s) for s in candidate.get("streets") or [] if str(s).strip()]
    cand_streets += [
        str(p["street"]) for p in cand_places if p.get("street")
    ]
    history_available = (
        len(cand_places) > 1
        or len(cand_states) > 1
        or bool(cand_streets)
        or len(candidate.get("addresses") or []) > 1
    )
    if subject_states and cand_states and not state_overlap:
        evidence = (
            "candidate states "
            f"{sorted(s.upper() for s in cand_states)} share no state "
            f"with seed states {sorted(s.upper() for s in subject_states)}"
        )
        if history_available:
            rejects.append("state_mismatch_no_overlap")
            _contradict("place", evidence + " (address history present)",
                        "state_mismatch_no_overlap")
        else:
            _contradict("place", evidence + " (no address history to check)",
                        "state_mismatch_unconfirmed")

    # --- Street address.
    subject_streets = list(facts.streets)
    street_strong = False
    for cand_street in cand_streets:
        c_num, c_core = _street_key(cand_street)
        if not c_core or not c_num:
            continue
        for subj_street in subject_streets:
            s_num, s_core = _street_key(subj_street)
            if s_num and s_core == c_core and s_num == c_num:
                street_strong = True
                _match(
                    "street_address", "strong",
                    f"street address {cand_street!r} matches known "
                    f"{subj_street!r}",
                    "street_address",
                )
                break
        if street_strong:
            break
    if not street_strong and _streets_overlap(
        cand_streets, subject_streets, city_match
    ):
        _match(
            "street_address", "weak",
            "street name overlaps a known address (no house-number match)",
            "street_name",
        )
    if subject_streets and not cand_streets:
        unchecked.append("street_address")

    # --- Identifiers (full + partial).
    subject_phones = {
        d for d in (pi.normalize_phone_digits(p) for p in facts.phones) if d
    }
    cand_phones = {
        d
        for d in (
            pi.normalize_phone_digits(p) for p in candidate.get("phones") or []
        )
        if d
    }
    subject_emails = {e.strip().lower() for e in facts.emails if e.strip()}
    cand_emails = {
        str(e).strip().lower()
        for e in candidate.get("emails") or []
        if str(e).strip()
    }
    identifier_strong = bool(
        subject_phones & cand_phones or subject_emails & cand_emails
    )
    if identifier_strong:
        _match(
            "identifier", "strong",
            "a full phone/email matches a known value",
            "identifier",
        )
    corr = partial_corroboration(
        candidate.get("partial_phones") or [],
        candidate.get("partial_emails") or [],
        facts,
    )
    if corr["tier"] == "strong":
        _match(
            "identifier", "strong",
            "; ".join(corr["evidence"][:3]) or "strong partial identifier match",
            "partial_identifiers",
        )
    elif corr["tier"] == "weak":
        _match(
            "identifier", "weak",
            "; ".join(corr["evidence"][:3]) or "weak partial identifier match",
            "partial_identifiers",
        )
    if (facts.phones or facts.emails) and not (
        cand_phones or cand_emails
        or candidate.get("partial_phones") or candidate.get("partial_emails")
    ):
        unchecked.append("identifier")

    # --- Relatives.
    relative_hit = None
    for rel_name in candidate.get("relatives") or []:
        if name_agreement(facts.relative_names, [str(rel_name)]) != "none":
            relative_hit = str(rel_name)
            break
    if relative_hit:
        _match(
            "relative", "strong",
            f"relative {relative_hit!r} matches a known relative",
            "relative_overlap",
        )
    elif facts.relative_names and not (candidate.get("relatives") or []):
        unchecked.append("relative")

    # --- Employment.
    cand_employment = candidate.get("employment") or []
    emp_evidence = _employment_match(facts.employment, cand_employment)
    if emp_evidence:
        _match("employment", "strong", emp_evidence, "employment")
    elif facts.employment:
        if cand_employment:
            reasons.append(
                "candidate employment does not overlap known employment "
                "(jobs change; not a contradiction)"
            )
        else:
            unchecked.append("employment")

    # --- Sex descriptor.
    subj_sex = _norm_sex(
        facts.descriptors.get("sex") or facts.descriptors.get("gender")
    )
    cand_sex = _norm_sex(candidate.get("sex") or candidate.get("gender"))
    if subj_sex and cand_sex:
        if subj_sex == cand_sex:
            _match("descriptor", "weak", f"sex matches ({subj_sex})", "sex")
        else:
            _contradict(
                "descriptor",
                f"candidate sex {cand_sex} differs from known {subj_sex}",
                "sex_mismatch",
            )
    elif subj_sex and not cand_sex:
        unchecked.append("descriptor")

    strong_count = sum(1 for m in matched if m["tier"] == "strong")
    weak_count = sum(1 for m in matched if m["tier"] == "weak")
    tier = "strong" if strong_count else ("weak" if weak_count else "none")

    # Blocking contradictions (soft): a state mismatch without
    # history, or a sex mismatch, blocks verification unless a
    # strong identifier/street match proves identity anyway.
    hard_proof = identifier_strong or street_strong
    blocking = [
        c for c in contradictions
        if c in ("state_mismatch_unconfirmed", "sex_mismatch")
    ]
    if blocking and hard_proof:
        reasons.append(
            "soft contradiction(s) "
            f"{blocking} overridden by strong identifier/street proof"
        )
        blocking = []

    if agreement == "alias":
        corroboration_ok = strong_count >= 1
        if not corroboration_ok and not rejects:
            reasons.append(
                "alias-only name agreement requires a strong corroborator"
            )
    elif facts.has_strong_anchors():
        corroboration_ok = strong_count >= 1
        if not corroboration_ok and not rejects:
            reasons.append(
                "seed carries strong anchors but the candidate matches "
                "none — lead only, not verified"
            )
    else:
        corroboration_ok = strong_count >= 1 or weak_count >= 2
        if not corroboration_ok and not rejects and agreement != "none":
            reasons.append(
                "name agrees but corroboration is below threshold "
                f"(strong={strong_count}, weak={weak_count})"
            )

    verified = (
        agreement != "none"
        and not rejects
        and not blocking
        and corroboration_ok
    )
    score = name_base + 0.15 * strong_count + 0.06 * weak_count
    return {
        "verified": verified,
        "score": round(max(0.0, min(1.0, score)), 3),
        "name_agreement": agreement,
        "name_basis": name_verdict.get("basis"),
        "matched_variant": matched_variant,
        "searched_surname": str(candidate.get("searched_surname") or ""),
        "tier": tier,
        "strong_count": strong_count,
        "weak_count": weak_count,
        "corroborators": corroborators,
        "anchors_matched": matched,
        "anchors_contradicted": contradicted,
        "anchors_unchecked": unchecked,
        "rejects": rejects,
        "contradictions": contradictions,
        "reasons": reasons,
    }


def _candidate_surname_key(candidate: Dict[str, Any]) -> str:
    """Normalized surname key from a candidate's name."""
    tokens = _name_tokens(candidate.get("name"))
    return _surname_key(tokens[-1]) if tokens else ""


def _subject_surname_keys(facts: SubjectFacts) -> set:
    """All surnames the subject is known by (primary + variants)."""
    keys = set()
    if facts.last:
        keys.add(_surname_key(facts.last))
    for variant in facts.name_variants or []:
        key = str((variant or {}).get("surname_key") or "")
        if not key:
            key = _surname_key((variant or {}).get("surname"))
        if key:
            keys.add(key)
    for alias in facts.aliases or []:
        tokens = _name_tokens(alias)
        if tokens:
            keys.add(_surname_key(tokens[-1]))
    return keys


def _same_person_duplicate(
    facts: SubjectFacts,
    cand_a: Dict[str, Any],
    verdict_a: Dict[str, Any],
    cand_b: Dict[str, Any],
    verdict_b: Dict[str, Any],
) -> bool:
    """True when two verified candidates are one person, two records.

    Sites split maiden/married-name records. Duplicates share
    an equivalent first name, surnames drawn only from the
    subject's known surname set, agreeing age/birth-year and
    city/state wherever both report them, at least one
    positive identity agreement, and no contradicted anchors.
    Anything else stays genuine ambiguity for the investigator.
    """
    if verdict_a.get("anchors_contradicted"):
        return False
    if verdict_b.get("anchors_contradicted"):
        return False
    surname_keys = _subject_surname_keys(facts)
    key_a = _candidate_surname_key(cand_a)
    key_b = _candidate_surname_key(cand_b)
    if not key_a or not key_b:
        return False
    if key_a not in surname_keys or key_b not in surname_keys:
        return False
    tokens_a = _name_tokens(cand_a.get("name"))
    tokens_b = _name_tokens(cand_b.get("name"))
    if not tokens_a or not tokens_b:
        return False
    if not _first_names_equivalent(tokens_a[0], tokens_b[0]):
        return False
    agreements = 0
    age_a, age_b = cand_a.get("age"), cand_b.get("age")
    if age_a is not None and age_b is not None:
        if abs(int(age_a) - int(age_b)) > 1:
            return False
        agreements += 1
    year_a = cand_a.get("birth_year")
    year_b = cand_b.get("birth_year")
    if year_a is not None and year_b is not None:
        if int(year_a) != int(year_b):
            return False
        agreements += 1
    cities_a = {_norm_place(c) for c in cand_a.get("cities") or [] if c}
    cities_b = {_norm_place(c) for c in cand_b.get("cities") or [] if c}
    if cities_a and cities_b:
        if not (cities_a & cities_b):
            return False
        agreements += 1
    states_a = {
        str(s).strip().upper() for s in cand_a.get("states") or [] if s
    }
    states_b = {
        str(s).strip().upper() for s in cand_b.get("states") or [] if s
    }
    if states_a and states_b and not (states_a & states_b):
        return False
    return agreements >= 1

def select_verified(
    facts: SubjectFacts, candidates: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    """Select the verified candidate, or none when ambiguous/absent.

    Args:
        facts: Known facts about the subject.
        candidates: Normalized candidate dicts (see
            :func:`verify_candidate`).

    Returns:
        Dict with ``chosen`` (the selected candidate dict or None),
        ``chosen_index`` (index into ``candidates`` or None),
        ``ambiguous`` (True when two verified candidates score
        within AMBIGUITY_MARGIN), ``verdicts`` (one verdict per
        candidate, input order), ``chosen_verdict``, and ``leads``
        (unverified name-agreeing candidates with their verdicts —
        investigator review material, never fanned out).
    """
    verdicts = [verify_candidate(facts, cand) for cand in candidates or []]
    verified = [
        (idx, verdict)
        for idx, verdict in enumerate(verdicts)
        if verdict["verified"]
    ]
    def _lead_entry(idx: int, verdict: Dict[str, Any]) -> Dict[str, Any]:
        cand = candidates[idx] or {}
        cities = [c for c in cand.get("cities") or [] if c]
        states = [s for s in cand.get("states") or [] if s]
        return {
            "index": idx,
            "name": str(cand.get("name") or ""),
            "age": cand.get("age"),
            "city": cities[0] if cities else None,
            "state": states[0] if states else None,
            "verdict": verdict,
        }

    leads = [
        _lead_entry(idx, verdict)
        for idx, verdict in enumerate(verdicts)
        if not verdict["verified"] and verdict["name_agreement"] != "none"
    ]
    result: Dict[str, Any] = {
        "chosen": None,
        "chosen_index": None,
        "ambiguous": False,
        "verdicts": verdicts,
        "chosen_verdict": None,
        "leads": leads,
    }
    if not verified:
        return result
    verified.sort(key=lambda pair: (-pair[1]["score"], pair[0]))
    top_idx, top_verdict = verified[0]
    if len(verified) > 1:
        runner_score = verified[1][1]["score"]
        if top_verdict["score"] - runner_score < AMBIGUITY_MARGIN:
            tied = [
                (idx, verdict) for idx, verdict in verified
                if top_verdict["score"] - verdict["score"]
                < AMBIGUITY_MARGIN
            ]
            duplicates = [
                (idx, verdict) for idx, verdict in tied[1:]
                if _same_person_duplicate(
                    facts, candidates[top_idx], top_verdict,
                    candidates[idx], verdict,
                )
            ]
            if len(duplicates) == len(tied) - 1:
                # One person, several surname-variant records:
                # choose the primary-surname record when present
                # (canonical), else the top score. Profile
                # re-verification remains the fan-out gate.
                primary_key = _surname_key(facts.last)
                chosen_idx, chosen_verdict = top_idx, top_verdict
                for idx, verdict in tied:
                    if _candidate_surname_key(candidates[idx]) == primary_key:
                        chosen_idx, chosen_verdict = idx, verdict
                        break
                merged_names = [
                    str((candidates[idx] or {}).get("name") or "")
                    for idx, _v in tied if idx != chosen_idx
                ]
                chosen_verdict = {
                    **chosen_verdict,
                    "reasons": [
                        *(chosen_verdict.get("reasons") or []),
                        "duplicate record(s) under known surname "
                        "variant(s) treated as the same person: "
                        + ", ".join(merged_names),
                    ],
                }
                verdicts[chosen_idx] = chosen_verdict
                result["duplicates_merged"] = [
                    idx for idx, _v in tied if idx != chosen_idx
                ]
                result["chosen"] = candidates[chosen_idx]
                result["chosen_index"] = chosen_idx
                result["chosen_verdict"] = chosen_verdict
                return result
            result["ambiguous"] = True
            for idx, verdict in tied:
                entry = _lead_entry(idx, verdict)
                entry["ambiguous_verified"] = True
                result["leads"].append(entry)
            return result
    result["chosen"] = candidates[top_idx]
    result["chosen_index"] = top_idx
    result["chosen_verdict"] = top_verdict
    return result


def verification_block(selection: Dict[str, Any]) -> Dict[str, Any]:
    """Result-level verification summary for scraper return dicts.

    Args:
        selection: Output of :func:`select_verified`.

    Returns:
        JSON-safe dict: ``verified``, ``ambiguous``,
        ``chosen_verdict`` (or None), ``candidate_verdicts``,
        ``leads`` (unverified name-agreeing candidates).
    """
    chosen_verdict = selection.get("chosen_verdict")
    return {
        "verified": bool(selection.get("chosen") is not None and chosen_verdict),
        "ambiguous": bool(selection.get("ambiguous")),
        "chosen_verdict": chosen_verdict,
        "candidate_verdicts": selection.get("verdicts") or [],
        "leads": selection.get("leads") or [],
    }


def verdict_summary(verdict: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compact verification summary for record Documents and logs."""
    verdict = verdict or {}
    return {
        "verified": bool(verdict.get("verified")),
        "score": verdict.get("score"),
        "name_agreement": verdict.get("name_agreement"),
        "name_basis": verdict.get("name_basis"),
        "matched_variant": verdict.get("matched_variant"),
        "searched_surname": verdict.get("searched_surname"),
        "tier": verdict.get("tier"),
        "strong_count": verdict.get("strong_count"),
        "weak_count": verdict.get("weak_count"),
        "corroborators": verdict.get("corroborators") or [],
        "anchors_matched": verdict.get("anchors_matched") or [],
        "anchors_contradicted": verdict.get("anchors_contradicted") or [],
        "anchors_unchecked": verdict.get("anchors_unchecked") or [],
        "rejects": verdict.get("rejects") or [],
        "contradictions": verdict.get("contradictions") or [],
        "reasons": verdict.get("reasons") or [],
    }
