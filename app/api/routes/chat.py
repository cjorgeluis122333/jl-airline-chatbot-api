"""Rutas del chat. `/chat` y `/chat/stream` comparten el mismo generador."""

import uuid
from collections.abc import AsyncIterable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.api.deps import (
    chat_session,
    check_origin,
    current_session,
    get_chat_service,
    get_store,
    set_session_cookie,
)
from app.schemas.chat import ChatRequest, ChatResponse, HistoryMessage
from app.services.chat import ChatService
from app.services.history import ChatStore

router = APIRouter(prefix="/chat", tags=["chat"], dependencies=[Depends(check_origin)])

SessionId = Annotated[uuid.UUID, Depends(chat_session)]
Service = Annotated[ChatService, Depends(get_chat_service)]

ERROR_STATUS = {"session_full": 409}


@router.post("", response_model=ChatResponse)
async def chat(body: ChatRequest, session_id: SessionId, service: Service) -> Any:
    answer: list[str] = []
    result: dict[str, Any] = {}
    error: dict[str, Any] | None = None
    # Se consume hasta el final aunque haya error, para que el generador cierre bien.
    async for event in service.respond(session_id, body.message):
        if event.name == "delta":
            answer.append(event.data["text"])
        elif event.name == "error":
            error = event.data
        else:
            result.update(event.data)
    if error:
        raise HTTPException(
            status_code=ERROR_STATUS.get(error["code"], 503), detail=error["message"]
        )
    return {**result, "answer": "".join(answer)}


@router.post("/stream", response_class=EventSourceResponse)
async def chat_stream(
    body: ChatRequest, session_id: SessionId, service: Service
) -> AsyncIterable[ServerSentEvent]:
    async for event in service.respond(session_id, body.message):
        yield ServerSentEvent(event=event.name, data=event.data)


@router.get("/history", response_model=list[HistoryMessage])
async def history(
    request: Request, store: Annotated[ChatStore, Depends(get_store)]
) -> Any:
    session_id = current_session(request)
    if session_id is None:
        return []
    return [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "status": m.status,
            "sources": m.sources or [],
            "created_at": m.created_at,
        }
        for m in await store.all(session_id)
    ]


@router.delete("/session", status_code=204)
async def new_conversation(response: Response) -> None:
    """Borra la cookie; el historial antiguo se limpia solo."""
    set_session_cookie(response, None)
