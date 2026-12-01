"""Temporal relevance: do two people's records overlap in time?

People-search sources report associations with dates. TruePeopleSearch
reports a phone as "last reported" for a person on a date, and an
address for a period ("Jan 2015 - Dec 2020"). AnyWho reports address
year ranges. A shared identifier -- the same phone number held by two
people -- only implies a possible connection when the two associations
overlap in time. A number reassigned years later connects strangers,
not associates: importing the later holder's whole record as if they
were tied to the subject pollutes the graph and misleads the
investigation.

This module turns those reported dates into verdicts:

- ``temporal_overlap``: the associations plausibly coexisted; the
  shared identifier may indicate a real connection worth review.
- ``non_overlapping``: the associations are known and disjoint in
  time; the shared identifier is number/address reuse, not evidence
  of a connection.
- ``temporal_unknown``: the sources did not report enough dates to
  decide; flag for review, never fan out on this basis alone.

Periods are month-precision. A period is a ``(start, end)`` pair of
month indexes (``year * 12 + month``); ``None`` means that bound is
unknown. ``end=None`` with ``current=True`` means open-ended (still
in effect). Overlap requires positive evidence: disjointness must be
proven by known bounds, and overlap must be supported by known
bounds on both sides.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# Two associations with a phone number whose "last reported" dates
# fall within this window are treated as possibly overlapping
# (shared use, or reassignment inside source reporting lag). Carrier
# number aging alone is ~90 days; people-search reporting lag adds
# months. Twelve months is deliberately generous toward relevance.
PHONE_OVERLAP_WINDOW_MONTHS = 12

VERDICT_OVERLAP = "temporal_overlap"
VERDICT_NO_OVERLAP = "non_overlapping"
VERDICT_UNKNOWN = "temporal_unknown"

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3,
    "march": 3, "apr": 4, "april": 4, "may": 5, "jun": 6,
    "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def month_index(year: int, month: int) -> int:
    """Month index for a year/month pair (comparable, gap-friendly)."""
    return year * 12 + month


def format_month_index(index: Optional[int]) -> Optional[str]:
    """Format a month index as ``YYYY-MM`` (None passes through)."""
    if index is None:
        return None
    year, month = divmod(index, 12)
    if month == 0:
        year -= 1
        month = 12
    return f"{year:04d}-{month:02d}"


def parse_month(value: Any) -> Optional[int]:
    """Parse a reported date into a month index, or None.

    Accepts the shapes people-search sources emit: "Jan 2019",
    "January 2019", "2019-01", "2019", "01/2019", "Mar 5, 2020",
    "2020-03-05". Year-only values resolve to January; callers that
    need end-of-year semantics adjust explicitly.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        value = str(int(value))
    text = str(value).strip()
    if not text:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})(?:-\d{1,2})?$", text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        return month_index(year, month) if 1 <= month <= 12 else None
    m = re.match(r"^(\d{4})$", text)
    if m:
        return month_index(int(m.group(1)), 1)
    m = re.match(r"^(\d{1,2})/(\d{4})$", text)
    if m:
        month, year = int(m.group(1)), int(m.group(2))
        return month_index(year, month) if 1 <= month <= 12 else None
    m = re.match(r"^([A-Za-z]+)\.?\s+(?:\d{1,2},?\s+)?(\d{4})$", text)
    if m:
        month = _MONTHS.get(m.group(1).lower())
        if month:
            return month_index(int(m.group(2)), month)
    return None


class Period:
    """A reported association period at month precision.

    Attributes:
        start: Month index the association began, or None (unknown).
        end: Month index the association ended, or None.
        current: True when the association is still in effect
            (end is open-ended rather than unknown).
    """

    __slots__ = ("start", "end", "current")

    def __init__(
        self,
        start: Optional[int] = None,
        end: Optional[int] = None,
        current: bool = False,
    ) -> None:
        self.start = start
        self.end = end
        self.current = current

    def has_known_bound(self) -> bool:
        """True when at least one bound is known (or it is current)."""
        return self.start is not None or self.end is not None or self.current

    def effective_end(self, now_index: int) -> Optional[int]:
        """End bound for comparisons: now when current, else end."""
        return now_index if self.current else self.end

    def describe(self) -> str:
        """Human-readable period, e.g. "2015-01 to 2020-12"."""
        start = format_month_index(self.start) or "?"
        if self.current:
            end = "present"
        else:
            end = format_month_index(self.end) or "?"
        return f"{start} to {end}"


def period_from_reported(reported: Any) -> Period:
    """Build a Period from a source reported_period value.

    Accepts the TPS shape ``{"start": ..., "end": ..., "raw": ...}``,
    an AnyWho year range ``"2019-2023"`` / ``[2019, 2023]``, or a
    raw "Jan 2015 - Dec 2020" string.
    """
    if isinstance(reported, dict):
        start = parse_month(reported.get("start"))
        end = parse_month(reported.get("end"))
        raw = str(reported.get("raw") or "")
        current = bool(reported.get("current")) or bool(
            re.search(r"\bpresent\b|\bcurrent\b", raw, re.IGNORECASE)
        )
        if start is None and end is None and raw:
            return period_from_reported(raw)
        # A year-only end ("2020") means through December of that year.
        end_raw = str(reported.get("end") or "").strip()
        if end is not None and re.match(r"^\d{4}$", end_raw):
            end = month_index(int(end_raw), 12)
        return Period(start=start, end=end, current=current)
    if isinstance(reported, (list, tuple)) and len(reported) == 2:
        start = parse_month(reported[0])
        end = parse_month(reported[1])
        if end is not None and re.match(r"^\d{4}$", str(reported[1]).strip()):
            end = month_index(int(str(reported[1]).strip()), 12)
        return Period(start=start, end=end)
    if isinstance(reported, str):
        text = reported.strip().strip("()")
        m = re.match(r"^(\d{4})\s*[-–—]\s*(\d{4})$", text)
        if m:
            return Period(
                start=month_index(int(m.group(1)), 1),
                end=month_index(int(m.group(2)), 12),
            )
        parts = re.split(r"\s+[-–—]\s+", text)
        if len(parts) == 2:
            current = bool(
                re.search(r"\bpresent\b|\bcurrent\b", parts[1], re.IGNORECASE)
            )
            return Period(
                start=parse_month(parts[0]),
                end=None if current else parse_month(parts[1]),
                current=current,
            )
        single = parse_month(text)
        return Period(start=single, end=single)
    return Period()


def periods_overlap(
    a: Period, b: Period, now_index: Optional[int] = None
) -> str:
    """Compare two periods: overlap, no_overlap, or unknown.

    Disjointness must be proven by known bounds (one period's known
    end before the other's known start). Overlap requires known
    bounds on both sides whose ranges intersect; a side with no
    known bounds yields unknown, never a guessed overlap.
    """
    if now_index is None:
        now = datetime.now(timezone.utc)
        now_index = month_index(now.year, now.month)
    a_end = a.effective_end(now_index)
    b_end = b.effective_end(now_index)
    if a_end is not None and b.start is not None and a_end < b.start:
        return VERDICT_NO_OVERLAP
    if b_end is not None and a.start is not None and b_end < a.start:
        return VERDICT_NO_OVERLAP
    if not a.has_known_bound() or not b.has_known_bound():
        return VERDICT_UNKNOWN
    # Intersection of the known ranges (unknown start = -inf only
    # when the other bound is known; unknown end = +inf likewise).
    lo = max(
        a.start if a.start is not None else -10**9,
        b.start if b.start is not None else -10**9,
    )
    hi = min(
        a_end if a_end is not None else 10**9,
        b_end if b_end is not None else 10**9,
    )
    if lo <= hi:
        # Overlap is only positive evidence when the intersection is
        # bounded by at least one known bound from each side.
        a_bounded = a.start is not None or a_end is not None
        b_bounded = b.start is not None or b_end is not None
        if a_bounded and b_bounded:
            return VERDICT_OVERLAP
    return VERDICT_UNKNOWN


def phone_tenure_verdict(
    subject_last_reported: Any,
    holder_last_reported: Any,
    holder_current: bool = False,
    subject_current: bool = False,
    now_index: Optional[int] = None,
) -> Tuple[str, str]:
    """Verdict on whether two people held one number at the same time.

    TPS reports only the most recent association date per person, so
    tenure is modeled as ending at last_reported (or open when the
    person is the current holder). Two last-reported dates within
    PHONE_OVERLAP_WINDOW_MONTHS are possibly overlapping; farther
    apart, the number changed hands sequentially.

    Returns:
        ``(verdict, basis)`` with a human-readable basis sentence.
    """
    if now_index is None:
        now = datetime.now(timezone.utc)
        now_index = month_index(now.year, now.month)
    s_idx = parse_month(subject_last_reported)
    h_idx = parse_month(holder_last_reported)
    # Reported dates win over "current holder" labels: TPS candidate
    # ordering calls the first card current even when its last
    # reported association predates the subject's (Charlene Cosby
    # 2021-04 vs Kenny Ingram 2025-12 on +18128414949). A current
    # flag only fills a missing date.
    s_end = s_idx if s_idx is not None else (now_index if subject_current else None)
    h_end = h_idx if h_idx is not None else (now_index if holder_current else None)
    if s_end is None or h_end is None:
        return (
            VERDICT_UNKNOWN,
            "phone tenure dates are incomplete (subject last reported "
            f"{format_month_index(s_idx) or 'unknown'}, holder last "
            f"reported {format_month_index(h_idx) or 'unknown'})",
        )
    gap = abs(s_end - h_end)
    if gap <= PHONE_OVERLAP_WINDOW_MONTHS:
        return (
            VERDICT_OVERLAP,
            f"both associations with the number were reported within "
            f"{gap} month(s) (subject {format_month_index(s_end)}, "
            f"holder {format_month_index(h_end)})",
        )
    earlier, later = (
        ("subject", "holder") if s_end < h_end else ("holder", "subject")
    )
    return (
        VERDICT_NO_OVERLAP,
        f"the number changed hands: the {earlier} association ends "
        f"{format_month_index(min(s_end, h_end))}, {gap} months before "
        f"the {later} association ({format_month_index(max(s_end, h_end))})",
    )


def residence_overlap_verdict(
    subject_periods: List[Tuple[str, Period]],
    holder_periods: List[Tuple[str, Period]],
    now_index: Optional[int] = None,
) -> Tuple[str, str]:
    """Verdict on shared-place residence timing.

    Args:
        subject_periods: ``(place_key, Period)`` pairs for the subject.
        holder_periods: ``(place_key, Period)`` pairs for the holder.

    Returns:
        ``(verdict, basis)``: overlap when any shared place's periods
        intersect, no_overlap when every shared place is proven
        disjoint, unknown when shared places exist but timing is
        incomplete, and no_overlap with a "no shared place" basis
        when the two share no place at all.
    """
    subject_by_place: Dict[str, List[Period]] = {}
    for place, period in subject_periods:
        if place:
            subject_by_place.setdefault(place, []).append(period)
    shared: List[str] = []
    saw_unknown = False
    overlaps: List[Tuple[int, str, Period, Period]] = []
    for place, h_period in holder_periods:
        if place not in subject_by_place:
            continue
        if place not in shared:
            shared.append(place)
        for s_period in subject_by_place[place]:
            verdict = periods_overlap(s_period, h_period, now_index)
            if verdict == VERDICT_OVERLAP:
                # Prefer the most specific pair (both starts known,
                # bounded ends) so the basis cites concrete dates
                # instead of "? to present".
                specificity = (
                    (2 if s_period.start is not None else 0)
                    + (2 if h_period.start is not None else 0)
                    + (1 if s_period.end is not None else 0)
                    + (1 if h_period.end is not None else 0)
                )
                overlaps.append((specificity, place, s_period, h_period))
            if verdict == VERDICT_UNKNOWN:
                saw_unknown = True
    if overlaps:
        overlaps.sort(key=lambda item: item[0], reverse=True)
        _, place, s_period, h_period = overlaps[0]
        return (
            VERDICT_OVERLAP,
            f"both lived in {place} during overlapping periods "
            f"(subject {s_period.describe()}, holder "
            f"{h_period.describe()})",
        )
    if not shared:
        return (VERDICT_NO_OVERLAP, "no shared place of residence")
    if saw_unknown:
        return (
            VERDICT_UNKNOWN,
            f"shared place(s) {', '.join(sorted(shared))} but residence "
            "periods are incomplete",
        )
    return (
        VERDICT_NO_OVERLAP,
        f"shared place(s) {', '.join(sorted(shared))} but residence "
        "periods do not overlap",
    )


def holder_verdict(
    phone_verdict: str,
    phone_basis: str,
    residence_verdict: str,
    residence_basis: str,
    direct_reasons: Optional[List[str]] = None,
) -> Dict[str, str]:
    """Combine temporal evidence into one holder relevance verdict.

    Direct evidence (the holder appears among the subject's known
    relatives/associates, or the subject appears in the holder's
    relatives) outweighs timing: a relative who later took over the
    family number is still a relative. Otherwise any temporal
    overlap makes the holder relevant; proven disjointness on every
    axis makes them a non-overlapping holder; anything else is
    unknown and goes to review.

    Returns:
        ``{"verdict": ..., "basis": ...}`` for storage on the holder
        node and its edges.
    """
    reasons = [r for r in (direct_reasons or []) if r]
    if reasons:
        return {
            "verdict": VERDICT_OVERLAP,
            "basis": "direct evidence: " + "; ".join(reasons),
        }
    if VERDICT_OVERLAP in (phone_verdict, residence_verdict):
        basis = phone_basis if phone_verdict == VERDICT_OVERLAP else residence_basis
        return {"verdict": VERDICT_OVERLAP, "basis": basis}
    if phone_verdict == VERDICT_NO_OVERLAP and residence_verdict == VERDICT_NO_OVERLAP:
        return {
            "verdict": VERDICT_NO_OVERLAP,
            "basis": f"{phone_basis}; {residence_basis}",
        }
    unknown_bits = []
    if phone_verdict == VERDICT_UNKNOWN:
        unknown_bits.append(phone_basis)
    if residence_verdict == VERDICT_UNKNOWN:
        unknown_bits.append(residence_basis)
    if phone_verdict == VERDICT_NO_OVERLAP:
        unknown_bits.append(phone_basis)
    if residence_verdict == VERDICT_NO_OVERLAP:
        unknown_bits.append(residence_basis)
    return {
        "verdict": VERDICT_UNKNOWN,
        "basis": "; ".join(unknown_bits) or "insufficient temporal data",
    }
