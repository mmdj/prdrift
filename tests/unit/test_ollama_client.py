import httpx
import ollama
import pytest

from prdrift.adapters.llm.ollama_client import (
    CONTEXT_WINDOW_TOKENS,
    OllamaClient,
    is_context_window_full,
)
from prdrift.application.llm_client import LLMProviderError, LLMResponseError, LLMTimeoutError


def make_fake_chat(done_reason: str, content: str, sent_options: dict | None = None):
    """Return a stand-in for ollama.Client.chat that answers without any network call."""

    def fake_chat(self, **request):
        if sent_options is not None:
            sent_options.update(request["options"])
        return ollama.ChatResponse(
            model=request["model"],
            done=True,
            done_reason=done_reason,
            message=ollama.Message(role="assistant", content=content),
            prompt_eval_count=120,
            eval_count=30,
        )

    return fake_chat


def test_answer_has_text_tokens_and_stop_reason(monkeypatch):
    sent_options: dict = {}
    fenced_json = '```json\n{"requirements": []}\n```'
    monkeypatch.setattr(ollama.Client, "chat", make_fake_chat("stop", fenced_json, sent_options))

    answer = OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})

    assert answer.text == '{"requirements": []}'
    assert answer.provider == "ollama"
    assert answer.model == "gemma4:cloud"
    assert (answer.input_tokens, answer.output_tokens) == (120, 30)
    assert answer.stop_reason == "stop"
    assert sent_options == {"temperature": 0, "num_ctx": CONTEXT_WINDOW_TOKENS}


def test_cut_off_answer_raises(monkeypatch):
    # A cut answer that still parses: a shorter list must not pass as a full one.
    monkeypatch.setattr(ollama.Client, "chat", make_fake_chat("length", '{"requirements": []}'))

    with pytest.raises(LLMResponseError, match="cut off") as error_info:
        OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})
    # The cut answer travels with the error, so the ledger keeps its tokens.
    assert error_info.value.answer is not None
    assert error_info.value.answer.output_tokens == 30


def test_full_context_window_raises_because_the_prompt_may_be_trimmed(monkeypatch):
    def fake_chat(self, **request):
        return ollama.ChatResponse(
            model=request["model"],
            done=True,
            done_reason="stop",  # Ollama does not flag a trimmed prompt
            message=ollama.Message(role="assistant", content='{"requirements": []}'),
            prompt_eval_count=CONTEXT_WINDOW_TOKENS - 100,
            eval_count=90,
        )

    monkeypatch.setattr(ollama.Client, "chat", fake_chat)

    with pytest.raises(LLMResponseError, match="may have been trimmed"):
        OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})


def test_window_far_from_full_is_fine():
    assert not is_context_window_full(input_tokens=1_000, output_tokens=500)
    assert is_context_window_full(input_tokens=CONTEXT_WINDOW_TOKENS, output_tokens=None)


def test_sdk_error_becomes_provider_error(monkeypatch):
    def fake_chat(self, **request):
        raise ollama.ResponseError("model is overloaded", status_code=503)

    monkeypatch.setattr(ollama.Client, "chat", fake_chat)

    with pytest.raises(LLMProviderError) as error_info:
        OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})
    assert error_info.value.status_code == 503
    assert error_info.value.is_temporary


def test_server_not_running_is_not_temporary(monkeypatch):
    def fake_chat(self, **request):
        raise ConnectionError("Failed to connect to Ollama")

    monkeypatch.setattr(ollama.Client, "chat", fake_chat)

    with pytest.raises(LLMProviderError) as error_info:
        OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})
    assert error_info.value.status_code is None
    assert not error_info.value.is_temporary


def test_client_gets_the_timeout():
    client = OllamaClient("gemma4:cloud", timeout_seconds=7)

    # The ollama library keeps its httpx client in "_client"; there is no public way to read it.
    assert client.sdk_client._client.timeout.read == 7
    assert client.sdk_client._client.timeout.connect == 7


# ConnectTimeout: the server did not accept the connection; ReadTimeout: it did not answer.
@pytest.mark.parametrize("timeout_error", [httpx.ConnectTimeout, httpx.ReadTimeout])
def test_timeout_becomes_temporary_timeout_error_with_provider_model_and_seconds(
    monkeypatch, timeout_error
):
    def fake_chat(self, **request):
        raise timeout_error("timed out")

    monkeypatch.setattr(ollama.Client, "chat", fake_chat)

    with pytest.raises(LLMTimeoutError, match=r"ollama/gemma4:cloud did not answer in \d+ s") as (
        error_info
    ):
        OllamaClient("gemma4:cloud").ask_for_json("prompt", {"type": "object"})
    assert error_info.value.is_temporary
    assert "try again later" in str(error_info.value)
