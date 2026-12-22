"""Generate eval cases: apply named mutations to the correct base pairs (PRD F-16, ADR-0003).

Run from the repo root:
    uv run python -m evals.generator --seed 1
    uv run python -m evals.generator --base library-loans --mutation drop_function --seed 2

No model is called. The same base, mutation and seed always give the same case. An existing case
is never overwritten: delete its folder to generate it again. Every case that was not made is
printed with the reason: "skipped" when the base is not made for that mutation, "NOT written" when
something is wrong. The exit code is 1 after a "NOT written" and when no case was written at all.
"""

import argparse
import random
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from evals.base_pair import BasePair, load_base_pair, make_diff
from evals.case_format import CaseKind, EvalCase, write_case
from evals.mutations import MUTATIONS, MutationNotApplicable, MutationNotOffered

EVALS_FOLDER = Path(__file__).resolve().parent
BASES_FOLDER = EVALS_FOLDER / "bases"
CASES_FOLDER = EVALS_FOLDER / "cases"


@dataclass
class GenerationReport:
    """What one run of the generator made and what it could not make."""

    written_folders: list[Path] = field(default_factory=list)
    # "case id: reason", one line per case. Skipped: the base has no place for the mutation.
    skipped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def make_case_id(base_name: str, kind: CaseKind, seed: int) -> str:
    """Return the id of a generated case, such as "shop-drop_function-1"."""
    return f"{base_name}-{kind}-{seed}"


def generate_case(pair: BasePair, kind: CaseKind, seed: int) -> EvalCase:
    """Apply one mutation to the pair; raise MutationNotApplicable when it does not fit."""
    case_id = make_case_id(pair.name, kind, seed)
    # Seeded with the id: a case does not depend on which other cases the same run makes.
    mutated = MUTATIONS[kind](pair, random.Random(case_id))
    diff = None
    if mutated.after_files is not None:
        diff = make_diff(pair.before_files, mutated.after_files)
        if not diff:
            raise MutationNotApplicable("no change is left in the PR")
    return EvalCase(
        case_id=case_id, prd_text=mutated.prd_text, diff=diff, expected=mutated.expected
    )


def generate_cases(
    pairs: Iterable[BasePair], kinds: Iterable[CaseKind], seed: int, cases_folder: Path
) -> GenerationReport:
    """Write one case per base pair and mutation; report the ones that could not be made."""
    kinds = list(kinds)
    report = GenerationReport()
    for pair in pairs:
        for kind in kinds:
            try:
                eval_case = generate_case(pair, kind, seed)
                report.written_folders.append(write_case(eval_case, cases_folder))
            except FileExistsError:
                case_id = make_case_id(pair.name, kind, seed)
                report.problems.append(f"{case_id}: already exists, not overwritten")
            except MutationNotOffered as reason:
                report.skipped.append(f"{make_case_id(pair.name, kind, seed)}: {reason}")
            # Another MutationNotApplicable, or a case the format refuses (a quote that is not in
            # the PRD).
            except ValueError as error:
                report.problems.append(f"{make_case_id(pair.name, kind, seed)}: {error}")
    return report


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Generate eval cases from correct base pairs.")
    parser.add_argument("--bases", type=Path, default=BASES_FOLDER, help="folder of base pairs")
    parser.add_argument("--base", help="only this base pair (its folder name)")
    parser.add_argument(
        "--mutation",
        action="append",
        choices=list(MUTATIONS),
        help="only this mutation; may be repeated (default: all)",
    )
    parser.add_argument("--seed", type=int, default=1, help="another seed picks other places")
    parser.add_argument("--out", type=Path, default=CASES_FOLDER, help="folder for the cases")
    return parser.parse_args()


def main() -> None:
    """Generate the cases and print what was written and what was refused."""
    arguments = parse_arguments()
    if arguments.seed < 0:
        sys.exit("--seed must be 0 or more")
    if not arguments.bases.is_dir():
        sys.exit(f"Folder not found: {arguments.bases}")
    base_folders = sorted(path for path in arguments.bases.iterdir() if path.is_dir())
    if arguments.base is not None:
        base_folders = [path for path in base_folders if path.name == arguments.base]
    if not base_folders:
        sys.exit(f"No base pair found in {arguments.bases}")
    try:
        pairs = [load_base_pair(base_folder) for base_folder in base_folders]
    except ValueError as error:
        sys.exit(str(error))

    report = generate_cases(pairs, arguments.mutation or MUTATIONS, arguments.seed, arguments.out)
    for case_folder in report.written_folders:
        print(f"written: {case_folder}")
    for skipped_case in report.skipped:
        print(f"skipped: {skipped_case}")
    for problem in report.problems:
        print(f"NOT written: {problem}")
    if report.problems or not report.written_folders:
        sys.exit(1)


if __name__ == "__main__":
    main()
