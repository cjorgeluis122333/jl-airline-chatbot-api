from pathlib import Path

from app.services.chunking import (
    MAX_TOKENS,
    chunk_markdown,
    clean_inline,
    load_documents,
)
from evals.run_eval import CASES

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge" / "static"
HEADER = "# {title}\n\nSource: Air India\nURL: https://example.com\nCategory: Test\n\n"


def make(body: str, title: str = "Test"):
    return chunk_markdown(HEADER.format(title=title) + body, "test.md").chunks


def test_clean_inline():
    assert (
        clean_inline("save \\*20% on [the site](https://a.com/x_(1))")
        == "save *20% on the site"
    )
    assert clean_inline("Malaysia,<br>Philippines") == "Malaysia, Philippines"
    assert clean_inline("North<br>America") == "North America"


def test_links_and_menus_are_removed():
    chunks = make(
        "## Menu\n\nSee below.\n\n[Learn More](https://a.com)\n\n"
        "- [One](https://www.airindia.com/one)\n- [Two](https://www.airindia.com/two)\n"
    )
    assert [c.content for c in chunks] == ["See below."]


def test_faq_question_keeps_subheadings():
    chunks = make(
        "## Bags\n\n### What size?\n\n#### Carry-on\n\n55 cm\n\n#### Checked\n\n158 cm\n",
        title="Baggage FAQs",
    )
    assert len(chunks) == 1
    assert chunks[0].section_path == "Bags > What size?"
    assert "Carry-on\n55 cm" in chunks[0].content
    assert "Checked\n158 cm" in chunks[0].content


def test_short_section_joins_next_sibling():
    chunks = make("## Short\n\nTiny.\n\n## Long\n\n" + "word " * 100)
    assert len(chunks) == 1
    assert chunks[0].content.startswith("Short\nTiny.")


def test_wide_table_rows_become_text_without_empty_cells():
    chunks = make(
        "## T\n\n| From | To | A | B | C | D |\n|---|---|---|---|---|---|\n| India | China | 1 |  | 3 | 4 |\n"
    )
    assert chunks[0].content == "India -> China. A: 1; C: 3; D: 4"


def test_long_table_repeats_header_and_short_notes():
    rows = "".join(f"| Region{i // 30} | City{i} | {i} |\n" for i in range(90))
    chunks = make(
        f"## T\n\n| Region | City | Charge |\n|---|---|---|\n{rows}\nTaxes apply.\n"
    )
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.content.startswith("| Region | City | Charge |")
        assert chunk.content.endswith("Taxes apply.")
    assert sum(chunk.content.count("| City") - 1 for chunk in chunks) == 90


def test_real_documents():
    documents = load_documents(KNOWLEDGE_DIR)
    assert len(documents) == 16
    for document in documents:
        assert document.source_url.startswith("https://")
        for chunk in document.chunks:
            assert chunk.content
            assert chunk.token_count <= MAX_TOKENS
            assert "](http" not in chunk.content


def test_eval_cases_exist_in_chunks():
    documents = {d.path: d for d in load_documents(KNOWLEDGE_DIR)}
    missing = [
        case
        for case in CASES
        if not any(
            case.text.lower() in f"{c.section_path}\n{c.content}".lower()
            for c in documents[case.path].chunks
        )
    ]
    assert not missing
