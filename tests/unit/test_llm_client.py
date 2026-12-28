import pytest

from prdrift.application.llm_client import (
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
    describe_llm_failure,
    parse_retry_after,
)


@pytest.mark.parametrize(
    ("status_code", "is_temporary"),
    [
        (429, True),
        (500, True),
        (503, True),
        (400, False),
        (401, False),
        (404, False),
        (None, False),
    ],
)
def test_only_rate_limit_and_server_errors_are_temporary(status_code, is_temporary):
    assert LLMProviderError("failed", status_code).is_temporary is is_temporary


def test_adapter_that_names_the_port_but_skips_the_method_cannot_be_created():
    class BrokenClient(LLMClient):
        provider = "broken"
        model = "broken-model"

    with pytest.raises(TypeError, match="ask_for_json"):
        # mypy finds the missing method too; the test checks the same error at run time.
        BrokenClient()  # type: ignore[abstract]


@pytest.mark.parametrize(
    ("header_value", "seconds"),
    [("7", 7.0), ("1.5", 1.5), (None, None), ("Wed, 21 Oct 2026 07:28:00 GMT", None)],
)
def test_parse_retry_after_reads_seconds_only(header_value, seconds):
    assert parse_retry_after(header_value) == seconds


def test_timeout_error_is_a_temporary_provider_error_with_a_clear_message():
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=120.4)

    # Callers that handle LLMProviderError (CLI, baseline) catch it without a change.
    assert isinstance(error, LLMProviderError)
    assert error.is_temporary
    assert error.status_code is None
    assert str(error) == (
        "ollama/gemma4:cloud did not answer in 120 s; the provider may be overloaded, "
        "try again later or pick another provider"
    )


@pytest.mark.parametrize(
    ("error", "expected_reason"),
    [
        (LLMProviderError("org_1", 429), "a rate limit or a quota of the LLM provider is reached"),
        (LLMProviderError("org_1", 503), "the LLM provider is busy or down (HTTP 503)"),
        (LLMProviderError("org_1", 401), "the LLM provider refused the server's login (HTTP 401)"),
        (LLMProviderError("org_1", 400), "the LLM provider refused the request (HTTP 400)"),
        (LLMProviderError("org_1", None), "the LLM provider could not be reached"),
        (LLMTimeoutError("org_1", "model", 120), "the LLM provider did not answer in time"),
        (LLMResponseError("org_1"), "the LLM's answer could not be used"),
    ],
)
def test_a_failure_is_described_without_the_providers_text(error, expected_reason):
    reason = describe_llm_failure(error)

    assert reason.startswith(expected_reason)
    assert "org_1" not in reason
