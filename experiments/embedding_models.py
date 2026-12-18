"""Compare multilingual embedding models on requirement paraphrases in English, Hebrew and Russian.

Run from the repo root (needs the optional group; the first run downloads every model):
    uv run --extra embeddings python experiments/embedding_models.py
    uv run --extra embeddings python experiments/embedding_models.py --models BAAI/bge-m3
    uv run --env-file .env python experiments/embedding_models.py --models cloudflare:@cf/baai/bge-m3

The name cloudflare:@cf/baai/bge-m3 measures bge-m3 on Cloudflare Workers AI (ADR-0023 point 7:
the server switches only if it reaches the ADR-0022 bar too); it needs the two PRDRIFT_CLOUDFLARE_*
variables, not the optional group, and has no size on disk or load time.

The fixed set in experiments/data/embedding_pairs.json holds requirement lines whose meaning comes
from cases/ and the PRD, written first in Hebrew and translated into English and Russian. Every line
has a near-miss distractor in each language: mostly the same words, a different meaning.

Per model the script measures:
- retrieval: for every line, find its translation among the translations and the distractors of all
  lines in the target language. Top-1 is the share found in first place, MRR (mean reciprocal rank)
  averages 1 / place, so second place gives 0.5;
- distractor gap per target language: similarity of a line to its true translation minus similarity
  to the distractor in that same language, averaged, plus how many distractors were at least as
  close ("wins"). Both candidates share a language, so the gap measures meaning, not language;
- size on disk, load time from the local cache, and texts per second on this CPU.

Every text is embedded in the "query" role: matching two paraphrases is a symmetric task, and the
E5 model card asks for "query: " on both sides of such a task.
The report goes to experiments/results/embedding_models_{UTC time}.md (git-ignored) and to stdout.
After the first download nothing needs the network. A model that cannot be loaded is a row
"not measured" with the reason, and the other models still run.
"""

import argparse
import json
import logging
import os
import platform
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import NamedTuple, cast

from pydantic import SecretStr

from prdrift import config
from prdrift.adapters.llm.factory import (
    CLOUDFLARE_ACCOUNT_ID_VARIABLE,
    CLOUDFLARE_API_TOKEN_VARIABLE,
    read_api_key,
)
from prdrift.adapters.retrieval.cloudflare_embedder import (
    BGE_M3_ON_CLOUDFLARE,
    CLOUDFLARE_MODEL_NAME,
    CLOUDFLARE_MODEL_REVISION,
    CloudflareEmbedder,
    CloudflareModel,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    INSTALL_HINT,
    LoadedModel,
    SentenceTransformersEmbedder,
    TextEncoder,
)
from prdrift.application.embedder import (
    Embedder,
    EmbeddingsNotInstalledError,
    TextRole,
    cosine_similarity,
    rank_by_similarity,
)

logger = logging.getLogger(__name__)

CANDIDATE_MODELS = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "intfloat/multilingual-e5-small",
    "BAAI/bge-m3",
)
PAIRS_PATH = Path("experiments/data/embedding_pairs.json")
RESULTS_DIR = Path("experiments/results")
TEXT_FIELDS = ("he", "en", "ru", "distractor_he", "distractor_en", "distractor_ru")
RETRIEVAL_DIRECTIONS = ("en->he", "en->ru", "he->en", "he->ru")
GAP_LANGUAGES = ("he", "en", "ru")


class RequirementPair(NamedTuple):
    """One requirement line in Hebrew, English and Russian, with a near-miss in each language."""

    id: str
    source: str
    he: str
    en: str
    ru: str
    distractor_he: str
    distractor_en: str
    distractor_ru: str


class RetrievalScore(NamedTuple):
    """How well the true candidate was found: share in first place, and mean reciprocal rank."""

    top1: float
    mrr: float


class DistractorGap(NamedTuple):
    """Mean of (true similarity - distractor similarity), and how often the distractor won."""

    mean_gap: float
    distractor_wins: int


class ModelResult(NamedTuple):
    """Everything measured for one model; error is set and the numbers are None if it failed."""

    model_name: str
    revision: str | None = None
    size_mb: float | None = None
    load_seconds: float | None = None
    texts_per_second: float | None = None
    retrieval: dict[str, RetrievalScore] | None = None
    gaps: dict[str, DistractorGap] | None = None
    error: str | None = None

    @classmethod
    def not_measured(cls, model_name: str, reason: str) -> ModelResult:
        """Return a result row for a model that could not be measured."""
        return cls(model_name=model_name, error=reason)


def read_pairs(path: Path = PAIRS_PATH) -> list[RequirementPair]:
    """Read the pairs file; a wrong shape, a missing or blank field or a repeated id stops the run."""
    document = json.loads(path.read_text(encoding="utf-8"))
    raw_pairs = document.get("pairs") if isinstance(document, dict) else None
    if not isinstance(raw_pairs, list):
        raise TypeError(f'{path} must hold a JSON object with a "pairs" list')
    if not raw_pairs:
        raise ValueError(f"{path} has no pairs")
    pairs = []
    seen_ids: set[str] = set()
    for position, raw_pair in enumerate(raw_pairs, start=1):
        if not isinstance(raw_pair, dict):
            raise TypeError(f"pair number {position} in {path} is not a JSON object")
        pair_id = raw_pair.get("id", "?")
        for field in RequirementPair._fields:
            value = raw_pair.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"pair {pair_id} in {path}: field {field!r} is missing or blank")
        if pair_id in seen_ids:
            raise ValueError(f"pair id {pair_id} appears twice in {path}")
        seen_ids.add(pair_id)
        pairs.append(
            RequirementPair(**{field: raw_pair[field] for field in RequirementPair._fields})
        )
    return pairs


def score_retrieval(
    query_vectors: Sequence[Sequence[float]],
    candidate_vectors: Sequence[Sequence[float]],
    true_indexes: Sequence[int],
) -> RetrievalScore:
    """Rank all candidates for every query and score the place of the query's true candidate."""
    if not query_vectors:
        raise ValueError("no queries to score")
    first_place_count = 0
    reciprocal_rank_sum = 0.0
    for query_vector, true_index in zip(query_vectors, true_indexes, strict=True):
        ranking = rank_by_similarity(query_vector, candidate_vectors)
        place = ranking.index(true_index) + 1
        if place == 1:
            first_place_count += 1
        reciprocal_rank_sum += 1 / place
    query_count = len(query_vectors)
    return RetrievalScore(first_place_count / query_count, reciprocal_rank_sum / query_count)


def measure_distractor_gap(
    anchor_vectors: Sequence[Sequence[float]],
    true_vectors: Sequence[Sequence[float]],
    distractor_vectors: Sequence[Sequence[float]],
) -> DistractorGap:
    """Compare each anchor with its true pair and with its distractor."""
    gaps = [
        cosine_similarity(anchor, true_vector) - cosine_similarity(anchor, distractor)
        for anchor, true_vector, distractor in zip(
            anchor_vectors, true_vectors, distractor_vectors, strict=True
        )
    ]
    distractor_wins = sum(1 for gap in gaps if gap <= 0)
    return DistractorGap(sum(gaps) / len(gaps), distractor_wins)


def score_model(
    pairs: Sequence[RequirementPair], embedder: Embedder
) -> tuple[dict[str, RetrievalScore], dict[str, DistractorGap]]:
    """Embed every text of the pairs once and score all retrieval directions and gaps."""
    fields = TEXT_FIELDS
    texts = [getattr(pair, field) for field in fields for pair in pairs]
    vectors = embedder.embed(texts)
    pair_count = len(pairs)
    vectors_by_field = {
        field: vectors[position * pair_count : (position + 1) * pair_count]
        for position, field in enumerate(fields)
    }
    hebrew = vectors_by_field["he"]
    english = vectors_by_field["en"]
    russian = vectors_by_field["ru"]
    # Every pool holds the distractors of its language too: the near misses compete with the
    # true line. The true line of query i is candidate i, the distractors come after all lines.
    hebrew_pool = hebrew + vectors_by_field["distractor_he"]
    english_pool = english + vectors_by_field["distractor_en"]
    russian_pool = russian + vectors_by_field["distractor_ru"]
    same_place = list(range(pair_count))

    retrieval = {
        "en->he": score_retrieval(english, hebrew_pool, same_place),
        "en->ru": score_retrieval(english, russian_pool, same_place),
        "he->en": score_retrieval(hebrew, english_pool, same_place),
        "he->ru": score_retrieval(hebrew, russian_pool, same_place),
    }
    gaps = {
        "he": measure_distractor_gap(english, hebrew, vectors_by_field["distractor_he"]),
        "en": measure_distractor_gap(hebrew, english, vectors_by_field["distractor_en"]),
        "ru": measure_distractor_gap(hebrew, russian, vectors_by_field["distractor_ru"]),
    }
    return retrieval, gaps


MAX_SEQUENCE_TOKENS = 8192
"""The longest input a local embedding model reads; bge-m3 has this limit itself."""
LOCAL_MODEL_NUMBER_FORMAT = "float32"
# What a local model's vectors depend on besides its name and revision: cached vectors keep it in
# their key, so a change here never reuses vectors made the old way.
LOCAL_MODEL_SETTINGS = f"{LOCAL_MODEL_NUMBER_FORMAT} max {MAX_SEQUENCE_TOKENS} tokens"


def load_cached_model(model_name: str) -> TextEncoder:
    """Load a model from the local Hugging Face cache on the CPU, without the network."""
    try:
        # Imported here, not at the top: the group is optional and CI imports this file in tests.
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        raise EmbeddingsNotInstalledError(
            f"sentence-transformers is not installed; {INSTALL_HINT}"
        ) from error
    # float32: some models (Qwen3) ship in bfloat16, which is many times slower on a CPU.
    model = SentenceTransformer(
        model_name,
        device="cpu",
        local_files_only=True,
        model_kwargs={"dtype": LOCAL_MODEL_NUMBER_FORMAT},
    )
    # A chunk never needs more; Qwen3 allows 32k tokens, which only costs memory and time.
    if model.max_seq_length is None or model.max_seq_length > MAX_SEQUENCE_TOKENS:
        model.max_seq_length = MAX_SEQUENCE_TOKENS
    # The library's encode() is wider than TextEncoder, so mypy cannot match the two by itself.
    return cast(TextEncoder, model)


def download_model(model_name: str) -> None:
    """Download a model into the Hugging Face cache unless it is there already."""
    from huggingface_hub import try_to_load_from_cache
    from sentence_transformers import SentenceTransformer

    if isinstance(try_to_load_from_cache(model_name, "config.json"), str):
        return
    logger.info("Downloading %s into the Hugging Face cache (first run only)", model_name)
    SentenceTransformer(model_name, device="cpu")


def describe_cached_model(model_name: str) -> tuple[str, float]:
    """Return the cached revision (commit hash) of a model and its size on disk in MB."""
    from huggingface_hub import try_to_load_from_cache

    config_path = try_to_load_from_cache(model_name, "config.json")
    if not isinstance(config_path, str):
        raise FileNotFoundError(f"{model_name} is not in the Hugging Face cache")
    # The cache keeps every revision in snapshots/{commit hash}/.
    snapshot_dir = Path(config_path).parent
    size_bytes = sum(path.stat().st_size for path in snapshot_dir.rglob("*") if path.is_file())
    return snapshot_dir.name, size_bytes / 1_000_000


def describe_error(error: Exception) -> str:
    """Return the error type and the first line of its message, for one table cell."""
    message_lines = str(error).splitlines()
    if message_lines:
        return f"{type(error).__name__}: {message_lines[0]}"
    return type(error).__name__


def measure_model(
    model_name: str,
    pairs: Sequence[RequirementPair],
    load_model: Callable[[str], TextEncoder] = load_cached_model,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
) -> ModelResult:
    """Load one model, time it and score it; any failure becomes a "not measured" row."""
    try:
        load_started = time.perf_counter()
        encoder = load_model(model_name)
        load_seconds = time.perf_counter() - load_started

        embedder = SentenceTransformersEmbedder(
            model_name,
            text_role="query",
            # The report reads the revision itself, with the size on disk.
            load_model=lambda _name: LoadedModel(encoder, revision=None),
        )
        # The first call pays one-off setup costs; it must not count against the speed.
        embedder.embed(["warm-up"])
        embed_started = time.perf_counter()
        retrieval, gaps = score_model(pairs, embedder)
        embed_seconds = time.perf_counter() - embed_started

        revision, size_mb = describe_model(model_name)
    # Broad on purpose: a download, a model format or a memory error of one model must not stop
    # the comparison of the others, and the reason is printed in its row.
    except Exception as error:  # noqa: BLE001
        logger.warning("Model %s not measured: %s", model_name, error)
        return ModelResult.not_measured(model_name, describe_error(error))

    text_count = len(TEXT_FIELDS) * len(pairs)
    return ModelResult(
        model_name=model_name,
        revision=revision,
        size_mb=size_mb,
        load_seconds=load_seconds,
        texts_per_second=text_count / max(embed_seconds, 1e-9),
        retrieval=retrieval,
        gaps=gaps,
    )


def make_cloudflare_embedder(
    model: CloudflareModel = BGE_M3_ON_CLOUDFLARE, text_role: TextRole = "passage"
) -> CloudflareEmbedder:
    """Return the Cloudflare embedder from the two PRDrift variables; ValueError when one is missing."""
    return CloudflareEmbedder(
        api_token=SecretStr(read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)),
        account_id=read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE),
        model=model,
        text_role=text_role,
    )


def measure_cloudflare_model(
    pairs: Sequence[RequirementPair],
    make_embedder: Callable[[], Embedder] = make_cloudflare_embedder,
) -> ModelResult:
    """Score bge-m3 on Cloudflare Workers AI; network time is part of the speed."""
    try:
        embedder = make_embedder()
        embed_started = time.perf_counter()
        retrieval, gaps = score_model(pairs, embedder)
        embed_seconds = time.perf_counter() - embed_started
    # Broad for the same reason as in measure_model: the reason goes into the model's row.
    except Exception as error:  # noqa: BLE001
        logger.warning("Model %s not measured: %s", CLOUDFLARE_MODEL_NAME, error)
        return ModelResult.not_measured(CLOUDFLARE_MODEL_NAME, describe_error(error))
    text_count = len(TEXT_FIELDS) * len(pairs)
    return ModelResult(
        model_name=CLOUDFLARE_MODEL_NAME,
        revision=CLOUDFLARE_MODEL_REVISION,
        texts_per_second=text_count / max(embed_seconds, 1e-9),
        retrieval=retrieval,
        gaps=gaps,
    )


def measure_models(
    model_names: Sequence[str],
    pairs: Sequence[RequirementPair],
    load_model: Callable[[str], TextEncoder] = load_cached_model,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
    download: Callable[[str], None] = download_model,
    make_remote_embedder: Callable[[], Embedder] = make_cloudflare_embedder,
) -> list[ModelResult]:
    """Download and measure every model in order; one failed model does not stop the rest."""
    results = []
    for model_name in model_names:
        if model_name == CLOUDFLARE_MODEL_NAME:
            # Nothing to download: Cloudflare runs the model.
            results.append(measure_cloudflare_model(pairs, make_remote_embedder))
            continue
        try:
            download(model_name)
        # Broad for the same reason as in measure_model. The download error is the real reason:
        # loading from the cache afterwards would only report "not in the cache".
        except Exception as error:  # noqa: BLE001
            logger.warning("Download of %s failed: %s", model_name, error)
            results.append(ModelResult.not_measured(model_name, describe_error(error)))
            continue
        results.append(measure_model(model_name, pairs, load_model, describe_model))
    return results


def get_package_version(package: str) -> str:
    """Return the installed version of a package, or "not installed"."""
    try:
        return version(package)
    except PackageNotFoundError:
        return "not installed"


def describe_hardware() -> str:
    """Return one line about the CPU, the OS and the library versions the numbers depend on."""
    return (
        f"{platform.processor() or platform.machine()}, {os.cpu_count()} logical CPUs, "
        f"{platform.system()} {platform.release()}, Python {platform.python_version()}, "
        f"torch {get_package_version('torch')}, "
        f"sentence-transformers {get_package_version('sentence-transformers')}"
    )


def format_score(score: RetrievalScore) -> str:
    """Return top-1 and MRR as one table cell."""
    return f"{score.top1:.2f} / {score.mrr:.2f}"


def format_gap(gap: DistractorGap, pair_count: int) -> str:
    """Return the mean gap and the distractor wins as one table cell."""
    return f"{gap.mean_gap:+.3f} ({gap.distractor_wins}/{pair_count})"


def format_optional(value: float | None, digits: int) -> str:
    """Return a number with this many digits after the point, or "-" when it was not measured."""
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def format_report(results: Sequence[ModelResult], hardware: str, date: str, pair_count: int) -> str:
    """Return the Markdown report: date, hardware and one table row per model."""
    lines = [
        f"# Embedding models on requirement paraphrases, {date}",
        "",
        f"Hardware: {hardware}.",
        f"Data: {PAIRS_PATH} ({pair_count} pairs); every text embedded in the query role.",
        (
            "Retrieval cells: top-1 / MRR. Gap cells: mean (true - distractor) similarity, "
            "then distractor wins out of all pairs."
        ),
        "",
        (
            "| Model | Revision | Size, MB | Load, s | Texts/s | en->he | en->ru | he->en | he->ru "
            "| Gap he (from en) | Gap en (from he) | Gap ru (from he) |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for result in results:
        if result.error is not None:
            lines.append(f"| {result.model_name} | not measured: {result.error} |")
            continue
        assert result.retrieval is not None and result.gaps is not None
        retrieval_cells = [
            format_score(result.retrieval[direction]) for direction in RETRIEVAL_DIRECTIONS
        ]
        gap_cells = [format_gap(result.gaps[language], pair_count) for language in GAP_LANGUAGES]
        lines.append(
            f"| {result.model_name} | {result.revision} | {format_optional(result.size_mb, 0)} "
            f"| {format_optional(result.load_seconds, 1)} "
            f"| {format_optional(result.texts_per_second, 0)} | "
            + " | ".join(retrieval_cells + gap_cells)
            + " |"
        )
    return "\n".join(lines) + "\n"


def make_report_path(now: datetime) -> Path:
    """Return the report path; the UTC time in the name keeps a same-day rerun from overwriting."""
    return RESULTS_DIR / f"embedding_models_{now.strftime('%Y%m%dT%H%M%SZ')}.md"


def seed_torch() -> None:
    """Fix PyTorch's random seed, or stop with the install command when PyTorch is missing."""
    try:
        import torch
    except ImportError:
        raise SystemExit(f"PyTorch is not installed; {INSTALL_HINT}") from None
    # Inference has no sampling; a fixed seed still rules out any random layer setup.
    torch.manual_seed(0)


def main() -> None:
    """Measure the candidate models and write the report."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=list(CANDIDATE_MODELS))
    parser.add_argument("--pairs", type=Path, default=PAIRS_PATH)
    arguments = parser.parse_args()
    config.configure_logging()

    pairs = read_pairs(arguments.pairs)
    # Only local models need PyTorch; a Cloudflare-only run works without the optional group.
    if any(model_name != CLOUDFLARE_MODEL_NAME for model_name in arguments.models):
        seed_torch()

    results = measure_models(arguments.models, pairs)
    now = datetime.now(UTC)
    report = format_report(results, describe_hardware(), now.date().isoformat(), len(pairs))
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = make_report_path(now)
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Written to {report_path}")


if __name__ == "__main__":
    main()
