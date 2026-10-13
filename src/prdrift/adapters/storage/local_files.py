"""Local file storage: snapshots and extracted requirements as JSON files under data/.

Layout:
    data/snapshots/<content_hash>/snapshot.json      the Snapshot model
    data/snapshots/<content_hash>/snapshot.md        the same Markdown, for people
    data/snapshots/<content_hash>/requirements/<prompt>__<provider>__<model>.json
                                                     one extraction result

Plain functions, no storage interface: there is only one implementation until S3 at week 20 (AP-3).
"""

import json
from pathlib import Path

from prdrift.domain.models import Requirement, Snapshot

# Repo root: this file is src/prdrift/adapters/storage/, so go up 4 more folders.
REPO_ROOT = Path(__file__).parents[4]
# Generated data, git-ignored. Tests pass their own data_dir (pytest's tmp_path).
DATA_DIR = REPO_ROOT / "data"


def get_snapshot_dir(content_hash: str, data_dir: Path = DATA_DIR) -> Path:
    """Return the folder of one snapshot: <data_dir>/snapshots/<content_hash>."""
    return data_dir / "snapshots" / content_hash


def make_safe_file_name(name: str) -> str:
    """Replace ":" and "/" (not allowed in Windows file names) with "-": "gemma4:cloud" → "gemma4-cloud"."""
    return name.replace(":", "-").replace("/", "-")


def get_requirements_path(
    content_hash: str, prompt_version: str, provider: str, model: str, data_dir: Path = DATA_DIR
) -> Path:
    """Return the requirements file for one (snapshot, prompt version, provider, model) cache key."""
    file_name = f"{prompt_version}__{provider}__{make_safe_file_name(model)}.json"
    return get_snapshot_dir(content_hash, data_dir) / "requirements" / file_name


def save_snapshot(snapshot: Snapshot, data_dir: Path = DATA_DIR) -> None:
    """Write snapshot.json and snapshot.md into the snapshot's folder, replacing older copies."""
    snapshot_dir = get_snapshot_dir(snapshot.content_hash, data_dir)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    (snapshot_dir / "snapshot.json").write_text(
        snapshot.model_dump_json(indent=2), encoding="utf-8"
    )
    (snapshot_dir / "snapshot.md").write_text(snapshot.markdown, encoding="utf-8")


def find_snapshot_by_source_hash(source_hash: str, data_dir: Path = DATA_DIR) -> Snapshot | None:
    """Return the stored snapshot made from a file with this source_hash, or None."""
    # Reads every stored snapshot: fine for v0 with a few files. At week 7 a database table with an
    # index on source_hash replaces this scan.
    for snapshot_path in sorted(data_dir.glob("snapshots/*/snapshot.json")):
        snapshot = Snapshot.model_validate_json(snapshot_path.read_text(encoding="utf-8"))
        if snapshot.source_hash == source_hash:
            return snapshot
    return None


def save_requirements(
    content_hash: str,
    prompt_version: str,
    provider: str,
    model: str,
    requirements: list[Requirement],
    data_dir: Path = DATA_DIR,
) -> None:
    """Write the requirements extracted from one snapshot with one prompt version, provider and model."""
    requirements_path = get_requirements_path(
        content_hash, prompt_version, provider, model, data_dir
    )
    requirements_path.parent.mkdir(parents=True, exist_ok=True)
    items = [requirement.model_dump() for requirement in requirements]
    # ensure_ascii=False keeps Cyrillic and Hebrew readable in the file instead of \u codes.
    requirements_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def load_requirements(
    content_hash: str, prompt_version: str, provider: str, model: str, data_dir: Path = DATA_DIR
) -> list[Requirement] | None:
    """Return the stored requirements for this cache key, or None if they were never extracted."""
    requirements_path = get_requirements_path(
        content_hash, prompt_version, provider, model, data_dir
    )
    if not requirements_path.is_file():
        return None
    items = json.loads(requirements_path.read_text(encoding="utf-8"))
    return [Requirement.model_validate(item) for item in items]
