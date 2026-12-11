"""Respuestas con Gemini y Gemma de respaldo (`PLAN_ANSWER_AND_CONVERSATION.md`, sección 5).

`LLMClient` habla con un modelo cada vez; cuándo pasar al respaldo lo decide `chat.py`,
que además tiene que recortar el contexto.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import structlog
from google import genai
from google.genai import errors, types
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_fixed

from app.core.config import get_settings

log = structlog.get_logger(__name__)

FIRST_TOKEN_TIMEOUT = 15.0
NEXT_TOKEN_TIMEOUT = 30.0
GENERATE_TIMEOUT = 8.0
EXHAUSTED_SECONDS = 15 * 60  # tiempo usando el respaldo tras agotar la cuota diaria
RETRY_WAIT = 1.0


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "model"]
    text: str


class LLMUnavailable(Exception):
    """El modelo ha fallado antes de escribir nada: se puede probar con otro."""


class LLMStreamInterrupted(Exception):
    """El modelo ha fallado con la respuesta a medias."""


def _is_daily_quota(error: BaseException) -> bool:
    return (
        isinstance(error, errors.APIError)
        and error.code == 429
        and "PerDay" in str(error.details)
    )


def _is_retryable(error: BaseException) -> bool:
    return (
        isinstance(error, errors.APIError)
        and (error.code == 429 or error.code >= 500)
        and not _is_daily_quota(error)
    )


class LLMClient:
    def __init__(
        self,
        client: genai.Client,
        model: str,
        fallback_model: str,
        *,
        system_support: dict[str, bool] | None = None,
        temperature: float = 0.3,
        max_output_tokens: int = 800,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self.model = model
        self.fallback_model = fallback_model
        self._system_support = system_support or {}
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._clock = clock
        self._exhausted_until = 0.0

    def preferred_model(self) -> str:
        if self._clock() < self._exhausted_until:
            return self.fallback_model
        return self.model

    async def stream(
        self, system: str, contents: Sequence[Turn], *, model: str | None = None
    ) -> AsyncIterator[str]:
        model = model or self.preferred_model()
        try:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(_is_retryable),
                stop=stop_after_attempt(2),
                wait=wait_fixed(RETRY_WAIT),
                reraise=True,
            ):
                with attempt:
                    async with asyncio.timeout(FIRST_TOKEN_TIMEOUT):
                        chunks = await self._open(
                            model,
                            system,
                            contents,
                            temperature=self._temperature,
                            max_output_tokens=self._max_output_tokens,
                        )
                        first = await self._next_text(chunks)
        except Exception as error:  # cualquier fallo aquí permite usar el respaldo
            self._record_failure(model, error)
            raise LLMUnavailable(model) from error
        if first is None:
            log.warning("llm.empty_answer", model=model)
            raise LLMUnavailable(model)

        yield first
        while True:
            try:
                async with asyncio.timeout(NEXT_TOKEN_TIMEOUT):
                    text = await self._next_text(chunks)
            except Exception as error:
                self._record_failure(model, error)
                raise LLMStreamInterrupted(model) from error
            if text is None:
                return
            yield text

    async def generate(
        self, system: str, contents: Sequence[Turn], *, max_output_tokens: int
    ) -> str:
        """Respuesta corta sin streaming (reescritura de preguntas)."""
        model = self.preferred_model()
        try:
            async with asyncio.timeout(GENERATE_TIMEOUT):
                chunks = await self._open(
                    model,
                    system,
                    contents,
                    temperature=0.0,
                    max_output_tokens=max_output_tokens,
                )
                parts = []
                while (text := await self._next_text(chunks)) is not None:
                    parts.append(text)
        except Exception as error:
            self._record_failure(model, error)
            raise LLMUnavailable(model) from error
        return "".join(parts).strip()

    @staticmethod
    async def _next_text(
        chunks: AsyncIterator[types.GenerateContentResponse],
    ) -> str | None:
        async for chunk in chunks:
            if chunk.text:
                return chunk.text
        return None

    async def _open(
        self,
        model: str,
        system: str,
        contents: Sequence[Turn],
        *,
        temperature: float,
        max_output_tokens: int,
    ) -> AsyncIterator[types.GenerateContentResponse]:
        """Abre el stream. Ante un 400 repite sin `system_instruction` ni `thinking_config`."""
        plain = not self._system_support.get(model, True)
        try:
            return await self._request(
                model, system, contents, temperature, max_output_tokens, plain
            )
        except errors.ClientError as error:
            if error.code != 400 or plain:
                raise
            log.warning("llm.retry_plain_prompt", model=model, error=str(error)[:300])
            return await self._request(
                model, system, contents, temperature, max_output_tokens, True
            )

    async def _request(
        self,
        model: str,
        system: str,
        contents: Sequence[Turn],
        temperature: float,
        max_output_tokens: int,
        plain: bool,
    ) -> AsyncIterator[types.GenerateContentResponse]:
        turns = list(contents)
        if plain:
            first = turns[0]
            turns[0] = Turn(
                first.role, f"<instructions>\n{system}\n</instructions>\n\n{first.text}"
            )
        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            system_instruction=None if plain else system,
            thinking_config=None
            if plain
            else types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
        )
        return await self._client.aio.models.generate_content_stream(
            model=model,
            contents=[
                types.Content(role=turn.role, parts=[types.Part(text=turn.text)])
                for turn in turns
            ],
            config=config,
        )

    def _record_failure(self, model: str, error: Exception) -> None:
        if model == self.model and _is_daily_quota(error):
            self._exhausted_until = self._clock() + EXHAUSTED_SECONDS
            log.warning("llm.quota_exhausted", model=model)
        message = str(error)[:300]
        if "<!DOCTYPE html" in message:  # 403 de red, no de la API (ver embeddings.py)
            message = "Google rechaza la conexión desde esta red (403)"
        log.warning(
            "llm.failed", model=model, error=type(error).__name__, detail=message
        )


@lru_cache
def get_llm() -> LLMClient:
    settings = get_settings()
    key = settings.gemini_api_key.get_secret_value()
    if not key:
        raise RuntimeError("Falta GEMINI_API_KEY")
    return LLMClient(
        genai.Client(api_key=key),
        settings.answer_model,
        settings.answer_fallback_model,
        system_support={
            settings.answer_model: settings.answer_supports_system_instruction,
            settings.answer_fallback_model: settings.answer_fallback_supports_system_instruction,
        },
        temperature=settings.answer_temperature,
        max_output_tokens=settings.answer_max_output_tokens,
    )
