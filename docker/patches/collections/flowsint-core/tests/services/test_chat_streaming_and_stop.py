"""Tests for live chat SSE event streaming and cooperative stop controls."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
from uuid import uuid4

from flowsint_core.core.llm import ChatMessage as LLMChatMessage
from flowsint_core.core.llm import MessageRole
from flowsint_core.core.services import chat_service as chat_service_mod
from flowsint_core.core.services.chat_service import ChatService
from flowsint_core.core.services.chat_tools import ChatToolExecutor


def _parse_sse_events(frames: List[str]) -> List[Dict[str, Any]]:
    """Decode `data: {...}` SSE frames into dicts."""
    events: List[Dict[str, Any]] = []
    for frame in frames:
        for line in frame.splitlines():
            if not line.startswith("data: "):
                continue
            payload = line[len("data: ") :].strip()
            if payload == "[DONE]":
                events.append({"type": "[DONE]"})
            else:
                events.append(json.loads(payload))
    return events


def test_stream_response_emits_live_reasoning_and_tool_events(monkeypatch):
    """stream_response emits start metadata, reasoning, and tool events live."""
    chat_repo = MagicMock()
    service = ChatService(db=MagicMock(), chat_repo=chat_repo, vault_service=MagicMock())
    monkeypatch.setattr(service, "add_bot_message", MagicMock())

    executor = MagicMock(spec=ChatToolExecutor)
    executor.resolve_sketch.return_value = "sketch-123"
    executor.describe_context.return_value = "Active sketch: Test"
    executor.execute.side_effect = [
        json.dumps({"nodes": [{"id": "n1"}]}),
        json.dumps({"error": "rate limited"}),
    ]

    rounds = [
        {
            "content": "Checking the graph first.",
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {"name": "get_graph", "arguments": "{}"},
                },
                {
                    "id": "call-2",
                    "function": {"name": "run_enricher", "arguments": '{"node_id":"n1"}'},
                },
            ],
        },
        {
            "content": "Done inspecting the graph.",
            "tool_calls": None,
        },
    ]

    provider = MagicMock()

    async def fake_complete_with_tools(messages, schemas):
        return rounds.pop(0)

    provider.complete_with_tools = fake_complete_with_tools

    monkeypatch.setattr(chat_service_mod, "_clear_stop_for_executor", lambda ex: None)
    monkeypatch.setattr(chat_service_mod, "_stop_requested_for_executor", lambda ex: False)
    monkeypatch.setattr(chat_service_mod, "_record_reasoning", lambda *args: None)

    async def collect():
        frames = []
        async for frame in service.stream_response(
            uuid4(),
            [LLMChatMessage(role=MessageRole.SYSTEM, content="Sys")],
            provider,
            tool_executor=executor,
        ):
            frames.append(frame)
        return frames

    events = _parse_sse_events(asyncio.run(collect()))
    types = [e["type"] for e in events]

    assert events[0]["type"] == "start"
    assert events[0]["messageMetadata"] == {"sketchId": "sketch-123"}
    assert "reasoning-start" in types
    assert "reasoning-delta" in types
    assert "reasoning-end" in types
    assert "tool-input-available" in types
    assert "tool-output-available" in types
    assert "tool-output-error" in types

    tool_in_idx = types.index("tool-input-available")
    text_start_idx = types.index("text-start")
    assert tool_in_idx < text_start_idx

    first_tool_in = next(e for e in events if e["type"] == "tool-input-available")
    assert first_tool_in["toolName"] == "get_graph"
    assert first_tool_in["providerExecuted"] is True

    text_deltas = "".join(e["delta"] for e in events if e["type"] == "text-delta")
    assert text_deltas == "Done inspecting the graph."
    assert types[-1] == "[DONE]"


def test_stream_tool_loop_aborts_mid_batch_on_stop(monkeypatch):
    """Stop requested between tool calls halts before executing remaining tools."""
    service = ChatService(db=MagicMock(), chat_repo=MagicMock(), vault_service=MagicMock())
    monkeypatch.setattr(service, "add_bot_message", MagicMock())

    stop_state = {"stopped": False}
    executed: List[str] = []

    executor = MagicMock(spec=ChatToolExecutor)
    executor.resolve_sketch.return_value = "sketch-abc"
    executor.describe_context.return_value = "Active sketch"

    def fake_execute(name, raw_args):
        executed.append(name)
        stop_state["stopped"] = True
        return json.dumps({"ok": True})

    executor.execute.side_effect = fake_execute

    provider = MagicMock()

    async def fake_complete_with_tools(messages, schemas):
        return {
            "content": "Running two tools.",
            "tool_calls": [
                {"id": "c1", "function": {"name": "get_graph", "arguments": "{}"}},
                {"id": "c2", "function": {"name": "get_next_steps", "arguments": "{}"}},
            ],
        }

    provider.complete_with_tools = fake_complete_with_tools

    monkeypatch.setattr(chat_service_mod, "_clear_stop_for_executor", lambda ex: None)
    monkeypatch.setattr(
        chat_service_mod, "_stop_requested_for_executor", lambda ex: stop_state["stopped"]
    )
    monkeypatch.setattr(chat_service_mod, "_record_reasoning", lambda *args: None)

    async def collect():
        frames = []
        async for frame, _chunk in service._stream_tool_loop(
            [LLMChatMessage(role=MessageRole.SYSTEM, content="Sys")],
            provider,
            executor,
            "txt-1",
        ):
            frames.append(frame)
        return frames

    events = _parse_sse_events(asyncio.run(collect()))
    assert executed == ["get_graph"]
    text = "".join(e["delta"] for e in events if e["type"] == "text-delta")
    assert "Stopped:" in text


def test_run_enricher_revokes_celery_when_stop_requested(monkeypatch):
    """run_enricher polling loop revokes Celery task and cancels job on stop."""
    sketch_id = str(uuid4())
    executor = ChatToolExecutor(
        db=MagicMock(),
        user_id=uuid4(),
        investigation_id=uuid4(),
        sketch_id=sketch_id,
        enricher_catalog=[{"name": "individual_to_tps"}],
    )
    node_id = "node-1"
    fake_node = {
        "id": node_id,
        "uuid": str(uuid4()),
        "nodeLabel": "Jane Doe",
        "nodeType": "individual",
        "nodeProperties": {
            "full_name": "Jane Doe",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
        },
    }
    monkeypatch.setattr(executor, "_find_node", lambda nid: fake_node)
    monkeypatch.setattr(executor, "_enrichment_gate_error", lambda node: None)
    monkeypatch.setattr(executor, "_ledger_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(executor, "_run_ledger", lambda: ({}, {}, None))
    monkeypatch.setattr(executor, "_get_graph_raw", lambda: {"nds": [fake_node], "rls": []})

    fake_entity = MagicMock()
    fake_entity.model_dump.return_value = {"full_name": "Jane Doe"}
    fake_graph_service = MagicMock()
    fake_graph_service.get_nodes_by_ids_for_task.return_value = [fake_entity]

    fake_registry = MagicMock()
    fake_registry.build_graph_type_resolver.return_value = lambda t: None

    fake_job = MagicMock()
    fake_job.id = uuid4()
    fake_job.celery_task_id = None
    fake_job_service = MagicMock()
    fake_job_service.create_job.return_value = fake_job

    fake_task = MagicMock()
    fake_task.id = "celery-task-999"
    fake_task.ready.return_value = False

    fake_celery = MagicMock()
    fake_celery.send_task.return_value = fake_task

    with (
        patch("flowsint_core.core.celery.celery", fake_celery),
        patch(
            "flowsint_core.core.graph.create_graph_service",
            return_value=fake_graph_service,
        ),
        patch(
            "flowsint_core.core.services.type_registry_service.create_type_registry_service",
            return_value=fake_registry,
        ),
        patch(
            "flowsint_core.core.services.create_enrichment_job_service",
            return_value=fake_job_service,
        ),
        patch(
            "flowsint_core.core.services.activity_service.is_stop_requested",
            return_value=True,
        ),
    ):
        outcome = executor.run_enricher("individual_to_tps", node_id)

    assert outcome["status"] == "stopped"
    assert outcome["task_id"] == "celery-task-999"
    fake_celery.control.revoke.assert_called_once_with("celery-task-999", terminate=True)
    fake_job_service.mark_cancelled.assert_called_once_with(fake_job.id)
