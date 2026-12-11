"""Dependencias de las rutas del chat: sesión anónima, origen y límites."""

import uuid
from collections.abc import AsyncIterator
from functools import lru_cache
from urllib.parse import urlsplit

import structlog
from fastapi import HTTPException, Request, Response

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.security import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    RateLimiter,
    read_session,
    session_cookie,
    sign_session,
)
from app.services.chat import ChatService
from app.services.history import SqlChatStore
from app.services.llm import get_llm

log = structlog.get_logger(__name__)

# Sesiones con una respuesta generándose.
busy_sessions: set[uuid.UUID] = set()


@lru_cache
def get_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return RateLimiter(
        settings.rate_limit_session,
        settings.rate_limit_ip,
        settings.rate_limit_global,
    )


def get_store() -> SqlChatStore:
    return SqlChatStore(get_sessionmaker())


def get_chat_service() -> ChatService:
    settings = get_settings()
    return ChatService(
        get_llm(),
        get_store(),
        history_messages=settings.chat_history_messages,
        max_session_messages=settings.chat_max_session_messages,
    )


def check_origin(request: Request) -> None:
    """Rechaza peticiones de otras webs. El propio origen (p. ej. `/docs`) se admite."""
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = get_settings().frontend_origin.rstrip("/")
    if origin == allowed or urlsplit(origin).netloc == request.headers.get("host"):
        return
    raise HTTPException(status_code=403, detail="Origin not allowed")


def _secret() -> str:
    secret = get_settings().session_secret.get_secret_value()
    if not secret:
        log.error("chat.disabled", reason="Falta SESSION_SECRET")
        raise HTTPException(status_code=503, detail="Chat is not available")
    return secret


def current_session(request: Request) -> uuid.UUID | None:
    return read_session(request.cookies.get(SESSION_COOKIE), _secret())


def set_session_cookie(response: Response, session_id: uuid.UUID | None) -> None:
    """Crea o renueva la cookie; con None la borra."""
    value = sign_session(session_id, _secret()) if session_id else ""
    max_age = SESSION_MAX_AGE if session_id else 0
    production = get_settings().environment == "production"
    response.headers.append("set-cookie", session_cookie(value, max_age, production))


async def chat_session(
    request: Request, response: Response
) -> AsyncIterator[uuid.UUID]:
    """Límites, cookie y una sola petición a la vez por sesión.

    Lo que va tras el `yield` se ejecuta cuando la respuesta ya se ha enviado entera.
    """
    existing = current_session(request)
    ip = request.client.host if request.client else "unknown"
    wait = get_rate_limiter().hit(str(existing) if existing else ip, ip)
    if wait is not None:
        raise HTTPException(
            status_code=429,
            detail=f"Too many messages. Please wait {wait} seconds and try again.",
            headers={"Retry-After": str(wait)},
        )

    session_id = existing or uuid.uuid4()
    if session_id in busy_sessions:
        raise HTTPException(
            status_code=409, detail="Please wait for the previous answer to finish."
        )
    busy_sessions.add(session_id)
    try:
        set_session_cookie(response, session_id)
        yield session_id
    finally:
        busy_sessions.discard(session_id)
