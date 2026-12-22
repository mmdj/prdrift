"""A correct base pair: a PRD and a PR that implements all of it, the start of every generated case.

    evals/bases/{name}/
        prd.md      the source PRD
        base.yaml   BaseDescription: which code implements which requirement, and what a mutation
                    may insert
        before/     the code before the PR
        after/      the code after the PR, every requirement implemented

A base without before/ and after/ is a PRD only: it serves the extraction mutations.

The PR is kept as two versions of the code, not as a diff: a mutation changes the "after" code and
the diff is made again, so it always fits the "before" code.
"""

import ast
import difflib
from collections.abc import Mapping
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from evals.case_format import (
    PRD_FILE_NAME,
    ExpectedRequirement,
    Group,
    NonBlankText,
    StrictModel,
    read_yaml_model,
)
from prdrift.domain.grounding import is_quote_in_source
from prdrift.domain.models import ExtractedRequirement

DESCRIPTION_FILE_NAME = "base.yaml"

# Path with forward slashes → text of the file.
type CodeFiles = Mapping[str, str]


class CodePart(StrictModel):
    """A function that implements a requirement, or one part of it."""

    path: str
    # "export_receipt" or, for a method, "Cart.total".
    function: str


class RuleCode(StrictModel):
    """The exact code that holds the rule of a requirement, such as "total >= 100"."""

    path: str
    # Must be in the file exactly once.
    code: NonBlankText


class BaseRequirement(ExtractedRequirement):
    """A requirement of the base PRD and the code that implements it."""

    # Every place that implements it. Without any one of them the requirement is not DONE.
    # Empty only in a base that is a PRD without code.
    parts: tuple[CodePart, ...] = ()
    # None when the requirement has no comparison or number to break. Requirements that rest on the
    # same code must all name it: flip_rule expects CONTRADICTED only where the rule is named.
    rule: RuleCode | None = None

    @model_validator(mode="after")
    def check_parts(self) -> Self:
        """Refuse a part listed twice: dropping "one of two" would drop all the code."""
        if len(set(self.parts)) != len(self.parts):
            raise ValueError(f"the same part is listed twice: {self.text!r}")
        return self


class TextInsertion(StrictModel):
    """Lines to insert after a line that is in the text exactly once."""

    after: NonBlankText
    lines: NonBlankText


class CodeInsertion(TextInsertion):
    """Code to insert into one file, indented relative to the line it follows."""

    path: str
    # What the code does, in plain words.
    description: NonBlankText


class PlantedRequirement(StrictModel):
    """A new requirement and the PRD lines that state it."""

    insertion: TextInsertion
    requirement: ExtractedRequirement

    @model_validator(mode="after")
    def check_quote(self) -> Self:
        """Refuse a quote from another place of the PRD: then nothing new would be planted."""
        if not is_quote_in_source(self.requirement.quote, self.insertion.lines):
            raise ValueError(
                f"the planted quote is not in the inserted lines: {self.requirement.quote!r}"
            )
        return self


class BaseDescription(StrictModel):
    """The content of base.yaml. An empty list means the base does not offer that mutation."""

    group: Group
    requirements: tuple[BaseRequirement, ...] = Field(min_length=1)
    # Behaviour no requirement asks for; must not break any requirement.
    unrequested_behaviours: tuple[CodeInsertion, ...] = ()
    # Harmless edits of "before" files that no requirement is about; must add no behaviour.
    unrelated_edits: tuple[CodeInsertion, ...] = ()
    planted_requirements: tuple[PlantedRequirement, ...] = ()
    # Sentences that look like PRD text but ask for nothing.
    non_requirements: tuple[TextInsertion, ...] = ()


class BasePair(StrictModel):
    """One base pair in memory."""

    name: str
    prd_text: str
    before_files: dict[str, str]
    after_files: dict[str, str]
    description: BaseDescription

    @model_validator(mode="after")
    def check_files(self) -> Self:
        """Refuse a requirement without code, a deleted file and code that cannot be compared."""
        for requirement in self.description.requirements:
            if bool(requirement.parts) != bool(self.after_files):
                problem = (
                    "names no parts" if self.after_files else "names parts, but after/ is empty"
                )
                raise ValueError(f"a requirement {problem}: {requirement.text!r}")
        deleted_paths = sorted(self.before_files.keys() - self.after_files.keys())
        if deleted_paths:
            raise ValueError(f"a base PR cannot delete files: {', '.join(deleted_paths)}")
        for version, files in (("before", self.before_files), ("after", self.after_files)):
            for path, text in files.items():
                if text and not text.endswith("\n"):
                    raise ValueError(f"{version}/{path} must end with a line end")
            broken_path = find_broken_python_file(files)
            if broken_path is not None:
                raise ValueError(f"{version}/{broken_path} is not valid Python")
        return self


def find_broken_python_file(files: CodeFiles) -> str | None:
    """Return the first .py file that does not parse, or None."""
    for path, text in files.items():
        if path.endswith(".py"):
            try:
                ast.parse(text)
            except SyntaxError:
                return path
    return None


def read_code_files(folder: Path) -> dict[str, str]:
    """Return the text of every file under the folder by its path, in path order."""
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        # Running the example code by hand leaves compiled files behind.
        if path.is_file() and "__pycache__" not in path.parts
    }


def load_base_pair(base_folder: Path) -> BasePair:
    """Read and check one base pair; raise ValueError that names it."""
    try:
        return BasePair(
            name=base_folder.name,
            prd_text=(base_folder / PRD_FILE_NAME).read_text(encoding="utf-8-sig"),
            before_files=read_code_files(base_folder / "before"),
            after_files=read_code_files(base_folder / "after"),
            description=read_yaml_model(base_folder / DESCRIPTION_FILE_NAME, BaseDescription),
        )
    except (ValueError, FileNotFoundError) as error:
        raise ValueError(f"base pair {base_folder.name}: {error}") from error


def make_expected_requirement(
    requirement: ExtractedRequirement, **expectation: object
) -> ExpectedRequirement:
    """Return the requirement without its code places, with the given expectation fields."""
    shared_fields = requirement.model_dump(include=set(ExtractedRequirement.model_fields))
    return ExpectedRequirement.model_validate(shared_fields | expectation)


def make_diff(before_files: CodeFiles, after_files: CodeFiles) -> str:
    """Return the git-style diff between two versions of the code; "" when they are equal.

    Every "before" file must still exist, and every text must end with a line end (BasePair checks
    both), so deleted files and "No newline at end of file" need no code here.
    """
    diff_lines: list[str] = []
    for path in sorted(after_files):
        before_text = before_files.get(path)
        if before_text == after_files[path]:
            continue
        diff_lines.append(f"diff --git a/{path} b/{path}")
        if before_text is None:
            diff_lines.append("new file mode 100644")
        diff_lines += difflib.unified_diff(
            split_file_lines(before_text or ""),
            split_file_lines(after_files[path]),
            fromfile="/dev/null" if before_text is None else f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        )
    return "".join(f"{line}\n" for line in diff_lines)


def split_file_lines(text: str) -> list[str]:
    """Return the lines of a file without line ends; only "\\n" ends a line, as for git."""
    return text.removesuffix("\n").split("\n") if text else []
