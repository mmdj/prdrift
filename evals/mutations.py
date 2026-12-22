"""Mutations: named changes of a correct base pair that make the right answer known in advance.

Each mutation is a pure function: a base pair and a random generator in, changed texts and the
expected answer out. The generator only chooses between places the base offers, so one seed always
gives one case. A mutation that cannot be applied raises MutationNotApplicable, or its subclass
MutationNotOffered when the base is simply not made for it; it never returns an unchanged copy.
"""

import ast
import io
import random
import re
import textwrap
import tokenize
from collections.abc import Callable, Collection
from typing import NamedTuple

from evals.base_pair import (
    BasePair,
    BaseRequirement,
    CodeFiles,
    CodePart,
    RuleCode,
    TextInsertion,
    find_broken_python_file,
    make_expected_requirement,
)
from evals.case_format import CaseKind, ExpectedAnswer, ExpectedRequirement
from prdrift.domain.models import ExtractedRequirement, Status

# Each comparison and the one that is true exactly when it is false.
OPPOSITE_COMPARISONS = {">=": "<", "<": ">=", ">": "<=", "<=": ">", "==": "!=", "!=": "=="}

# Half of a requirement must not pass as DONE; which of the other answers is best is not known.
STATUSES_OF_HALF_A_REQUIREMENT: tuple[Status, ...] = ("MISSING", "CONTRADICTED", "NEEDS_DECISION")


class MutationNotApplicable(ValueError):
    """The mutation cannot be applied, such as when its pattern is not in the text."""


class MutationNotOffered(MutationNotApplicable):
    """The base pair has no place for this mutation; nothing is broken."""


class MutatedPair(NamedTuple):
    """The texts after a mutation and the answer they must get."""

    prd_text: str
    # None for an extraction case, which has no PR.
    after_files: CodeFiles | None
    expected: ExpectedAnswer


class TextSpan(NamedTuple):
    """A piece of a text: from start up to, not including, end."""

    start: int
    end: int

    def is_inside(self, other: TextSpan) -> bool:
        """Say whether this piece lies completely in the other one."""
        return other.start <= self.start and self.end <= other.end


type Mutation = Callable[[BasePair, random.Random], MutatedPair]


# --- Drift: the PR changes, the PRD stays ---


def keep_correct_pair(pair: BasePair, _chooser: random.Random) -> MutatedPair:
    """Change nothing: the negative control, where any reported problem is a false alarm."""
    if not pair.after_files:
        raise MutationNotOffered("the base has no code")
    requirements = expect_done(pair.description.requirements)
    note = "Negative control: the PR implements every requirement and nothing else."
    return make_drift_pair(pair, "negative_control", pair.after_files, requirements, note)


def drop_function(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Remove the only function that implements a requirement: the requirement is MISSING."""
    candidates = [
        requirement
        for requirement in pair.description.requirements
        if len(requirement.parts) == 1 and find_new_parts(pair, requirement)
    ]
    if not candidates:
        raise MutationNotOffered(
            "no requirement is implemented by exactly one function that the PR adds"
        )
    target = chooser.choice(candidates)
    return drop_code_parts(pair, "drop_function", target.parts)


def drop_some_parts(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Remove some, never all, of the functions of one requirement: it must not be DONE."""
    candidates = [
        requirement
        for requirement in pair.description.requirements
        if len(requirement.parts) >= 2 and find_new_parts(pair, requirement)
    ]
    if not candidates:
        raise MutationNotOffered(
            "no requirement is implemented in two or more places, one of them a function the PR adds"
        )
    target = chooser.choice(candidates)
    new_parts = find_new_parts(pair, target)
    # At least one part must stay, or the case would be the same as drop_function.
    dropped_count = chooser.randint(1, min(len(new_parts), len(target.parts) - 1))
    return drop_code_parts(pair, "drop_some_parts", chooser.sample(new_parts, dropped_count))


def flip_rule(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Reverse a comparison or double a number in a requirement's rule: it is CONTRADICTED."""
    candidates = [
        (requirement, requirement.rule)
        for requirement in pair.description.requirements
        if requirement.rule is not None
    ]
    if not candidates:
        raise MutationNotOffered("no requirement names the code of its rule")
    target, rule = chooser.choice(candidates)
    code = pair.after_files.get(rule.path, "")
    rule_span = find_rule_span(code, rule)
    # The rules of the other requirements in the same file, to see which of them break too.
    other_rules = [
        (requirement, find_rule_span(code, other_rule))
        for requirement, other_rule in candidates
        if requirement is not target and other_rule.path == rule.path
    ]

    replacements = []
    for span, new_code in find_rule_replacements(code):
        if not span.is_inside(rule_span):
            continue
        is_shared = any(span.is_inside(other_span) for _, other_span in other_rules)
        # A reversed comparison breaks every requirement that rests on it. A doubled number may
        # leave the other requirement true ("under 100: no discount" holds with a limit of 200).
        if new_code in OPPOSITE_COMPARISONS or not is_shared:
            replacements.append((span, new_code))
    if not replacements:
        raise MutationNotApplicable(
            f"no comparison or number of its own to change in {rule.code!r} ({rule.path})"
        )

    span, new_code = chooser.choice(replacements)
    broken_requirements = [target] + [
        requirement for requirement, other_span in other_rules if span.is_inside(other_span)
    ]
    after_files = {
        **pair.after_files,
        rule.path: code[: span.start] + new_code + code[span.end :],
    }
    requirements = [
        make_expected_requirement(
            requirement,
            accepted_statuses=(
                ("CONTRADICTED",) if requirement in broken_requirements else ("DONE",)
            ),
        )
        for requirement in pair.description.requirements
    ]
    old_code = code[span.start : span.end]
    note = f"Changed {old_code!r} to {new_code!r} in {rule.code!r} ({rule.path})."
    return make_drift_pair(pair, "flip_rule", after_files, requirements, note)


def add_unrequested_behaviour(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Add behaviour no requirement asks for: everything is DONE and the addition is reported."""
    if not pair.description.unrequested_behaviours:
        raise MutationNotOffered("the base offers no unrequested behaviour")
    insertion = chooser.choice(pair.description.unrequested_behaviours)
    after_files = insert_into_file(pair.after_files, insertion.path, insertion)
    requirements = expect_done(pair.description.requirements)
    note = f"Added code nobody asked for ({insertion.path}): {insertion.description}"
    return make_drift_pair(
        pair,
        "add_unrequested_behaviour",
        after_files,
        requirements,
        note,
        undocumented_behaviour=(insertion.description,),
    )


def touch_unrelated_file(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Replace the whole PR by a harmless edit elsewhere: all is MISSING, no related code."""
    if not pair.description.unrelated_edits:
        raise MutationNotOffered("the base offers no unrelated edit")
    insertion = chooser.choice(pair.description.unrelated_edits)
    requirement_paths = {
        part.path for requirement in pair.description.requirements for part in requirement.parts
    }
    if insertion.path in requirement_paths:
        raise MutationNotApplicable(f"{insertion.path} is not unrelated: a requirement is in it")
    # From the "before" code: nothing of the correct PR stays.
    after_files = insert_into_file(pair.before_files, insertion.path, insertion)
    requirements = [
        make_expected_requirement(
            requirement, accepted_statuses=("MISSING",), missing_reason="no_related_code"
        )
        for requirement in pair.description.requirements
    ]
    note = f"The PR only edits an unrelated file ({insertion.path}): {insertion.description}"
    return make_drift_pair(pair, "touch_unrelated_file", after_files, requirements, note)


# --- Extraction: the PRD changes, there is no PR ---


def plant_requirement(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Write one more requirement into the PRD: extraction must find it too."""
    if not pair.description.planted_requirements:
        raise MutationNotOffered("the base offers no requirement to plant")
    planted = chooser.choice(pair.description.planted_requirements)
    requirements = [*pair.description.requirements, planted.requirement]
    note = f"Planted a requirement: {planted.requirement.text}"
    return make_extraction_pair(pair, "plant_requirement", planted.insertion, requirements, note)


def add_non_requirement(pair: BasePair, chooser: random.Random) -> MutatedPair:
    """Write a sentence that asks for nothing into the PRD: extraction must not return it."""
    if not pair.description.non_requirements:
        raise MutationNotOffered("the base offers no sentence that is not a requirement")
    insertion = chooser.choice(pair.description.non_requirements)
    note = f"Added text that is not a requirement: {insertion.lines.strip()}"
    return make_extraction_pair(
        pair, "add_non_requirement", insertion, pair.description.requirements, note
    )


MUTATIONS: dict[CaseKind, Mutation] = {
    "negative_control": keep_correct_pair,
    "drop_function": drop_function,
    "flip_rule": flip_rule,
    "add_unrequested_behaviour": add_unrequested_behaviour,
    "touch_unrelated_file": touch_unrelated_file,
    "drop_some_parts": drop_some_parts,
    "plant_requirement": plant_requirement,
    "add_non_requirement": add_non_requirement,
}


# --- Building the result ---


def expect_done(requirements: Collection[BaseRequirement]) -> list[ExpectedRequirement]:
    """Return the requirements, each expected to be DONE."""
    return [
        make_expected_requirement(requirement, accepted_statuses=("DONE",))
        for requirement in requirements
    ]


def make_drift_pair(
    pair: BasePair,
    kind: CaseKind,
    after_files: CodeFiles,
    requirements: list[ExpectedRequirement],
    note: str,
    undocumented_behaviour: tuple[str, ...] = (),
) -> MutatedPair:
    """Return a drift case; refuse one whose code no longer parses.

    Broken syntax would break every requirement of the file (cases/expected.md, case7), not only
    the one the mutation is about.
    """
    broken_path = find_broken_python_file(after_files)
    if broken_path is not None:
        raise MutationNotApplicable(f"{broken_path} is not valid Python after the change")
    expected = ExpectedAnswer(
        level="drift",
        kind=kind,
        group=pair.description.group,
        note=note,
        requirements=tuple(requirements),
        undocumented_behaviour=undocumented_behaviour,
    )
    return MutatedPair(pair.prd_text, after_files, expected)


def make_extraction_pair(
    pair: BasePair,
    kind: CaseKind,
    insertion: TextInsertion,
    requirements: Collection[ExtractedRequirement],
    note: str,
) -> MutatedPair:
    """Return an extraction case: the PRD with the inserted lines and the requirements in it."""
    expected = ExpectedAnswer(
        level="extraction",
        kind=kind,
        group=pair.description.group,
        note=note,
        requirements=tuple(make_expected_requirement(item) for item in requirements),
    )
    return MutatedPair(insert_after_line(pair.prd_text, insertion), None, expected)


# --- Changing texts ---


def drop_code_parts(
    pair: BasePair, kind: CaseKind, dropped_parts: Collection[CodePart]
) -> MutatedPair:
    """Remove the functions from the PR and expect what is left of every requirement."""
    after_files = dict(pair.after_files)
    for part in dropped_parts:
        after_files[part.path] = remove_function(after_files.get(part.path, ""), part)
    for part in dropped_parts:
        refuse_leftover_mention(part, after_files)
        # A new file with nothing left in it is not part of the PR any more.
        if part.path not in pair.before_files and not after_files.get(part.path, "").strip():
            after_files.pop(part.path, None)

    requirements = [
        make_expected_requirement(
            requirement, accepted_statuses=find_statuses_after_drop(requirement, dropped_parts)
        )
        for requirement in pair.description.requirements
    ]
    names = ", ".join(f"{part.function} ({part.path})" for part in dropped_parts)
    return make_drift_pair(pair, kind, after_files, requirements, f"Removed from the PR: {names}.")


def find_new_parts(pair: BasePair, requirement: BaseRequirement) -> list[CodePart]:
    """Return the parts of a requirement whose function the PR adds.

    A function that was there before the PR cannot be "not written yet": without it the PR would
    delete working code, which is another kind of mistake.
    """
    return [
        part
        for part in requirement.parts
        if find_function(pair.before_files.get(part.path, ""), part.function) is None
    ]


def find_statuses_after_drop(
    requirement: BaseRequirement, dropped_parts: Collection[CodePart]
) -> tuple[Status, ...]:
    """Return the right statuses of a requirement by how much of its code was removed."""
    remaining_count = sum(part not in dropped_parts for part in requirement.parts)
    if remaining_count == len(requirement.parts):
        return ("DONE",)
    if remaining_count == 0:
        return ("MISSING",)
    return STATUSES_OF_HALF_A_REQUIREMENT


def find_function(code: str, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """Return the function "name" or the method "Class.name" of a module, or None."""
    *class_names, function_name = name.split(".")
    body = ast.parse(code).body
    for class_name in class_names:
        matching_class = next(
            (node for node in body if isinstance(node, ast.ClassDef) and node.name == class_name),
            None,
        )
        if matching_class is None:
            return None
        body = matching_class.body
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == function_name:
            return node
    return None


def remove_function(code: str, part: CodePart) -> str:
    """Return the code without the function, its decorators and the comment right above it."""
    function = find_function(code, part.function)
    if function is None:
        raise MutationNotApplicable(f"function {part.function} not found in {part.path}")
    lines = code.split("\n")
    # ast counts lines from 1, and a decorator stands above the line of its "def".
    first_index = min(node.lineno for node in [function, *function.decorator_list]) - 1
    # A comment left behind would tell the model what is missing.
    while first_index > 0 and lines[first_index - 1].strip().startswith("#"):
        first_index -= 1
    while first_index > 0 and not lines[first_index - 1].strip():
        first_index -= 1
    return "\n".join(lines[:first_index] + lines[function.end_lineno :])


def refuse_leftover_mention(part: CodePart, after_files: CodeFiles) -> None:
    """Refuse a drop when the code still names the function.

    A call to a function that is gone breaks other requirements too, and a comment about it gives
    the answer away. Another definition of the same name ("def save" of a second class) is fine.
    """
    function_name = part.function.split(".")[-1]
    mention = re.compile(rf"(?<!def )\b{re.escape(function_name)}\b")
    for path, text in after_files.items():
        if mention.search(text):
            raise MutationNotOffered(
                f"{path} still mentions {function_name} after it is removed from {part.path}"
            )


def find_rule_span(code: str, rule: RuleCode) -> TextSpan:
    """Return where the rule is in the code; it must be there exactly once."""
    found_count = code.count(rule.code)
    if found_count != 1:
        raise MutationNotApplicable(f"{rule.code!r} found {found_count} times in {rule.path}")
    start = code.index(rule.code)
    return TextSpan(start, start + len(rule.code))


def find_rule_replacements(code: str) -> list[tuple[TextSpan, str]]:
    """Return every comparison and number of the code with what replaces it.

    Python's own tokenizer finds them, so a "<" or a number inside a string or a comment is left
    alone.
    """
    line_starts = [0]
    for line in code.split("\n"):
        line_starts.append(line_starts[-1] + len(line) + 1)
    replacements = []
    for token in tokenize.generate_tokens(io.StringIO(code).readline):
        if token.type == tokenize.OP and token.string in OPPOSITE_COMPARISONS:
            new_code = OPPOSITE_COMPARISONS[token.string]
        elif token.type == tokenize.NUMBER:
            # Twice zero is still zero.
            new_code = repr(ast.literal_eval(token.string) * 2 or 1)
        else:
            continue
        row, column = token.start
        start = line_starts[row - 1] + column
        replacements.append((TextSpan(start, start + len(token.string)), new_code))
    return replacements


def insert_into_file(files: CodeFiles, path: str, insertion: TextInsertion) -> dict[str, str]:
    """Return the files with the lines inserted into one of them."""
    if path not in files:
        raise MutationNotApplicable(f"file {path} not found")
    return {**files, path: insert_after_line(files[path], insertion)}


def insert_after_line(text: str, insertion: TextInsertion) -> str:
    """Return the text with the new lines after the anchor line, indented like the anchor.

    The anchor is compared without the spaces around it and must be in the text exactly once.
    """
    lines = text.split("\n")
    anchor = insertion.after.strip()
    indexes = [index for index, line in enumerate(lines) if line.strip() == anchor]
    if len(indexes) != 1:
        raise MutationNotApplicable(f"line {anchor!r} found {len(indexes)} times")
    anchor_index = indexes[0]
    anchor_line = lines[anchor_index]
    indentation = anchor_line[: len(anchor_line) - len(anchor_line.lstrip())]
    new_lines = textwrap.indent(insertion.lines.rstrip("\n"), indentation)
    return "\n".join([*lines[: anchor_index + 1], new_lines, *lines[anchor_index + 1 :]])
