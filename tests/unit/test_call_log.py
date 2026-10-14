import logging

from prdrift.adapters.llm.call_log import log_llm_call
from prdrift.application.llm_client import LLMAnswer


def test_log_line_has_provider_model_time_tokens_and_stop_reason(caplog):
    answer = LLMAnswer(
        text="{}",
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=300,
        output_tokens=80,
        duration_ms=1_250,
        stop_reason="end_turn",
    )

    with caplog.at_level(logging.DEBUG, logger="prdrift"):
        log_llm_call(answer)

    expected_line = (
        "LLM call: provider=anthropic model=claude-opus-5-5 time=1.25s "
        "input_tokens=300 output_tokens=80 stop=end_turn"
    )
    assert caplog.messages == [expected_line]
