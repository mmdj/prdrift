import pytest

from prdrift.domain.models import CheckResult, DocumentCheckResult, RequirementStatus
from prdrift.domain.pull_request_comment import (
    MAX_COMMENT_CHARACTERS,
    MISSING_SECTION_NOTE,
    PULL_REQUEST_COMMENT_MARKER,
    ZERO_WIDTH_SPACE,
    make_table_cell,
    remove_comment_marker,
    render_problem_comment,
    render_pull_request_comment,
)

HEAD_SHA = "abcdef1234567890abcdef1234567890abcdef12"


def make_status(reason: str = "Matches the rule.", **fields) -> RequirementStatus:
    """Return one requirement status as the gate passes it on."""
    values = {"req_id": "REQ-001", "status": "DONE", "reason": reason, "diff_quote": None}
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


def test_a_long_body_is_cut_with_a_note_and_keeps_the_footer():
    statuses = [make_status(req_id=f"REQ-{number:03d}", reason="x" * 1000) for number in range(100)]
    body = render(statuses)

    assert len(body) == MAX_COMMENT_CHARACTERS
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
