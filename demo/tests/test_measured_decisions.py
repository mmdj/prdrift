"""Every number of a measured decision stands in the documents the page names as its sources."""

import re
from pathlib import Path

import pytest

from demo.measured_decisions import MEASURED_DECISIONS, MeasuredDecision

REPOSITORY_FOLDER = Path(__file__).parents[2]
KEYWORD_SEARCH, PIECE_COUNT, RERANKER = MEASURED_DECISIONS

ONE_PIECE_TABLE = (
    "| Model | Dev, top 5 | Dev, top 20 | Set (b), top 5 | Set (b), top 10 | Set (b), top 20 |"
)
SEVERAL_PIECES_TABLE = "| Model | Dev, top 5 | Dev, top 20 | Set (b), top 5 | Set (b), top 20 |"
RERANKER_TABLE = (
    "| Model | Hebrew, top 5 | English, top 5 | Both, top 20 | Seconds per requirement |"
)


def read_sources(decision: MeasuredDecision) -> str:
    """Return the documents the page names as the sources, every line break as a space."""
    texts = [
        (REPOSITORY_FOLDER / source).read_text(encoding="utf-8") for source in decision.sources
    ]
    return " ".join("\n".join(texts).split())


def read_row(decision: MeasuredDecision, header: str, model: str) -> dict[str, str]:
    """Return the row of the model in the table with this header, by the names of the columns."""
    document = (REPOSITORY_FOLDER / decision.sources[0]).read_text(encoding="utf-8")
    table = document[document.index(header) :].split("\n\n")[0].splitlines()
    names = split_row(header)
    rows = [dict(zip(names, split_row(line), strict=True)) for line in table[2:]]
    return next(row for row in rows if row["Model"] == model)


def split_row(line: str) -> list[str]:
    return [cell.strip().strip("`") for cell in line.strip("|").split("|")]


def read_english_count(cell: str) -> tuple[int, int]:
    """Return "7 / 6 of 9", English / Hebrew, as (7, 9); one count is for both languages."""
    match = re.fullmatch(r"(\d+)(?: / \d+)? of (\d+)", cell)
    assert match is not None
    return int(match[1]), int(match[2])


def test_keyword_search_numbers_are_those_of_the_two_documents():
    sources = read_sources(KEYWORD_SEARCH)
    meaning, hybrid, better_query = (option.right for option in KEYWORD_SEARCH.options)
    total = KEYWORD_SEARCH.total

    # Shares of 20 requirements: English, then Hebrew.
    assert f"recall@5: bge-m3 {18 / total:.2f} en / {meaning / total:.2f} he" in sources
    assert (
        f"hybrid lifted English to {19 / total:.2f} and dropped Hebrew to {hybrid / total:.2f}"
        in sources
    )
    row = read_row(KEYWORD_SEARCH, ONE_PIECE_TABLE, "bge-m3")
    # One count: the same in English and in Hebrew.
    assert row["Dev, top 5"] == f"{better_query} of {total}"
    assert "18, 19 and 19" in KEYWORD_SEARCH.conclusion


def test_piece_counts_are_those_of_the_decision_record():
    qwen = read_row(PIECE_COUNT, SEVERAL_PIECES_TABLE, "Qwen3-Embedding-0.6B")
    voyage = read_row(PIECE_COUNT, SEVERAL_PIECES_TABLE, "voyage-4")

    assert [(option.right, PIECE_COUNT.total) for option in PIECE_COUNT.options] == [
        read_english_count(row[column])
        for row in (qwen, voyage)
        for column in ("Set (b), top 5", "Set (b), top 20")
    ]


def test_twenty_pieces_gave_no_false_alarm():
    sources = read_sources(PIECE_COUNT)

    assert "no false alarm in 40 checks" in PIECE_COUNT.conclusion
    assert "20 chunks of a real search (2026-12-17, 76 calls) | 0.00 / 0.00 |" in sources
    assert "32 of the 40 calls were `DONE` and 8 were `NEEDS_DECISION`" in sources


def test_reranker_numbers_are_those_of_the_method():
    sources = read_sources(RERANKER)
    rows = [
        read_row(RERANKER, RERANKER_TABLE, model)
        for model in (
            "none",
            "bge-reranker-base (Cloudflare)",
            "bge-reranker-v2-m3 (this CPU)",
            "Voyage rerank-3",
        )
    ]

    assert [f"{option.right} of {RERANKER.total}" for option in RERANKER.options] == [
        row["Hebrew, top 5"] for row in rows
    ]
    assert all(row["Both, top 20"] == "20 of 20" for row in rows)
    for option, row in zip(RERANKER.options[1:], rows[1:], strict=True):
        assert option.detail.startswith(f"+{row['Seconds per requirement']} s")
    assert "from 18 to 20 with rerank-3" in RERANKER.conclusion
    assert "rerank-3 lifted Hebrew from 18 of 20 to 20 of 20" in sources
    assert "for 5 of 8 requirements, not 4" in RERANKER.conclusion
    assert "for 5 of 8 instead of 4 of 8" in " ".join(sources.split())


@pytest.mark.parametrize("decision", MEASURED_DECISIONS, ids=lambda decision: decision.title)
def test_no_option_has_more_right_answers_than_cases(decision: MeasuredDecision):
    assert all(0 <= option.right <= decision.total for option in decision.options)
