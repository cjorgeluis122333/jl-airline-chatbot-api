"""Carga y evaluación desde el servidor, para cuando no se pueden ejecutar en local.

Todas las rutas exigen la cabecera `X-Admin-Token`. Los trabajos largos corren en segundo plano,
de uno en uno, y su salida se consulta en `GET /admin/job`.
"""

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.services.chunking import load_documents
from app.services.embeddings import get_embedder
from app.services.ingest import KNOWLEDGE_DIR, ingest
from app.services.rag import search
from evals.check_llm import check_llm
from evals.run_chat_eval import evaluate_chat
from evals.run_eval import evaluate

log = structlog.get_logger(__name__)

Emit = Callable[[str], None]


def require_admin(x_admin_token: Annotated[str, Header()] = "") -> None:
    expected = get_settings().admin_token.get_secret_value()
    if not expected:
        raise HTTPException(status_code=404)
    if not secrets.compare_digest(x_admin_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Token incorrecto")


router = APIRouter(
    prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


class Job:
    def __init__(self) -> None:
        self.name = ""
        self.status = "sin trabajos"
        self.output: list[str] = []
        self.task: asyncio.Task[None] | None = None

    def start(
        self, name: str, work: Callable[[Emit], Awaitable[None]]
    ) -> dict[str, str]:
        if self.task and not self.task.done():
            raise HTTPException(
                status_code=409, detail=f"Ya hay un trabajo en marcha: {self.name}"
            )
        self.name, self.status, self.output = name, "en marcha", []
        self.task = asyncio.create_task(self._run(work))
        return self.report(include_output=False)

    async def _run(self, work: Callable[[Emit], Awaitable[None]]) -> None:
        try:
            await work(self.output.append)
            self.status = "terminado"
        except Exception as error:  # se informa al administrador en vez de perderse
            log.exception("admin.job_failed", job=self.name)
            self.output.append(f"{type(error).__name__}: {error}"[:500])
            self.status = "fallido"

    def report(self, include_output: bool = True) -> dict:
        report = {"job": self.name, "status": self.status}
        if include_output:
            report["output"] = "\n".join(self.output)
        return report


job = Job()


async def _ingest(emit: Emit) -> None:
    documents = load_documents(KNOWLEDGE_DIR)
    if not documents:  # evita borrar toda la base si faltan los .md
        raise RuntimeError(f"No hay documentos en {KNOWLEDGE_DIR}")
    generated = await ingest(get_sessionmaker(), get_embedder(), documents, emit)
    emit(f"Hecho: {generated} vectores generados.")


@router.post("/ingest", status_code=202)
async def start_ingest() -> dict:
    return job.start("ingest", _ingest)


@router.post("/eval", status_code=202)
async def start_eval() -> dict:
    return job.start("eval", evaluate)


@router.post("/eval-chat", status_code=202)
async def start_chat_eval() -> dict:
    return job.start("eval-chat", evaluate_chat)


@router.post("/check-llm", status_code=202)
async def start_llm_check() -> dict:
    return job.start("check-llm", check_llm)


@router.get("/job")
async def job_status() -> dict:
    return job.report()


@router.get("/search")
async def try_search(
    q: Annotated[str, Query(min_length=3, max_length=500)],
    k: Annotated[int, Query(ge=1, le=10)] = 5,
) -> list[dict]:
    async with get_sessionmaker()() as session:
        results = await search(session, q, k=k)
    return [
        {
            "similarity": round(r.similarity, 3),
            "path": r.path,
            "section": r.section_path,
            "url": r.source_url,
            "content": r.content,
            "neighbor": r.is_neighbor,
        }
        for r in results
    ]
