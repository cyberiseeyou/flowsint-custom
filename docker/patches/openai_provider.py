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

from typing import AsyncIterator, List, Optional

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
        return [{"role": m.role.value, "content": m.content} for m in messages]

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
