"""Prompts del sistema, escritos en `app/prompts/*.md`."""

from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


@lru_cache
def load_prompt(name: str) -> str:
    text = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"El prompt {name}.md está vacío")
    return text
