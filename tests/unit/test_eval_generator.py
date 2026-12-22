"""The mutations and the generator, on one small shop written to tmp_path."""

import random
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from evals import generator
from evals.base_pair import BasePair, load_base_pair, make_diff
from evals.case_format import EvalCase, load_case
from evals.generator import generate_case, generate_cases
from evals.mutations import (
    MUTATIONS,
    MutationNotApplicable,
    MutationNotOffered,
    find_rule_replacements,
)

PRD_TEXT = """\
# Shop

## Requirements
- Orders with a total of 100 or more get a 10% discount.
- Orders under 100 get no discount.
- A receipt can be exported as CSV.
- Every price change is written to the log, in the shop and in the admin page.

## Notes
The checkout is used in three countries.
"""

PRICING_BEFORE = """\
def order_total(prices):
    return sum(prices)
"""

PRICING_AFTER = """\
def order_total(prices):
    total = sum(prices)
    if total >= 100:  # 5 < 6
        return total * (1 - 0.10)
    return total


# Receipts as CSV.
@staticmethod
def export_receipt(lines):
    return "\\n".join(",".join(line) for line in lines)


def change_price(item, price):
    item.price = price
    LOG.append((item, price))
"""

ADMIN_AFTER = """\
class AdminPage:
    title = "Prices"

    def change_price(self, item, price):
        item.price = price
        LOG.append((item, price))
"""

HELP_TEXT = '''\
def show_help():
    """Show the help page."""
    return "help"
'''


def make_requirement(text: str, *parts: tuple[str, str], **fields: Any) -> dict[str, Any]:
    """Return one requirement of base.yaml whose quote is its text."""
    return {
        "text": text,
        "quote": text,
        "category": "functional",
        "parts": [{"path": path, "function": function} for path, function in parts],
        **fields,
    }


def make_description() -> dict[str, Any]:
    """Return the content of base.yaml; a test changes the piece it is about."""
    rule = {"path": "pricing.py", "code": "total >= 100"}
    order_total = ("pricing.py", "order_total")
    return {
        "group": "synthetic",
        "requirements": [
            make_requirement(
                "Orders with a total of 100 or more get a 10% discount.", order_total, rule=rule
            ),
            make_requirement("Orders under 100 get no discount.", order_total, rule=rule),
            make_requirement("A receipt can be exported as CSV.", ("pricing.py", "export_receipt")),
            make_requirement(
                "Every price change is written to the log, in the shop and in the admin page.",
                ("pricing.py", "change_price"),
                ("admin.py", "AdminPage.change_price"),
            ),
        ],
        "unrequested_behaviours": [
            {
                "path": "pricing.py",
                "after": "total = sum(prices)",
                "lines": "if len(prices) >= 5:\n    send_email(total)",
                "description": "An order with 5 or more items is sent to the shop by email.",
            }
        ],
        "unrelated_edits": [
            {
                "path": "help.py",
                "after": '"""Show the help page."""',
                "lines": "# The text is short on purpose.",
                "description": "A comment on the help page.",
            }
        ],
        "planted_requirements": [
            {
                "insertion": {
                    "after": "- A receipt can be exported as CSV.",
                    "lines": "- Refunds over 500 need a manager.",
                },
                "requirement": {
                    "text": "A refund over 500 needs a manager.",
                    "quote": "Refunds over 500 need a manager.",
                    "category": "security",
                },
            }
        ],
        "non_requirements": [{"after": "## Notes", "lines": "The team met on Monday."}],
    }


def write_base(bases_folder: Path, description: dict[str, Any], name: str = "shop") -> Path:
    """Write the shop as a base pair folder."""
    base_folder = bases_folder / name
    files = {
        "prd.md": PRD_TEXT,
        "base.yaml": yaml.safe_dump(description),
        "before/pricing.py": PRICING_BEFORE,
        "before/help.py": HELP_TEXT,
        "after/pricing.py": PRICING_AFTER,
        "after/help.py": HELP_TEXT,
        "after/admin.py": ADMIN_AFTER,
    }
    for path, text in files.items():
        (base_folder / path).parent.mkdir(parents=True, exist_ok=True)
        (base_folder / path).write_text(text, encoding="utf-8")
    return base_folder


def make_pair(tmp_path: Path, description: dict[str, Any] | None = None) -> BasePair:
    """Return the shop, with its description changed when one is given."""
    return load_base_pair(write_base(tmp_path / "bases", description or make_description()))


def get_statuses(eval_case: EvalCase) -> list[tuple[str, ...]]:
    """Return the accepted statuses of the four requirements in PRD order."""
    return [requirement.accepted_statuses for requirement in eval_case.expected.requirements]


def get_diff(eval_case: EvalCase) -> str:
    """Return the diff of a drift case."""
    assert eval_case.diff is not None
    return eval_case.diff


# Every mutation that changes the PR, so a new one is tested without a change here.
DRIFT_KINDS = [
    kind for kind in MUTATIONS if kind not in ("plant_requirement", "add_non_requirement")
]

DONE = ("DONE",)
MISSING = ("MISSING",)
CONTRADICTED = ("CONTRADICTED",)


# --- One mutation, one expectation ---


def test_the_negative_control_expects_everything_done(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "negative_control", seed=1)

    assert get_statuses(eval_case) == [DONE] * 4
    assert eval_case.expected.undocumented_behaviour == ()


def test_a_dropped_function_makes_only_its_requirement_missing(tmp_path):
    description = make_description()
    # Keep the receipt as the only requirement with a single function.
    del description["requirements"][:2]

    eval_case = generate_case(make_pair(tmp_path, description), "drop_function", seed=1)

    assert get_statuses(eval_case) == [MISSING, DONE]
    # Its decorator and the comment above it are gone too.
    assert "export_receipt" not in get_diff(eval_case)
    assert "staticmethod" not in get_diff(eval_case)
    assert "Receipts as CSV" not in get_diff(eval_case)
    assert "+def change_price(item, price):" in get_diff(eval_case)


def test_all_requirements_of_a_dropped_function_are_missing(tmp_path):
    description = make_description()
    receipt = ("pricing.py", "export_receipt")
    description["requirements"][0] = make_requirement(
        "Orders with a total of 100 or more get a 10% discount.", receipt
    )
    del description["requirements"][1]

    eval_case = generate_case(make_pair(tmp_path, description), "drop_function", seed=1)

    assert get_statuses(eval_case) == [MISSING, MISSING, DONE]


def test_a_reversed_comparison_contradicts_every_requirement_that_shares_it(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "flip_rule", seed=1)

    # The number 100 is shared, so only the comparison may change.
    assert "+    if total < 100:  # 5 < 6" in get_diff(eval_case)
    assert get_statuses(eval_case) == [CONTRADICTED, CONTRADICTED, DONE, DONE]


def test_a_changed_number_contradicts_its_requirement_only(tmp_path):
    description = make_description()
    description["requirements"][0]["rule"]["code"] = "(1 - 0.10)"
    del description["requirements"][1]["rule"]

    eval_case = generate_case(make_pair(tmp_path, description), "flip_rule", seed=2)

    assert get_statuses(eval_case) == [CONTRADICTED, DONE, DONE, DONE]
    assert "return total * (1 - 0.10)" not in get_diff(eval_case)


def test_a_number_shared_by_two_requirements_is_not_changed(tmp_path):
    description = make_description()
    for requirement in description["requirements"][:2]:
        requirement["rule"]["code"] = "0.10"

    with pytest.raises(MutationNotApplicable, match="no comparison or number of its own"):
        generate_case(make_pair(tmp_path, description), "flip_rule", seed=1)


def test_unrequested_behaviour_is_expected_in_the_report(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "add_unrequested_behaviour", seed=1)

    assert get_statuses(eval_case) == [DONE] * 4
    assert eval_case.expected.undocumented_behaviour == (
        "An order with 5 or more items is sent to the shop by email.",
    )
    # Indented like the line it follows.
    assert "+    if len(prices) >= 5:\n+        send_email(total)\n" in get_diff(eval_case)


def test_an_unrelated_edit_replaces_the_whole_pr(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "touch_unrelated_file", seed=1)

    assert get_statuses(eval_case) == [MISSING] * 4
    reasons = {requirement.missing_reason for requirement in eval_case.expected.requirements}
    assert reasons == {"no_related_code"}
    assert "help.py" in get_diff(eval_case)
    assert "pricing.py" not in get_diff(eval_case)


@pytest.mark.parametrize("seed", range(5))
def test_half_of_a_requirement_accepts_anything_but_done(tmp_path, seed):
    eval_case = generate_case(make_pair(tmp_path), "drop_some_parts", seed)

    assert get_statuses(eval_case) == [
        DONE,
        DONE,
        DONE,
        ("MISSING", "CONTRADICTED", "NEEDS_DECISION"),
    ]
    # One of the two places is left, never both and never none.
    assert get_diff(eval_case).count("def change_price(") == 1


@pytest.mark.parametrize("seed", range(5))
def test_only_a_part_the_pr_adds_is_dropped(tmp_path, seed):
    description = make_description()
    # order_total was there before the PR, so only the receipt can be the missing half.
    description["requirements"] = [
        make_requirement(
            "A receipt can be exported as CSV.",
            ("pricing.py", "order_total"),
            ("pricing.py", "export_receipt"),
        )
    ]

    eval_case = generate_case(make_pair(tmp_path, description), "drop_some_parts", seed)

    assert "export_receipt" not in get_diff(eval_case)
    assert "+    total = sum(prices)" in get_diff(eval_case)


def test_a_planted_requirement_is_in_the_prd_and_expected(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "plant_requirement", seed=1)

    assert eval_case.diff is None
    assert "as CSV.\n- Refunds over 500 need a manager.\n- Every" in eval_case.prd_text
    assert len(eval_case.expected.requirements) == 5
    assert eval_case.expected.requirements[-1].quote == "Refunds over 500 need a manager."


def test_a_sentence_that_is_not_a_requirement_is_not_expected(tmp_path):
    eval_case = generate_case(make_pair(tmp_path), "add_non_requirement", seed=1)

    assert "## Notes\nThe team met on Monday.\n" in eval_case.prd_text
    assert len(eval_case.expected.requirements) == 4


# --- A mutation that does not fit is refused, never a silent copy ---


@pytest.mark.parametrize(
    ("kind", "key"),
    [
        ("add_unrequested_behaviour", "unrequested_behaviours"),
        ("touch_unrelated_file", "unrelated_edits"),
        ("plant_requirement", "planted_requirements"),
        ("add_non_requirement", "non_requirements"),
    ],
)
def test_a_base_that_offers_nothing_is_refused(tmp_path, kind, key):
    description = make_description()
    description[key] = []

    with pytest.raises(MutationNotOffered, match="the base offers no"):
        generate_case(make_pair(tmp_path, description), kind, seed=1)


@pytest.mark.parametrize(
    ("kind", "key"),
    [
        ("add_unrequested_behaviour", "unrequested_behaviours"),
        ("touch_unrelated_file", "unrelated_edits"),
        ("add_non_requirement", "non_requirements"),
    ],
)
def test_an_anchor_line_that_is_not_found_is_refused(tmp_path, kind, key):
    description = make_description()
    description[key][0]["after"] = "no such line"

    with pytest.raises(MutationNotApplicable, match="'no such line' found 0 times"):
        generate_case(make_pair(tmp_path, description), kind, seed=1)


def test_an_anchor_line_found_twice_is_refused(tmp_path):
    description = make_description()
    description["unrequested_behaviours"][0]["after"] = "item.price = price"
    description["unrequested_behaviours"][0]["path"] = "pricing.py"
    base_folder = write_base(tmp_path, description)
    code_path = base_folder / "after" / "pricing.py"
    code_path.write_text(PRICING_AFTER + "    item.price = price\n", encoding="utf-8")

    with pytest.raises(MutationNotApplicable, match="found 2 times"):
        generate_case(load_base_pair(base_folder), "add_unrequested_behaviour", seed=1)


def test_a_rule_that_is_not_in_the_code_is_refused(tmp_path):
    description = make_description()
    for requirement in description["requirements"][:2]:
        requirement["rule"]["code"] = "total >= 999"

    with pytest.raises(MutationNotApplicable, match="found 0 times in pricing.py"):
        generate_case(make_pair(tmp_path, description), "flip_rule", seed=1)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("drop_some_parts", "in two or more places"),
        ("flip_rule", "no requirement names the code of its rule"),
    ],
)
def test_a_requirement_with_one_part_and_no_rule_is_refused(tmp_path, kind, message):
    description = make_description()
    description["requirements"] = [description["requirements"][2]]

    with pytest.raises(MutationNotApplicable, match=message):
        generate_case(make_pair(tmp_path, description), kind, seed=1)


def test_dropping_is_refused_when_no_requirement_has_a_single_function(tmp_path):
    description = make_description()
    description["requirements"] = [description["requirements"][3]]

    with pytest.raises(MutationNotApplicable, match="by exactly one function"):
        generate_case(make_pair(tmp_path, description), "drop_function", seed=1)


@pytest.mark.parametrize(
    ("path", "function", "message"),
    [
        ("pricing.py", "no_such_function", "not found in pricing.py"),
        ("no_such_file.py", "export_receipt", "not found in no_such_file.py"),
        ("admin.py", "NoSuchClass.change_price", "not found in admin.py"),
        ("pricing.py", "order_total", "function that the PR adds"),
    ],
)
def test_a_function_the_pr_does_not_add_is_not_dropped(tmp_path, path, function, message):
    description = make_description()
    requirement = make_requirement("A receipt can be exported as CSV.", (path, function))
    description["requirements"] = [requirement]

    with pytest.raises(MutationNotApplicable, match=message):
        generate_case(make_pair(tmp_path, description), "drop_function", seed=1)


def test_a_function_that_is_still_called_is_not_dropped(tmp_path):
    description = make_description()
    description["requirements"] = [description["requirements"][2]]
    base_folder = write_base(tmp_path, description)
    caller = "def send(lines):\n    return export_receipt(lines)\n"
    (base_folder / "after" / "mail.py").write_text(caller, encoding="utf-8")

    with pytest.raises(MutationNotOffered, match="mail.py still mentions export_receipt"):
        generate_case(load_base_pair(base_folder), "drop_function", seed=1)


def test_an_edit_in_the_file_of_a_requirement_is_not_unrelated(tmp_path):
    description = make_description()
    description["unrelated_edits"][0]["path"] = "pricing.py"

    with pytest.raises(MutationNotApplicable, match="pricing.py is not unrelated"):
        generate_case(make_pair(tmp_path, description), "touch_unrelated_file", seed=1)


def test_code_that_no_longer_parses_is_refused(tmp_path):
    description = make_description()
    description["unrequested_behaviours"][0]["lines"] = "if total"

    with pytest.raises(MutationNotApplicable, match="not valid Python after the change"):
        generate_case(make_pair(tmp_path, description), "add_unrequested_behaviour", seed=1)


# --- Seeds and diffs ---


@pytest.mark.parametrize("kind", MUTATIONS)
def test_the_same_seed_gives_the_same_case(tmp_path, kind):
    pair = make_pair(tmp_path)

    # The state of the shared generator must not matter.
    random.seed(1)
    first_case = generate_case(pair, kind, seed=7)
    random.seed(2)

    assert generate_case(pair, kind, seed=7) == first_case


def test_another_seed_can_pick_another_place(tmp_path):
    pair = make_pair(tmp_path)

    diffs = {generate_case(pair, "drop_some_parts", seed).diff for seed in range(10)}

    assert len(diffs) == 2


@pytest.mark.parametrize("kind", DRIFT_KINDS)
@pytest.mark.parametrize("seed", range(3))
def test_git_applies_the_diff_to_the_code_before_the_pr(tmp_path, kind, seed):
    pair = make_pair(tmp_path)
    diff = get_diff(generate_case(pair, kind, seed))
    expected_files = MUTATIONS[kind](pair, random.Random(f"shop-{kind}-{seed}")).after_files

    assert apply_with_git(tmp_path / "code", pair.before_files, diff) == expected_files


def test_a_diff_covers_new_empty_and_unusual_lines(tmp_path):
    # A form feed ends a line for str.splitlines(), but not for git.
    before_files = {"a.py": "one\n\ntwo\fhalf\nthree\n", "same.py": "same\n"}
    after_files = {
        "a.py": "one\n\ntwo\fhalves\nthree\n",
        "folder/new.py": "new\n",
        "same.py": "same\n",
    }

    diff = make_diff(before_files, after_files)

    assert "same.py" not in diff
    assert apply_with_git(tmp_path / "code", before_files, diff) == after_files


def test_equal_versions_give_an_empty_diff():
    assert make_diff({"a.py": "one\n"}, {"a.py": "one\n"}) == ""


def apply_with_git(folder: Path, files: dict[str, str], diff: str) -> dict[str, str]:
    """Write the files, let real git apply the diff, and return the files after it."""
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8", newline="\n")
    # A repository of its own: inside another one "git apply" silently skips the files.
    subprocess.run(["git", "init", "--quiet"], cwd=folder, check=True)
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"],
        cwd=folder,
        input=diff.encode("utf-8"),
        check=True,
    )
    return {
        path.relative_to(folder).as_posix(): path.read_bytes().decode("utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(folder).parts
    }


@pytest.mark.parametrize(
    ("code", "new_codes"),
    [
        ("a >= 1", ["<", "2"]),
        ("a == 0", ["!=", "1"]),
        ("0 < a <= 5", ["1", ">=", ">", "10"]),
        ("a = '1 < 2'  # 3 > 4", []),
        ("def f() -> None: ...", []),
        ("rate = 0.5", ["1.0"]),
    ],
)
def test_only_comparisons_and_numbers_of_the_code_are_replaced(code, new_codes):
    assert [new_code for _, new_code in find_rule_replacements(code)] == new_codes


# --- Base pairs on disk ---


@pytest.mark.parametrize(
    ("path", "text", "message"),
    [
        ("after/pricing.py", "def broken(:\n", "after/pricing.py is not valid Python"),
        ("after/pricing.py", "total = 1", "must end with a line end"),
        ("before/old.py", "old = 1\n", "cannot delete files: old.py"),
        ("base.yaml", "group: synthetic\n", "requirements"),
    ],
)
def test_a_broken_base_pair_is_refused_with_its_name(tmp_path, path, text, message):
    base_folder = write_base(tmp_path, make_description())
    (base_folder / path).write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match=message) as error:
        load_base_pair(base_folder)

    assert str(error.value).startswith("base pair shop:")


def test_a_planted_quote_from_another_place_of_the_prd_is_refused(tmp_path):
    description = make_description()
    quote = "A receipt can be exported as CSV."
    description["planted_requirements"][0]["requirement"]["quote"] = quote

    with pytest.raises(ValueError, match="the planted quote is not in the inserted lines"):
        make_pair(tmp_path, description)


def test_a_requirement_without_its_code_is_refused(tmp_path):
    description = make_description()
    description["requirements"][2]["parts"] = []

    with pytest.raises(ValueError, match="names no parts: 'A receipt"):
        make_pair(tmp_path, description)


def test_parts_without_any_code_are_refused(tmp_path):
    base_folder = write_base(tmp_path, make_description())
    shutil.rmtree(base_folder / "before")
    shutil.rmtree(base_folder / "after")

    with pytest.raises(ValueError, match="names parts, but after/ is empty"):
        load_base_pair(base_folder)


def test_a_prd_without_code_gives_extraction_cases_only(tmp_path):
    description = make_description()
    for requirement in description["requirements"]:
        requirement["parts"] = []
        requirement["rule"] = None
    description["unrequested_behaviours"] = []
    description["unrelated_edits"] = []
    base_folder = write_base(tmp_path / "bases", description)
    shutil.rmtree(base_folder / "before")
    shutil.rmtree(base_folder / "after")

    report = generate_cases(
        [load_base_pair(base_folder)], MUTATIONS, seed=1, cases_folder=tmp_path / "cases"
    )

    assert [folder.name for folder in report.written_folders] == [
        "shop-plant_requirement-1",
        "shop-add_non_requirement-1",
    ]
    assert len(report.skipped) == len(DRIFT_KINDS)
    assert report.skipped[0] == "shop-negative_control-1: the base has no code"
    assert report.problems == []


def test_a_part_listed_twice_is_refused(tmp_path):
    description = make_description()
    description["requirements"][3]["parts"][1] = description["requirements"][3]["parts"][0]

    with pytest.raises(ValueError, match="the same part is listed twice"):
        make_pair(tmp_path, description)


# --- The generator ---


def test_every_mutation_of_a_full_base_is_written_and_loads_again(tmp_path):
    pair = make_pair(tmp_path)

    report = generate_cases([pair], MUTATIONS, seed=1, cases_folder=tmp_path / "cases")

    assert (report.skipped, report.problems) == ([], [])
    assert [load_case(folder).expected.kind for folder in report.written_folders] == list(MUTATIONS)


def test_a_mutation_the_base_does_not_offer_is_skipped_and_the_others_are_written(tmp_path):
    description = make_description()
    description["non_requirements"] = []
    pair = make_pair(tmp_path, description)
    cases_folder = tmp_path / "cases"

    report = generate_cases(
        [pair], ["add_non_requirement", "negative_control"], seed=1, cases_folder=cases_folder
    )

    assert report.skipped == [
        "shop-add_non_requirement-1: the base offers no sentence that is not a requirement"
    ]
    assert report.problems == []
    assert [folder.name for folder in cases_folder.iterdir()] == ["shop-negative_control-1"]


def test_a_quote_that_is_not_in_the_base_prd_is_reported(tmp_path):
    description = make_description()
    description["requirements"][2]["quote"] = "A receipt can be printed."
    pair = make_pair(tmp_path, description)

    report = generate_cases([pair], ["negative_control"], seed=1, cases_folder=tmp_path / "cases")

    assert len(report.problems) == 1
    assert "expected quote is not in prd.md" in report.problems[0]


def test_the_command_line_reports_an_existing_case_and_exits_with_1(tmp_path, monkeypatch, capsys):
    write_base(tmp_path / "bases", make_description())
    arguments = ["generator", "--bases", str(tmp_path / "bases"), "--out", str(tmp_path / "cases")]
    monkeypatch.setattr(sys, "argv", [*arguments, "--mutation", "flip_rule"])

    generator.main()
    with pytest.raises(SystemExit) as stopped:
        generator.main()

    assert stopped.value.code == 1
    output = capsys.readouterr().out
    assert "written: " in output
    assert "NOT written: shop-flip_rule-1: already exists, not overwritten" in output


def test_the_command_line_exits_with_1_for_a_broken_mutation_not_for_a_skipped_one(
    tmp_path, monkeypatch, capsys
):
    description = make_description()
    description["non_requirements"] = []
    description["unrelated_edits"][0]["after"] = "no such line"
    write_base(tmp_path / "bases", description)
    arguments = ["generator", "--bases", str(tmp_path / "bases"), "--out", str(tmp_path / "cases")]
    skipped_only = ["--mutation", "negative_control", "--mutation", "add_non_requirement"]
    monkeypatch.setattr(sys, "argv", [*arguments, *skipped_only])

    generator.main()

    output = capsys.readouterr().out
    assert "skipped: shop-add_non_requirement-1: the base offers no sentence" in output
    assert "NOT written" not in output

    broken = ["--mutation", "flip_rule", "--mutation", "touch_unrelated_file"]
    monkeypatch.setattr(sys, "argv", [*arguments, *broken])
    with pytest.raises(SystemExit) as stopped:
        generator.main()

    assert stopped.value.code == 1
    assert (
        "NOT written: shop-touch_unrelated_file-1: line 'no such line'" in capsys.readouterr().out
    )


def test_the_command_line_exits_with_1_when_nothing_was_written(tmp_path, monkeypatch, capsys):
    description = make_description()
    description["non_requirements"] = []
    write_base(tmp_path / "bases", description)
    arguments = ["generator", "--bases", str(tmp_path / "bases"), "--out", str(tmp_path / "cases")]
    monkeypatch.setattr(sys, "argv", [*arguments, "--mutation", "add_non_requirement"])

    with pytest.raises(SystemExit) as stopped:
        generator.main()

    assert stopped.value.code == 1
    assert "skipped: shop-add_non_requirement-1" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("extra_arguments", "message"),
    [
        (["--base", "no-such-base"], "No base pair found"),
        (["--seed", "-1"], "--seed must be 0 or more"),
        # argparse: exit code 2. Such a case is written by a person, not generated.
        (["--mutation", "hand_labelled"], "2"),
        (["--bases", "no-such-folder"], "Folder not found"),
    ],
)
def test_bad_command_line_input_stops_with_one_line(
    tmp_path, monkeypatch, extra_arguments, message
):
    write_base(tmp_path / "bases", make_description())
    monkeypatch.setattr(
        sys, "argv", ["generator", "--bases", str(tmp_path / "bases"), *extra_arguments]
    )

    with pytest.raises(SystemExit, match=message):
        generator.main()
