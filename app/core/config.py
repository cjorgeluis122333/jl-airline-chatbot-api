"""Configuración de la aplicación, leída del entorno y de `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    gemini_api_key: SecretStr = SecretStr("")
    database_url: SecretStr = SecretStr("")
    # Protege /admin/*; vacío = esas rutas no existen.
    admin_token: SecretStr = SecretStr("")

    answer_model: str = "gemini-3.5-flash-lite"
    answer_fallback_model: str = "gemma-4-26b-a4b-it"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = 768

    # Se fija con evals/run_eval.py; 0 = sin umbral.
    rag_min_similarity: float = 0.0

    # `production` activa la cookie `Secure; SameSite=None; Partitioned`.
    environment: Literal["local", "production"] = "local"
    session_secret: SecretStr = SecretStr("")  # vacío = el chat responde 503
    frontend_origin: str = ""

    answer_temperature: float = 0.3
    answer_max_output_tokens: int = 800
    # False = el system prompt va antepuesto al primer turno del usuario.
    answer_supports_system_instruction: bool = True
    answer_fallback_supports_system_instruction: bool = True

    chat_history_messages: int = 10
    chat_max_message_chars: int = 1000
    chat_max_session_messages: int = 50

    # Sintaxis de `limits`; ajustar a las cuotas gratuitas de AI Studio.
    rate_limit_session: str = "6/minute"
    rate_limit_ip: str = "20/minute;200/day"
    rate_limit_global: str = "10/minute;500/day"

    @property
    def allowed_frontend_origins(self) -> list[str]:
        """Orígenes CORS configurados en `FRONTEND_ORIGIN`.

        Se acepta una lista separada por comas para poder usar el frontend desplegado
        y uno o varios frontends locales durante el desarrollo.
        """
        return [
            origin.strip().rstrip("/")
            for origin in self.frontend_origin.replace("\n", ",").split(",")
            if origin.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
