"""The search query cache in a real PostgreSQL: a second run of the code search asks no LLM."""

import json

import pytest
from sqlalchemy import func, select, update

from prdrift.adapters.storage.postgres import SearchQueryRow
from prdrift.adapters.storage.postgres_records import PostgresSearchQueryCache
from prdrift.application.accounting import LOCAL_TENANT_ID, JsonLinesLedger
from prdrift.application.search_queries import (
    QueryRewrite,
    SearchQueryMaker,
    make_search_query_key,
)
from prdrift.application.storage_errors import StorageWriteError
from tests.fakes import FakeLLMClient

OTHER_TENANT_ID = "other-company"
ANSWER = json.dumps({"english_text": "Orders are capped.", "keywords": ["cap", "order_total"]})


def make_key(text: str = "A rule."):
    return make_search_query_key(text, "v1", "groq", "llama")


def test_saved_rewrite_is_loaded_with_its_key_parts_as_columns(connection):
    cache = PostgresSearchQueryCache(connection)
    rewrite = QueryRewrite(english_text="A rule.", keywords=["rule"])

    cache.save_query_rewrite(LOCAL_TENANT_ID, make_key(), rewrite)

    assert cache.load_query_rewrite(LOCAL_TENANT_ID, make_key()) == rewrite
    row = connection.execute(select(SearchQueryRow)).one()
    assert (row.prompt_version, row.provider, row.model) == ("v1", "groq", "llama")


def test_another_tenant_never_sees_the_entry(connection):
    cache = PostgresSearchQueryCache(connection)
    cache.save_query_rewrite(
        LOCAL_TENANT_ID, make_key(), QueryRewrite(english_text="A.", keywords=[])
    )

    assert cache.load_query_rewrite(OTHER_TENANT_ID, make_key()) is None


def test_saving_the_same_key_again_overwrites_the_entry(connection):
    cache = PostgresSearchQueryCache(connection)
    cache.save_query_rewrite(
        LOCAL_TENANT_ID, make_key(), QueryRewrite(english_text="One.", keywords=[])
    )

    cache.save_query_rewrite(
        LOCAL_TENANT_ID, make_key(), QueryRewrite(english_text="Two.", keywords=[])
    )

    assert cache.load_query_rewrite(LOCAL_TENANT_ID, make_key()) == QueryRewrite(
        english_text="Two.", keywords=[]
    )
    assert connection.scalar(select(func.count()).select_from(SearchQueryRow)) == 1


def test_damaged_entry_is_a_logged_miss(connection, caplog):
    cache = PostgresSearchQueryCache(connection)
    cache.save_query_rewrite(
        LOCAL_TENANT_ID, make_key(), QueryRewrite(english_text="A.", keywords=[])
    )
    connection.execute(update(SearchQueryRow).values(keywords={"not": "a list"}))

    assert cache.load_query_rewrite(LOCAL_TENANT_ID, make_key()) is None
    assert "ignored a damaged search query entry" in caplog.text


def test_failed_write_raises_the_storage_error(connection):
    # A key that is not a sha256: the table's CHECK refuses the row.
    bad_key = make_key().model_copy(update={"query_key": "not-a-hash"})

    with pytest.raises(StorageWriteError, match="cannot save the search query"):
        PostgresSearchQueryCache(connection).save_query_rewrite(
            LOCAL_TENANT_ID, bad_key, QueryRewrite(english_text="A.", keywords=[])
        )


def test_a_second_run_takes_the_query_from_the_table_with_no_llm_call(connection, tmp_path):
    def make_maker(llm_client: FakeLLMClient) -> SearchQueryMaker:
        return SearchQueryMaker(
            tenant_id=LOCAL_TENANT_ID,
            cache=PostgresSearchQueryCache(connection),
            llm_client=llm_client,
            run_id="run-1",
            ledger=JsonLinesLedger(tmp_path / "ledger.jsonl"),
            run_entries=[],
        )

    first_client = FakeLLMClient(ANSWER)
    first_queries = make_maker(first_client).make_search_queries(["Der Auftrag ist begrenzt."])
    second_client = FakeLLMClient(ANSWER)

    second_queries = make_maker(second_client).make_search_queries(["Der Auftrag ist begrenzt."])

    assert (first_client.call_count, second_client.call_count) == (1, 0)
    assert (
        second_queries
        == first_queries
        == {"Der Auftrag ist begrenzt.": "Orders are capped.\ncap order_total"}
    )
