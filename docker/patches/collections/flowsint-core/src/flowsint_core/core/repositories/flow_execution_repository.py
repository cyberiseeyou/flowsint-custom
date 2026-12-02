"""Repository for flow execution records.

Flow executions are the durable record of one saved-flow run:
the execution row plus one step row per enricher node the run
reached. Queries here serve the flows list (recent executions
per flow), the execution view (one execution with steps), and
sketch-scoped history.
"""
from typing import List, Optional
from uuid import UUID

from sqlalchemy.orm import joinedload

from ..models import FlowExecution, FlowStepExecution
from .base import BaseRepository


class FlowExecutionRepository(BaseRepository[FlowExecution]):
    """Queries for FlowExecution and its steps."""

    model = FlowExecution

    def get_with_steps(self, execution_id: UUID) -> Optional[FlowExecution]:
        """Fetch one execution with its steps eager-loaded.

        Args:
            execution_id: The execution to fetch.

        Returns:
            The execution (steps ordered by step_index), or None.
        """
        return (
            self._db.query(FlowExecution)
            .options(joinedload(FlowExecution.steps))
            .filter(FlowExecution.id == execution_id)
            .first()
        )

    def list_for_flow(
        self, flow_id: UUID, limit: int = 20
    ) -> List[FlowExecution]:
        """Most recent executions of one flow, newest first.

        Args:
            flow_id: The flow whose executions to list.
            limit: Maximum rows to return.

        Returns:
            Executions ordered by creation time descending.
        """
        return (
            self._db.query(FlowExecution)
            .filter(FlowExecution.flow_id == flow_id)
            .order_by(FlowExecution.created_at.desc())
            .limit(limit)
            .all()
        )

    def list_for_sketch(
        self, sketch_id: UUID, limit: int = 20
    ) -> List[FlowExecution]:
        """Most recent executions on one sketch, newest first.

        Args:
            sketch_id: The sketch whose executions to list.
            limit: Maximum rows to return.

        Returns:
            Executions ordered by creation time descending.
        """
        return (
            self._db.query(FlowExecution)
            .filter(FlowExecution.sketch_id == sketch_id)
            .order_by(FlowExecution.created_at.desc())
            .limit(limit)
            .all()
        )

    def latest_for_flows(
        self, flow_ids: List[UUID]
    ) -> dict:
        """Latest execution per flow id (for the flows list).

        Args:
            flow_ids: Flow ids to look up.

        Returns:
            Mapping of flow id (str) to its newest execution.
            Flows that never ran are absent from the mapping.
        """
        if not flow_ids:
            return {}
        rows = (
            self._db.query(FlowExecution)
            .filter(FlowExecution.flow_id.in_(flow_ids))
            .order_by(FlowExecution.created_at.desc())
            .all()
        )
        latest: dict = {}
        for row in rows:
            key = str(row.flow_id)
            if key not in latest:
                latest[key] = row
        return latest

    def add_step(self, step: FlowStepExecution) -> FlowStepExecution:
        """Stage one step row for insertion.

        Args:
            step: The step execution to add.

        Returns:
            The staged step (caller commits).
        """
        self._db.add(step)
        return step

    def get_step(self, step_id: UUID) -> Optional[FlowStepExecution]:
        """Fetch one step row by id.

        Args:
            step_id: The step to fetch.

        Returns:
            The step, or None.
        """
        return (
            self._db.query(FlowStepExecution)
            .filter(FlowStepExecution.id == step_id)
            .first()
        )

    def list_steps(self, execution_id: UUID) -> List[FlowStepExecution]:
        """All steps of one execution in start order.

        Args:
            execution_id: The execution whose steps to list.

        Returns:
            Steps ordered by step_index ascending.
        """
        return (
            self._db.query(FlowStepExecution)
            .filter(FlowStepExecution.execution_id == execution_id)
            .order_by(FlowStepExecution.step_index.asc())
            .all()
        )
