"""Run ledger: which (enricher, target) pairs have executed.

Mat's rule (2026-12-07, Track H1): NOTHING ever re-runs against
the same node. An (enricher, canonical target) pair with ANY
execution record — succeeded, failed, incomplete, cancelled,
running, or queued — is settled forever. There is no
input-fingerprint re-eligibility, no prerequisite
re-qualification, and no investigator force override through
launch paths. The single exception is an investigator-initiated
retry of a FAILED job (see the retry endpoint); the pair stays
settled for the AI and for next-step generation either way.

Track J3 exception (Mat, 2026-12-07): a NEW surname variant on
a subject is new input. Name-searching enrichers (people
search, court/marriage/memorial name search, dorks, email
permutations) become re-eligible for that subject when the
subject's surname-variant set gains a surname no prior run of
that pair searched, with the reason recorded ("new surname
variant: Strickland"). Identical inputs — same variant set —
stay blocked exactly as H1 requires. The variant set each run
searched is stamped in the job's input summaries
(``surname_variants`` kind), so re-eligibility is computed
from recorded inputs, never assumed.

This supersedes the Track G design (2026-12-02), under which
changed inputs re-eligible a run and blocked pairs surfaced as
prerequisite steps that later unlocked a re-run.

The ledger is derived from enrichment jobs — no new table. Each
(enricher, canonical target) pair with at least one job resolves
to ``executed`` and carries the latest job's status, run time,
and id. A pair with no ledger entry has never executed and is
free to run.

Targets are canonicalized through merge history (``merged_from``
on the canonical node), so a run against a since-merged duplicate
still settles the surviving node — merges never orphan settled
state.

Input-fingerprint helpers remain for provenance (jobs still stamp
the anchor set they consumed); fingerprints affect eligibility
only through the J3 surname-variant rule above.

Graph shape (plain dicts, uuid-keyed), matching
``enrichment_phasing``:

- ``nodes``: ``{uuid: {"label": str, "type": str, "props": dict}}``
- ``edges``: list of ``{"source": uuid, "target": uuid,
  "label": str, "props": dict}``
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

STATE_EXECUTED = "executed"
STATE_NEVER_EXECUTED = "never_executed"

#: Job statuses that settle a pair. Every recorded status settles;
#: the set is documentary — ``build_ledger`` counts any job row.
EXECUTED_STATUSES = frozenset({
    "queued", "running", "succeeded", "completed",
    "failed", "incomplete", "cancelled", "pending",
})

_IDENTIFIER_TYPES = frozenset({"phone", "email", "username", "socialaccount"})
_LINK_KIND_BY_TYPE = {
    "phone": "phones",
    "email": "emails",
    "username": "usernames",
    "socialaccount": "usernames",
    "location": "addresses",
}

#: Enrichers that search by person name and therefore re-eligible
#: under Track J3 when a subject gains a surname variant no prior
#: run searched. Everything else stays settled forever (H1).
NAME_SEARCHING_ENRICHERS = frozenset({
    # People-search family (variant pooling, Track J2).
    "individual_to_tps",
    "individual_to_thatsthem",
    "individual_to_anywho",
    "individual_to_idcrawl",
    "individual_to_ftn",
    "individual_to_nuwber",
    "individual_to_fastpeoplesearch",
    # Court / marriage / memorial name search.
    "individual_to_mycase",
    "individual_to_imll",
    "individual_to_indiana_voter",
    "individual_to_judyrecords",
    "individual_to_findagrave",
    "individual_to_legacy",
    # Name-derived generators.
    "individual_to_dorks",
    "individual_to_email_permutations",
    # Other name searches (variant-aware since Track J).
    "individual_to_registries",
    "individual_to_beacon",
    "individual_to_indiana_parcel",
})


def _enum_value(value: Any) -> str:
    """String value of an enum-or-string field, lowercased."""
    return str(getattr(value, "value", value) or "").strip().lower()


def _parse_json(value: Any) -> Any:
    """Parse a JSON-string prop; pass through non-strings."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _as_list(value: Any) -> List[Any]:
    """Coerce a prop value (list, JSON string, scalar) to a list."""
    parsed = _parse_json(value)
    if parsed is None or parsed == "":
        return []
    if isinstance(parsed, list):
        return parsed
    return [parsed]


def _norm_text(value: Any) -> str:
    """Normalize free text for fingerprinting (lower, alnum, spaces)."""
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())
    return re.sub(r"\s+", " ", text).strip()


def _norm_phone(value: Any) -> str:
    """Normalize a phone value to its last ten digits."""
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-10:] if len(digits) >= 10 else digits


def _norm_email(value: Any) -> str:
    """Normalize an email value (lowercased, stripped)."""
    return str(value or "").strip().lower()


def _surname_key(value: Any) -> str:
    """Normalized surname comparison key (last alphabetic token)."""
    tokens = re.findall(r"[a-z]+", str(value or "").lower())
    return tokens[-1] if tokens else ""


def surname_variants_of(props: Dict[str, Any]) -> Dict[str, str]:
    """{surname_key: display surname} variants on one node's props.

    Unions the ``name_variants`` prop, the flat
    ``alternate_surnames`` prop, and seed-anchor variants. The
    primary surname (last_name / full_name tail) is never a
    variant. Display form prefers the stored variant surname.
    """
    primary_key = _surname_key(props.get("last_name"))
    if not primary_key:
        primary_key = _surname_key(props.get("full_name"))
    variants: Dict[str, str] = {}

    def _absorb(raw: Any) -> None:
        for item in _as_list(raw):
            if isinstance(item, dict):
                surname = str(
                    item.get("surname") or item.get("last_name") or ""
                ).strip()
                key = str(item.get("surname_key") or "") or _surname_key(surname)
            else:
                surname = str(item or "").strip()
                key = _surname_key(surname)
            if not key or (primary_key and key == primary_key):
                continue
            display = surname or key.title()
            if key not in variants or len(display) > len(variants[key]):
                variants[key] = display

    _absorb(props.get("name_variants"))
    _absorb(props.get("alternate_surnames"))
    anchors = _parse_json(props.get("seed_anchors"))
    if isinstance(anchors, dict):
        _absorb(anchors.get("name_variants"))
        _absorb(anchors.get("alternate_surnames"))
    return variants


def _birth_year(props: Dict[str, Any]) -> str:
    """Four-digit birth year from birth_date/birth_year props, or ''."""
    for key in ("birth_date", "birth_year", "dob"):
        match = re.match(r"^(\d{4})", str(props.get(key) or "").strip())
        if match:
            return match.group(1)
    return ""


def _parse_time(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp into an aware datetime, or None."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _job_time(job: Any) -> Optional[datetime]:
    """Best available timestamp for ordering one job's recency."""
    for attr in (
        "completed_at", "finished_at", "started_at",
        "updated_at", "created_at",
    ):
        parsed = _parse_time(getattr(job, attr, None))
        if parsed is not None:
            return parsed
    return None


def _job_outcome(job: Any) -> Dict[str, Any]:
    """The job's outcome dict ({} when absent or malformed)."""
    outcome = getattr(job, "outcome", None)
    return outcome if isinstance(outcome, dict) else {}


# --- Canonical targets ------------------------------------------------------


def canonical_uuid_map(nodes: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Map merged-away node uuids to their canonical survivor.

    Reads ``merged_from`` entries on surviving nodes (written by
    merge execution), so job history recorded against a duplicate
    still counts for the canonical node.

    Args:
        nodes: uuid -> {label, type, props}.

    Returns:
        {alias_uuid: canonical_uuid} for every merged duplicate.
    """
    aliases: Dict[str, str] = {}
    for uuid_, node in nodes.items():
        merged_from = _as_list((node.get("props") or {}).get("merged_from"))
        for entry in merged_from:
            if isinstance(entry, dict) and entry.get("uuid"):
                aliases[str(entry["uuid"])] = uuid_
    return aliases


def resolve_canonical(uuid_: str, aliases: Dict[str, str]) -> str:
    """Follow the merge alias chain to the surviving uuid."""
    seen: Set[str] = set()
    current = str(uuid_ or "")
    while current in aliases and current not in seen:
        seen.add(current)
        current = aliases[current]
    return current


# --- Input fingerprints (provenance only) ------------------------------------
#
# Jobs stamp the anchor set they consumed (outcome.input_fingerprints)
# so a run's inputs stay auditable. Since Track H1 the fingerprint
# never re-eligibles a pair: executed is executed.


def _adjacent_labels(
    target_uuid: str,
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Dict[str, List[str]]:
    """Linked-entity labels by input kind for one target node."""
    kinds: Dict[str, Set[str]] = {}
    for edge in edges:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if target_uuid not in (source, target):
            continue
        other = target if source == target_uuid else source
        node = nodes.get(other) or {}
        node_type = str(node.get("type") or "").lower()
        label = str(node.get("label") or "")
        kind = _LINK_KIND_BY_TYPE.get(node_type)
        if kind == "phones":
            kinds.setdefault(kind, set()).add(_norm_phone(label))
        elif kind == "emails":
            kinds.setdefault(kind, set()).add(_norm_email(label))
        elif kind in ("usernames", "addresses"):
            kinds.setdefault(kind, set()).add(_norm_text(label))
        elif node_type == "individual":
            kinds.setdefault("people", set()).add(other)
        elif node_type:
            kinds.setdefault("links", set()).add(f"{node_type}:{other}")
    return {kind: sorted(v for v in values if v) for kind, values in kinds.items()}


def input_summary(
    target_uuid: str,
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Dict[str, List[str]]:
    """Normalized input values an enricher would consume for a target.

    For people this is the anchor set (names, birth, identifiers,
    addresses, seed anchors); for identifier/location entities it
    is the value itself plus linked owners. Volatile fields
    (collected_at, sources) are excluded so an unchanged graph
    yields a stable fingerprint.

    Args:
        target_uuid: Canonical target node uuid.
        nodes: uuid -> {label, type, props}.
        edges: Uuid-keyed edge dicts.

    Returns:
        {kind: [normalized values]} with empty kinds omitted.
    """
    node = nodes.get(target_uuid) or {}
    props = node.get("props") or {}
    node_type = str(node.get("type") or "").lower()
    summary: Dict[str, Set[str]] = {}

    def add(kind: str, value: str) -> None:
        if value:
            summary.setdefault(kind, set()).add(value)

    if node_type == "individual":
        add("names", _norm_text(props.get("full_name") or node.get("label")))
        first = _norm_text(props.get("first_name"))
        last = _norm_text(props.get("last_name"))
        if first or last:
            add("names", f"{first} {last}".strip())
        for alias in _as_list(props.get("aliases")):
            add("names", _norm_text(alias))
        # Track J: the surname-variant set is an input kind of
        # its own — jobs stamp which variants they searched, and
        # a later variant outside that set re-eligibles
        # name-searching pairs (J3).
        for key in surname_variants_of(props):
            add("surname_variants", key)
        add("birth", _birth_year(props))
        for key in ("phones", "phone"):
            for value in _as_list(props.get(key)):
                add("phones", _norm_phone(value))
        for key in ("emails", "email"):
            for value in _as_list(props.get(key)):
                add("emails", _norm_email(value))
        for key in ("usernames", "username"):
            for value in _as_list(props.get(key)):
                add("usernames", _norm_text(value))
        for key in ("current_address", "address", "addresses"):
            for value in _as_list(props.get(key)):
                add("addresses", _norm_text(value))
        anchors = _parse_json(props.get("seed_anchors"))
        if isinstance(anchors, dict):
            for value in _as_list(anchors.get("known_addresses")):
                add("addresses", _norm_text(value))
            for value in _as_list(anchors.get("prior_cities")):
                add("cities", _norm_text(value))
            for value in _as_list(anchors.get("employment")):
                add("employment", _norm_text(value))
            add("names", _norm_text(anchors.get("middle_name")))
        add("employment", _norm_text(props.get("employer")))
    else:
        value = (
            props.get("value") or props.get("phone") or props.get("email")
            or props.get("username") or props.get("url") or node.get("label")
        )
        if node_type == "phone":
            add("phones", _norm_phone(value))
        elif node_type == "email":
            add("emails", _norm_email(value))
        else:
            add("values", _norm_text(value))

    for kind, values in _adjacent_labels(target_uuid, nodes, edges).items():
        for value in values:
            add(kind, value)

    return {
        kind: sorted(values)
        for kind, values in sorted(summary.items()) if values
    }


def fingerprint_of(summary: Dict[str, List[str]]) -> str:
    """Stable hash of an input summary."""
    payload = json.dumps(summary, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def current_fingerprint(
    target_uuid: str,
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Tuple[str, Dict[str, List[str]]]:
    """(fingerprint, summary) for a target's current inputs."""
    summary = input_summary(target_uuid, nodes, edges)
    return fingerprint_of(summary), summary


def summary_diff(
    old: Dict[str, List[str]], new: Dict[str, List[str]]
) -> List[str]:
    """Human-readable input changes between two summaries.

    Returns:
        Phrases like "new email jdoe@example.com" for values
        present in ``new`` but not ``old`` (people/links kinds
        are reported by count, since uuids are not readable).
    """
    singular = {
        "phones": "phone", "emails": "email", "usernames": "username",
        "addresses": "address", "names": "name variant",
        "cities": "city", "employment": "employer", "birth": "birth data",
        "values": "value",
    }
    changes: List[str] = []
    for kind in sorted(set(old) | set(new)):
        added = [v for v in new.get(kind, []) if v not in old.get(kind, [])]
        if not added:
            continue
        if kind in ("people", "links"):
            changes.append(f"{len(added)} new linked entit"
                           f"{'y' if len(added) == 1 else 'ies'}")
            continue
        if kind == "surname_variants":
            shown = ", ".join(v.title() for v in added[:3])
            noun = "surname variant" if len(added) == 1 else "surname variants"
            changes.append(f"new {noun}: {shown}")
            continue
        noun = singular.get(kind, kind)
        shown = ", ".join(added[:3])
        changes.append(f"new {noun} {shown}")
    return changes


# --- Ledger ------------------------------------------------------------------


@dataclass
class LedgerEntry:
    """Settled verdict for one (enricher, canonical target) pair.

    An entry exists only for executed pairs; absence from the
    ledger means never executed. ``last_*`` fields describe the
    most recent job for the pair (a user retry of a failed job
    becomes the latest job; the pair stays executed throughout).
    """

    enricher: str
    target_uuid: str
    state: str = STATE_EXECUTED
    last_job_id: Optional[str] = None
    last_status: str = ""
    last_run_at: Optional[str] = None
    fingerprint: Optional[str] = None
    unchecked_sources: List[str] = field(default_factory=list)
    run_count: int = 0
    #: Surname-variant keys (lowercase) any prior run of this
    #: pair searched, from stamped input summaries. Pre-J3 jobs
    #: stamped none — they searched the primary surname only.
    searched_surname_variants: Set[str] = field(default_factory=set)

    @property
    def finished_at(self) -> Optional[str]:
        """Alias of ``last_run_at`` (pre-H1 field name)."""
        return self.last_run_at

    @property
    def retryable(self) -> bool:
        """True when the latest job failed (investigator retry only)."""
        return self.last_status == "failed"

    def to_dict(self) -> Dict[str, Any]:
        """JSON-safe view for API/chat payloads."""
        return {
            "enricher": self.enricher,
            "target_uuid": self.target_uuid,
            "state": self.state,
            "last_job_id": self.last_job_id,
            "job_id": self.last_job_id,
            "last_status": self.last_status,
            "last_run_at": self.last_run_at,
            "finished_at": self.last_run_at,
            "retryable": self.retryable,
            "unchecked_sources": list(self.unchecked_sources),
            "run_count": self.run_count,
            "searched_surname_variants": sorted(
                self.searched_surname_variants
            ),
        }

    def refusal_payload(self) -> Dict[str, Any]:
        """The ``already_executed`` refusal for one launch attempt."""
        return {
            "status": "already_executed",
            "enricher": self.enricher,
            "target_uuid": self.target_uuid,
            "last_status": self.last_status,
            "last_run_at": self.last_run_at,
            "job_id": self.last_job_id,
            "run_count": self.run_count,
            "retryable": self.retryable,
        }


def build_ledger(
    jobs: Iterable[Any],
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Dict[Tuple[str, str], LedgerEntry]:
    """Build the run ledger from job history.

    Every job settles each of its (enricher, canonical target)
    pairs, whatever its status — succeeded, failed, incomplete,
    cancelled, running, or queued. The latest job per pair (by
    completion/start/creation time, then input order) supplies
    ``last_status`` / ``last_run_at`` / ``last_job_id``.

    Args:
        jobs: Enrichment job objects (any order) exposing
            enricher_name, status, target_node_uuids, outcome,
            and timestamp fields.
        nodes: uuid -> {label, type, props} for the sketch
            (merge aliases are read from ``merged_from``).
        edges: Uuid-keyed edge dicts (unused since H1; kept for
            call-site compatibility).

    Returns:
        {(enricher, canonical_target_uuid): LedgerEntry} for
        every pair with at least one job.
    """
    del edges  # eligibility no longer reads the graph (H1)
    aliases = canonical_uuid_map(nodes)
    by_pair: Dict[Tuple[str, str], List[Tuple[int, Any]]] = {}
    for index, job in enumerate(jobs):
        enricher = str(getattr(job, "enricher_name", "") or "")
        if not enricher:
            continue
        for target in getattr(job, "target_node_uuids", None) or []:
            if not target:
                continue
            canonical = resolve_canonical(str(target), aliases)
            by_pair.setdefault((enricher, canonical), []).append((index, job))

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    ledger: Dict[Tuple[str, str], LedgerEntry] = {}
    for (enricher, target), pair_jobs in by_pair.items():
        ordered = sorted(
            pair_jobs,
            key=lambda item: (_job_time(item[1]) or epoch, item[0]),
        )
        _index, latest = ordered[-1]
        outcome = _job_outcome(latest)
        per_target_fp = outcome.get("input_fingerprints")
        fingerprint = (
            str(
                (per_target_fp or {}).get(target)
                or outcome.get("input_fingerprint")
                or ""
            )
            or None
        )
        last_time = _job_time(latest)
        searched_variants: Set[str] = set()
        for _job_index, pair_job in ordered:
            summaries = _job_outcome(pair_job).get("input_summaries")
            if not isinstance(summaries, dict):
                continue
            for uuid_key, summary in summaries.items():
                if resolve_canonical(str(uuid_key), aliases) != target:
                    continue
                if isinstance(summary, dict):
                    for value in summary.get("surname_variants") or []:
                        key = _surname_key(value)
                        if key:
                            searched_variants.add(key)
        ledger[(enricher, target)] = LedgerEntry(
            enricher=enricher,
            target_uuid=target,
            state=STATE_EXECUTED,
            last_job_id=str(getattr(latest, "id", "") or "") or None,
            last_status=_enum_value(getattr(latest, "status", "")),
            last_run_at=last_time.isoformat() if last_time else None,
            fingerprint=fingerprint,
            unchecked_sources=[
                str(s) for s in (outcome.get("sources_unchecked") or [])
            ],
            run_count=len(ordered),
            searched_surname_variants=searched_variants,
        )
    return ledger


def ledger_entry(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    enricher: str,
    target_uuid: str,
    aliases: Optional[Dict[str, str]] = None,
) -> Optional[LedgerEntry]:
    """Ledger entry for one pair (None when never executed)."""
    canonical = resolve_canonical(target_uuid, aliases or {})
    return ledger.get((enricher, canonical))


def is_executed(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    enricher: str,
    target_uuid: str,
    aliases: Optional[Dict[str, str]] = None,
) -> bool:
    """True when the pair has any execution record."""
    return ledger_entry(ledger, enricher, target_uuid, aliases) is not None


def variant_reeligibility(
    entry: Optional[LedgerEntry],
    nodes: Dict[str, Dict[str, Any]],
) -> Optional[Tuple[List[str], str]]:
    """Track J3 re-eligibility of one executed pair, or None.

    A name-searching pair is re-eligible when the target's
    current surname-variant set contains a surname no prior run
    of the pair searched. Returns (new surname display names,
    reason) with reason like "new surname variant: Strickland".
    Non-name-searching enrichers and unchanged variant sets
    return None — the pair stays settled (H1).
    """
    if entry is None:
        return None
    enricher = str(getattr(entry, "enricher", "") or "")
    if enricher not in NAME_SEARCHING_ENRICHERS:
        return None
    node = nodes.get(str(getattr(entry, "target_uuid", "") or "")) or {}
    if str(node.get("type") or "").lower() != "individual":
        return None
    current = surname_variants_of(node.get("props") or {})
    searched = getattr(entry, "searched_surname_variants", None) or ()
    new_keys = sorted(set(current) - set(searched))
    if not new_keys:
        return None
    displays = [current[key] for key in new_keys]
    noun = "surname variant" if len(displays) == 1 else "surname variants"
    reason = f"new {noun}: {', '.join(displays)}"
    return displays, reason


def reeligible_pairs(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    nodes: Dict[str, Dict[str, Any]],
) -> Dict[Tuple[str, str], str]:
    """{(enricher, target): reason} for every J3 re-eligible pair."""
    out: Dict[Tuple[str, str], str] = {}
    for pair, entry in ledger.items():
        found = variant_reeligibility(entry, nodes)
        if found is not None:
            out[pair] = found[1]
    return out


def executed_pairs(
    ledger: Dict[Tuple[str, str], LedgerEntry],
) -> Set[Tuple[str, str]]:
    """The settled (enricher, canonical target) pair set."""
    return set(ledger.keys())


def executed_summary(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    nodes: Dict[str, Dict[str, Any]],
    limit: int = 60,
) -> List[Dict[str, Any]]:
    """Compact executed-pair list for LLM context and chat results.

    Every entry is settled forever: the model must not call any
    of these tools on these targets again. Failed pairs carry
    ``retryable: true`` — retry is investigator-only (UI), never
    a chat action. The one exception (Track J3): pairs carrying
    ``reeligible_reason`` ("new surname variant: X") may be run
    again — the rerun searches the new surname.
    """
    summary: List[Dict[str, Any]] = []
    for (enricher, target), entry in sorted(ledger.items()):
        label = str((nodes.get(target) or {}).get("label") or target)
        row: Dict[str, Any] = {
            "enricher": enricher,
            "target": label,
            "target_uuid": target,
            "state": STATE_EXECUTED,
            "last_status": entry.last_status,
            "last_run_at": entry.last_run_at,
            "job_id": entry.last_job_id,
            "run_count": entry.run_count,
            "retryable": entry.retryable,
        }
        found = variant_reeligibility(entry, nodes)
        if found is not None:
            row["reeligible"] = True
            row["reeligible_reason"] = found[1]
            row["new_surname_variants"] = found[0]
        summary.append(row)
        if len(summary) >= limit:
            break
    return summary


def already_run_summary(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    nodes: Dict[str, Dict[str, Any]],
    limit: int = 60,
) -> List[Dict[str, Any]]:
    """Back-compat alias of :func:`executed_summary`."""
    return executed_summary(ledger, nodes, limit=limit)
