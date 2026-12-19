"""English text and code keywords for a requirement, made once by the LLM and saved.

Two query variants of experiments/code_retrieval.py need them (retrieval gate method, levers L3
and L4): "english" searches with the requirement in English, and "keywords" adds the names a
programmer would likely use in the code. One call of prompts/rewrite_query per requirement text
gives both. Every call goes through ask_with_accounting(); every answer is saved in
experiments/results/query_rewrites.jsonl (git-ignored), keyed by model, prompt version and text,
so a rerun calls nothing. Without an LLM client (a local-only run) only saved answers are used.
The answer model and the LLM call are the product's (prdrift.application.search_queries), so the
experiment and the product ask the same prompt the same way; only this file cache is the
experiment's own.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from experiments.embedding_models import describe_error
from experiments.json_lines import append_json_line, read_json_lines
from prdrift.application.accounting import Ledger, new_run_id
from prdrift.application.llm_client import LLMClient, LLMProviderError
from prdrift.application.search_queries import (
    REWRITE_PROMPT_VERSION,
    QueryRewrite,
    ask_for_query_rewrite,
)
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

REWRITES_PATH = Path("experiments/results/query_rewrites.jsonl")


@dataclass
class RewriteResults:
    """Rewrites by requirement text, and the texts that got none with the reason."""

    rewrites: dict[str, QueryRewrite] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)


def make_rewrite_key(model_name: str, prompt_version: str, text: str) -> str:
    """Return the key of one saved rewrite: everything that decides the answer."""
    content = f"{model_name}\n{prompt_version}\n{text}"
    return compute_sha256(content.encode("utf-8"))


def read_saved_rewrites(path: Path) -> dict[str, QueryRewrite]:
    """Return the saved rewrites by key; no file means none yet."""
    return {
        stored["key"]: QueryRewrite.model_validate(stored["rewrite"])
        for stored in read_json_lines(path)
    }


def save_rewrite(path: Path, key: str, rewrite: QueryRewrite) -> None:
    """Append one rewrite to the saved rewrites."""
    append_json_line(path, {"key": key, "rewrite": rewrite.model_dump()})


def ask_for_rewrite(llm_client: LLMClient, text: str, ledger: Ledger) -> QueryRewrite:
    """Ask the LLM for the English text and keywords of one requirement, as the product does."""
    return ask_for_query_rewrite(llm_client, text, new_run_id(), run_entries=[], ledger=ledger)


def rewrite_queries(
    texts: Sequence[str],
    model_name: str,
    llm_client: LLMClient | None,
    ledger: Ledger | None,
    path: Path = REWRITES_PATH,
) -> RewriteResults:
    """Return a rewrite for every text: saved ones first, then one LLM call per missing text.

    A failed call or, without a client, a missing saved answer leaves that text without a
    rewrite; the reason is returned so the report can name it.
    """
    saved = read_saved_rewrites(path)
    results = RewriteResults()
    # dict.fromkeys drops repeated texts and keeps their order.
    for text in dict.fromkeys(texts):
        key = make_rewrite_key(model_name, REWRITE_PROMPT_VERSION, text)
        if key in saved:
            results.rewrites[text] = saved[key]
            continue
        if llm_client is None or ledger is None:
            results.failures[text] = "no saved rewrite, and this run may not call the LLM"
            continue
        try:
            rewrite = ask_for_rewrite(llm_client, text, ledger)
        # A provider error or a broken answer (pydantic ValidationError is a ValueError) costs
        # only this text its variant; a wrong key would fail every text the same way and show.
        except (LLMProviderError, ValueError) as error:
            logger.warning("Rewrite failed for %r: %s", text[:60], error)
            results.failures[text] = describe_error(error)
            continue
        save_rewrite(path, key, rewrite)
        results.rewrites[text] = rewrite
    return results
