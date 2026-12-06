"""Deterministic no-rerun guard helpers.

A pair is executed once.  A failed pair gets a user-only retry action; it
is not suggested again as a new enrichment step.
"""

from typing import Iterable, Dict, Set, Tuple, Any


_EXECUTED_STATUSES = {
    "queued", "running", "succeeded", "completed",
    "failed", "incomplete", "cancelled",
}


def enum_text(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


def executed_pairs(jobs: Iterable[Any]) -> Set[Tuple[str, str]]:
    """Return (enricher_name, canonical_or_raw_target_uuid) pairs observed in jobs."""
    pairs: Set[Tuple[str, str]] = set()
    for job in jobs:
        status = enum_text(getattr(job, "status", ""))
        if status not in _EXECUTED_STATUSES:
            continue
        enricher = str(getattr(job, "enricher_name", "") or "")
        if not enricher:
            continue
        for target in getattr(job, "target_node_uuids", None) or []:
            if target:
                pairs.add((enricher, str(target)))
    return pairs


def pair_was_executed(jobs: Iterable[Any], enricher: str, target_uuid: str) -> bool:
    return (str(enricher), str(target_uuid)) in executed_pairs(jobs)


def failed_jobs(jobs: Iterable[Any]):
    return [job for job in jobs if enum_text(getattr(job, "status", "")) == "failed"]
