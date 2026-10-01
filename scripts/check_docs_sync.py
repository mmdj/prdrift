"""Check that docs/PRD.ru.md is in sync with the canonical docs/PRD.md.

Compares: doc-sync version, the set of requirement IDs (G-1, F-03, NFR-2, M4, ...)
and the number of level-2 sections. Exit code 1 on any mismatch (usable in pre-commit/CI).
"""

import re
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
VERSION_RE = re.compile(r"<!-- doc-sync: canonical=EN version=(\d+\.\d+\.\d+) -->")
ID_RE = re.compile(r"\b(?:G|NG|P|US|F|NFR|R|OQ|AP)-\d+\b|\bM\d\b")


def summarize(path: Path) -> tuple[str | None, set[str], int]:
    text = path.read_text(encoding="utf-8")
    match = VERSION_RE.search(text)
    version = match.group(1) if match else None
    ids = set(ID_RE.findall(text))
    sections = sum(1 for line in text.splitlines() if line.startswith("## "))
    return version, ids, sections


def main() -> int:
    en_version, en_ids, en_sections = summarize(DOCS / "PRD.md")
    ru_version, ru_ids, ru_sections = summarize(DOCS / "PRD.ru.md")
    errors = []
    if en_version is None or en_version != ru_version:
        errors.append(f"version: EN={en_version} RU={ru_version}")
    if en_ids != ru_ids:
        errors.append(
            f"IDs only in EN: {sorted(en_ids - ru_ids)}; only in RU: {sorted(ru_ids - en_ids)}"
        )
    if en_sections != ru_sections:
        errors.append(f"sections: EN={en_sections} RU={ru_sections}")
    for error in errors:
        print(f"PRD sync error - {error}")
    if not errors:
        print(f"PRD in sync: version {en_version}, {len(en_ids)} IDs, {en_sections} sections")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
