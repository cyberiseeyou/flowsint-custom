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
