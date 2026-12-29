"""The saved examples of the demo page: what a file in demo/examples/ holds and how it is read.

The files are written by demo/build_examples.py from real runs and are never edited by hand. The
page shows a saved answer on the first screen and when the live check is off.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

EXAMPLES_FOLDER = Path(__file__).parent / "examples"

# Every status but NOT_IN_THIS_PR, which only a person sets.
ShownStatus = Literal["DONE", "MISSING", "CONTRADICTED", "NEEDS_DECISION", "NOT_VERIFIED"]


class SavedModel(BaseModel):
    """A part of an example file; an unknown field is refused, so a typo cannot hide."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class SavedRequirement(SavedModel):
    """A requirement of the PRD and the status a right answer gives it."""

    req_id: str
    text: str
    expected_status: ShownStatus


class AnswerStatus(SavedModel):
    """The status a model gave to one requirement."""

    req_id: str
    status: ShownStatus
    reason: str
    diff_quote: str | None


class ModelAnswer(SavedModel):
    """The whole answer of one model, saved or live, with what the call cost."""

    model: str
    # UTC, ISO 8601.
    answered_at: str
    prompt_version: str
    # SHA-256 of the prompt: proves that the answer belongs to this diff and these requirements.
    prompt_hash: str
    statuses: tuple[AnswerStatus, ...]
    undocumented_behaviour: tuple[str, ...]
    # None for a provider that sends no bill.
    cost_usd: float | None
    duration_ms: int


class SavedExample(SavedModel):
    """One pull request of the demo shop with a real answer to it."""

    name: str
    title: str
    explanation: str
    diff: str
    requirements: tuple[SavedRequirement, ...]
    undocumented_behaviour: tuple[str, ...]
    answer: ModelAnswer

    @model_validator(mode="after")
    def check_one_status_per_requirement(self) -> Self:
        """Refuse a file whose answer does not fit its requirements."""
        requirement_ids = [requirement.req_id for requirement in self.requirements]
        if [status.req_id for status in self.answer.statuses] != requirement_ids:
            raise ValueError(f"{self.name}: the answer needs one status for every requirement")
        return self


def get_example_path(name: str) -> Path:
    """Return the file of the example."""
    return EXAMPLES_FOLDER / f"{name}.json"


def load_example(name: str) -> SavedExample:
    """Read one example; raise ValueError or OSError when its file is broken or missing."""
    return SavedExample.model_validate_json(get_example_path(name).read_text(encoding="utf-8"))
