import json
from importlib.metadata import version

import pytest
from fastapi.testclient import TestClient

from prdrift import config
from prdrift.application import accounting
from prdrift.application.accounting import LEDGER_FILE_NAME, read_ledger
from prdrift.application.llm_client import (
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
)
from prdrift.domain.cost import compute_cost_usd
from prdrift.domain.requirements import make_quote_key
from prdrift.entrypoints.api import checks
from prdrift.entrypoints.api.app import app
from prdrift.entrypoints.api.dependencies import get_data_dir, get_llm_client_factory
from tests.fakes import FakeLLMClient, make_requirement

DIFF_TEXT = "+    if total >= 100:\n+        rate = 0.10\n"
CHECK_ANSWER = json.dumps(
    {
        "statuses": [
            {
                "req_id": "REQ-001",
                "status": "DONE",
                "reason": "The rate is 10% from 100.",
                "diff_quote": "rate = 0.10",
            }
        ],
        "undocumented_behaviour": [],
    }
)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def use_fake_client(fake_client):
    # The endpoint gets its factory from get_llm_client_factory(); the override gives it one that
    # always returns the fake. tests/conftest.py clears the overrides after every test.
    def make_fake_client(provider, model):
        return fake_client

    app.dependency_overrides[get_llm_client_factory] = lambda: make_fake_client


def make_requirement_item(req_id="REQ-001", **changes):
    # As `prdrift ingest` stores a requirement, without quote_key: the server computes it.
    requirement = make_requirement(
        req_id=req_id,
        text="Orders of 100 or more get 10% off.",
        quote="Orders of 100 or more get a 10% discount.",
    )
    return {**requirement.model_dump(exclude={"quote_key"}), **changes}


def make_check_body(**changes):
    body = {"requirements": [make_requirement_item()], "diff": DIFF_TEXT}
    return {**body, **changes}


def test_health_returns_ok_and_the_package_version(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": version("prdrift")}


def test_check_returns_statuses_and_the_run_id_of_its_ledger_line(client):
    use_fake_client(FakeLLMClient(CHECK_ANSWER, input_tokens=50, output_tokens=20))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 200
    result = response.json()
    assert [(status["req_id"], status["status"]) for status in result["statuses"]] == [
        ("REQ-001", "DONE")
    ]
    assert result["undocumented_behaviour"] == []
    assert (result["input_tokens"], result["output_tokens"]) == (50, 20)
    # The fake is a free provider ("ollama").
    assert result["cost_usd"] is None
    ledger_entries = read_ledger(config.DATA_DIR / LEDGER_FILE_NAME)
    assert [entry.run_id for entry in ledger_entries] == [result["run_id"]]


def test_a_paid_check_with_a_lost_ledger_line_returns_its_full_cost(client, monkeypatch):
    def fail_to_write(entry, ledger_path=None):
        raise OSError("disk full")

    monkeypatch.setattr(accounting, "append_ledger_entry", fail_to_write)
    use_fake_client(
        FakeLLMClient(
            CHECK_ANSWER,
            provider="anthropic",
            model="claude-opus-5-5",
            input_tokens=1000,
            output_tokens=100,
        )
    )

    response = client.post("/v1/checks", json=make_check_body())

    # The response sums the check's entries in memory, so the lost line changes nothing.
    assert response.status_code == 200
    result = response.json()
    assert (result["input_tokens"], result["output_tokens"]) == (1000, 100)
    assert result["cost_usd"] == pytest.approx(
        compute_cost_usd("anthropic", "claude-opus-5-5", 1000, 100)
    )
    assert read_ledger(config.DATA_DIR / LEDGER_FILE_NAME) == []


def test_check_uses_the_llm_client_factory_from_the_override(client):
    # Proves that the override reaches the endpoint: if the real factory were used, the fake
    # would count no calls and the factory below would see no request.
    fake_client = FakeLLMClient(CHECK_ANSWER)
    factory_calls = []

    def make_counting_client(provider, model):
        factory_calls.append((provider, model))
        return fake_client

    app.dependency_overrides[get_llm_client_factory] = lambda: make_counting_client

    response = client.post(
        "/v1/checks", json=make_check_body(provider="ollama", model="test-model")
    )

    assert response.status_code == 200
    assert factory_calls == [("ollama", "test-model")]
    assert fake_client.call_count == 1


def test_check_writes_the_ledger_to_the_data_dir_from_the_override(client, tmp_path):
    other_data_dir = tmp_path / "other_data"
    app.dependency_overrides[get_data_dir] = lambda: other_data_dir
    use_fake_client(FakeLLMClient(CHECK_ANSWER))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 200
    ledger_entries = read_ledger(other_data_dir / LEDGER_FILE_NAME)
    assert [entry.run_id for entry in ledger_entries] == [response.json()["run_id"]]
    # The folder from config is not used when the dependency says otherwise.
    assert not (config.DATA_DIR / LEDGER_FILE_NAME).exists()


def test_empty_requirements_list_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)

    response = client.post("/v1/checks", json=make_check_body(requirements=[]))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_too_long_diff_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)
    too_long_diff = "+" * (checks.MAX_DIFF_CHARACTERS + 1)

    response = client.post("/v1/checks", json=make_check_body(diff=too_long_diff))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_unknown_provider_is_422_with_the_allowed_names(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)

    response = client.post("/v1/checks", json=make_check_body(provider="openai"))

    assert response.status_code == 422
    message = response.json()["detail"][0]["msg"]
    assert "unknown LLM provider 'openai'" in message
    assert "allowed: ollama, ollama-openai, groq, cloudflare, anthropic" in message
    assert fake_client.call_count == 0


def test_llm_timeout_is_504(client):
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=120.2)
    use_fake_client(FakeLLMClient("", error=error))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 504
    body = response.json()
    assert body["detail"].startswith("ollama/gemma4:cloud did not answer in 120 s")
    # The failed call is in the ledger under the run id the caller got.
    ledger_entries = read_ledger(config.DATA_DIR / LEDGER_FILE_NAME)
    assert [entry.run_id for entry in ledger_entries] == [body["run_id"]]


@pytest.mark.parametrize(
    ("error", "expected_detail"),
    [
        (
            LLMProviderError("groq: bad request of org_01madeup", status_code=400),
            "the LLM provider refused the request (HTTP 400)",
        ),
        (
            LLMResponseError("groq: the answer for org_01madeup is not JSON"),
            "the LLM's answer could not be used",
        ),
    ],
)
def test_provider_or_response_error_is_502_without_its_text(client, caplog, error, expected_detail):
    use_fake_client(FakeLLMClient("", error=error))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 502
    body = response.json()
    assert body["detail"] == expected_detail
    assert len(body["run_id"]) == 32
    # The provider's own text, which may name the account, goes to the log only.
    assert "org_01madeup" not in response.text
    assert "org_01madeup" in caplog.text


def test_answer_that_breaks_the_schema_is_502(client):
    broken_answer = '{"statuses": "all done", "undocumented_behaviour": []}'
    use_fake_client(FakeLLMClient(broken_answer))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 502
    assert response.json()["detail"] == "the model's answer does not match CheckResult"


def test_unexpected_error_is_500_without_its_text(client, caplog):
    secret_text = "token sk-test-123 in C:/secret/path"
    use_fake_client(FakeLLMClient("", error=RuntimeError(secret_text)))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "internal error, see the server log"
    assert len(body["run_id"]) == 32
    assert secret_text not in response.text
    # The full error goes to the log instead.
    assert secret_text in caplog.text


def test_server_computes_quote_key_and_ignores_the_one_sent(client, monkeypatch):
    received_requirements = []
    real_check_pr = checks.check_pr

    def recording_check_pr(requirements, diff, llm_client, **keyword_arguments):
        # Records what the route passed, then runs the real check, so the run has its ledger
        # entry like every real check.
        received_requirements.extend(requirements)
        return real_check_pr(requirements, diff, llm_client, **keyword_arguments)

    monkeypatch.setattr(checks, "check_pr", recording_check_pr)
    use_fake_client(FakeLLMClient(CHECK_ANSWER))
    forged_item = make_requirement_item(quote_key="0" * 64)

    response = client.post("/v1/checks", json=make_check_body(requirements=[forged_item]))

    assert response.status_code == 200
    [requirement] = received_requirements
    assert requirement.quote_key == make_quote_key(forged_item["quote"])


def test_too_many_requirements_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)
    items = [
        make_requirement_item(req_id=f"REQ-{number:03d}")
        for number in range(1, checks.MAX_REQUIREMENTS + 2)
    ]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_too_long_quote_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)
    long_quote = "x" * (checks.MAX_QUOTE_CHARACTERS + 1)
    item = make_requirement_item(quote=long_quote)

    response = client.post("/v1/checks", json=make_check_body(requirements=[item]))

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "quote"
    assert fake_client.call_count == 0


def test_requirements_over_the_total_limit_are_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)
    # Each field is within its limit, but together they are over MAX_REQUIREMENTS_CHARACTERS.
    long_text = "x" * checks.MAX_TEXT_CHARACTERS
    long_quote = "y" * checks.MAX_QUOTE_CHARACTERS
    item_count = checks.MAX_REQUIREMENTS_CHARACTERS // (len(long_text) + len(long_quote)) + 1
    items = [
        make_requirement_item(req_id=f"REQ-{number:03d}", text=long_text, quote=long_quote)
        for number in range(1, item_count + 1)
    ]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert "the limit is 100000" in response.json()["detail"][0]["msg"]
    assert fake_client.call_count == 0


def test_duplicate_req_id_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)
    items = [make_requirement_item(), make_requirement_item()]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert "duplicate req_id REQ-001" in response.json()["detail"][0]["msg"]
    assert fake_client.call_count == 0


def test_provider_without_its_api_key_is_503(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)

    response = client.post("/v1/checks", json=make_check_body(provider="anthropic"))

    assert response.status_code == 503
    body = response.json()
    assert body["detail"] == "provider anthropic is not configured on this server"
    # The variable name is for the server's admin: it stays in the log.
    assert "ANTHROPIC_API_KEY" not in response.text
    assert fake_client.call_count == 0


def test_server_does_not_start_with_an_unknown_default_provider(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "olama")

    # "with" runs the startup code (lifespan); a bad setting must stop it there.
    with pytest.raises(ValueError, match="Unknown LLM provider 'olama'"), TestClient(app):
        pass


def test_server_does_not_start_with_a_bad_timeout(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "fast")

    with pytest.raises(ValueError, match="PRDRIFT_LLM_TIMEOUT_SECONDS"), TestClient(app):
        pass


def test_server_does_not_start_with_postgres_storage_and_no_database_url(monkeypatch):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(ValueError, match="PRDRIFT_DATABASE_URL is not set"), TestClient(app):
        pass


def test_server_does_not_start_with_a_partial_jira_login(monkeypatch):
    monkeypatch.setattr(config, "JIRA_BASE_URL", "https://example.atlassian.net")
    monkeypatch.setattr(config, "JIRA_EMAIL", None)
    monkeypatch.setattr(config, "JIRA_API_TOKEN", None)

    # A delivery from a repository without jira: would otherwise get a 500 for an optional feature.
    with pytest.raises(ValueError, match="Jira is not set up"), TestClient(app):
        pass


def test_requirement_id_with_four_digits_is_checked(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)

    response = client.post(
        "/v1/checks", json=make_check_body(requirements=[make_requirement_item(req_id="REQ-1000")])
    )

    assert response.status_code == 200
    assert fake_client.call_count == 1


def test_requirement_id_with_two_digits_is_422(client):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(fake_client)

    # Changed after the item is built: the helper builds a Requirement, which refuses this id.
    item = make_requirement_item(req_id="REQ-001")
    item["req_id"] = "REQ-01"

    response = client.post("/v1/checks", json=make_check_body(requirements=[item]))

    assert response.status_code == 422
    assert "req_id" in response.text
    assert fake_client.call_count == 0
