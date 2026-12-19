"""Local file storage: snapshots and extracted requirements as JSON files under data/.

Layout:
    data/snapshots/<content_hash>/snapshot.json      the Snapshot model
    data/snapshots/<content_hash>/snapshot.md        the same Markdown, for people
    data/snapshots/<content_hash>/requirements/<prompt>__<provider>__<model>.json
                                                     one extraction result
    data/sources/<sha256 of the text>/<file name>    a PRD read from a repository
    data/check_cache/<cache_key>.json                one CheckResult (exact cache, AP-7)
    data/search_queries/<query_key>.json             one requirement's search query (ADR-0025)
    data/webhook_deliveries.jsonl                    the deliveries seen last and their state (AP-7)
    data/pull_request_comments/<host>_<id>_<n>.json  our comment of one PR (ADR-0020)

LocalFileStore implements the SnapshotStore port (application/snapshot_store.py), FileCheckCache
the CheckCache port (application/check_cache.py), FileSearchQueryCache the SearchQueryCache port
(application/search_queries.py), FilePullRequestCommentStore the
PullRequestCommentStore port (application/publisher.py), and FileDeliveryLog keeps the webhook
delivery ids for the entry point; they sit on top of the plain functions below. The Postgres versions
are in postgres.py and postgres_records.py. The copies of repository PRDs stay a plain function:
they have no table (draft decision D-10). data_dir has no default: the caller always says where
the data lives, so a test can never write into the real data/ folder by forgetting it.

Files have one tenant, the local one: tenant_id is not part of a path, and LocalFileStore refuses
any other tenant instead of handing it the local data. Files know no documents either, only
snapshot texts: a document name is not stored, so registered documents (ADR-0017) and the
approval of requirement lists (PRD F-04) need Postgres.
"""

import json
import logging
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import get_args

from prdrift.adapters.storage.delivery_status import (
    STALE_DELIVERY_AFTER,
    DeliveryStatus,
    FinishedDeliveryStatus,
)
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.check_cache import CheckCacheKey
from prdrift.application.publisher import PullRequestComment
from prdrift.application.search_queries import QueryRewrite, SearchQueryKey
from prdrift.application.snapshot_store import (
    DecisionSource,
    DocumentKey,
    DocumentReviewState,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.models import CheckResult, Requirement, RequirementDecision, Snapshot
from prdrift.domain.requirements import validate_stored_requirement
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

DELIVERIES_FILE_NAME = "webhook_deliveries.jsonl"
# GitHub repeats a delivery within minutes or days, so old ids stop mattering. At about 60 bytes
# per line the file stays near 600 KB, small enough to read and rewrite on every delivery.
MAX_SEEN_DELIVERIES = 10_000
DELIVERY_STATUSES: tuple[str, ...] = get_args(DeliveryStatus)
# One lock for the delivery file of the process: the route claims a delivery on the server's
# thread while the background run of another one marks its end from a worker thread.
DELIVERIES_FILE_LOCK = threading.Lock()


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
    # A name of its own for every write: two background checks may save the same file at once,
    # and with one shared .tmp name the second replace() would find the file already gone.
    # Only the random part, not the file name too: Windows limits a whole path to 260 characters.
    temporary_path = path.with_name(f"{uuid.uuid4().hex}.tmp")
    # newline="": the text is stored as given. On Windows the default would turn "\n" into "\r\n",
    # and a PRD that already has "\r\n" would get "\r\r\n", an extra empty line after every line.
    temporary_path.write_text(text, encoding="utf-8", newline="")
    try:
        temporary_path.replace(path)
    except OSError:
        # The text did not get in, so its temporary copy is of no use: do not leave it behind.
        temporary_path.unlink(missing_ok=True)
        raise


def save_snapshot(snapshot: Snapshot, data_dir: Path) -> None:
    """Write snapshot.json and snapshot.md into the snapshot's folder, replacing older copies."""
    snapshot_dir = get_snapshot_dir(snapshot.content_hash, data_dir)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomically(snapshot_dir / "snapshot.json", snapshot.model_dump_json(indent=2))
    write_text_atomically(snapshot_dir / "snapshot.md", snapshot.markdown)


def find_snapshot_by_source_hash(source_hash: str, data_dir: Path) -> Snapshot | None:
    """Return the stored snapshot made from a file with this source_hash, or None."""
    # Reads every stored snapshot: fine for v0 with a few files. A database table with an
    # index on source_hash will replace this scan.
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


def save_source_document(text: str, repository_path: str, data_dir: Path) -> Path:
    """Store a PRD read from a repository under data/sources/ and return the path of the copy."""
    # The folder is named by the content, so the same text is stored once. The name comes from a
    # repository file (untrusted, rule 4): only its last part is used, so it cannot leave the folder.
    source_dir = data_dir / "sources" / compute_sha256(text.encode("utf-8"))
    source_dir.mkdir(parents=True, exist_ok=True)
    source_path = source_dir / make_safe_file_name(PurePosixPath(repository_path).name)
    # The folder name is the hash of the text, so a file already here holds these very bytes.
    # It is never replaced: two PRs that link one PRD save it at the same time, and on Windows
    # a file being replaced cannot be opened, so the other run's read would fail.
    if not source_path.is_file():
        write_text_once(source_path, text)
    return source_path


def write_text_once(path: Path, text: str) -> None:
    """Create the file with the whole text, or keep the file a parallel run created first."""
    temporary_path = path.with_name(f"{uuid.uuid4().hex}.tmp")
    # newline="": the text is stored as given, as in write_text_atomically().
    temporary_path.write_text(text, encoding="utf-8", newline="")
    try:
        # rename() and not replace(): on Windows rename() refuses a path that exists, so a file
        # another run may be reading is left alone. On Linux it swaps the file in one step, and
        # a reader keeps the old copy it opened, so there is no conflict either.
        temporary_path.rename(path)
    except FileExistsError:
        temporary_path.unlink(missing_ok=True)
        logger.info("%s: stored by a parallel run at the same moment", path.name)


@dataclass(frozen=True)
class SeenDelivery:
    """One line of the delivery file: the id, the state of its run and when that state changed."""

    delivery_id: str
    status: DeliveryStatus
    # None only for a line written before the status existed: such a delivery is "done".
    updated_at: datetime | None


def read_seen_delivery(line: str) -> SeenDelivery:
    """Read one line of the delivery file; raise ValueError, KeyError or TypeError if broken."""
    record = json.loads(line)
    # A line without a status was written before the status existed, when an id meant "seen":
    # its run ended long ago, so it counts as done.
    if "status" not in record:
        return SeenDelivery(delivery_id=record["delivery_id"], status="done", updated_at=None)
    status = record["status"]
    if status not in DELIVERY_STATUSES:
        raise ValueError(f"unknown delivery status {status!r}")
    updated_at = datetime.fromisoformat(record["updated_at"])
    # This file writes UTC times only. A time without a zone (a line edited by hand) cannot be
    # compared with "now" in UTC, so the line counts as broken instead of failing the claim.
    if updated_at.tzinfo is None:
        raise ValueError("delivery time without a time zone")
    return SeenDelivery(delivery_id=record["delivery_id"], status=status, updated_at=updated_at)


def read_seen_deliveries(deliveries_path: Path) -> dict[str, SeenDelivery]:
    """Return the recorded deliveries by id, oldest first; skip a broken line with a warning."""
    if not deliveries_path.is_file():
        return {}
    deliveries = {}
    lines = deliveries_path.read_text(encoding="utf-8").splitlines()
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            delivery = read_seen_delivery(line)
        # ValueError: not JSON, or a bad status or time. KeyError: no such field. TypeError: JSON,
        # but not an object.
        except ValueError, KeyError, TypeError:
            # Skipping is safe: at worst one old delivery runs again, and the exact cache then
            # stops it from being paid twice.
            logger.warning("%s: line %d is broken, skipped", deliveries_path, line_number)
            continue
        deliveries[delivery.delivery_id] = delivery
    return deliveries


def write_seen_deliveries(deliveries: dict[str, SeenDelivery], data_dir: Path) -> None:
    """Write the last MAX_SEEN_DELIVERIES deliveries to the delivery file, oldest first."""
    data_dir.mkdir(parents=True, exist_ok=True)
    kept_deliveries = list(deliveries.values())[-MAX_SEEN_DELIVERIES:]
    kept_lines = []
    for delivery in kept_deliveries:
        record = {"delivery_id": delivery.delivery_id, "status": delivery.status}
        if delivery.updated_at is not None:
            record["updated_at"] = delivery.updated_at.isoformat()
        kept_lines.append(json.dumps(record) + "\n")
    write_text_atomically(data_dir / DELIVERIES_FILE_NAME, "".join(kept_lines))


def is_delivery_claimable(delivery: SeenDelivery, now: datetime) -> bool:
    """Say whether a repeat of this delivery may run: its run failed, or it died with a server."""
    if delivery.status == "failed":
        return True
    elif delivery.status == "received":
        # A "received" line always has its time: only old "done" lines have none.
        return delivery.updated_at is not None and delivery.updated_at < now - STALE_DELIVERY_AFTER
    else:
        return False


def save_delivery_status(
    deliveries: dict[str, SeenDelivery], delivery_id: str, status: DeliveryStatus, data_dir: Path
) -> None:
    """Store the delivery with this status and the time now, as the newest line of the file."""
    # pop() first: a changed delivery moves to the end, so the trim by MAX_SEEN_DELIVERIES never
    # drops a delivery whose run is still going.
    deliveries.pop(delivery_id, None)
    deliveries[delivery_id] = SeenDelivery(
        delivery_id=delivery_id, status=status, updated_at=datetime.now(UTC)
    )
    write_seen_deliveries(deliveries, data_dir)


def remember_delivery(delivery_id: str, data_dir: Path) -> bool:
    """Claim a webhook delivery for a run; return False when it is a duplicate (AP-7).

    The same rules as the table: a new id, a "failed" delivery and a stale "received" one are
    claimed; a "done" one and a fresh "received" one are duplicates.
    """
    # The lock makes the read and the write one step: the background run of another delivery
    # writes this file from a worker thread at the same time.
    with DELIVERIES_FILE_LOCK:
        deliveries = read_seen_deliveries(data_dir / DELIVERIES_FILE_NAME)
        seen_delivery = deliveries.get(delivery_id)
        if seen_delivery is not None and not is_delivery_claimable(
            seen_delivery, datetime.now(UTC)
        ):
            return False
        save_delivery_status(deliveries, delivery_id, "received", data_dir)
        return True


def refresh_delivery(delivery_id: str, data_dir: Path) -> None:
    """Set the time of a "received" delivery to now, so it does not go stale while its run lives."""
    with DELIVERIES_FILE_LOCK:
        deliveries = read_seen_deliveries(data_dir / DELIVERIES_FILE_NAME)
        seen_delivery = deliveries.get(delivery_id)
        # A finished delivery keeps its status and time; a missing one was trimmed or is unknown.
        if seen_delivery is None or seen_delivery.status != "received":
            return
        save_delivery_status(deliveries, delivery_id, "received", data_dir)


def finish_delivery(delivery_id: str, status: FinishedDeliveryStatus, data_dir: Path) -> None:
    """Mark the run of a delivery done or failed in the delivery file."""
    with DELIVERIES_FILE_LOCK:
        deliveries = read_seen_deliveries(data_dir / DELIVERIES_FILE_NAME)
        save_delivery_status(deliveries, delivery_id, status, data_dir)


def get_check_cache_path(cache_key: str, data_dir: Path) -> Path:
    """Return the file of one exact-cache entry: <data_dir>/check_cache/<cache_key>.json."""
    return data_dir / "check_cache" / f"{cache_key}.json"


def load_cached_check_result(cache_key: str, data_dir: Path) -> CheckResult | None:
    """Return the stored check for this key, or None when there is none or the file is damaged."""
    cache_path = get_check_cache_path(cache_key, data_dir)
    if not cache_path.is_file():
        return None
    try:
        return CheckResult.model_validate_json(cache_path.read_text(encoding="utf-8"))
    # pydantic's ValidationError and UnicodeDecodeError are both a ValueError.
    except ValueError:
        # Not an error for the run: without this entry the check is made again and overwrites it.
        logger.warning("ignored a damaged check cache file: %s", cache_path)
        return None


def save_cached_check_result(cache_key: str, check_result: CheckResult, data_dir: Path) -> None:
    """Store one finished check under its exact-cache key."""
    cache_path = get_check_cache_path(cache_key, data_dir)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(cache_path, check_result.model_dump_json(indent=2))


def refuse_other_tenant(tenant_id: str) -> None:
    """Raise ValueError for any tenant but the local one: the files keep no tenant apart."""
    # Without this check a second tenant would silently read and overwrite the local data.
    if tenant_id != LOCAL_TENANT_ID:
        raise ValueError(
            f"file storage keeps only the tenant {LOCAL_TENANT_ID!r}, got {tenant_id!r}; "
            "use PRDRIFT_STORAGE=postgres for more tenants"
        )


class LocalFileStore:
    """Snapshots and requirement sets as files under one data folder (the SnapshotStore port)."""

    # Files know no document versions, so there is nothing to decide on: PR checks use the newest
    # list and the comment says that nobody approved it.
    keeps_approvals = False

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def refuse_other_tenant(self, tenant_id: str) -> None:
        """Raise ValueError for any tenant but the local one: the files keep no tenant apart."""
        refuse_other_tenant(tenant_id)

    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        """Return the stored snapshot made from a file with these bytes, or None."""
        self.refuse_other_tenant(tenant_id)
        return find_snapshot_by_source_hash(source_hash, self.data_dir)

    def load_requirements(self, tenant_id: str, key: ExtractionKey) -> list[Requirement] | None:
        """Return the requirements stored for this key, or None if they were never extracted."""
        self.refuse_other_tenant(tenant_id)
        return load_requirements(
            key.content_hash, key.prompt_version, key.provider, key.model, self.data_dir
        )

    def save_ingest_result(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        """Write the snapshot, then the requirement set, each file atomically.

        Two files cannot be written in one step. The snapshot goes first: a crash between the two
        leaves a snapshot without requirements, and the next ingest then extracts them again.
        The files know no document (a folder per snapshot text), so the document is not stored and
        the ids stay as the extraction numbered them: carrying them over needs
        PRDRIFT_STORAGE=postgres. A reused set is written again unchanged, with its anchors
        computed again.
        """
        self.refuse_other_tenant(tenant_id)
        save_snapshot(snapshot, self.data_dir)
        key = requirement_set.key
        save_requirements(
            key.content_hash,
            key.prompt_version,
            key.provider,
            key.model,
            requirement_set.requirements,
            self.data_dir,
        )
        return requirement_set.requirements

    def find_latest_version_number(self, tenant_id: str, document: DocumentKey) -> int | None:
        """Return None: files keep no documents, so there are no versions to number."""
        self.refuse_other_tenant(tenant_id)
        return None

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        """Return None: files keep no documents, so no document has stored sets here."""
        self.refuse_other_tenant(tenant_id)
        logger.warning(
            "file storage keeps no documents, so %r is not found; use PRDRIFT_STORAGE=postgres",
            document.name,
        )
        return None

    def load_document_version(
        self, tenant_id: str, document: DocumentKey, version_number: int
    ) -> DocumentReviewState | None:
        """Return None: files keep no documents, so no version of one is stored here."""
        return self.load_document_review(tenant_id, document)

    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        """Raise ValueError: files keep no decisions."""
        raise ValueError("file storage keeps no approvals; use PRDRIFT_STORAGE=postgres")

    # Not part of the port: the webhook flow gets it as a plain function (a bound method).
    def save_source_document(self, text: str, repository_path: str) -> Path:
        """Store a PRD read from a repository and return the path of the copy."""
        return save_source_document(text, repository_path, self.data_dir)


class FileCheckCache:
    """The exact cache as one JSON file per key under data/check_cache/ (the CheckCache port)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def load_check_result(self, tenant_id: str, key: CheckCacheKey) -> CheckResult | None:
        """Return the stored check for this key, or None."""
        refuse_other_tenant(tenant_id)
        return load_cached_check_result(key.cache_key, self.data_dir)

    def save_check_result(
        self, tenant_id: str, key: CheckCacheKey, check_result: CheckResult
    ) -> None:
        """Store one finished check under its key; a full disk raises StorageWriteError."""
        refuse_other_tenant(tenant_id)
        try:
            save_cached_check_result(key.cache_key, check_result, self.data_dir)
        except OSError as error:
            raise StorageWriteError(
                f"cannot write the check cache entry {key.cache_key}"
            ) from error


class FileSearchQueryCache:
    """The search queries as one JSON file per key under data/search_queries/ (SearchQueryCache)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def get_path(self, key: SearchQueryKey) -> Path:
        """Return the file of one entry: <data_dir>/search_queries/<query_key>.json."""
        return self.data_dir / "search_queries" / f"{key.query_key}.json"

    def load_query_rewrite(self, tenant_id: str, key: SearchQueryKey) -> QueryRewrite | None:
        """Return the stored rewrite for this key, or None when there is none or it is damaged."""
        refuse_other_tenant(tenant_id)
        path = self.get_path(key)
        if not path.is_file():
            return None
        try:
            return QueryRewrite.model_validate_json(path.read_text(encoding="utf-8"))
        # pydantic's ValidationError and UnicodeDecodeError are both a ValueError.
        except ValueError:
            # Not an error for the run: the rewrite is made again and overwrites the file.
            logger.warning("ignored a damaged search query file: %s", path)
            return None

    def save_query_rewrite(
        self, tenant_id: str, key: SearchQueryKey, query_rewrite: QueryRewrite
    ) -> None:
        """Store one rewrite under its key; a full disk raises StorageWriteError."""
        refuse_other_tenant(tenant_id)
        path = self.get_path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomically(path, query_rewrite.model_dump_json(indent=2))
        except OSError as error:
            raise StorageWriteError(f"cannot write the search query {key.query_key}") from error


class FileDeliveryLog:
    """The webhook deliveries seen last and their state, in data/webhook_deliveries.jsonl."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        """Claim the delivery for a run; return False when it is a duplicate (AP-7).

        The file keeps the id and the state of its run: event and action are for the table. A
        file that cannot be read or written raises StorageWriteError.
        """
        refuse_other_tenant(tenant_id)
        try:
            return remember_delivery(delivery_id, self.data_dir)
        except OSError as error:
            raise StorageWriteError(f"cannot claim the delivery {delivery_id}") from error

    def refresh_delivery(self, tenant_id: str, *, delivery_id: str) -> None:
        """Keep a "received" delivery fresh; a failed write raises StorageWriteError."""
        refuse_other_tenant(tenant_id)
        try:
            refresh_delivery(delivery_id, self.data_dir)
        except OSError as error:
            raise StorageWriteError(f"cannot refresh the delivery {delivery_id}") from error

    def finish_delivery(
        self, tenant_id: str, *, delivery_id: str, status: FinishedDeliveryStatus
    ) -> None:
        """Mark the delivery's run done or failed; a failed write raises StorageWriteError."""
        refuse_other_tenant(tenant_id)
        try:
            finish_delivery(delivery_id, status, self.data_dir)
        except OSError as error:
            raise StorageWriteError(f"cannot mark the delivery {delivery_id} {status}") from error

    def delete_old_deliveries(self) -> int:
        """Delete nothing and return 0: the file keeps the last MAX_SEEN_DELIVERIES ids instead."""
        return 0


def get_pull_request_comment_path(repository: RepositoryKey, number: int, data_dir: Path) -> Path:
    """Return the file of one PR's comment: <data_dir>/pull_request_comments/<host>_<id>_<n>.json."""
    # The host id, not the name: it stays the same when the repository is renamed.
    file_name = f"{repository.host}_{repository.external_id}_{number}.json"
    return data_dir / "pull_request_comments" / file_name


class FilePullRequestCommentStore:
    """Our comment of each PR as one JSON file per PR (the PullRequestCommentStore port)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def load_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int
    ) -> PullRequestComment | None:
        """Return the stored comment of this PR, or None when there is none or it is damaged."""
        refuse_other_tenant(tenant_id)
        comment_path = get_pull_request_comment_path(repository, number, self.data_dir)
        if not comment_path.is_file():
            return None
        try:
            stored_fields = json.loads(comment_path.read_text(encoding="utf-8"))
            return PullRequestComment(**stored_fields)
        # A damaged file is not an error for the run: the publisher then searches for our comment.
        # JSONDecodeError and UnicodeDecodeError are a ValueError; wrong fields give a TypeError.
        except ValueError, TypeError:
            logger.warning("ignored a damaged PR comment file: %s", comment_path)
            return None

    def save_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int, comment: PullRequestComment
    ) -> None:
        """Write the PR's file, replacing the comment stored before; StorageWriteError if not."""
        refuse_other_tenant(tenant_id)
        comment_path = get_pull_request_comment_path(repository, number, self.data_dir)
        try:
            comment_path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomically(comment_path, json.dumps(asdict(comment), indent=2))
        except OSError as error:
            raise StorageWriteError(f"cannot write {comment_path}") from error
