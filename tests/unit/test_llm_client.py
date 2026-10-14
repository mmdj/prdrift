import pytest

from prdrift.application.llm_client import LLMClient, LLMProviderError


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
        BrokenClient()
