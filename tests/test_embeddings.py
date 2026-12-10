import math
from types import SimpleNamespace

import pytest
from google.genai import errors

from app.services.chunking import Chunk
from app.services.embeddings import Embedder, format_query


class FakeModels:
    def __init__(self, failures: int = 0, dimensions: int = 4, drop: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.failures, self.dimensions, self.drop = failures, dimensions, drop

    async def embed_content(self, model, contents, config):
        if self.failures:
            self.failures -= 1
            raise errors.ClientError(429, {"error": {"message": "quota"}})
        self.calls.append([content.parts[0].text for content in contents])
        assert all(len(content.parts) == 1 for content in contents)
        vectors = [SimpleNamespace(values=[3.0] * self.dimensions) for _ in contents]
        return SimpleNamespace(embeddings=vectors[: len(vectors) - self.drop])


def make_embedder(models: FakeModels) -> Embedder:
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return Embedder(client, "fake", 4)


def chunks(count: int) -> list[Chunk]:
    return [Chunk("Doc", "Section", f"text {i}") for i in range(count)]


async def test_documents_are_batched_prefixed_and_normalized(monkeypatch):
    async def no_wait(*_):
        pass

    models = FakeModels()
    embedder = make_embedder(models)
    monkeypatch.setattr(embedder._limiter, "acquire", no_wait)

    vectors = await embedder.embed_documents(chunks(250))

    assert [len(call) for call in models.calls] == [100, 100, 50]
    assert models.calls[0][0] == "title: Doc > Section | text: text 0"
    assert len(vectors) == 250
    assert math.isclose(math.hypot(*vectors[0]), 1.0)


async def test_query_prefix_and_retry_on_429(monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("asyncio.sleep", no_sleep)
    models = FakeModels(failures=1)

    await make_embedder(models).embed_query("bags?")

    assert models.calls == [[format_query("bags?")]]


async def test_html_403_is_explained():
    class Blocked:
        async def embed_content(self, **_):
            raise errors.ClientError(
                403, {"message": "<!DOCTYPE html>", "status": "Forbidden"}
            )

    with pytest.raises(RuntimeError, match="VPN"):
        await make_embedder(Blocked()).embed_query("bags?")


@pytest.mark.parametrize("models", [FakeModels(drop=1), FakeModels(dimensions=3)])
async def test_wrong_response_is_rejected(models):
    with pytest.raises(ValueError):
        await make_embedder(models).embed_query("bags?")
