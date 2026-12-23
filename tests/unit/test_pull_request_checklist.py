"""The living checklist inside the PR comment (PRD F-45, ADR-0010, ADR-0020).

The comment part: where the section goes, what the fingerprint leaves out, and that the checklist
is cut before the statuses. The webhook part: a run with an approved document shows its own
statuses in the checklist before the run is stored, and the statuses of other PRs from the history.
"""

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from prdrift.application.ingest_webhook import DocumentRequirements, build_checklist_sections
from prdrift.application.run_history import PullRequestMerge, RunRecord
from prdrift.application.snapshot_store import DocumentKey, DocumentReviewState
from prdrift.domain.checklist import JudgedStatus, build_checklist
from prdrift.domain.checklist_markdown import render_checklist_cut_note, render_checklist_details
from prdrift.domain.models import (
    CheckResult,
    DocumentCheckResult,
    RequirementReview,
    RequirementStatus,
)
from prdrift.domain.pull_request_comment import (
    CHECKLIST_END_MARKER,
    CHECKLIST_START_MARKER,
    PULL_REQUEST_COMMENT_MARKER,
    ChecklistSection,
    make_result_fingerprint,
    render_pull_request_comment,
)
from tests.fakes import FakeLLMClient, UnusedRunHistory, make_requirement
from tests.unit.test_process_pull_request_event import (
    FIRST_REQUIREMENTS,
    FULL_ANSWER,
    NUMBER,
    REGISTERED_CONFIG_TEXT,
    REPOSITORY_KEY,
    accept,
    make_github,
    make_registered_storage,
    make_stored_set,
    run_event,
)

HEAD_SHA = "abcdef1234567890abcdef1234567890abcdef12"
FINISHED_AT = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def make_judged_status(req_id, status, pull_request_number, is_merged=True, quote=None):
    return JudgedStatus(
        status=RequirementStatus(req_id=req_id, status=status, reason="why", diff_quote=quote),
        repository="github/11",
        pull_request_number=pull_request_number,
        is_merged=is_merged,
        run_id="b" * 32,
        finished_at=FINISHED_AT,
    )


def make_section(name="pricing", requirements=(), judged_statuses=(), command_name="pricing"):
    checklist = build_checklist(name, 2, list(requirements), list(judged_statuses))
    return ChecklistSection(
        markdown=render_checklist_details(checklist),
        cut_note=render_checklist_cut_note(checklist, command_name),
    )


def render_with_checklists(checklist_sections, reason="Matches.", run_id="run-1"):
    check_result = CheckResult(
        statuses=[RequirementStatus(req_id="REQ-001", status="DONE", reason=reason)],
        undocumented_behaviour=[],
    )
    return render_pull_request_comment(
        [DocumentCheckResult(document_name="pricing", check_result=check_result)],
        head_sha=HEAD_SHA,
        run_id=run_id,
        provider="ollama",
        model="fake-model",
        cost_usd=0.0,
        checklist_sections=checklist_sections,
    )


# The comment.


def test_the_checklist_is_a_folded_section_after_the_document_sections():
    section = make_section(requirements=[make_requirement("REQ-001")])

    body = render_with_checklists([section])

    assert body.index("#### PRD: pricing") < body.index(CHECKLIST_START_MARKER)
    assert "<details><summary>Requirements checklist (pricing v2)</summary>" in body
    assert body.index(CHECKLIST_END_MARKER) < body.index("<sub>PRDrift")
    # The comment's title stays the biggest heading.
    assert "\n## " not in body


def test_without_checklists_the_comment_has_no_checklist_markers():
    body = render_with_checklists([])

    assert CHECKLIST_START_MARKER not in body
    assert body.startswith(PULL_REQUEST_COMMENT_MARKER)


def test_two_documents_give_one_section_each():
    sections = [
        make_section("pricing", [make_requirement("REQ-001")]),
        make_section("checkout", [make_requirement("REQ-001")]),
    ]

    body = render_with_checklists(sections)

    assert body.count(CHECKLIST_START_MARKER) == 2
    assert "Requirements checklist (pricing v2)" in body
    assert "Requirements checklist (checkout v2)" in body


def test_a_change_made_only_by_another_pr_keeps_the_fingerprint():
    requirement = make_requirement("REQ-001")
    before = render_with_checklists([make_section(requirements=[requirement])])
    after = render_with_checklists(
        [
            make_section(
                requirements=[requirement],
                judged_statuses=[make_judged_status("REQ-001", "DONE", pull_request_number=9)],
            )
        ],
        run_id="run-2",
    )

    assert before != after
    assert make_result_fingerprint(before) == make_result_fingerprint(after)


def test_the_same_result_with_or_without_a_checklist_keeps_the_fingerprint():
    # A checklist read that failed once, or a comment published before checklists existed, must
    # not move the comment to the bottom when the result is the same.
    requirement = make_requirement("REQ-001")
    without_checklist = render_with_checklists([])
    with_checklist = render_with_checklists([make_section(requirements=[requirement])])

    assert with_checklist != without_checklist
    assert make_result_fingerprint(with_checklist) == make_result_fingerprint(without_checklist)


def test_one_or_two_checklists_keep_the_fingerprint():
    requirement = make_requirement("REQ-001")
    one = render_with_checklists([make_section("pricing", [requirement])])
    two = render_with_checklists(
        [make_section("pricing", [requirement]), make_section("checkout", [requirement])]
    )

    assert make_result_fingerprint(one) == make_result_fingerprint(two)


def test_a_new_status_of_this_pr_still_changes_the_fingerprint():
    section = make_section(requirements=[make_requirement("REQ-001")])

    before = render_with_checklists([section], reason="Matches.")
    after = render_with_checklists([section], reason="Matches the cap too.")

    assert make_result_fingerprint(before) != make_result_fingerprint(after)


def test_a_checklist_too_long_for_the_comment_is_cut_first_and_the_table_is_kept():
    # 200 requirements with long text and evidence: about 80,000 characters of checklist.
    long_text = "Orders of a hundred or more get ten percent off the total price. " * 2
    requirements = [
        make_requirement(f"REQ-{number:03d}", text=long_text, quote=long_text)
        for number in range(1, 201)
    ]
    statuses = [
        make_judged_status(requirement.req_id, "DONE", 3, quote=long_text)
        for requirement in requirements
    ]
    section = make_section(requirements=requirements, judged_statuses=statuses)

    body = render_with_checklists([section])

    assert "| REQ-001 | DONE | Matches. |  |" in body
    assert "<details><summary>Requirements checklist" not in body
    assert (
        "Requirements checklist (pricing v2) left out: the comment is too long. "
        "Full checklist: `prdrift checklist pricing`"
    ) in body
    # Only the checklist was cut: the rest of the comment fits as it is.
    assert "Comment cut to" not in body
    # The cut note is left out of the fingerprint like the whole checklist.
    assert make_result_fingerprint(body) == make_result_fingerprint(render_with_checklists([]))


def test_the_cut_note_of_a_repository_file_names_no_command():
    checklist = build_checklist("docs/pricing.md", 1, [], [])

    note = render_checklist_cut_note(checklist, command_name=None)

    assert note == "Requirements checklist (docs/pricing.md v1) left out: the comment is too long."


def test_a_backtick_in_the_name_cannot_end_the_command_early():
    checklist = build_checklist("pri`cing", 1, [], [])

    note = render_checklist_cut_note(checklist, command_name="pri`cing")

    assert note.endswith("Full checklist: `prdrift checklist pricing`")


def test_the_folded_section_has_the_counts_and_the_table_but_no_heading():
    checklist = build_checklist("pricing", 3, [make_requirement("REQ-001")], [])

    details = render_checklist_details(checklist)

    assert details.startswith("<details><summary>Requirements checklist (pricing v3)</summary>")
    assert "1 requirement: 1 NOT CHECKED." in details
    assert "| REQ-001 |" in details
    assert "## " not in details
    assert details.endswith("</details>")


def test_a_name_with_html_cannot_break_the_summary():
    checklist = build_checklist("<b>@team</b>", 1, [], [])

    details = render_checklist_details(checklist)

    assert "<b>" not in details
    assert "&lt;b&gt;" in details


# The webhook run.


@pytest.fixture
def llm_client() -> FakeLLMClient:
    return FakeLLMClient(FULL_ANSWER)


class StatusHistory(UnusedRunHistory):
    """A run history with stored statuses per document; it records what the run saves and asks."""

    def __init__(
        self, statuses_by_document: Mapping[DocumentKey, list[JudgedStatus]] | None = None
    ) -> None:
        self.statuses_by_document = statuses_by_document or {}
        self.reads: list[tuple[str, DocumentKey, int]] = []
        self.runs: list[RunRecord] = []

    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        self.reads.append((tenant_id, document, up_to_version))
        return list(self.statuses_by_document.get(document, []))

    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        self.runs.append(run)

    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        raise AssertionError("a check run must not record a merge")


def run_with_checklist(
    tmp_path, llm_client, history, config_text=REGISTERED_CONFIG_TEXT, **options
):
    github = make_github(config_text=config_text)
    store, storage = make_registered_storage(tmp_path, **options)
    storage = replace(storage, run_history=history)
    run_event(github, llm_client, tmp_path, storage=storage)
    assert len(github.published) == 1
    return store, github.published[0][2]


def find_checklist_rows(body):
    start = body.index(CHECKLIST_START_MARKER)
    end = body.index(CHECKLIST_END_MARKER)
    return [line for line in body[start:end].splitlines() if line.startswith("| REQ-0")]


def test_the_comment_checklist_shows_this_run_and_other_prs(tmp_path, llm_client):
    # PR 3, merged, found REQ-002 done; this run (PR 7) finds REQ-002 MISSING, which a DONE beats.
    history = StatusHistory(
        {DocumentKey(name="pricing"): [make_judged_status("REQ-002", "DONE", 3)]}
    )

    _, body = run_with_checklist(tmp_path, llm_client, history)

    rows = find_checklist_rows(body)
    assert rows[0].startswith("| REQ-001 |")
    assert "| DONE |" in rows[0]
    assert f"PR #{NUMBER} (not merged)" in rows[0]
    assert rows[1].startswith("| REQ-002 |")
    assert "| DONE |" in rows[1]
    assert "PR #3, 2026-11-30 09:00 UTC" in rows[1]
    assert history.reads == [("local", DocumentKey(name="pricing"), 1)]
    # The run is stored after the comment, so the checklist did not read it back.
    assert len(history.runs) == 1


def test_a_document_without_an_approved_list_gets_no_checklist(tmp_path, llm_client):
    history = StatusHistory()

    _, body = run_with_checklist(tmp_path, llm_client, history, accepted=[])

    assert CHECKLIST_START_MARKER not in body
    assert history.reads == []


def test_file_storage_shows_no_checklist(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    assert CHECKLIST_START_MARKER not in github.published[0][2]


def test_two_registered_documents_give_two_checklists(tmp_path, llm_client):
    config_text = (
        "documents:\n"
        "  - document: pricing\n    paths: ['src/**']\n"
        "  - document: checkout\n    paths: ['src/**']\n"
    )
    history = StatusHistory()
    github = make_github(config_text=config_text)
    store, storage = make_registered_storage(tmp_path)
    checkout_set = make_stored_set(5, 4, FIRST_REQUIREMENTS, tmp_path)
    store.review_states[DocumentKey(name="checkout")] = DocumentReviewState(
        newest=checkout_set, decisions=[accept(FIRST_REQUIREMENTS[0])]
    )
    storage = replace(storage, run_history=history)

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert body.count(CHECKLIST_START_MARKER) == 2
    assert "Requirements checklist (pricing v1)" in body
    assert "Requirements checklist (checkout v4)" in body
    assert [(document.name, version) for _, document, version in history.reads] == [
        ("pricing", 1),
        ("checkout", 4),
    ]


def test_a_document_named_twice_in_the_config_gets_one_checklist(tmp_path, llm_client):
    config_text = (
        "documents:\n"
        "  - document: pricing\n    paths: ['src/**']\n"
        "  - document: pricing\n    paths: ['lib/**', 'src/**']\n"
    )
    history = StatusHistory()

    _, body = run_with_checklist(tmp_path, llm_client, history, config_text=config_text)

    assert body.count(CHECKLIST_START_MARKER) == 1


# Review fixes of part 3.


def test_the_cut_never_splits_a_checklist_marker():
    # The document sections alone near the limit: the cut notes are left out instead of being
    # cut in the middle, where half a "<!--" would hide the footer on GitHub.
    section = ChecklistSection(
        markdown="<details>" + "y" * 70_000 + "</details>",
        cut_note="Requirements checklist (pricing v2) left out: the comment is too long.",
    )
    for reason_length in range(59_300, 59_700):
        body = render_with_checklists([section], reason="x" * reason_length)

        assert body.count("<!--") == body.count("-->"), reason_length
        assert body.endswith("</sub>")


class BrokenHistory(StatusHistory):
    """A run history whose checklist read fails, as a dropped database connection does."""

    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        raise RuntimeError("database went away")


def test_a_failed_checklist_read_still_publishes_the_comment(tmp_path, llm_client, caplog):
    history = BrokenHistory()

    with caplog.at_level(logging.WARNING):
        _, body = run_with_checklist(tmp_path, llm_client, history)

    assert "| REQ-001 | DONE |" in body
    assert CHECKLIST_START_MARKER not in body
    assert history.runs[0].outcome == "published"
    assert "the checklist of pricing could not be built" in caplog.text


def make_document_pair(document):
    review = RequirementReview(
        accepted=[FIRST_REQUIREMENTS[0]],
        new=[],
        document_order=[FIRST_REQUIREMENTS[0].req_id],
    )
    document_requirements = DocumentRequirements(
        document_name=document.name,
        content_hash="c" * 64,
        requirements=[FIRST_REQUIREMENTS[0]],
        requirement_set_id=1,
        version_number=1,
        review=review,
        document_key=document,
    )
    document_check = DocumentCheckResult(
        document_name=document.name,
        check_result=CheckResult(statuses=[], undocumented_behaviour=[]),
    )
    return document_requirements, document_check


def test_the_cut_note_names_the_command_only_for_a_registered_document():
    repository_file = DocumentKey(name="docs/pricing.md", repository=REPOSITORY_KEY)
    registered = DocumentKey(name="pricing")
    pairs = [make_document_pair(repository_file), make_document_pair(registered)]

    sections = build_checklist_sections(
        [pair[0] for pair in pairs],
        [pair[1] for pair in pairs],
        run_history=StatusHistory(),
        tenant_id="local",
        run_id="run-1",
        repository=REPOSITORY_KEY,
        pull_request_number=NUMBER,
    )

    # "prdrift checklist" opens documents registered by name only, not a file of a repository.
    assert "prdrift checklist" not in sections[0].cut_note
    assert sections[1].cut_note.endswith("Full checklist: `prdrift checklist pricing`")
