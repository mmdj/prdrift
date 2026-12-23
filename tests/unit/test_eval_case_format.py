from pathlib import Path

import pytest

from evals.case_format import EvalCase, ExpectedAnswer, load_case, load_cases, write_case

PRD_TEXT = "# Shop\n\n- Orders of 100 or more get a 10% discount.\n"
DIFF = "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n@@ -1 +1 @@\n-old = 1\n+new = 1\n"
DRIFT_YAML = """\
level: drift
kind: negative_control
group: synthetic
requirements:
- text: Orders of 100 or more get a 10% discount.
  quote: Orders of 100 or more get a 10% discount.
  category: functional
  accepted_statuses: [DONE]
undocumented_behaviour: []
"""
CODE_PARTS = "  code_parts:\n  - {path: shop.py, symbol_name: get_total}"
SECOND_CODE_PART = "  - {path: shop.py, symbol_name: get_total}"
QUERY_REWRITE = "  query_rewrite: {english_text: Order discount, keywords: [discount]}"
EXTRACTION_YAML = """\
level: extraction
kind: plant_requirement
group: synthetic
requirements:
- text: Orders of 100 or more get a 10% discount.
  quote: Orders of 100 or more get a 10% discount.
  category: functional
"""


def write_case_files(
    cases_folder: Path, expected_yaml: str, diff: str | None = DIFF, case_id: str = "shop-1"
) -> Path:
    """Write a case by hand, the way a person labels one."""
    case_folder = cases_folder / case_id
    case_folder.mkdir(parents=True)
    (case_folder / "prd.md").write_text(PRD_TEXT, encoding="utf-8")
    (case_folder / "expected.yaml").write_text(expected_yaml, encoding="utf-8")
    if diff is not None:
        (case_folder / "change.diff").write_text(diff, encoding="utf-8")
    return case_folder


def test_a_drift_case_is_loaded_with_its_labels(tmp_path):
    eval_case = load_case(write_case_files(tmp_path, DRIFT_YAML))

    assert eval_case.case_id == "shop-1"
    assert eval_case.prd_text == PRD_TEXT
    assert eval_case.diff == DIFF
    assert (eval_case.expected.level, eval_case.expected.group) == ("drift", "synthetic")
    assert eval_case.expected.requirements[0].accepted_statuses == ("DONE",)


def test_an_extraction_case_has_no_diff(tmp_path):
    eval_case = load_case(write_case_files(tmp_path, EXTRACTION_YAML, diff=None))

    assert eval_case.diff is None
    assert eval_case.expected.undocumented_behaviour is None


@pytest.mark.parametrize(
    ("old_text", "new_text", "message"),
    [
        ("quote: Orders of 100", "quote: Orders of 200", "expected quote is not in prd.md"),
        ("quote: Orders of 100 or more get a 10% discount.", "quote: ''", "expected quote"),
        ("[DONE]", "[NOT_IN_THIS_PR]", "only a person sets it"),
        ("[DONE]", "[DONE, NOT_IN_THIS_PR]", "only a person sets it"),
        ("[DONE]", "[DONE, DONE]", "repeats a status"),
        ("[DONE]", "[]", "needs accepted_statuses"),
        ("[DONE]", "[FINISHED]", "accepted_statuses"),
        ("[DONE]", "[DONE]\n  missing_reason: no_related_code", "missing_reason needs"),
        ("undocumented_behaviour: []\n", "", "needs undocumented_behaviour"),
        ("undocumented_behaviour: []", "undocumented_behaviour: [' ']", "undocumented_behaviour"),
        ("group: synthetic", "group: french", "group"),
        ("group: synthetic", "group: synthetic\ngruop: real", "gruop"),
        ("group: synthetic", "group: synthetic\ngroup: real", "duplicate key 'group'"),
        ("group: synthetic", "group: [", "expected.yaml|flow"),
        ("group: synthetic", "group: synthetic\nignored_paths: ['../x']", "ignored_paths"),
        ("group: synthetic", "group: synthetic\nignored_paths: ['*.py']", "leave no file"),
        ("[DONE]", "[NOT_VERIFIED]", "reads every changed file"),
        ("[DONE]", f"[DONE]\n{CODE_PARTS}", "needs query_rewrite"),
        ("[DONE]", f"[DONE]\n{CODE_PARTS}\n{QUERY_REWRITE}", "code part not in head/: shop.py"),
        (
            "[DONE]",
            f"[DONE]\n{CODE_PARTS}\n{SECOND_CODE_PART}\n{QUERY_REWRITE}",
            "repeats a part",
        ),
    ],
)
def test_a_wrong_label_is_refused_with_the_case_named(tmp_path, old_text, new_text, message):
    assert old_text in DRIFT_YAML
    case_folder = write_case_files(tmp_path, DRIFT_YAML.replace(old_text, new_text))

    with pytest.raises(ValueError, match=message) as error:
        load_case(case_folder)

    assert str(error.value).startswith("eval case shop-1:")


def test_two_requirements_with_the_same_quote_are_refused(tmp_path):
    # Another letter case does not make another quote.
    requirement_lines = EXTRACTION_YAML.partition("requirements:\n")[2]
    repeated = requirement_lines.replace("quote: Orders", "quote: orders")

    with pytest.raises(ValueError, match="two requirements have the same quote"):
        load_case(write_case_files(tmp_path, EXTRACTION_YAML + repeated, diff=None))


@pytest.mark.parametrize("diff", [None, "", "not a diff\n"])
def test_a_drift_case_without_a_real_diff_is_refused(tmp_path, diff):
    with pytest.raises(ValueError, match="at least one changed file"):
        load_case(write_case_files(tmp_path, DRIFT_YAML, diff=diff))


def test_an_extraction_case_with_a_diff_is_refused(tmp_path):
    with pytest.raises(ValueError, match="an extraction case cannot have a change.diff"):
        load_case(write_case_files(tmp_path, EXTRACTION_YAML))


def test_an_extraction_case_with_statuses_is_refused(tmp_path):
    expected_yaml = EXTRACTION_YAML + "  accepted_statuses: [DONE]\n"

    with pytest.raises(ValueError, match="cannot have accepted_statuses"):
        load_case(write_case_files(tmp_path, expected_yaml, diff=None))


@pytest.mark.parametrize(
    ("extra_lines", "message"),
    [
        ("ignored_paths: ['legacy/**']\n", "cannot have ignored_paths"),
        (f"{CODE_PARTS}\n{QUERY_REWRITE}\n", "cannot have code_parts"),
    ],
)
def test_an_extraction_case_with_code_settings_is_refused(tmp_path, extra_lines, message):
    with pytest.raises(ValueError, match=message):
        load_case(write_case_files(tmp_path, EXTRACTION_YAML + extra_lines, diff=None))


def test_a_case_with_labelled_code_is_written_and_loaded_unchanged(tmp_path):
    labels = DRIFT_YAML.replace("[DONE]", f"[DONE]\n{CODE_PARTS}\n{QUERY_REWRITE}")
    case_folder = write_case_files(tmp_path / "by_hand", labels)
    (case_folder / "head" / "shop").mkdir(parents=True)
    (case_folder / "head" / "shop.py").write_text("new = 1\n", encoding="utf-8")
    (case_folder / "head" / "shop" / "cart.py").write_text("cart = 1\n", encoding="utf-8")
    eval_case = load_case(case_folder)

    assert eval_case.head_files == {"shop.py": "new = 1\n", "shop/cart.py": "cart = 1\n"}
    assert load_case(write_case(eval_case, tmp_path / "written")) == eval_case


def test_a_missing_file_is_reported_with_the_case_named(tmp_path):
    case_folder = write_case_files(tmp_path, DRIFT_YAML)
    (case_folder / "prd.md").unlink()

    with pytest.raises(ValueError, match="eval case shop-1: .*prd.md"):
        load_case(case_folder)


def test_a_folder_name_that_is_not_an_id_is_refused(tmp_path):
    with pytest.raises(ValueError, match="case_id"):
        load_case(write_case_files(tmp_path, DRIFT_YAML, case_id="Shop 1"))


def test_all_cases_are_loaded_in_the_order_of_their_ids(tmp_path):
    for case_id in ("b", "a"):
        write_case_files(tmp_path, DRIFT_YAML, case_id=case_id)
    (tmp_path / "README.md").write_text("not a case", encoding="utf-8")

    assert [eval_case.case_id for eval_case in load_cases(tmp_path)] == ["a", "b"]


def test_a_written_case_is_loaded_unchanged_with_hebrew_kept_readable(tmp_path):
    # "Shalom" in Hebrew letters.
    hebrew_word = "\u05e9\u05dc\u05d5\u05dd"
    prd_text = f"- {hebrew_word}\n"
    expected = ExpectedAnswer.model_validate(
        {
            "level": "extraction",
            "kind": "add_non_requirement",
            "group": "hebrew",
            "requirements": [{"text": "Greet", "quote": hebrew_word, "category": "ui"}],
        }
    )
    eval_case = EvalCase(case_id="greeting", prd_text=prd_text, expected=expected)

    case_folder = write_case(eval_case, tmp_path)

    assert load_case(case_folder) == eval_case
    assert hebrew_word in (case_folder / "expected.yaml").read_text(encoding="utf-8")


def test_an_existing_case_is_never_overwritten(tmp_path):
    case_folder = write_case_files(tmp_path, DRIFT_YAML)
    eval_case = load_case(case_folder)
    (case_folder / "expected.yaml").write_text("checked by a person", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_case(eval_case, tmp_path)

    assert (case_folder / "expected.yaml").read_text(encoding="utf-8") == "checked by a person"
