"""The ledger, the check cache, the webhook delivery log and our PR comments in a real PostgreSQL.

These tests prove the three promises of the move from data/ files to tables: a repeated delivery
is a duplicate also after a restart, a cache hit makes no LLM call, and "prdrift ledger" gives the
same totals from the table as from the old JSON Lines file after "prdrift import-ledger".
"""

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Connection, Engine, create_engine, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from prdrift.adapters.storage.delivery_status import STALE_DELIVERY_AFTER
from prdrift.adapters.storage.postgres import (
    CheckCacheRow,
    LlmCallRow,
    PullRequestCommentRow,
    RepositoryRow,
    WebhookDeliveryRow,
)
from prdrift.adapters.storage.postgres_records import (
    PostgresCheckCache,
    PostgresDeliveryLog,
    PostgresLedger,
    PostgresPullRequestCommentStore,
    make_llm_call_values,
)
from prdrift.application.accounting import (
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    LedgerEntry,
    append_ledger_entry,
    ask_with_accounting,
    iterate_ledger_entries,
    new_run_id,
)
from prdrift.application.check_cache import make_check_cache_key
from prdrift.application.publisher import PullRequestComment
from prdrift.application.snapshot_store import RepositoryKey
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.models import CheckResult
from prdrift.domain.snapshot import compute_sha256
from prdrift.entrypoints.cli import format_ledger_line
from tests.fakes import FakeLLMClient, make_requirement
from tests.integration.conftest import CONNECT_TIMEOUT_SECONDS
from tests.unit.test_accounting import Answer
from tests.unit.test_process_pull_request_event import (
    FULL_ANSWER,
    make_file_storage,
    make_github,
    run_event,
)

OTHER_TENANT_ID = "other-company"


def make_cache_key(tenant_id=LOCAL_TENANT_ID, diff="+    return total * 0.9\n"):
    return make_check_cache_key(
        tenant_id=tenant_id,
        content_hash="c" * 64,
        requirements=[make_requirement("REQ-001", quote="a")],
        diff=diff,
        extraction_prompt_version="v5",
        check_prompt_version="v2",
        provider="groq",
        model="llama",
    )


def make_check_result(reason="Applied."):
    return CheckResult.model_validate(
        {
            "statuses": [
                {"req_id": "REQ-001", "status": "DONE", "reason": reason, "diff_quote": None}
            ],
            "undocumented_behaviour": ["Logs the total."],
        }
    )


def make_entry(
    *,
    provider="anthropic",
    model="claude-opus",
    input_tokens=1000,
    cost_usd=0.0123,
    duration_ms=1500,
    is_ok=True,
    run_id=None,
    called_at=None,
):
    if run_id is None:
        run_id = new_run_id()
    if called_at is None:
        called_at = datetime.now(UTC)
    if is_ok:
        error_type = None
    else:
        error_type = "LLMProviderError"
    if input_tokens is None:
        output_tokens = None
    else:
        output_tokens = input_tokens // 10
    return LedgerEntry(
        timestamp=called_at.isoformat(),
        run_id=run_id,
        tenant_id=LOCAL_TENANT_ID,
        provider=provider,
        model=model,
        model_version=None,
        prompt_name="check_pr",
        prompt_version="v2",
        input_hash=compute_sha256(f"prompt of {run_id}".encode()),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=None,
        cache_write_input_tokens=None,
        duration_ms=duration_ms,
        cost_usd=cost_usd,
        stop_reason="end_turn",
        ok=is_ok,
        error_type=error_type,
    )


def count_llm_calls(connection: Connection) -> int:
    return connection.execute(select(func.count()).select_from(LlmCallRow)).scalar_one()


# --- Webhook deliveries -------------------------------------------------------------------------


def test_second_copy_of_a_delivery_is_a_duplicate(connection):
    delivery_log = PostgresDeliveryLog(connection)
    delivery_id = str(uuid.uuid4())

    first = delivery_log.remember_delivery(
        LOCAL_TENANT_ID, delivery_id=delivery_id, event="pull_request", action="opened"
    )
    second = delivery_log.remember_delivery(
        LOCAL_TENANT_ID, delivery_id=delivery_id, event="pull_request", action="opened"
    )

    assert first is True
    assert second is False
    row = connection.execute(select(WebhookDeliveryRow)).one()
    assert (row.tenant_id, row.event, row.action) == (LOCAL_TENANT_ID, "pull_request", "opened")


def test_repeated_delivery_after_a_server_restart_is_a_duplicate(migrated_database: Engine):
    # A restart is a new process with a new engine. The row must be committed for that, so this
    # test cannot use the rolled-back connection; it deletes its own row at the end.
    delivery_id = str(uuid.uuid4())
    before_restart = PostgresDeliveryLog(migrated_database)
    engine_after_restart = create_engine(
        migrated_database.url, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    try:
        assert before_restart.remember_delivery(
            LOCAL_TENANT_ID, delivery_id=delivery_id, event="issue_comment", action="created"
        )

        after_restart = PostgresDeliveryLog(engine_after_restart)
        is_new = after_restart.remember_delivery(
            LOCAL_TENANT_ID, delivery_id=delivery_id, event="issue_comment", action="created"
        )

        assert is_new is False
    finally:
        engine_after_restart.dispose()
        with migrated_database.begin() as cleanup:
            cleanup.execute(
                delete(WebhookDeliveryRow).where(WebhookDeliveryRow.delivery_id == delivery_id)
            )


def remember(delivery_log: PostgresDeliveryLog, delivery_id: str) -> bool:
    return delivery_log.remember_delivery(
        LOCAL_TENANT_ID, delivery_id=delivery_id, event="pull_request", action="opened"
    )


def read_delivery_row(connection: Connection, delivery_id: str):
    return connection.execute(
        select(WebhookDeliveryRow).where(WebhookDeliveryRow.delivery_id == delivery_id)
    ).one()


def make_delivery_stale(connection: Connection, delivery_id: str, age: timedelta) -> None:
    connection.execute(
        update(WebhookDeliveryRow)
        .where(WebhookDeliveryRow.delivery_id == delivery_id)
        .values(updated_at=datetime.now(UTC) - age)
    )


def test_first_delivery_is_claimed_as_received(connection):
    delivery_log = PostgresDeliveryLog(connection)

    assert remember(delivery_log, "delivery-1") is True

    row = read_delivery_row(connection, "delivery-1")
    assert row.status == "received"
    assert row.updated_at == row.received_at


def test_repeat_of_a_done_delivery_is_a_duplicate(connection):
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")

    delivery_log.finish_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1", status="done")

    assert remember(delivery_log, "delivery-1") is False
    assert read_delivery_row(connection, "delivery-1").status == "done"


def test_repeat_of_a_fresh_received_delivery_is_a_duplicate(connection):
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")
    make_delivery_stale(connection, "delivery-1", STALE_DELIVERY_AFTER - timedelta(minutes=1))

    assert remember(delivery_log, "delivery-1") is False


def test_repeat_of_a_stale_received_delivery_runs_again(connection):
    # The server died during the run, so nothing marked the row done.
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")
    make_delivery_stale(connection, "delivery-1", STALE_DELIVERY_AFTER + timedelta(minutes=1))
    received_at = read_delivery_row(connection, "delivery-1").received_at

    assert remember(delivery_log, "delivery-1") is True

    row = read_delivery_row(connection, "delivery-1")
    assert row.status == "received"
    # The claim renews the time, so a third copy is a duplicate; the first arrival stays.
    assert row.updated_at > datetime.now(UTC) - STALE_DELIVERY_AFTER
    assert row.received_at == received_at
    assert remember(delivery_log, "delivery-1") is False


def test_repeat_of_a_failed_delivery_runs_again(connection):
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")

    delivery_log.finish_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1", status="failed")

    assert read_delivery_row(connection, "delivery-1").status == "failed"
    assert remember(delivery_log, "delivery-1") is True
    assert read_delivery_row(connection, "delivery-1").status == "received"


def test_refreshed_received_delivery_is_not_claimed_as_stale(connection):
    # A live run waiting for a lock: its heartbeat renews the time, so a redelivery is a duplicate.
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")
    make_delivery_stale(connection, "delivery-1", STALE_DELIVERY_AFTER + timedelta(minutes=1))

    delivery_log.refresh_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1")

    assert remember(delivery_log, "delivery-1") is False


def test_refresh_keeps_a_finished_delivery_as_it_is(connection):
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")
    delivery_log.finish_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1", status="failed")
    updated_at = read_delivery_row(connection, "delivery-1").updated_at

    delivery_log.refresh_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1")

    row = read_delivery_row(connection, "delivery-1")
    assert (row.status, row.updated_at) == ("failed", updated_at)


def test_failed_delivery_of_another_tenant_is_not_claimed(connection):
    # The delivery id is global; the claim must never take over another tenant's row.
    delivery_log = PostgresDeliveryLog(connection)
    remember(delivery_log, "delivery-1")
    delivery_log.finish_delivery(LOCAL_TENANT_ID, delivery_id="delivery-1", status="failed")

    is_claimed = delivery_log.remember_delivery(
        OTHER_TENANT_ID, delivery_id="delivery-1", event="pull_request", action="opened"
    )

    assert is_claimed is False
    row = read_delivery_row(connection, "delivery-1")
    assert (row.tenant_id, row.status) == (LOCAL_TENANT_ID, "failed")


def test_finish_of_a_missing_delivery_is_logged(connection, caplog):
    delivery_log = PostgresDeliveryLog(connection)

    with caplog.at_level(logging.WARNING):
        delivery_log.finish_delivery(LOCAL_TENANT_ID, delivery_id="delivery-9", status="done")

    assert "delivery delivery-9: no row to mark done" in caplog.text


def test_stale_delivery_is_claimed_by_exactly_one_of_two_threads(migrated_database: Engine):
    # Two redeliveries at the same moment, each on a connection of its own; the rows must be
    # committed for that, so this test deletes its own row at the end.
    delivery_id = str(uuid.uuid4())
    delivery_log = PostgresDeliveryLog(migrated_database)
    start_together = threading.Barrier(2)

    def claim() -> bool:
        start_together.wait()
        return remember(delivery_log, delivery_id)

    try:
        remember(delivery_log, delivery_id)
        with migrated_database.begin() as setup:
            make_delivery_stale(setup, delivery_id, STALE_DELIVERY_AFTER + timedelta(minutes=1))

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: claim(), range(2)))

        assert sorted(results) == [False, True]
    finally:
        with migrated_database.begin() as cleanup:
            cleanup.execute(
                delete(WebhookDeliveryRow).where(WebhookDeliveryRow.delivery_id == delivery_id)
            )


def test_finish_with_the_database_down_raises_the_storage_error():
    # Nothing listens on port 1. Linux refuses the connection at once; psycopg on Windows keeps
    # waiting, for about two minutes without a timeout.
    engine = create_engine(
        "postgresql+psycopg://nobody@127.0.0.1:1/none",
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    try:
        with pytest.raises(StorageWriteError, match="cannot mark the delivery delivery-1 done"):
            PostgresDeliveryLog(engine).finish_delivery(
                LOCAL_TENANT_ID, delivery_id="delivery-1", status="done"
            )
    finally:
        engine.dispose()


def test_deliveries_older_than_30_days_are_deleted_and_newer_ones_kept(connection):
    now = datetime.now(UTC)
    connection.execute(
        insert(WebhookDeliveryRow),
        [
            {
                "delivery_id": "old",
                "tenant_id": LOCAL_TENANT_ID,
                "event": "pull_request",
                "action": "opened",
                "received_at": now - timedelta(days=31),
                "status": "done",
                "updated_at": now - timedelta(days=31),
            },
            {
                "delivery_id": "recent",
                "tenant_id": LOCAL_TENANT_ID,
                "event": "pull_request",
                "action": "opened",
                "received_at": now - timedelta(days=29),
                "status": "done",
                "updated_at": now - timedelta(days=29),
            },
        ],
    )

    deleted_count = PostgresDeliveryLog(connection).delete_old_deliveries()

    assert deleted_count == 1
    assert connection.scalars(select(WebhookDeliveryRow.delivery_id)).all() == ["recent"]


# --- Check cache --------------------------------------------------------------------------------


def test_saved_check_is_loaded_with_its_key_parts_as_columns(connection):
    cache = PostgresCheckCache(connection)
    key = make_cache_key()

    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result())

    assert cache.load_check_result(LOCAL_TENANT_ID, key) == make_check_result()
    row = connection.execute(select(CheckCacheRow)).one()
    assert (row.content_hash, row.diff_hash) == (key.content_hash, key.diff_hash)
    assert (row.check_prompt_version, row.provider, row.model) == ("v2", "groq", "llama")


def test_unknown_key_is_a_miss(connection):
    assert (
        PostgresCheckCache(connection).load_check_result(LOCAL_TENANT_ID, make_cache_key()) is None
    )


def test_another_tenant_never_sees_the_entry(connection):
    cache = PostgresCheckCache(connection)
    key = make_cache_key()
    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result())

    assert cache.load_check_result(OTHER_TENANT_ID, key) is None


def test_saving_the_same_key_again_overwrites_the_entry(connection):
    cache = PostgresCheckCache(connection)
    key = make_cache_key()
    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result(reason="first"))

    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result(reason="second"))

    assert cache.load_check_result(LOCAL_TENANT_ID, key) == make_check_result(reason="second")
    assert connection.scalar(select(func.count()).select_from(CheckCacheRow)) == 1


def test_a_hit_moves_last_used_at_forward(connection):
    cache = PostgresCheckCache(connection)
    key = make_cache_key()
    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result())
    long_ago = datetime.now(UTC) - timedelta(days=60)
    connection.execute(update(CheckCacheRow).values(last_used_at=long_ago))

    cache.load_check_result(LOCAL_TENANT_ID, key)

    assert connection.scalar(select(CheckCacheRow.last_used_at)) > long_ago


def test_damaged_entry_is_a_logged_miss(connection, caplog):
    cache = PostgresCheckCache(connection)
    key = make_cache_key()
    cache.save_check_result(LOCAL_TENANT_ID, key, make_check_result())
    connection.execute(update(CheckCacheRow).values(check_result={"statuses": "broken"}))

    assert cache.load_check_result(LOCAL_TENANT_ID, key) is None
    assert "ignored a damaged check cache entry" in caplog.text


def test_failed_cache_write_raises_the_storage_error(connection):
    cache = PostgresCheckCache(connection)
    # A cache key that is not a sha256: the table's CHECK refuses the row.
    bad_key = make_cache_key().model_copy(update={"cache_key": "not-a-hash"})

    with pytest.raises(StorageWriteError):
        cache.save_check_result(LOCAL_TENANT_ID, bad_key, make_check_result())


def test_same_diff_in_a_new_event_is_a_cache_hit_with_no_llm_call(connection, tmp_path):
    # The webhook path with the table cache and the table ledger; documents stay in files, so
    # every requirement is checked without an approval step.
    storage = replace(
        make_file_storage(tmp_path),
        check_cache=PostgresCheckCache(connection),
        ledger=PostgresLedger(connection),
    )
    llm_client = FakeLLMClient(FULL_ANSWER)
    github = make_github()
    run_event(github, llm_client, tmp_path, storage=storage, run_id=new_run_id())
    calls_after_first_run = llm_client.call_count
    rows_after_first_run = count_llm_calls(connection)

    run_event(github, llm_client, tmp_path, storage=storage, run_id=new_run_id())

    # The first run paid for the extraction and the check, and both are rows of the ledger.
    assert calls_after_first_run == 2
    assert rows_after_first_run == 2
    assert llm_client.call_count == calls_after_first_run
    assert count_llm_calls(connection) == rows_after_first_run
    assert len(github.published) == 2


# --- Ledger -------------------------------------------------------------------------------------


def test_every_accounted_call_becomes_one_row(connection):
    ledger = PostgresLedger(connection)
    run_id = new_run_id()
    run_entries: list[LedgerEntry] = []

    ask_with_accounting(
        FakeLLMClient('{"items": ["a"]}'),
        "a prompt",
        Answer,
        "list_items",
        "v1",
        run_id,
        run_entries=run_entries,
        ledger=ledger,
    )

    row = connection.execute(select(LlmCallRow)).one()
    assert row.run_id == uuid.UUID(run_id)
    assert (row.prompt_name, row.prompt_version, row.ok) == ("list_items", "v1", True)
    assert row.input_hash == run_entries[0].input_hash


def test_failed_row_write_is_logged_and_the_run_goes_on(connection, caplog):
    run_entries: list[LedgerEntry] = []

    # A run id that is not a UUID cannot go into the uuid column: the insert fails.
    result = ask_with_accounting(
        FakeLLMClient('{"items": ["a"]}'),
        "a prompt",
        Answer,
        "list_items",
        "v1",
        "not-a-uuid",
        run_entries=run_entries,
        ledger=PostgresLedger(connection),
    )

    assert result.items == ["a"]
    assert len(run_entries) == 1
    assert count_llm_calls(connection) == 0
    assert "lost ledger line" in caplog.text
    assert '"run_id":"not-a-uuid"' in caplog.text


def write_old_ledger(ledger_path):
    """Write a JSON Lines ledger with paid, free, failed and token-less calls of two days."""
    first_day = datetime(2026, 10, 14, 18, 30, tzinfo=UTC)
    entries = [
        make_entry(cost_usd=0.012345, duration_ms=1200, called_at=first_day),
        make_entry(cost_usd=0.000801, duration_ms=3400, called_at=first_day + timedelta(hours=1)),
        make_entry(cost_usd=None, input_tokens=None, duration_ms=900, is_ok=False),
        make_entry(provider="groq", model="llama", cost_usd=None, duration_ms=700),
        make_entry(provider="groq", model="llama", cost_usd=None, duration_ms=500),
    ]
    for entry in entries:
        append_ledger_entry(entry, ledger_path)


def test_import_gives_the_same_ledger_totals_as_the_file(connection, tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    write_old_ledger(ledger_path)
    file_totals = JsonLinesLedger(ledger_path).sum_by_model(LOCAL_TENANT_ID)
    table_ledger = PostgresLedger(connection)

    counts = table_ledger.import_entries(iterate_ledger_entries(ledger_path))

    assert (counts.added, counts.already_stored, counts.refused) == (5, 0, 0)
    table_totals = table_ledger.sum_by_model(LOCAL_TENANT_ID)
    # The lines "prdrift ledger" prints are the same, money and median time included.
    assert [format_ledger_line(*key, totals) for key, totals in table_totals.items()] == [
        format_ledger_line(*key, totals) for key, totals in file_totals.items()
    ]
    # numeric(12, 6) keeps every cent of these costs exactly.
    for key, totals in file_totals.items():
        assert table_totals[key].model_dump() == pytest.approx(totals.model_dump())


def test_second_import_of_the_same_file_adds_no_rows(connection, tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    write_old_ledger(ledger_path)
    table_ledger = PostgresLedger(connection)
    table_ledger.import_entries(iterate_ledger_entries(ledger_path))

    counts = table_ledger.import_entries(iterate_ledger_entries(ledger_path))

    assert (counts.added, counts.already_stored, counts.refused) == (0, 5, 0)
    assert count_llm_calls(connection) == 5


def test_import_reads_the_file_in_batches(connection, tmp_path, monkeypatch):
    # 1201 lines: two full batches of 500 and one of 201.
    ledger_path = tmp_path / "ledger.jsonl"
    for _ in range(1201):
        append_ledger_entry(make_entry(provider="groq", model="llama", cost_usd=None), ledger_path)
    # Each batch passes through choose_new_values() once: record its size, then do the real work.
    batch_sizes = []
    choose_new_values = PostgresLedger.choose_new_values

    def record_batch_size(ledger, batch):
        batch_sizes.append(len(batch))
        return choose_new_values(ledger, batch)

    monkeypatch.setattr(PostgresLedger, "choose_new_values", record_batch_size)

    counts = PostgresLedger(connection).import_entries(iterate_ledger_entries(ledger_path))

    assert batch_sizes == [500, 500, 201]
    assert counts.added == 1201
    assert count_llm_calls(connection) == 1201


def test_line_with_a_run_id_that_is_not_a_uuid_is_refused_and_logged(connection, tmp_path, caplog):
    ledger_path = tmp_path / "ledger.jsonl"
    append_ledger_entry(make_entry(run_id="first"), ledger_path)
    append_ledger_entry(make_entry(), ledger_path)

    with caplog.at_level(logging.WARNING):
        counts = PostgresLedger(connection).import_entries(iterate_ledger_entries(ledger_path))

    assert (counts.added, counts.already_stored, counts.refused) == (1, 0, 1)
    assert "ledger line of run 'first' is not imported" in caplog.text


def test_line_with_a_broken_input_hash_is_refused_and_the_rest_imported(
    connection, tmp_path, caplog
):
    # A hand-edited line: the table's CHECK would refuse it with an IntegrityError.
    ledger_path = tmp_path / "ledger.jsonl"
    append_ledger_entry(make_entry().model_copy(update={"input_hash": "abc"}), ledger_path)
    append_ledger_entry(make_entry(), ledger_path)

    with caplog.at_level(logging.WARNING):
        counts = PostgresLedger(connection).import_entries(iterate_ledger_entries(ledger_path))

    assert (counts.added, counts.already_stored, counts.refused) == (1, 0, 1)
    assert "input hash 'abc' is not a sha256" in caplog.text


def test_an_embedding_entry_is_stored_and_summed_apart_from_llm_calls(connection):
    ledger = PostgresLedger(connection)
    llm_entry = make_entry(provider="cloudflare", model="@cf/openai/gpt-oss-120b", cost_usd=None)
    embedding_entry = make_entry(
        provider="cloudflare", model="cloudflare:@cf/baai/bge-m3", cost_usd=None
    ).model_copy(
        update={
            "call_kind": "embedding",
            "text_count": 142,
            "output_tokens": None,
            "token_count_note": "estimated: one token per character",
        }
    )
    ledger.append_entry(llm_entry)
    ledger.append_entry(embedding_entry)

    totals = ledger.sum_by_model(LOCAL_TENANT_ID)

    assert list(totals) == [
        ("embedding", "cloudflare", "cloudflare:@cf/baai/bge-m3"),
        ("llm", "cloudflare", "@cf/openai/gpt-oss-120b"),
    ]
    stored = connection.execute(
        select(LlmCallRow.call_kind, LlmCallRow.text_count, LlmCallRow.token_count_note).where(
            LlmCallRow.call_kind == "embedding"
        )
    ).one()
    assert tuple(stored) == ("embedding", 142, "estimated: one token per character")


def test_an_unknown_call_kind_is_refused_by_the_table(connection):
    values = make_llm_call_values(make_entry()) | {"call_kind": "rerank"}

    with pytest.raises(IntegrityError, match="call_kind_known"):
        connection.execute(insert(LlmCallRow).values(values))


def test_totals_of_another_tenant_are_not_counted(connection):
    PostgresLedger(connection).append_entry(make_entry())
    other_entry = make_entry().model_copy(update={"tenant_id": OTHER_TENANT_ID})
    PostgresLedger(connection).append_entry(other_entry)

    totals = PostgresLedger(connection).sum_by_model(LOCAL_TENANT_ID)

    assert totals[("llm", "anthropic", "claude-opus")].call_count == 1


# --- Our PR comments ----------------------------------------------------------------------------

SHOP_REPOSITORY = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/shop")


def make_pull_request_comment(comment_id=555, fingerprint="f" * 64):
    return PullRequestComment(
        comment_id=comment_id, node_id=f"IC_{comment_id}", result_fingerprint=fingerprint
    )


def test_a_stored_comment_is_loaded_back_and_its_repository_row_created(connection):
    store = PostgresPullRequestCommentStore(connection)

    store.save_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment())

    assert store.load_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7) == make_pull_request_comment()
    assert store.load_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 8) is None
    # A PR checked only against registered documents had no repository row before.
    repository_names = connection.scalars(select(RepositoryRow.full_name)).all()
    assert repository_names == ["octo-org/shop"]


def test_a_newer_comment_overwrites_the_row_of_the_pull_request(connection):
    store = PostgresPullRequestCommentStore(connection)
    newer_comment = make_pull_request_comment(999, fingerprint="e" * 64)

    store.save_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment())
    store.save_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, newer_comment)

    assert store.load_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7) == newer_comment
    row_count = connection.scalar(select(func.count()).select_from(PullRequestCommentRow))
    assert row_count == 1


def test_a_renamed_repository_finds_its_comment(connection):
    store = PostgresPullRequestCommentStore(connection)
    renamed = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/store")

    store.save_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment())

    assert store.load_comment(LOCAL_TENANT_ID, renamed, 7) == make_pull_request_comment()


def test_another_tenant_never_sees_or_overwrites_the_comment(connection):
    store = PostgresPullRequestCommentStore(connection)
    store.save_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment())

    assert store.load_comment(OTHER_TENANT_ID, SHOP_REPOSITORY, 7) is None
    # The repository belongs to the local tenant, so another tenant cannot store a row for it.
    with pytest.raises(StorageWriteError):
        store.save_comment(OTHER_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment(1))
    assert store.load_comment(LOCAL_TENANT_ID, SHOP_REPOSITORY, 7) == make_pull_request_comment()


def test_a_fingerprint_that_is_not_a_sha256_is_refused(connection):
    store = PostgresPullRequestCommentStore(connection)

    with pytest.raises(StorageWriteError):
        store.save_comment(
            LOCAL_TENANT_ID, SHOP_REPOSITORY, 7, make_pull_request_comment(fingerprint="x")
        )
