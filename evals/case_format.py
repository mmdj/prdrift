"""The eval case on disk: one folder with a PRD, a diff and the answer we expect.

    evals/cases/{case_id}/
        prd.md          the source PRD
        change.diff     the PR as a unified diff; only in a drift case
        head/           the changed files as they are after the PR; only in a case whose code is
                        searched: one with labelled code parts or a diff over the size cap
        expected.yaml   ExpectedAnswer: labels, requirements and their accepted statuses

The loader refuses a case whose expectation cannot be right, so a wrong label fails here and not
as a strange number in an eval report.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from prdrift.application.search_queries import QueryRewrite
from prdrift.config import RepositoryConfigError, RepositoryGlob, refuse_duplicate_keys
from prdrift.domain.diff import FilteredFiles, filter_changed_files, parse_unified_diff
from prdrift.domain.grounding import is_quote_in_source
from prdrift.domain.models import ExtractedRequirement, Status
from prdrift.domain.requirements import make_quote_key
from prdrift.domain.unread_files import find_unread_files

PRD_FILE_NAME = "prd.md"
DIFF_FILE_NAME = "change.diff"
EXPECTED_FILE_NAME = "expected.yaml"
HEAD_FOLDER_NAME = "head"

# extraction: are the requirements found in the PRD? drift: is each status of the PR check right?
Level = Literal["extraction", "drift"]
# How the case was made: the name of its mutation, the correct pair itself, or by hand.
CaseKind = Literal[
    "negative_control",
    "drop_function",
    "flip_rule",
    "add_unrequested_behaviour",
    "touch_unrelated_file",
    "drop_some_parts",
    "plant_requirement",
    "add_non_requirement",
    "hand_labelled",
]
# The report shows each group apart, so easy synthetic cases cannot hide a weak Hebrew result.
Group = Literal["synthetic", "real", "vague_prd", "hebrew"]
# The two cases of MISSING in ADR-0024.
MissingReason = Literal["no_related_code", "related_code_not_implemented"]

NonBlankText = Annotated[str, Field(pattern=r"\S")]


class StrictModel(BaseModel):
    """A frozen model that refuses unknown fields: a typo in a label must not pass silently."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CodePart(StrictModel):
    """One definition that implements a requirement, or a part of it.

    A long function cut into several chunks is still one part: every piece has its symbol name.
    """

    path: str
    # With its classes, as the chunker names it: "Invoice.total".
    symbol_name: str


class ExpectedRequirement(ExtractedRequirement):
    """A requirement the PRD holds and, in a drift case, the statuses that count as right."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Usually one status. Several when the case only says what the answer must not be: half of a
    # requirement is "anything but DONE". Empty in an extraction case.
    accepted_statuses: tuple[Status, ...] = ()
    # Which MISSING of ADR-0024 it is; None when the case does not say.
    missing_reason: MissingReason | None = None
    # The code the search should find, all parts together; empty when the case does not say.
    code_parts: tuple[CodePart, ...] = ()
    # The saved answer of prompts/rewrite_query for this requirement: the search uses it instead of
    # asking a model, so two runs search with the same words.
    query_rewrite: QueryRewrite | None = None

    @model_validator(mode="after")
    def check_statuses(self) -> Self:
        """Refuse a status the machine never gives and a reason without its status."""
        if "NOT_IN_THIS_PR" in self.accepted_statuses:
            raise ValueError(
                "NOT_IN_THIS_PR cannot be expected: only a person sets it (ADR-0024), use MISSING"
            )
        if len(set(self.accepted_statuses)) != len(self.accepted_statuses):
            raise ValueError("accepted_statuses repeats a status")
        if self.missing_reason is not None and self.accepted_statuses != ("MISSING",):
            raise ValueError("missing_reason needs accepted_statuses to be exactly [MISSING]")
        return self

    @model_validator(mode="after")
    def check_code_parts(self) -> Self:
        """Refuse a repeated code part and code parts without the query that searches for them."""
        if len(set(self.code_parts)) != len(self.code_parts):
            raise ValueError("code_parts repeats a part")
        if self.code_parts and self.query_rewrite is None:
            raise ValueError("code_parts needs query_rewrite: --retrieval-only calls no LLM")
        return self


class ExpectedAnswer(StrictModel):
    """The content of expected.yaml."""

    level: Level
    kind: CaseKind
    group: Group
    # What was changed and why the expectation follows from it, for the person who checks the label.
    note: str = ""
    requirements: tuple[ExpectedRequirement, ...] = Field(min_length=1)
    # Behaviour in the diff that no requirement asks for; empty means none. None in an extraction
    # case, which has no diff.
    undocumented_behaviour: tuple[NonBlankText, ...] | None = None
    # As in .prdrift.yml: changed files that match are left out of the checked diff.
    ignored_paths: tuple[RepositoryGlob, ...] = ()

    @model_validator(mode="after")
    def check_quotes_differ(self) -> Self:
        """Refuse two requirements with one quote: an answer is matched to them by its quote."""
        seen_keys: set[str] = set()
        for requirement in self.requirements:
            quote_key = make_quote_key(requirement.quote)
            if quote_key in seen_keys:
                raise ValueError(f"two requirements have the same quote: {requirement.quote!r}")
            seen_keys.add(quote_key)
        return self

    @model_validator(mode="after")
    def check_level(self) -> Self:
        """Refuse a drift case without statuses and an extraction case with them."""
        is_drift = self.level == "drift"
        for requirement in self.requirements:
            if bool(requirement.accepted_statuses) != is_drift:
                problem = "needs accepted_statuses" if is_drift else "cannot have accepted_statuses"
                raise ValueError(
                    f"a requirement of level {self.level} {problem}: {requirement.text!r}"
                )
        if (self.undocumented_behaviour is not None) != is_drift:
            problem = "needs" if is_drift else "cannot have"
            raise ValueError(f"level {self.level} {problem} undocumented_behaviour")
        if not is_drift:
            if self.ignored_paths:
                raise ValueError("level extraction cannot have ignored_paths: it has no diff")
            if any(requirement.code_parts for requirement in self.requirements):
                raise ValueError("level extraction cannot have code_parts: it has no code")
        return self


class EvalCase(StrictModel):
    """One eval case: what the product reads and what it should answer."""

    # Also the folder name. No dots or slashes, so an id never leads out of the cases folder.
    case_id: str = Field(pattern=r"^[a-z0-9]+([_-][a-z0-9]+)*$")
    prd_text: str
    # None in an extraction case.
    diff: str | None = None
    # The text of the changed files after the PR, by path; empty when the case has no head folder.
    head_files: dict[str, str] = Field(default_factory=dict)
    expected: ExpectedAnswer

    @model_validator(mode="after")
    def check_texts(self) -> Self:
        """Refuse an expected quote that is not in the PRD and a diff that does not fit the level."""
        for requirement in self.expected.requirements:
            # The same check as for a quote from the model, so both are judged by one rule.
            if not is_quote_in_source(requirement.quote, self.prd_text):
                raise ValueError(f"expected quote is not in {PRD_FILE_NAME}: {requirement.quote!r}")
        if self.expected.level == "extraction":
            if self.diff is not None:
                raise ValueError(f"an extraction case cannot have a {DIFF_FILE_NAME}")
        elif self.diff is None or not parse_unified_diff(self.diff):
            raise ValueError(
                f"a drift case needs a {DIFF_FILE_NAME} with at least one changed file"
            )
        return self

    @model_validator(mode="after")
    def check_filtered_files(self) -> Self:
        """Refuse a drift case with nothing left to check or a NOT_VERIFIED nothing can cause."""
        if self.diff is None:
            return self
        filtered_files = filter_case_files(self.diff, self.expected.ignored_paths)
        if not filtered_files.kept_files:
            raise ValueError("ignored_paths and the noise filter leave no file to check")
        expects_not_verified = any(
            requirement.accepted_statuses == ("NOT_VERIFIED",)
            for requirement in self.expected.requirements
        )
        if expects_not_verified and find_unread_files(filtered_files).is_empty:
            raise ValueError("NOT_VERIFIED is expected, but the check reads every changed file")
        return self

    @model_validator(mode="after")
    def check_code_paths(self) -> Self:
        """Refuse a code part in a file that the head folder does not hold."""
        for requirement in self.expected.requirements:
            for code_part in requirement.code_parts:
                if code_part.path not in self.head_files:
                    raise ValueError(f"code part not in {HEAD_FOLDER_NAME}/: {code_part.path}")
        return self


def filter_case_files(diff: str, ignored_paths: Sequence[str]) -> FilteredFiles:
    """Split the changed files into checked and left out, with the filter the webhook uses."""
    return filter_changed_files(parse_unified_diff(diff), ignored_paths)


def read_yaml_model[Model: BaseModel](path: Path, model_class: type[Model]) -> Model:
    """Read a YAML file into a Pydantic model; raise ValueError on bad YAML or a repeated key."""
    text = path.read_text(encoding="utf-8-sig")
    try:
        root_node = yaml.compose(text, Loader=yaml.SafeLoader)
        # PyYAML keeps only the last of two equal keys, so a label could be lost without a word.
        if root_node is not None:
            refuse_duplicate_keys(root_node, path.name)
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RepositoryConfigError) as error:
        raise ValueError(str(error)) from error
    return model_class.model_validate(data)


def read_head_files(head_folder: Path) -> dict[str, str]:
    """Return the text of every file under the head folder by its path in the repository."""
    return {
        path.relative_to(head_folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(head_folder.rglob("*"))
        if path.is_file()
    }


def load_case(case_folder: Path) -> EvalCase:
    """Read and check one case folder; raise ValueError that names the case."""
    diff_path = case_folder / DIFF_FILE_NAME
    try:
        return EvalCase(
            case_id=case_folder.name,
            prd_text=(case_folder / PRD_FILE_NAME).read_text(encoding="utf-8-sig"),
            diff=diff_path.read_text(encoding="utf-8") if diff_path.exists() else None,
            head_files=read_head_files(case_folder / HEAD_FOLDER_NAME),
            expected=read_yaml_model(case_folder / EXPECTED_FILE_NAME, ExpectedAnswer),
        )
    # A Pydantic ValidationError is a ValueError too.
    except (ValueError, FileNotFoundError) as error:
        raise ValueError(f"eval case {case_folder.name}: {error}") from error


def load_cases(cases_folder: Path) -> list[EvalCase]:
    """Read every case folder, in the order of the ids."""
    return [load_case(path) for path in sorted(cases_folder.iterdir()) if path.is_dir()]


def write_case(eval_case: EvalCase, cases_folder: Path) -> Path:
    """Write the case into a new folder and return it; never overwrite a case.

    A person may have checked and corrected the labels of an existing case. Raises FileExistsError.
    """
    case_folder = cases_folder / eval_case.case_id
    case_folder.mkdir(parents=True, exist_ok=False)
    # exclude_defaults keeps the file short: a person reads and checks it by hand.
    expected_text = yaml.safe_dump(
        eval_case.expected.model_dump(mode="json", exclude_defaults=True),
        allow_unicode=True,
        sort_keys=False,
        width=100,
    )
    files = {PRD_FILE_NAME: eval_case.prd_text, EXPECTED_FILE_NAME: expected_text}
    if eval_case.diff is not None:
        files[DIFF_FILE_NAME] = eval_case.diff
    for path, text in eval_case.head_files.items():
        files[f"{HEAD_FOLDER_NAME}/{path}"] = text
    for file_name, text in files.items():
        file_path = case_folder / file_name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        # newline="\n": a diff with Windows line ends would not apply to the code.
        file_path.write_text(text, encoding="utf-8", newline="\n")
    return case_folder
