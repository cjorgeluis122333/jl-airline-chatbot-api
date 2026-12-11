from types import SimpleNamespace

import pytest

from app.services.rag import SearchResult, _within_budget, deduplicate, search


def result(
    index: int, content: str, tokens: int = 100, neighbor: bool = False
) -> SearchResult:
    return SearchResult(
        1, index, "a.md", "A", "https://x", "S", content, tokens, 0.5, neighbor
    )


def test_deduplicate_keeps_first_and_respects_different_numbers():
    base = "the checked baggage allowance for economy passengers on this route is {} kg per person"
    results = [
        result(0, base.format(23)),
        result(1, base.format(23)),
        result(2, base.format(32)),
    ]
    assert [r.chunk_index for r in deduplicate(results)] == [0, 2]


def test_budget_drops_neighbors_before_results():
    best = [result(5, "a"), result(9, "b")]
    extra = {(1, 5): [result(4, "c", neighbor=True), result(6, "d", neighbor=True)]}
    assert [r.chunk_index for r in _within_budget(best, extra, None)] == [4, 5, 6, 9]
    assert [r.chunk_index for r in _within_budget(best, extra, 300)] == [4, 5, 9]
    assert [r.chunk_index for r in _within_budget(best, extra, 50)] == [5]


@pytest.mark.parametrize(("threshold", "expected"), [(0.75, [0, 1]), (0.85, [])])
async def test_threshold_only_looks_at_the_best_result(threshold, expected):
    def row(index: int, content: str, distance: float):
        chunk = SimpleNamespace(
            document_id=1, chunk_index=index, section_path="S", content=content, token_count=1
        )
        document = SimpleNamespace(path="a.md", title="A", source_url="https://x")
        return chunk, document, distance

    class Session:
        async def execute(self, _):
            return [row(0, "first", 0.2), row(1, "second", 0.4)]

    class Embedder:
        model = "fake"

        async def embed_query(self, _):
            return [1.0] * 768

    results = await search(
        Session(), "q", min_similarity=threshold, neighbors=False, embedder=Embedder()
    )

    assert [r.chunk_index for r in results] == expected

