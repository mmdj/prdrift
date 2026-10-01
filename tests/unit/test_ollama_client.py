from prdrift.adapters.llm.ollama_client import strip_code_fence


def test_plain_json_is_unchanged():
    assert strip_code_fence('{"requirements": []}') == '{"requirements": []}'


def test_json_fence_is_removed():
    fenced = '```json\n{"requirements": []}\n```'
    assert strip_code_fence(fenced) == '{"requirements": []}'


def test_fence_without_language_is_removed():
    fenced = '```\n{"requirements": []}\n```\n'
    assert strip_code_fence(fenced) == '{"requirements": []}'
