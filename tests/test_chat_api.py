import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api import deps
from app.api.routes import chat
from app.core.config import get_settings
from app.core.security import SESSION_COOKIE, RateLimiter, read_session, sign_session
from app.services.chat import ChatService
from app.services.history import MemoryChatStore
from tests.fakes import FakeLLM, FakeRetrieve

SECRET = "test-secret"


@pytest.fixture
def store():
    return MemoryChatStore()


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def client(monkeypatch, store, llm):
    settings = get_settings()
    monkeypatch.setattr(settings, "session_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "frontend_origin", "https://front.example/")
    monkeypatch.setattr(settings, "environment", "local")
    limiter = RateLimiter("3/minute", "100/minute", "100/minute")
    monkeypatch.setattr(deps, "get_rate_limiter", lambda: limiter)
    app = FastAPI()
    app.include_router(chat.router)
    service = ChatService(llm, store, FakeRetrieve())
    app.dependency_overrides[deps.get_chat_service] = lambda: service
    app.dependency_overrides[deps.get_store] = lambda: store
    return TestClient(app)


def ask(client, message="bags?", path="/chat", **options):
    return client.post(path, json={"message": message}, **options)


def session_of(client) -> uuid.UUID | None:
    return read_session(client.cookies.get(SESSION_COOKIE), SECRET)


def test_stream_sends_events_in_order(client):
    response = ask(client, path="/chat/stream")

    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert SESSION_COOKIE in response.headers["set-cookie"]
    blocks = [b.split("\n") for b in response.text.strip().split("\n\n")]
    assert [b[0] for b in blocks] == [
        "event: meta",
        "event: delta",
        "event: delta",
        "event: done",
    ]
    assert json.loads(blocks[1][1].removeprefix("data: ")) == {"text": "Hello "}
    assert not deps.busy_sessions


def test_json_answer_and_history(client):
    body = ask(client).json()

    assert body["answer"] == "Hello [1]"
    assert body["cited"] == [1]
    assert body["sources"][0]["title"] == "Baggage"
    history = client.get("/chat/history").json()
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[1]["sources"][0]["url"].startswith("https://")


def test_cookie_is_reused_and_tampering_starts_a_new_session(client):
    ask(client)
    first = session_of(client)
    ask(client)
    assert session_of(client) == first

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, sign_session(first, "other-secret"))
    assert client.get("/chat/history").json() == []


def test_delete_clears_the_cookie(client):
    ask(client)

    response = client.delete("/chat/session")

    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_production_cookie_is_cross_site(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "environment", "production")

    cookie = ask(client).headers["set-cookie"]

    for attribute in ("HttpOnly", "Secure", "SameSite=None", "Partitioned"):
        assert attribute in cookie


@pytest.mark.parametrize("message", ["", "   ", "x" * 1001])
def test_message_length(client, message):
    assert ask(client, message).status_code == 422


def test_only_json_is_accepted(client):
    response = client.post(
        "/chat", content='{"message": "hi"}', headers={"Content-Type": "text/plain"}
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        ("https://front.example", 200),
        ("http://testserver", 200),  # /docs
        ("https://evil.example", 403),
    ],
)
def test_origin(client, origin, status):
    assert ask(client, headers={"Origin": origin}).status_code == status


def test_multiple_frontend_origins(client, monkeypatch):
    monkeypatch.setattr(
        get_settings(),
        "frontend_origin",
        "https://front.example/, http://localhost:3000,\nhttp://127.0.0.1:5173/",
    )

    for origin in (
        "https://front.example",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
    ):
        assert ask(client, headers={"Origin": origin}).status_code == 200


def test_empty_frontend_origin_is_not_allowed(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "frontend_origin", "")

    assert ask(client, headers={"Origin": "https://front.example"}).status_code == 403


def test_rate_limit_returns_retry_after(client):
    ask(client)  # sin cookie: cuenta para la IP
    for _ in range(3):
        assert ask(client).status_code == 200

    response = ask(client, path="/chat/stream")

    assert response.status_code == 429
    assert 0 < int(response.headers["retry-after"]) <= 60
    assert "wait" in response.json()["detail"]


def test_one_request_at_a_time_per_session(client):
    session_id = uuid.uuid4()
    client.cookies.set(SESSION_COOKIE, sign_session(session_id, SECRET))
    deps.busy_sessions.add(session_id)
    try:
        assert ask(client).status_code == 409
    finally:
        deps.busy_sessions.discard(session_id)


def test_llm_failure_is_503(client, llm):
    llm.failing = ("main", "backup")

    assert ask(client).status_code == 503
    assert not deps.busy_sessions


def test_without_secret_the_chat_is_disabled(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_secret", SecretStr(""))

    assert ask(client).status_code == 503
