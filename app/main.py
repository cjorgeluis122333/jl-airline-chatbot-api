import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.deps import get_store
from app.api.routes import admin, chat
from app.core.config import get_settings

log = structlog.get_logger(__name__)


async def _cleanup_old_sessions() -> None:
    try:
        await get_store().cleanup()
    except Exception:  # no impide arrancar
        log.exception("chat.cleanup_failed")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # En segundo plano para no retrasar el health check. El plan gratuito se reinicia a menudo.
    task = None
    if get_settings().database_url.get_secret_value():
        task = asyncio.create_task(_cleanup_old_sessions())
    yield
    if task:
        task.cancel()


app = FastAPI(title="Air India Chatbot API", lifespan=lifespan)
if origin := get_settings().frontend_origin.rstrip("/"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
        expose_headers=["Retry-After"],
    )
app.include_router(admin.router)
app.include_router(chat.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
