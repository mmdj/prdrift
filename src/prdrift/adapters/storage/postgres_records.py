"""The ledger, the check cache, the delivery log, our PR comments and the run history in PostgreSQL.

Records that a run writes beside the documents (docs/db_schema_draft.md §2.7-§2.12, §2.14,
§2.16); the tables are in postgres.py. PostgresLedger implements the Ledger port
(application/accounting.py), PostgresCheckCache the CheckCache port (application/check_cache.py),
PostgresSearchQueryCache the SearchQueryCache port (application/search_queries.py),
PostgresPullRequestCommentStore the PullRequestCommentStore port (application/publisher.py),
PostgresRunHistory the RunHistory port (application/run_history.py), and PostgresDeliveryLog is
used by the webhook entry point only. The file versions are in
local_files.py and accounting.py.

Each method opens its own short Session from the engine and closes it, also in the background
check of a webhook: a Session is never shared between requests or threads, and never comes from a
FastAPI "yield" dependency, whose clean-up may run before the background task does.
"""

import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import batched
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import (
    Connection,
    CursorResult,
    Delete,
    Engine,
    Select,
    Update,
    and_,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from prdrift.adapters.storage.delivery_status import STALE_DELIVERY_AFTER, FinishedDeliveryStatus
from prdrift.adapters.storage.postgres import (
    AnalysisRunRow,
    CheckCacheRow,
    LlmCallRow,
    PullRequestCommentRow,
    PullRequestMergeRow,
    RepositoryRow,
    RequirementRow,
    RequirementSetRow,
    RequirementStatusRow,
    RunDocumentCheckRow,
    SearchQueryRow,
    SnapshotRow,
    WebhookDeliveryRow,
    make_document_id_query,
    save_repository_row,
)
from prdrift.application.accounting import CallKind, LedgerEntry, LedgerTotals, TotalsByModel
from prdrift.application.check_cache import CheckCacheKey
from prdrift.application.code_selection import SelectedChunkRecord
from prdrift.application.publisher import PullRequestComment
from prdrift.application.run_history import DocumentCheckRecord, PullRequestMerge, RunRecord
from prdrift.application.search_queries import QueryRewrite, SearchQueryKey
from prdrift.application.snapshot_store import DocumentKey, RepositoryKey
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.checklist import DECISIVE_STATUSES, JudgedStatus
from prdrift.domain.models import CheckResult, RequirementStatus

logger = logging.getLogger(__name__)

# GitHub repeats a delivery within minutes or days; after a month an id no longer matters.
DELIVERY_RETENTION = timedelta(days=30)
# "prdrift import-ledger" writes this many lines per transaction: a crash keeps the batches done,
# and the next run skips them.
IMPORT_BATCH_SIZE = 500
# The rule of the table's CHECK on input_hash (make_sha256_check() in postgres.py): 64 of 0-9, a-f.
SHA256_HEX_PATTERN = re.compile(r"[0-9a-f]{64}")


# How many statuses load_latest_statuses() returns per requirement id and kind (decisive or not). The
# comment of a run adds that run, which is not stored yet and replaces the status of its own PR; the
# second status is then the one of the next PR.
STATUSES_KEPT_PER_KIND = 2


def open_session(bind: Engine | Connection) -> Session:
    """Return a new Session; inside a test's transaction it works in a SAVEPOINT."""
    # The same rule as PostgresSnapshotStore.open_session(): a failed write rolls back only its own
    # SAVEPOINT, so a test's outer transaction stays usable.
    return Session(bind, join_transaction_mode="create_savepoint")


def count_changed_rows(session: Session, statement: Update | Delete) -> int:
    """Run an UPDATE or DELETE and return how many rows it changed."""
    # Session.execute() is typed to return a plain Result, but for UPDATE and DELETE SQLAlchemy
    # returns a CursorResult, the class that has rowcount.
    result = cast(CursorResult[Any], session.execute(statement))
    return result.rowcount


def make_llm_call_values(entry: LedgerEntry) -> dict[str, Any]:
    """Return the column values of one entry; ValueError for a bad run id or input hash."""
    # Checked here, not left to the CHECK: a hand-edited line is then refused like a bad run id,
    # instead of an IntegrityError that stops "prdrift import-ledger" in the middle of a batch.
    if not SHA256_HEX_PATTERN.fullmatch(entry.input_hash):
        raise ValueError(f"input hash {entry.input_hash!r} is not a sha256")
    return {
        "tenant_id": entry.tenant_id,
        # new_run_id() makes a uuid4 as 32 hex characters; the column keeps it as a uuid.
        "run_id": uuid.UUID(entry.run_id),
        "called_at": datetime.fromisoformat(entry.timestamp),
        "provider": entry.provider,
        "model": entry.model,
        "prompt_name": entry.prompt_name,
        "prompt_version": entry.prompt_version,
        "model_version": entry.model_version,
        "stop_reason": entry.stop_reason,
        "error_type": entry.error_type,
        "input_hash": entry.input_hash,
        "input_tokens": entry.input_tokens,
        "output_tokens": entry.output_tokens,
        "cache_read_input_tokens": entry.cache_read_input_tokens,
        "cache_write_input_tokens": entry.cache_write_input_tokens,
        "duration_ms": entry.duration_ms,
        "cost_usd": entry.cost_usd,
        "ok": entry.ok,
        "call_kind": entry.call_kind,
        "text_count": entry.text_count,
        "token_count_note": entry.token_count_note,
    }


@dataclass(frozen=True)
class LedgerImportCounts:
    """What one "prdrift import-ledger" did with the lines of the file."""

    added: int
    # Lines whose call the table has already: from an earlier import of the same file.
    already_stored: int
    # Lines the table cannot take (a run id not a UUID, an input hash not a sha256); each is logged.
    refused: int


class PostgresLedger:
    """The ledger in the table llm_calls (the Ledger port)."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def append_entry(self, entry: LedgerEntry) -> None:
        """Insert one row; any database failure becomes StorageWriteError."""
        try:
            values = make_llm_call_values(entry)
            with open_session(self.bind) as session, session.begin():
                session.execute(insert(LlmCallRow).values(values))
        # ValueError: a run id not a UUID or an input hash not a sha256. SQLAlchemyError: the
        # database is down, the table is missing, a check refused the row.
        except (ValueError, SQLAlchemyError) as error:
            raise StorageWriteError("cannot insert the ledger entry into llm_calls") from error

    def sum_by_model(self, tenant_id: str) -> TotalsByModel:
        """Return the totals of the tenant's calls per (call kind, provider, model), in one query."""
        query = (
            select(
                LlmCallRow.call_kind,
                LlmCallRow.provider,
                LlmCallRow.model,
                func.count().label("call_count"),
                # COUNT(*) FILTER (WHERE NOT ok): the failed calls of the group.
                func.count().filter(LlmCallRow.ok.is_(False)).label("failed_call_count"),
                # SUM skips NULL and gives NULL for a group of only NULL; COALESCE makes it 0, as
                # sum_ledger_entries() counts calls without token counts.
                func.coalesce(func.sum(LlmCallRow.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(LlmCallRow.output_tokens), 0).label("output_tokens"),
                # Stays NULL when no call of the group has a price, like cost_usd=None in Python.
                func.sum(LlmCallRow.cost_usd).label("cost_usd"),
                func.sum(LlmCallRow.duration_ms).label("total_duration_ms"),
                # The median the same way as statistics.median(): the middle value, or the mean
                # of the two middle ones.
                func.percentile_cont(0.5)
                .within_group(LlmCallRow.duration_ms)
                .label("median_duration_ms"),
            )
            .where(LlmCallRow.tenant_id == tenant_id)
            .group_by(LlmCallRow.call_kind, LlmCallRow.provider, LlmCallRow.model)
            .order_by(LlmCallRow.call_kind, LlmCallRow.provider, LlmCallRow.model)
        )
        with open_session(self.bind) as session:
            rows = session.execute(query).all()
        return {
            (read_call_kind(row.call_kind), row.provider, row.model): convert_totals_row(row)
            for row in rows
        }

    def import_entries(self, entries: Iterable[LedgerEntry]) -> LedgerImportCounts:
        """Insert the entries the table does not have yet, IMPORT_BATCH_SIZE per transaction.

        Running it twice on the same file adds nothing the second time: a call is known by its
        tenant, run, end time and prompt hash. entries may be a generator: it is read one batch
        at a time.
        """
        added = 0
        already_stored = 0
        refused = 0
        # batched() cuts any iterable into tuples of at most IMPORT_BATCH_SIZE items, without
        # reading further ahead.
        for batch in batched(entries, IMPORT_BATCH_SIZE):
            new_values, batch_refused = self.choose_new_values(batch)
            refused += batch_refused
            already_stored += len(batch) - len(new_values) - batch_refused
            if new_values:
                with open_session(self.bind) as session, session.begin():
                    session.execute(insert(LlmCallRow), new_values)
                added += len(new_values)
        return LedgerImportCounts(added=added, already_stored=already_stored, refused=refused)

    def choose_new_values(self, batch: tuple[LedgerEntry, ...]) -> tuple[list[dict[str, Any]], int]:
        """Return the row values of the batch's calls not stored yet, and the refused count."""
        values_by_call: dict[tuple[Any, ...], dict[str, Any]] = {}
        refused = 0
        for entry in batch:
            try:
                values = make_llm_call_values(entry)
            except ValueError as error:
                logger.warning("ledger line of run %r is not imported: %s", entry.run_id, error)
                refused += 1
                continue
            # A dict by call: the same line twice in the file is imported once.
            values_by_call[make_call_identity(values)] = values
        stored_calls = self.find_stored_calls(list(values_by_call.values()))
        new_values = [values for call, values in values_by_call.items() if call not in stored_calls]
        return new_values, refused

    def find_stored_calls(self, batch_values: list[dict[str, Any]]) -> set[tuple[Any, ...]]:
        """Return the identities of the batch's calls that the table has already."""
        if not batch_values:
            return set()
        tenant_ids = {values["tenant_id"] for values in batch_values}
        run_ids = {values["run_id"] for values in batch_values}
        # The index (tenant_id, run_id) finds the rows of these runs. A row of another tenant's
        # run with the same id cannot match by mistake: the tenant is part of the identity.
        query = select(
            LlmCallRow.tenant_id,
            LlmCallRow.run_id,
            LlmCallRow.called_at,
            LlmCallRow.input_hash,
        ).where(LlmCallRow.tenant_id.in_(tenant_ids), LlmCallRow.run_id.in_(run_ids))
        with open_session(self.bind) as session:
            return {tuple(row) for row in session.execute(query)}


def make_call_identity(values: dict[str, Any]) -> tuple[Any, ...]:
    """Return what tells one call from another: tenant, run, end time and prompt hash."""
    return (values["tenant_id"], values["run_id"], values["called_at"], values["input_hash"])


def read_call_kind(stored_kind: str) -> CallKind:
    """Return a stored call kind as a CallKind; the CHECK of the table allows no other value."""
    if stored_kind == "embedding":
        return "embedding"
    return "llm"


def convert_totals_row(row: Any) -> LedgerTotals:
    """Turn one row of the GROUP BY query into LedgerTotals."""
    # SUM over numeric comes back as a Decimal; LedgerTotals keeps a float, like the file ledger.
    stored_cost: Decimal | None = row.cost_usd
    if stored_cost is None:
        cost_usd = None
    else:
        cost_usd = float(stored_cost)
    return LedgerTotals(
        call_count=row.call_count,
        failed_call_count=row.failed_call_count,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cost_usd=cost_usd,
        total_duration_ms=row.total_duration_ms,
        median_duration_ms=row.median_duration_ms,
    )


class PostgresCheckCache:
    """The exact cache in the table check_cache (the CheckCache port)."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def load_check_result(self, tenant_id: str, key: CheckCacheKey) -> CheckResult | None:
        """Return the stored check and mark the entry used, in one UPDATE ... RETURNING."""
        # One statement both reads the entry and moves last_used_at forward, so the age rule
        # (90 days unused) never deletes an entry that PR checks still hit.
        statement = (
            update(CheckCacheRow)
            .where(CheckCacheRow.tenant_id == tenant_id, CheckCacheRow.cache_key == key.cache_key)
            .values(last_used_at=datetime.now(UTC))
            .returning(CheckCacheRow.check_result)
        )
        with open_session(self.bind) as session, session.begin():
            stored_result = session.scalar(statement)
        if stored_result is None:
            return None
        try:
            return CheckResult.model_validate(stored_result)
        except ValidationError:
            # Not an error for the run: the check is made again and the upsert overwrites it.
            logger.warning("ignored a damaged check cache entry: %s", key.cache_key)
            return None

    def save_check_result(
        self, tenant_id: str, key: CheckCacheKey, check_result: CheckResult
    ) -> None:
        """Insert the entry, or overwrite the one with the same key (a damaged one, say)."""
        now = datetime.now(UTC)
        statement = insert(CheckCacheRow).values(
            tenant_id=tenant_id,
            cache_key=key.cache_key,
            content_hash=key.content_hash,
            diff_hash=key.diff_hash,
            extraction_prompt_version=key.extraction_prompt_version,
            check_prompt_version=key.check_prompt_version,
            provider=key.provider,
            model=key.model,
            check_result=check_result.model_dump(mode="json"),
            created_at=now,
            last_used_at=now,
        )
        # INSERT ... ON CONFLICT DO UPDATE (an upsert): two runs of the same diff at once both
        # end with one row, and neither fails. "excluded" is the row this INSERT tried to add.
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "cache_key"],
            set_={
                "check_result": statement.excluded.check_result,
                "last_used_at": statement.excluded.last_used_at,
            },
        )
        try:
            with open_session(self.bind) as session, session.begin():
                session.execute(statement)
        except SQLAlchemyError as error:
            raise StorageWriteError(f"cannot save the check cache entry {key.cache_key}") from error


class PostgresSearchQueryCache:
    """The search queries of requirement texts in the table search_queries (SearchQueryCache)."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def load_query_rewrite(self, tenant_id: str, key: SearchQueryKey) -> QueryRewrite | None:
        """Return the stored rewrite for this key, or None when there is none or it is damaged."""
        statement = select(SearchQueryRow.english_text, SearchQueryRow.keywords).where(
            SearchQueryRow.tenant_id == tenant_id, SearchQueryRow.query_key == key.query_key
        )
        with open_session(self.bind) as session:
            stored_row = session.execute(statement).one_or_none()
        if stored_row is None:
            return None
        try:
            return QueryRewrite(english_text=stored_row.english_text, keywords=stored_row.keywords)
        except ValidationError:
            # Not an error for the run: the rewrite is made again and the upsert overwrites it.
            logger.warning("ignored a damaged search query entry: %s", key.query_key)
            return None

    def save_query_rewrite(
        self, tenant_id: str, key: SearchQueryKey, query_rewrite: QueryRewrite
    ) -> None:
        """Insert the entry, or overwrite the one with the same key (a damaged one, say)."""
        statement = insert(SearchQueryRow).values(
            tenant_id=tenant_id,
            query_key=key.query_key,
            prompt_version=key.prompt_version,
            provider=key.provider,
            model=key.model,
            english_text=query_rewrite.english_text,
            keywords=query_rewrite.keywords,
            created_at=datetime.now(UTC),
        )
        # An upsert, as for the check cache: two runs that rewrite one text at once end with one row.
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "query_key"],
            set_={
                "english_text": statement.excluded.english_text,
                "keywords": statement.excluded.keywords,
            },
        )
        try:
            with open_session(self.bind) as session, session.begin():
                session.execute(statement)
        except SQLAlchemyError as error:
            raise StorageWriteError(f"cannot save the search query {key.query_key}") from error


class PostgresDeliveryLog:
    """The GitHub deliveries seen and the state of their runs, in the table webhook_deliveries."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        """Claim the delivery for a run; return False when it is a duplicate (AP-7).

        A new id, a "failed" row and a "received" row older than STALE_DELIVERY_AFTER are
        claimed: the row becomes "received" now. A "done" row and a fresh "received" one are
        duplicates. One atomic statement, INSERT ... ON CONFLICT DO UPDATE ... WHERE ...
        RETURNING: Postgres locks the existing row and checks the WHERE on its newest version, so
        two copies at the same moment, even in two server processes, cannot both get a row back.
        """
        now = datetime.now(UTC)
        stale_before = now - STALE_DELIVERY_AFTER
        new_row = insert(WebhookDeliveryRow).values(
            delivery_id=delivery_id,
            tenant_id=tenant_id,
            event=event,
            action=action,
            received_at=now,
            status="received",
            updated_at=now,
        )
        # WebhookDeliveryRow here is the stored row, not the one we tried to insert. The id is
        # global, so the tenant is checked too: a row of another tenant is never taken over.
        is_claimable = and_(
            WebhookDeliveryRow.tenant_id == tenant_id,
            or_(
                WebhookDeliveryRow.status == "failed",
                and_(
                    WebhookDeliveryRow.status == "received",
                    WebhookDeliveryRow.updated_at < stale_before,
                ),
            ),
        )
        statement = new_row.on_conflict_do_update(
            index_elements=["delivery_id"],
            set_={"status": "received", "updated_at": now, "event": event, "action": action},
            where=is_claimable,
        ).returning(WebhookDeliveryRow.delivery_id)
        with open_session(self.bind) as session, session.begin():
            claimed_id = session.scalar(statement)
        # No row back means the stored row was not claimable: a duplicate.
        return claimed_id is not None

    def finish_delivery(
        self, tenant_id: str, *, delivery_id: str, status: FinishedDeliveryStatus
    ) -> None:
        """Mark the delivery's run done or failed; a database error raises StorageWriteError."""
        statement = (
            update(WebhookDeliveryRow)
            .where(
                WebhookDeliveryRow.tenant_id == tenant_id,
                WebhookDeliveryRow.delivery_id == delivery_id,
            )
            .values(status=status, updated_at=datetime.now(UTC))
        )
        try:
            with open_session(self.bind) as session, session.begin():
                updated_count = count_changed_rows(session, statement)
        except SQLAlchemyError as error:
            raise StorageWriteError(f"cannot mark the delivery {delivery_id} {status}") from error
        if updated_count == 0:
            # No row of this tenant: deleted by age, or never stored. Nothing to mark, but a
            # silent no-op would hide a delivery that stays "received" somewhere else.
            logger.warning("delivery %s: no row to mark %s", delivery_id, status)

    def refresh_delivery(self, tenant_id: str, *, delivery_id: str) -> None:
        """Set the time of a "received" row to now, so it does not go stale while its run lives."""
        # Only a "received" row: a run that was already marked keeps its status and time.
        statement = (
            update(WebhookDeliveryRow)
            .where(
                WebhookDeliveryRow.tenant_id == tenant_id,
                WebhookDeliveryRow.delivery_id == delivery_id,
                WebhookDeliveryRow.status == "received",
            )
            .values(updated_at=datetime.now(UTC))
        )
        try:
            with open_session(self.bind) as session, session.begin():
                session.execute(statement)
        except SQLAlchemyError as error:
            raise StorageWriteError(f"cannot refresh the delivery {delivery_id}") from error

    def delete_old_deliveries(self) -> int:
        """Delete the deliveries older than DELIVERY_RETENTION and return how many went."""
        oldest_kept = datetime.now(UTC) - DELIVERY_RETENTION
        statement = delete(WebhookDeliveryRow).where(WebhookDeliveryRow.received_at < oldest_kept)
        with open_session(self.bind) as session, session.begin():
            deleted_count = count_changed_rows(session, statement)
        logger.info(
            "deleted %d webhook deliveries older than %s", deleted_count, DELIVERY_RETENTION
        )
        return deleted_count


class PostgresPullRequestCommentStore:
    """Our comment of each pull request in the table pull_request_comments (ADR-0020)."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def load_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int
    ) -> PullRequestComment | None:
        """Return the stored comment of this PR, found by the repository's host id."""
        query = (
            select(
                PullRequestCommentRow.comment_id,
                PullRequestCommentRow.node_id,
                PullRequestCommentRow.result_fingerprint,
            )
            .join(
                RepositoryRow,
                (RepositoryRow.tenant_id == PullRequestCommentRow.tenant_id)
                & (RepositoryRow.id == PullRequestCommentRow.repository_id),
            )
            .where(
                PullRequestCommentRow.tenant_id == tenant_id,
                RepositoryRow.host == repository.host,
                RepositoryRow.external_id == repository.external_id,
                PullRequestCommentRow.pull_request_number == number,
            )
        )
        with open_session(self.bind) as session:
            row = session.execute(query).one_or_none()
        if row is None:
            return None
        return PullRequestComment(
            comment_id=row.comment_id,
            node_id=row.node_id,
            result_fingerprint=row.result_fingerprint,
        )

    def save_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int, comment: PullRequestComment
    ) -> None:
        """Insert the PR's row, or overwrite it with the newer comment, in one transaction."""
        try:
            with open_session(self.bind) as session, session.begin():
                # A PR checked only against registered documents has no repository row yet.
                repository_id = save_repository_row(session, tenant_id, repository)
                statement = insert(PullRequestCommentRow).values(
                    tenant_id=tenant_id,
                    repository_id=repository_id,
                    pull_request_number=number,
                    comment_id=comment.comment_id,
                    node_id=comment.node_id,
                    result_fingerprint=comment.result_fingerprint,
                    updated_at=datetime.now(UTC),
                )
                # An upsert: a changed result moves to a new comment, and the row follows it.
                statement = statement.on_conflict_do_update(
                    index_elements=["tenant_id", "repository_id", "pull_request_number"],
                    set_={
                        "comment_id": statement.excluded.comment_id,
                        "node_id": statement.excluded.node_id,
                        "result_fingerprint": statement.excluded.result_fingerprint,
                        "updated_at": statement.excluded.updated_at,
                    },
                )
                session.execute(statement)
        # ValueError: the repository belongs to another tenant.
        except (ValueError, SQLAlchemyError) as error:
            raise StorageWriteError(
                f"cannot save the comment of {repository.full_name}#{number}"
            ) from error


class PostgresRunHistory:
    """Finished runs and PR merges in their tables (the RunHistory port, ADR-0016)."""

    def __init__(self, bind: Engine | Connection) -> None:
        self.bind = bind

    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        """Insert the run, its document checks and their statuses in one transaction."""
        try:
            # new_run_id() makes a uuid4 as 32 hex characters; the column keeps it as a uuid.
            run_id = uuid.UUID(run.run_id)
            with open_session(self.bind) as session, session.begin():
                repository_id = save_repository_row(session, tenant_id, run.repository)
                session.execute(
                    insert(AnalysisRunRow).values(
                        run_id=run_id,
                        tenant_id=tenant_id,
                        repository_id=repository_id,
                        pull_request_number=run.pull_request_number,
                        trigger=run.trigger,
                        delivery_id=run.delivery_id,
                        base_sha=run.base_sha,
                        head_sha=run.head_sha,
                        diff_hash=run.diff_hash,
                        diff_characters=run.diff_characters,
                        masked_secret_counts=run.masked_secret_counts,
                        check_prompt_version=run.check_prompt_version,
                        provider=run.provider,
                        model=run.model,
                        outcome=run.outcome,
                        error_type=run.error_type,
                        made_llm_call=run.made_llm_call,
                        cost_usd=run.cost_usd,
                        started_at=run.started_at,
                        finished_at=run.finished_at,
                    )
                )
                for document_check in run.document_checks:
                    insert_document_check(session, tenant_id, run_id, document_check)
        # ValueError: a run id not a UUID, or a repository of another tenant. SQLAlchemyError:
        # the database is down, or a key or a check refused a row.
        except (ValueError, SQLAlchemyError) as error:
            raise StorageWriteError(f"cannot save run {run.run_id}") from error

    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        """Insert the merge; return False when this PR's merge is stored already."""
        try:
            with open_session(self.bind) as session, session.begin():
                repository_id = save_repository_row(session, tenant_id, merge.repository)
                # ON CONFLICT DO NOTHING: a PR is merged once, so a delivery sent again adds no
                # second row and is no error (AP-7).
                statement = (
                    insert(PullRequestMergeRow)
                    .values(
                        tenant_id=tenant_id,
                        repository_id=repository_id,
                        pull_request_number=merge.pull_request_number,
                        merged_at=merge.merged_at,
                        merge_commit_sha=merge.merge_commit_sha,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "repository_id", "pull_request_number"]
                    )
                    .returning(PullRequestMergeRow.pull_request_number)
                )
                inserted_number = session.scalar(statement)
        except (ValueError, SQLAlchemyError) as error:
            raise StorageWriteError(
                f"cannot save the merge of {merge.repository.full_name}#{merge.pull_request_number}"
            ) from error
        # No row back means the merge was there already.
        return inserted_number is not None

    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        """Return the latest statuses per requirement id, from the newest run of each PR."""
        query = make_latest_statuses_query(tenant_id, document, up_to_version)
        with open_session(self.bind) as session:
            rows = session.execute(query).all()
        return [
            JudgedStatus(
                status=RequirementStatus(
                    req_id=row.req_id,
                    status=row.status,
                    reason=row.reason,
                    diff_quote=row.diff_quote,
                ),
                repository=RepositoryKey(
                    host=row.host, external_id=row.external_id, full_name=row.full_name
                ).identity,
                pull_request_number=row.pull_request_number,
                is_merged=row.is_merged,
                # The column keeps a uuid; the rest of the code uses its 32 hex characters.
                run_id=row.run_id.hex,
                finished_at=row.finished_at,
            )
            for row in rows
        ]


def make_latest_statuses_query(
    tenant_id: str, document: DocumentKey, up_to_version: int
) -> Select[Any]:
    """Return the SELECT behind load_latest_statuses(): one query for the whole document.

    One query, not one per requirement (no N+1), with the two steps of choose_shown_statuses() in
    domain/checklist.py: the first row_number() finds the newest run of each PR per requirement id,
    the second ranks what is left per (requirement id, decisive or not). Every table is filtered by tenant_id. The merge table is joined with LEFT
    JOIN, so a PR without a merge row (open or abandoned) still gives its statuses.
    """
    rank_in_pull_request = (
        func.row_number()
        .over(
            partition_by=(
                RequirementRow.req_id,
                AnalysisRunRow.repository_id,
                AnalysisRunRow.pull_request_number,
            ),
            order_by=(AnalysisRunRow.finished_at.desc(), AnalysisRunRow.run_id.desc()),
        )
        .label("rank_in_pull_request")
    )
    judged_statuses = (
        select(
            RequirementRow.req_id,
            RequirementStatusRow.status,
            RequirementStatusRow.reason,
            RequirementStatusRow.diff_quote,
            RepositoryRow.host,
            RepositoryRow.external_id,
            RepositoryRow.full_name,
            AnalysisRunRow.pull_request_number,
            AnalysisRunRow.run_id,
            AnalysisRunRow.finished_at,
            PullRequestMergeRow.merged_at.is_not(None).label("is_merged"),
            rank_in_pull_request,
        )
        .select_from(RequirementStatusRow)
        .join(
            RequirementRow,
            and_(
                RequirementRow.tenant_id == RequirementStatusRow.tenant_id,
                RequirementRow.id == RequirementStatusRow.requirement_id,
            ),
        )
        .join(
            RunDocumentCheckRow,
            and_(
                RunDocumentCheckRow.tenant_id == RequirementStatusRow.tenant_id,
                RunDocumentCheckRow.id == RequirementStatusRow.run_document_check_id,
            ),
        )
        .join(
            AnalysisRunRow,
            and_(
                AnalysisRunRow.tenant_id == RunDocumentCheckRow.tenant_id,
                AnalysisRunRow.run_id == RunDocumentCheckRow.run_id,
            ),
        )
        .join(
            RepositoryRow,
            and_(
                RepositoryRow.tenant_id == AnalysisRunRow.tenant_id,
                RepositoryRow.id == AnalysisRunRow.repository_id,
            ),
        )
        .join(
            RequirementSetRow,
            and_(
                RequirementSetRow.tenant_id == RequirementStatusRow.tenant_id,
                RequirementSetRow.id == RequirementStatusRow.requirement_set_id,
            ),
        )
        .join(
            SnapshotRow,
            and_(
                SnapshotRow.tenant_id == RequirementSetRow.tenant_id,
                SnapshotRow.id == RequirementSetRow.snapshot_id,
            ),
        )
        .outerjoin(
            PullRequestMergeRow,
            and_(
                PullRequestMergeRow.tenant_id == AnalysisRunRow.tenant_id,
                PullRequestMergeRow.repository_id == AnalysisRunRow.repository_id,
                PullRequestMergeRow.pull_request_number == AnalysisRunRow.pull_request_number,
            ),
        )
        .where(
            RequirementStatusRow.tenant_id == tenant_id,
            RequirementSetRow.source_document_id
            == make_document_id_query(tenant_id, document).scalar_subquery(),
            SnapshotRow.version_number <= up_to_version,
            # Only a published run keeps statuses today; the filter says so for the reader.
            AnalysisRunRow.outcome == "published",
            # A run without a PR (a CLI check, later) has no source to show.
            AnalysisRunRow.pull_request_number.is_not(None),
        )
        .subquery()
    )
    rank_among_pull_requests = (
        func.row_number()
        .over(
            partition_by=(
                judged_statuses.c.req_id,
                judged_statuses.c.status.in_(DECISIVE_STATUSES),
            ),
            order_by=(judged_statuses.c.finished_at.desc(), judged_statuses.c.run_id.desc()),
        )
        .label("rank_among_pull_requests")
    )
    ranked_statuses = (
        select(judged_statuses, rank_among_pull_requests)
        .where(judged_statuses.c.rank_in_pull_request == 1)
        .subquery()
    )
    return (
        select(ranked_statuses)
        .where(ranked_statuses.c.rank_among_pull_requests <= STATUSES_KEPT_PER_KIND)
        .order_by(ranked_statuses.c.req_id, ranked_statuses.c.finished_at)
    )


def make_code_selection_json(
    code_selection: dict[str, list[SelectedChunkRecord]] | None,
) -> dict[str, list[dict[str, Any]]] | None:
    """Return the selection of a check on retrieved code as JSON values, or None for none."""
    if code_selection is None:
        return None
    return {
        req_id: [chunk_record.model_dump(mode="json") for chunk_record in chunk_records]
        for req_id, chunk_records in code_selection.items()
    }


def insert_document_check(
    session: Session, tenant_id: str, run_id: uuid.UUID, document_check: DocumentCheckRecord
) -> None:
    """Insert one document check of a run and a status row per requirement it names."""
    check_result = document_check.check_result
    check_id = session.scalar(
        insert(RunDocumentCheckRow)
        .values(
            tenant_id=tenant_id,
            run_id=run_id,
            requirement_set_id=document_check.requirement_set_id,
            cache_key=document_check.cache_key,
            from_cache=document_check.from_cache,
            undocumented_behaviour=check_result.undocumented_behaviour,
            code_selection=make_code_selection_json(document_check.code_selection),
        )
        .returning(RunDocumentCheckRow.id)
    )
    # A status names its requirement by display id; the row needs the requirement's own id in
    # the same set (the pinned key of requirement_statuses).
    requirement_query = select(RequirementRow.req_id, RequirementRow.id).where(
        RequirementRow.tenant_id == tenant_id,
        RequirementRow.requirement_set_id == document_check.requirement_set_id,
    )
    requirement_ids = {row.req_id: row.id for row in session.execute(requirement_query)}
    status_values = []
    for requirement_status in check_result.statuses:
        requirement_id = requirement_ids.get(requirement_status.req_id)
        if requirement_id is None:
            # A requirement accepted earlier that the newest extraction lost (ADR-0018): it is
            # checked, but it has no row in this set, so its status cannot point to one.
            logger.info(
                "run %s: %s is not in requirement set %d: its status is not stored",
                run_id.hex,
                requirement_status.req_id,
                document_check.requirement_set_id,
            )
            continue
        status_values.append(
            {
                "tenant_id": tenant_id,
                "run_document_check_id": check_id,
                "requirement_set_id": document_check.requirement_set_id,
                "requirement_id": requirement_id,
                "status": requirement_status.status,
                "reason": requirement_status.reason,
                "diff_quote": requirement_status.diff_quote,
            }
        )
    if status_values:
        session.execute(insert(RequirementStatusRow), status_values)
