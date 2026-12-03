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
