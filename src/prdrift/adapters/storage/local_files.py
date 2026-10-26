"""Local file storage: snapshots and extracted requirements as JSON files under data/.

Layout:
    data/snapshots/<content_hash>/snapshot.json      the Snapshot model
    data/snapshots/<content_hash>/snapshot.md        the same Markdown, for people
    data/snapshots/<content_hash>/requirements/<prompt>__<provider>__<model>.json
                                                     one extraction result

Plain functions, no storage interface: there is only one implementation until S3 at week 20 (AP-3).
data_dir has no default: the caller always says where the data lives, so a test can never write
into the real data/ folder by forgetting it.
"""

import json
import logging
from pathlib import Path

from prdrift.domain.models import Requirement, Snapshot
from prdrift.domain.requirements import validate_stored_requirement

logger = logging.getLogger(__name__)


def get_snapshot_dir(content_hash: str, data_dir: Path) -> Path:
    """Return the folder of one snapshot: <data_dir>/snapshots/<content_hash>."""
    return data_dir / "snapshots" / content_hash


def make_safe_file_name(name: str) -> str:
    """Replace ":" and "/" (not allowed in Windows file names) with "-": "gemma4:cloud" → "gemma4-cloud"."""
    return name.replace(":", "-").replace("/", "-")


def get_requirements_path(
    content_hash: str, prompt_version: str, provider: str, model: str, data_dir: Path
) -> Path:
    """Return the requirements file for one (snapshot, prompt version, provider, model) cache key."""
    file_name = f"{prompt_version}__{provider}__{make_safe_file_name(model)}.json"
    return get_snapshot_dir(content_hash, data_dir) / "requirements" / file_name


def write_text_atomically(path: Path, text: str) -> None:
    """Write the file so that it holds either the old or the new text, never half of it.

    The text goes into a temporary file in the same folder first, and replace() then swaps it in
    as one step. A crash in between leaves a stray .tmp file, not a broken JSON file.
    """
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text(text, encoding="utf-8")
    temporary_path.replace(path)


def save_snapshot(snapshot: Snapshot, data_dir: Path) -> None:
    """Write snapshot.json and snapshot.md into the snapshot's folder, replacing older copies."""
    snapshot_dir = get_snapshot_dir(snapshot.content_hash, data_dir)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomically(snapshot_dir / "snapshot.json", snapshot.model_dump_json(indent=2))
    write_text_atomically(snapshot_dir / "snapshot.md", snapshot.markdown)


def find_snapshot_by_source_hash(source_hash: str, data_dir: Path) -> Snapshot | None:
    """Return the stored snapshot made from a file with this source_hash, or None."""
    # Reads every stored snapshot: fine for v0 with a few files. At week 7 a database table with an
    # index on source_hash replaces this scan.
    for snapshot_path in sorted(data_dir.glob("snapshots/*/snapshot.json")):
        try:
            snapshot = Snapshot.model_validate_json(snapshot_path.read_text(encoding="utf-8"))
        # pydantic's ValidationError is a ValueError, so this also covers broken JSON.
        except ValueError:
            # One damaged file must not stop the ingest of every other document. Skipping it is
            # free: a snapshot is rebuilt from its source file without an LLM call, and
            # save_snapshot() then writes over the damaged copy.
            logger.warning("skipped a damaged snapshot file: %s", snapshot_path)
            continue
        if snapshot.source_hash == source_hash:
            return snapshot
    return None


def save_requirements(
    content_hash: str,
    prompt_version: str,
    provider: str,
    model: str,
    requirements: list[Requirement],
    data_dir: Path,
) -> None:
    """Write the requirements extracted from one snapshot with one prompt version, provider and model."""
    requirements_path = get_requirements_path(
        content_hash, prompt_version, provider, model, data_dir
    )
    requirements_path.parent.mkdir(parents=True, exist_ok=True)
    items = [requirement.model_dump() for requirement in requirements]
    # ensure_ascii=False keeps Cyrillic and Hebrew readable in the file instead of \u codes.
    write_text_atomically(requirements_path, json.dumps(items, indent=2, ensure_ascii=False))


def load_requirements(
    content_hash: str, prompt_version: str, provider: str, model: str, data_dir: Path
) -> list[Requirement] | None:
    """Return the stored requirements for this cache key, or None if they were never extracted."""
    requirements_path = get_requirements_path(
        content_hash, prompt_version, provider, model, data_dir
    )
    if not requirements_path.is_file():
        return None
    try:
        items = json.loads(requirements_path.read_text(encoding="utf-8"))
        # Files from prompts v1-v4 have no quote_key; it is computed on load instead of a new
        # extraction.
        return [validate_stored_requirement(item) for item in items]
    except ValueError as error:
        # Not skipped like a damaged snapshot: a new extraction is a paid LLM call, so the user
        # decides. Without this message the CLI would blame the model's answer.
        raise ValueError(
            f"Stored requirements file is damaged or in an old format: {requirements_path}; "
            "delete it to extract the requirements again"
        ) from error
