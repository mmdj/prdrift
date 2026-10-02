"""Read versioned prompt templates from the prompts/ folder (prompts/<name>/<version>.md)."""

from pathlib import Path

# Repo root: this file is src/prdrift/application/, so go up 3 more folders.
REPO_ROOT = Path(__file__).parents[3]
PROMPTS_DIR = REPO_ROOT / "prompts"


def load_prompt(name: str, version: str, prompts_dir: Path = PROMPTS_DIR) -> str:
    """Read the prompt template <prompts_dir>/<name>/<version>.md.

    Tests pass their own prompts_dir; normal code uses the repo's prompts/ folder.
    """
    prompt_path = prompts_dir / name / f"{version}.md"
    return prompt_path.read_text(encoding="utf-8")
