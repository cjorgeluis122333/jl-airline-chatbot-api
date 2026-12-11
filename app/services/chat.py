"""Un turno de conversación: historial, búsqueda, respuesta y guardado."""

import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import anyio
import structlog

from app.core.db import get_sessionmaker
from app.services.chunking import estimate_tokens
from app.services.history import ChatStore, Message
from app.services.llm import LLMClient, LLMStreamInterrupted, LLMUnavailable, Turn
from app.services.prompts import load_prompt
from app.services.rag import SearchResult, search

log = structlog.get_logger(__name__)

# (fragmentos, tokens de contexto). Gemma tiene un límite de 16.000 tokens por minuto.
PRIMARY_BUDGET = (5, 4000)
FALLBACK_BUDGET = (3, 1500)
HISTORY_TOKENS = 2000
REWRITE_MESSAGES = 6
REWRITE_MAX_CHARS = 300

ERRORS = {
    "llm_unavailable": "I'm having trouble answering right now. Please try again in a moment.",
    "retrieval_unavailable": "I can't look up Air India information right now. Please try again in a moment.",
    "stream_interrupted": "The answer was cut off. Please try again.",
    "session_full": "This conversation is too long. Please start a new one.",
}

Retrieve = Callable[[str, int, int], Awaitable[list[SearchResult]]]


@dataclass(frozen=True)
class ChatEvent:
    name: str  # meta | delta | done | error
    data: dict[str, Any]


def _error(code: str) -> ChatEvent:
    return ChatEvent("error", {"code": code, "message": ERRORS[code]})


async def retrieve_from_db(
    question: str, k: int, max_tokens: int
) -> list[SearchResult]:
    async with get_sessionmaker()() as session:
        return await search(session, question, k=k, max_tokens=max_tokens)


def trim_results(
    results: Sequence[SearchResult], k: int, max_tokens: int
) -> list[SearchResult]:
    """Recorta una búsqueda ya hecha para el respaldo, sin gastar otro embedding."""
    best = [r for r in results if not r.is_neighbor][:k]
    selected: set[SearchResult] = set()
    used = 0
    for item in [*best, *(r for r in results if r.is_neighbor)]:
        if not selected or used + item.token_count <= max_tokens:
            selected.add(item)
            used += item.token_count
    return [r for r in results if r in selected]


def build_context(
    results: Sequence[SearchResult],
) -> tuple[str, list[dict[str, Any]]]:
    """Bloque CONTEXT y fuentes. Los fragmentos de una misma sección comparten número."""
    groups: dict[tuple[int, str], list[SearchResult]] = {}
    for result in results:
        groups.setdefault((result.document_id, result.section_path), []).append(result)

    blocks: list[str] = []
    sources: list[dict[str, Any]] = []
    for number, group in enumerate(groups.values(), 1):
        first = group[0]
        heading = " > ".join(filter(None, [first.title, first.section_path]))
        content = "\n".join(
            r.content for r in sorted(group, key=lambda r: r.chunk_index)
        )
        blocks.append(f"[{number}] {heading} ({first.source_url})\n{content}")
        sources.append(
            {
                "id": number,
                "document_id": first.document_id,
                "chunk_index": first.chunk_index,
                "title": first.title,
                "section": first.section_path,
                "url": first.source_url,
                "similarity": round(max(r.similarity for r in group), 3),
            }
        )
    return "\n\n".join(blocks) or "No relevant documents were found.", sources


def public_sources(sources: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: s[key] for key in ("id", "title", "section", "url")} for s in sources]


def cited_numbers(text: str, total: int) -> list[int]:
    found = {
        int(number)
        for group in re.findall(r"\[(\d+(?:\s*,\s*\d+)*)\]", text)
        for number in group.split(",")
    }
    return sorted(n for n in found if 1 <= n <= total)


def history_turns(messages: Sequence[Message]) -> list[Turn]:
    """Solo texto (el contexto se busca de nuevo), recortado por los mensajes más antiguos."""
    kept: list[Message] = []
    used = 0
    for message in reversed(messages):
        used += estimate_tokens(message.content)
        if used > HISTORY_TOKENS:
            break
        kept.append(message)
    kept.reverse()
    while kept and kept[0].role != "user":
        kept.pop(0)
    return [Turn("user" if m.role == "user" else "model", m.content) for m in kept]


class ChatService:
    def __init__(
        self,
        llm: LLMClient,
        store: ChatStore,
        retrieve: Retrieve = retrieve_from_db,
        *,
        history_messages: int = 10,
        max_session_messages: int = 50,
    ) -> None:
        self._llm = llm
        self.store = store
        self._retrieve = retrieve
        self._history_messages = history_messages
        self._max_session_messages = max_session_messages

    async def respond(
        self, session_id: uuid.UUID, message: str
    ) -> AsyncIterator[ChatEvent]:
        start = time.perf_counter()
        history: list[Message] = []
        try:
            if await self.store.message_count(session_id) >= self._max_session_messages:
                yield _error("session_full")
                return
            history = await self.store.recent(session_id, self._history_messages)
        except Exception:  # sin historial se puede seguir respondiendo
            log.exception("chat.history_failed")

        parts: list[str] = []
        sources: list[dict[str, Any]] = []
        rewritten: str | None = None
        model: str | None = None
        status = "interrupted"  # se queda así si el cliente se desconecta
        saved = False

        async def save() -> int | None:
            nonlocal saved
            saved = True
            user = Message("user", message, status, rewritten_question=rewritten)
            assistant = Message(
                "assistant",
                "".join(parts),
                status,
                sources=sources,
                model=model,
                fallback=model == self._llm.fallback_model,
                latency_ms=round((time.perf_counter() - start) * 1000),
            )
            try:
                return await self.store.save(session_id, user, assistant)
            except Exception:
                log.exception("chat.save_failed")
                return None

        try:
            turns = history_turns(history)
            if turns:
                rewritten = await self._rewrite(history, message)

            primary = self._llm.preferred_model()
            budget = (
                FALLBACK_BUDGET
                if primary == self._llm.fallback_model
                else PRIMARY_BUDGET
            )
            try:
                results = await self._retrieve(rewritten or message, *budget)
            except Exception:
                log.exception("chat.retrieval_failed")
                status = "error"
                await save()
                yield _error("retrieval_unavailable")
                return

            candidates = [primary]
            if primary != self._llm.fallback_model:
                candidates.append(self._llm.fallback_model)

            for model in candidates:
                if model != primary:
                    results = trim_results(results, *FALLBACK_BUDGET)
                context, sources = build_context(results)
                contents = [
                    *turns,
                    Turn("user", f"CONTEXT\n{context}\n\nQUESTION\n{message}"),
                ]
                try:
                    async for text in self._llm.stream(
                        load_prompt("persona"), contents, model=model
                    ):
                        if not parts:  # `meta` espera a saber qué modelo responde
                            yield ChatEvent(
                                "meta",
                                {
                                    "sources": public_sources(sources),
                                    "rewritten_question": rewritten,
                                },
                            )
                        parts.append(text)
                        yield ChatEvent("delta", {"text": text})
                except LLMUnavailable:
                    continue
                except LLMStreamInterrupted:
                    status = "error"
                    await save()
                    yield _error("stream_interrupted")
                    return

                status = "ok"
                message_id = await save()
                yield ChatEvent(
                    "done",
                    {
                        "message_id": message_id,
                        "cited": cited_numbers("".join(parts), len(sources)),
                        "model": model,
                        "fallback": model == self._llm.fallback_model,
                        "latency_ms": round((time.perf_counter() - start) * 1000),
                    },
                )
                return

            status, model, sources = "error", None, []
            await save()
            yield _error("llm_unavailable")
        finally:
            if not saved:  # desconexión: se guarda lo generado
                with anyio.CancelScope(shield=True):
                    await save()

    async def _rewrite(self, history: Sequence[Message], message: str) -> str | None:
        conversation = "\n".join(
            f"{m.role}: {m.content[:600]}" for m in history[-REWRITE_MESSAGES:]
        )
        prompt = f"CONVERSATION\n{conversation}\n\nLATEST MESSAGE\n{message}"
        try:
            question = await self._llm.generate(
                load_prompt("rewrite"), [Turn("user", prompt)], max_output_tokens=100
            )
        except LLMUnavailable:
            return None
        if not question or len(question) > REWRITE_MAX_CHARS:
            return None
        return question
