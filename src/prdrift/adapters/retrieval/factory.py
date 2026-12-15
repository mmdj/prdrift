"""Build the embedder that PRDRIFT_EMBEDDER names, and the storage of embedded PRD sections.

The one place that picks the local model or Cloudflare.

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
from prdrift.adapters.retrieval.cloudflare_embedder import CloudflareEmbedder
from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    SentenceTransformersEmbedder,
    TextRole,
)
from prdrift.adapters.storage.factory import make_section_index
from prdrift.application.embed_sections import SectionStorage
from prdrift.application.embedder import Embedder


def check_embedder_settings() -> str:
    """Return the embedder kind; fail fast on an unknown kind or Cloudflare without its two keys.

    Builds nothing and calls nothing, so the server can run it at start: a typo in .env stops the
    server there, not the first check that embeds.
    """
    embedder_kind = config.read_embedder_kind()
    if embedder_kind == "cloudflare":
        try:
            read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)
            read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE)
        except ValueError as error:
            # The key's own message, with the setting that asked for it in front.
            raise ValueError(f"{config.EMBEDDER_VARIABLE}=cloudflare: {error}") from None
    return embedder_kind


def make_embedder(text_role: TextRole = "passage") -> Embedder:
    """Return the embedder PRDRIFT_EMBEDDER names, ready to use; call close() when done with it.

    text_role matters for the local E5 models only, which put "query: " or "passage: " before a
    text; bge-m3 on Cloudflare needs no prefix.
    """
    embedder_kind = check_embedder_settings()
    if embedder_kind == "cloudflare":
        return CloudflareEmbedder(
            api_token=SecretStr(read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)),
            account_id=read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE),
        )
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
