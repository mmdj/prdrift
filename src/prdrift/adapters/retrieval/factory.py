"""Build the embedders of PRDrift: PRD sections (PRDRIFT_EMBEDDER) and code search (its mode).

The one place that picks the local model, Cloudflare or Voyage.

A run gets one embedder and keeps it to the end: when Cloudflare is down, the run fails and can be
sent again; it never switches to the local model halfway, because its question and its chunks would
then come from two models whose vectors cannot be compared (ADR-0023 point 4). So nothing here
falls back to the other embedder.
"""

from pydantic import SecretStr

from prdrift import config
from prdrift.adapters.llm.factory import (
    CLOUDFLARE_ACCOUNT_ID_VARIABLE,
    CLOUDFLARE_API_TOKEN_VARIABLE,
    read_api_key,
)
from prdrift.adapters.retrieval.cloudflare_embedder import QWEN3_ON_CLOUDFLARE, CloudflareEmbedder
from prdrift.adapters.retrieval.sentence_transformers_embedder import SentenceTransformersEmbedder
from prdrift.adapters.retrieval.voyage_embedder import (
    VOYAGE_4_MODEL_NAME,
    VOYAGE_API_KEY_VARIABLE,
    VOYAGE_TIER_1,
    VoyageEmbedder,
    get_shared_pacer,
)
from prdrift.adapters.storage.factory import make_section_index
from prdrift.application.embed_sections import SectionStorage
from prdrift.application.embedder import Embedder, SearchEmbedders, TextRole


def check_embedder_settings() -> str:
    """Return the embedder kind; fail fast on an unknown kind or Cloudflare without its two keys.

    Builds nothing and calls nothing, so the server can run it at start: a typo in .env stops the
    server there, not the first check that embeds.
    """
    embedder_kind = config.read_embedder_kind()
    if embedder_kind == "cloudflare":
        try:
            read_cloudflare_keys()
        except ValueError as error:
            # The key's own message, with the setting that asked for it in front.
            raise ValueError(f"{config.EMBEDDER_VARIABLE}=cloudflare: {error}") from None
    return embedder_kind


def read_cloudflare_keys() -> tuple[SecretStr, str]:
    """Return the Cloudflare API token and account id; fail fast when either is not set."""
    return (
        SecretStr(read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)),
        read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE),
    )


def name_the_mode(code_search_mode: str, error: ValueError) -> ValueError:
    """Return a missing key's error with the code search mode that asked for it in front."""
    return ValueError(f"{config.CODE_SEARCH_MODE_VARIABLE}={code_search_mode}: {error}")


def check_code_search_settings() -> str:
    """Return the code search mode; fail fast on an unknown mode or the paid mode without its key.

    Builds nothing and calls nothing, so the server runs it at start: the paid mode without
    PRDRIFT_VOYAGE_API_KEY stops the server there, not the first PR it checks. The free mode's
    Cloudflare keys are checked when its embedders are made, as for PRD sections: a developer who
    runs the server without Cloudflare can still check PRs under the size cap.
    """
    code_search_mode = config.read_code_search_mode()
    if code_search_mode == "paid":
        try:
            read_api_key(VOYAGE_API_KEY_VARIABLE)
        except ValueError as error:
            raise name_the_mode(code_search_mode, error) from None
    return code_search_mode


def make_search_embedders() -> SearchEmbedders:
    """Return the query and passage embedders of the code search mode; call close() when done.

    Free mode: Qwen3-Embedding-0.6B on Cloudflare (ADR-0025; on the CPU it takes about 460 s for a
    300-chunk PR, above the 5-minute limit, ADR-0023). Paid mode: voyage-4. A run never switches
    modes halfway: the two models' vectors cannot be compared.
    """
    code_search_mode = check_code_search_settings()
    if code_search_mode == "paid":
        api_key = SecretStr(read_api_key(VOYAGE_API_KEY_VARIABLE))
        # Both roles share one pacer: they share one account's limit.
        pacer = get_shared_pacer(VOYAGE_TIER_1)
        return SearchEmbedders(
            query_embedder=VoyageEmbedder(
                api_key, VOYAGE_4_MODEL_NAME, text_role="query", pacer=pacer
            ),
            passage_embedder=VoyageEmbedder(
                api_key, VOYAGE_4_MODEL_NAME, text_role="passage", pacer=pacer
            ),
        )
    # code_search_mode == "free"
    try:
        api_token, account_id = read_cloudflare_keys()
    except ValueError as error:
        raise name_the_mode(code_search_mode, error) from None
    return SearchEmbedders(
        query_embedder=CloudflareEmbedder(
            api_token=api_token, account_id=account_id, model=QWEN3_ON_CLOUDFLARE, text_role="query"
        ),
        passage_embedder=CloudflareEmbedder(
            api_token=api_token,
            account_id=account_id,
            model=QWEN3_ON_CLOUDFLARE,
            text_role="passage",
        ),
    )


def make_embedder(text_role: TextRole = "passage") -> Embedder:
    """Return the embedder PRDRIFT_EMBEDDER names, ready to use; call close() when done with it.

    text_role matters for the local E5 models only, which put "query: " or "passage: " before a
    text; bge-m3 on Cloudflare needs no prefix.
    """
    embedder_kind = check_embedder_settings()
    if embedder_kind == "cloudflare":
        api_token, account_id = read_cloudflare_keys()
        return CloudflareEmbedder(api_token=api_token, account_id=account_id)
    # embedder_kind == "local"
    return SentenceTransformersEmbedder(text_role=text_role)


def make_section_storage(storage: str) -> SectionStorage | None:
    """Return where PRD sections are embedded and kept, or None with file storage.

    The caller closes its embedder when done with it.
    """
    section_index = make_section_index(storage)
    if section_index is None:
        return None
    # A section is a text that is searched in, not the question.
    return SectionStorage(section_index=section_index, embedder=make_embedder("passage"))
