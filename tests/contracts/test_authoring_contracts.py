# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/contracts/test_authoring_contracts.py
# Module Type: Test
# Purpose: Guard core AST authoring policy behavior with small source fixtures.
# Responsibilities: Verify detection of missing annotations, docstrings, and headers.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Regression tests for source authoring policy checks."""

import tempfile
import unittest
from pathlib import Path

from scripts.readability_report import display_width
from scripts.source_contracts import inspect_file


class AuthoringContractTests(unittest.TestCase):
    """Verify mandatory checks catch representative source contract failures."""

    def test_incomplete_declaration_is_reported(self) -> None:
        """Report missing module header, types, and declaration documentation.

        Returns:
            None: This assertion test has no return value.
        """
        source = "def broken(value):\n    return value\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bad.py"
            path.write_text(source, encoding="utf-8")
            findings = inspect_file(path, root)
        self.assertTrue(any("lacks a native type" in item for item in findings))
        self.assertTrue(any("missing purpose docstring" in item for item in findings))
        self.assertTrue(any("missing header field" in item for item in findings))

    def test_display_width_counts_wide_characters(self) -> None:
        """Count a wide character as two terminal columns.

        Returns:
            None: This assertion test has no return value.
        """
        self.assertEqual(display_width("A界"), 3)
        self.assertEqual(display_width("e\u0301\tX"), 9)

    def test_complete_function_has_typed_return_docs(self) -> None:
        """Accept a properly documented declaration body.

        Returns:
            None: This assertion test has no return value.
        """
        source = (
            "# Project: FBW Recorder\n"
            "# Repository: https://github.com/klusik/fbw_recorder\n"
            "# File: sample.py\n"
            "# Module Type: Test\n"
            "# Purpose: Validate a simple example.\n"
            "# Responsibilities: Check one declaration.\n"
            "# Author: Rudolf Klusal\n"
            "# License: GPL-3.0-only\n"
            "def sample(value: str) -> str:\n"
            '    """Return the supplied value.\\n\\n'
            '    Args:\\n        value (str): Value to return.\\n\\n'
            '    Returns:\\n        str: The supplied value.\\n'
            '    """\n    return value\n'
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "sample.py"
            path.write_text(source, encoding="utf-8")
            self.assertEqual(inspect_file(path, root), [])


if __name__ == "__main__":
    unittest.main()
