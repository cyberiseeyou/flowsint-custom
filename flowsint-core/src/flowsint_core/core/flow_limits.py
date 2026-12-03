"""Flow fan-out limits: per-step input cap and step time budget.

A flow step's inputs are the previous step's outputs, so one
prolific enricher (subdomain enumeration returning thousands of
hosts) can hand the next step an unbounded workload. The input
cap bounds how many items a single step processes; items beyond
the cap are recorded as skipped with reason ``input_cap`` —
never silently dropped — while the nodes the upstream enricher
produced stay in the graph.

Resolution order for the cap: the flow's own
``max_step_inputs`` setting, then the ``FLOW_MAX_STEP_INPUTS``
environment variable, then :data:`DEFAULT_MAX_STEP_INPUTS`. A
cap of ``0`` means unlimited.

The step time budget is a display/derivation guard, not a kill
switch: a step running past the budget is marked timed-out in
the execution view and the execution finalizes as partial,
while the underlying enrichment job keeps its own lifecycle.
"""
from __future__ import annotations

import os
from datetime import timedelta
from typing import Any, Optional

DEFAULT_MAX_STEP_INPUTS = 200
MAX_STEP_INPUTS_ENV = "FLOW_MAX_STEP_INPUTS"

DEFAULT_STEP_TIMEOUT_MINUTES = 20
STEP_TIMEOUT_ENV = "FLOW_STEP_TIMEOUT_MINUTES"

_MAX_LABEL_CHARS = 120
_LABEL_FIELDS = (
    "nodeLabel",
    "domain",
    "email",
    "value",
    "username",
    "ip",
    "url",
    "name",
    "first_name",
    "phone",
    "address",
)


def _parse_non_negative_int(raw: Optional[str]) -> Optional[int]:
    """Parse a non-negative int from an env value, else None."""
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def resolve_max_step_inputs(flow_value: Optional[int] = None) -> int:
    """Resolve the effective per-step input cap for a flow run.

    Args:
        flow_value: The flow's own ``max_step_inputs`` setting,
            or None when the flow does not set one.

    Returns:
        The cap to enforce. ``0`` means unlimited. Invalid
        (negative) values fall through to the next source.
    """
    if flow_value is not None:
        try:
            value = int(flow_value)
        except (TypeError, ValueError):
            value = -1
        if value >= 0:
            return value
    env_value = _parse_non_negative_int(os.environ.get(MAX_STEP_INPUTS_ENV))
    if env_value is not None:
        return env_value
    return DEFAULT_MAX_STEP_INPUTS


def step_timeout() -> timedelta:
    """Wall-clock budget for one flow step (display guard only).

    Returns:
        The budget from ``FLOW_STEP_TIMEOUT_MINUTES`` when set
        to a positive integer, else the 20-minute default.
    """
    minutes = _parse_non_negative_int(os.environ.get(STEP_TIMEOUT_ENV))
    if minutes is None or minutes == 0:
        minutes = DEFAULT_STEP_TIMEOUT_MINUTES
    return timedelta(minutes=minutes)


def item_label(item: Any) -> str:
    """Best-effort one-line label for a flow input/output item.

    Used both for execution-view summaries and for the input
    cap's deterministic ordering, so the items shown as
    processed/skipped always match the order the cap applied.

    Args:
        item: A flow item (entity dict, model, or scalar).

    Returns:
        A short human-readable label.
    """
    data: Any = item
    if hasattr(item, "model_dump"):
        try:
            data = item.model_dump(mode="json")
        except Exception:
            data = str(item)
    if isinstance(data, dict):
        for field in _LABEL_FIELDS:
            value = data.get(field)
            if value:
                label = str(value)
                if field == "first_name" and data.get("last_name"):
                    label = f"{label} {data['last_name']}"
                return label[:_MAX_LABEL_CHARS]
        return str(data)[:_MAX_LABEL_CHARS]
    return str(data)[:_MAX_LABEL_CHARS]


def item_sort_key(item: Any) -> tuple:
    """Deterministic ordering key for flow items.

    Orders by item label, breaking ties on the item's string
    form so equal-labelled items still order stably across
    runs regardless of upstream output order.

    Args:
        item: A flow item (entity dict, model, or scalar).

    Returns:
        A comparable ``(label, repr)`` tuple.
    """
    return (item_label(item), str(item))
