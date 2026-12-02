"""Person-identity verification gate for people-search enrichers.

People-search sources (AnyWho, That's Them, IDCrawl, FamilyTreeNow,
Nuwber, TruePeopleSearch) return same-name candidates. Picking the
best-scoring card by name + city alone fans the WRONG person's data
into the investigation graph — namesakes in the same state are
common. This module is the deterministic gate every people-search
selection must pass before any person data is written:

* Name agreement is REQUIRED: normalized first+last equality
  (middle names/initials ignored), nickname/formal equivalence, or
  an alias match. A shared surname alone never counts.
* At least ONE corroborator beyond the name is REQUIRED: age or
  birth-year agreement, a known-city match, partial/full identifier
  corroboration, a known-relative overlap, or a street-address
  overlap. A state match alone is not corroboration.
* Hard rejects: no name agreement, or an age/birth-year conflict
  (people-search ages are usually within a year or two; a gap of
  4+ years means a different person).
* Ambiguity blocks selection: when two candidates verify within a
  small score margin, neither is chosen — the investigator decides.

Verification is rule-based; the 0..1 score only ranks verified
candidates. No LLM is involved.

Subject facts are a plain dict (see :class:`SubjectFacts`) so they
can cross the host-API boundary as JSON. Candidate dicts are
normalized by small per-scraper adapters into the fields documented
on :func:`verify_candidate`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import partial_identifiers as pi
from name_variants import NICKNAME_TO_FORMAL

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


@dataclass
class SubjectFacts:
    """Known facts about the person a search must verify against.

    Built from a plain dict (enricher payloads cross the host-API
    boundary as JSON). Every field is optional; missing facts simply
    cannot corroborate, which makes verification stricter, never
    looser.
    """

    first: str = ""
    last: str = ""
    aliases: List[str] = field(default_factory=list)
    birth_year: Optional[int] = None
    age: Optional[int] = None
    cities: List[str] = field(default_factory=list)
    states: List[str] = field(default_factory=list)
    streets: List[str] = field(default_factory=list)
    phones: List[str] = field(default_factory=list)
    emails: List[str] = field(default_factory=list)
    partial_phones: List[Dict[str, Any]] = field(default_factory=list)
    partial_emails: List[Dict[str, Any]] = field(default_factory=list)
    relative_names: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SubjectFacts":
        """Build facts from a dict, tolerating legacy key spellings.

        Accepts the canonical field names plus the ``known_*``
        identifier keys enrichers already send, ``city``/``state``
        singulars, and a ``full_name`` when first/last are absent.
        Unknown keys are ignored; malformed values degrade to empty.
        """
        data = data or {}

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
            return out

        def _int_or_none(value: Any) -> Optional[int]:
            try:
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        first = str(data.get("first") or "").strip()
        last = str(data.get("last") or "").strip()
        if not (first and last):
            full = str(data.get("full_name") or "").strip()
            tokens = _name_tokens(full)
            if tokens:
                first = first or tokens[0].title()
                last = last or (tokens[-1].title() if len(tokens) > 1 else "")
        birth_year = _int_or_none(data.get("birth_year"))
        if birth_year is None:
            birth_year = _year_of(data.get("birth_date"))
        return cls(
            first=first,
            last=last,
            aliases=_str_list("aliases"),
            birth_year=birth_year,
            age=_int_or_none(data.get("age")),
            cities=_str_list("cities", "city"),
            states=_str_list("states", "state"),
            streets=_str_list("streets", "street"),
            phones=_str_list("phones", "known_phones"),
            emails=_str_list("emails", "known_emails"),
            partial_phones=_dict_list(
                "partial_phones", "known_partial_phones"
            ),
            partial_emails=_dict_list(
                "partial_emails", "known_partial_emails"
            ),
            relative_names=_str_list("relative_names", "relatives"),
        )

    def subject_names(self) -> List[str]:
        """All name forms the subject is known by (primary + aliases)."""
        names = []
        primary = f"{self.first} {self.last}".strip()
        if primary:
            names.append(primary)
        names.extend(a for a in self.aliases if a.strip())
        return names

    def effective_age(self) -> Optional[int]:
        """Age from the age field, else derived from birth_year."""
        if self.age is not None:
            return self.age
        if self.birth_year is not None:
            return datetime.now(timezone.utc).year - self.birth_year
        return None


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


_AGREEMENT_RANK = {"none": 0, "nickname": 1, "first_last": 2, "exact": 3}


def _pair_agreement(subject_name: str, candidate_name: str) -> str:
    """Name agreement between one subject name and one candidate name."""
    s_tokens = _name_tokens(subject_name)
    c_tokens = _name_tokens(candidate_name)
    if not s_tokens or not c_tokens:
        return "none"
    if s_tokens == c_tokens:
        return "exact"
    s_first, s_surnames = _first_and_surnames(s_tokens)
    c_first, c_surnames = _first_and_surnames(c_tokens)
    if not _surname_agrees(s_surnames, c_surnames):
        return "none"
    if s_first == c_first:
        return "first_last"
    if _first_names_equivalent(s_first, c_first):
        return "nickname"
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


def name_match(
    candidate_name: Any, parts: Dict[str, Any]
) -> Dict[str, Any]:
    """Token-based name agreement + score for one candidate name.

    Args:
        candidate_name: Candidate display name.
        parts: Output of :func:`normalize_name_parts`.

    Returns:
        Dict with ``agrees`` (first + surname token agreement),
        ``middle_match`` (a subject middle token matches a
        candidate middle token or its initial), and ``score``
        (0..0.75 name-only component: surname 0.35, first 0.25,
        middle 0.15).
    """
    c_tokens = _name_tokens(candidate_name)
    if not c_tokens or not parts.get("first") or not parts.get("last"):
        return {"agrees": False, "middle_match": False, "score": 0.0}
    c_first, c_surnames = _first_and_surnames(c_tokens)
    surname_ok = _surname_agrees(c_surnames, _name_tokens(parts["last"]))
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
        "score": round(score, 3),
    }


def name_agreement(
    subject_names: Sequence[str], candidate_names: Sequence[str]
) -> str:
    """Best name agreement across subject/candidate name forms.

    Args:
        subject_names: Subject primary name plus known aliases.
        candidate_names: Candidate name plus candidate aliases.

    Returns:
        One of "exact", "first_last", "nickname", "none" (best wins).
    """
    best = "none"
    for subject_name in subject_names or []:
        for candidate_name in candidate_names or []:
            agreement = _pair_agreement(subject_name, candidate_name)
            if _AGREEMENT_RANK[agreement] > _AGREEMENT_RANK[best]:
                best = agreement
                if best == "exact":
                    return best
    return best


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


def verify_candidate(
    facts: SubjectFacts, candidate: Dict[str, Any]
) -> Dict[str, Any]:
    """Verify one candidate against subject facts.

    Args:
        facts: Known facts about the subject.
        candidate: Normalized candidate dict with keys ``name``,
            ``aliases``, ``age``, ``birth_year``, ``cities``,
            ``states``, ``streets``, ``phones`` (full values),
            ``emails`` (full values), ``partial_phones``,
            ``partial_emails``, ``relatives`` (names). Missing keys
            are treated as unknown, never as agreement.

    Returns:
        Verdict dict: ``verified`` (bool), ``score`` (0..1 ranking
        score), ``name_agreement`` ("exact"|"first_last"|"nickname"|
        "none"), ``corroborators`` (labels), ``rejects`` (hard-reject
        labels), ``reasons`` (human-readable audit lines).
    """
    reasons: List[str] = []
    rejects: List[str] = []
    corroborators: List[str] = []
    score = 0.0

    candidate_names = [str(candidate.get("name") or "")] + [
        str(a) for a in candidate.get("aliases") or []
    ]
    agreement = name_agreement(facts.subject_names(), candidate_names)
    if agreement == "exact":
        score += 0.45
        reasons.append("name matches exactly")
    elif agreement == "first_last":
        score += 0.42
        reasons.append("first and last name match")
    elif agreement == "nickname":
        score += 0.40
        reasons.append("first name is a nickname/formal equivalent")
    else:
        rejects.append("name_mismatch")
        reasons.append(
            f"candidate name {candidate.get('name')!r} does not agree "
            f"with subject {facts.first} {facts.last}"
        )

    # Age / birth-year: agreement corroborates, conflict hard-rejects.
    cand_birth_year = candidate.get("birth_year")
    try:
        cand_birth_year = int(cand_birth_year) if cand_birth_year is not None else None
    except (TypeError, ValueError):
        cand_birth_year = None
    if facts.birth_year is not None and cand_birth_year is not None:
        diff = abs(facts.birth_year - cand_birth_year)
        if diff == 0:
            corroborators.append("birth_year")
            score += 0.25
            reasons.append(f"birth year {cand_birth_year} matches")
        elif diff > 2:
            rejects.append("birth_year_conflict")
            reasons.append(
                f"birth year {cand_birth_year} conflicts with known "
                f"{facts.birth_year}"
            )
        else:
            reasons.append(
                f"birth year {cand_birth_year} within {diff} of known "
                f"{facts.birth_year} (not corroboration)"
            )
    else:
        subject_age = facts.effective_age()
        cand_age = _candidate_age(candidate)
        if subject_age is not None and cand_age is not None:
            diff = abs(subject_age - cand_age)
            if diff <= 2:
                corroborators.append("age")
                score += 0.25
                reasons.append(f"age {cand_age} agrees with known {subject_age}")
            elif diff > 3:
                rejects.append("age_conflict")
                reasons.append(
                    f"age {cand_age} conflicts with known {subject_age}"
                )
            else:
                reasons.append(
                    f"age {cand_age} is 3 years from known {subject_age} "
                    "(not corroboration)"
                )

    # City (state alone never corroborates).
    subject_cities = {_norm_place(c) for c in facts.cities if _norm_place(c)}
    subject_states = {_norm_place(s) for s in facts.states if _norm_place(s)}
    cand_cities = {_norm_place(c) for c in candidate.get("cities") or [] if _norm_place(c)}
    cand_states = {_norm_place(s) for s in candidate.get("states") or [] if _norm_place(s)}
    city_match = bool(subject_cities & cand_cities)
    if city_match:
        if subject_states & cand_states:
            corroborators.append("city_state")
            score += 0.20
            reasons.append("known city and state match")
        else:
            corroborators.append("city")
            score += 0.15
            reasons.append("known city matches")

    # Full identifier equality.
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
    if subject_phones & cand_phones or subject_emails & cand_emails:
        corroborators.append("identifier")
        score += 0.25
        reasons.append("a full phone/email matches a known value")

    # Partial identifier corroboration.
    corr = partial_corroboration(
        candidate.get("partial_phones") or [],
        candidate.get("partial_emails") or [],
        facts,
    )
    if corr["tier"] in ("weak", "strong"):
        corroborators.append("partial_identifiers")
        score += 0.20 if corr["tier"] == "strong" else 0.10
        reasons.extend(corr["evidence"][:3])

    # Relative-name overlap.
    relative_hit = False
    for rel_name in candidate.get("relatives") or []:
        if name_agreement(facts.relative_names, [str(rel_name)]) != "none":
            relative_hit = True
            reasons.append(f"relative {rel_name!r} matches a known relative")
            break
    if relative_hit:
        corroborators.append("relative_overlap")
        score += 0.15

    # Street-address overlap.
    if _streets_overlap(
        [str(s) for s in candidate.get("streets") or []],
        facts.streets,
        city_match,
    ):
        corroborators.append("street_overlap")
        score += 0.15
        reasons.append("street address overlaps a known address")

    verified = agreement != "none" and not rejects and bool(corroborators)
    if agreement != "none" and not corroborators and not rejects:
        reasons.append("name agrees but no corroborating fact — not verified")
    return {
        "verified": verified,
        "score": round(max(0.0, min(1.0, score)), 3),
        "name_agreement": agreement,
        "corroborators": corroborators,
        "rejects": rejects,
        "reasons": reasons,
    }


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
        candidate, input order), and ``chosen_verdict``.
    """
    verdicts = [verify_candidate(facts, cand) for cand in candidates or []]
    verified = [
        (idx, verdict)
        for idx, verdict in enumerate(verdicts)
        if verdict["verified"]
    ]
    result: Dict[str, Any] = {
        "chosen": None,
        "chosen_index": None,
        "ambiguous": False,
        "verdicts": verdicts,
        "chosen_verdict": None,
    }
    if not verified:
        return result
    verified.sort(key=lambda pair: (-pair[1]["score"], pair[0]))
    top_idx, top_verdict = verified[0]
    if len(verified) > 1:
        runner_score = verified[1][1]["score"]
        if top_verdict["score"] - runner_score < AMBIGUITY_MARGIN:
            result["ambiguous"] = True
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
        ``chosen_verdict`` (or None), ``candidate_verdicts``.
    """
    chosen_verdict = selection.get("chosen_verdict")
    return {
        "verified": bool(selection.get("chosen") is not None and chosen_verdict),
        "ambiguous": bool(selection.get("ambiguous")),
        "chosen_verdict": chosen_verdict,
        "candidate_verdicts": selection.get("verdicts") or [],
    }


def verdict_summary(verdict: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compact verification summary for record Documents and logs."""
    verdict = verdict or {}
    return {
        "verified": bool(verdict.get("verified")),
        "score": verdict.get("score"),
        "name_agreement": verdict.get("name_agreement"),
        "corroborators": verdict.get("corroborators") or [],
        "rejects": verdict.get("rejects") or [],
        "reasons": verdict.get("reasons") or [],
    }
