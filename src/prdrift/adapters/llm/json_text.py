"""Clean-up of the JSON text that models return, shared by every LLM adapter."""


def strip_code_fence(text: str) -> str:
    """Remove a ```json ... ``` wrapper if the model added one; otherwise return the text as is."""
    text = text.strip()
    if not text.startswith("```"):
        return text
    text = text.removeprefix("```json").removeprefix("```")
    return text.removesuffix("```").strip()
