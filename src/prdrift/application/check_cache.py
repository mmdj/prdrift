"""The exact cache of PR checks (AP-7): the CheckCache port and the key of one entry.

The same PRD text, requirements, diff, prompts, provider and model give the same key, and a stored
check under that key is reused with 0 LLM calls. The storage adapters implement the port: files
under data/check_cache/ and the Postgres table check_cache (docs/db_schema_draft.md §2.12).

Every method takes tenant_id first, so no query can forget it (AP-6).
"""

import json
from abc import abstractmethod
from typing import Protocol

from pydantic import BaseModel

from prdrift.domain.models import CheckResult, Requirement
from prdrift.domain.snapshot import compute_sha256


class CheckCacheKey(BaseModel, frozen=True):
    """One exact-cache key and the parts it is made of, kept apart for the Postgres columns."""

    # sha256 of every part below plus the tenant and the requirements: the key itself.
    cache_key: str
    # Hash of the snapshot's Markdown.
    content_hash: str
    # Hash of the diff; the diff itself is never stored (NFR-7).
    diff_hash: str
    extraction_prompt_version: str
    check_prompt_version: str
    provider: str
    model: str


class CheckCache(Protocol):
    """Anything that can keep finished checks under their exact-cache key and find them again."""

    @abstractmethod
    def load_check_result(self, tenant_id: str, key: CheckCacheKey) -> CheckResult | None:
        """Return the check stored under this key, or None when there is none or it is damaged.

        A damaged entry is not an error for the run: the check is made again and overwrites it.
        """
        ...

    @abstractmethod
    def save_check_result(
        self, tenant_id: str, key: CheckCacheKey, check_result: CheckResult
    ) -> None:
        """Store one finished check under its key, replacing an older entry with the same key.

        Raise StorageWriteError when it cannot be written: the caller decides what that means.
        """
        ...


def make_requirements_hash(requirements: list[Requirement]) -> str:
    """Return the sha256 of the requirements a check is sent: ids, texts, quotes and flags."""
    # anchor_id is left out: it is computed again on every run, and a fix in the anchor rule must
    # not throw the whole cache away.
    items = [
        requirement.model_dump(mode="json", exclude={"anchor_id"}) for requirement in requirements
    ]
    return compute_sha256(json.dumps(items, sort_keys=True).encode("utf-8"))


def make_check_cache_key(
    # "*": all of them are passed by name, so two of them cannot swap places unnoticed.
    *,
    tenant_id: str,
    content_hash: str,
    requirements: list[Requirement],
    diff: str,
    extraction_prompt_version: str,
    check_prompt_version: str,
    provider: str,
    model: str,
    code_search_model: str | None = None,
) -> CheckCacheKey:
    """Return the exact-cache key: any change in the PRD, code, prompts or model gives a new key.

    code_search_model is the embedding model that selected the code of a PR over the size cap; None
    for a check of the whole diff, whose keys stay what they were before code search existed.
    """
    diff_hash = compute_sha256(diff.encode("utf-8"))
    key_parts = [
        # The tenant is inside the key too, so two tenants never share an entry even in a store
        # that forgot to filter by tenant.
        tenant_id,
        content_hash,
        # The statuses in the cache name requirement ids. The same PRD text can have other ids
        # (carried over from an earlier version in Postgres, numbered from REQ-001 in files) or
        # another list (a separate extraction in each storage), so the list itself is in the key.
        make_requirements_hash(requirements),
        diff_hash,
        # A new extraction prompt can give another requirement list from the same PRD, and the
        # statuses in the cache belong to the requirements they were checked against.
        extraction_prompt_version,
        check_prompt_version,
        provider,
        model,
    ]
    if code_search_model is not None:
        # The selected chunks are inside the diff, so their hashes are in diff_hash already. The
        # model is added too: another search model may select the same chunks and still must not
        # share their answer, as ADR-0025 keeps the two modes apart everywhere.
        key_parts.append(code_search_model)
    return CheckCacheKey(
        # A JSON list, not joined text: ("a", "bc") and ("ab", "c") must stay two different keys.
        cache_key=compute_sha256(json.dumps(key_parts).encode("utf-8")),
        content_hash=content_hash,
        diff_hash=diff_hash,
        extraction_prompt_version=extraction_prompt_version,
        check_prompt_version=check_prompt_version,
        provider=provider,
        model=model,
    )
