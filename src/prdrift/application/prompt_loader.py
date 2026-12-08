"""Read versioned prompt templates from the prompts/ folder and fill them safely (ARCHITECTURE §8)."""

import re
from pathlib import Path

# Repo root: this file is src/prdrift/application/, so go up 3 more folders.
REPO_ROOT = Path(__file__).parents[3]
PROMPTS_DIR = REPO_ROOT / "prompts"

# A placeholder such as {diff}: a lower-case name right inside one pair of braces. JSON examples in
# the templates ({"req_id": ...}) start with a quote after the brace, so they never match.
PLACEHOLDER_PATTERN = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def get_prompt_path(name: str, version: str, prompts_dir: Path = PROMPTS_DIR) -> Path:
    """Return the file of one prompt version: <prompts_dir>/<name>/<version>.md."""
    return prompts_dir / name / f"{version}.md"


def load_prompt(name: str, version: str, prompts_dir: Path = PROMPTS_DIR) -> str:
    """Read the prompt template <prompts_dir>/<name>/<version>.md.

    Tests pass their own prompts_dir; normal code uses the repo's prompts/ folder.
    """
    return get_prompt_path(name, version, prompts_dir).read_text(encoding="utf-8")


def fill_prompt(template: str, values: dict[str, str]) -> str:
    """Put each value in place of its {name} placeholder, all in one pass over the template.

    One pass matters for untrusted text: a PRD that contains "{diff}" must stay text, not receive
    the diff, as it would with a chain of str.replace calls (ARCHITECTURE §8). Braces that are not
    a placeholder of values (JSON examples) stay as they are.

    Raises:
        ValueError: if a key of values has no placeholder in the template, so a renamed
            placeholder cannot silently drop the diff from the prompt.
    """
    # The same pattern finds the placeholders here and fills them below, so a name the pattern
    # cannot match (such as "Diff") is reported as missing instead of being silently skipped.
    placeholder_names = set(PLACEHOLDER_PATTERN.findall(template))
    missing_names = [name for name in values if name not in placeholder_names]
    if missing_names:
        raise ValueError(f"No placeholder in the prompt template for: {', '.join(missing_names)}")

    def get_value(match: re.Match[str]) -> str:
        # An unknown {name} stays as it was written.
        return values.get(match.group(1), match.group(0))

    # With a function as the replacement, re.sub inserts the returned text as it is: backslashes in
    # a diff are not read as escapes, and the inserted text is never searched again.
    return PLACEHOLDER_PATTERN.sub(get_value, template)


def neutralise_closing_tag(text: str, tag: str) -> str:
    """Turn every closing </tag> in untrusted text into <\\/tag>, so it cannot end its prompt block.

    Letter case and spaces inside the tag do not matter: "</DIFF>" and "</ diff >" are found too.
    Only a backslash is added, so a person reads the line as before, and normalise_quote() in
    domain/requirements.py folds it back when a quote is compared with the original text.
    """
    closing_tag = re.compile(rf"<(\s*)/(\s*{re.escape(tag)}\s*>)", re.IGNORECASE)
    # A function, not a replacement string: the "\\" must reach the text as one backslash.
    return closing_tag.sub(lambda match: f"<{match.group(1)}\\/{match.group(2)}", text)
