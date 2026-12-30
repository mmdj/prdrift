"""Ask the live model for the requirements of the ready PRDs and save its answers for the page.

Usage: uv run --env-file .env python -m demo.build_prds

One call per PRD, about $0.0007 each. Needed after a change of a PRD or of the extraction prompt.
"""

from demo.limits import DailyLimits
from demo.live_check import make_live_client, make_live_ledger, run_live_extraction
from demo.saved_prds import PRDS_FOLDER, read_prd


def main() -> None:
    """Command-line entry: write one JSON file per PRD."""
    for path in sorted(PRDS_FOLDER.glob("*.md")):
        extraction = run_live_extraction(
            read_prd(path.stem), make_live_client(), make_live_ledger(), DailyLimits()
        )
        text = extraction.model_dump_json(indent=2) + "\n"
        path.with_suffix(".json").write_text(text, encoding="utf-8", newline="\n")
        print(f"written: {path.stem}, {len(extraction.requirements)} requirements")


if __name__ == "__main__":
    main()
