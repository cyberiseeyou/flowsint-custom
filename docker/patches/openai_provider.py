"""Patched Flowsint OpenAI LLM provider (flowsint-core).

Drop-in replacement for flowsint_core/core/llm/providers/openai.py.
The stock provider hard-codes api.openai.com; this version accepts an
optional ``base_url`` so the chat assistant can point at any
OpenAI-compatible endpoint — here, the local FLM server on the host
(http://host.docker.internal:52625/v1). FLM ignores the API key.

Apply with: cp docker/patches/openai_provider.py \
    <flowsint>/flowsint-core/src/flowsint_core/core/llm/providers/openai.py
See also docker/patches/factory.py note in the README (the factory must
read OPENAI_BASE_URL from the environment).
"""

from typing import AsyncIterator, Dict, List, Optional

from ..types import ChatMessage


class OpenAIProvider:
    """OpenAI-compatible chat provider.

    Accepts an optional ``base_url`` so the provider can point at any
    OpenAI-compatible endpoint (e.g. a local FLM server) instead of
    api.openai.com. When ``base_url`` is None the OpenAI SDK default is used.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: Optional[str] = None,
    ):
        from openai import AsyncOpenAI

        client_kwargs: dict = {"api_key": api_key}
        if base_url:
            client_kwargs["base_url"] = base_url
        self._client = AsyncOpenAI(**client_kwargs)
        self._model = model

    def _build_messages(self, messages: List[ChatMessage]):
        """Convert internal messages to OpenAI API dicts.

        Carries tool calls on assistant messages and tool_call_id on tool
        result messages through unchanged, so multi-turn tool loops work.
        """
        out: List[Dict] = []
        for m in messages:
            entry: Dict = {"role": m.role.value, "content": m.content}
            if m.tool_calls:
                entry["tool_calls"] = m.tool_calls
            if m.tool_call_id:
                entry["tool_call_id"] = m.tool_call_id
            out.append(entry)
        return out

    async def stream(self, messages: List[ChatMessage]) -> AsyncIterator[str]:
        sdk_messages = self._build_messages(messages)

        # Low temperature + top_p keep the model grounded on the provided
        # context instead of creatively filling gaps. The SDK defaults (and
        # FLM's server defaults) are far too permissive for OSINT work,
        # where an invented phone number or address is worse than no answer.
        response = await self._client.chat.completions.create(
            model=self._model, messages=sdk_messages, stream=True,
            temperature=0.1, top_p=0.9,
        )

        async for chunk in response:
            if chunk.choices and chunk.choices[0].delta.content is not None:
                yield chunk.choices[0].delta.content

    async def complete(self, messages: List[ChatMessage]) -> str:
        sdk_messages = self._build_messages(messages)

        response = await self._client.chat.completions.create(
            model=self._model, messages=sdk_messages,
            temperature=0.1, top_p=0.9,
        )

        return response.choices[0].message.content

    async def complete_with_tools(
        self, messages: List[ChatMessage], tools: List[Dict]
    ) -> Dict:
        """One non-streaming completion that may return tool calls.

        ``tools`` are OpenAI function schemas. Returns a dict with:
        - ``content``: final text, or None when the model only called tools.
        - ``tool_calls``: list of {"id", "type", "function": {"name",
          "arguments"}} dicts, or None when the model answered directly.
        - ``finish_reason``: "stop" or "tool_calls" (or "error" variants).

        Verified against FLM qwen3.5:9b (2026-11-26): native tool_calls work,
        both streaming and non-streaming.
        """
        sdk_messages = self._build_messages(messages)

        response = await self._client.chat.completions.create(
            model=self._model, messages=sdk_messages, tools=tools,
            tool_choice="auto", temperature=0.1, top_p=0.9,
        )

        message = response.choices[0].message
        tool_calls = None
        if message.tool_calls:
            tool_calls = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in message.tool_calls
            ]
        return {
            "content": message.content,
            "tool_calls": tool_calls,
            "finish_reason": response.choices[0].finish_reason,
        }
