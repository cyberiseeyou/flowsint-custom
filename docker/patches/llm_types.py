"""Patched Flowsint LLM types (flowsint-core).

Drop-in replacement for flowsint_core/core/llm/types.py.
Adds tool-call support to the chat types: ChatMessage gains a
tool_calls field and MessageRole gains the TOOL role, so the
assistant can carry out native tool calling against the local
FLM model (see chat_tools.py and openai_provider.py).

Apply with: cp docker/patches/llm_types.py \
    <flowsint>/flowsint-core/src/flowsint_core/core/llm/types.py
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class MessageRole(Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(frozen=True)
class ChatMessage:
    role: MessageRole
    content: str
    # OpenAI-style tool calls made by an assistant message. Each entry is a
    # dict shaped like {"id": ..., "type": "function", "function": {"name": ...,
    # "arguments": "..."}} — the same shape the OpenAI SDK returns.
    tool_calls: Optional[List[Dict[str, Any]]] = field(default=None)
    # ID of the tool call this message is the result of (role == TOOL only).
    tool_call_id: Optional[str] = None
