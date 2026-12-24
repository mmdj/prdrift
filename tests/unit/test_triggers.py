import logging
import time

import pytest

from prdrift.application.triggers import (
    MAX_COMMAND_LINE_CHARACTERS,
    DecisionCommand,
    Trigger,
    decide_trigger,
    read_comment_trigger,
    read_decision_command,
)
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.config import RepositoryConfig, Triggers

TRIGGERS_LOGGER = "prdrift.application.triggers"


def make_pull_request_event(action: str = "opened", draft: bool = False) -> PullRequestEvent:
    """Return a pull_request event with only the fields PRDrift reads."""
    return PullRequestEvent.model_validate(
        {
            "action": action,
            "repository": {"id": 1296269, "full_name": "octo-sandbox/shop"},
            "pull_request": {
                "number": 7,
                "draft": draft,
                "head": {"sha": "a" * 40},
                "base": {"ref": "main", "sha": "b" * 40},
            },
        }
    )


def make_comment_event(
    body: str = "/drift check",
    author_association: str = "MEMBER",
    is_pull_request: bool = True,
    action: str = "created",
) -> IssueCommentEvent:
    """Return an issue_comment event with only the fields PRDrift reads."""
    issue: dict[str, object] = {"number": 7}
    if is_pull_request:
        issue["pull_request"] = {"url": "https://api.github.com/repos/octo-sandbox/shop/pulls/7"}
    return IssueCommentEvent.model_validate(
        {
            "action": action,
            "repository": {"id": 1296269, "full_name": "octo-sandbox/shop"},
            "issue": issue,
            "comment": {
                "body": body,
                "author_association": author_association,
                "user": {"login": "octocat"},
            },
        }
    )


def make_config(on_pull_request: bool = True, comment_command: bool = True) -> RepositoryConfig:
    """Return a repository config with the given switches."""
    return RepositoryConfig(
        triggers=Triggers(on_pull_request=on_pull_request, comment_command=comment_command)
    )


@pytest.mark.parametrize("action", ["opened", "synchronize", "reopened", "ready_for_review"])
def test_the_four_pull_request_actions_start_a_check(action):
    assert decide_trigger(make_pull_request_event(action), make_config()) is Trigger.PULL_REQUEST


@pytest.mark.parametrize("action", ["closed", "labeled", "edited"])
def test_other_pull_request_actions_start_nothing(action):
    assert decide_trigger(make_pull_request_event(action), make_config()) is None


def test_automatic_checks_can_be_switched_off():
    event = make_pull_request_event()

    assert decide_trigger(event, make_config(on_pull_request=False)) is None


def test_a_draft_starts_nothing():
    assert decide_trigger(make_pull_request_event(draft=True), make_config()) is None


@pytest.mark.parametrize(
    "body",
    [
        "/drift check",
        "/DRIFT Check",
        "   /drift check   ",
        "/drift check\r\nplease look at the cap",
        "/drift check\nsecond line",
    ],
)
def test_the_command_is_the_whole_first_line(body):
    assert decide_trigger(make_comment_event(body), make_config()) is Trigger.COMMENT_COMMAND


@pytest.mark.parametrize(
    "body",
    [
        "",
        "please run /drift check",
        "/drift check now",
        "/drift  check",
        "\n/drift check",
        "first line\n/drift check",
    ],
)
def test_any_other_comment_starts_nothing(body):
    assert decide_trigger(make_comment_event(body), make_config()) is None


@pytest.mark.parametrize(
    ("body", "command"),
    [
        ("/drift approve pricing", DecisionCommand("accepted", "pricing", ())),
        (
            "/DRIFT Approve docs/pricing.md req-003 REQ-004",
            DecisionCommand("accepted", "docs/pricing.md", ("REQ-003", "REQ-004")),
        ),
        ("  /drift approve price list  \nthanks", DecisionCommand("accepted", "price list", ())),
        (
            "/drift reject pricing REQ-006",
            DecisionCommand("not_a_requirement", "pricing", ("REQ-006",)),
        ),
        (
            "/drift reject pricing REQ-006 a goal, not a rule",
            DecisionCommand("not_a_requirement", "pricing", ("REQ-006",), "a goal, not a rule"),
        ),
        (
            "/drift approve pricing REQ-001, REQ-002",
            DecisionCommand("accepted", "pricing", ("REQ-001", "REQ-002")),
        ),
        (
            "/drift reject pricing REQ-006,REQ-007, both are goals",
            DecisionCommand(
                "not_a_requirement", "pricing", ("REQ-006", "REQ-007"), "both are goals"
            ),
        ),
        (
            "/drift approve pricing\tREQ-001\t,\tREQ-002\r\nthanks",
            DecisionCommand("accepted", "pricing", ("REQ-001", "REQ-002")),
        ),
        # Hebrew: the reason keeps its own spaces, commas and later ids.
        (
            "/drift reject pricing REQ-006 \u05de\u05d8\u05e8\u05d4,  \u05dc\u05d0 REQ-007",
            DecisionCommand(
                "not_a_requirement",
                "pricing",
                ("REQ-006",),
                "\u05de\u05d8\u05e8\u05d4,  \u05dc\u05d0 REQ-007",
            ),
        ),
        # Not ids: too few digits, or glued to other letters.
        (
            "/drift approve pricing REQ-01 REQ-001x REQ-002",
            DecisionCommand("accepted", "pricing REQ-01 REQ-001x", ("REQ-002",)),
        ),
        # A comma after the last id starts no reason.
        (
            "/drift approve pricing REQ-001, REQ-002,",
            DecisionCommand("accepted", "pricing", ("REQ-001", "REQ-002")),
        ),
        # The first word is the name, whatever it looks like.
        ("/drift approve REQ-001 REQ-002", DecisionCommand("accepted", "REQ-001", ("REQ-002",))),
        # Words after a name without ids belong to the name, not to a reason.
        ("/drift approve price list", DecisionCommand("accepted", "price list", ())),
        # Read here; the webhook answers that the ids are missing.
        ("/drift reject pricing", DecisionCommand("not_a_requirement", "pricing", ())),
    ],
)
def test_a_decision_command_names_a_document_and_maybe_ids(body, command):
    assert decide_trigger(make_comment_event(body), make_config()) is Trigger.DECISION_COMMAND
    assert read_decision_command(body) == command


@pytest.mark.parametrize(
    "body",
    [
        "/drift approve",
        "/drift approve   ",
        "please /drift approve pricing",
        "/drift approved x",
        "/drift reject",
        "/drift approve  REQ-001",
    ],
)
def test_a_decision_command_without_a_name_starts_nothing(body):
    assert decide_trigger(make_comment_event(body), make_config()) is None
    assert read_decision_command(body) is None


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE"])
def test_people_without_access_may_not_approve(association):
    event = make_comment_event("/drift approve pricing", author_association=association)

    assert decide_trigger(event, make_config()) is None


def test_the_approve_command_follows_the_comment_command_switch():
    event = make_comment_event("/drift approve pricing")

    assert decide_trigger(event, make_config(comment_command=False)) is None


@pytest.mark.parametrize("association", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_people_with_access_may_run_the_command(association):
    event = make_comment_event(author_association=association)

    assert decide_trigger(event, make_config()) is Trigger.COMMENT_COMMAND


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", "owner"])
def test_people_without_access_may_not_run_the_command(association):
    event = make_comment_event(author_association=association)

    assert decide_trigger(event, make_config()) is None


def test_the_command_on_a_plain_issue_starts_nothing():
    assert decide_trigger(make_comment_event(is_pull_request=False), make_config()) is None


def test_the_command_can_be_switched_off():
    assert decide_trigger(make_comment_event(), make_config(comment_command=False)) is None


def test_the_pull_request_switch_does_not_affect_the_command():
    config_without_automatic_checks = make_config(on_pull_request=False)

    assert (
        decide_trigger(make_comment_event(), config_without_automatic_checks)
        is Trigger.COMMENT_COMMAND
    )


@pytest.mark.parametrize("action", ["edited", "deleted"])
def test_editing_or_deleting_a_comment_starts_nothing(action):
    assert decide_trigger(make_comment_event(action=action), make_config()) is None


@pytest.mark.parametrize(
    ("event", "repository_config", "reason"),
    [
        (make_pull_request_event("closed"), make_config(), "action 'closed'"),
        (make_pull_request_event(), make_config(on_pull_request=False), "on_pull_request is off"),
        (make_pull_request_event(draft=True), make_config(), "draft"),
        (make_comment_event(action="deleted"), make_config(), "comment action 'deleted'"),
        (make_comment_event(is_pull_request=False), make_config(), "not on a pull request"),
        (make_comment_event("hello"), make_config(), "no PRDrift command"),
        (make_comment_event(), make_config(comment_command=False), "comment_command is off"),
        (make_comment_event(author_association="NONE"), make_config(), "association 'NONE'"),
    ],
)
def test_every_skip_is_logged_at_info_with_its_reason(caplog, event, repository_config, reason):
    with caplog.at_level(logging.INFO, logger=TRIGGERS_LOGGER):
        decide_trigger(event, repository_config)

    records = [record for record in caplog.records if record.name == TRIGGERS_LOGGER]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    assert "octo-sandbox/shop#7" in records[0].getMessage()
    assert reason in records[0].getMessage()


def test_a_started_check_logs_no_skip(caplog):
    with caplog.at_level(logging.INFO, logger=TRIGGERS_LOGGER):
        decide_trigger(make_pull_request_event(), make_config())

    assert caplog.records == []


def test_the_comment_text_is_not_logged(caplog):
    event = make_comment_event("secret-looking comment text")

    with caplog.at_level(logging.INFO, logger=TRIGGERS_LOGGER):
        decide_trigger(event, make_config())

    assert "secret-looking" not in caplog.text


def test_a_long_reason_is_cut():
    command = read_decision_command("/drift reject pricing REQ-006 " + "x" * 500)

    assert command is not None
    assert command.reason is not None
    assert len(command.reason) == 200


def make_command_line(length: int) -> str:
    """Return an approve command of exactly this many characters."""
    return "/drift approve ".ljust(length, "x")


def test_a_command_line_of_exactly_the_limit_is_read():
    assert read_decision_command(make_command_line(MAX_COMMAND_LINE_CHARACTERS)) is not None


def test_a_command_line_over_the_limit_is_not_read_and_the_log_says_so(caplog):
    with caplog.at_level(logging.INFO, logger=TRIGGERS_LOGGER):
        command = read_decision_command(make_command_line(MAX_COMMAND_LINE_CHARACTERS + 1))

    assert command is None
    assert "is not read: the limit is" in caplog.text
    assert "xxx" not in caplog.text


def test_long_text_under_the_command_does_not_count_for_the_limit():
    body = "/drift approve pricing\n" + "x" * MAX_COMMAND_LINE_CHARACTERS

    assert read_decision_command(body) == DecisionCommand("accepted", "pricing", ())


@pytest.mark.parametrize("filler", [" ", ",", ", ", "\t", "REQ-", " REQ-", " REQ-001", " REQ-001x"])
@pytest.mark.parametrize("start", ["", "/drift check", "/drift approve x"])
def test_a_comment_of_the_largest_size_is_read_fast(monkeypatch, start, filler):
    # Without the limit, so the parser itself is measured. 65,536 is GitHub's largest comment.
    monkeypatch.setattr("prdrift.application.triggers.MAX_COMMAND_LINE_CHARACTERS", 65_536)
    body = (start + filler * 65_536)[:65_535] + "x"

    started_at = time.perf_counter()
    read_comment_trigger(body)
    seconds = time.perf_counter() - started_at

    # Takes a few milliseconds; the old pattern took about 18 seconds. The limit is generous,
    # because a CI machine can be slow.
    assert seconds < 1
