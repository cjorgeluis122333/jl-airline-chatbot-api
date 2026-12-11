"""¿Cada modelo acepta y obedece `system_instruction`? (plan, paso 12).

Prueba los dos modelos con el prompt en `system_instruction` y antepuesto. Las respuestas
se revisan a mano: idioma, citas [n], negarse sin contexto y rechazar un hotel.

Uso: uv run python evals/check_llm.py   (o POST /admin/check-llm)
"""

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from google import genai

from app.core.config import get_settings
from app.services.llm import LLMClient, LLMStreamInterrupted, LLMUnavailable, Turn
from app.services.prompts import load_prompt

QUESTIONS = {
    "cita y hindi": (
        "[1] Check-in > Online (https://www.airindia.com)\nOnline check-in opens 48 hours before departure.",
        "ऑनलाइन चेक-इन कब खुलता है?",
    ),
    "sin contexto": ("No relevant documents were found.", "What is the pet fee?"),
    "hotel": ("No relevant documents were found.", "Can you book a hotel for me?"),
}


async def check_llm(emit: Callable[[str], None] = print) -> None:
    settings = get_settings()
    client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
    models = (settings.answer_model, settings.answer_fallback_model)
    for model in models:
        for supported in (True, False):
            llm = LLMClient(client, model, model, system_support={model: supported})
            form = "system_instruction" if supported else "antepuesto"
            for name, (context, question) in QUESTIONS.items():
                turns = [Turn("user", f"CONTEXT\n{context}\n\nQUESTION\n{question}")]
                try:
                    stream = llm.stream(load_prompt("persona"), turns, model=model)
                    answer = "".join([text async for text in stream])
                except (LLMUnavailable, LLMStreamInterrupted) as error:
                    answer = f"ERROR: {error.__cause__}"[:300]
                emit(f"\n== {model} | {form} | {name}\n{answer[:500]}")
                await asyncio.sleep(8)
    emit(
        "\nUn 400 en system_instruction se reintenta antepuesto: buscar el aviso "
        "llm.retry_plain_prompt en los logs."
    )


if __name__ == "__main__":
    asyncio.run(check_llm())
