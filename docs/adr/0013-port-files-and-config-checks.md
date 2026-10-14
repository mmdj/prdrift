# ADR-0013 — One file per port; configuration checked where it is used

**Date:** 2026-10-14 · **Status:** accepted · **PRD:** no change · **Amends:** ADR-0012 rule 6

## Context

Week 4, day 5 added the Anthropic client and the accounting ledger. Three structure questions came
up on the way:

1. `application/ports.py` held the `LLMClient` interface, its answer and its errors. ARCHITECTURE §4
   planned every future port (tracker, document store, diff source, ...) in the same file. The name
   "ports" says nothing to a reader who does not know hexagonal architecture, and one file for all
   ports grows without limit.
2. `config.py` checked `PRDRIFT_LLM_PROVIDER` at import (ADR-0012 rule 6: "invalid configuration
   raises at import"). A wrong value left in the shell then broke every test and every eval that
   imports `config`, even when the eval passed its own `--provider`. The provider list was also
   repeated in `config.py` and in the LLM factory, kept equal only by a test.
3. The data folder (`DATA_DIR`) lived in the storage adapter, but the accounting wrapper (application
   layer) needs it too, and the application must not import adapters.

## Decision

1. **One file per port, named after its interface.** `application/ports.py` becomes
   `application/llm_client.py` (`LLMClient`, `LLMAnswer`, `LLMResponseError`, `LLMProviderError`).
   Each later port gets its own file (`tracker.py`, `diff_source.py`, ...). The word "port" stays in
   ARCHITECTURE as the concept. Adapters name the interface they implement
   (`class AnthropicClient(LLMClient)`); its method is an `abstractmethod`, so an adapter without it
   cannot be created. Test fakes still match the `Protocol` by shape only.
2. **Configuration is read at import, checked where it is used.** `config.py` reads
   `PRDRIFT_LLM_PROVIDER` without checking it; `make_llm_client()` rejects an unknown name before any
   LLM call, and every entry point builds its client first. The provider list lives only in
   `adapters/llm/factory.py` (`DEFAULT_MODELS`): the factory may import `config`, not the other way
   round. `PRDRIFT_ENV` is still checked at import: every program uses it, for logging.
3. **`DATA_DIR` lives in `config.py`**, the one module that both the application and the adapters
   may import.

## Consequences

- ADR-0012 rule 6 now reads: invalid configuration fails fast **before the first use**, at import
  only for values that every program uses.
- ARCHITECTURE §4 lists `llm_client.py` instead of `ports.py`; FLOW.md follows.
- An eval run with `--provider` works even when the shell holds a stale `PRDRIFT_LLM_PROVIDER`.
- Until `mypy` arrives (week 8), the interface is checked by `abstractmethod` at creation and by
  the unit tests, not by a type checker.
