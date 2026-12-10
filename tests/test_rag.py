from app.services.rag import SearchResult, _within_budget, deduplicate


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
