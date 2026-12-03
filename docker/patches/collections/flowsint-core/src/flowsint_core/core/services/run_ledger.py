"""Run ledger: which (enricher, target) pairs are done, blocked, or re-eligible.

Mat's rule (2026-12-02): a tool that has run on a person must not
be called again by the LLM, and next steps must change after runs.
Re-running is justified only when the inputs changed since the
last run (a new identifier, address, name variant, or link), or
when the investigator forces it.

The ledger is derived from enrichment jobs — no new table. Each
(enricher, canonical target) pair resolves to one state:

- ``done``: a terminal run checked its sources (succeeded, or
  incomplete with every source checked/exhausted) and the inputs
  have not changed since. Never re-suggested.
- ``rerun``: done before, but inputs changed since the last run.
  Re-eligible with a stated justification ("new email found
  since last run").
- ``blocked``: the last run ended incomplete with unchecked
  sources and a named prerequisite has not run yet. The step
  surfaces as its prerequisite, with the blocking reason stated.
- ``failed``: the last run failed; eligible only as a retry.
- ``active``: a run is queued or running.
- ``eligible``: never run (or cancelled); free to run.

Targets are canonicalized through merge history (``merged_from``
on the canonical node), so a run against a since-merged duplicate
still counts for the surviving node.

Input fingerprints hash the anchor set an enricher consumes:
names, birth data, phones, emails, usernames, addresses, seed
anchors, and linked-entity labels. Jobs stamped with a
fingerprint (``outcome.input_fingerprint``) compare directly;
older jobs fall back to "a linked identifier/address node was
collected after the job finished" as the change signal.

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

STATE_DONE = "done"
STATE_RERUN = "rerun"
STATE_BLOCKED = "blocked"
STATE_FAILED = "failed"
STATE_ACTIVE = "active"
STATE_ELIGIBLE = "eligible"

_ACTIVE_STATUSES = frozenset({"queued", "running"})
_SUCCESS_STATUSES = frozenset({"succeeded", "completed"})

_IDENTIFIER_TYPES = frozenset({"phone", "email", "username", "socialaccount"})
_LINK_KIND_BY_TYPE = {
    "phone": "phones",
    "email": "emails",
    "username": "usernames",
    "socialaccount": "usernames",
    "location": "addresses",
}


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


def _job_finished_at(job: Any) -> Optional[datetime]:
    """Best available finish timestamp for one job."""
    for attr in ("finished_at", "completed_at", "updated_at", "created_at"):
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


# --- Input fingerprints ------------------------------------------------------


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
        noun = singular.get(kind, kind)
        shown = ", ".join(added[:3])
        changes.append(f"new {noun} {shown}")
    return changes


# --- Ledger ------------------------------------------------------------------


@dataclass
class LedgerEntry:
    """Ledger verdict for one (enricher, canonical target) pair."""

    enricher: str
    target_uuid: str
    state: str = STATE_ELIGIBLE
    last_job_id: Optional[str] = None
    last_status: str = ""
    finished_at: Optional[str] = None
    fingerprint: Optional[str] = None
    rerun_justification: Optional[str] = None
    blocking: Optional[str] = None
    unchecked_sources: List[str] = field(default_factory=list)
    run_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """JSON-safe view for API/chat payloads."""
        return {
            "enricher": self.enricher,
            "target_uuid": self.target_uuid,
            "state": self.state,
            "last_job_id": self.last_job_id,
            "last_status": self.last_status,
            "finished_at": self.finished_at,
            "rerun_justification": self.rerun_justification,
            "blocking": self.blocking,
            "unchecked_sources": list(self.unchecked_sources),
            "run_count": self.run_count,
        }


def _new_identifier_since(
    target_uuid: str,
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    since: Optional[datetime],
) -> Optional[str]:
    """First linked identifier/address collected after ``since``.

    Historical fallback for jobs without a stamped fingerprint:
    a linked Phone/Email/Username/Location node whose
    ``collected_at`` postdates the job means the enricher would
    see new inputs today.
    """
    if since is None:
        return None
    linked: Set[str] = set()
    for edge in edges:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if target_uuid in (source, target):
            linked.add(target if source == target_uuid else source)
    for uuid_ in sorted(linked):
        node = nodes.get(uuid_) or {}
        if str(node.get("type") or "").lower() not in (
            _IDENTIFIER_TYPES | {"location"}
        ):
            continue
        collected = _parse_time((node.get("props") or {}).get("collected_at"))
        if collected is not None and collected > since:
            label = str(node.get("label") or uuid_)
            return f"new {node.get('type')} {label} found since last run"
    return None


def build_ledger(
    jobs: Iterable[Any],
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Dict[Tuple[str, str], LedgerEntry]:
    """Build the run ledger from job history + current graph state.

    Args:
        jobs: Enrichment job objects (any order) exposing
            enricher_name, status, target_node_uuids, outcome,
            and timestamp fields.
        nodes: uuid -> {label, type, props} for the sketch.
        edges: Uuid-keyed edge dicts.

    Returns:
        {(enricher, canonical_target_uuid): LedgerEntry} for
        every pair with at least one job.
    """
    aliases = canonical_uuid_map(nodes)
    by_pair: Dict[Tuple[str, str], List[Any]] = {}
    for job in jobs:
        enricher = str(getattr(job, "enricher_name", "") or "")
        if not enricher:
            continue
        for target in getattr(job, "target_node_uuids", None) or []:
            canonical = resolve_canonical(str(target), aliases)
            by_pair.setdefault((enricher, canonical), []).append(job)

    ledger: Dict[Tuple[str, str], LedgerEntry] = {}
    # First pass: raw terminal state per pair (prerequisite
    # exhaustion needs other pairs' states, resolved second).
    raw: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for (enricher, target), pair_jobs in by_pair.items():
        pair_jobs_sorted = sorted(
            pair_jobs,
            key=lambda j: _job_finished_at(j) or datetime.min.replace(
                tzinfo=timezone.utc
            ),
        )
        active = [
            j for j in pair_jobs_sorted
            if _enum_value(getattr(j, "status", "")) in _ACTIVE_STATUSES
        ]
        terminal = [
            j for j in pair_jobs_sorted
            if _enum_value(getattr(j, "status", "")) not in _ACTIVE_STATUSES
        ]
        latest = terminal[-1] if terminal else None
        raw[(enricher, target)] = {
            "active": active[-1] if active else None,
            "latest": latest,
            "run_count": len(pair_jobs_sorted),
        }

    def pair_done(enricher: str, target: str) -> bool:
        """True when a pair's latest terminal run checked its sources."""
        info = raw.get((enricher, target))
        if not info or info["latest"] is None:
            return False
        status = _enum_value(getattr(info["latest"], "status", ""))
        if status in _SUCCESS_STATUSES:
            return True
        if status != "incomplete":
            return False
        outcome = _job_outcome(info["latest"])
        if outcome.get("ledger_exhausted"):
            return True
        unchecked = [
            str(s) for s in (outcome.get("sources_unchecked") or [])
        ]
        prerequisites = [
            str(p) for p in (outcome.get("suggested_prerequisites") or [])
        ]
        if not unchecked and not prerequisites:
            # Ran cleanly, checked everything it could (includes
            # leads-only/no-match outcomes): exhausted.
            return True
        if not prerequisites:
            # Unchecked sources but nothing named that could
            # unlock them: re-running the same inputs cannot
            # change the outcome.
            return True
        finished = _job_finished_at(info["latest"])
        for prereq in prerequisites:
            prereq_info = raw.get((prereq, target))
            if not prereq_info or prereq_info["latest"] is None:
                return False
            if not pair_done(prereq, target):
                return False
            prereq_finished = _job_finished_at(prereq_info["latest"])
            if (
                finished is not None and prereq_finished is not None
                and prereq_finished > finished
            ):
                # Prerequisite completed after this run: the
                # original deserves one re-run (handled by the
                # workflow chain / rerun state), not exhaustion.
                return False
        return True

    for (enricher, target), info in raw.items():
        entry = LedgerEntry(enricher=enricher, target_uuid=target)
        entry.run_count = info["run_count"]
        latest = info["latest"]
        if info["active"] is not None:
            entry.state = STATE_ACTIVE
            entry.last_job_id = str(getattr(info["active"], "id", "") or "")
            entry.last_status = _enum_value(
                getattr(info["active"], "status", "")
            )
            ledger[(enricher, target)] = entry
            continue
        if latest is None:
            ledger[(enricher, target)] = entry
            continue
        entry.last_job_id = str(getattr(latest, "id", "") or "")
        entry.last_status = _enum_value(getattr(latest, "status", ""))
        finished = _job_finished_at(latest)
        entry.finished_at = finished.isoformat() if finished else None
        outcome = _job_outcome(latest)
        per_target_fp = outcome.get("input_fingerprints")
        entry.fingerprint = (
            str(
                (per_target_fp or {}).get(target)
                or outcome.get("input_fingerprint")
                or ""
            )
            or None
        )
        entry.unchecked_sources = [
            str(s) for s in (outcome.get("sources_unchecked") or [])
        ]

        if entry.last_status == "failed":
            entry.state = STATE_FAILED
            ledger[(enricher, target)] = entry
            continue
        if entry.last_status == "cancelled":
            entry.state = STATE_ELIGIBLE
            ledger[(enricher, target)] = entry
            continue
        if entry.last_status == "incomplete" and not pair_done(enricher, target):
            prerequisites = [
                str(p)
                for p in (outcome.get("suggested_prerequisites") or [])
            ]
            pending = [
                p for p in prerequisites if not pair_done(p, target)
            ]
            rerun_after_prereq = any(
                (
                    _job_finished_at(raw[(p, target)]["latest"]) or finished
                ) > finished
                for p in prerequisites
                if (p, target) in raw and raw[(p, target)]["latest"] is not None
                and finished is not None
            )
            if pending:
                entry.state = STATE_BLOCKED
                unchecked_text = (
                    ", ".join(entry.unchecked_sources[:4])
                    or "some sources"
                )
                entry.blocking = (
                    f"{enricher} could not check {unchecked_text}; "
                    f"run {', '.join(pending)} first."
                )
                ledger[(enricher, target)] = entry
                continue
            if rerun_after_prereq:
                # A prerequisite finishing later only justifies a
                # re-run when it actually changed the inputs. With
                # a stamped fingerprint, unchanged inputs mean the
                # unchecked sources are exhausted, not pending.
                if entry.fingerprint and target in nodes:
                    current_fp, _summary = current_fingerprint(
                        target, nodes, edges
                    )
                    if current_fp == entry.fingerprint:
                        entry.state = STATE_DONE
                        ledger[(enricher, target)] = entry
                        continue
                entry.state = STATE_RERUN
                entry.rerun_justification = (
                    "prerequisite completed since last run; "
                    "unchecked sources can now be attempted"
                )
                ledger[(enricher, target)] = entry
                continue
            entry.state = STATE_DONE
            ledger[(enricher, target)] = entry
            continue

        # Terminal and sources checked: done unless inputs changed.
        entry.state = STATE_DONE
        if target in nodes:
            current_fp, current_summary = current_fingerprint(
                target, nodes, edges
            )
            if entry.fingerprint:
                if current_fp != entry.fingerprint:
                    per_target_summary = outcome.get("input_summaries")
                    old_summary = (
                        (per_target_summary or {}).get(target)
                        or outcome.get("input_summary")
                    )
                    changes = summary_diff(
                        old_summary if isinstance(old_summary, dict) else {},
                        current_summary,
                    )
                    entry.state = STATE_RERUN
                    entry.rerun_justification = (
                        "; ".join(changes)
                        or "inputs changed since last run"
                    )
            else:
                justification = _new_identifier_since(
                    target, nodes, edges, finished
                )
                if justification:
                    entry.state = STATE_RERUN
                    entry.rerun_justification = justification
        ledger[(enricher, target)] = entry
    return ledger


def ledger_entry(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    enricher: str,
    target_uuid: str,
    aliases: Optional[Dict[str, str]] = None,
) -> Optional[LedgerEntry]:
    """Ledger entry for one pair (None when never run)."""
    canonical = resolve_canonical(target_uuid, aliases or {})
    return ledger.get((enricher, canonical))


def already_run_summary(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    nodes: Dict[str, Dict[str, Any]],
    limit: int = 40,
) -> List[Dict[str, Any]]:
    """Compact already-run list for LLM context and chat results.

    Only done/rerun/blocked pairs are listed — the tools the
    model must not blindly repeat.
    """
    summary: List[Dict[str, Any]] = []
    for (enricher, target), entry in sorted(ledger.items()):
        if entry.state not in (STATE_DONE, STATE_RERUN, STATE_BLOCKED):
            continue
        label = str((nodes.get(target) or {}).get("label") or target)
        summary.append({
            "enricher": enricher,
            "target": label,
            "target_uuid": target,
            "state": entry.state,
            "last_run_at": entry.finished_at,
            "rerun_justification": entry.rerun_justification,
            "blocking": entry.blocking,
        })
        if len(summary) >= limit:
            break
    return summary
