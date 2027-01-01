"""Decisions of the project that a measurement made, each with its own cases and conditions.

The numbers are copied by hand from committed documents, because a decision record and a
method are texts and not data. A test finds every number in its source, so they cannot drift apart.
"""

from pydantic import BaseModel, ConfigDict

CODE_SEARCH_SOURCE = "docs/adr/0025-code-search-for-requirements.md"
SEARCH_METHOD_SOURCE = "experiments/retrieval_gate_method.md"


class MeasuredOption(BaseModel):
    """One option that was tried and its number of right answers."""

    model_config = ConfigDict(frozen=True)

    name: str
    detail: str
    right: int


class MeasuredDecision(BaseModel):
    """One decision; its options may be compared only with each other."""

    model_config = ConfigDict(frozen=True)

    title: str
    conditions: str
    total: int
    options: tuple[MeasuredOption, ...]
    conclusion: str
    # The files in this repository that hold the numbers.
    sources: tuple[str, ...]


MEASURED_DECISIONS = (
    MeasuredDecision(
        title="Keyword search: tried, not added",
        conditions=(
            "20 requirements in Hebrew, our own code in English, the model bge-m3. How often is the "
            "right code among the first 5 pieces?"
        ),
        total=20,
        options=(
            MeasuredOption(name="By meaning", detail="embeddings", right=16),
            MeasuredOption(name="Meaning + keywords", detail="hybrid with BM25", right=6),
            MeasuredOption(name="A better query", detail="meaning only", right=19),
        ),
        conclusion=(
            "The code has no Hebrew words, so keyword search added noise. What helped: an English "
            "query with likely code words, and the file name above every piece. For English "
            "requirements all three are close: 18, 19 and 19. We chose the search on these same "
            "requirements, so the real gain may be smaller."
        ),
        sources=(CODE_SEARCH_SOURCE, SEARCH_METHOD_SOURCE),
    ),
    MeasuredDecision(
        title="The model gets 20 pieces of code, not 5",
        conditions=(
            "12 requirements whose code stands in several places, in another project; its cases "
            "were fixed before the first run. How often does the model get every part?"
        ),
        total=12,
        options=(
            MeasuredOption(name="Qwen3, 5 pieces", detail="the free mode", right=4),
            MeasuredOption(name="Qwen3, 20 pieces", detail="the free mode", right=9),
            MeasuredOption(name="voyage-4, 5 pieces", detail="the paid mode", right=5),
            MeasuredOption(name="voyage-4, 20 pieces", detail="the paid mode", right=10),
        ),
        conclusion=(
            "More code could confuse the model, so we measured that too, on our own code: no false "
            "alarm in 40 checks. Still a weak spot: some parts are not found."
        ),
        sources=(CODE_SEARCH_SOURCE,),
    ),
    MeasuredDecision(
        title="Reranker: tried, not needed",
        conditions=(
            "A reranker is a second model that sorts the found pieces again. The same 20 requirements "
            "in Hebrew, each with its code in one place; Qwen3 with the better query. How often is the "
            "right code among the first 5?"
        ),
        total=20,
        options=(
            MeasuredOption(name="No reranker", detail="Qwen3 only", right=20),
            MeasuredOption(name="bge-reranker-base", detail="+0.6 s per requirement", right=19),
            MeasuredOption(name="bge-reranker-v2-m3", detail="+25.7 s, on our CPU", right=18),
            MeasuredOption(name="Voyage rerank-3", detail="+2.3 s per requirement", right=20),
        ),
        conclusion=(
            "The search alone found all 20, so there was nothing to gain here. With code in several "
            "places rerank-3 helped a little: every part was among the first 5 for 5 of 8 requirements, "
            "not 4. The model gets 20 pieces, so we left it out. A weaker search gained more: bge-m3 "
            "with keywords went from 18 to 20 with rerank-3. One or two requirements can be luck, and "
            "we chose the search on these same requirements, so 20 of 20 may be too good."
        ),
        sources=(SEARCH_METHOD_SOURCE,),
    ),
)
