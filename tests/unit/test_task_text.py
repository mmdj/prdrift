"""ADF (Atlassian Document Format) to Markdown, and the "Done when" section cut."""

from prdrift.domain.task_text import convert_adf_to_markdown, find_done_when_sections


def text(value: str, *marks: dict) -> dict:
    """Return an ADF text node with the given marks."""
    node: dict = {"type": "text", "text": value}
    if marks:
        node["marks"] = list(marks)
    return node


def paragraph(*children: dict) -> dict:
    return {"type": "paragraph", "content": list(children)}


def heading(level: int, value: str) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [text(value)]}


def bullet_list(*items: list[dict]) -> dict:
    return {
        "type": "bulletList",
        "content": [{"type": "listItem", "content": item} for item in items],
    }


def ordered_list(*items: list[dict], order: int = 1) -> dict:
    return {
        "type": "orderedList",
        "attrs": {"order": order},
        "content": [{"type": "listItem", "content": item} for item in items],
    }


def document(*blocks: dict) -> dict:
    return {"type": "doc", "version": 1, "content": list(blocks)}


def test_headings_and_paragraphs_become_markdown_blocks():
    adf = document(heading(2, "Done when"), paragraph(text("Orders get 10% off.")))

    assert convert_adf_to_markdown(adf) == "## Done when\n\nOrders get 10% off.\n"


def test_text_marks_become_bold_code_and_links():
    adf = document(
        paragraph(
            text("Use "),
            text("ingest", {"type": "code"}),
            text(" and "),
            text("only this", {"type": "strong"}),
            text(" from "),
            text("the docs", {"type": "link", "attrs": {"href": "https://example.com/docs"}}),
            text("."),
        )
    )

    assert convert_adf_to_markdown(adf) == (
        "Use `ingest` and **only this** from [the docs](https://example.com/docs).\n"
    )


def test_bold_code_inside_a_link_keeps_all_three_marks():
    link = {"type": "link", "attrs": {"href": "https://example.com"}}
    adf = document(paragraph(text("name", {"type": "code"}, {"type": "strong"}, link)))

    assert convert_adf_to_markdown(adf) == "[**`name`**](https://example.com)\n"


def test_nested_lists_are_indented_under_their_item():
    adf = document(
        bullet_list(
            [
                paragraph(text("Part one")),
                bullet_list([paragraph(text("first rule"))], [paragraph(text("second rule"))]),
            ],
            [paragraph(text("Part two"))],
        )
    )

    assert convert_adf_to_markdown(adf) == (
        "- Part one\n  - first rule\n  - second rule\n- Part two\n"
    )


def test_numbered_list_starts_at_its_order_and_nests_a_bullet_list():
    adf = document(
        ordered_list(
            [paragraph(text("Read the card")), bullet_list([paragraph(text("only two fields"))])],
            [paragraph(text("Cut the section"))],
            order=3,
        )
    )

    assert convert_adf_to_markdown(adf) == (
        "3. Read the card\n   - only two fields\n4. Cut the section\n"
    )


def test_code_block_keeps_its_language_and_text():
    adf = document(
        {
            "type": "codeBlock",
            "attrs": {"language": "python"},
            "content": [text("rate = 0.10\nprint(rate)")],
        }
    )

    assert convert_adf_to_markdown(adf) == "```python\nrate = 0.10\nprint(rate)\n```\n"


def test_unknown_node_becomes_its_plain_text_without_an_error():
    panel = {
        "type": "panel",
        "attrs": {"panelType": "info"},
        "content": [
            paragraph(text("A note "), {"type": "mention", "attrs": {"text": "@Owner"}}),
            paragraph(text("second line", {"type": "unknownMark"})),
        ],
    }

    assert convert_adf_to_markdown(document(panel)) == "A note @Owner\nsecond line\n"


def test_broken_nodes_are_skipped_without_an_error():
    adf = {
        "type": "doc",
        "content": [
            "not a node",
            {"type": "paragraph", "content": "not a list"},
            {"type": "heading", "attrs": {"level": 9}, "content": [text("Too deep")]},
            {"type": "paragraph", "content": [{"type": "text", "text": 5, "marks": 7}]},
        ],
    }

    # A heading with a level outside 1-6 stays as a plain paragraph.
    assert convert_adf_to_markdown(adf) == "Too deep\n"


def test_missing_or_empty_description_gives_empty_text():
    assert convert_adf_to_markdown(None) == ""
    assert convert_adf_to_markdown(document()) == ""


def test_hebrew_and_cyrillic_text_is_kept_as_it_is():
    # "Discount for customers" in Hebrew, "Discount from 100" in Russian.
    hebrew = "\u05d4\u05e0\u05d7\u05d4 \u05dc\u05dc\u05e7\u05d5\u05d7\u05d5\u05ea"
    cyrillic = "\u0421\u043a\u0438\u0434\u043a\u0430 \u043e\u0442 100"
    adf = document(bullet_list([paragraph(text(hebrew))], [paragraph(text(cyrillic))]))

    assert convert_adf_to_markdown(adf) == f"- {hebrew}\n- {cyrillic}\n"


CARD_MARKDOWN = """Intro text.

## Done when

**Part 1.**

- Rule one.

### Edge cases

- Empty input gives an error.

## Process

- Commit per part.

## Implementation notes

Prompt text.
"""


def test_done_when_section_ends_at_the_next_heading_of_its_level():
    sections = find_done_when_sections(CARD_MARKDOWN)

    assert sections == [
        (
            "## Done when\n\n**Part 1.**\n\n- Rule one.\n\n### Edge cases\n\n"
            "- Empty input gives an error.\n"
        )
    ]


def test_done_when_as_the_last_section_runs_to_the_end():
    markdown = "## Context\n\nWhy.\n\n## Done when\n\n- Rule one.\n- Rule two.\n"

    assert find_done_when_sections(markdown) == ["## Done when\n\n- Rule one.\n- Rule two.\n"]


def test_two_done_when_headings_give_two_sections_in_order():
    markdown = "## Done when\n\n- First.\n\n## Done when\n\n- Second.\n"

    assert find_done_when_sections(markdown) == [
        "## Done when\n\n- First.\n",
        "## Done when\n\n- Second.\n",
    ]


def test_heading_is_found_in_any_case_bold_or_with_a_colon():
    markdown = "# **DONE WHEN:**\n\n- Rule.\n"

    assert find_done_when_sections(markdown) == ["# **DONE WHEN:**\n\n- Rule.\n"]


def test_hash_line_inside_a_code_block_is_not_a_heading():
    markdown = "## Done when\n\n```\n# Process\n```\n\n- Rule.\n\n## Process\n\n- Not this.\n"

    assert find_done_when_sections(markdown) == ["## Done when\n\n```\n# Process\n```\n\n- Rule.\n"]


def test_paragraph_that_starts_like_a_heading_keeps_the_rules_after_it():
    adf = document(
        heading(2, "Done when"),
        paragraph(text("Cap is 10.")),
        paragraph(text("# of retries is at most 3.")),
        paragraph(text("Staff never get the discount.")),
        heading(2, "Process"),
        paragraph(text("Not this.")),
    )

    sections = find_done_when_sections(convert_adf_to_markdown(adf))

    # The backslash keeps the line a paragraph, as in Markdown itself.
    expected_section = (
        "## Done when\n\nCap is 10.\n\n\\# of retries is at most 3.\n\n"
        "Staff never get the discount.\n"
    )
    assert sections == [expected_section]


def test_every_line_that_starts_like_a_heading_or_fence_is_escaped():
    hard_break = {"type": "hardBreak"}
    panel = {"type": "panel", "content": [paragraph(text("# in a panel"))]}
    adf = document(
        heading(2, "Done when"),
        bullet_list([paragraph(text("First line"), hard_break, text("## Not a heading"))]),
        paragraph(text("```not a fence")),
        panel,
        paragraph(text("Last rule.")),
        heading(2, "Process"),
    )

    markdown = convert_adf_to_markdown(adf)

    assert markdown == (
        "## Done when\n\n- First line\n  \\## Not a heading\n\n\\```not a fence\n\n"
        "\\# in a panel\n\nLast rule.\n\n## Process\n"
    )
    assert find_done_when_sections(markdown)[0].endswith("Last rule.\n")


def test_a_paragraph_that_starts_with_tildes_does_not_hide_the_section():
    card = document(
        paragraph(text("~~~ draft")), heading(2, "Done when"), paragraph(text("First rule."))
    )

    markdown = convert_adf_to_markdown(card)

    assert markdown.startswith("\\~~~ draft\n")
    assert find_done_when_sections(markdown) == ["## Done when\n\nFirst rule.\n"]


def test_line_after_a_rare_line_separator_is_escaped_too():
    # U+2028 comes with text pasted from Word; splitlines() starts a new line after it.
    adf = document(heading(2, "Done when"), paragraph(text("Cap is 10.\u2028# of retries")))

    markdown = convert_adf_to_markdown(adf)

    assert markdown == "## Done when\n\nCap is 10.\u2028\\# of retries\n"
    # The cut joins its lines with "\n", so the section holds an ordinary line break there.
    assert find_done_when_sections(markdown) == ["## Done when\n\nCap is 10.\n\\# of retries\n"]


def test_text_that_does_not_read_as_markdown_structure_is_kept_as_it_is():
    adf = document(paragraph(text("#tag and C# code")), paragraph(text("``two`` backticks")))

    assert convert_adf_to_markdown(adf) == "#tag and C# code\n\n``two`` backticks\n"


def test_backtick_fence_inside_a_code_block_does_not_end_it():
    code_block = {
        "type": "codeBlock",
        "attrs": {"language": "markdown"},
        "content": [text("```md\n## Process\n```")],
    }
    adf = document(
        heading(2, "Done when"),
        code_block,
        paragraph(text("Rule after the code.")),
        heading(2, "Process"),
        paragraph(text("Not this.")),
    )

    sections = find_done_when_sections(convert_adf_to_markdown(adf))

    # The fence is one backtick longer than the longest run inside the code.
    assert sections == [
        "## Done when\n\n````markdown\n```md\n## Process\n```\n````\n\nRule after the code.\n"
    ]


def test_text_without_done_when_gives_no_section():
    assert find_done_when_sections("## Context\n\nDone when the tests pass.\n") == []
    assert find_done_when_sections("") == []
