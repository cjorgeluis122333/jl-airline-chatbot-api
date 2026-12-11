"""Configuración de la aplicación, leída del entorno y de `.env`."""

from functools import lru_cache
from pathlib import Path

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
