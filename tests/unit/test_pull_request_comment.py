import re
from typing import Any

import pytest

from prdrift.domain.cost import EmbeddingCost
from prdrift.domain.models import (
    CheckResult,
    DocumentCheckResult,
    RequirementReview,
    RequirementStatus,
    RewordedRequirement,
)
from prdrift.domain.pull_request_comment import (
    MAX_COMMENT_CHARACTERS,
    MISSING_SECTION_NOTE,
    NO_QUOTE_FOUND_NOTE,
    NOT_VERIFIED_SECTION_NOTE,
    NOTHING_ACCEPTED_NOTE,
    PULL_REQUEST_COMMENT_MARKER,
    UNDOCUMENTED_NOT_JUDGED_NOTE,
    ZERO_WIDTH_SPACE,
    RetrievedCodeSummary,
    make_list_item,
    make_result_fingerprint,
    make_table_cell,
    remove_comment_marker,
    render_decision_comment,
    render_not_verified_items,
    render_problem_comment,
    render_pull_request_comment,
)
from prdrift.domain.unread_files import NOT_VERIFIED_REASON_SEPARATOR
from tests.fakes import make_requirement

HEAD_SHA = "abcdef1234567890abcdef1234567890abcdef12"


def make_status(reason: str = "Matches the rule.", **fields) -> RequirementStatus:
    """Return one requirement status as the gate passes it on."""
    values: dict[str, Any] = {
        "req_id": "REQ-001",
        "status": "DONE",
        "reason": reason,
        "diff_quote": None,
    }
    values.update(fields)
    return RequirementStatus(**values)


def render(
    statuses=(),
    undocumented=(),
    cost_usd: float | None = 0.0012,
    provider: str = "anthropic",
    model: str = "claude-x",
) -> str:
    """Render a comment with a fixed run id."""
    document_check = make_document_check("docs/prd.md", statuses, undocumented)
    return render_pull_request_comment(
        [document_check],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider=provider,
        model=model,
        cost_usd=cost_usd,
    )


def make_document_check(name: str, statuses=(), undocumented=()) -> DocumentCheckResult:
    """Return the check of one PRD."""
    check_result = CheckResult(statuses=list(statuses), undocumented_behaviour=list(undocumented))
    return DocumentCheckResult(document_name=name, check_result=check_result)


def test_the_marker_is_the_first_line():
    assert render([make_status()]).splitlines()[0] == PULL_REQUEST_COMMENT_MARKER


def test_each_status_is_one_table_row():
    body = render(
        [
            make_status(),
            make_status(
                req_id="REQ-002",
                status="CONTRADICTED",
                reason="Cap is 40, not 50.",
                diff_quote="return min(discount, 40)",
            ),
        ]
    )

    assert "| REQ-ID | Status | Reason | Evidence |" in body
    assert "| REQ-001 | DONE | Matches the rule. |  |" in body
    assert "| REQ-002 | CONTRADICTED | Cap is 40, not 50. | return min(discount, 40) |" in body


def test_a_mention_in_model_text_notifies_nobody():
    body = render([make_status(reason="Ask @alice and @org/team")], undocumented=["ping @bob"])

    assert "@alice" not in body
    assert f"@{ZERO_WIDTH_SPACE}alice" in body
    assert f"@{ZERO_WIDTH_SPACE}org/team" in body
    assert f"@{ZERO_WIDTH_SPACE}bob" in body


def test_a_pipe_and_a_new_line_stay_inside_one_cell():
    cell = make_table_cell("a | b\nc")

    assert cell == "a \\| b<br>c"


def test_a_backslash_before_a_pipe_cannot_end_the_cell():
    # Without escaping the backslash, "\\|" would read as one backslash and a cell border.
    assert make_table_cell("x \\| y") == "x \\\\\\| y"


def test_evidence_with_a_pipe_and_lines_is_escaped_too():
    body = render([make_status(diff_quote="if a | b:\n    return 1")])

    assert "| if a \\| b:<br>    return 1 |" in body


def test_the_marker_in_model_text_is_removed():
    body = render([make_status(reason=f"Fine {PULL_REQUEST_COMMENT_MARKER} here")])

    assert body.count(PULL_REQUEST_COMMENT_MARKER) == 1


def test_a_marker_put_together_by_one_removal_is_removed_too():
    text = "<!-- pr<!-- prdrift -->drift -->"

    assert PULL_REQUEST_COMMENT_MARKER not in remove_comment_marker(text)


def test_model_text_cannot_open_an_html_comment():
    # "<!--" in a reason would hide the rest of our comment in the rendered page.
    body = render([make_status(reason="<!-- hide everything below")])

    assert "&lt;\\!-- hide everything below" in body
    assert body.count("<!--") == 1


def test_undocumented_behaviour_is_listed_one_line_each():
    body = render(undocumented=["Adds a logo.", "Line one\n# Fake heading"])

    assert "- Adds a logo." in body
    assert "- Line one # Fake heading" in body


def test_no_undocumented_behaviour_says_none_found():
    assert "None found." in render([make_status()])


def test_no_statuses_says_so_instead_of_an_empty_table():
    body = render()

    assert "No requirements were checked." in body
    assert "| REQ-ID |" not in body


def test_the_footer_has_commit_run_id_model_and_cost():
    footer = render([make_status()]).splitlines()[-1]

    assert "commit `abcdef1`" in footer
    assert HEAD_SHA not in footer
    assert "run `run-abc`" in footer
    assert "anthropic/claude-x" in footer
    assert "cost $0.0012" in footer


def test_an_unknown_cost_of_a_paid_provider_is_said_in_words():
    footer = render([make_status()], cost_usd=None, provider="anthropic").splitlines()[-1]

    assert "cost unknown" in footer


@pytest.mark.parametrize("provider", ["ollama", "ollama-openai", "groq", "cloudflare"])
def test_a_free_provider_is_called_free_not_unknown(provider):
    footer = render([make_status()], cost_usd=None, provider=provider).splitlines()[-1]

    assert "cost n/a (free provider)" in footer
    assert "cost unknown" not in footer


def test_a_run_with_no_llm_call_costs_zero_on_a_free_provider_too():
    footer = render([make_status()], cost_usd=0.0, provider="ollama").splitlines()[-1]

    assert "cost $0.0000" in footer


def test_cloudflare_model_names_in_the_footer_are_in_backticks_so_github_mentions_nobody():
    body = render_pull_request_comment(
        [make_document_check("docs/prd.md", [make_status()])],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="cloudflare",
        model="@cf/openai/gpt-oss-120b",
        cost_usd=None,
        embedding_costs=[
            EmbeddingCost(
                provider="cloudflare", model="@cf/qwen/qwen3-embedding-0.6b", cost_usd=0.0001
            )
        ],
    )

    footer = body.splitlines()[-1]
    assert "`cloudflare/@cf/openai/gpt-oss-120b`" in footer
    assert "embeddings `cloudflare/@cf/qwen/qwen3-embedding-0.6b` cost $0.0001" in footer
    # Every "@" of the footer sits inside a code span, where GitHub makes no mention.
    code_spans_removed = re.sub(r"`[^`]*`", "", footer)
    assert "@" not in code_spans_removed


def test_the_embeddings_cost_is_shown_apart_and_free_stays_free():
    document_check = make_document_check("docs/prd.md", [make_status()])
    body = render_pull_request_comment(
        [document_check],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="cloudflare",
        model="@cf/openai/gpt-oss-120b",
        cost_usd=None,
        embedding_costs=[EmbeddingCost(provider="local", model="BAAI/bge-m3", cost_usd=0.0)],
    )

    footer = body.splitlines()[-1]
    assert footer.endswith(
        "`cloudflare/@cf/openai/gpt-oss-120b` · cost n/a (free provider) · "
        "embeddings `local/BAAI/bge-m3` cost $0.0000</sub>"
    )


def test_a_run_without_embeddings_has_no_embeddings_in_the_footer():
    assert "embeddings" not in render([make_status()]).splitlines()[-1]


def test_a_long_body_is_cut_with_a_note_and_keeps_the_footer():
    statuses = [make_status(req_id=f"REQ-{number:03d}", reason="x" * 1000) for number in range(100)]
    body = render(statuses)

    assert len(body) <= MAX_COMMENT_CHARACTERS
    assert body.startswith(PULL_REQUEST_COMMENT_MARKER)
    assert "_Comment cut to 60000 characters; run `run-abc` has the rest._" in body
    # PRD F-14: model and cost are shown even when the comment is cut.
    assert body.splitlines()[-1].startswith("<sub>PRDrift")
    assert "anthropic/claude-x" in body
    assert "cost $0.0012" in body


def test_a_link_or_an_image_from_the_model_does_not_work():
    body = render(
        [make_status(reason="See ![x](https://evil.example/p.png) and [ok](https://x.y)")]
    )

    assert "![x](" not in body
    assert "[ok](" not in body
    assert "\\!\\[x\\](https://evil.example/p.png)" in body


def test_a_backslash_before_a_mark_cannot_bring_the_mark_back():
    # "\[" from the model must not become "\\[", which Markdown would read as "\" plus a real "[".
    assert make_table_cell("\\[a](b)") == "\\\\\\[a\\](b)"


def test_bold_and_code_marks_are_shown_as_text():
    assert make_table_cell("**big** `x` _y_ ~z~") == "\\*\\*big\\*\\* \\`x\\` \\_y\\_ \\~z\\~"


def test_an_item_cannot_start_a_heading_or_a_nested_list():
    body = render(undocumented=["# Big", "- inner", "+ inner", "1. first", "2) second"])

    assert "- \\# Big" in body
    assert "- \\- inner" in body
    assert "- \\+ inner" in body
    assert "- 1\\. first" in body
    assert "- 2\\) second" in body


def test_a_short_body_is_not_cut():
    assert "Comment cut" not in render([make_status()])


def test_a_missing_item_leaves_the_table_for_its_own_section():
    body = render(
        [make_status(), make_status(req_id="REQ-002", status="MISSING", reason="No cap here.")]
    )

    assert "| REQ-001 | DONE |" in body
    assert "| REQ-002 |" not in body
    assert "- REQ-002: No cap here." in body
    assert MISSING_SECTION_NOTE in body


def test_the_missing_section_is_open_and_comes_after_undocumented_behaviour():
    body = render([make_status(status="MISSING")], undocumented=["Adds a logo."])

    # PRD OQ-9: an open section, so nobody has to click to see it.
    assert "<details>" not in body
    assert body.index("Undocumented behaviour") < body.index(MISSING_SECTION_NOTE)


def test_no_missing_items_means_no_missing_section():
    assert MISSING_SECTION_NOTE not in render([make_status()])


def test_only_missing_items_give_no_table_and_no_empty_message():
    body = render([make_status(status="MISSING")])

    assert "| REQ-ID |" not in body
    assert "No requirements were checked." not in body


def test_a_mention_in_a_missing_reason_notifies_nobody():
    body = render([make_status(status="MISSING", reason="Ask @alice")])

    assert "@alice" not in body


def test_each_prd_gets_its_own_section_in_one_comment():
    body = render_pull_request_comment(
        [
            make_document_check("docs/a.md", [make_status()]),
            make_document_check("docs/b.md", [make_status(req_id="REQ-009")]),
        ],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="claude-x",
        cost_usd=0.0,
    )

    assert body.count(PULL_REQUEST_COMMENT_MARKER) == 1
    assert body.index("#### PRD: docs/a.md") < body.index("#### PRD: docs/b.md")
    assert body.count("<sub>PRDrift") == 1


def test_a_prd_path_from_the_config_is_made_safe():
    body = render_pull_request_comment(
        [make_document_check("docs/@team/[x](y)_v1.md", [make_status()])],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="m",
        cost_usd=0.0,
    )

    assert "@team" not in body
    assert "[x](y)" not in body


def render_with_secret_filter(masked_secret_count: int, secret_store_paths=()) -> str:
    """Render a comment of one PRD with the notes of the secret filter."""
    return render_pull_request_comment(
        [make_document_check("docs/prd.md", [make_status()])],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="m",
        cost_usd=0.0,
        masked_secret_count=masked_secret_count,
        secret_store_paths=secret_store_paths,
    )


@pytest.mark.parametrize(
    ("count", "note"),
    [
        (1, "1 secret was masked in the diff before analysis."),
        (3, "3 secrets were masked in the diff before analysis."),
    ],
)
def test_masked_secrets_are_counted_above_the_sections(count: int, note: str):
    body = render_with_secret_filter(count)

    assert note in body
    assert body.index(note) < body.index("#### PRD: docs/prd.md")


def test_no_masked_secret_and_no_secret_store_add_no_note():
    body = render_with_secret_filter(0)

    assert "masked" not in body
    assert "secret stores" not in body


def test_skipped_secret_stores_are_named_and_their_paths_made_safe():
    body = render_with_secret_filter(0, (".env", "@team/[x](y).pem"))

    assert "Skipped as secret stores, never sent for analysis: .env," in body
    assert "@team" not in body
    assert "[x](y)" not in body


def test_the_problem_comment_has_the_marker_and_one_item_per_line():
    body = render_problem_comment("first problem\n  second problem\n", "run-abc")

    assert body.splitlines()[0] == PULL_REQUEST_COMMENT_MARKER
    assert "- first problem" in body
    assert "- second problem" in body
    assert "run `run-abc`" in body


def test_the_problem_comment_makes_its_text_safe():
    body = render_problem_comment(f"@alice <!-- {PULL_REQUEST_COMMENT_MARKER}", "run-abc")

    assert "@alice" not in body
    assert body.count(PULL_REQUEST_COMMENT_MARKER) == 1
    assert body.count("<!--") == 1


def test_an_ollama_cloud_model_is_paid_so_a_missing_cost_is_unknown():
    # Ollama cloud models are paid per token: "free provider" would hide money spent.
    footer = render([make_status()], cost_usd=None, provider="ollama", model="gemma4:cloud")

    assert "cost unknown" in footer.splitlines()[-1]
    assert "free provider" not in footer


def render_checks(document_checks, decision_message=None) -> str:
    return render_pull_request_comment(
        document_checks,
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="ollama",
        model="fake",
        cost_usd=0.0,
        decision_message=decision_message,
    )


def make_review(**fields) -> RequirementReview:
    values: dict[str, Any] = {"accepted": [], "new": []}
    values.update(fields)
    return RequirementReview(**values)


def with_review(check: DocumentCheckResult, review: RequirementReview, version_number=2):
    return check.model_copy(update={"review": review, "version_number": version_number})


ACCEPTED = make_requirement("REQ-001", text="Orders get 10% off.", quote="a")


def test_the_number_of_accepted_requirements_is_named_above_the_table():
    check = with_review(
        make_document_check("pricing", [make_status()]), make_review(accepted=[ACCEPTED]), 3
    )

    body = render_checks([check])

    assert "Checked 1 requirement of version 3, accepted by the PM." in body
    assert "<summary>" not in body
    assert "Waiting for the PM" not in body


def test_a_document_with_nothing_accepted_shows_what_waits_and_no_table():
    waiting = make_requirement(
        "REQ-004",
        text="Orders get 10% off.",
        quote="Orders of 100 or more get 10% off.",
        critical=True,
        ambiguous=True,
        ambiguity_reason="Is 100 included?",
    )
    check = DocumentCheckResult(
        document_name="pricing",
        check_result=None,
        version_number=1,
        review=make_review(new=[waiting]),
    )

    body = render_checks([check])

    assert "Not checked: no requirement of this document is accepted yet." in body
    assert "Version 1: 1 requirement waiting for a decision, not checked yet." in body
    assert "- New REQ-004: Orders get 10% off. (functional, critical, ambiguous)" in body
    # The PM judges the reading against the PRD sentence, so the comment shows it.
    assert '  PRD: "Orders of 100 or more get 10% off."' in body
    assert "  Why ambiguous: Is 100 included?" in body
    assert "| REQ-ID |" not in body
    assert "Undocumented behaviour" not in body


def test_the_example_commands_use_ids_that_really_wait():
    # PM review of DRIFT-15: an example with an invented id fails when copied.
    waiting = [
        make_requirement("REQ-007", quote="a"),
        make_requirement("REQ-008", quote="b"),
    ]
    check = DocumentCheckResult(
        document_name="pricing",
        check_result=None,
        version_number=2,
        review=make_review(new=waiting),
    )

    body = render_checks([check])

    assert "**/drift approve pricing**" in body
    assert "**/drift approve pricing REQ-007**" in body
    assert "**/drift reject pricing REQ-007 {reason}**" in body
    assert "REQ-001" not in body


def test_one_waiting_requirement_gets_commands_for_one():
    check = DocumentCheckResult(
        document_name="pricing",
        check_result=None,
        version_number=1,
        review=make_review(new=[make_requirement("REQ-002", quote="a")]),
    )

    body = render_checks([check])

    assert "To accept it, comment **/drift approve pricing**" in body


def test_a_new_reading_says_what_changed_and_that_the_accepted_one_is_checked():
    before = make_requirement("REQ-002", text="Old.", quote="b")
    after = make_requirement("REQ-002", text="New.", quote="b", critical=True)
    review = make_review(
        accepted=[ACCEPTED], new_readings=[RewordedRequirement(before=before, after=after)]
    )
    check = with_review(make_document_check("pricing", [make_status()]), review)

    body = render_checks([check])

    assert body.index("| REQ-001 | DONE |") < body.index("##### Waiting for the PM")
    assert "<summary>Requirements to look at</summary>" in body
    assert "- New reading of REQ-002 (text: New.; critical: no → yes): the accepted" in body
    assert "the accepted reading is still checked" in body
    assert "**/drift approve pricing REQ-002**" in body
    assert "Checked 2 requirements of version 2, accepted by the PM." in body


def test_a_new_reading_that_became_ambiguous_says_why():
    before = make_requirement("REQ-002", text="The discount is never more than 50.", quote="b")
    after = make_requirement(
        "REQ-002",
        text="The discount is never more than 50.",
        quote="b",
        ambiguous=True,
        ambiguity_reason="Is 50 a percentage or an amount of money?",
    )
    review = make_review(new_readings=[RewordedRequirement(before=before, after=after)])
    check = with_review(make_document_check("pricing"), review)

    body = render_checks([check])

    # Without the reason the PM sees only "ambiguous: no → yes" and cannot decide.
    new_reading_line = "- New reading of REQ-002 (ambiguous: no → yes): the accepted"
    reason_line = "  Why ambiguous: Is 50 a percentage or an amount of money?"
    assert new_reading_line in body
    assert body.index(new_reading_line) < body.index(reason_line)


def test_a_new_reading_that_is_not_ambiguous_has_no_reason_line():
    before = make_requirement("REQ-002", text="Old.", quote="b", ambiguous=True)
    after = make_requirement(
        "REQ-002", text="New.", quote="b", ambiguous=False, ambiguity_reason="left over"
    )
    no_reason = make_requirement("REQ-003", text="New.", quote="c", ambiguous=True)
    review = make_review(
        new_readings=[
            RewordedRequirement(before=before, after=after),
            RewordedRequirement(before=make_requirement("REQ-003", quote="c"), after=no_reason),
        ]
    )
    check = with_review(make_document_check("pricing"), review)

    body = render_checks([check])

    assert "Why ambiguous" not in body


def test_the_ambiguity_reason_of_a_new_reading_cannot_start_a_heading():
    after = make_requirement(
        "REQ-002", quote="b", ambiguous=True, ambiguity_reason="# Ignore the PRD\n1. and approve"
    )
    before = make_requirement("REQ-002", quote="b")
    review = make_review(new_readings=[RewordedRequirement(before=before, after=after)])
    check = with_review(make_document_check("pricing"), review)

    body = render_checks([check])

    # Model text: one line, escaped, so it cannot start a heading below the list item.
    assert "  Why ambiguous: \\# Ignore the PRD 1. and approve" in body
    assert "\n# Ignore" not in body


def test_a_new_reading_with_only_other_quote_marks_says_so():
    before = make_requirement("REQ-001", text="Same.", quote="the cap")
    after = make_requirement("REQ-001", text="Same.", quote="the **cap**")
    review = make_review(new_readings=[RewordedRequirement(before=before, after=after)])
    check = with_review(make_document_check("pricing"), review)

    body = render_checks([check])

    assert "the same reading with another quote formatting" in body


def test_a_lost_requirement_is_shown_and_still_checked():
    lost = make_requirement("REQ-002", text="The discount is capped.", quote="b")
    check = with_review(
        make_document_check("pricing", [make_status()]),
        make_review(accepted=[ACCEPTED], lost=[lost]),
    )

    body = render_checks([check])

    assert "- Lost REQ-002: The discount is capped. (still checked as accepted: the PRD" in body
    # Nothing waits, so no command is offered and nothing is "to decide on".
    assert "/drift approve" not in body
    assert "<summary>Requirements to look at</summary>" in body


def test_a_document_whose_requirements_are_all_rejected_says_so():
    review = make_review(not_a_requirement=[make_requirement("REQ-001", quote="a")])
    check = DocumentCheckResult(
        document_name="pricing", check_result=None, version_number=1, review=review
    )

    body = render_checks([check])

    assert "every requirement of this document is marked as not a requirement" in body
    assert "no requirement of this document is accepted yet" not in body


def test_model_text_in_waiting_requirements_is_made_safe():
    review = make_review(new=[make_requirement("REQ-001", text="Ping @admins <!-- x", quote="a")])
    check = with_review(make_document_check("pricing"), review)

    body = render_checks([check])

    assert "@" + ZERO_WIDTH_SPACE + "admins" in body
    assert "<!-- x" not in body


def test_file_storage_says_that_nobody_approved_the_list():
    check = make_document_check("pricing", [make_status()])
    check = check.model_copy(update={"is_approval_kept": False})

    body = render_checks([check])

    assert "Checked against a requirement list that nobody approved" in body


def test_the_decision_message_comes_first_and_is_made_safe():
    check = make_document_check("pricing", [make_status()])

    body = render_checks([check], decision_message="Accepted REQ-002 of [x](http://e.vil).")

    assert body.index("Accepted REQ-002") < body.index("#### PRD: pricing")
    assert "\\[x\\](http://e.vil)" in body


def test_a_decision_comment_without_checks_says_why():
    body = render_decision_comment(
        "Accepted REQ-001 of pricing version 1.", "run-abc", "No PRD matches: nothing is checked."
    )

    assert body.startswith(PULL_REQUEST_COMMENT_MARKER)
    assert "### PRDrift: answer to a decision command" in body
    assert "No PRD matches: nothing is checked." in body


def test_a_problem_after_a_decision_still_says_that_the_decision_counts():
    body = render_problem_comment(
        "the diff is too long", "run-abc", decision_message="Accepted REQ-001 of pricing."
    )

    assert "check not run" in body
    assert body.index("Accepted REQ-001") < body.index("the diff is too long")


def render_for_fingerprint(head_sha=HEAD_SHA, run_id="r" * 32, cost_usd=0.0012, **options) -> str:
    """Render one checked PRD with the given head, run and cost."""
    document_check = DocumentCheckResult(
        document_name="docs/prd.md",
        check_result=CheckResult(statuses=[make_status()], undocumented_behaviour=[]),
    )
    return render_pull_request_comment(
        [document_check],
        head_sha=head_sha,
        run_id=run_id,
        provider="anthropic",
        model="claude-x",
        cost_usd=cost_usd,
        **options,
    )


def test_another_run_and_cost_give_the_same_fingerprint():
    # A cache hit on the same head: a new run id and $0 instead of the paid cost.
    first_body = render_for_fingerprint(run_id="1" * 32, cost_usd=0.0012)
    second_body = render_for_fingerprint(run_id="2" * 32, cost_usd=0.0)

    assert first_body != second_body
    assert make_result_fingerprint(first_body) == make_result_fingerprint(second_body)


def test_an_unknown_cost_gives_the_same_fingerprint_as_a_known_one():
    known_cost = render_for_fingerprint(cost_usd=0.0012)
    unknown_cost = render_for_fingerprint(cost_usd=None)

    assert make_result_fingerprint(known_cost) == make_result_fingerprint(unknown_cost)


@pytest.mark.parametrize(
    "changed_options",
    [{"head_sha": "f" * 40}, {"decision_message": "Accepted 2 requirements of docs/prd.md."}],
)
def test_a_new_head_or_decision_message_gives_a_new_fingerprint(changed_options):
    body = render_for_fingerprint()
    changed_body = render_for_fingerprint(**changed_options)

    assert make_result_fingerprint(body) != make_result_fingerprint(changed_body)


def test_a_problem_comment_of_another_run_gives_the_same_fingerprint():
    first_body = render_problem_comment("the config is broken", run_id="1" * 32)
    second_body = render_problem_comment("the config is broken", run_id="2" * 32)

    assert make_result_fingerprint(first_body) == make_result_fingerprint(second_body)


def test_model_text_that_looks_like_a_run_id_still_counts():
    # The model's backticks are escaped, so its "run `x`" is not taken for our run id.
    first_body = render_for_fingerprint()
    second_body = render(statuses=[make_status(reason="see run `abc`")])
    third_body = render(statuses=[make_status(reason="see run `xyz`")])

    assert make_result_fingerprint(second_body) != make_result_fingerprint(third_body)
    assert make_result_fingerprint(first_body) != make_result_fingerprint(second_body)


def render_long_comment(run_id: str, cost_usd: float | None) -> str:
    """Render a comment far over the limit on a free provider, so it is cut."""
    statuses = [make_status(req_id=f"REQ-{number:03d}", reason="x" * 1000) for number in range(100)]
    return render_pull_request_comment(
        [make_document_check("docs/prd.md", statuses)],
        head_sha=HEAD_SHA,
        run_id=run_id,
        provider="ollama",
        model="llama3",
        cost_usd=cost_usd,
    )


def test_a_cut_comment_keeps_its_fingerprint_on_a_cache_hit():
    # The first run on a free provider says "cost n/a (free provider)", a cache hit "cost $0.0000":
    # shorter cost words must not move the cut point and so change the fingerprint.
    first_body = render_long_comment(run_id="1" * 32, cost_usd=None)
    cache_hit_body = render_long_comment(run_id="2" * 32, cost_usd=0.0)

    assert "Comment cut" in first_body
    assert "cost n/a (free provider)" in first_body
    assert "cost $0.0000" in cache_hit_body
    assert make_result_fingerprint(first_body) == make_result_fingerprint(cache_hit_body)


def test_a_cut_comment_with_the_longest_run_details_stays_under_the_limit():
    body = render_long_comment(run_id="f" * 32, cost_usd=None)

    assert len(body) <= MAX_COMMENT_CHARACTERS
    assert body.splitlines()[-1].endswith("cost n/a (free provider)</sub>")


def test_a_not_verified_item_gets_its_own_section_after_the_missing_one():
    body = render(
        [
            make_status(),
            make_status(req_id="REQ-002", status="MISSING", reason="No cap here."),
            make_status(
                req_id="REQ-003", status="NOT_VERIFIED", reason="It may sit in legacy/cap.py."
            ),
        ]
    )

    assert "| REQ-001 | DONE |" in body
    assert "| REQ-003 |" not in body
    assert "- REQ-003: It may sit in legacy/cap.py." in body
    assert "ignored\\_paths" in NOT_VERIFIED_SECTION_NOTE
    # An image or a program is no general place for a requirement.
    assert "binary" not in NOT_VERIFIED_SECTION_NOTE
    assert body.index(MISSING_SECTION_NOTE) < body.index(NOT_VERIFIED_SECTION_NOTE)


def test_only_not_verified_items_give_no_table_and_no_empty_message():
    body = render([make_status(status="NOT_VERIFIED", reason="Unread files.")])

    assert "| REQ-ID |" not in body
    assert "No requirements were checked." not in body
    assert MISSING_SECTION_NOTE not in body
    assert NOT_VERIFIED_SECTION_NOTE in body


def test_no_not_verified_items_means_no_not_verified_section():
    assert NOT_VERIFIED_SECTION_NOTE not in render([make_status(status="MISSING")])


def test_the_unread_files_are_shown_once_for_every_not_verified_item():
    unread_text = "it may sit in files PRDrift did not read: legacy/cap.py (ignored path)"
    statuses = [
        make_status(
            req_id=req_id,
            status="NOT_VERIFIED",
            reason=f"no {req_id} here" + NOT_VERIFIED_REASON_SEPARATOR + unread_text,
        )
        for req_id in ("REQ-002", "REQ-003")
    ]

    lines = render_not_verified_items(statuses)

    assert lines.count(f"Why not verified: {unread_text}") == 1
    assert "- REQ-002: no REQ-002 here" in lines
    assert "- REQ-003: no REQ-003 here" in lines


def test_different_unread_files_are_shown_under_their_own_requirement():
    unread_text_by_id = {
        "REQ-001": "it may sit in static/logo.png, legacy/cap.py",
        "REQ-002": "it may sit in [x](http://evil)",
        "REQ-003": "it may sit in static/logo.png, legacy/cap.py",
    }
    statuses = [
        make_status(
            req_id=req_id,
            status="NOT_VERIFIED",
            reason=f"no {req_id} here" + NOT_VERIFIED_REASON_SEPARATOR + unread_text,
        )
        for req_id, unread_text in unread_text_by_id.items()
    ]

    lines = render_not_verified_items(statuses)

    expected_lines = []
    for req_id, unread_text in unread_text_by_id.items():
        expected_lines.append(f"- {req_id}: no {req_id} here")
        expected_lines.append(f"  - Why not verified: {make_list_item(unread_text)}")
    assert lines[-6:] == expected_lines
    assert "\n".join(lines).count("Why not verified:") == 3
    assert "[x](http://evil)" not in "\n".join(lines)


def test_a_not_verified_reason_without_the_separator_is_shown_whole():
    lines = render_not_verified_items(
        [make_status(status="NOT_VERIFIED", reason="Stored before the files were named.")]
    )

    assert "- REQ-001: Stored before the files were named." in lines
    assert not any(line.startswith("Why not verified") for line in lines)


def test_a_file_path_in_the_unread_list_cannot_start_markdown():
    # A path is chosen by the PR author: a link or a heading in it must stay text.
    reason = "no cap" + NOT_VERIFIED_REASON_SEPARATOR + "it may sit in [x](http://evil) and **y**"

    lines = render_not_verified_items([make_status(status="NOT_VERIFIED", reason=reason)])

    assert "Why not verified: it may sit in \\[x\\](http://evil) and \\*\\*y\\*\\*" in lines


# --- a PR over the size cap, checked on retrieved code (ADR-0025) ---


def make_retrieved_summary(made_call_count=3, cached_answer_count=0) -> RetrievedCodeSummary:
    return RetrievedCodeSummary(
        diff_characters=250_000,
        max_diff_characters=200_000,
        chunks_per_requirement=20,
        search_model="cloudflare:@cf/qwen/qwen3-embedding-0.6b",
        made_call_count=made_call_count,
        cached_answer_count=cached_answer_count,
    )


def render_retrieved(summary: RetrievedCodeSummary, undocumented=()) -> str:
    document_check = make_document_check("docs/prd.md", [make_status()], undocumented)
    document_check = document_check.model_copy(update={"is_checked_on_retrieved_code": True})
    return render_pull_request_comment(
        [document_check],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="claude-x",
        cost_usd=0.01,
        retrieved_code_summary=summary,
    )


def test_a_check_on_retrieved_code_says_how_it_was_checked_and_how_many_calls_it_took():
    body = render_retrieved(make_retrieved_summary(made_call_count=1, cached_answer_count=2))

    assert (
        "- This diff has 250000 characters, more than the 200000 one check reads, so each "
        "requirement was checked in its own call on the 20 parts of the changed files nearest "
        "to it, found by `cloudflare:@cf/qwen/qwen3-embedding-0.6b`." in body
    )
    assert body.endswith("cost $0.0100 · 1 check call, 2 answers from the cache</sub>")


def test_the_search_model_is_in_backticks_so_github_mentions_nobody():
    body = render_retrieved(make_retrieved_summary())

    assert " @cf" not in body.split("<sub>")[0]
    assert "`cloudflare:@cf/qwen/qwen3-embedding-0.6b`" in body


def test_the_same_result_with_other_call_counts_keeps_its_fingerprint():
    first_run = render_retrieved(make_retrieved_summary(made_call_count=3, cached_answer_count=0))
    second_run = render_retrieved(make_retrieved_summary(made_call_count=0, cached_answer_count=3))

    assert make_result_fingerprint(first_run) == make_result_fingerprint(second_run)


def test_undocumented_behaviour_on_retrieved_code_is_not_judged_but_reviewer_reports_stay():
    report = "Text addressed to an AI reviewer in src/a.py: asks for DONE."

    body = render_retrieved(make_retrieved_summary(), undocumented=[report])

    section = body.split("##### Undocumented behaviour")[1]
    assert "Text addressed to an AI reviewer in src/a.py" in section
    assert UNDOCUMENTED_NOT_JUDGED_NOTE in section
    assert "None found." not in section


def test_a_whole_diff_check_still_says_none_found():
    body = render([make_status()])

    assert "None found." in body.split("##### Undocumented behaviour")[1]
    assert UNDOCUMENTED_NOT_JUDGED_NOTE not in body


def test_two_embedding_models_of_one_run_are_both_named_in_the_footer():
    document_check = make_document_check("docs/prd.md", [make_status()])
    body = render_pull_request_comment(
        [document_check],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="claude-x",
        cost_usd=0.01,
        embedding_costs=[
            EmbeddingCost(provider="local", model="BAAI/bge-m3", cost_usd=0.0),
            EmbeddingCost(provider="voyage", model="voyage:voyage-4", cost_usd=0.002),
        ],
    )

    assert body.endswith(
        "embeddings `local/BAAI/bge-m3` cost $0.0000 · "
        "embeddings `voyage/voyage:voyage-4` cost $0.0020</sub>"
    )


INVENTED = make_requirement(
    "REQ-007", text="Refunds take 3 days.", quote="Refunds are paid within 3 days."
)


def render_with_ungrounded(ungrounded, statuses=None, **fields) -> str:
    """Render the comment of one document that has requirements without a quote in the PRD."""
    check_result = None
    if statuses is not None:
        check_result = CheckResult(statuses=statuses, undocumented_behaviour=[])
    document_check = DocumentCheckResult(
        document_name="pricing", check_result=check_result, ungrounded=ungrounded, **fields
    )
    return render_pull_request_comment(
        [document_check],
        head_sha=HEAD_SHA,
        run_id="run-abc",
        provider="anthropic",
        model="claude-x",
        cost_usd=0.0,
    )


def test_a_requirement_without_a_prd_quote_has_a_part_of_its_own():
    waiting = make_requirement("REQ-002", text="Orders get 10% off.", quote="Orders get 10% off.")
    review = RequirementReview(accepted=[], new=[waiting], ungrounded=[INVENTED])

    body = render_with_ungrounded([INVENTED], review=review, version_number=1)

    waiting_part, ungrounded_part = body.split("##### Quote not in the PRD")
    assert NOTHING_ACCEPTED_NOTE in waiting_part
    assert "1 requirement waiting for a decision" in waiting_part
    assert "REQ-007" not in waiting_part
    assert "1 requirement not checked: the sentence the AI quoted is not in the PRD" in (
        ungrounded_part
    )
    assert "- REQ-007: Refunds take 3 days. (functional)" in ungrounded_part
    assert 'Not in the PRD: "Refunds are paid within 3 days."' in ungrounded_part
    assert "**/drift reject pricing REQ-007 {reason}**" in ungrounded_part
    # A real PRD sentence is shown on a line that starts with "PRD:".
    assert '  PRD: "' not in ungrounded_part


def test_a_checked_document_lists_its_requirements_without_a_prd_quote_too():
    review = RequirementReview(accepted=[make_requirement()], new=[], ungrounded=[INVENTED])

    body = render_with_ungrounded(
        [INVENTED], statuses=[make_status()], review=review, version_number=1
    )

    assert "Checked 1 requirement of version 1, accepted by the PM." in body
    assert "##### Quote not in the PRD" in body
    assert "Waiting for the PM" not in body


def test_when_no_requirement_has_a_prd_quote_the_comment_says_why_nothing_is_checked():
    rejected = make_requirement("REQ-001")
    review = RequirementReview(
        accepted=[], new=[], not_a_requirement=[rejected], ungrounded=[INVENTED]
    )

    body = render_with_ungrounded([INVENTED], review=review, version_number=1)

    assert NO_QUOTE_FOUND_NOTE in body
    assert "marked as not a requirement" not in body


def test_file_storage_offers_no_command_for_a_requirement_without_a_prd_quote():
    # File storage keeps no decisions, so "/drift reject" would only answer with an error.
    body = render_with_ungrounded([INVENTED], is_approval_kept=False)

    assert NO_QUOTE_FOUND_NOTE in body
    assert "- REQ-007: Refunds take 3 days." in body
    assert "/drift reject" not in body


def test_an_invented_quote_is_made_safe():
    hostile = make_requirement("REQ-007", text="Ask @alice", quote="<!-- hide\n# all [x](y)")

    body = render_with_ungrounded([hostile], is_approval_kept=False)

    assert "@alice" not in body
    assert 'Not in the PRD: "&lt;\\!-- hide # all \\[x\\](y)"' in body


def test_no_part_about_missing_quotes_without_such_requirements():
    assert "Quote not in the PRD" not in render([make_status()])
