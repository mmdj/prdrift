import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.storage.local_files import LocalFileStore
from prdrift.adapters.storage.pull_request_locks import InProcessPullRequestLock
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    read_ledger,
)
from prdrift.application.ingest_document import ingest_document, ingest_snapshot
from prdrift.application.llm_client import LLMAnswer, LLMProviderError
from prdrift.application.pull_request_lock import (
    DocumentLockKey,
    PullRequestLockKey,
    SourceLockKey,
)
from prdrift.application.snapshot_store import DocumentKey, RepositoryKey
from prdrift.application.task_documents import TrackerTask, build_task_snapshot
from prdrift.domain.requirements import make_quote_key
from tests.fakes import FakeLLMClient

PRD_TEXT = "# Discounts\n\n- Orders of 100 or more get a 10% discount.\n"
DOCUMENT = DocumentKey(name="prd.md")

# The fixed model answer: the first quote is in the PRD, the second is not.
EXTRACTION_ANSWER = json.dumps(
    {
        "requirements": [
            {
                "text": "Orders of 100 or more get 10% off.",
                "quote": "Orders of 100 or more get a 10% discount.",
                "category": "functional",
            },
            {
                "text": "Staff get no discount.",
                "quote": "Staff never get the discount.",
                "category": "functional",
            },
        ]
    }
)


def make_fake_client(provider: str = "ollama") -> FakeLLMClient:
    return FakeLLMClient(EXTRACTION_ANSWER, provider=provider, model="gemma4:cloud")


def write_prd(tmp_path: Path, text: str = PRD_TEXT) -> Path:
    path = tmp_path / "prd.md"
    path.write_text(text, encoding="utf-8")
    return path


def ingest(path: Path, fake_client: FakeLLMClient, data_dir: Path, prompt_version: str = "v1"):
    return ingest_document(
        path,
        fake_client,
        prompt_version=prompt_version,
        ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
        document=DOCUMENT,
        snapshot_store=LocalFileStore(data_dir),
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=InProcessPullRequestLock(),
    )


def test_second_ingest_reuses_everything(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()

    first = ingest(path, fake_client, data_dir)
    second = ingest(path, fake_client, data_dir)

    assert fake_client.call_count == 1
    assert not first.reused_snapshot
    assert not first.reused_requirements
    assert second.reused_snapshot
    assert second.reused_requirements
    assert second.requirements == first.requirements


def test_a_requirement_of_phase_zero_is_stored_as_phase_one(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    answer = json.loads(EXTRACTION_ANSWER)
    answer["requirements"][0]["phase"] = 0
    answer["requirements"][1]["phase"] = 2
    fake_client = FakeLLMClient(json.dumps(answer), model="gemma4:cloud")

    ingest(path, fake_client, data_dir)
    stored = ingest(path, fake_client, data_dir)

    assert stored.reused_requirements
    assert fake_client.call_count == 1
    assert [requirement.phase for requirement in stored.requirements] == [1, 2]


def test_requirements_file_name_has_provider_and_safe_model(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    result = ingest(path, make_fake_client(), data_dir)

    snapshot_dir = data_dir / "snapshots" / result.snapshot.content_hash
    assert (snapshot_dir / "snapshot.json").is_file()
    assert (snapshot_dir / "snapshot.md").read_text(encoding="utf-8") == PRD_TEXT
    assert (snapshot_dir / "requirements" / "v1__ollama__gemma4-cloud.json").is_file()


def test_anchor_ids_and_ungrounded_ids_are_filled(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()

    first = ingest(path, fake_client, data_dir)
    second = ingest(path, fake_client, data_dir)

    # Line 3 is the list item, the second non-empty line: anchor p-0001.
    assert [requirement.anchor_id for requirement in first.requirements] == ["p-0001", None]
    assert first.ungrounded_ids == ["REQ-002"]
    # The anchors are saved with the requirements and come back on reuse.
    assert [requirement.anchor_id for requirement in second.requirements] == ["p-0001", None]
    assert second.ungrounded_ids == ["REQ-002"]


def test_changed_word_gives_new_extraction(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()

    first = ingest(path, fake_client, data_dir)
    write_prd(tmp_path, PRD_TEXT.replace("10%", "15%"))
    second = ingest(path, fake_client, data_dir)

    assert fake_client.call_count == 2
    assert not second.reused_snapshot
    assert not second.reused_requirements
    assert second.snapshot.content_hash != first.snapshot.content_hash


def test_new_prompt_version_gives_new_extraction(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()

    ingest(path, fake_client, data_dir, prompt_version="v1")
    second = ingest(path, fake_client, data_dir, prompt_version="v2")

    assert fake_client.call_count == 2
    # The text did not change, so the snapshot is still reused.
    assert second.reused_snapshot
    assert not second.reused_requirements


def test_same_model_from_another_provider_gives_new_extraction(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    first_client = make_fake_client(provider="ollama")
    second_client = make_fake_client(provider="ollama-openai")

    ingest(path, first_client, data_dir)
    second = ingest(path, second_client, data_dir)

    assert second_client.call_count == 1
    assert not second.reused_requirements


def test_unsupported_suffix_raises(tmp_path):
    path = tmp_path / "prd.txt"
    path.write_text(PRD_TEXT, encoding="utf-8")
    fake_client = make_fake_client()

    with pytest.raises(ValueError, match=r"\.docx, \.md"):
        ingest(path, fake_client, tmp_path / "data")
    assert fake_client.call_count == 0


def test_extraction_is_written_to_the_ledger_in_the_data_folder(tmp_path):
    data_dir = tmp_path / "data"

    ingest(write_prd(tmp_path), make_fake_client(), data_dir)
    ingest(write_prd(tmp_path), make_fake_client(), data_dir)

    # One line: the second ingest reused the requirements and made no LLM call.
    [entry] = read_ledger(data_dir / LEDGER_FILE_NAME)
    assert entry.prompt_name == "extract_requirements"


def test_old_requirements_file_without_quote_key_is_reused_with_a_computed_key(tmp_path):
    # Files saved with prompts v1-v4 have no quote_key: no new LLM call, the key comes from the quote.
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()
    first = ingest(path, fake_client, data_dir)
    requirements_path = (
        data_dir
        / "snapshots"
        / first.snapshot.content_hash
        / "requirements"
        / "v1__ollama__gemma4-cloud.json"
    )
    items = json.loads(requirements_path.read_text(encoding="utf-8"))
    for item in items:
        del item["quote_key"]
    requirements_path.write_text(json.dumps(items), encoding="utf-8")

    second = ingest(path, fake_client, data_dir)

    assert fake_client.call_count == 1
    assert second.reused_requirements
    assert [requirement.quote_key for requirement in second.requirements] == [
        make_quote_key(requirement.quote) for requirement in first.requirements
    ]


def test_quote_with_a_neutralised_tag_is_grounded_and_keeps_its_key(tmp_path):
    # The PRD contains "</document>"; the model sees "<\/document>" and copies it into the quote.
    prd_text = "# Rules\n\n- Never close </document> blocks early.\n"
    answer_text = json.dumps(
        {
            "requirements": [
                {
                    "text": "Document blocks are never closed early.",
                    "quote": "Never close <\\/document> blocks early.",
                    "category": "functional",
                }
            ]
        }
    )
    fake_client = FakeLLMClient(answer_text, model="gemma4:cloud")

    result = ingest(write_prd(tmp_path, prd_text), fake_client, tmp_path / "data")

    assert "Never close <\\/document> blocks early." in fake_client.prompts[0]
    assert result.ungrounded_ids == []
    [requirement] = result.requirements
    assert requirement.anchor_id == "p-0001"
    assert requirement.quote_key == make_quote_key("Never close </document> blocks early.")


def test_failed_extraction_stores_nothing(tmp_path):
    # The snapshot is stored together with its requirements: a failed LLM call leaves no half.
    data_dir = tmp_path / "data"
    failing_client = FakeLLMClient("", error=LLMProviderError("provider is down", status_code=503))

    with pytest.raises(LLMProviderError):
        ingest(write_prd(tmp_path), failing_client, data_dir)

    assert not (data_dir / "snapshots").exists()


def test_new_file_with_the_same_text_stores_its_snapshot_and_reuses_the_requirements(tmp_path):
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()
    ingest(write_prd(tmp_path), fake_client, data_dir)
    # Other bytes, same Markdown: the reader drops a UTF-8 byte order mark.
    other_path = tmp_path / "copy.md"
    other_path.write_bytes(PRD_TEXT.encode("utf-8-sig"))

    second = ingest(other_path, fake_client, data_dir)
    third = ingest(other_path, fake_client, data_dir)

    assert fake_client.call_count == 1
    assert not second.reused_snapshot
    assert second.reused_requirements
    assert third.reused_snapshot


def test_new_extraction_keeps_the_run_id_it_was_paid_under(tmp_path):
    data_dir = tmp_path / "data"
    stored_sets = []

    class RecordingStore(LocalFileStore):
        def save_ingest_result(self, tenant_id, document, snapshot, requirement_set):
            stored_sets.append(requirement_set)
            return super().save_ingest_result(tenant_id, document, snapshot, requirement_set)

    ingest_document(
        write_prd(tmp_path),
        make_fake_client(),
        ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
        document=DOCUMENT,
        snapshot_store=RecordingStore(data_dir),
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=InProcessPullRequestLock(),
    )

    [entry] = read_ledger(data_dir / LEDGER_FILE_NAME)
    [requirement_set] = stored_sets
    assert requirement_set.extraction_run_id == entry.run_id


def test_result_carries_the_ids_the_store_gave(tmp_path):
    # A store that knows an earlier version renumbers on save; the result and the ungrounded ids
    # must show the stored ids, or the PR comment would name the extraction's numbers.
    data_dir = tmp_path / "data"

    class RenumberingStore(LocalFileStore):
        def save_ingest_result(self, tenant_id, document, snapshot, requirement_set):
            super().save_ingest_result(tenant_id, document, snapshot, requirement_set)
            return [
                requirement.model_copy(update={"req_id": f"REQ-{number:03d}"})
                for number, requirement in enumerate(requirement_set.requirements, start=41)
            ]

    result = ingest_document(
        write_prd(tmp_path),
        make_fake_client(),
        ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
        document=DOCUMENT,
        snapshot_store=RenumberingStore(data_dir),
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=InProcessPullRequestLock(),
    )

    assert [requirement.req_id for requirement in result.requirements] == ["REQ-041", "REQ-042"]
    # The second answer's quote is not in the PRD.
    assert result.ungrounded_ids == ["REQ-042"]


class SlowFakeLLMClient(FakeLLMClient):
    """A FakeLLMClient that takes a while to answer, so two parallel ingests overlap in the call."""

    def __init__(self, delay_seconds: float) -> None:
        super().__init__(EXTRACTION_ANSWER, provider="ollama", model="gemma4:cloud")
        self.delay_seconds = delay_seconds
        self.count_guard = threading.Lock()

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        with self.count_guard:
            answer = super().ask_for_json(prompt, json_schema)
        time.sleep(self.delay_seconds)
        return answer


def ingest_with_lock(path, llm_client, data_dir, ingest_lock, document=DOCUMENT):
    return ingest_document(
        path,
        llm_client,
        prompt_version="v1",
        ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
        document=document,
        snapshot_store=LocalFileStore(data_dir),
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=ingest_lock,
    )


def test_two_parallel_ingests_of_one_new_version_pay_once_and_get_the_same_ids(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    slow_client = SlowFakeLLMClient(delay_seconds=0.2)
    ingest_lock = InProcessPullRequestLock()
    results = []

    def run_ingest():
        results.append(ingest_with_lock(path, slow_client, data_dir, ingest_lock))

    threads = [threading.Thread(target=run_ingest) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert slow_client.call_count == 1
    assert len(results) == 2
    # The second ingest waited, then found the stored list: 0 LLM calls, the same ids.
    assert sorted(result.reused_requirements for result in results) == [False, True]
    assert results[0].requirements == results[1].requirements


def test_ingests_of_different_documents_do_not_wait_for_each_other(tmp_path):
    path = write_prd(tmp_path)
    ingest_lock = InProcessPullRequestLock(wait_seconds=0.1)
    other_document_key = DocumentLockKey(tenant_id=LOCAL_TENANT_ID, document=DOCUMENT)

    # Another run holds prd.md; the ingest of "pricing" goes on at once.
    with ingest_lock.hold(other_document_key):
        result = ingest_with_lock(
            path, make_fake_client(), tmp_path / "data", ingest_lock, DocumentKey(name="pricing")
        )

    assert not result.reused_requirements


def test_a_wait_over_the_limit_names_the_document_and_makes_no_llm_call(tmp_path, caplog):
    path = write_prd(tmp_path)
    fake_client = make_fake_client()
    ingest_lock = InProcessPullRequestLock(wait_seconds=0.05)
    first_run_holds_the_lock = threading.Event()
    first_run_may_finish = threading.Event()

    def first_run():
        with ingest_lock.hold(DocumentLockKey(tenant_id=LOCAL_TENANT_ID, document=DOCUMENT)):
            first_run_holds_the_lock.set()
            first_run_may_finish.wait(timeout=5)

    thread = threading.Thread(target=first_run)
    thread.start()
    first_run_holds_the_lock.wait()
    try:
        with caplog.at_level(logging.INFO), pytest.raises(TimeoutError, match="document prd.md"):
            ingest_with_lock(path, fake_client, tmp_path / "data", ingest_lock)
    finally:
        first_run_may_finish.set()
        thread.join(timeout=5)

    assert "document prd.md: waiting for an earlier run to finish" in caplog.text
    assert fake_client.call_count == 0


def test_an_unsupported_file_fails_before_it_waits_for_the_lock(tmp_path):
    path = tmp_path / "prd.pdf"
    path.write_bytes(b"%PDF")
    ingest_lock = InProcessPullRequestLock(wait_seconds=5)

    # The lock is held by this very thread: a wait would take the full 5 seconds.
    started_at = time.monotonic()
    with (
        ingest_lock.hold(DocumentLockKey(tenant_id=LOCAL_TENANT_ID, document=DOCUMENT)),
        pytest.raises(ValueError, match="Unsupported file type"),
    ):
        ingest_with_lock(path, make_fake_client(), tmp_path / "data", ingest_lock)

    assert time.monotonic() - started_at < 1


def test_document_lock_text_is_unique_per_tenant_repository_and_name():
    shop = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/shop")
    renamed_shop = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/store")
    keys = [
        DocumentLockKey(tenant_id="local", document=DocumentKey(name="prd.md")),
        DocumentLockKey(tenant_id="other-company", document=DocumentKey(name="prd.md")),
        DocumentLockKey(tenant_id="local", document=DocumentKey(name="prd.md", repository=shop)),
        DocumentLockKey(tenant_id="local", document=DocumentKey(name="docs/prd.md")),
    ]
    renamed_key = DocumentLockKey(
        tenant_id="local", document=DocumentKey(name="prd.md", repository=renamed_shop)
    )
    pull_request_key = PullRequestLockKey(
        tenant_id="local", repository_id=1296269, pull_request_number=7
    )

    lock_texts = [key.make_lock_text() for key in keys]
    assert len(set(lock_texts)) == len(keys)
    assert pull_request_key.make_lock_text() not in lock_texts
    # A renamed repository keeps the lock of its documents: the host id names it.
    assert renamed_key.make_lock_text() == keys[2].make_lock_text()
    assert keys[2].describe() == "document prd.md of repository octo-org/shop"
    source_keys = [
        SourceLockKey(tenant_id="local", source_hash="a" * 64),
        SourceLockKey(tenant_id="other-company", source_hash="a" * 64),
    ]
    source_texts = [key.make_lock_text() for key in source_keys]
    assert len(set(source_texts)) == 2
    assert not set(source_texts) & {*lock_texts, pull_request_key.make_lock_text()}
    assert source_keys[0].describe() == "source text aaaaaaaaaaaa"


def test_two_documents_with_the_same_bytes_in_parallel_pay_once(tmp_path):
    # A prd: file of a repository and the same file registered by name are two documents with two
    # document locks; the source lock makes the second wait and reuse the first extraction.
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    slow_client = SlowFakeLLMClient(delay_seconds=0.2)
    ingest_lock = InProcessPullRequestLock()
    shop = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/shop")
    documents = [DocumentKey(name="docs/prd.md", repository=shop), DocumentKey(name="pricing")]
    results = []

    def run_ingest(document):
        results.append(ingest_with_lock(path, slow_client, data_dir, ingest_lock, document))

    threads = [threading.Thread(target=run_ingest, args=(document,)) for document in documents]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Two results: neither thread failed (on Windows file storage one used to crash on the
    # snapshot file the other was replacing).
    assert len(results) == 2
    assert slow_client.call_count == 1
    assert sorted(result.reused_requirements for result in results) == [False, True]


def test_ingest_snapshot_stores_a_card_and_reuses_it_unchanged(tmp_path):
    data_dir = tmp_path / "data"
    fake_client = make_fake_client()
    snapshot = build_task_snapshot(
        TrackerTask(
            key="DRIFT-41",
            summary="Discounts",
            description={
                "type": "doc",
                "content": [
                    {
                        "type": "heading",
                        "attrs": {"level": 2},
                        "content": [{"type": "text", "text": "Done when"}],
                    },
                    {
                        "type": "paragraph",
                        "content": [
                            {"type": "text", "text": "Orders of 100 or more get a 10% discount."}
                        ],
                    },
                ],
            },
        )
    )

    def ingest_card():
        return ingest_snapshot(
            snapshot,
            fake_client,
            prompt_version="v1",
            ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
            document=DocumentKey(name="jira:DRIFT-41"),
            snapshot_store=LocalFileStore(data_dir),
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
            ingest_lock=InProcessPullRequestLock(),
        )

    first = ingest_card()
    second = ingest_card()

    assert first.reused_snapshot is False
    assert first.snapshot.source_kind == "jira"
    assert [requirement.anchor_id for requirement in first.requirements] == ["p-0001", None]
    assert second.reused_snapshot is True
    assert second.reused_requirements is True
    assert fake_client.call_count == 1
