"""The ready PRDs of the demo shop and the requirements a model has extracted from them.

demo/prds/{name}.md is the text a visitor sees. {name}.json is one real answer to it, written by
demo/build_prds.py and never edited by hand, so the page opens with the requirements already there.
"""

from pathlib import Path

from demo.saved_examples import SavedModel

PRDS_FOLDER = Path(__file__).parent / "prds"


class ExtractedText(SavedModel):
    """One requirement in plain English and the words of the PRD it comes from."""

    text: str
    quote: str
    # Why the model calls it vague or impossible to test; None for a clear one.
    ambiguity_reason: str | None


class Extraction(SavedModel):
    """What a model extracted from one PRD, and what the call cost."""

    model: str
    # UTC, ISO 8601.
    answered_at: str
    # SHA-256 of the prompt: proves that the answer belongs to this PRD.
    prompt_hash: str
    requirements: tuple[ExtractedText, ...]
    # How many more the model returned with a quote that is not in the PRD; they are not shown.
    ungrounded_count: int
    cost_usd: float | None
    duration_ms: int


def read_prd(name: str) -> str:
    """Return the text of the ready PRD."""
    return (PRDS_FOLDER / f"{name}.md").read_text(encoding="utf-8").strip()


def load_extraction(name: str) -> Extraction:
    """Read the saved answer to the ready PRD."""
    text = (PRDS_FOLDER / f"{name}.json").read_text(encoding="utf-8")
    return Extraction.model_validate_json(text)
