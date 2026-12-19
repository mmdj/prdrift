import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from prdrift.adapters.storage import local_files
from prdrift.adapters.storage.delivery_status import DELIVERY_HEARTBEAT, STALE_DELIVERY_AFTER
from prdrift.adapters.storage.local_files import (
    FileCheckCache,
    FileDeliveryLog,
    FilePullRequestCommentStore,
    FileSearchQueryCache,
    LocalFileStore,
    find_snapshot_by_source_hash,
    finish_delivery,
    get_check_cache_path,
    get_pull_request_comment_path,
    get_requirements_path,
    get_snapshot_dir,
    load_cached_check_result,
    load_requirements,
    read_seen_deliveries,
    refresh_delivery,
    remember_delivery,
    save_cached_check_result,
    save_requirements,
    save_snapshot,
    save_source_document,
    write_text_atomically,
    write_text_once,
)
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.check_cache import make_check_cache_key
from prdrift.application.publisher import PullRequestComment
from prdrift.application.search_queries import QueryRewrite, make_search_query_key
from prdrift.application.snapshot_store import (
    DocumentKey,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.models import CheckResult, RequirementStatus, Snapshot
from tests.fakes import make_requirement

CACHE_KEY = ("v5", "ollama", "gemma4:cloud")
DOCUMENT = DocumentKey(name="prd.md")


def make_snapshot(source_hash: str = "a" * 64, content_hash: str = "b" * 64) -> Snapshot:
    return Snapshot(
        source_kind="markdown",
        source_name="prd.md",
        source_hash=source_hash,
        content_hash=content_hash,
        markdown="# Discounts\n",
        anchors=(),
        comments=(),
    )


def test_saved_snapshot_is_found_and_leaves_no_temporary_file(tmp_path):
    snapshot = make_snapshot()

    save_snapshot(snapshot, tmp_path)

    assert find_snapshot_by_source_hash(snapshot.source_hash, tmp_path) == snapshot
    assert list(tmp_path.rglob("*.tmp")) == []


def test_damaged_snapshot_file_is_skipped_with_a_warning(tmp_path, caplog):
    snapshot = make_snapshot()
    save_snapshot(snapshot, tmp_path)
    # A file cut in the middle of writing, from another document. "0..." sorts before "b...",
    # so the search reads the damaged file first.
    damaged_dir = get_snapshot_dir("0" * 64, tmp_path)
    damaged_dir.mkdir(parents=True)
    (damaged_dir / "snapshot.json").write_text('{"source_kind": "docx", "sour', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        found = find_snapshot_by_source_hash(snapshot.source_hash, tmp_path)

    assert found == snapshot
    assert "skipped a damaged snapshot file" in caplog.text


def test_saved_requirements_are_loaded_back(tmp_path):
    requirements = [make_requirement(quote="Orders of 100 or more get a 10% discount.")]

    save_requirements("b" * 64, *CACHE_KEY, requirements, tmp_path)

    assert load_requirements("b" * 64, *CACHE_KEY, tmp_path) == requirements
    assert list(tmp_path.rglob("*.tmp")) == []


def test_damaged_requirements_file_names_the_file_instead_of_blaming_the_model(tmp_path):
    requirements_path = get_requirements_path("b" * 64, *CACHE_KEY, tmp_path)
    requirements_path.parent.mkdir(parents=True)
    requirements_path.write_text('[{"req_id": "REQ-001", "te', encoding="utf-8")

    with pytest.raises(ValueError, match="Stored requirements file is damaged") as error_info:
        load_requirements("b" * 64, *CACHE_KEY, tmp_path)

    assert str(requirements_path) in str(error_info.value)


def test_atomic_write_keeps_line_endings_as_given(tmp_path):
    path = tmp_path / "file.md"

    write_text_atomically(path, "one\r\ntwo\n")

    # Without newline="" Windows would store "one\r\r\ntwo\r\n".
    assert path.read_bytes() == b"one\r\ntwo\n"


def test_each_atomic_write_uses_a_temporary_file_of_its_own(tmp_path, monkeypatch):
    temporary_names = []
    original_replace = Path.replace

    def record_and_replace(self, target):
        temporary_names.append(self.name)
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", record_and_replace)
    path = tmp_path / "file.json"

    write_text_atomically(path, "one")
    write_text_atomically(path, "two")

    # With one shared name, two background checks would take each other's temporary file.
    assert len(set(temporary_names)) == 2
    assert path.read_text(encoding="utf-8") == "two"


def test_source_document_is_stored_by_content_under_its_own_file_name(tmp_path):
    source_path = save_source_document("# PRD\n", "docs/pricing.md", tmp_path)

    assert source_path.name == "pricing.md"
    assert source_path.parent.parent == tmp_path / "sources"
    assert source_path.read_text(encoding="utf-8") == "# PRD\n"


def test_source_document_uses_only_the_last_part_of_the_path(tmp_path):
    source_path = save_source_document("# PRD\n", "../../outside/evil.md", tmp_path)

    assert source_path.parent.parent == tmp_path / "sources"


def read_delivery_statuses(data_dir: Path) -> dict[str, str]:
    deliveries = read_seen_deliveries(data_dir / local_files.DELIVERIES_FILE_NAME)
    return {delivery_id: delivery.status for delivery_id, delivery in deliveries.items()}


def write_delivery_line(data_dir: Path, status: str, age: timedelta) -> None:
    updated_at = datetime.now(UTC) - age
    line = {"delivery_id": "delivery-1", "status": status, "updated_at": updated_at.isoformat()}
    (data_dir / local_files.DELIVERIES_FILE_NAME).write_text(
        json.dumps(line) + "\n", encoding="utf-8"
    )


def test_a_first_delivery_is_claimed_as_received(tmp_path):
    assert remember_delivery("delivery-1", tmp_path) is True

    assert read_delivery_statuses(tmp_path) == {"delivery-1": "received"}


def test_a_repeat_of_a_done_delivery_is_a_duplicate(tmp_path):
    remember_delivery("delivery-1", tmp_path)
    finish_delivery("delivery-1", "done", tmp_path)

    assert remember_delivery("delivery-1", tmp_path) is False
    assert remember_delivery("delivery-2", tmp_path) is True


def test_a_repeat_of_a_fresh_received_delivery_is_a_duplicate(tmp_path):
    # Its run is still going: a second run now would only wait for the PR lock.
    remember_delivery("delivery-1", tmp_path)

    assert remember_delivery("delivery-1", tmp_path) is False


def test_a_repeat_of_a_stale_received_delivery_runs_again(tmp_path):
    # The server died during the run: the line stayed "received" for longer than the limit.
    write_delivery_line(tmp_path, "received", STALE_DELIVERY_AFTER + timedelta(minutes=1))

    assert remember_delivery("delivery-1", tmp_path) is True
    # Claimed again, so the time is new and a third copy is a duplicate.
    assert remember_delivery("delivery-1", tmp_path) is False


def test_a_received_delivery_just_under_the_limit_is_still_a_duplicate(tmp_path):
    write_delivery_line(tmp_path, "received", STALE_DELIVERY_AFTER - timedelta(minutes=1))

    assert remember_delivery("delivery-1", tmp_path) is False


def test_a_stale_delivery_is_claimed_by_exactly_one_of_two_threads(tmp_path):
    write_delivery_line(tmp_path, "received", STALE_DELIVERY_AFTER + timedelta(minutes=1))
    start_together = threading.Barrier(2)

    def claim() -> bool:
        start_together.wait()
        return remember_delivery("delivery-1", tmp_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: claim(), range(2)))

    assert sorted(results) == [False, True]


def test_a_repeat_of_a_failed_delivery_runs_again(tmp_path):
    remember_delivery("delivery-1", tmp_path)
    finish_delivery("delivery-1", "failed", tmp_path)

    assert remember_delivery("delivery-1", tmp_path) is True
    assert read_delivery_statuses(tmp_path) == {"delivery-1": "received"}


def test_an_old_line_without_a_status_counts_as_done(tmp_path):
    # Written before the status existed: an id then meant "seen", and its run ended long ago.
    deliveries_path = tmp_path / local_files.DELIVERIES_FILE_NAME
    deliveries_path.write_text('{"delivery_id": "delivery-1"}\n', encoding="utf-8")

    assert remember_delivery("delivery-1", tmp_path) is False
    assert read_delivery_statuses(tmp_path) == {"delivery-1": "done"}


def test_only_the_last_deliveries_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(local_files, "MAX_SEEN_DELIVERIES", 3)

    for number in range(5):
        remember_delivery(f"delivery-{number}", tmp_path)

    assert list(read_delivery_statuses(tmp_path)) == ["delivery-2", "delivery-3", "delivery-4"]
    # The oldest id was dropped, so it counts as new again.
    assert remember_delivery("delivery-0", tmp_path) is True


def test_a_finished_delivery_moves_to_the_end_and_is_kept_longest(tmp_path, monkeypatch):
    monkeypatch.setattr(local_files, "MAX_SEEN_DELIVERIES", 3)
    for number in range(3):
        remember_delivery(f"delivery-{number}", tmp_path)

    finish_delivery("delivery-0", "done", tmp_path)
    remember_delivery("delivery-3", tmp_path)

    assert list(read_delivery_statuses(tmp_path)) == ["delivery-2", "delivery-0", "delivery-3"]


def test_a_broken_delivery_line_is_skipped_with_a_warning(tmp_path, caplog):
    deliveries_path = tmp_path / local_files.DELIVERIES_FILE_NAME
    deliveries_path.write_text(
        '{"delivery_id": "a"}\nnot json\n5\n{"x": 1}\n'
        '{"delivery_id": "b", "status": "lost", "updated_at": "2026-11-25T10:00:00+00:00"}\n'
        '{"delivery_id": "c", "status": "received", "updated_at": "yesterday"}\n',
        encoding="utf-8",
    )

    assert read_delivery_statuses(tmp_path) == {"a": "done"}
    assert caplog.text.count("is broken, skipped") == 5


def make_check_result() -> CheckResult:
    return CheckResult(
        statuses=[RequirementStatus(req_id="REQ-001", status="DONE", reason="Yes.")],
        undocumented_behaviour=["Adds a logo."],
    )


def test_check_result_comes_back_from_the_cache_unchanged(tmp_path):
    save_cached_check_result("key", make_check_result(), tmp_path)

    assert load_cached_check_result("key", tmp_path) == make_check_result()


def test_unknown_cache_key_gives_none(tmp_path):
    assert load_cached_check_result("no-such-key", tmp_path) is None


@pytest.mark.parametrize("content", [b"{ not json", b'{"statuses": 5}', b"\xff\xfe"])
def test_damaged_cache_file_gives_none_and_a_warning(tmp_path, caplog, content):
    save_cached_check_result("key", make_check_result(), tmp_path)
    get_check_cache_path("key", tmp_path).write_bytes(content)

    assert load_cached_check_result("key", tmp_path) is None
    assert "ignored a damaged check cache file" in caplog.text


def make_key(snapshot: Snapshot) -> ExtractionKey:
    return ExtractionKey(
        content_hash=snapshot.content_hash,
        prompt_version="v5",
        provider="ollama",
        model="gemma4:cloud",
    )


def test_local_file_store_round_trip_uses_the_same_files_as_the_functions(tmp_path):
    store = LocalFileStore(tmp_path)
    snapshot = make_snapshot()
    key = make_key(snapshot)
    requirements = [make_requirement()]

    stored = store.save_ingest_result(
        "local", DOCUMENT, snapshot, RequirementSet(key=key, requirements=requirements)
    )

    assert stored == requirements
    assert store.find_snapshot_by_source_hash("local", snapshot.source_hash) == snapshot
    assert store.load_requirements("local", key) == requirements
    # The same layout as before the store existed, so data/ from older runs is still reused.
    assert get_requirements_path(snapshot.content_hash, *CACHE_KEY, tmp_path).is_file()


def test_local_file_store_finds_no_document_review(tmp_path, caplog):
    # Files keep no document names: a "document:" entry needs Postgres, and the log says so.
    store = LocalFileStore(tmp_path)
    snapshot = make_snapshot()
    requirement_set = RequirementSet(key=make_key(snapshot), requirements=[make_requirement()])
    store.save_ingest_result("local", DocumentKey(name="pricing"), snapshot, requirement_set)

    with caplog.at_level(logging.WARNING):
        assert store.load_document_review("local", DocumentKey(name="pricing")) is None
    assert "PRDRIFT_STORAGE=postgres" in caplog.text


def test_local_file_store_keeps_no_decisions(tmp_path):
    store = LocalFileStore(tmp_path)

    assert store.keeps_approvals is False
    with pytest.raises(ValueError, match="file storage keeps no approvals"):
        store.save_requirement_decisions("local", 1, [], "pm-alice", "cli")


@pytest.mark.parametrize(
    "call_store",
    [
        lambda store, snapshot, key: store.find_snapshot_by_source_hash(
            "other", snapshot.source_hash
        ),
        lambda store, snapshot, key: store.load_requirements("other", key),
        lambda store, snapshot, key: store.save_ingest_result(
            "other", DOCUMENT, snapshot, RequirementSet(key=key, requirements=[])
        ),
        lambda store, snapshot, key: store.load_document_review("other", DOCUMENT),
    ],
    ids=["find", "load", "save", "load registered"],
)
def test_local_file_store_refuses_another_tenant(tmp_path, call_store):
    store = LocalFileStore(tmp_path)
    snapshot = make_snapshot()
    key = make_key(snapshot)
    store.save_ingest_result(
        "local", DOCUMENT, snapshot, RequirementSet(key=key, requirements=[make_requirement()])
    )

    with pytest.raises(ValueError, match="file storage keeps only the tenant 'local', got 'other'"):
        call_store(store, snapshot, key)


def make_cache_key():
    return make_check_cache_key(
        tenant_id="local",
        content_hash="c" * 64,
        requirements=[make_requirement()],
        diff="+ a line",
        extraction_prompt_version="v5",
        check_prompt_version="v2",
        provider="groq",
        model="llama",
    )


def test_file_check_cache_keeps_one_file_per_key(tmp_path):
    cache = FileCheckCache(tmp_path)
    key = make_cache_key()

    cache.save_check_result("local", key, make_check_result())

    assert cache.load_check_result("local", key) == make_check_result()
    assert get_check_cache_path(key.cache_key, tmp_path).is_file()


def test_file_check_cache_refuses_another_tenant(tmp_path):
    with pytest.raises(ValueError, match="file storage keeps only the tenant 'local'"):
        FileCheckCache(tmp_path).load_check_result("other", make_cache_key())


def test_file_check_cache_turns_a_failed_write_into_the_storage_error(tmp_path):
    # A file where the cache folder should be: creating the folder fails with an OSError.
    (tmp_path / "check_cache").write_text("not a folder", encoding="utf-8")

    with pytest.raises(StorageWriteError, match="cannot write the check cache entry"):
        FileCheckCache(tmp_path).save_check_result("local", make_cache_key(), make_check_result())


def test_file_delivery_log_says_false_for_a_repeated_delivery(tmp_path):
    delivery_log = FileDeliveryLog(tmp_path)

    first = delivery_log.remember_delivery(
        "local", delivery_id="delivery-1", event="pull_request", action="opened"
    )
    second = delivery_log.remember_delivery(
        "local", delivery_id="delivery-1", event="pull_request", action="opened"
    )

    assert (first, second) == (True, False)
    assert delivery_log.delete_old_deliveries() == 0


def test_file_delivery_log_marks_a_failed_run_so_a_repeat_runs_again(tmp_path):
    delivery_log = FileDeliveryLog(tmp_path)
    delivery_log.remember_delivery(
        "local", delivery_id="delivery-1", event="pull_request", action="opened"
    )

    delivery_log.finish_delivery("local", delivery_id="delivery-1", status="failed")

    assert delivery_log.remember_delivery(
        "local", delivery_id="delivery-1", event="pull_request", action="opened"
    )


def test_file_delivery_log_turns_a_failed_write_into_the_storage_error(tmp_path):
    # A folder where the delivery file should be: writing the file fails with an OSError.
    (tmp_path / local_files.DELIVERIES_FILE_NAME).mkdir()

    with pytest.raises(StorageWriteError, match="cannot mark the delivery delivery-1 done"):
        FileDeliveryLog(tmp_path).finish_delivery("local", delivery_id="delivery-1", status="done")


def test_file_delivery_log_turns_a_failed_claim_into_the_storage_error(tmp_path):
    # The route answers 503 for this error; a bare OSError would be a 500 with a traceback.
    (tmp_path / local_files.DELIVERIES_FILE_NAME).mkdir()

    with pytest.raises(StorageWriteError, match="cannot claim the delivery delivery-1"):
        FileDeliveryLog(tmp_path).remember_delivery(
            "local", delivery_id="delivery-1", event="pull_request", action="opened"
        )


def test_a_delivery_time_without_a_time_zone_is_a_broken_line(tmp_path, caplog):
    # A line edited by hand: without the check the claim compared naive and aware times and
    # raised TypeError on every redelivery of this id.
    naive_time = (datetime.now(UTC) - timedelta(hours=1)).replace(tzinfo=None)
    line = {"delivery_id": "delivery-1", "status": "received", "updated_at": naive_time.isoformat()}
    (tmp_path / local_files.DELIVERIES_FILE_NAME).write_text(
        json.dumps(line) + "\n", encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING):
        is_claimed = remember_delivery("delivery-1", tmp_path)

    assert is_claimed is True
    assert "line 1 is broken, skipped" in caplog.text


def test_a_refreshed_received_delivery_is_not_stale(tmp_path):
    # A live run waiting for a lock: its heartbeat keeps a redelivery from running it twice.
    write_delivery_line(tmp_path, "received", STALE_DELIVERY_AFTER + timedelta(minutes=1))

    refresh_delivery("delivery-1", tmp_path)

    assert remember_delivery("delivery-1", tmp_path) is False
    assert read_delivery_statuses(tmp_path) == {"delivery-1": "received"}


def test_a_refresh_keeps_a_finished_delivery_as_it_is(tmp_path):
    write_delivery_line(tmp_path, "failed", timedelta(minutes=1))

    refresh_delivery("delivery-1", tmp_path)
    refresh_delivery("unknown-delivery", tmp_path)

    assert read_delivery_statuses(tmp_path) == {"delivery-1": "failed"}


def test_the_heartbeat_comes_several_times_before_a_delivery_goes_stale():
    # A single late refresh must not make a live run look dead.
    assert DELIVERY_HEARTBEAT * 2 < STALE_DELIVERY_AFTER


def test_a_stored_source_document_is_not_written_again(tmp_path, monkeypatch):
    first_path = save_source_document("# PRD\n", "docs/pricing.md", tmp_path)

    def refuse_to_write(path, text):
        raise AssertionError("the same PRD copy must not be written twice")

    monkeypatch.setattr(local_files, "write_text_atomically", refuse_to_write)
    # Another PR links the same file: the folder name is the hash, so the bytes are the same.
    second_path = save_source_document("# PRD\n", "docs/pricing.md", tmp_path)

    assert second_path == first_path
    assert second_path.read_text(encoding="utf-8") == "# PRD\n"


def test_a_source_document_written_by_a_parallel_run_is_kept(tmp_path, monkeypatch, caplog):
    source_path = save_source_document("# PRD\n", "docs/pricing.md", tmp_path)

    def lose_the_race(self, target):
        # What Windows says when the other run created the file between the check and rename().
        raise FileExistsError(183, "Cannot create a file when that file already exists")

    monkeypatch.setattr(Path, "rename", lose_the_race)
    with caplog.at_level(logging.INFO):
        write_text_once(source_path, "# PRD\n")

    assert source_path.read_text(encoding="utf-8") == "# PRD\n"
    # Only the copy itself: the temporary file of the run that lost is removed.
    assert list(source_path.parent.iterdir()) == [source_path]
    assert "pricing.md: stored by a parallel run at the same moment" in caplog.text


def test_a_failed_replace_leaves_no_temporary_file(tmp_path, monkeypatch):
    def fail_to_replace(self, target):
        raise PermissionError(13, "Permission denied", str(target))

    monkeypatch.setattr(Path, "replace", fail_to_replace)

    with pytest.raises(PermissionError):
        write_text_atomically(tmp_path / "file.json", "one")

    assert list(tmp_path.iterdir()) == []


SANDBOX_REPOSITORY = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/shop")
STORED_COMMENT = PullRequestComment(comment_id=555, node_id="IC_555", result_fingerprint="f" * 64)


def test_a_stored_pull_request_comment_is_loaded_back(tmp_path):
    store = FilePullRequestCommentStore(tmp_path)

    store.save_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7, STORED_COMMENT)

    assert store.load_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7) == STORED_COMMENT
    # Another PR of the same repository has no comment yet.
    assert store.load_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 8) is None


def test_a_newer_comment_replaces_the_stored_one(tmp_path):
    store = FilePullRequestCommentStore(tmp_path)
    newer_comment = PullRequestComment(
        comment_id=999, node_id="IC_999", result_fingerprint="e" * 64
    )

    store.save_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7, STORED_COMMENT)
    store.save_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7, newer_comment)

    assert store.load_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7) == newer_comment


def test_a_renamed_repository_keeps_its_comment(tmp_path):
    store = FilePullRequestCommentStore(tmp_path)
    renamed = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/store")

    store.save_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7, STORED_COMMENT)

    assert store.load_comment(LOCAL_TENANT_ID, renamed, 7) == STORED_COMMENT


@pytest.mark.parametrize("damaged_text", ["{not json", '{"comment_id": 1}'])
def test_a_damaged_comment_file_is_a_logged_miss(tmp_path, caplog, damaged_text):
    store = FilePullRequestCommentStore(tmp_path)
    comment_path = get_pull_request_comment_path(SANDBOX_REPOSITORY, 7, tmp_path)
    comment_path.parent.mkdir(parents=True)
    comment_path.write_text(damaged_text, encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        assert store.load_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7) is None

    assert "damaged PR comment file" in caplog.text


def test_the_comment_store_refuses_another_tenant(tmp_path):
    store = FilePullRequestCommentStore(tmp_path)

    with pytest.raises(ValueError, match="tenant"):
        store.save_comment("other-company", SANDBOX_REPOSITORY, 7, STORED_COMMENT)


def test_a_comment_that_cannot_be_written_raises_the_storage_error(tmp_path):
    # A file where the folder should be: mkdir() fails as on a read-only disk.
    (tmp_path / "pull_request_comments").write_text("", encoding="utf-8")
    store = FilePullRequestCommentStore(tmp_path)

    with pytest.raises(StorageWriteError):
        store.save_comment(LOCAL_TENANT_ID, SANDBOX_REPOSITORY, 7, STORED_COMMENT)


# --- FileSearchQueryCache ---


def make_search_query_key_for_test(text: str = "A rule."):
    return make_search_query_key(text, "v1", "groq", "llama")


def test_file_search_query_cache_gives_back_what_it_saved(tmp_path):
    cache = FileSearchQueryCache(tmp_path)
    key = make_search_query_key_for_test()
    rewrite = QueryRewrite(english_text="A rule.", keywords=["rule", "check_rule"])

    cache.save_query_rewrite("local", key, rewrite)

    assert cache.load_query_rewrite("local", key) == rewrite
    assert (tmp_path / "search_queries" / f"{key.query_key}.json").is_file()


def test_file_search_query_cache_misses_an_unknown_key(tmp_path):
    cache = FileSearchQueryCache(tmp_path)

    assert cache.load_query_rewrite("local", make_search_query_key_for_test()) is None


@pytest.mark.parametrize("content", ["{not json", '{"english_text": "", "keywords": []}'])
def test_file_search_query_cache_ignores_a_damaged_file(tmp_path, caplog, content):
    key = make_search_query_key_for_test()
    path = tmp_path / "search_queries" / f"{key.query_key}.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")

    assert FileSearchQueryCache(tmp_path).load_query_rewrite("local", key) is None
    assert "ignored a damaged search query file" in caplog.text


def test_file_search_query_cache_refuses_another_tenant(tmp_path):
    with pytest.raises(ValueError, match="file storage keeps only the tenant 'local'"):
        FileSearchQueryCache(tmp_path).load_query_rewrite("other", make_search_query_key_for_test())


def test_file_search_query_cache_turns_a_failed_write_into_the_storage_error(tmp_path):
    # A file where the cache folder should be: creating the folder fails with an OSError.
    (tmp_path / "search_queries").write_text("not a folder", encoding="utf-8")
    rewrite = QueryRewrite(english_text="A rule.", keywords=[])

    with pytest.raises(StorageWriteError, match="cannot write the search query"):
        FileSearchQueryCache(tmp_path).save_query_rewrite(
            "local", make_search_query_key_for_test(), rewrite
        )
