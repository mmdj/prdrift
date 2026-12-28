"""The search query of each requirement: its English text and code keywords, made once and cached.

The retrieval gate (ADR-0025, decision 2) measured the code search with this query: the requirement
in English, translated when it is not, and on a second line 3-8 names a programmer would likely use
in its code. One LLM call of prompts/rewrite_query gives both. The answer is cached by the hash of
the requirement text, the prompt version, the provider and the model (SearchQueryCache, made on
first use), so a second run makes no LLM call, an edited text or a new prompt gets a new entry, and
two requirements with the same text share one entry. The Requirement model is not changed, and
"/drift approve" makes no LLM call.

Every method of the cache takes tenant_id first, so no query can forget it (AP-6). The storage
adapters implement the port: files under data/search_queries/ and the Postgres table
search_queries.
"""

import json
import logging
from abc import abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError

from prdrift.application.accounting import Ledger, LedgerEntry, ask_with_accounting
from prdrift.application.embedder import make_one_line
from prdrift.application.llm_client import (
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    describe_llm_failure,
)
from prdrift.application.prompt_loader import fill_prompt, load_prompt, neutralise_closing_tag
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

REWRITE_PROMPT_NAME = "rewrite_query"
# The version the retrieval gate measured (ADR-0025, decision 2).
REWRITE_PROMPT_VERSION = "v1"


class CodeSearchError(Exception):
    """The code search for the requirements failed: the rewrite LLM call or an embedder.

    The message is one line that names what failed. The run that gets it is "failed" and can be
    sent again; it never falls back to another way of checking or to another embedding model.
    """

    def __init__(self, message: str, public_reason: str) -> None:
        super().__init__(message)
        # What the PR comment says: our own words only. The message is for the log, because it
        # may hold the provider's own text, and that text can name the account.
        self.public_reason = public_reason


def make_short_reason(error: BaseException) -> str:
    """Return an error's type and text on one line, for a CodeSearchError message."""
    one_line = make_one_line(str(error))
    if not one_line:
        return type(error).__name__
    return f"{type(error).__name__}: {one_line}"


class QueryRewrite(BaseModel):
    """The LLM's answer for one requirement: its English text and likely code names."""

    english_text: str = Field(min_length=1)
    keywords: list[str]


class SearchQueryKey(BaseModel, frozen=True):
    """One cache key and the parts it is made of, kept apart for the Postgres columns."""

    # sha256 of every part below and the requirement text: the key itself.
    query_key: str
    prompt_version: str
    provider: str
    model: str


class SearchQueryCache(Protocol):
    """Anything that keeps the rewrite of a requirement text under its key and finds it again."""

    @abstractmethod
    def load_query_rewrite(self, tenant_id: str, key: SearchQueryKey) -> QueryRewrite | None:
        """Return the rewrite stored under this key, or None when there is none or it is damaged.

        A damaged entry is not an error for the run: the rewrite is made again and overwrites it.
        """
        ...

    @abstractmethod
    def save_query_rewrite(
        self, tenant_id: str, key: SearchQueryKey, query_rewrite: QueryRewrite
    ) -> None:
        """Store one rewrite under its key, replacing an older entry with the same key.

        Raise StorageWriteError when it cannot be written: the caller decides what that means.
        """
        ...


def make_search_query_key(
    requirement_text: str, prompt_version: str, provider: str, model: str
) -> SearchQueryKey:
    """Return the cache key: a change of the text, the prompt or the model gives a new key."""
    # The provider is in the key too: one model name can be another model at another provider.
    key_parts = [requirement_text, prompt_version, provider, model]
    return SearchQueryKey(
        # A JSON list, not joined text: ("a", "bc") and ("ab", "c") must stay two different keys.
        query_key=compute_sha256(json.dumps(key_parts).encode("utf-8")),
        prompt_version=prompt_version,
        provider=provider,
        model=model,
    )


def make_search_query(english_text: str, keywords: Sequence[str]) -> str:
    """Return the text the code search embeds: the English text, then the keywords on one line.

    The gate measured this format with all the LLM's keywords (ADR-0025); without keywords the
    English text is the whole query.
    """
    if not keywords:
        return english_text
    return f"{english_text}\n{' '.join(keywords)}"


def ask_for_query_rewrite(
    llm_client: LLMClient,
    requirement_text: str,
    run_id: str,
    *,
    run_entries: list[LedgerEntry],
    ledger: Ledger,
) -> QueryRewrite:
    """Ask the LLM for the English text and code keywords of one requirement."""
    template = load_prompt(REWRITE_PROMPT_NAME, REWRITE_PROMPT_VERSION)
    # The requirement comes from a PRD, which is untrusted text: a "</requirement>" inside it must
    # not end its block.
    prompt = fill_prompt(
        template, {"requirement": neutralise_closing_tag(requirement_text, "requirement")}
    )
    return ask_with_accounting(
        llm_client,
        prompt,
        QueryRewrite,
        REWRITE_PROMPT_NAME,
        REWRITE_PROMPT_VERSION,
        run_id,
        run_entries=run_entries,
        ledger=ledger,
    )


@dataclass
class SearchQueryMaker:
    """Makes the search query of each requirement text: from the cache, or with one LLM call.

    It holds what a run needs for that: the tenant, the cache, the LLM client, and the run's id,
    ledger and ledger entries, so every call is accounted to the run that made it.
    """

    tenant_id: str
    cache: SearchQueryCache
    llm_client: LLMClient
    run_id: str
    ledger: Ledger
    run_entries: list[LedgerEntry]

    def make_search_queries(self, requirement_texts: Sequence[str]) -> dict[str, str]:
        """Return the search query of every distinct text; raise CodeSearchError if one fails.

        Cached rewrites cost nothing. A text without one gets one LLM call, and the answer is
        saved. A cache that cannot be written costs the next run a call, not this run its result,
        so that is logged, not raised.
        """
        search_queries: dict[str, str] = {}
        # dict.fromkeys drops repeated texts and keeps their order: one entry, one call per text.
        for requirement_text in dict.fromkeys(requirement_texts):
            query_rewrite = self.get_query_rewrite(requirement_text)
            search_queries[requirement_text] = make_search_query(
                query_rewrite.english_text, query_rewrite.keywords
            )
        return search_queries

    def get_query_rewrite(self, requirement_text: str) -> QueryRewrite:
        """Return the cached rewrite of one text, or ask the LLM for it and save it."""
        key = make_search_query_key(
            requirement_text,
            REWRITE_PROMPT_VERSION,
            self.llm_client.provider,
            self.llm_client.model,
        )
        cached_rewrite = self.cache.load_query_rewrite(self.tenant_id, key)
        if cached_rewrite is not None:
            return cached_rewrite
        try:
            query_rewrite = ask_for_query_rewrite(
                self.llm_client,
                requirement_text,
                self.run_id,
                run_entries=self.run_entries,
                ledger=self.ledger,
            )
        # A provider error, a cut answer, or an answer that breaks the schema: the call was made,
        # and the ledger holds it as failed. Not every ValueError: a paid model without a price
        # or a broken prompt is a setup error that a new run cannot fix, so it is raised as it is.
        except (LLMProviderError, LLMResponseError, ValidationError) as error:
            problem = (
                f"the search query of a requirement could not be made "
                f"({self.llm_client.provider}:{self.llm_client.model})"
            )
            raise CodeSearchError(
                f"{problem}: {make_short_reason(error)}",
                public_reason=f"{problem}: {describe_llm_failure(error)}",
            ) from error
        try:
            self.cache.save_query_rewrite(self.tenant_id, key, query_rewrite)
        except StorageWriteError:
            logger.warning("the search query %s was not cached", key.query_key, exc_info=True)
        return query_rewrite
