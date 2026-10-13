import pytest

from prdrift.application.ports import LLMProviderError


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
