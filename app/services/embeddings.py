"""Vectores con gemini-embedding-2 (`PLAN_EMBEDDINGS.md`, sección 5).

El modelo no admite `task_type`: la tarea va como prefijo en el texto.
"""

import asyncio
import math
import time
from collections import deque
from collections.abc import Sequence
from functools import lru_cache

import structlog
from google import genai
from google.genai import errors, types
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import get_settings
from app.services.chunking import Chunk, estimate_tokens

log = structlog.get_logger(__name__)

MAX_BATCH_TEXTS = 100
MAX_BATCH_TOKENS = 10_000
# Límites de la capa gratuita por minuto. Se cuenta cada texto como una petición, por si la
# API contabiliza así los lotes.
TOKENS_PER_MINUTE = 27_000  # margen sobre 30.000: los tokens son estimados
TEXTS_PER_MINUTE = 100


def format_query(question: str) -> str:
    return f"task: search result | query: {question}"


def normalize(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        raise ValueError("Vector nulo")
    return [value / norm for value in vector]


def _is_retryable(error: BaseException) -> bool:
    return isinstance(error, errors.APIError) and (
        error.code == 429 or error.code >= 500
    )


class _RateLimiter:
    """Ventana deslizante de 60 s sobre textos y tokens enviados."""

    def __init__(self) -> None:
        self._sent: deque[tuple[float, int, int]] = deque()

    async def acquire(self, texts: int, tokens: int) -> None:
        while True:
            now = time.monotonic()
            while self._sent and now - self._sent[0][0] >= 60:
                self._sent.popleft()
            used_texts = sum(item[1] for item in self._sent)
            used_tokens = sum(item[2] for item in self._sent)
            if not self._sent or (
                used_texts + texts <= TEXTS_PER_MINUTE
                and used_tokens + tokens <= TOKENS_PER_MINUTE
            ):
                self._sent.append((now, texts, tokens))
                return
            wait = 60 - (now - self._sent[0][0])
            log.info("embeddings.rate_limit_wait", seconds=round(wait))
            await asyncio.sleep(wait)


def _batches(texts: list[str]) -> list[list[str]]:
    batches: list[list[str]] = []
    tokens = 0
    for text in texts:
        size = estimate_tokens(text)
        if (
            not batches
            or len(batches[-1]) >= MAX_BATCH_TEXTS
            or tokens + size > MAX_BATCH_TOKENS
        ):
            batches.append([])
            tokens = 0
        batches[-1].append(text)
        tokens += size
    return batches


class Embedder:
    def __init__(self, client: genai.Client, model: str, dimensions: int) -> None:
        self._client = client
        self.model = model
        self.dimensions = dimensions
        self._limiter = _RateLimiter()

    async def embed_documents(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for batch in _batches([chunk.embedding_text for chunk in chunks]):
            await self._limiter.acquire(len(batch), sum(map(estimate_tokens, batch)))
            vectors.extend(await self._embed(batch, attempts=6, max_wait=60))
        return vectors

    async def embed_query(self, question: str) -> list[float]:
        # El usuario está esperando: pocos reintentos y esperas cortas.
        return (await self._embed([format_query(question)], attempts=3, max_wait=8))[0]

    async def _embed(
        self, texts: list[str], attempts: int, max_wait: int
    ) -> list[list[float]]:
        # Un `Content` por texto: con varias partes en uno solo se devuelve un único vector.
        contents = [types.Content(parts=[types.Part(text=text)]) for text in texts]
        retrying = AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(multiplier=2, max=max_wait),
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    response = await self._client.aio.models.embed_content(
                        model=self.model,
                        contents=contents,
                        config=types.EmbedContentConfig(
                            output_dimensionality=self.dimensions
                        ),
                    )
        except errors.ClientError as error:
            # Un 403 en HTML no viene de la API: Google rechaza la conexión sin mirar la clave.
            if error.code == 403 and "<!DOCTYPE html" in str(error.message):
                raise RuntimeError(
                    "Google rechaza la conexión (403) desde esta red. "
                    "Revisa la VPN o el proxy, o prueba desde otra red."
                ) from None
            raise

        embeddings = response.embeddings or []
        if len(embeddings) != len(texts):
            raise ValueError(
                f"Se pidieron {len(texts)} vectores y llegaron {len(embeddings)}"
            )
        vectors = []
        for embedding in embeddings:
            values = embedding.values or []
            if len(values) != self.dimensions:
                raise ValueError(
                    f"Vector de {len(values)} valores, se esperaban {self.dimensions}"
                )
            vectors.append(normalize(values))
        return vectors


@lru_cache
def get_embedder() -> Embedder:
    settings = get_settings()
    key = settings.gemini_api_key.get_secret_value()
    if not key:
        raise RuntimeError("Falta GEMINI_API_KEY")
    return Embedder(
        genai.Client(api_key=key),
        settings.embedding_model,
        settings.embedding_dimensions,
    )
