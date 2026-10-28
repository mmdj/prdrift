import json
from importlib.metadata import version

import pytest
from fastapi.testclient import TestClient

from prdrift import config
from prdrift.application.accounting import LEDGER_FILE_NAME, read_ledger
from prdrift.application.llm_client import (
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
)
from prdrift.domain.models import CheckResult
from prdrift.domain.requirements import make_quote_key
from prdrift.entrypoints.api import app as api_app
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
def client():
    return TestClient(api_app.app)


def use_fake_client(monkeypatch, fake_client):
    # app.py did "from ... import make_llm_client", so the name to replace lives in app.
    monkeypatch.setattr(api_app, "make_llm_client", lambda provider, model=None: fake_client)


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


def test_check_returns_statuses_and_the_run_id_of_its_ledger_line(client, monkeypatch):
    use_fake_client(monkeypatch, FakeLLMClient(CHECK_ANSWER, input_tokens=50, output_tokens=20))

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


def test_empty_requirements_list_is_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)

    response = client.post("/v1/checks", json=make_check_body(requirements=[]))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_too_long_diff_is_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    too_long_diff = "+" * (api_app.MAX_DIFF_CHARACTERS + 1)

    response = client.post("/v1/checks", json=make_check_body(diff=too_long_diff))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_unknown_provider_is_422_with_the_allowed_names(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)

    response = client.post("/v1/checks", json=make_check_body(provider="openai"))

    assert response.status_code == 422
    message = response.json()["detail"][0]["msg"]
    assert "unknown LLM provider 'openai'" in message
    assert "allowed: ollama, ollama-openai, groq, anthropic" in message
    assert fake_client.call_count == 0


def test_llm_timeout_is_504(client, monkeypatch):
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=120.2)
    use_fake_client(monkeypatch, FakeLLMClient("", error=error))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 504
    body = response.json()
    assert body["detail"].startswith("ollama/gemma4:cloud did not answer in 120 s")
    # The failed call is in the ledger under the run id the caller got.
    ledger_entries = read_ledger(config.DATA_DIR / LEDGER_FILE_NAME)
    assert [entry.run_id for entry in ledger_entries] == [body["run_id"]]


@pytest.mark.parametrize(
    "error",
    [
        LLMProviderError("groq: Error code: 400 - bad request", status_code=400),
        LLMResponseError("ollama/gemma4:cloud: the answer is not JSON"),
    ],
)
def test_provider_or_response_error_is_502(client, monkeypatch, error):
    use_fake_client(monkeypatch, FakeLLMClient("", error=error))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 502
    body = response.json()
    assert body["detail"].startswith("the LLM provider failed: ")
    assert len(body["run_id"]) == 32


def test_answer_that_breaks_the_schema_is_502(client, monkeypatch):
    broken_answer = '{"statuses": "all done", "undocumented_behaviour": []}'
    use_fake_client(monkeypatch, FakeLLMClient(broken_answer))

    response = client.post("/v1/checks", json=make_check_body())

    assert response.status_code == 502
    assert response.json()["detail"] == "the model's answer does not match CheckResult"


def test_unexpected_error_is_500_without_its_text(client, monkeypatch, caplog):
    secret_text = "token sk-test-123 in C:/secret/path"
    use_fake_client(monkeypatch, FakeLLMClient("", error=RuntimeError(secret_text)))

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

    def fake_check_pr(requirements, diff, llm_client, run_id, ledger_path):
        received_requirements.extend(requirements)
        return CheckResult(statuses=[], undocumented_behaviour=[])

    monkeypatch.setattr(api_app, "check_pr", fake_check_pr)
    use_fake_client(monkeypatch, FakeLLMClient(CHECK_ANSWER))
    forged_item = make_requirement_item(quote_key="0" * 64)

    response = client.post("/v1/checks", json=make_check_body(requirements=[forged_item]))

    assert response.status_code == 200
    [requirement] = received_requirements
    assert requirement.quote_key == make_quote_key(forged_item["quote"])


def test_too_many_requirements_is_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    items = [
        make_requirement_item(req_id=f"REQ-{number:03d}")
        for number in range(1, api_app.MAX_REQUIREMENTS + 2)
    ]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert fake_client.call_count == 0


def test_too_long_quote_is_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    long_quote = "x" * (api_app.MAX_QUOTE_CHARACTERS + 1)
    item = make_requirement_item(quote=long_quote)

    response = client.post("/v1/checks", json=make_check_body(requirements=[item]))

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "quote"
    assert fake_client.call_count == 0


def test_requirements_over_the_total_limit_are_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    # Each field is within its limit, but together they are over MAX_REQUIREMENTS_CHARACTERS.
    long_text = "x" * api_app.MAX_TEXT_CHARACTERS
    long_quote = "y" * api_app.MAX_QUOTE_CHARACTERS
    item_count = api_app.MAX_REQUIREMENTS_CHARACTERS // (len(long_text) + len(long_quote)) + 1
    items = [
        make_requirement_item(req_id=f"REQ-{number:03d}", text=long_text, quote=long_quote)
        for number in range(1, item_count + 1)
    ]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert "the limit is 100000" in response.json()["detail"][0]["msg"]
    assert fake_client.call_count == 0


def test_duplicate_req_id_is_422(client, monkeypatch):
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    items = [make_requirement_item(), make_requirement_item()]

    response = client.post("/v1/checks", json=make_check_body(requirements=items))

    assert response.status_code == 422
    assert "duplicate req_id REQ-001" in response.json()["detail"][0]["msg"]
    assert fake_client.call_count == 0


def test_provider_without_its_api_key_is_503(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fake_client = FakeLLMClient(CHECK_ANSWER)
    use_fake_client(monkeypatch, fake_client)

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
    with pytest.raises(ValueError, match="Unknown LLM provider 'olama'"), TestClient(api_app.app):
        pass


def test_server_does_not_start_with_a_bad_timeout(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "fast")

    with pytest.raises(ValueError, match="PRDRIFT_LLM_TIMEOUT_SECONDS"), TestClient(api_app.app):
        pass
