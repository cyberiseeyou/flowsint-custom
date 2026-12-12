"""Shared person-name parsing and repair for Flowsint.

One implementation, kept in sync across the host scrapers
(``scrapers/name_normalization.py``), the enricher package
(re-exported from ``enrichers/osint_common.py``), and core
(``flowsint_core/core/services/name_normalization.py``). When
changing parsing rules, change every copy.

The defect this fixes (Mat, 2026-12-07): several tools return a
person's middle initial glued to the surname — ``last_name``
``"L Johnson"`` for Farrah L Johnson, ``"M Dunkley"`` for Denise
M Dunkley — because name strings were split as first token vs
"the rest". A surname field that starts with single-letter
tokens is really ``middle_initial(s) + surname``; searches built
from the raw field miss every record filed under the real
surname, duplicate guards keyed on the label miss, and surname
comparisons fail.

Parsing rules (documented, test-pinned):

- A surname field splits ONLY leading single-letter tokens
  (``"L Johnson"`` -> middle ``L``, surname ``Johnson``;
  ``"J. R. Smith"`` -> middles ``J R``, surname ``Smith``).
  Multiword surnames never split: ``"Van Der Berg"``,
  ``"De La Cruz"``, ``"St John"`` stay whole because their
  leading tokens are longer than one letter. A lone
  single-letter surname (``"O"``) stays a surname — splitting
  needs a remainder.
- Generational suffixes (Jr, Sr, II, III, IV, V) are preserved
  as a separate ``suffix``, never treated as the surname and
  never dropped: ``"James A Labaume Jr"`` parses to first
  James, middle A, surname Labaume, suffix Jr. Suffix tokens
  keep their identity in comparisons (Jr. is never silently
  the senior).
- Comma form ``"LAST, FIRST M."`` (court/marriage records)
  parses to first/middle/surname with the surname side itself
  repaired (``"L JOHNSON, FARRAH"`` -> surname Johnson).
- ``normalize_person_name_fields`` repairs a property dict in
  place-copy form: defective ``last_name`` splits into
  ``middle_initial``/``middle_name`` + surname, a defective
  ``full_name`` is rebuilt, and the original defective string
  is preserved as an alias with a ``name_repair`` provenance
  note so no reported form is lost. Repair is idempotent.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

#: Generational suffixes, canonical display form by lowercase token.
_SUFFIXES: Dict[str, str] = {
    "jr": "Jr", "jr.": "Jr", "junior": "Jr",
    "sr": "Sr", "sr.": "Sr", "senior": "Sr",
    "ii": "II", "iii": "III", "iv": "IV", "v": "V",
}

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def _tokens(text: Any) -> List[str]:
    """Name tokens from free text (letters, internal ' and -)."""
    return _TOKEN_RE.findall(str(text or ""))


def _is_initial(token: str) -> bool:
    """True for a single-letter token (an initial)."""
    return len(token) == 1 and token.isalpha()


def _display_token(token: str) -> str:
    """Display form: initials uppercase, words title-cased."""
    if _is_initial(token):
        return token.upper()
    if not token:
        return token
    return "-".join(
        part[:1].upper() + part[1:].lower() if part else part
        for part in token.split("-")
    )


def _display(tokens: List[str]) -> str:
    """Join tokens in display form."""
    return " ".join(_display_token(t) for t in tokens)


def split_surname_field(
    last_name: Any,
) -> Tuple[List[str], str, str]:
    """Split a surname field into (middle initials, surname, suffix).

    Only leading single-letter tokens split off, and only when a
    surname remainder exists. Multiword surnames (``"Van Der
    Berg"``) and hyphenated surnames stay whole. A trailing
    generational suffix is separated, not dropped.

    Args:
        last_name: Raw surname field, e.g. ``"L Johnson"``,
            ``"M. Dunkley"``, ``"Van Der Berg"``, ``"Smith Jr"``.

    Returns:
        ``(middles, surname, suffix)`` — middles as display
        initials (``["L"]``), surname in display form, suffix
        canonical (``"Jr"``) or ``""``.
    """
    tokens = _tokens(last_name)
    if not tokens:
        return [], "", ""
    suffix = ""
    # Pop every trailing suffix token (duplicated suffixes
    # like "Conder Jr Jr" collapse to one), and treat a
    # surname field that is ONLY suffix tokens as suffix
    # with no surname — never a surname named "Jr".
    while tokens and tokens[-1].lower() in _SUFFIXES:
        suffix = _SUFFIXES[tokens[-1].lower()]
        tokens = tokens[:-1]
    if not tokens:
        return [], "", suffix
    middles: List[str] = []
    # Split leading initials only while a remainder survives:
    # "L Johnson" -> [L] + Johnson; "J R Smith" -> [J, R] + Smith;
    # "O" alone stays the surname.
    while len(tokens) >= 2 and _is_initial(tokens[0]):
        middles.append(tokens[0].upper())
        tokens = tokens[1:]
    return middles, _display(tokens), suffix


def parse_person_name(
    full_name: Any = None,
    first_name: Any = None,
    last_name: Any = None,
    middle_name: Any = None,
) -> Dict[str, str]:
    """Parse person name fields into canonical parts.

    Accepts any combination of a full name and structured
    fields; structured fields win where present, the full name
    fills gaps. Repairs the initial+surname defect in
    ``last_name`` and in comma-form surnames. A multi-token
    ``first_name`` (``"Farrah L"``) contributes its extra
    tokens as middles when a surname is known.

    Args:
        full_name: ``"First M Last"`` or ``"LAST, FIRST M."``.
        first_name: Given-name field (may carry a glued middle).
        last_name: Surname field (may carry a glued initial).
        middle_name: Middle name/initial field, when known.

    Returns:
        Dict with ``first_name``, ``middle_name`` (display,
        may be initials), ``middle_initial``, ``last_name``,
        ``suffix``, and rebuilt ``full_name``. Empty strings
        for unknown parts; ``full_name`` is ``""`` only when
        no first name is known.
    """
    first_tokens = _tokens(first_name)
    middle_tokens = _tokens(middle_name)
    surname_middles, surname, suffix = split_surname_field(last_name)
    first = first_tokens[0] if first_tokens else ""
    middles: List[str] = list(middle_tokens)
    # Extra first-name tokens are middles when a surname exists
    # ("Farrah L" + "Johnson"); without a surname they stay
    # part of the given name rather than inventing structure.
    if surname and len(first_tokens) > 1:
        middles = first_tokens[1:] + middles

    full_text = str(full_name or "").strip()
    if full_text:
        if "," in full_text:
            last_part, _, rest = full_text.partition(",")
            rest_tokens = _tokens(rest)
            last_tokens = _tokens(last_part)
            # Court-caption form "First M, Jr. Last": the part
            # before the comma starts with a given name and
            # carries initial(s), and exactly one surname
            # token follows the comma. A comma head STARTING
            # with an initial ("L JOHNSON, FARRAH") is the
            # inverted glued-initial surname form instead.
            rest_surname_tokens = [
                t for t in rest_tokens if t.lower() not in _SUFFIXES
            ]
            caption_form = (
                len(last_tokens) >= 2
                and not _is_initial(last_tokens[0])
                and any(_is_initial(t) for t in last_tokens[1:])
                and len(rest_surname_tokens) == 1
            )
            if caption_form:
                surname_tokens = [
                    t for t in rest_tokens
                    if t.lower() not in _SUFFIXES
                ]
                for t in rest_tokens:
                    if t.lower() in _SUFFIXES and not suffix:
                        suffix = _SUFFIXES[t.lower()]
                if not first and last_tokens:
                    first = last_tokens[0]
                    if not middles:
                        middles = last_tokens[1:]
                if not surname and surname_tokens:
                    surname = _display([surname_tokens[-1]])
                    if not middles and len(surname_tokens) > 1:
                        middles = surname_tokens[:-1]
            else:
                comma_middles, comma_surname, comma_suffix = (
                    split_surname_field(last_part)
                )
                # Suffix tokens in the rest ("Conder, Malcolm
                # L, Jr") are suffixes, never middles.
                clean_rest = []
                for t in rest_tokens:
                    if t.lower() in _SUFFIXES:
                        if not suffix:
                            suffix = _SUFFIXES[t.lower()]
                        continue
                    clean_rest.append(t)
                if not first and clean_rest:
                    first = clean_rest[0]
                    if not middles:
                        middles = clean_rest[1:] + comma_middles
                if not surname:
                    surname = comma_surname
                    if not middles:
                        middles = comma_middles
                if not suffix:
                    suffix = comma_suffix
        else:
            tokens = _tokens(full_text)
            # Pop every trailing suffix token: duplicated
            # suffixes ("... Conder Jr Jr") collapse to one.
            while (
                tokens
                and tokens[-1].lower() in _SUFFIXES
                and len(tokens) >= 3
            ):
                if not suffix:
                    suffix = _SUFFIXES[tokens[-1].lower()]
                tokens = tokens[:-1]
            if not first and tokens:
                first = tokens[0]
            if not surname and len(tokens) >= 2:
                surname = _display([tokens[-1]])
                if not middles:
                    middles = tokens[1:-1]
            elif surname and not middles and len(tokens) >= 3:
                # Full name carries middles the fields lack; take
                # them only when the full name ends with the
                # known surname. Multiword surnames ("Van Der
                # Berg") consume all their tokens — the surname
                # tokens are never middles.
                surname_tokens = surname.lower().split()
                token_lowers = [t.lower() for t in tokens]
                if (
                    surname_tokens
                    and len(tokens) > len(surname_tokens)
                    and token_lowers[-len(surname_tokens):]
                    == surname_tokens
                ):
                    middles = tokens[1:len(tokens) - len(surname_tokens)]

    # A suffix token is never a middle name, wherever it
    # arrived from (glued fields, caption rests).
    clean_middles: List[str] = []
    for token in middles:
        if token.lower() in _SUFFIXES:
            if not suffix:
                suffix = _SUFFIXES[token.lower()]
            continue
        clean_middles.append(token)
    middles = clean_middles

    # A surname glued into the middle field ("L Conder" with
    # surname Conder, from the suffix-as-surname defect) is
    # not a middle name: trim the surname token tail.
    if surname and middles:
        surname_lowers = [t.lower() for t in surname.split()]
        middle_lowers = [t.lower() for t in middles]
        if (
            len(middle_lowers) > len(surname_lowers)
            and middle_lowers[-len(surname_lowers):] == surname_lowers
        ):
            middles = middles[:len(middles) - len(surname_lowers)]

    for initial in surname_middles:
        if initial not in [m.upper() for m in middles if _is_initial(m)]:
            middles.append(initial)

    middle_display = _display(middles)
    middle_initial = middles[0].upper()[:1] if middles else ""
    first_display = _display_token(first) if first else ""
    # No first name -> no full name: "L Johnson" alone is a
    # surname field, not a person name to display or store.
    full_display = (
        " ".join(
            p for p in (first_display, middle_display, surname, suffix) if p
        )
        if first_display
        else ""
    )
    return {
        "first_name": first_display,
        "middle_name": middle_display,
        "middle_initial": middle_initial,
        "last_name": surname,
        "suffix": suffix,
        "full_name": full_display,
    }


def surname_of(name: Any) -> str:
    """Surname (display form) from a full name or surname field."""
    parsed = parse_person_name(full_name=name)
    if parsed["last_name"]:
        return parsed["last_name"]
    _middles, surname, _suffix = split_surname_field(name)
    return surname


def _as_alias_list(value: Any) -> List[str]:
    """Coerce an aliases prop (list or JSON string) to strings."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            import json

            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [str(v) for v in parsed if str(v).strip()]
        except (ValueError, TypeError):
            pass
    return [value] if isinstance(value, str) and value.strip() else []


def normalize_person_name_fields(
    props: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Repair defective name fields on a person property dict.

    Fixes ``last_name`` carrying a glued middle initial,
    derives ``middle_initial``/``middle_name``, rebuilds a
    defective ``full_name``, and preserves every original
    defective string in ``aliases`` with a ``name_repair``
    provenance note. Non-defective dicts return unchanged
    (idempotent). Only name fields are touched.

    Args:
        props: Person node properties (not mutated).

    Returns:
        ``(repaired_props, repairs)`` where repairs describes
        each change in investigator-readable form.
    """
    repaired = dict(props or {})
    repairs: List[str] = []
    raw_last = str(repaired.get("last_name") or "").strip()
    raw_full = str(repaired.get("full_name") or "").strip()
    raw_first = str(repaired.get("first_name") or "").strip()
    raw_middle = str(repaired.get("middle_name") or "").strip()
    if not (raw_last or raw_full or raw_first):
        return repaired, repairs

    parsed = parse_person_name(
        full_name=raw_full or None,
        first_name=raw_first or None,
        last_name=raw_last or None,
        middle_name=raw_middle or None,
    )
    surname_middles, _surname, _suffix = split_surname_field(raw_last)
    # Defective surname field: glued initials, or a bare
    # generational suffix standing as the surname ("Jr").
    defective_last = bool(surname_middles) or (
        bool(raw_last) and not _surname and bool(_suffix)
    )
    defective_full = False
    if raw_full and parsed["full_name"]:
        # A full name is defective when its own surname side
        # carries the glued initial ("Farrah L Johnson" is a
        # correct full name; the defect is only in fields).
        # Rebuild only when field repair changes the rebuilt
        # form's surname token sequence vs the raw full name's.
        raw_tokens = [t.lower() for t in _tokens(raw_full)]
        new_tokens = [t.lower() for t in _tokens(parsed["full_name"])]
        defective_full = raw_tokens != new_tokens

    if not defective_last and not defective_full:
        # Still backfill a missing middle_initial when the
        # middle name is known — derivation, not a repair.
        if parsed["middle_initial"] and not repaired.get("middle_initial"):
            repaired["middle_initial"] = parsed["middle_initial"]
        return repaired, repairs

    aliases = _as_alias_list(repaired.get("aliases"))
    originals: List[str] = []
    if defective_last and raw_last:
        originals.append(
            " ".join(p for p in (raw_first, raw_last) if p) or raw_last
        )
        repairs.append(
            f"last_name {raw_last!r} split into middle_initial "
            f"{parsed['middle_initial']!r} + surname "
            f"{parsed['last_name']!r}"
        )
    if raw_full and raw_full != parsed["full_name"]:
        originals.append(raw_full)
        repairs.append(
            f"full_name {raw_full!r} rebuilt as "
            f"{parsed['full_name']!r}"
        )
    for original in originals:
        # Preserve the defective reported form as an alias,
        # unless it is identical to the repaired full name
        # (the defect was field-only; nothing was renamed).
        if (
            original
            and original != parsed["full_name"]
            and original not in aliases
        ):
            aliases.append(original)
    if aliases:
        repaired["aliases"] = aliases
    if parsed["first_name"]:
        repaired["first_name"] = parsed["first_name"]
    if parsed["last_name"]:
        repaired["last_name"] = parsed["last_name"]
    if parsed["middle_name"]:
        repaired["middle_name"] = parsed["middle_name"]
    if parsed["middle_initial"]:
        repaired["middle_initial"] = parsed["middle_initial"]
    if parsed["suffix"]:
        repaired["name_suffix"] = parsed["suffix"]
    if parsed["full_name"]:
        repaired["full_name"] = parsed["full_name"]
    note = "; ".join(repairs)
    prior_note = str(repaired.get("name_repair") or "").strip()
    repaired["name_repair"] = (
        f"{prior_note}; {note}" if prior_note else note
    )
    return repaired, repairs


def repair_node_name_props(
    props: Dict[str, Any],
) -> Tuple[Dict[str, Any], bool]:
    """Backfill repair for one stored person node's properties.

    Thin wrapper over :func:`normalize_person_name_fields`
    for sketch-wide backfill commands.

    Args:
        props: Stored node properties.

    Returns:
        ``(repaired_props, changed)``.
    """
    repaired, repairs = normalize_person_name_fields(props)
    return repaired, bool(repairs)
