"""Esquemas de la API del chat."""

from datetime import datetime

from pydantic import BaseModel, field_validator

from app.core.config import get_settings


class ChatRequest(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def check_length(cls, value: str) -> str:
        value = value.strip()
        limit = get_settings().chat_max_message_chars
        if not 1 <= len(value) <= limit:
            raise ValueError(f"The message must have between 1 and {limit} characters")
        return value


class Source(BaseModel):
    id: int
    title: str
    section: str
    url: str


class ChatResponse(BaseModel):
    message_id: int | None
    answer: str
    sources: list[Source]
    cited: list[int]
    model: str


class HistoryMessage(BaseModel):
    id: int
    role: str
    content: str
    status: str
    sources: list[Source]
    created_at: datetime
