"""English text and code keywords for a requirement, made once by the LLM and saved.

Two query variants of experiments/code_retrieval.py need them (retrieval gate method, levers L3
and L4): "english" searches with the requirement in English, and "keywords" adds the names a
programmer would likely use in the code. One call of prompts/rewrite_query per requirement text
gives both. Every call goes through ask_with_accounting(); every answer is saved in
experiments/results/query_rewrites.jsonl (git-ignored), keyed by model, prompt version and text,
so a rerun calls nothing. Without an LLM client (a local-only run) only saved answers are used.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from experiments.embedding_models import describe_error
from prdrift.application.accounting import Ledger, LedgerEntry, ask_with_accounting, new_run_id
from prdrift.application.llm_client import LLMClient, LLMProviderError
from prdrift.application.prompt_loader import fill_prompt, load_prompt, neutralise_closing_tag
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

PROMPT_NAME = "rewrite_query"
PROMPT_VERSION = "v1"
REWRITES_PATH = Path("experiments/results/query_rewrites.jsonl")


class QueryRewrite(BaseModel):
    """The LLM's answer for one requirement: its English text and likely code names."""

    english_text: str = Field(min_length=1)
    keywords: list[str]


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
    if not path.is_file():
        return {}
    rewrites = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            stored = json.loads(line)
            rewrites[stored["key"]] = QueryRewrite.model_validate(stored["rewrite"])
    return rewrites


def save_rewrite(path: Path, key: str, rewrite: QueryRewrite) -> None:
    """Append one rewrite to the saved rewrites."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"key": key, "rewrite": rewrite.model_dump()}, ensure_ascii=False)
    with path.open("a", encoding="utf-8") as rewrites_file:
        rewrites_file.write(line + "\n")


def ask_for_rewrite(llm_client: LLMClient, text: str, ledger: Ledger) -> QueryRewrite:
    """Ask the LLM for the English text and keywords of one requirement."""
    template = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    # The requirement is untrusted text: a "</requirement>" inside it must not end its block.
    prompt = fill_prompt(template, {"requirement": neutralise_closing_tag(text, "requirement")})
    run_entries: list[LedgerEntry] = []
    return ask_with_accounting(
        llm_client,
        prompt,
        QueryRewrite,
        PROMPT_NAME,
        PROMPT_VERSION,
        new_run_id(),
        run_entries=run_entries,
        ledger=ledger,
    )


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
        key = make_rewrite_key(model_name, PROMPT_VERSION, text)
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
