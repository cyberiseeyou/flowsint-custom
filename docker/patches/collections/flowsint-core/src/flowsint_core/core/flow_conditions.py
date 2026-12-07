"""Deterministic step conditions for conditional flow recipes.

A flow step may carry a list of conditions (stored on the
editor node as ``data.conditions``) that are evaluated before
the step executes. Conditions compose as AND and come in two
kinds:

- **Filters** narrow the step's input items: ``verified_only``
  (identity verification passed), ``if_property`` (a property
  exists / equals / contains), and ``min_confidence``. Items a
  filter removes are recorded with the filter's skip reason —
  never silently dropped.
- **Gates** decide whether the step runs at all:
  ``if_new_nodes`` (earlier steps in the branch created at
  least one graph node) and ``if_inputs_at_least`` (at least N
  inputs survived the filters). A failed gate skips the whole
  step with its reason.

Evaluation order is fixed and documented for the UI: filters
run in list order, then gates run on the filtered set, then
the per-step input cap applies to the survivors, then the
enricher executes (condition filter → cap → execute).

The same evaluation drives ``condition`` (If) steps: the
filtered set is the *pass* track and everything removed —
plus all inputs when a gate fails — is the *fail* track.

Everything here is deterministic Python; no LLM is involved.
An invalid condition spec never silently runs unconditioned:
evaluation fails closed with reason ``condition_invalid``
(save-time validation normally catches it first).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .flow_limits import item_label

# -- Reason vocabulary (machine codes recorded on steps) ------

REASON_UNVERIFIED = "condition_unverified"
REASON_NO_NEW_NODES = "condition_no_new_nodes"
REASON_INPUTS_BELOW_MIN = "condition_inputs_below_min"
REASON_PROPERTY = "condition_property"
REASON_CONFIDENCE = "condition_confidence"
REASON_INVALID = "condition_invalid"
REASON_ALL_PASSED = "condition_all_passed"
REASON_NO_PASSING_INPUTS = "condition_no_passing_inputs"

FILTER_TYPES = ("verified_only", "if_property", "min_confidence")
GATE_TYPES = ("if_new_nodes", "if_inputs_at_least")
CONDITION_TYPES = FILTER_TYPES + GATE_TYPES

_PROPERTY_OPS = ("exists", "equals", "contains")
_MAX_FILTERED_LABELS = 10


@dataclass
class ConditionResult:
    """Outcome of one condition within an evaluation."""

    type: str
    summary: str
    input_count: int
    passed_count: int
    filtered_count: int = 0
    filtered_labels: List[str] = field(default_factory=list)
    filtered_truncated: bool = False
    reason: Optional[str] = None
    gate_passed: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize for step-execution records and the API."""
        data: Dict[str, Any] = {
            "type": self.type,
            "summary": self.summary,
            "input_count": self.input_count,
            "passed_count": self.passed_count,
            "filtered_count": self.filtered_count,
            "filtered_labels": list(self.filtered_labels),
        }
        if self.filtered_truncated:
            data["filtered_truncated"] = True
        if self.reason:
            data["reason"] = self.reason
        if self.gate_passed is not None:
            data["gate_passed"] = self.gate_passed
        return data


@dataclass
class ConditionEvaluation:
    """Full evaluation of a step's conditions over its inputs."""

    kept: List[Any]
    rejected: List[Any]
    results: List[ConditionResult]
    skip_reason: Optional[str] = None
    skip_detail: Optional[str] = None
    input_count: int = 0

    @property
    def may_run(self) -> bool:
        """True when no gate failed and at least one input kept."""
        return self.skip_reason is None and bool(self.kept)

    @property
    def filtered_count(self) -> int:
        """Total inputs removed by filters (not gate failures)."""
        return sum(r.filtered_count for r in self.results)

    def to_summary(self, route: Optional[str] = None) -> Dict[str, Any]:
        """Bounded JSON summary for the step-execution record.

        Args:
            route: For condition (If) steps, the track this
                branch took (``pass`` or ``fail``).

        Returns:
            Dict with per-condition results, counts, and the
            machine skip reason when the step was skipped.
        """
        summary: Dict[str, Any] = {
            "conditions": [r.to_dict() for r in self.results],
            "input_count": self.input_count,
            "kept_count": len(self.kept),
            "rejected_count": len(self.rejected),
            "filtered_count": self.filtered_count,
        }
        if self.skip_reason:
            summary["skip_reason"] = self.skip_reason
        if self.skip_detail:
            summary["skip_detail"] = self.skip_detail
        if route:
            summary["route"] = route
        return summary


# -- Spec validation -------------------------------------------


def validate_condition(condition: Any) -> List[str]:
    """Validate one raw condition spec from editor JSON.

    Args:
        condition: The raw condition dict.

    Returns:
        Human-readable problems (empty when valid).
    """
    if not isinstance(condition, dict):
        return ["condition must be an object"]
    ctype = condition.get("type")
    if ctype not in CONDITION_TYPES:
        return [f"unknown condition type {ctype!r}"]
    problems: List[str] = []
    if ctype == "if_inputs_at_least":
        count = condition.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            problems.append("if_inputs_at_least needs an integer count >= 1")
    elif ctype == "min_confidence":
        threshold = condition.get("threshold")
        if (
            not isinstance(threshold, (int, float))
            or isinstance(threshold, bool)
            or not 0.0 <= float(threshold) <= 1.0
        ):
            problems.append("min_confidence needs a threshold between 0 and 1")
    elif ctype == "if_property":
        key = condition.get("key")
        if not isinstance(key, str) or not key.strip():
            problems.append("if_property needs a property key")
        op = condition.get("op")
        if op not in _PROPERTY_OPS:
            problems.append(
                f"if_property op must be one of {', '.join(_PROPERTY_OPS)}"
            )
        elif op in ("equals", "contains") and condition.get("value") in (
            None,
            "",
        ):
            problems.append(f"if_property {op} needs a value")
    return problems


def validate_conditions(conditions: Any) -> List[str]:
    """Validate a step's raw condition list.

    Args:
        conditions: Raw ``data.conditions`` value (may be None).

    Returns:
        Human-readable problems (empty when valid or absent).
    """
    if conditions is None:
        return []
    if not isinstance(conditions, list):
        return ["conditions must be a list"]
    problems: List[str] = []
    for index, condition in enumerate(conditions):
        for problem in validate_condition(condition):
            problems.append(f"condition {index + 1}: {problem}")
    return problems


def summarize_condition(condition: Dict[str, Any]) -> str:
    """Plain-language one-liner for a condition spec."""
    ctype = condition.get("type")
    if ctype == "verified_only":
        return "Run only on verified people"
    if ctype == "if_new_nodes":
        return "Run only if earlier steps found new nodes"
    if ctype == "if_inputs_at_least":
        return f"Run only with at least {condition.get('count')} inputs"
    if ctype == "min_confidence":
        return f"Run only at confidence ≥ {condition.get('threshold')}"
    if ctype == "if_property":
        key = condition.get("key", "")
        op = condition.get("op", "exists")
        if op == "exists":
            return f"Run only where {key} is set"
        return f"Run only where {key} {op} {condition.get('value')!r}"
    return f"Unknown condition {ctype!r}"


# -- Item access ------------------------------------------------


def as_items(inputs: Any) -> List[Any]:
    """Normalize a step payload to an item list.

    Lists/tuples pass through; dicts and scalars count as one
    item; ``None`` is zero items. Mirrors the input cap's
    counting so condition and cap counts agree.
    """
    if inputs is None:
        return []
    if isinstance(inputs, (list, tuple)):
        return list(inputs)
    return [inputs]


def rebuild_like(original: Any, kept: List[Any]) -> Any:
    """Rebuild a payload in the original's shape from kept items.

    A list stays a list; a dict/scalar single item survives as
    itself when kept and becomes an empty list when filtered
    out (the orchestrator's no-inputs path handles that).
    """
    if isinstance(original, (list, tuple)):
        return kept
    if kept:
        return kept[0]
    return []


def _get_property(item: Any, key: str) -> Tuple[bool, Any]:
    """Resolve a (possibly dotted) property on an item.

    Supports dicts, Pydantic models / plain objects via
    attribute access, and dotted paths through nested
    dicts/objects (``current_address.city``).

    Returns:
        ``(found, value)``; ``found`` is False when any path
        segment is missing.
    """
    current: Any = item
    for segment in key.split("."):
        segment = segment.strip()
        if not segment:
            return False, None
        if isinstance(current, dict):
            if segment not in current:
                return False, None
            current = current[segment]
        elif hasattr(current, segment):
            current = getattr(current, segment)
        elif hasattr(current, "model_dump"):
            dumped = current.model_dump()
            if segment not in dumped:
                return False, None
            current = dumped[segment]
        else:
            return False, None
    return True, current


def _parse_verification(item: Any) -> Optional[Dict[str, Any]]:
    """The item's identity-verification summary, if any.

    People enrichers stamp ``identity_verification`` on the
    Individual (a dict, or its JSON string form in graph
    properties) with ``verified`` from the person-verification
    gate. Anything unparsable counts as unverified.
    """
    found, value = _get_property(item, "identity_verification")
    if not found or value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    return value if isinstance(value, dict) else None


def item_is_verified(item: Any) -> bool:
    """True only when the person-verification gate passed."""
    verification = _parse_verification(item)
    return bool(verification and verification.get("verified") is True)


def item_confidence(item: Any) -> Optional[float]:
    """Best available 0–1 confidence for an item, if any.

    Prefers an explicit numeric ``confidence`` property, then
    the verification ranking score (0..1) stamped by the
    person-verification gate. ``None`` when the item carries
    no confidence signal (``min_confidence`` then filters it
    out — fail-closed).
    """
    found, value = _get_property(item, "confidence")
    if found and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    verification = _parse_verification(item)
    if verification:
        score = verification.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            return float(score)
    return None


def _property_matches(item: Any, condition: Dict[str, Any]) -> bool:
    """Evaluate one ``if_property`` condition against an item."""
    key = str(condition.get("key") or "")
    op = condition.get("op") or "exists"
    found, value = _get_property(item, key)
    if op == "exists":
        return found and value is not None and value != "" and value != []
    if not found:
        return False
    expected = condition.get("value")
    if op == "equals":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return float(value) == float(expected)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return False
        return str(value).strip().lower() == str(expected).strip().lower()
    if op == "contains":
        if isinstance(value, (list, tuple, set)):
            return any(
                str(entry).strip().lower() == str(expected).strip().lower()
                for entry in value
            )
        return str(expected).strip().lower() in str(value).lower()
    return False


# -- Evaluation -------------------------------------------------


def _filter_result(
    condition: Dict[str, Any],
    reason: str,
    before: List[Any],
    kept: List[Any],
    removed: List[Any],
) -> ConditionResult:
    """Build the recorded result for one filter condition."""
    labels = [item_label(i) for i in removed[:_MAX_FILTERED_LABELS]]
    return ConditionResult(
        type=str(condition.get("type")),
        summary=summarize_condition(condition),
        input_count=len(before),
        passed_count=len(kept),
        filtered_count=len(removed),
        filtered_labels=labels,
        filtered_truncated=len(removed) > _MAX_FILTERED_LABELS,
        reason=reason if removed else None,
    )


def evaluate_conditions(
    conditions: Optional[List[Dict[str, Any]]],
    inputs: Any,
    branch_created_nodes: int = 0,
) -> ConditionEvaluation:
    """Evaluate a step's conditions over its inputs.

    Filters run in list order; gates then run on the filtered
    set. The evaluation's ``kept`` set is what the step may
    process (before the input cap); ``rejected`` is everything
    the filters removed, plus all inputs when a gate fails
    (the If node's fail track).

    Args:
        conditions: Raw condition specs (None/empty = no-op).
        inputs: The step payload (list, dict, or scalar).
        branch_created_nodes: Graph nodes created by earlier
            steps in this branch (for ``if_new_nodes``).

    Returns:
        The evaluation; ``skip_reason`` is set when the step
        must not run (gate failure, all inputs filtered, or
        an invalid spec — fail-closed).
    """
    items = as_items(inputs)
    evaluation = ConditionEvaluation(
        kept=list(items),
        rejected=[],
        results=[],
        input_count=len(items),
    )
    specs = [c for c in (conditions or []) if isinstance(c, dict)]
    if not specs:
        if conditions:
            evaluation.skip_reason = REASON_INVALID
            evaluation.skip_detail = "conditions are not a list of objects"
            evaluation.kept = []
            evaluation.rejected = list(items)
        return evaluation

    problems = validate_conditions(specs)
    if problems:
        evaluation.skip_reason = REASON_INVALID
        evaluation.skip_detail = "; ".join(problems)
        evaluation.kept = []
        evaluation.rejected = list(items)
        evaluation.results.append(
            ConditionResult(
                type="invalid",
                summary="Invalid condition — step skipped (fail-closed)",
                input_count=len(items),
                passed_count=0,
                reason=REASON_INVALID,
                gate_passed=False,
            )
        )
        return evaluation

    kept = list(items)
    rejected: List[Any] = []
    emptied_by: Optional[Tuple[str, str]] = None  # (reason, summary)

    # Filters, in list order.
    for condition in specs:
        ctype = condition.get("type")
        if ctype not in FILTER_TYPES:
            continue
        before = list(kept)
        if ctype == "verified_only":
            kept = [i for i in before if item_is_verified(i)]
            reason = REASON_UNVERIFIED
        elif ctype == "min_confidence":
            threshold = float(condition.get("threshold") or 0.0)
            kept = [
                i
                for i in before
                if (item_confidence(i) or -1.0) >= threshold
            ]
            reason = REASON_CONFIDENCE
        else:  # if_property
            kept = [i for i in before if _property_matches(i, condition)]
            reason = REASON_PROPERTY
        # Identity-safe removal accounting: equal-valued items
        # must not confuse which ones a filter removed.
        kept_ids = {id(i) for i in kept}
        removed = [i for i in before if id(i) not in kept_ids]
        rejected.extend(removed)
        evaluation.results.append(
            _filter_result(condition, reason, before, kept, removed)
        )
        if before and not kept and emptied_by is None:
            emptied_by = (reason, summarize_condition(condition))

    # Gates, on the filtered set.
    gate_failure: Optional[Tuple[str, str]] = None
    for condition in specs:
        ctype = condition.get("type")
        if ctype not in GATE_TYPES:
            continue
        if ctype == "if_new_nodes":
            passed = branch_created_nodes >= 1
            reason = REASON_NO_NEW_NODES
            detail = (
                "earlier steps in this branch created "
                f"{branch_created_nodes} new node(s)"
            )
        else:  # if_inputs_at_least
            needed = int(condition.get("count") or 1)
            passed = len(kept) >= needed
            reason = REASON_INPUTS_BELOW_MIN
            detail = f"{len(kept)} input(s) passed the filters, need {needed}"
        evaluation.results.append(
            ConditionResult(
                type=str(ctype),
                summary=summarize_condition(condition),
                input_count=len(kept),
                passed_count=len(kept) if passed else 0,
                reason=None if passed else reason,
                gate_passed=passed,
            )
        )
        if not passed and gate_failure is None:
            gate_failure = (reason, f"{summarize_condition(condition)} — {detail}")

    if gate_failure is not None:
        evaluation.skip_reason, evaluation.skip_detail = gate_failure
        evaluation.kept = []
        evaluation.rejected = rejected + kept
    elif items and not kept and emptied_by is not None:
        reason, summary = emptied_by
        evaluation.skip_reason = reason
        evaluation.skip_detail = (
            f"{summary} — 0 of {len(items)} input(s) passed"
        )
        evaluation.kept = []
        evaluation.rejected = rejected
    else:
        evaluation.kept = kept
        evaluation.rejected = rejected
    return evaluation


def has_new_nodes_gate(conditions: Optional[List[Dict[str, Any]]]) -> bool:
    """True when any condition needs branch new-node tracking."""
    return any(
        isinstance(c, dict) and c.get("type") == "if_new_nodes"
        for c in (conditions or [])
    )
