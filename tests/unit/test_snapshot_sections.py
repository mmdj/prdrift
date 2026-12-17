"""Tests for cutting a snapshot into the sections that are embedded (PRD F-10)."""

import pytest

from prdrift.domain.models import Anchor, Snapshot
from prdrift.domain.snapshot import (
    MAX_HEADING_PATH_CHARACTERS,
    MAX_SECTION_CHARACTERS,
    build_markdown_anchors,
    compute_sha256,
    cut_into_sections,
)


def make_snapshot(markdown: str, anchors: tuple[Anchor, ...] | None = None) -> Snapshot:
    content_hash = compute_sha256(markdown.encode())
    return Snapshot(
        source_kind="markdown",
        source_name="prd.md",
        source_hash=content_hash,
        content_hash=content_hash,
        markdown=markdown,
        anchors=build_markdown_anchors(markdown) if anchors is None else anchors,
        comments=(),
    )


def cut(markdown: str) -> list[tuple[str, str]]:
    """Return (anchor id, text) of every section."""
    return [
        (section.anchor_id, section.text) for section in cut_into_sections(make_snapshot(markdown))
    ]


def test_each_heading_with_its_text_is_a_section_under_its_heading_path():
    markdown = (
        "# Pricing\n\nAll prices are in euro.\n\n## Discounts\n\n- 10% from 100.\n- Max 50%.\n"
    )

    assert cut(markdown) == [
        ("p-0000", "Pricing\n\nAll prices are in euro."),
        ("p-0002", "Pricing > Discounts\n\n- 10% from 100.\n- Max 50%."),
    ]


def test_a_document_without_headings_is_one_section():
    assert cut("First rule.\n\nSecond rule.\n") == [("p-0000", "First rule.\n\nSecond rule.")]


def test_text_before_the_first_heading_is_a_section_without_a_heading_line():
    assert cut("Intro.\n\n# Pricing\n\nRule.\n") == [
        ("p-0000", "Intro."),
        ("p-0001", "Pricing\n\nRule."),
    ]


@pytest.mark.parametrize("markdown", ["", "\n\n  \n"], ids=["empty", "blank lines"])
def test_a_document_without_text_has_no_sections(markdown):
    assert cut(markdown) == []


def test_a_heading_with_no_text_is_its_own_section():
    # The second and the last heading may be the whole requirement.
    markdown = "# Features\n\nIntro.\n\n## Export to PDF\n\n## Import\n\nFrom CSV.\n\n# Dark mode\n"

    assert cut(markdown) == [
        ("p-0000", "Features\n\nIntro."),
        ("p-0002", "Features\n\n## Export to PDF"),
        ("p-0003", "Features > Import\n\nFrom CSV."),
        ("p-0005", "# Dark mode"),
    ]


def test_a_heading_followed_only_by_deeper_headings_is_not_repeated_as_a_section():
    assert cut("# Pricing\n\n## Discounts\n\nMax 50%.\n") == [
        ("p-0001", "Pricing > Discounts\n\nMax 50%.")
    ]


def test_two_headings_with_the_same_text_are_two_sections():
    assert cut("# Rules\n\nFirst.\n\n# Rules\n\nSecond.\n") == [
        ("p-0000", "Rules\n\nFirst."),
        ("p-0002", "Rules\n\nSecond."),
    ]


def test_hebrew_headings_cut_the_document_too():
    discounts = "\u05d4\u05e0\u05d7\u05d5\u05ea"
    limit = "\u05de\u05d2\u05d1\u05dc\u05d4"

    assert cut(f"# {discounts}\n\n10%.\n\n## {limit}\n\n50%.\n") == [
        ("p-0000", f"{discounts}\n\n10%."),
        ("p-0002", f"{discounts} > {limit}\n\n50%."),
    ]


def test_a_long_section_is_cut_between_paragraphs():
    paragraphs = [letter * 1500 for letter in "abcde"]
    markdown = "# Pricing\n\n" + "\n\n".join(paragraphs) + "\n"

    assert cut(markdown) == [
        ("p-0000", "Pricing\n\n" + "\n\n".join(paragraphs[:2])),
        ("p-0003", "Pricing\n\n" + "\n\n".join(paragraphs[2:4])),
        ("p-0005", "Pricing\n\n" + paragraphs[4]),
    ]


def test_a_paragraph_of_several_lines_is_not_cut_when_it_fits():
    # The second paragraph does not fit next to the first one, so it moves as a whole.
    first = "a" * 3000
    second = "\n".join(["b" * 900, "c" * 900])

    assert [text for _, text in cut(f"{first}\n\n{second}\n")] == [first, second]


def test_a_long_table_is_cut_between_its_rows():
    rows = [f"| {number} | {'x' * 90} |" for number in range(100)]

    texts = [text for _, text in cut("\n".join(rows) + "\n")]

    assert "\n".join(texts).splitlines() == rows
    assert all(len(text) <= MAX_SECTION_CHARACTERS for text in texts)


def test_one_line_above_the_limit_is_cut_into_numbered_pieces_of_one_anchor():
    long_line = "".join(str(number % 10) for number in range(MAX_SECTION_CHARACTERS * 2 + 5))

    sections = cut_into_sections(make_snapshot(f"Before.\n\n{long_line}\n\nAfter.\n"))

    assert [(section.anchor_id, section.part_number) for section in sections] == [
        ("p-0000", 1),
        ("p-0001", 1),
        ("p-0001", 2),
        ("p-0001", 3),
        ("p-0002", 1),
    ]
    assert "".join(section.text for section in sections[1:4]) == long_line


def test_a_section_of_exactly_the_limit_is_not_cut():
    assert len(cut("x" * MAX_SECTION_CHARACTERS)) == 1
    assert len(cut("x" * (MAX_SECTION_CHARACTERS + 1))) == 2


def test_a_very_long_heading_path_keeps_the_heading_of_the_section_itself():
    [(_, text)] = cut(f"# {'h' * 3000}\n\n## Discounts\n\nRule.\n")

    heading_line, _, body = text.partition("\n\n")
    assert len(heading_line) == MAX_HEADING_PATH_CHARACTERS
    assert heading_line.endswith("hhh > Discounts")
    assert body == "Rule."


def test_a_piece_of_only_spaces_is_left_out():
    sections = cut_into_sections(make_snapshot("| a |" + " " * 9000 + "| b |\n"))

    assert [section.part_number for section in sections] == [1, 3]
    assert sections[0].text.startswith("| a |")
    assert sections[1].text.endswith("| b |")


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_a_comment_in_a_code_block_is_not_a_heading(fence):
    code_block = f"{fence}bash\n# install the tool\nmake\n{fence}"

    assert cut(f"# Setup\n\n{code_block}\n\nThe cap is 50%.\n") == [
        ("p-0000", f"Setup\n\n{code_block}\n\nThe cap is 50%.")
    ]


def test_a_shorter_fence_inside_a_code_block_does_not_end_it():
    code_block = "````\n```\n# a comment\n````"

    assert cut(f"{code_block}\n\n# Rules\n\nFirst.\n") == [
        ("p-0000", code_block),
        ("p-0004", "Rules\n\nFirst."),
    ]


def test_inline_code_in_three_backticks_opens_no_code_block():
    assert cut("```cap``` is the limit.\n\n# Rules\n\nFirst.\n") == [
        ("p-0000", "```cap``` is the limit."),
        ("p-0001", "Rules\n\nFirst."),
    ]


def test_a_word_paragraph_that_starts_with_a_hash_is_text():
    # The Word reader gives headings by style, so the path of this line has no "Not a heading".
    anchors = (
        Anchor(anchor_id="p-0000", paragraph_index=0, heading_path=("Rules",), snapshot_line=1),
        Anchor(anchor_id="p-0001", paragraph_index=1, heading_path=("Rules",), snapshot_line=3),
    )
    snapshot = make_snapshot("# Rules\n\n# Not a heading\n", anchors)

    [section] = cut_into_sections(snapshot)

    assert section.text == "Rules\n\n# Not a heading"


def test_every_section_has_its_own_key():
    markdown = "# A\n\n" + "\n\n".join(["x" * 2500] * 4) + "\n\n## B\n\n" + "y" * 9000 + "\n"

    keys = [
        (section.anchor_id, section.part_number)
        for section in cut_into_sections(make_snapshot(markdown))
    ]

    assert len(keys) == len(set(keys)) == 7
