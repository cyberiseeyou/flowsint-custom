from typing import List, Dict, Any, Optional
from datetime import datetime
import re
import time
from pydantic import ValidationError
from .enricher_base import Enricher
from flowsint_enrichers import ENRICHER_REGISTRY
from .flow_conditions import (
    REASON_ALL_PASSED,
    REASON_NO_PASSING_INPUTS,
    as_items,
    evaluate_conditions,
    has_new_nodes_gate,
    rebuild_like,
)
from .flow_limits import item_sort_key, resolve_max_step_inputs
from .types import FlowBranch, FlowStep
from .logger import Logger
from ..utils import to_json_serializable
import asyncio
import json
import os


def apply_input_cap(inputs: Any, cap: int) -> tuple:
    """Split a step's inputs into processed and cap-skipped items.

    The cap bounds how many items one flow step processes, so a
    prolific upstream enricher cannot hand the next step an
    unbounded workload. Skipped items are returned separately
    for recording (reason ``input_cap``); their graph nodes
    already exist — only this step's processing is capped.

    Ordering is deterministic: when the cap bites, items are
    ordered by label (ties broken on string form, see
    :func:`flowsint_core.core.flow_limits.item_sort_key`) and
    the first ``cap`` are processed, so re-runs of the same
    flow over the same data process the same subset. Inputs at
    or under the cap keep their upstream order untouched.

    Args:
        inputs: The step's input payload (usually a list of
            entity dicts; dicts/scalars count as one item).
        cap: Maximum items to process; ``0`` means unlimited.

    Returns:
        ``(kept, skipped)`` — the inputs to execute with and
        the items held back by the cap (empty when uncapped).
    """
    if cap <= 0 or not isinstance(inputs, (list, tuple)):
        return inputs, []
    if len(inputs) <= cap:
        return inputs, []
    ordered = sorted(inputs, key=item_sort_key)
    return ordered[:cap], ordered[cap:]


def enricher_name_from_node_id(node_id: str) -> str:
    """Extract the enricher name from a flow-editor node id.

    Node ids are ``<enricher_name>-<timestamp>``; enricher names
    are snake_case and never contain hyphens, so stripping the
    trailing numeric suffix recovers the name exactly.

    Args:
        node_id: Flow-editor node id.

    Returns:
        The enricher registry name.
    """
    stripped = re.sub(r"-\d+$", "", node_id or "")
    if ENRICHER_REGISTRY.enricher_exists(stripped):
        return stripped
    return (node_id or "").split("-")[0]


class FlowOrchestrator(Enricher):
    """
    Orchestrator for running a list of enrichers.

    An optional step recorder (see
    ``services.flow_execution_service.FlowStepRecorder``)
    receives lifecycle hooks around every step so flow runs are
    persisted as queryable executions with per-step jobs.
    Recorder failures never break the flow.

    Each step processes at most ``max_step_inputs`` input items
    (resolved via
    :func:`flowsint_core.core.flow_limits.resolve_max_step_inputs`;
    0 = unlimited). Items beyond the cap are recorded as
    skipped with reason ``input_cap`` and never reach the
    enricher, bounding fan-out from prolific upstream steps.

    Conditional recipes: a step may carry conditions (see
    ``core.flow_conditions``) evaluated before execution —
    filters narrow its inputs, gates decide whether it runs.
    The order is fixed: condition filter → input cap →
    execute. ``condition`` (If) steps route inputs to a pass
    or fail track; branch compute stamps each condition step
    with the track its branch took. ``if_new_nodes`` gates
    read the branch's cumulative created-node count, reported
    by the recorder (graph-snapshot diff as fallback).
    """

    def __init__(
        self,
        sketch_id: str,
        scan_id: str,
        enricher_branches: List[FlowBranch],
        vault=None,
        step_recorder: Optional[Any] = None,
        max_step_inputs: Optional[int] = None,
    ):
        super().__init__(sketch_id, scan_id, vault=vault)
        self.enricher_branches = enricher_branches
        self.step_recorder = step_recorder
        self.max_step_inputs = resolve_max_step_inputs(max_step_inputs)
        self.enrichers = {}  # Map of nodeId -> enricher instance
        self.execution_log_file = None  # Path to the execution log file
        self._create_execution_log()
        self._load_enrichers()

    def _create_execution_log(self) -> None:
        """
        Create the initial execution log JSON file with enricher configuration.
        """
        try:
            # Create a directory for storing enricher files if it doesn't exist
            enricher_dir = "enricher_logs"
            os.makedirs(enricher_dir, exist_ok=True)

            # Create filename with sketch_id and scan_id
            filename = f"enricher_execution_{self.sketch_id}_{self.scan_id}.json"
            self.execution_log_file = os.path.join(enricher_dir, filename)

            # Serialize the enricher branches
            serialized_branches = to_json_serializable(self.enricher_branches)

            # Create initial log structure
            initial_log = {
                "sketch_id": self.sketch_id,
                "scan_id": self.scan_id,
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "status": "initialized",
                "enricher_branches": serialized_branches,
                "execution_log": [],
                "summary": {
                    "total_steps": 0,
                    "completed_steps": 0,
                    "failed_steps": 0,
                    "total_execution_time_ms": 0,
                },
                "final_results": {},
            }

            # Count total steps
            total_steps = 0
            for branch in self.enricher_branches:
                for step in branch.steps:
                    if step.type != "type":
                        total_steps += 1
            initial_log["summary"]["total_steps"] = total_steps

            # Save initial log file
            with open(self.execution_log_file, "w", encoding="utf-8") as f:
                json.dump(initial_log, f, indent=2, ensure_ascii=False)

            Logger.info(
                self.sketch_id,
                {
                    "message": f"Enricher execution log created at {self.execution_log_file}"
                },
            )

        except Exception as e:
            Logger.error(
                self.sketch_id, {"message": f"Failed to create execution log: {str(e)}"}
            )
            self.execution_log_file = None

    def _update_execution_log(
        self, step_entry: Dict[str, Any], status: str = None
    ) -> None:
        """
        Update the execution log file with a new step entry or status update.
        """
        if not self.execution_log_file:
            return

        try:
            # Read current log
            with open(self.execution_log_file, "r", encoding="utf-8") as f:
                log_data = json.load(f)

            # Update timestamp
            log_data["updated_at"] = datetime.now().isoformat()

            # Update status if provided
            if status:
                log_data["status"] = status

            # Add step entry if provided
            if step_entry:
                log_data["execution_log"].append(step_entry)

                # Update summary
                if step_entry["status"] == "completed":
                    log_data["summary"]["completed_steps"] += 1
                elif step_entry["status"] == "error":
                    log_data["summary"]["failed_steps"] += 1

                if "execution_time_ms" in step_entry:
                    log_data["summary"]["total_execution_time_ms"] += step_entry[
                        "execution_time_ms"
                    ]

            # Write updated log
            with open(self.execution_log_file, "w", encoding="utf-8") as f:
                json.dump(log_data, f, indent=2, ensure_ascii=False)

        except Exception as e:
            Logger.error(
                self.sketch_id, {"message": f"Failed to update execution log: {str(e)}"}
            )

    def _finalize_execution_log(self, final_results: Dict[str, Any]) -> None:
        """
        Finalize the execution log with final results and status.
        """
        if not self.execution_log_file:
            return

        try:
            # Read current log
            with open(self.execution_log_file, "r", encoding="utf-8") as f:
                log_data = json.load(f)

            # Update final data
            log_data["updated_at"] = datetime.now().isoformat()
            log_data["status"] = "completed"
            log_data["final_results"] = to_json_serializable(final_results)

            # Write final log
            with open(self.execution_log_file, "w", encoding="utf-8") as f:
                json.dump(log_data, f, indent=2, ensure_ascii=False)

            Logger.info(
                self.sketch_id,
                {
                    "message": f"Enricher execution log finalized at {self.execution_log_file}"
                },
            )

        except Exception as e:
            Logger.error(
                self.sketch_id,
                {"message": f"Failed to finalize execution log: {str(e)}"},
            )

    def _save_enricher_branches(self) -> None:
        """
        Save the enricher branches to a JSON file for debugging and persistence.
        """
        try:
            # Create a directory for storing enricher files if it doesn't exist
            enricher_dir = "enricher_logs"
            os.makedirs(enricher_dir, exist_ok=True)

            # Create filename with sketch_id and scan_id
            filename = f"enricher_branches_{self.sketch_id}_{self.scan_id}.json"
            filepath = os.path.join(enricher_dir, filename)

            # Serialize the enricher branches
            serialized_branches = to_json_serializable(self.enricher_branches)

            # Save to JSON file
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "sketch_id": self.sketch_id,
                        "scan_id": self.scan_id,
                        "timestamp": datetime.now().isoformat(),
                        "enricher_branches": serialized_branches,
                    },
                    f,
                    indent=2,
                    ensure_ascii=False,
                )

            Logger.info(
                self.sketch_id, {"message": f"Enricher branches saved to {filepath}"}
            )

        except Exception as e:
            Logger.error(
                self.sketch_id,
                {"message": f"Failed to save enricher branches: {str(e)}"},
            )

    def _load_enrichers(self) -> None:
        if not self.enricher_branches:
            raise ValueError("No enricher branches provided")

        # Collect all enricher nodes across all branches
        # (condition steps route inputs; they run no enricher).
        enricher_nodes = []
        for branch in self.enricher_branches:
            for step in branch.steps:
                if step.type in ("type", "condition"):
                    continue
                enricher_nodes.append(step)

        if not enricher_nodes:
            raise ValueError("No enricher nodes found in enricher branches")

        # Create enricher instances for each node
        for node in enricher_nodes:
            node_id = node.nodeId

            # Extract enricher name from nodeId ("<name>-<timestamp>")
            enricher_name = enricher_name_from_node_id(node_id)

            if not ENRICHER_REGISTRY.enricher_exists(enricher_name):
                raise ValueError(f"Enricher '{enricher_name}' not found in registry")

            # Pass the step params to the enricher instance
            enricher_params = (
                node.params if hasattr(node, "params") and node.params else {}
            )
            enricher = ENRICHER_REGISTRY.get_enricher(
                enricher_name,
                self.sketch_id,
                self.scan_id,
                vault=self.vault,
                params=enricher_params,
            )
            self.enrichers[node_id] = enricher

    def resolve_reference(self, ref_value: str, results_mapping: Dict[str, Any]) -> Any:
        """
        Resolve a reference value from the results mapping.
        References could be just the key name like "transformed_domain".
        """
        if ref_value in results_mapping:
            return results_mapping[ref_value]
        return None

    def prepare_enricher_inputs(
        self, step: FlowStep, results_mapping: Dict[str, Any], initial_values: List[str]
    ) -> List[Any]:
        """
        Prepare the inputs for an enricher based on the references and previous results.
        Handles single references, lists, and direct values.
        """
        inputs = {}

        for input_key, input_ref in step.inputs.items():
            # Cas 1 : une seule référence (string)
            if isinstance(input_ref, str):
                resolved = self.resolve_reference(input_ref, results_mapping)
                if resolved is not None:
                    inputs[input_key] = resolved

            # Cas 2 : liste de références ou valeurs
            elif isinstance(input_ref, list):
                resolved_items = []
                for item in input_ref:
                    if isinstance(item, str) and item in results_mapping:
                        resolved_items.append(results_mapping[item])
                    else:
                        resolved_items.append(item)  # valeur directe
                inputs[input_key] = resolved_items

            else:
                # Cas inattendu (valeur directe ?)
                inputs[input_key] = input_ref

        # Si aucun input n'a été résolu, utiliser les valeurs initiales
        if not inputs:
            enricher = self.enrichers.get(step.nodeId)
            if enricher:
                primary_key = enricher.key()
                return {primary_key: initial_values}
        else:
            enricher = self.enrichers.get(step.nodeId)
        return inputs[input_key]

    def update_results_mapping(
        self,
        outputs: Dict[str, Any],
        step_outputs: Dict[str, str],
        results_mapping: Dict[str, Any],
    ) -> None:
        """
        Update the results mapping with new outputs from an enricher.
        """
        for output_key, output_ref in step_outputs.items():
            if output_key in outputs:
                results_mapping[output_ref] = outputs[output_key]

    @classmethod
    def name(cls) -> str:
        return "enricher_orchestrator"

    @classmethod
    def category(cls) -> str:
        return "composite"

    @classmethod
    def key(cls) -> str:
        return "values"

    @classmethod
    def input_schema(cls) -> Dict[str, str]:
        return {"values": "array<string>"}

    @classmethod
    def output_schema(cls) -> Dict[str, str]:
        return {"branches": "array", "results": "dict"}

    def scan(self, values: List[str]) -> Dict[str, Any]:
        """
        Synchronous implementation of scan that runs the async version in an event loop
        """
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            results = loop.run_until_complete(self._async_scan(values))
            return results
        finally:
            loop.close()

    # -- step recorder hooks (fail-soft) ------------------------

    def _record_step_started(
        self,
        branch,
        step,
        enricher_name,
        inputs,
        skipped_inputs=None,
        condition_summary=None,
    ):
        """Notify the recorder a step is starting; returns step id."""
        if self.step_recorder is None:
            return None
        try:
            return self.step_recorder.step_started(
                branch_id=branch.id,
                branch_name=branch.name,
                node_id=step.nodeId,
                enricher_name=enricher_name,
                depth=max(int(getattr(step, "depth", 1) or 1) - 1, 0),
                inputs=inputs,
                skipped_inputs=skipped_inputs or [],
                max_step_inputs=self.max_step_inputs,
                flow_step_id=getattr(step, "step_id", None),
                step_label=getattr(step, "label", None) or enricher_name,
                condition_summary=condition_summary,
            )
        except Exception as exc:
            Logger.error(
                self.sketch_id,
                {"message": f"Step recording failed (start): {exc}"},
            )
            return None

    def _record_step_finished(self, step_id, outputs, enricher, cache_hit=False):
        """Close a step; returns its created-node count if known."""
        if self.step_recorder is None or step_id is None:
            return None
        try:
            created = self.step_recorder.step_finished(
                step_id, outputs, enricher=enricher, cache_hit=cache_hit
            )
            return created if isinstance(created, int) else None
        except Exception as exc:
            Logger.error(
                self.sketch_id,
                {"message": f"Step recording failed (finish): {exc}"},
            )
            return None

    def _record_step_failed(self, step_id, error: str):
        if self.step_recorder is None or step_id is None:
            return
        try:
            self.step_recorder.step_failed(step_id, error)
        except Exception as exc:
            Logger.error(
                self.sketch_id,
                {"message": f"Step recording failed (fail): {exc}"},
            )

    def _record_step_skipped(
        self,
        branch,
        step,
        enricher_name,
        reason: str,
        condition_summary=None,
        items_in: int = 0,
    ):
        if self.step_recorder is None:
            return
        try:
            self.step_recorder.step_skipped(
                branch_id=branch.id,
                branch_name=branch.name,
                node_id=step.nodeId,
                enricher_name=enricher_name,
                depth=max(int(getattr(step, "depth", 1) or 1) - 1, 0),
                reason=reason,
                flow_step_id=getattr(step, "step_id", None),
                step_label=getattr(step, "label", None) or enricher_name,
                condition_summary=condition_summary,
                items_in=items_in,
            )
        except Exception as exc:
            Logger.error(
                self.sketch_id,
                {"message": f"Step recording failed (skip): {exc}"},
            )

    def _record_condition_evaluated(
        self, branch, step, condition_summary, items_in: int, items_out: int
    ):
        """Record an If step's routing decision (no job)."""
        if self.step_recorder is None:
            return
        hook = getattr(self.step_recorder, "condition_evaluated", None)
        if hook is None:
            return
        try:
            hook(
                branch_id=branch.id,
                branch_name=branch.name,
                node_id=step.nodeId,
                depth=max(int(getattr(step, "depth", 1) or 1) - 1, 0),
                condition_summary=condition_summary,
                items_in=items_in,
                items_out=items_out,
                flow_step_id=getattr(step, "step_id", None),
                step_label=getattr(step, "label", None) or "If",
            )
        except Exception as exc:
            Logger.error(
                self.sketch_id,
                {"message": f"Step recording failed (condition): {exc}"},
            )

    def _graph_node_ids(self):
        """Current graph node uuids, or None when unavailable.

        Fallback for ``if_new_nodes`` tracking when no recorder
        reports created counts (legacy runs); the recorder's
        per-step graph delta is the primary source.
        """
        try:
            from ..tasks.enricher import _graph_snapshot

            snapshot, _nodes, _edges, _edge_map = _graph_snapshot(
                self.sketch_id
            )
            return set(snapshot.keys())
        except Exception:
            return None

    def _stop_requested(self) -> bool:
        if self.step_recorder is None:
            return False
        try:
            return bool(self.step_recorder.should_stop())
        except Exception:
            return False

    async def _async_scan(self, values: List[str]) -> Dict[str, Any]:
        """
        The actual async implementation of the scan logic.

        Branches run sequentially; within a branch each step's
        outputs feed the next step. A step failure aborts only
        its own branch (downstream steps are recorded as
        skipped) — other branches still run. When the
        investigator stops AI work on the sketch, every
        remaining step is skipped. Each step's inputs are
        bounded by the per-step input cap (see
        :func:`apply_input_cap`); cap-skipped items are
        recorded on the step, and downstream steps receive
        only the capped step's outputs.
        """
        # Update execution log to indicate scan has started
        self._update_execution_log(None, "running")

        results = {"initial_values": values, "branches": [], "results": {}}
        Logger.pending(self.sketch_id, {"message": "Starting enricher..."})

        # Global mapping of output references to actual values
        results_mapping = {}
        # Cache for enricher results to avoid recomputation
        enricher_results_cache = {}

        # Process each branch
        for branch in self.enricher_branches:
            branch_id = branch.id
            branch_name = branch.name
            branch_results = {"id": branch_id, "name": branch_name, "steps": []}

            # Process each step in the branch
            enricher_inputs = values
            branch_aborted_reason: Optional[str] = None
            # Conditional recipes: cumulative graph nodes this
            # branch's earlier steps created (if_new_nodes), and
            # the condition block downstream steps inherit when
            # a step's conditions leave them nothing to process.
            branch_created_nodes = 0
            branch_condition_block: Optional[tuple] = None
            branch_needs_tracking = any(
                has_new_nodes_gate(getattr(s, "conditions", None))
                for s in branch.steps
            )
            for step in branch.steps:
                if step.type == "type":
                    continue

                node_id = step.nodeId
                is_condition = step.type == "condition"
                if is_condition:
                    enricher = None
                    enricher_name = "flow_condition"
                else:
                    enricher = self.enrichers.get(node_id)
                    if not enricher:
                        Logger.error(
                            self.sketch_id,
                            {"message": f"Enricher not found for node {node_id}"},
                        )
                        self._record_step_skipped(
                            branch,
                            step,
                            enricher_name_from_node_id(node_id),
                            "Enricher not found in registry",
                        )
                        branch_aborted_reason = "Upstream enricher missing"
                        continue
                    enricher_name = enricher.name()

                step_start_time = time.time()

                step_result = {
                    "nodeId": node_id,
                    "step_id": getattr(step, "step_id", None),
                    "enricher": enricher_name,
                    "status": "error",  # Default to error, will update on success
                }

                # Create execution log entry
                log_entry = {
                    "step_id": f"{branch_id}_{node_id}",
                    "flow_step_id": getattr(step, "step_id", None),
                    "branch_id": branch_id,
                    "branch_name": branch_name,
                    "node_id": node_id,
                    "enricher_name": enricher_name,
                    "inputs": to_json_serializable(enricher_inputs),
                    "outputs": None,
                    "status": "running",
                    "error": None,
                    "timestamp": datetime.now().isoformat(),
                    "execution_time_ms": 0,
                }

                # Investigator stop: skip this and every later step.
                if self._stop_requested():
                    reason = "AI work stopped by investigator"
                    step_result["status"] = "skipped"
                    step_result["error"] = reason
                    log_entry["status"] = "skipped"
                    log_entry["error"] = reason
                    self._record_step_skipped(
                        branch, step, enricher_name, reason
                    )
                    self._update_execution_log(log_entry)
                    branch_results["steps"].append(step_result)
                    continue

                # Branch already aborted upstream: skip downstream.
                if branch_aborted_reason is not None:
                    step_result["status"] = "skipped"
                    step_result["error"] = branch_aborted_reason
                    log_entry["status"] = "skipped"
                    log_entry["error"] = branch_aborted_reason
                    self._record_step_skipped(
                        branch, step, enricher_name, branch_aborted_reason
                    )
                    self._update_execution_log(log_entry)
                    branch_results["steps"].append(step_result)
                    continue

                # Step conditions (conditional recipes): filters
                # narrow the inputs, gates decide whether the
                # step runs. Evaluated before the input cap —
                # condition filter → cap → execute.
                evaluation = None
                if getattr(step, "conditions", None):
                    evaluation = evaluate_conditions(
                        step.conditions,
                        enricher_inputs,
                        branch_created_nodes=branch_created_nodes,
                    )

                # Condition (If) step: route inputs to this
                # branch's track and record the decision.
                if is_condition:
                    route = getattr(step, "route", None) or "pass"
                    if evaluation is None:
                        pass_items = as_items(enricher_inputs)
                        fail_items = []
                        condition_summary = {
                            "conditions": [],
                            "input_count": len(pass_items),
                            "kept_count": len(pass_items),
                            "rejected_count": 0,
                            "filtered_count": 0,
                            "route": route,
                        }
                    else:
                        pass_items = evaluation.kept
                        fail_items = evaluation.rejected
                        condition_summary = evaluation.to_summary(route=route)
                    routed_items = (
                        pass_items if route == "pass" else fail_items
                    )
                    self._record_condition_evaluated(
                        branch,
                        step,
                        condition_summary,
                        items_in=len(as_items(enricher_inputs)),
                        items_out=len(routed_items),
                    )
                    step_result["status"] = "completed"
                    step_result["route"] = route
                    step_result["conditions"] = condition_summary
                    step_result["outputs"] = to_json_serializable(routed_items)
                    log_entry["status"] = "completed"
                    log_entry["outputs"] = to_json_serializable(routed_items)
                    log_entry["conditions"] = condition_summary
                    log_entry["execution_time_ms"] = int(
                        (time.time() - step_start_time) * 1000
                    )
                    if routed_items:
                        branch_condition_block = None
                    elif route == "pass":
                        code = (
                            evaluation.skip_reason
                            if evaluation is not None
                            else None
                        ) or REASON_NO_PASSING_INPUTS
                        detail = (
                            evaluation.skip_detail
                            if evaluation is not None
                            else None
                        ) or "condition routed no inputs to the pass track"
                        branch_condition_block = (
                            code,
                            f"Skipped by condition: {detail}",
                        )
                    else:
                        branch_condition_block = (
                            REASON_ALL_PASSED,
                            "Skipped by condition: all inputs passed "
                            "the condition — nothing routed to the "
                            "fail track",
                        )
                    results["results"][node_id] = routed_items
                    enricher_inputs = routed_items
                    self._update_execution_log(log_entry)
                    branch_results["steps"].append(step_result)
                    continue

                condition_summary = None
                if evaluation is not None:
                    condition_summary = evaluation.to_summary()
                    step_result["conditions"] = condition_summary
                    log_entry["conditions"] = condition_summary
                    if evaluation.skip_reason is not None:
                        reason = (
                            f"Skipped by condition: {evaluation.skip_detail}"
                        )
                        step_result["status"] = "skipped"
                        step_result["error"] = reason
                        log_entry["status"] = "skipped"
                        log_entry["error"] = reason
                        log_entry["execution_time_ms"] = int(
                            (time.time() - step_start_time) * 1000
                        )
                        self._record_step_skipped(
                            branch,
                            step,
                            enricher_name,
                            reason,
                            condition_summary=condition_summary,
                            items_in=evaluation.input_count,
                        )
                        branch_condition_block = (
                            evaluation.skip_reason,
                            reason,
                        )
                        enricher_inputs = []
                        self._update_execution_log(log_entry)
                        branch_results["steps"].append(step_result)
                        continue
                    # Filters passed: the step processes only the
                    # kept inputs (cap applies next).
                    enricher_inputs = rebuild_like(
                        enricher_inputs, evaluation.kept
                    )
                    branch_condition_block = None
                    if evaluation.filtered_count:
                        Logger.info(
                            self.sketch_id,
                            {
                                "message": (
                                    f"Step {enricher_name} conditions "
                                    f"filtered "
                                    f"{evaluation.filtered_count} input(s)"
                                )
                            },
                        )

                # No inputs: upstream produced nothing (or an
                # upstream condition routed nothing here). This
                # step and the rest of the branch are skipped,
                # not failed — nothing malfunctioned.
                if not enricher_inputs:
                    if branch_condition_block is not None:
                        code, reason = branch_condition_block
                        propagated_summary = {
                            "conditions": [],
                            "input_count": 0,
                            "kept_count": 0,
                            "rejected_count": 0,
                            "filtered_count": 0,
                            "skip_reason": code,
                            "skip_detail": reason,
                            "propagated": True,
                        }
                        step_result["conditions"] = propagated_summary
                        log_entry["conditions"] = propagated_summary
                    else:
                        reason = "No inputs — upstream step produced nothing"
                        propagated_summary = None
                    step_result["status"] = "skipped"
                    step_result["error"] = reason
                    log_entry["status"] = "skipped"
                    log_entry["error"] = reason
                    log_entry["execution_time_ms"] = int(
                        (time.time() - step_start_time) * 1000
                    )
                    self._record_step_skipped(
                        branch,
                        step,
                        enricher_name,
                        reason,
                        condition_summary=propagated_summary,
                    )
                    self._update_execution_log(log_entry)
                    branch_results["steps"].append(step_result)
                    continue

                # Per-step input cap: bound fan-out from a
                # prolific upstream step. Applies after condition
                # filtering. Skipped items are recorded (reason
                # input_cap), never silently dropped; their
                # nodes stay in the graph.
                enricher_inputs, cap_skipped = apply_input_cap(
                    enricher_inputs, self.max_step_inputs
                )
                if cap_skipped:
                    cap_info = {
                        "cap": self.max_step_inputs,
                        "processed": len(enricher_inputs),
                        "skipped": len(cap_skipped),
                        "reason": "input_cap",
                    }
                    step_result["input_cap"] = cap_info
                    log_entry["input_cap"] = cap_info
                    log_entry["inputs"] = to_json_serializable(enricher_inputs)
                    Logger.info(
                        self.sketch_id,
                        {
                            "message": (
                                f"Step {enricher_name} capped at "
                                f"{self.max_step_inputs} inputs "
                                f"({len(cap_skipped)} skipped)"
                            )
                        },
                    )

                # New-node tracking fallback: snapshot before the
                # step when the branch gates on created nodes
                # and no recorder will report the delta.
                snapshot_before = (
                    self._graph_node_ids() if branch_needs_tracking else None
                )

                step_id = self._record_step_started(
                    branch,
                    step,
                    enricher_name,
                    enricher_inputs,
                    skipped_inputs=cap_skipped,
                    condition_summary=condition_summary,
                )
                try:
                    # Check if we already have results for this enricher with these inputs
                    cache_key = f"{node_id}:{str(enricher_inputs)}"
                    cache_hit = cache_key in enricher_results_cache
                    if cache_hit:
                        outputs = enricher_results_cache[cache_key]
                        log_entry["cache_hit"] = True
                    else:
                        # Execute the enricher
                        outputs = await enricher.execute(enricher_inputs)
                        if not isinstance(outputs, (dict, list)):
                            raise ValueError(
                                f"Enricher '{enricher_name}' returned unsupported output format"
                            )
                        # Cache the results
                        enricher_results_cache[cache_key] = outputs
                        log_entry["cache_hit"] = False

                    # Store the outputs in the step result (serialize to avoid JSON issues)
                    step_result["outputs"] = to_json_serializable(outputs)
                    outcome = getattr(enricher, "_job_outcome", None)
                    incomplete = (
                        isinstance(outcome, dict)
                        and outcome.get("status") == "incomplete"
                    )
                    step_result["status"] = (
                        "incomplete" if incomplete else "completed"
                    )

                    # Update log entry with success
                    log_entry["outputs"] = to_json_serializable(outputs)
                    log_entry["status"] = step_result["status"]
                    log_entry["execution_time_ms"] = int(
                        (time.time() - step_start_time) * 1000
                    )

                    created_nodes = self._record_step_finished(
                        step_id, outputs, enricher, cache_hit=cache_hit
                    )
                    if created_nodes is None and snapshot_before is not None:
                        snapshot_after = self._graph_node_ids()
                        if snapshot_after is not None:
                            created_nodes = len(
                                snapshot_after - snapshot_before
                            )
                    branch_created_nodes += created_nodes or 0
                    step_result["created_nodes"] = created_nodes

                    # Update the global results mapping with the outputs
                    self.update_results_mapping(outputs, step.outputs, results_mapping)
                    # Also store the raw outputs in the main results
                    results["results"][node_id] = outputs
                    enricher_inputs = outputs

                except ValidationError as e:
                    error_msg = f"Validation error: {str(e)}"
                    Logger.error(self.sketch_id, {"message": error_msg})
                    step_result["error"] = error_msg
                    log_entry["status"] = "error"
                    log_entry["error"] = error_msg
                    log_entry["execution_time_ms"] = int(
                        (time.time() - step_start_time) * 1000
                    )
                    results["results"][node_id] = {"error": error_msg}
                    self._record_step_failed(step_id, error_msg)
                    branch_aborted_reason = f"Upstream step failed: {enricher_name}"

                except Exception as e:
                    error_msg = f"Error during scan: {str(e)}"
                    Logger.error(self.sketch_id, {"message": error_msg})
                    step_result["error"] = error_msg
                    log_entry["status"] = "error"
                    log_entry["error"] = error_msg
                    log_entry["execution_time_ms"] = int(
                        (time.time() - step_start_time) * 1000
                    )
                    results["results"][node_id] = {"error": error_msg}
                    self._record_step_failed(step_id, error_msg)
                    branch_aborted_reason = f"Upstream step failed: {enricher_name}"

                # Update execution log with this step
                self._update_execution_log(log_entry)
                branch_results["steps"].append(step_result)

            results["branches"].append(branch_results)

        Logger.completed(
            self.sketch_id, {"message": "Enricher completed successfully."}
        )

        # Include the final reference mapping for debugging
        results["reference_mapping"] = results_mapping

        # Finalize execution log
        self._finalize_execution_log(results)

        return results
