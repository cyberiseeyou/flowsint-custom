"""Tests for chat tool-loop context-budget compaction.

Covers the fix for the HTTP 400 "Prompt does not fit in the context
window" failure: older tool results are compacted to a token budget
before each LLM call, the newest tool result and system/user
messages are never touched, and provider overflow errors are
detected for the compact-and-retry path.
"""

from flowsint_core.core.llm import ChatMessage as LLMChatMessage
from flowsint_core.core.llm import MessageRole
from flowsint_core.core.services.chat_service import (
    _compact_tool_messages,
    _estimate_tokens,
    _is_context_overflow,
)


def _tool_result(chars: int, tag: str) -> LLMChatMessage:
    """Build a TOOL message with filler content of the given size."""
    return LLMChatMessage(
        role=MessageRole.TOOL,
        content=tag + ("x" * chars),
        tool_call_id=f"call-{tag}",
    )


def _messages() -> list:
    """Build a message list with three large tool results."""
    return [
        LLMChatMessage(role=MessageRole.SYSTEM, content="system prompt"),
        LLMChatMessage(role=MessageRole.USER, content="investigate"),
        _tool_result(20000, "first"),
        _tool_result(20000, "second"),
        _tool_result(20000, "third"),
    ]


def test_compaction_fits_budget_and_spares_newest() -> None:
    """Oldest results compact first; newest stays complete."""
    messages = _messages()
    budget = 8000
    compacted = _compact_tool_messages(messages, budget)
    assert compacted >= 1
    assert _estimate_tokens(messages) <= budget
    assert "compacted" in messages[2].content
    assert messages[4].content.startswith("third")
    assert "compacted" not in messages[4].content
    assert messages[0].content == "system prompt"
    assert messages[1].content == "investigate"


def test_compaction_noop_when_within_budget() -> None:
    """Nothing is compacted when the estimate already fits."""
    messages = _messages()
    assert _compact_tool_messages(messages, 10_000_000) == 0
    assert "compacted" not in messages[2].content


def test_compaction_keeps_short_results() -> None:
    """Short tool results are left alone even under a tight budget."""
    messages = [
        LLMChatMessage(role=MessageRole.SYSTEM, content="s"),
        _tool_result(100, "short"),
        _tool_result(20000, "big"),
        _tool_result(20000, "last"),
    ]
    _compact_tool_messages(messages, 8000)
    assert "compacted" not in messages[1].content
    assert "compacted" in messages[2].content


def test_overflow_detection() -> None:
    """Provider context errors are recognized; others are not."""
    flm_error = Exception(
        "Error code: 400 - {'error': {'message': 'Prompt does not "
        "fit in the context window: 517 new prompt tokens on top of "
        "the 16293 already held exceed the context length of 16384 "
        "tokens', 'type': 'invalid_request_error', 'code': 400}}"
    )
    assert _is_context_overflow(flm_error) is True
    assert _is_context_overflow(Exception("connection reset")) is False
    assert _is_context_overflow(Exception("model not found")) is False
