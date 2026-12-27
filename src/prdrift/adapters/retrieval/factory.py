"""Build the embedders of the code search: Qwen3 on Cloudflare (free mode) or voyage-4 (paid mode).

The one place that picks Cloudflare or Voyage for the code search.

A run gets one pair of embedders and keeps it to the end: when Cloudflare is down, the run fails and
can be sent again; it never switches to another model halfway, because its question and its chunks
would then come from two models whose vectors cannot be compared (ADR-0023 point 4). So nothing here
falls back to another embedder.
"""

from pydantic import SecretStr

from prdrift import config
from prdrift.adapters.llm.factory import (
    CLOUDFLARE_ACCOUNT_ID_VARIABLE,
    CLOUDFLARE_API_TOKEN_VARIABLE,
    read_api_key,
)
from prdrift.adapters.retrieval.cloudflare_embedder import QWEN3_ON_CLOUDFLARE, CloudflareEmbedder
from prdrift.adapters.retrieval.voyage_embedder import (
    VOYAGE_4_MODEL_NAME,
    VOYAGE_API_KEY_VARIABLE,
    VOYAGE_TIER_1,
    VoyageEmbedder,
    get_shared_pacer,
)
from prdrift.application.embedder import SearchEmbedders
from prdrift.domain.cost import check_embedding_price_is_known


def read_cloudflare_keys() -> tuple[SecretStr, str]:
    """Return the Cloudflare API token and account id; fail fast when either is not set."""
    return (
        SecretStr(read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)),
        read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE),
    )


def name_the_mode(code_search_mode: str, error: ValueError) -> ValueError:
    """Return a setup error with the code search mode that caused it in front."""
    return ValueError(f"{config.CODE_SEARCH_MODE_VARIABLE}={code_search_mode}: {error}")


def check_code_search_settings() -> str:
    """Return the code search mode; fail fast on an unknown mode or a paid mode that cannot run.

    Builds nothing and calls nothing, so the server runs it at start: the paid mode without
    PRDRIFT_VOYAGE_API_KEY, or with a model whose price is not known, stops the server there, not
    the first PR it checks. The free mode's Cloudflare keys are checked when its embedders are
    made: a developer who runs the server without Cloudflare can still check PRs under the size cap.
    """
    code_search_mode = config.read_code_search_mode()
    if code_search_mode == "paid":
        try:
            read_api_key(VOYAGE_API_KEY_VARIABLE)
            check_embedding_price_is_known(VoyageEmbedder.provider, VOYAGE_4_MODEL_NAME)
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
