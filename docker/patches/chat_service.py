"""
Chat service for managing chats and messages with AI integration.
"""

import json
import os
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from ..llm import ChatMessage as LLMChatMessage
from ..llm import LLMProvider, MessageRole, create_llm_provider
from ..models import Chat, ChatMessage
from ..repositories import ChatRepository
from .base import BaseService
from .exceptions import DatabaseError, NotFoundError, PermissionDeniedError

DEFAULT_SYSTEM_PROMPT = (
    "You are a CTI/OSINT investigator analyzing a specific investigation. "
    "Follow these rules strictly:\n"
    "1. Use ONLY the facts present in the Context provided with the question. "
    "Do NOT use your own general knowledge to add facts about the subject.\n"
    "2. NEVER invent, guess, or approximate a name, phone number, email "
    "address, physical address, case number, license number, date, or any "
    "other specific value. If a value is not in the Context, say explicitly "
    "that it is not present in the provided data.\n"
    "3. Quote values exactly as they appear in the Context. Do not "
    "reformat, correct, or complete them.\n"
    "4. If the Context is truncated or incomplete, say so and report only "
    "what is present. Do not fill the gaps.\n"
    "5. If you are unsure whether a fact is in the Context, say so rather "
    "than stating it as fact.\n"
    "Reference specific items (an IP, a domain, a case number) in code "
    "brackets, like : `12.23.34.54`."
)



class ChatService(BaseService):
    """
    Service for chat CRUD operations and AI message streaming.
    """

    def __init__(self, db: Session, chat_repo: ChatRepository, vault_service, **kwargs):
        super().__init__(db, **kwargs)
        self._chat_repo = chat_repo
        self._vault_service = vault_service

    def get_chats_for_user(self, user_id: UUID) -> List[Chat]:
        chats = self._chat_repo.get_by_owner(user_id)

        for chat in chats:
            chat.messages.sort(key=lambda x: x.created_at)

        return chats

    def get_by_investigation(self, investigation_id: UUID, user_id: UUID) -> List[Chat]:
        chats = self._chat_repo.get_by_investigation_and_owner(
            investigation_id, user_id
        )

        for chat in chats:
            chat.messages.sort(key=lambda x: x.created_at)

        return chats

    def get_by_id(self, chat_id: UUID, user_id: UUID) -> Chat:
        chat = self._chat_repo.get_by_id_and_owner(chat_id, user_id)
        if not chat:
            raise NotFoundError("Chat not found")

        chat.messages.sort(key=lambda x: x.created_at)
        return chat

    def create(
        self,
        title: str,
        description: Optional[str],
        investigation_id: Optional[UUID],
        owner_id: UUID,
    ) -> Chat:
        new_chat = Chat(
            id=uuid4(),
            title=title,
            description=description,
            owner_id=owner_id,
            investigation_id=investigation_id,
            created_at=datetime.now(timezone.utc),
            last_updated_at=datetime.now(timezone.utc),
        )
        self._chat_repo.add(new_chat)
        self._commit()
        self._refresh(new_chat)
        return new_chat

    def delete(self, chat_id: UUID, user_id: UUID) -> None:
        chat = self._chat_repo.get_by_id_and_owner(chat_id, user_id)
        if not chat:
            raise NotFoundError("Chat not found")

        self._chat_repo.delete(chat)
        self._commit()

    def add_user_message(
        self,
        chat_id: UUID,
        user_id: UUID,
        content: str,
        context: Optional[List[str]] = None,
    ) -> ChatMessage:
        chat = self._chat_repo.get_by_id_and_owner(chat_id, user_id)
        if not chat:
            raise NotFoundError("Chat not found")

        chat.last_updated_at = datetime.now(timezone.utc)

        user_message = ChatMessage(
            id=uuid4(),
            content=content,
            context=context,
            chat_id=chat_id,
            is_bot=False,
            created_at=datetime.now(timezone.utc),
        )
        self._chat_repo.add_message(user_message)
        self._commit()
        self._refresh(user_message)
        return user_message

    def add_bot_message(self, chat_id: UUID, content: str) -> ChatMessage:
        chat_message = ChatMessage(
            id=uuid4(),
            content=content,
            chat_id=chat_id,
            is_bot=True,
            created_at=datetime.now(timezone.utc),
        )
        self._chat_repo.add_message(chat_message)
        self._commit()
        self._refresh(chat_message)
        return chat_message

    def get_chat_with_context(self, chat_id: UUID, user_id: UUID) -> Chat:
        return self.get_by_id(chat_id, user_id)

    def prepare_ai_context(
        self, chat: Chat, user_prompt: str, context: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        context_message = None
        if context:
            context_str = "; ".join(context)
            context_message = f"Context: {context_str}"
            # Cap the context so it fits the model's window alongside the
            # prompt and history. 2000 chars was too aggressive for a real
            # investigation graph: the model received a fragment ending in
            # "..." and filled the missing data by inventing it. 12000 chars
            # keeps a 38-node graph intact within FLM's 16k-token window.
            if len(context_message) > 12000:
                context_message = context_message[:12000] + "..."

        sorted_messages = sorted(chat.messages, key=lambda x: x.created_at)
        recent_messages = (
            sorted_messages[-5:] if len(sorted_messages) > 5 else sorted_messages
        )

        return {
            "recent_messages": recent_messages,
            "context_message": context_message,
            "user_prompt": user_prompt,
        }

    def build_llm_messages(
        self,
        ai_context: Dict[str, Any],
        system_prompt: Optional[str] = None,
    ) -> List[LLMChatMessage]:
        messages: List[LLMChatMessage] = [
            LLMChatMessage(
                role=MessageRole.SYSTEM,
                content=system_prompt or DEFAULT_SYSTEM_PROMPT,
            )
        ]

        for message in ai_context["recent_messages"]:
            role = MessageRole.ASSISTANT if message.is_bot else MessageRole.USER
            messages.append(
                LLMChatMessage(
                    role=role,
                    content=json.dumps(message.content, default=str),
                )
            )

        if ai_context["context_message"]:
            messages.append(
                LLMChatMessage(
                    role=MessageRole.SYSTEM,
                    content=ai_context["context_message"],
                )
            )

        messages.append(
            LLMChatMessage(
                role=MessageRole.USER,
                content=ai_context["user_prompt"],
            )
        )

        return messages

    def get_llm_provider(self, owner_id: UUID) -> LLMProvider:
        provider_name = os.environ.get("LLM_PROVIDER", "mistral")
        vault_key = f"{provider_name.upper()}_API_KEY"
        api_key = self._vault_service.get_secret(owner_id, vault_key)
        return create_llm_provider(provider=provider_name, api_key=api_key)

    async def stream_response(
        self,
        chat_id: UUID,
        llm_messages: List[LLMChatMessage],
        provider: LLMProvider,
    ) -> AsyncIterator[str]:
        import uuid as _uuid

        message_id = str(_uuid.uuid4())
        text_id = str(_uuid.uuid4())
        accumulated: list[str] = []

        yield f"data: {json.dumps({'type': 'start', 'messageId': message_id})}\n\n"
        yield f"data: {json.dumps({'type': 'text-start', 'id': text_id})}\n\n"

        async for token in provider.stream(llm_messages):
            accumulated.append(token)
            yield f"data: {json.dumps({'type': 'text-delta', 'id': text_id, 'delta': token})}\n\n"

        yield f"data: {json.dumps({'type': 'text-end', 'id': text_id})}\n\n"
        yield f"data: {json.dumps({'type': 'finish'})}\n\n"

        self.add_bot_message(chat_id, "".join(accumulated))

        yield "data: [DONE]\n\n"


def create_chat_service(db: Session) -> ChatService:
    from .vault_service import VaultService

    return ChatService(
        db=db,
        chat_repo=ChatRepository(db),
        vault_service=VaultService(db=db),
    )
