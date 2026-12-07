# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: scripts/readability_report.py
# Module Type: Quality Tool
# Purpose: Produce an advisory report of long Python source lines.
# Responsibilities: Find readability opportunities without failing audit profiles.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Report Python source lines that may benefit from a readability edit.

Type: Integer thresholds.
Units: Display columns.
Scope: Advisory scan of owned Python source.
Consumers: Readability report output.
Rationale: Distinguish preferred width from lines needing active review.
"""

import json
import unicodedata
from pathlib import Path
from typing import Iterable


ROOT = Path(__file__).resolve().parents[1]
SOFT_LIMIT = 80
REVIEW_LIMIT = 100
# Type: int. Units: display columns. Scope: source lines with tabs.
# Consumers: display_width. Rationale: expand each tab to the next conventional stop.
TAB_STOP_COLUMNS = 8
EXCLUDED_DIRECTORIES = {".git", ".venv", "build", "dist", "third_party", "__pycache__"}


def display_width(line: str) -> int:
    """Measure source line width using terminal display columns.

    Args:
        line (str): Source line without its line terminator.

    Returns:
        int: Width in display columns, counting wide Unicode characters twice.
    """
    width = 0
    for character in line:
        if character == "\t":
            width += TAB_STOP_COLUMNS - width % TAB_STOP_COLUMNS
        elif unicodedata.combining(character):
            continue
        else:
            width += 2 if unicodedata.east_asian_width(character) in {"W", "F"} else 1
    return width


def collect_findings(root: Path, folders: Iterable[str]) -> list[dict[str, object]]:
    """Collect advisory long-line observations from selected source roots.

    Args:
        root (Path): Repository root containing the source folders.
        folders (Iterable[str]): Repository-relative folders to scan.

    Returns:
        list[dict[str, object]]: File, line, display width, and advisory category.
    """
    findings: list[dict[str, object]] = []
    for folder in folders:
        for path in sorted((root / folder).rglob("*.py")):
            if EXCLUDED_DIRECTORIES.intersection(path.relative_to(root).parts):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                width = display_width(line)
                if width > SOFT_LIMIT:
                    findings.append({"file": path.relative_to(root).as_posix(),
                                     "line": number, "columns": width,
                                     "priority": "review" if width > REVIEW_LIMIT else "consider"})
    return findings


def main() -> int:
    """Print advisory line-width findings as JSON.

    Returns:
        int: Always zero because readability is advisory.
    """
    findings = collect_findings(ROOT, (".",))
    print(json.dumps({"status": "PASS", "advisory": True, "findings": findings},
                     separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
