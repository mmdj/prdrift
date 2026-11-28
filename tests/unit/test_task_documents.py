"""A Jira card as a document: the "Done when" section becomes the snapshot."""

import logging

import pytest

from prdrift.application.task_documents import (
    MissingDoneWhenError,
    TrackerTask,
    build_task_snapshot,
    check_jira_issue_key,
    make_jira_document_name,
)
from prdrift.domain.snapshot import find_anchor_for_quote


def make_task(*blocks: dict, key: str = "DRIFT-41") -> TrackerTask:
    """Return a task whose description is an ADF document of the given blocks."""
    return TrackerTask(
        key=key,
        summary="Check a PR against its card",
        description={"type": "doc", "version": 1, "content": list(blocks)},
    )


def heading(level: int, value: str) -> dict:
    return {
        "type": "heading",
        "attrs": {"level": level},
        "content": [{"type": "text", "text": value}],
    }


def paragraph(value: str) -> dict:
    return {"type": "paragraph", "content": [{"type": "text", "text": value}]}


def test_snapshot_holds_only_the_done_when_section():
    task = make_task(
        paragraph("Why we do it."),
        heading(2, "Done when"),
        paragraph("Orders of 100 or more get a 10% discount."),
        heading(2, "Process"),
        paragraph("Commit per part."),
        heading(2, "Implementation notes"),
        paragraph("Prompt for the assistant."),
    )

    snapshot = build_task_snapshot(task)

    assert snapshot.markdown == "## Done when\n\nOrders of 100 or more get a 10% discount.\n"
    assert snapshot.source_kind == "jira"
    assert snapshot.source_name == "DRIFT-41"
    assert [anchor.heading_path for anchor in snapshot.anchors] == [
        ("Done when",),
        ("Done when",),
    ]


def test_same_text_in_another_card_has_another_source_but_the_same_content():
    blocks = (heading(2, "Done when"), paragraph("Rule."))

    first = build_task_snapshot(make_task(*blocks, key="DRIFT-41"))
    second = build_task_snapshot(make_task(*blocks, key="DRIFT-42"))

    # Each card is its own source; the same text is still extracted only once.
    assert first.source_hash != second.source_hash
    assert first.content_hash == second.content_hash


def test_card_without_done_when_fails_with_one_line():
    task = make_task(heading(2, "Context"), paragraph("Done when the tests pass."))

    with pytest.raises(MissingDoneWhenError) as error_info:
        build_task_snapshot(task)

    assert str(error_info.value) == (
        "card DRIFT-41 has no 'Done when' section: PRDrift reads the requirements of a card "
        "only from it"
    )


def test_card_with_empty_description_fails_the_same_way():
    task = TrackerTask(key="DRIFT-41", summary="No text", description=None)

    with pytest.raises(MissingDoneWhenError, match="has no 'Done when' section"):
        build_task_snapshot(task)


def test_empty_done_when_section_fails():
    task = make_task(heading(2, "Done when"), heading(2, "Process"), paragraph("Commit."))

    with pytest.raises(MissingDoneWhenError, match="has an empty 'Done when' section"):
        build_task_snapshot(task)


def test_two_done_when_sections_use_the_first_with_a_warning(caplog):
    task = make_task(
        heading(2, "Done when"),
        paragraph("First rule."),
        heading(2, "Done when"),
        paragraph("Second rule."),
    )

    with caplog.at_level(logging.WARNING, logger="prdrift"):
        snapshot = build_task_snapshot(task)

    assert snapshot.markdown == "## Done when\n\nFirst rule.\n"
    assert "card DRIFT-41 has 2 'Done when' sections; only the first one is read" in caplog.text


def test_rule_that_starts_with_a_hash_is_kept_and_its_quote_is_found():
    task = make_task(
        heading(2, "Done when"),
        paragraph("Cap is 10."),
        paragraph("# of retries is at most 3."),
        paragraph("Staff never get the discount."),
    )

    snapshot = build_task_snapshot(task)

    assert "Staff never get the discount." in snapshot.markdown
    # A model quotes the rule without the backslash; the quote is still found in its line.
    anchor = find_anchor_for_quote(snapshot, "# of retries is at most 3.")
    assert anchor is not None
    assert anchor.heading_path == ("Done when",)


def test_hebrew_and_cyrillic_requirements_reach_the_snapshot():
    hebrew = "\u05d4\u05e0\u05d7\u05d4 \u05dc\u05dc\u05e7\u05d5\u05d7\u05d5\u05ea"
    cyrillic = "\u0421\u043a\u0438\u0434\u043a\u0430 \u043e\u0442 100"
    task = make_task(heading(2, "Done when"), paragraph(hebrew), paragraph(cyrillic))

    snapshot = build_task_snapshot(task)

    assert snapshot.markdown == f"## Done when\n\n{hebrew}\n\n{cyrillic}\n"


@pytest.mark.parametrize("key", ["DRIFT-41", "AB-1", "PROJ_2-1000"])
def test_good_jira_keys_pass(key):
    assert check_jira_issue_key(key) == key


@pytest.mark.parametrize(
    "key",
    ["drift-41", "DRIFT", "DRIFT-0", "D-1", "1DRIFT-4", "DRIFT-41/../x", "DRIFT-41 ", "DRIFT-41\n"],
)
def test_bad_jira_keys_are_refused(key):
    with pytest.raises(ValueError, match="a Jira key looks like DRIFT-41"):
        check_jira_issue_key(key)


def test_card_is_registered_with_the_jira_prefix():
    assert make_jira_document_name("DRIFT-41") == "jira:DRIFT-41"
