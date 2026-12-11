import uuid

from app.services.chat import (
    ChatService,
    build_context,
    cited_numbers,
    history_turns,
    trim_results,
)
from app.services.history import MemoryChatStore, Message
from app.services.llm import LLMUnavailable
from tests.fakes import FakeLLM, FakeRetrieve, result

SESSION = uuid.uuid4()


async def run(service: ChatService, message: str = "bags?") -> list:
    return [event async for event in service.respond(SESSION, message)]


def make(llm=None, retrieve=None, **options) -> ChatService:
    return ChatService(
        llm or FakeLLM(), MemoryChatStore(), retrieve or FakeRetrieve(), **options
    )


def test_context_groups_chunks_of_the_same_section():
    context, sources = build_context(
        [result(5), result(4, neighbor=True), result(9, "Domestic")]
    )

    assert [s["id"] for s in sources] == [1, 2]
    assert context.startswith(
        "[1] Baggage > International (https://www.airindia.com/baggage)\n"
        "content 4\ncontent 5\n\n[2] Baggage > Domestic"
    )


def test_context_without_results():
    assert build_context([]) == ("No relevant documents were found.", [])


def test_cited_numbers_ignores_invented_ones():
    assert cited_numbers("a [2] b [1, 3] c [9] d [2]", 3) == [1, 2, 3]


def test_trim_keeps_best_results_first():
    results = [result(i) for i in range(5)] + [result(9, neighbor=True)]

    assert [r.chunk_index for r in trim_results(results, 3, 1500)] == [0, 1, 2, 9]
    assert [r.chunk_index for r in trim_results(results, 3, 200)] == [0, 1]


def test_history_drops_oldest_and_starts_with_the_user():
    messages = [
        Message("user", "x" * 9000),
        Message("assistant", "old"),
        Message("user", "new"),
        Message("assistant", "answer"),
    ]

    assert [(t.role, t.text) for t in history_turns(messages)] == [
        ("user", "new"),
        ("model", "answer"),
    ]


async def test_first_message_streams_and_is_saved_without_rewriting():
    llm, retrieve = FakeLLM(), FakeRetrieve()
    service = make(llm, retrieve)

    events = await run(service)

    assert [e.name for e in events] == ["meta", "delta", "delta", "done"]
    assert events[0].data["sources"][0]["url"].startswith("https://")
    assert events[-1].data["cited"] == [1]
    assert events[-1].data["fallback"] is False
    assert retrieve.calls == [("bags?", 5, 4000)]
    assert not llm.rewrites
    user, assistant = await service.store.all(SESSION)
    assert (user.content, assistant.content) == ("bags?", "Hello [1]")
    assert assistant.status == "ok"
    assert assistant.id == events[-1].data["message_id"]
    assert llm.calls[0][1][-1].text.startswith("CONTEXT\n[1] Baggage")


async def test_follow_up_is_rewritten_only_for_the_search():
    llm, retrieve = FakeLLM(), FakeRetrieve()
    service = make(llm, retrieve)
    await run(service, "international baggage?")

    events = await run(service, "and in business?")

    assert retrieve.calls[-1][0] == "standalone question"
    assert events[0].data["rewritten_question"] == "standalone question"
    turns = llm.calls[-1][1]
    assert [t.role for t in turns] == ["user", "model", "user"]
    assert turns[0].text == "international baggage?"  # sin el contexto anterior
    assert turns[-1].text.endswith("QUESTION\nand in business?")


async def test_failed_rewrite_uses_the_original_message():
    for rewrite in (LLMUnavailable(), "", "x" * 400):
        retrieve = FakeRetrieve()
        service = make(FakeLLM(rewrite=rewrite), retrieve)
        await run(service, "first")
        await run(service, "second")

        assert retrieve.calls[-1][0] == "second"


async def test_fallback_gets_a_smaller_context():
    llm = FakeLLM(failing=("main",))
    retrieve = FakeRetrieve([result(i, f"S{i}") for i in range(5)])

    events = await run(make(llm, retrieve))

    assert [model for model, _ in llm.calls] == ["main", "backup"]
    assert len(events[0].data["sources"]) == 3
    assert events[-1].data["fallback"] is True
    assert len(retrieve.calls) == 1  # no gasta otro embedding


async def test_errors_are_reported_and_saved():
    cases = [
        (make(FakeLLM(failing=("main", "backup"))), "llm_unavailable", ["error"]),
        (
            make(retrieve=FakeRetrieve(error=RuntimeError())),
            "retrieval_unavailable",
            ["error"],
        ),
        (
            make(FakeLLM(interrupt=True)),
            "stream_interrupted",
            ["meta", "delta", "delta", "error"],
        ),
    ]
    for service, code, names in cases:
        events = await run(service)

        assert [e.name for e in events] == names
        assert events[-1].data["code"] == code
        assert [m.status for m in await service.store.all(SESSION)] == ["error"] * 2
        assert await service.store.recent(SESSION, 10) == []


async def test_disconnect_saves_the_partial_answer():
    service = make()
    events = service.respond(SESSION, "bags?")
    await anext(events)  # meta
    await anext(events)  # primer delta

    await events.aclose()

    _, assistant = await service.store.all(SESSION)
    assert (assistant.content, assistant.status) == ("Hello ", "interrupted")


async def test_session_has_a_message_limit():
    service = make(max_session_messages=2)
    await run(service)

    events = await run(service)

    assert [e.data["code"] for e in events] == ["session_full"]


async def test_history_failure_does_not_stop_the_answer():
    class Broken(MemoryChatStore):
        async def message_count(self, session_id):
            raise OSError

        async def save(self, *args):
            raise OSError

    service = ChatService(FakeLLM(), Broken(), FakeRetrieve())

    events = await run(service)

    assert events[-1].name == "done"
    assert events[-1].data["message_id"] is None
