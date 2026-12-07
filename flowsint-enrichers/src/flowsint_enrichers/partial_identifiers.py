"""Partial (masked) identifier parsing, matching, and completion.

People-search sources mask identifiers server-side: That's Them
shows phone area+exchange prefixes ("812-297-") and first-letter
emails ("m@yahoo.com"); AnyWho shows "(812) 297-" prefixes with a
carrier. A masked value is still evidence. It can partially verify
a candidate (every visible digit/letter consistent with a known
full value) and it can be completed later, when a full value from
another source matches every visible position. Partials from
different sources can also accumulate: two masks of the same number
that agree on overlapping positions merge into a stronger partial.

This module is the single implementation of that logic, shared by
the host-side scrapers / entity resolution and the container-side
enrichers (setup.sh installs the same file into both runtimes; a
test asserts the copies match).

Nothing here fabricates digits: a partial only ever *checks*
consistency against a full value obtained elsewhere, and a
completion records which full value satisfied which mask.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_MASK_CHARS = set("•·*xX#_")
_PHONE_SYMBOL_RE = re.compile(r"[0-9•·*xX#]")
_EMAIL_RE = re.compile(r"^([^@\s]+)@([\w.-]+\.[A-Za-z]{2,})$")

# A phone partial needs at least 4 visible digits to mean anything
# (a last-4 alone is a 1-in-10000 coincidence); 7+ visible digits
# (e.g. area code + last 4) is strong corroboration with a name.
PHONE_MIN_VISIBLE = 4
PHONE_STRONG_VISIBLE = 7
# An email partial needs a domain plus at least one visible local
# character; 3+ visible local characters is strong.
EMAIL_STRONG_VISIBLE = 3


def normalize_phone_digits(raw: Any) -> str:
    """Return the 10-digit NANP form of a full phone value, or "".

    Args:
        raw: A phone value in any common formatting.

    Returns:
        Ten digits (area+exchange+last4), or "" when the value does
        not carry exactly a full NANP number.
    """
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def parse_partial_phone(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse a masked or prefix phone value into a 10-position pattern.

    Handles the shapes the people-search sources emit: "812-297-",
    "(812) 297-", "812-•••-1234", "***-***-1234", "812-297-••••",
    and full numbers (returned with ``complete=True``).

    Args:
        raw: The raw masked/prefix/full phone string.

    Returns:
        Dict with ``raw``, ``pattern`` (10 chars, "?" = unknown),
        ``area``, ``exchange``, ``last4`` (visible parts only, ""
        when masked), ``visible_digits``, and ``complete``; or None
        when the value carries no usable digit positions.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    symbols = _PHONE_SYMBOL_RE.findall(text)
    if not symbols:
        return None
    # A leading country-code 1 shows up as an 11th symbol.
    if len(symbols) == 11 and symbols[0] == "1":
        symbols = symbols[1:]
    if len(symbols) > 10:
        return None
    # Prefix forms ("812-297-") carry only the leading positions;
    # the rest are unknown. Suffix-only forms carry explicit mask
    # symbols, so a short symbol list always aligns to the front.
    pattern_chars = [
        s if s.isdigit() else "?" for s in symbols
    ] + ["?"] * (10 - len(symbols))
    pattern = "".join(pattern_chars)
    visible = sum(1 for c in pattern if c != "?")
    if visible == 0:
        return None
    return {
        "raw": text,
        "pattern": pattern,
        "area": pattern[0:3] if "?" not in pattern[0:3] else "",
        "exchange": pattern[3:6] if "?" not in pattern[3:6] else "",
        "last4": pattern[6:10] if "?" not in pattern[6:10] else "",
        "visible_digits": visible,
        "complete": visible == 10,
    }


def parse_partial_email(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse a masked email value into visible prefix/suffix + domain.

    Handles "m@yahoo.com", "ma***@gmail.com", "m***n@yahoo.com",
    "***@gmail.com", and full addresses (``complete=True``).

    Args:
        raw: The raw masked or full email string.

    Returns:
        Dict with ``raw``, ``local_prefix``, ``local_suffix``,
        ``domain``, ``visible_local``, and ``complete``; or None
        when the value is not email-shaped.
    """
    text = str(raw or "").strip().lower()
    m = _EMAIL_RE.match(text)
    if not m:
        return None
    local, domain = m.group(1), m.group(2)
    # Split the local part into visible runs around mask runs. "x"
    # is a legitimate local character (max@example.com), so it is
    # never treated as a mask character here.
    masked = any(c in "•·*#_" for c in local)
    if masked:
        runs = [r for r in re.split(r"[•·*#_]+", local) if r]
    elif local:
        runs = [local]
    else:
        runs = []
    # A 1-2 letter local part with no mask characters is the
    # first-letter masked form ("m@yahoo.com"), not a full address.
    first_letter_form = not masked and len(local) <= 2 and local.isalpha()
    prefix = runs[0] if runs else ""
    suffix = runs[-1] if len(runs) > 1 else ""
    visible_local = sum(len(r) for r in runs)
    return {
        "raw": text,
        "local_prefix": prefix,
        "local_suffix": suffix,
        "domain": domain,
        "visible_local": visible_local,
        "complete": not masked and not first_letter_form
        and visible_local == len(local),
    }


def phone_partial_check(
    partial: Dict[str, Any], full_digits: str
) -> Dict[str, Any]:
    """Check one phone partial against one full 10-digit number.

    Args:
        partial: A dict from :func:`parse_partial_phone`.
        full_digits: A normalized 10-digit number.

    Returns:
        Dict with ``verdict`` ("consistent", "inconsistent", or
        "insufficient"), ``visible_digits``, and ``strength``
        ("strong", "weak", or "none").
    """
    visible = int(partial.get("visible_digits") or 0)
    if len(full_digits) != 10 or visible < PHONE_MIN_VISIBLE:
        return {"verdict": "insufficient", "visible_digits": visible,
                "strength": "none"}
    pattern = str(partial.get("pattern") or "")
    consistent = all(
        p == "?" or p == d for p, d in zip(pattern, full_digits)
    )
    if not consistent:
        return {"verdict": "inconsistent", "visible_digits": visible,
                "strength": "none"}
    strength = "strong" if visible >= PHONE_STRONG_VISIBLE else "weak"
    return {"verdict": "consistent", "visible_digits": visible,
            "strength": strength}


def email_partial_check(
    partial: Dict[str, Any], full_email: str
) -> Dict[str, Any]:
    """Check one email partial against one full address.

    Args:
        partial: A dict from :func:`parse_partial_email`.
        full_email: A full email address.

    Returns:
        Dict with ``verdict`` ("consistent", "inconsistent", or
        "insufficient"), ``visible_local``, and ``strength``.
    """
    visible = int(partial.get("visible_local") or 0)
    m = _EMAIL_RE.match(str(full_email or "").strip().lower())
    if not m or visible < 1:
        return {"verdict": "insufficient", "visible_local": visible,
                "strength": "none"}
    local, domain = m.group(1), m.group(2)
    if domain != partial.get("domain"):
        return {"verdict": "inconsistent", "visible_local": visible,
                "strength": "none"}
    prefix = str(partial.get("local_prefix") or "")
    suffix = str(partial.get("local_suffix") or "")
    if prefix and not local.startswith(prefix):
        return {"verdict": "inconsistent", "visible_local": visible,
                "strength": "none"}
    if suffix and not local.endswith(suffix):
        return {"verdict": "inconsistent", "visible_local": visible,
                "strength": "none"}
    strength = "strong" if visible >= EMAIL_STRONG_VISIBLE else "weak"
    return {"verdict": "consistent", "visible_local": visible,
            "strength": strength}


def _merge_phone_patterns(p1: str, p2: str) -> Optional[str]:
    """Merge two 10-char patterns; None when visible digits conflict."""
    merged = []
    for a, b in zip(p1, p2):
        if a != "?" and b != "?" and a != b:
            return None
        merged.append(a if a != "?" else b)
    return "".join(merged)


def phone_partials_check(
    p1: Dict[str, Any], p2: Dict[str, Any]
) -> Dict[str, Any]:
    """Check two phone partials against each other.

    Two masks of the same number agree on every position both
    reveal; the merged pattern shows how much they jointly prove.

    Args:
        p1: First partial from :func:`parse_partial_phone`.
        p2: Second partial from :func:`parse_partial_phone`.

    Returns:
        Dict with ``verdict`` ("consistent", "inconsistent", or
        "insufficient"), ``merged_pattern``, ``visible_digits``
        (joint), and ``strength``.
    """
    pat1 = str(p1.get("pattern") or "")
    pat2 = str(p2.get("pattern") or "")
    if len(pat1) != 10 or len(pat2) != 10:
        return {"verdict": "insufficient", "merged_pattern": "",
                "visible_digits": 0, "strength": "none"}
    overlap = sum(
        1 for a, b in zip(pat1, pat2) if a != "?" and b != "?"
    )
    merged = _merge_phone_patterns(pat1, pat2)
    if merged is None:
        return {"verdict": "inconsistent", "merged_pattern": "",
                "visible_digits": 0, "strength": "none"}
    if overlap == 0:
        return {"verdict": "insufficient", "merged_pattern": merged,
                "visible_digits": sum(1 for c in merged if c != "?"),
                "strength": "none"}
    visible = sum(1 for c in merged if c != "?")
    strength = "strong" if visible >= PHONE_STRONG_VISIBLE else "weak"
    return {"verdict": "consistent", "merged_pattern": merged,
            "visible_digits": visible, "strength": strength}


def corroborate(
    partial_phones: List[Dict[str, Any]],
    partial_emails: List[Dict[str, Any]],
    full_phones: List[str],
    full_emails: List[str],
) -> Dict[str, Any]:
    """Score how a set of partials corroborates a set of full values.

    This is the "partially verify" operation: a candidate whose
    masked phone/email is consistent with identifiers already known
    for the subject earns corroboration; a partial that conflicts
    with every known full in the same numbering area is recorded as
    a (soft) conflict — people hold multiple lines, so a conflict
    is evidence to weigh, never a hard rejection.

    Args:
        partial_phones: Parsed phone partials (candidate side).
        partial_emails: Parsed email partials (candidate side).
        full_phones: Known full phone values (any formatting).
        full_emails: Known full email addresses.

    Returns:
        Dict with ``tier`` ("strong", "weak", "none", "conflict"),
        ``evidence`` (list of human-readable corroborations), and
        ``conflicts`` (list of human-readable conflicts).
    """
    fulls_p = [d for d in (normalize_phone_digits(p) for p in full_phones) if d]
    fulls_e = [str(e).strip().lower() for e in full_emails if e]
    evidence: List[str] = []
    conflicts: List[str] = []
    best_phone = "none"
    best_email = "none"

    for partial in partial_phones or []:
        checks = [phone_partial_check(partial, f) for f in fulls_p]
        consistent = [c for c in checks if c["verdict"] == "consistent"]
        if consistent:
            strength = (
                "strong"
                if any(c["strength"] == "strong" for c in consistent)
                else "weak"
            )
            if strength == "strong" or best_phone == "none":
                best_phone = strength
            evidence.append(
                f"phone partial {partial.get('raw')} consistent with a "
                f"known number ({partial.get('visible_digits')} digits visible)"
            )
        elif checks and all(c["verdict"] == "inconsistent" for c in checks):
            area = str(partial.get("area") or "")
            if area and any(f.startswith(area) for f in fulls_p):
                conflicts.append(
                    f"phone partial {partial.get('raw')} conflicts with "
                    f"known number(s) in area {area}"
                )

    for partial in partial_emails or []:
        checks = [email_partial_check(partial, f) for f in fulls_e]
        consistent = [c for c in checks if c["verdict"] == "consistent"]
        if consistent:
            strength = (
                "strong"
                if any(c["strength"] == "strong" for c in consistent)
                else "weak"
            )
            if strength == "strong" or best_email == "none":
                best_email = strength
            evidence.append(
                f"email partial {partial.get('raw')} consistent with a "
                f"known address"
            )
        elif checks and all(c["verdict"] == "inconsistent" for c in checks):
            if any(
                f.endswith("@" + str(partial.get("domain") or ""))
                for f in fulls_e
            ):
                conflicts.append(
                    f"email partial {partial.get('raw')} conflicts with a "
                    f"known address at {partial.get('domain')}"
                )

    if best_phone == "strong" or best_email == "strong":
        tier = "strong"
    elif best_phone == "weak" and best_email == "weak":
        # Two independent weak partials agreeing is strong evidence.
        tier = "strong"
    elif best_phone == "weak" or best_email == "weak":
        tier = "weak"
    elif conflicts:
        tier = "conflict"
    else:
        tier = "none"
    return {"tier": tier, "evidence": evidence, "conflicts": conflicts}


def complete_phone_partial(
    partial: Dict[str, Any], full_value: str, source: str = ""
) -> Optional[Dict[str, Any]]:
    """Return a completion record when a full number satisfies a mask.

    Args:
        partial: A dict from :func:`parse_partial_phone`.
        full_value: A full phone value in any formatting.
        source: Source that supplied the full value.

    Returns:
        Completion dict (partial pattern, full digits, source), or
        None when the full value does not satisfy the mask.
    """
    digits = normalize_phone_digits(full_value)
    check = phone_partial_check(partial, digits)
    if check["verdict"] != "consistent":
        return None
    return {
        "kind": "phone",
        "partial_raw": partial.get("raw"),
        "pattern": partial.get("pattern"),
        "visible_digits": partial.get("visible_digits"),
        "full": digits,
        "completed_by_source": source,
    }


def complete_email_partial(
    partial: Dict[str, Any], full_value: str, source: str = ""
) -> Optional[Dict[str, Any]]:
    """Return a completion record when a full address satisfies a mask.

    Args:
        partial: A dict from :func:`parse_partial_email`.
        full_value: A full email address.
        source: Source that supplied the full value.

    Returns:
        Completion dict, or None when the address does not satisfy
        the mask.
    """
    check = email_partial_check(partial, full_value)
    if check["verdict"] != "consistent":
        return None
    return {
        "kind": "email",
        "partial_raw": partial.get("raw"),
        "full": str(full_value).strip().lower(),
        "completed_by_source": source,
    }


def merge_phone_partials(
    existing: List[Dict[str, Any]],
    new: List[Dict[str, Any]],
    source: str,
    collected_at: str,
) -> List[Dict[str, Any]]:
    """Merge new phone partials into an existing list, accumulating.

    Compatible masks of the same number (no conflicting visible
    digit) merge into one stronger pattern; conflicting masks stay
    separate entries (they are different lines). Each entry carries
    ``sources`` (every reporter) and the earliest ``collected_at``.

    Args:
        existing: Stored partial dicts (may carry sources/dates).
        new: Freshly parsed partial dicts.
        source: Source identifier for the new partials.
        collected_at: ISO timestamp for the new partials.

    Returns:
        The merged list of partial dicts.
    """
    merged: List[Dict[str, Any]] = []
    for entry in existing or []:
        item = dict(entry)
        item.setdefault("sources", [])
        merged.append(item)
    for partial in new or []:
        pattern = str(partial.get("pattern") or "")
        if len(pattern) != 10:
            continue
        placed = False
        for item in merged:
            combined = _merge_phone_patterns(
                str(item.get("pattern") or ""), pattern
            )
            if combined is None:
                continue
            reparsed = parse_partial_phone(combined.replace("?", "*"))
            if reparsed is None:
                continue
            was_complete = bool(item.get("complete"))
            item.update(reparsed)
            item["raw"] = partial.get("raw") or item.get("raw")
            if item.get("complete") and not was_complete and not partial.get(
                "complete"
            ):
                # Two masks jointly revealed every digit: the number
                # is assembled from partial observations, not directly
                # observed whole — flag it for the investigator.
                item["assembled"] = True
                raws = list(item.get("assembled_from") or [])
                for r in (item.get("raw"), partial.get("raw")):
                    if r and r not in raws:
                        raws.append(r)
                item["assembled_from"] = raws
            sources = list(item.get("sources") or [])
            if source and source not in sources:
                sources.append(source)
            item["sources"] = sources
            if not item.get("collected_at"):
                item["collected_at"] = collected_at
            placed = True
            break
        if not placed:
            item = dict(partial)
            item["sources"] = [source] if source else []
            item["collected_at"] = collected_at
            merged.append(item)
    return merged


def merge_email_partials(
    existing: List[Dict[str, Any]],
    new: List[Dict[str, Any]],
    source: str,
    collected_at: str,
) -> List[Dict[str, Any]]:
    """Merge new email partials into an existing list.

    Dedupe key is (local_prefix, local_suffix, domain). A new
    partial that reveals more of the same address (longer prefix
    with the same domain, compatible suffix) upgrades the entry.

    Args:
        existing: Stored partial dicts.
        new: Freshly parsed partial dicts.
        source: Source identifier for the new partials.
        collected_at: ISO timestamp for the new partials.

    Returns:
        The merged list of partial dicts.
    """
    merged: List[Dict[str, Any]] = [dict(e) for e in existing or []]
    for partial in new or []:
        placed = False
        for item in merged:
            if item.get("domain") != partial.get("domain"):
                continue
            ip = str(item.get("local_prefix") or "")
            np_ = str(partial.get("local_prefix") or "")
            isuf = str(item.get("local_suffix") or "")
            nsuf = str(partial.get("local_suffix") or "")
            prefix_ok = ip.startswith(np_) or np_.startswith(ip)
            suffix_ok = (
                not isuf or not nsuf
                or isuf.endswith(nsuf) or nsuf.endswith(isuf)
            )
            if not (prefix_ok and suffix_ok):
                continue
            if len(np_) > len(ip):
                item["local_prefix"] = np_
            if len(nsuf) > len(isuf):
                item["local_suffix"] = nsuf
            item["visible_local"] = len(item["local_prefix"]) + len(
                item["local_suffix"]
            )
            item["raw"] = partial.get("raw") or item.get("raw")
            sources = list(item.get("sources") or [])
            if source and source not in sources:
                sources.append(source)
            item["sources"] = sources
            if not item.get("collected_at"):
                item["collected_at"] = collected_at
            placed = True
            break
        if not placed:
            item = dict(partial)
            item["sources"] = [source] if source else []
            item["collected_at"] = collected_at
            merged.append(item)
    return merged


def _coerce_partial_list(value: Any) -> List[Dict[str, Any]]:
    """Coerce a stored partial prop (JSON string or list) to dicts."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return []
        value = parsed
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, dict)]
    return []


def partials_from_props(
    props: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Read structured phone/email partials from node properties.

    Reads the canonical ``partial_phones`` / ``partial_emails``
    props (JSON string or list of dicts) and falls back to the
    legacy raw-string props (``phone_prefixes_partial``,
    ``masked_emails_partial``) written by early enrichers.

    Args:
        props: Node property dict.

    Returns:
        (phone_partials, email_partials) as parsed dicts.
    """
    phones = _coerce_partial_list(props.get("partial_phones"))
    emails = _coerce_partial_list(props.get("partial_emails"))
    if not phones:
        for raw in _raw_list(props.get("phone_prefixes_partial")):
            parsed = parse_partial_phone(raw)
            if parsed:
                phones.append(parsed)
    if not emails:
        for raw in _raw_list(props.get("masked_emails_partial")):
            parsed = parse_partial_email(raw)
            if parsed:
                emails.append(parsed)
    # Semantically mapped custom fields: a field mapped to phone/
    # email on a custom type carries masked values the same way
    # canonical props do. Only mapped fields are scanned — an
    # unmapped text field is never promoted to an identifier.
    semantic_map = props.get("semantic_map")
    if isinstance(semantic_map, str) and semantic_map.strip():
        try:
            semantic_map = json.loads(semantic_map)
        except ValueError:
            semantic_map = None
    if isinstance(semantic_map, dict):
        for field, meaning in semantic_map.items():
            if meaning not in ("phone", "email"):
                continue
            for raw in _raw_list(props.get(field)):
                if meaning == "phone":
                    parsed = parse_partial_phone(raw)
                    if parsed and not parsed.get("complete"):
                        phones.append(parsed)
                else:
                    parsed = parse_partial_email(raw)
                    if parsed and not parsed.get("complete"):
                        emails.append(parsed)
    # Re-parse stored dicts that lack a pattern (defensive).
    fixed_phones: List[Dict[str, Any]] = []
    for entry in phones:
        if entry.get("pattern"):
            fixed_phones.append(entry)
        else:
            parsed = parse_partial_phone(entry.get("raw") or "")
            if parsed:
                parsed.update(
                    {k: v for k, v in entry.items() if k not in parsed}
                )
                fixed_phones.append(parsed)
    fixed_emails: List[Dict[str, Any]] = []
    for entry in emails:
        if entry.get("domain"):
            fixed_emails.append(entry)
        else:
            parsed = parse_partial_email(
                entry.get("raw") or entry.get("masked") or ""
            )
            if parsed:
                fixed_emails.append(parsed)
    return fixed_phones, fixed_emails


def _raw_list(value: Any) -> List[str]:
    """Coerce a legacy raw partial prop to a list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(v) for v in parsed if v]
            except (ValueError, TypeError):
                pass
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for item in value:
            if isinstance(item, dict):
                raw = item.get("prefix") or item.get("masked") or item.get("raw")
                if raw:
                    out.append(str(raw))
            elif item:
                out.append(str(item))
        return out
    return []


# ---------------------------------------------------------------------------
# Partial (masked) street addresses
#
# People-search sources mask street addresses the same way they
# mask phones: That's Them and AnyWho show the street name +
# city/state/ZIP with the house number withheld, and other
# sources emit token-masked streets ("1501 xxx xxx, Terre
# Haute"). A partial address that matches a fuller address
# already known for the same person must not become a second
# address: the full value wins and the partial becomes evidence
# on it. Conversely, a full address arriving later completes a
# stored partial. The rules below are the single implementation
# of that matching, shared by enrichers, entity resolution, and
# the core reconciliation pass.
#
# Matching rule (Mat, 2026-12-07): a partial matches a full
# address when the house number agrees (when visible), the
# locality (city/state/ZIP) agrees on every field both sides
# carry, and every visible street-name token of the partial is
# a token of the full street. Suffixes and directionals are
# normalized (Ave/Avenue, N/North) before comparison, so
# "1501 5th Avenue" and "1501 5TH AVE" are the same address.
# A match is only acted on when it is unique: a partial
# consistent with two different full addresses is ambiguous
# evidence, never a merge.
# ---------------------------------------------------------------------------

_STREET_SUFFIXES = {
    "street": "st", "st": "st", "str": "st",
    "avenue": "ave", "ave": "ave", "av": "ave",
    "boulevard": "blvd", "blvd": "blvd",
    "drive": "dr", "dr": "dr",
    "lane": "ln", "ln": "ln",
    "road": "rd", "rd": "rd",
    "court": "ct", "ct": "ct",
    "place": "pl", "pl": "pl",
    "highway": "hwy", "hwy": "hwy",
    "parkway": "pkwy", "pkwy": "pkwy",
    "terrace": "ter", "ter": "ter",
    "circle": "cir", "cir": "cir",
    "trail": "trl", "trl": "trl",
    "way": "way", "alley": "aly", "aly": "aly",
    "square": "sq", "sq": "sq", "loop": "loop",
    "row": "row", "walk": "walk", "crossing": "xing",
    "xing": "xing", "extension": "ext", "ext": "ext",
    "point": "pt", "pt": "pt", "ridge": "rdg", "rdg": "rdg",
    "cove": "cv", "cv": "cv", "landing": "lndg", "lndg": "lndg",
    "commons": "cmns", "cmns": "cmns",
}

_DIRECTIONALS = {
    "n": "n", "north": "n", "s": "s", "south": "s",
    "e": "e", "east": "e", "w": "w", "west": "w",
    "ne": "ne", "northeast": "ne", "nw": "nw", "northwest": "nw",
    "se": "se", "southeast": "se", "sw": "sw", "southwest": "sw",
}

_ORDINAL_WORDS = {
    "first": "1", "second": "2", "third": "3", "fourth": "4",
    "fifth": "5", "sixth": "6", "seventh": "7", "eighth": "8",
    "ninth": "9", "tenth": "10", "eleventh": "11", "twelfth": "12",
    "thirteenth": "13", "fourteenth": "14", "fifteenth": "15",
    "sixteenth": "16", "seventeenth": "17", "eighteenth": "18",
    "nineteenth": "19", "twentieth": "20",
}

_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ",
    "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "florida": "FL",
    "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA",
    "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE",
    "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "district of columbia": "DC",
}

_UNIT_MARKERS = {"apt", "apartment", "ste", "suite", "unit", "lot", "trlr", "bldg", "fl", "rm"}

_MASK_TOKEN_RE = re.compile(r"^[xX*#•·_]+$")
_ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_STATE_ABBR_RE = re.compile(r"^(?:[A-Z]{2})$")


def _norm_token(token: str) -> str:
    """Normalize one street token (case, punctuation, ordinals)."""
    text = re.sub(r"[^a-z0-9]", "", str(token or "").lower())
    if text in _ORDINAL_WORDS:
        return _ORDINAL_WORDS[text]
    ordinal = re.match(r"^(\d+)(?:st|nd|rd|th)$", text)
    if ordinal:
        return ordinal.group(1)
    return text


def _is_mask_token(token: str) -> bool:
    """True when a token is a mask run ("xxx", "***", "###")."""
    cleaned = str(token or "").strip().strip(",")
    return bool(cleaned) and bool(_MASK_TOKEN_RE.match(cleaned))


def _house_pattern(token: str) -> Optional[str]:
    """Digit pattern for a house-number token, or None.

    "1501" -> "1501"; "15xx" -> "15??"; "xxx" -> "?" (length
    unknown, represented by a single "?" so any house number
    stays consistent on the house dimension alone).
    """
    cleaned = str(token or "").strip().strip(",")
    if not cleaned:
        return None
    if cleaned.isdigit():
        return cleaned
    if any(c in "xX*#•·" for c in cleaned) and any(
        c.isdigit() or c in "xX*#•·" for c in cleaned
    ):
        if all(c in "xX*#•·" for c in cleaned):
            return "?"
        return "".join(c if c.isdigit() else "?" for c in cleaned)
    return None


def _parse_street_tokens(street_text: str) -> Dict[str, Any]:
    """Split street text into house/street/suffix/directional/unit."""
    tokens = [t for t in re.split(r"[\s,]+", str(street_text or "").strip()) if t]
    house_number = ""
    house_pattern = ""
    name_tokens: List[str] = []
    suffix = ""
    directional = ""
    unit = ""
    masked_tokens = 0
    street_masked = False
    idx = 0
    if tokens:
        pattern = _house_pattern(tokens[0])
        if pattern is not None:
            house_pattern = pattern
            house_number = pattern if pattern.isdigit() else ""
            if pattern != house_number:
                street_masked = True
            idx = 1
    while idx < len(tokens):
        raw_token = tokens[idx]
        idx += 1
        if raw_token.startswith("#"):
            unit = _norm_token(raw_token[1:]) or unit
            continue
        if _is_mask_token(raw_token):
            masked_tokens += 1
            street_masked = True
            continue
        token = _norm_token(raw_token)
        if not token:
            continue
        if token in _UNIT_MARKERS:
            if idx < len(tokens):
                unit = _norm_token(tokens[idx]) or unit
                idx += 1
            continue
        if token in _DIRECTIONALS and not name_tokens and not suffix:
            directional = _DIRECTIONALS[token]
            continue
        if token in _STREET_SUFFIXES and not suffix:
            # A suffix token ends the street name; a trailing
            # directional ("5th Ave N") may still follow.
            suffix = _STREET_SUFFIXES[token]
            continue
        if token in _DIRECTIONALS and suffix and not directional:
            directional = _DIRECTIONALS[token]
            continue
        name_tokens.append(token)
    return {
        "house_number": house_number,
        "house_pattern": house_pattern,
        "street_tokens": name_tokens,
        "suffix": suffix,
        "directional": directional,
        "unit": unit,
        "masked_tokens": masked_tokens,
        "street_masked": street_masked,
    }


def _norm_state(value: Any) -> str:
    """Normalize a state value to its USPS abbreviation, or ""."""
    text = re.sub(r"\s+", " ", str(value or "").strip().lower())
    if not text:
        return ""
    if text in _STATE_NAMES:
        return _STATE_NAMES[text]
    upper = text.upper()
    return upper if _STATE_ABBR_RE.match(upper) else ""


def _norm_city_key(value: Any) -> str:
    """Comparison key for a city name."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _split_address_string(text: str) -> Dict[str, str]:
    """Split a free-form address string into street/city/state/zip.

    Comma forms split on commas. Comma-less forms (Mat's
    "1501 xxx xxx Terre Haute") take the street as the house
    number plus tokens through the first suffix token or masked
    run, and the remainder as the city. The dict form is the
    primary input for enrichers; this heuristic covers seed
    anchors and stored string props.
    """
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    zip5 = ""
    zip_match = _ZIP_RE.search(cleaned)
    if zip_match:
        zip5 = zip_match.group(1)
        cleaned = (cleaned[: zip_match.start()] + cleaned[zip_match.end():]).strip(" ,")
    state = ""
    state_match = re.search(r"\b([A-Z]{2})\b\.?$", cleaned)
    if state_match and _norm_state(state_match.group(1)):
        state = state_match.group(1)
        cleaned = cleaned[: state_match.start()].strip(" ,")
    else:
        for name, abbr in _STATE_NAMES.items():
            if cleaned.lower().endswith(name):
                state = abbr
                cleaned = cleaned[: -len(name)].strip(" ,")
                break
    segments = [s.strip() for s in cleaned.split(",") if s.strip()]
    if len(segments) >= 2:
        return {
            "street": ", ".join(segments[:-1]),
            "city": segments[-1],
            "state": state,
            "zip": zip5,
        }
    if not segments:
        return {"street": "", "city": "", "state": state, "zip": zip5}
    tokens = segments[0].split()
    street_end = 0
    seen_house = bool(tokens) and _house_pattern(tokens[0]) is not None
    idx = 1 if seen_house else 0
    while idx < len(tokens):
        token = tokens[idx]
        idx += 1
        street_end = idx
        if _norm_token(token) in _STREET_SUFFIXES:
            break
        if _is_mask_token(token):
            # Consume the rest of the masked run, then stop:
            # what follows is the city.
            while idx < len(tokens) and _is_mask_token(tokens[idx]):
                idx += 1
                street_end = idx
            break
        if not seen_house:
            # No house number and no suffix yet: a street-name-only
            # form ("5th Ave Terre Haute") — keep consuming until
            # a suffix appears; without one the whole text is the
            # street and the city stays unknown.
            continue
        # House + name token(s) with no suffix seen: one name
        # token is the conservative street ("1501 Main Terre
        # Haute" is ambiguous; suffix-less streets are rare).
        if street_end >= 2 and _norm_token(tokens[street_end - 1]) not in _DIRECTIONALS:
            break
    street = " ".join(tokens[:street_end]) if street_end else segments[0]
    city = " ".join(tokens[street_end:]) if street_end else ""
    return {"street": street, "city": city, "state": state, "zip": zip5}


def parse_address_components(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse an address (string or dict) into normalized components.

    Args:
        raw: A free-form address string, or a dict with
            street/address, city, state, zip keys (the shape
            people-search scrapers and Location props carry).

    Returns:
        Components dict with ``house_number``, ``house_pattern``,
        ``street_tokens`` (normalized visible name tokens),
        ``suffix``, ``directional``, ``unit``, ``city``,
        ``city_key``, ``state``, ``zip5``, ``masked_tokens``,
        ``complete``, and ``raw``; or None when nothing usable
        is present.
    """
    if raw is None:
        return None
    if isinstance(raw, dict):
        street = str(
            raw.get("street") or raw.get("address") or raw.get("street_address") or ""
        ).strip()
        city = str(raw.get("city") or "").strip()
        state = _norm_state(raw.get("state"))
        zip5 = ""
        zip_match = _ZIP_RE.search(str(raw.get("zip") or raw.get("zipcode") or ""))
        if zip_match:
            zip5 = zip_match.group(1)
        if street and not city and ("," in street or _ZIP_RE.search(street)):
            split = _split_address_string(street)
            street = split["street"]
            city = city or split["city"]
            state = state or split["state"]
            zip5 = zip5 or split["zip"]
        raw_text = street
    else:
        raw_text = str(raw).strip()
        if not raw_text:
            return None
        split = _split_address_string(raw_text)
        street, city, state, zip5 = (
            split["street"], split["city"], split["state"], split["zip"],
        )
    parsed = _parse_street_tokens(street)
    complete = bool(
        parsed["house_number"]
        and parsed["street_tokens"]
        and not parsed["street_masked"]
        and parsed["masked_tokens"] == 0
    )
    if not (
        parsed["house_number"]
        or parsed["house_pattern"]
        or parsed["street_tokens"]
        or parsed["masked_tokens"]
        or city
        or state
        or zip5
    ):
        return None
    return {
        "raw": raw_text,
        "street_raw": street,
        "house_number": parsed["house_number"],
        "house_pattern": parsed["house_pattern"],
        "street_tokens": parsed["street_tokens"],
        "suffix": parsed["suffix"],
        "directional": parsed["directional"],
        "unit": parsed["unit"],
        "masked_tokens": parsed["masked_tokens"],
        "street_masked": parsed["street_masked"],
        "city": city,
        "city_key": _norm_city_key(city),
        "state": state,
        "zip5": zip5,
        "complete": complete,
    }


def parse_partial_address(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse a masked address into a structured partial record.

    Full addresses parse with ``complete=True``. A street-name-
    only address (house number withheld, the That's Them /
    AnyWho free-tier shape) is a partial with no house number.

    Args:
        raw: Address string or dict (see
            :func:`parse_address_components`).

    Returns:
        The components dict, or None when unusable.
    """
    return parse_address_components(raw)


def _house_consistent(partial: Dict[str, Any], full: Dict[str, Any]) -> Optional[bool]:
    """House-number agreement: True/False, or None when unknown."""
    p_house = str(partial.get("house_number") or "")
    f_house = str(full.get("house_number") or "")
    if p_house and f_house:
        return p_house == f_house
    pattern = str(partial.get("house_pattern") or "")
    if pattern and f_house:
        if pattern == "?":
            return None  # fully masked: no discrimination
        if len(pattern) != len(f_house):
            return False
        return all(p == "?" or p == d for p, d in zip(pattern, f_house))
    return None


def address_partial_check(
    partial: Dict[str, Any], full: Dict[str, Any]
) -> Dict[str, Any]:
    """Check one partial address against one full address.

    Args:
        partial: Components from :func:`parse_partial_address`.
        full: Components of a complete address.

    Returns:
        Dict with ``verdict`` ("consistent", "inconsistent", or
        "insufficient"), ``strength`` ("strong", "weak", "none"),
        and ``reasons`` (human-readable basis).
    """
    reasons: List[str] = []
    if not full.get("complete"):
        return {"verdict": "insufficient", "strength": "none",
                "reasons": ["candidate full address is itself partial"]}
    house = _house_consistent(partial, full)
    if house is False:
        return {"verdict": "inconsistent", "strength": "none",
                "reasons": ["house numbers differ"]}
    p_tokens = list(partial.get("street_tokens") or [])
    f_tokens = list(full.get("street_tokens") or [])
    if p_tokens and not set(p_tokens) <= set(f_tokens):
        return {"verdict": "inconsistent", "strength": "none",
                "reasons": ["visible street tokens are not part of the full street"]}
    for field, label in (
        ("suffix", "street suffixes differ"),
        ("directional", "directionals differ"),
        ("state", "states differ"),
        ("zip5", "ZIP codes differ"),
    ):
        p_val = str(partial.get(field) or "")
        f_val = str(full.get(field) or "")
        if p_val and f_val and p_val != f_val:
            return {"verdict": "inconsistent", "strength": "none",
                    "reasons": [label]}
    p_city = str(partial.get("city_key") or "")
    f_city = str(full.get("city_key") or "")
    if p_city and f_city and p_city != f_city:
        return {"verdict": "inconsistent", "strength": "none",
                "reasons": ["cities differ"]}
    locality_agree = bool(
        (p_city and p_city == f_city)
        or (partial.get("state") and partial.get("state") == full.get("state"))
        or (partial.get("zip5") and partial.get("zip5") == full.get("zip5"))
    )
    house_agree = house is True
    street_agree = bool(p_tokens)
    if house_agree:
        reasons.append(f"house number {full.get('house_number')} agrees")
    if street_agree:
        reasons.append("visible street tokens match the full street")
    if partial.get("street_masked") and house_agree:
        reasons.append("street masked; house number + locality carry the match")
    if locality_agree:
        reasons.append("locality agrees")
    if not (house_agree or (street_agree and locality_agree)):
        # City-level partial (no house/street evidence at all,
        # e.g. IDCrawl "lived in Terre Haute"): locality
        # agreement alone is weak consistency. The uniqueness
        # gate in find_address_match decides whether it may
        # attach (exactly one full in that city) or stays
        # ambiguous evidence.
        if not p_tokens and house is None and p_city and p_city == f_city:
            return {"verdict": "consistent", "strength": "weak",
                    "reasons": ["city-level partial; locality agrees"]}
        return {"verdict": "insufficient", "strength": "none",
                "reasons": reasons or ["no discriminating agreement"]}
    strength = (
        "strong"
        if house_agree and (locality_agree or street_agree)
        else "weak"
    )
    return {"verdict": "consistent", "strength": strength, "reasons": reasons}


def addresses_equivalent(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """True when two complete addresses denote the same address.

    Normalized comparison: house numbers equal, street-name
    token sets equal, suffix/directional equal or missing on
    one side, locality equal or missing on one side with at
    least one locality field (city or ZIP) present and equal.
    """
    if not (a.get("complete") and b.get("complete")):
        return False
    if str(a.get("house_number") or "") != str(b.get("house_number") or ""):
        return False
    if set(a.get("street_tokens") or []) != set(b.get("street_tokens") or []):
        return False
    for field in ("suffix", "directional", "state", "zip5"):
        a_val = str(a.get(field) or "")
        b_val = str(b.get(field) or "")
        if a_val and b_val and a_val != b_val:
            return False
    a_city = str(a.get("city_key") or "")
    b_city = str(b.get("city_key") or "")
    if a_city and b_city and a_city != b_city:
        return False
    locality_equal = bool(
        (a_city and a_city == b_city)
        or (a.get("zip5") and a.get("zip5") == b.get("zip5"))
    )
    return locality_equal


def address_partial_covers(
    fuller: Dict[str, Any], lesser: Dict[str, Any]
) -> bool:
    """True when a partial adds no visible info beyond another partial.

    The lesser partial is a duplicate representation of the
    fuller one: every visible fact it carries (house number or
    pattern, street tokens, suffix, directional, locality) is
    already present in, or consistent with and implied by, the
    fuller partial. Used to dedupe partial-vs-partial repeats
    (e.g. two city-level or street-name-only nodes for the
    same residence).
    """
    house = _house_consistent(lesser, fuller)
    if house is False:
        return False
    lesser_tokens = set(lesser.get("street_tokens") or [])
    fuller_tokens = set(fuller.get("street_tokens") or [])
    if not lesser_tokens <= fuller_tokens:
        return False
    for field in ("suffix", "directional", "state", "zip5"):
        lesser_val = str(lesser.get(field) or "")
        fuller_val = str(fuller.get(field) or "")
        if lesser_val and lesser_val != fuller_val:
            return False
    lesser_city = str(lesser.get("city_key") or "")
    fuller_city = str(fuller.get("city_key") or "")
    if lesser_city and lesser_city != fuller_city:
        return False
    # The lesser must carry at least one fact the fuller also
    # carries; two empty partials do not cover each other.
    shared = bool(
        (lesser.get("house_number") and lesser.get("house_number") == fuller.get("house_number"))
        or (lesser_tokens and lesser_tokens <= fuller_tokens)
        or (lesser_city and lesser_city == fuller_city)
    )
    return shared


def address_fullness(components: Dict[str, Any]) -> float:
    """Fullness score: higher means a more complete address form."""
    score = 0.0
    if components.get("house_number"):
        score += 4.0
    elif components.get("house_pattern"):
        score += 1.0
    score += min(len(components.get("street_tokens") or []), 3)
    if components.get("suffix"):
        score += 1.0
    if components.get("directional"):
        score += 0.5
    if components.get("city_key"):
        score += 1.0
    if components.get("state"):
        score += 1.0
    if components.get("zip5"):
        score += 1.0
    if components.get("unit"):
        score += 0.5
    if components.get("complete"):
        score += 2.0
    score -= 0.5 * int(components.get("masked_tokens") or 0)
    return score


def find_address_match(
    candidate: Dict[str, Any],
    existing: List[Tuple[Any, Dict[str, Any]]],
) -> Dict[str, Any]:
    """Find the unique full address a candidate matches, if any.

    Args:
        candidate: Partial (or full) address components.
        existing: (identifier, components) pairs for known full
            addresses in scope (same person's addresses first;
            callers widen scope explicitly).

    Returns:
        Dict with ``match`` (identifier or None), ``ambiguous``
        (True when 2+ fulls are equally consistent), ``strength``
        of the match, and per-candidate ``checks``.
    """
    checks: List[Dict[str, Any]] = []
    consistent: List[Tuple[Any, str]] = []
    for ident, full in existing or []:
        if candidate.get("complete"):
            equivalent = addresses_equivalent(candidate, full)
            check = {
                "verdict": "consistent" if equivalent else "inconsistent",
                "strength": "strong" if equivalent else "none",
                "reasons": ["normalized full-address equality"] if equivalent else [],
            }
        else:
            check = address_partial_check(candidate, full)
        checks.append({"id": ident, **check})
        if check["verdict"] == "consistent":
            consistent.append((ident, check["strength"]))
    strong = [ident for ident, strength in consistent if strength == "strong"]
    if len(strong) == 1:
        return {"match": strong[0], "ambiguous": False,
                "strength": "strong", "checks": checks}
    if len(strong) > 1:
        return {"match": None, "ambiguous": True,
                "strength": "none", "checks": checks}
    if len(consistent) == 1:
        return {"match": consistent[0][0], "ambiguous": False,
                "strength": "weak", "checks": checks}
    return {"match": None, "ambiguous": len(consistent) > 1,
            "strength": "none", "checks": checks}


def _ordinal_token(token: str) -> str:
    """Render a numeric street token as an ordinal ("5" -> "5th")."""
    if not token.isdigit():
        return token
    number = int(token)
    if 11 <= number % 100 <= 13:
        suffix = "th"
    elif number % 10 == 1:
        suffix = "st"
    elif number % 10 == 2:
        suffix = "nd"
    elif number % 10 == 3:
        suffix = "rd"
    else:
        suffix = "th"
    return f"{token}{suffix}"


def format_address(components: Dict[str, Any]) -> str:
    """Human-readable one-line address from components."""
    street_bits = [
        str(components.get("house_number") or ""),
        str(components.get("directional") or "").upper(),
        " ".join(_ordinal_token(str(t)) for t in components.get("street_tokens") or []),
        str(components.get("suffix") or "").title(),
    ]
    street = " ".join(b for b in street_bits if b).strip()
    if not street:
        street = str(components.get("street_raw") or components.get("raw") or "")
    locality = ", ".join(
        b for b in (
            str(components.get("city") or ""),
            " ".join(
                x for x in (
                    str(components.get("state") or ""),
                    str(components.get("zip5") or ""),
                ) if x
            ),
        ) if b
    )
    return ", ".join(b for b in (street, locality) if b)


def complete_address_partial(
    partial: Dict[str, Any], full: Dict[str, Any], source: str = ""
) -> Optional[Dict[str, Any]]:
    """Return a completion record when a full address satisfies a mask.

    Args:
        partial: Partial address components.
        full: Full address components.
        source: Source that supplied the full address.

    Returns:
        Completion dict, or None when the full address does not
        satisfy the partial.
    """
    check = address_partial_check(partial, full)
    if check["verdict"] != "consistent":
        return None
    return {
        "kind": "address",
        "partial_raw": partial.get("raw") or partial.get("street_raw"),
        "full": format_address(full),
        "full_components": {
            k: full.get(k)
            for k in ("house_number", "street_tokens", "suffix",
                      "directional", "city", "state", "zip5")
        },
        "strength": check["strength"],
        "reasons": check["reasons"],
        "completed_by_source": source,
    }


def address_components_from_props(props: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Address components from Location node properties.

    Reads address/street, city, state, zip props. A node
    flagged ``address_partial`` whose street carries no mask
    tokens (house number withheld by the source) stays partial:
    completeness already requires a visible house number.
    """
    if not isinstance(props, dict):
        return None
    components = parse_address_components({
        "street": props.get("address") or props.get("street") or "",
        "city": props.get("city") or "",
        "state": props.get("state") or "",
        "zip": props.get("zip") or "",
    })
    if components is None:
        return None
    if props.get("address_partial") in (True, "true", "True"):
        components["complete"] = False
        components["flagged_partial"] = True
    return components


def merge_address_partials(
    existing: List[Dict[str, Any]],
    new: List[Dict[str, Any]],
    source: str,
    collected_at: str,
) -> List[Dict[str, Any]]:
    """Merge new address partials into an existing list, accumulating.

    Compatible partials (no conflicting house/locality/token
    evidence) merge their visible tokens into one stronger
    partial; when the merged tokens jointly complete the
    address it is flagged ``assembled`` (built from masks, not
    directly observed whole). Conflicting partials stay
    separate entries.
    """
    merged: List[Dict[str, Any]] = []
    for entry in existing or []:
        item = dict(entry)
        item.setdefault("sources", [])
        merged.append(item)
    for partial in new or []:
        placed = False
        for item in merged:
            combined = _merge_address_components(item, partial)
            if combined is None:
                continue
            was_complete = bool(item.get("complete"))
            sources = list(item.get("sources") or [])
            if source and source not in sources:
                sources.append(source)
            first_seen = item.get("collected_at") or collected_at
            item.update(combined)
            item["sources"] = sources
            item["collected_at"] = first_seen
            if item.get("complete") and not was_complete and not partial.get("complete"):
                item["assembled"] = True
                raws = list(item.get("assembled_from") or [])
                for r in (item.get("raw"), partial.get("raw")):
                    if r and r not in raws:
                        raws.append(r)
                item["assembled_from"] = raws
            placed = True
            break
        if not placed:
            item = dict(partial)
            item["sources"] = [source] if source else []
            item["collected_at"] = collected_at
            merged.append(item)
    return merged


def _merge_address_components(
    a: Dict[str, Any], b: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Merge two address component dicts; None on conflict."""
    house_a = str(a.get("house_number") or "")
    house_b = str(b.get("house_number") or "")
    if house_a and house_b and house_a != house_b:
        return None
    pattern_a = str(a.get("house_pattern") or "")
    pattern_b = str(b.get("house_pattern") or "")
    house = house_a or house_b
    if not house and pattern_a and pattern_b and pattern_a != "?" and pattern_b != "?":
        if len(pattern_a) != len(pattern_b):
            return None
        merged_pattern = _merge_phone_patterns(pattern_a, pattern_b)
        if merged_pattern is None:
            return None
        house = merged_pattern if merged_pattern.isdigit() else ""
        pattern = merged_pattern
    else:
        pattern = house or (pattern_a if pattern_a != "?" else pattern_b) or pattern_a or pattern_b
    for field in ("suffix", "directional", "state", "zip5"):
        a_val = str(a.get(field) or "")
        b_val = str(b.get(field) or "")
        if a_val and b_val and a_val != b_val:
            return None
    a_city = str(a.get("city_key") or "")
    b_city = str(b.get("city_key") or "")
    if a_city and b_city and a_city != b_city:
        return None
    tokens = list(a.get("street_tokens") or [])
    for token in b.get("street_tokens") or []:
        if token not in tokens:
            tokens.append(token)
    # Masked street elements remaining after the union: the
    # fuller visible street (tokens + suffix) reveals masked
    # elements one-for-one. "1501 xxx xxx" (2 masked) merged
    # with "5th Ave" (token + suffix visible) leaves none.
    def _visible_street(side: Dict[str, Any]) -> int:
        return len(side.get("street_tokens") or []) + (
            1 if side.get("suffix") else 0
        )

    masked = max(
        0,
        max(int(a.get("masked_tokens") or 0), int(b.get("masked_tokens") or 0))
        - max(_visible_street(a), _visible_street(b)),
    )
    complete = bool(house and tokens and masked == 0)
    return {
        "raw": b.get("raw") or a.get("raw"),
        "street_raw": b.get("street_raw") or a.get("street_raw"),
        "house_number": house,
        "house_pattern": pattern,
        "street_tokens": tokens,
        "suffix": a.get("suffix") or b.get("suffix") or "",
        "directional": a.get("directional") or b.get("directional") or "",
        "unit": a.get("unit") or b.get("unit") or "",
        "masked_tokens": masked,
        "street_masked": bool(masked) or not house,
        "city": a.get("city") or b.get("city") or "",
        "city_key": a_city or b_city,
        "state": a.get("state") or b.get("state") or "",
        "zip5": a.get("zip5") or b.get("zip5") or "",
        "complete": complete,
    }


def address_partials_from_props(props: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read structured address partials from node properties.

    Reads the ``partial_addresses`` prop (JSON string or list of
    component dicts); entries lacking components are re-parsed
    from their raw text.
    """
    partials = _coerce_partial_list(props.get("partial_addresses"))
    fixed: List[Dict[str, Any]] = []
    for entry in partials:
        if entry.get("street_tokens") is not None or entry.get("house_pattern"):
            fixed.append(entry)
            continue
        parsed = parse_partial_address(entry.get("raw") or entry.get("street_raw") or "")
        if parsed:
            parsed.update({k: v for k, v in entry.items() if k not in parsed})
            fixed.append(parsed)
    return fixed


def reconcile_address_partials(
    partials: List[Dict[str, Any]],
    fulls: List[Dict[str, Any]],
    source: str = "",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Complete address partials that known full addresses satisfy.

    Args:
        partials: Partial address components.
        fulls: Full address components already known.
        source: Source credited with the completions.

    Returns:
        (completion records, remaining partials). A partial
        consistent with two different fulls stays remaining
        (ambiguous evidence is never completed by guessing).
    """
    completions: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []
    full_pairs = [(i, f) for i, f in enumerate(fulls or []) if f.get("complete")]
    for partial in partials or []:
        result = find_address_match(partial, full_pairs)
        if result["match"] is not None:
            record = complete_address_partial(
                partial, full_pairs[result["match"]][1], source
            )
            if record:
                completions.append(record)
                continue
        remaining.append(partial)
    return completions, remaining
