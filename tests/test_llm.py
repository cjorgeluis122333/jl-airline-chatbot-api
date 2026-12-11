from types import SimpleNamespace

import pytest
from google.genai import errors

from app.services import llm
from app.services.llm import LLMClient, LLMStreamInterrupted, LLMUnavailable, Turn

CONTENTS = [Turn("user", "hi")]


def api_error(code: int, quota: str = "") -> errors.APIError:
    kind = errors.ClientError if code < 500 else errors.ServerError
    return kind(code, {"error": {"message": "x", "details": quota}})


class FakeModels:
    """Cada llamada consume un guion: un error, o una lista de textos y errores."""

    def __init__(self, *scripts) -> None:
        self.scripts = list(scripts)
        self.calls = []

    async def generate_content_stream(self, model, contents, config):
        self.calls.append((model, contents, config))
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script

        async def chunks():
            for item in script:
                if isinstance(item, Exception):
                    raise item
                yield SimpleNamespace(text=item)

        return chunks()


def make_client(models: FakeModels, **options) -> LLMClient:
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return LLMClient(client, "main", "backup", **options)


async def collect(client: LLMClient, **options) -> list[str]:
    return [text async for text in client.stream("SYSTEM", CONTENTS, **options)]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAIT", 0)


async def test_stream_skips_empty_chunks_and_sends_system_instruction():
    models = FakeModels([None, "Hel", "", "lo"])

    assert await collect(make_client(models)) == ["Hel", "lo"]
    model, contents, config = models.calls[0]
    assert model == "main"
    assert config.system_instruction == "SYSTEM"
    assert contents[0].parts[0].text == "hi"


@pytest.mark.parametrize("code", [429, 503])
async def test_one_retry_then_unavailable(code):
    models = FakeModels(api_error(code), api_error(code))

    with pytest.raises(LLMUnavailable):
        await collect(make_client(models))
    assert len(models.calls) == 2


async def test_timeout_is_unavailable_without_retry():
    models = FakeModels(TimeoutError())

    with pytest.raises(LLMUnavailable):
        await collect(make_client(models))
    assert len(models.calls) == 1


async def test_empty_answer_is_unavailable():
    with pytest.raises(LLMUnavailable):
        await collect(make_client(FakeModels([])))


async def test_failure_after_first_token_is_not_retried():
    models = FakeModels(["Hel", api_error(503)])
    received = []

    with pytest.raises(LLMStreamInterrupted):
        async for text in make_client(models).stream("S", CONTENTS):
            received.append(text)
    assert received == ["Hel"]
    assert len(models.calls) == 1


async def test_daily_quota_switches_to_fallback_for_a_while():
    now = [0.0]
    models = FakeModels(api_error(429, "GenerateRequestsPerDayPerProject"))
    client = make_client(models, clock=lambda: now[0])

    with pytest.raises(LLMUnavailable):
        await collect(client)

    assert len(models.calls) == 1
    assert client.preferred_model() == "backup"
    now[0] = llm.EXHAUSTED_SECONDS + 1
    assert client.preferred_model() == "main"


async def test_prompt_is_prepended_when_system_instruction_is_not_supported():
    models = FakeModels(["ok"])

    await collect(make_client(models, system_support={"main": False}))

    _, contents, config = models.calls[0]
    assert config.system_instruction is None
    assert contents[0].parts[0].text == "<instructions>\nSYSTEM\n</instructions>\n\nhi"


async def test_400_is_retried_with_the_prompt_prepended():
    models = FakeModels(api_error(400), ["ok"])

    assert await collect(make_client(models)) == ["ok"]
    assert "SYSTEM" in models.calls[1][1][0].parts[0].text
    assert models.calls[1][2].thinking_config is None


async def test_generate_joins_the_text():
    models = FakeModels([" What about ", "bags? "])

    answer = await make_client(models).generate("S", CONTENTS, max_output_tokens=100)

    assert answer == "What about bags?"
    assert models.calls[0][2].temperature == 0
