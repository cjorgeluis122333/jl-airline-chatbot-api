"""Dobles sin red para el chat."""

from app.services.llm import LLMStreamInterrupted, LLMUnavailable
from app.services.rag import SearchResult


def result(
    index: int = 0,
    section: str = "International",
    tokens: int = 100,
    neighbor: bool = False,
    document: int = 1,
) -> SearchResult:
    return SearchResult(
        document,
        index,
        "baggage/a.md",
        "Baggage",
        "https://www.airindia.com/baggage",
        section,
        f"content {index}",
        tokens,
        0.8,
        neighbor,
    )


class FakeLLM:
    model = "main"
    fallback_model = "backup"

    def __init__(
        self,
        answer: tuple[str, ...] = ("Hello ", "[1]"),
        failing: tuple[str, ...] = (),
        interrupt: bool = False,
        rewrite: str | Exception = "standalone question",
    ) -> None:
        self.answer, self.failing = answer, failing
        self.interrupt, self.rewrite = interrupt, rewrite
        self.calls: list[tuple[str, list]] = []
        self.rewrites: list[str] = []

    def preferred_model(self) -> str:
        return self.model

    async def stream(self, system, contents, *, model=None):
        self.calls.append((model, list(contents)))
        if model in self.failing:
            raise LLMUnavailable(model)
        for text in self.answer:
            yield text
        if self.interrupt:
            raise LLMStreamInterrupted(model)

    async def generate(self, system, contents, *, max_output_tokens):
        self.rewrites.append(contents[0].text)
        if isinstance(self.rewrite, Exception):
            raise self.rewrite
        return self.rewrite


class FakeRetrieve:
    def __init__(self, results=None, error: Exception | None = None) -> None:
        self.results = [result()] if results is None else results
        self.error = error
        self.calls: list[tuple[str, int, int]] = []

    async def __call__(self, question: str, k: int, max_tokens: int):
        self.calls.append((question, k, max_tokens))
        if self.error:
            raise self.error
        return self.results
