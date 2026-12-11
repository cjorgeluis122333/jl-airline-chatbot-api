"""Historial de las conversaciones: en Neon, o en memoria para pruebas y evaluación."""

import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import ChatMessage, ChatSession

RETENTION_DAYS = 30


@dataclass(frozen=True)
class Message:
    role: str
    content: str
    status: str = "ok"
    rewritten_question: str | None = None
    sources: list[dict[str, Any]] | None = None
    model: str | None = None
    fallback: bool = False
    latency_ms: int | None = None
    id: int | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class ChatStore(Protocol):
    async def message_count(self, session_id: uuid.UUID) -> int: ...

    async def recent(self, session_id: uuid.UUID, limit: int) -> list[Message]:
        """Los últimos mensajes en estado `ok`, del más antiguo al más nuevo."""
        ...

    async def all(self, session_id: uuid.UUID) -> list[Message]: ...

    async def save(
        self, session_id: uuid.UUID, user: Message, assistant: Message
    ) -> int:
        """Guarda la pareja en una transacción y devuelve el id de la respuesta."""
        ...


def _message(row: ChatMessage) -> Message:
    return Message(
        role=row.role,
        content=row.content,
        status=row.status,
        rewritten_question=row.rewritten_question,
        sources=row.sources,
        model=row.model,
        fallback=row.fallback,
        latency_ms=row.latency_ms,
        id=row.id,
        created_at=row.created_at,
    )


class SqlChatStore:
    """Cada método abre su propia sesión: no se retiene la conexión mientras se genera."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def message_count(self, session_id: uuid.UUID) -> int:
        async with self._sessions() as session:
            count = await session.scalar(
                select(ChatSession.message_count).where(ChatSession.id == session_id)
            )
        return count or 0

    async def recent(self, session_id: uuid.UUID, limit: int) -> list[Message]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id, ChatMessage.status == "ok")
                .order_by(ChatMessage.id.desc())
                .limit(limit)
            )
            return [_message(row) for row in rows][::-1]

    async def all(self, session_id: uuid.UUID) -> list[Message]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.id)
            )
            return [_message(row) for row in rows]

    async def save(
        self, session_id: uuid.UUID, user: Message, assistant: Message
    ) -> int:
        async with self._sessions.begin() as session:
            await session.execute(
                insert(ChatSession)
                .values(id=session_id, message_count=2)
                .on_conflict_do_update(
                    index_elements=[ChatSession.id],
                    set_={
                        "message_count": ChatSession.message_count + 2,
                        "last_seen_at": func.now(),
                    },
                )
            )
            rows = []
            for message in (user, assistant):
                values = asdict(message)
                del values["id"], values["created_at"]
                rows.append(ChatMessage(session_id=session_id, **values))
                session.add(rows[-1])
                await session.flush()  # el orden de los ids sigue al de la conversación
        return rows[-1].id

    async def cleanup(self, days: int = RETENTION_DAYS) -> None:
        """Borra las sesiones inactivas (los mensajes caen en cascada)."""
        limit = datetime.now(UTC) - timedelta(days=days)
        async with self._sessions.begin() as session:
            await session.execute(
                delete(ChatSession).where(ChatSession.last_seen_at < limit)
            )


class MemoryChatStore:
    def __init__(self) -> None:
        self.messages: dict[uuid.UUID, list[Message]] = {}
        self._next_id = 0

    async def message_count(self, session_id: uuid.UUID) -> int:
        return len(self.messages.get(session_id, []))

    async def recent(self, session_id: uuid.UUID, limit: int) -> list[Message]:
        ok = [m for m in self.messages.get(session_id, []) if m.status == "ok"]
        return ok[-limit:]

    async def all(self, session_id: uuid.UUID) -> list[Message]:
        return list(self.messages.get(session_id, []))

    async def save(
        self, session_id: uuid.UUID, user: Message, assistant: Message
    ) -> int:
        for message in (user, assistant):
            self._next_id += 1
            self.messages.setdefault(session_id, []).append(
                replace(message, id=self._next_id)
            )
        return self._next_id
