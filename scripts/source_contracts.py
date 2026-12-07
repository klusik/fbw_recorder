# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: scripts/source_contracts.py
# Module Type: Quality Tool
# Purpose: Enforce Python authoring contracts with the standard-library AST.
# Responsibilities: Discover owned Python files and report source policy violations.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Check Python source files against the repository authoring contract.

This check is intentionally deterministic and has no baseline or third-party
runtime dependency. Findings are returned as data for the audit orchestrator.
"""

import ast
import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Iterable


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRECTORIES = {".git", ".venv", "build", "dist", "third_party", "__pycache__"}
HEADER_FIELDS = (
    "Project", "Repository", "File", "Module Type", "Purpose",
    "Responsibilities", "Author", "License",
)
NUMERIC_POLICY_NAMES = re.compile(
    r"(?:LIMIT|TIMEOUT|INTERVAL|SECONDS?|_S\b|BYTES|RETRIES|CAP|BUDGET|SIZE|COLUMNS?|MAX_|MIN_)",
    re.IGNORECASE,
)
LAYER_FORBIDDEN_IMPORTS = {
    "presentation": {"collectors", "repositories", "analysis", "services"},
    "views": {"collectors", "repositories", "analysis", "services"},
    "controllers": {"collectors", "repositories"},
}


def _tracked_python_files(root: Path, changed_only: bool, base: str | None) -> list[Path]:
    """Return Python files in policy-owned roots.

    Args:
        root (Path): Repository root to inspect.
        changed_only (bool): Whether to inspect files changed against a base.
        base (str | None): Git revision used as the comparison base.

    Returns:
        list[Path]: Existing Python files selected for inspection.
    """
    if changed_only and base:
        result = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=ACMR", base, "--"],
            cwd=root, check=True, capture_output=True, text=True,
        )
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=root, check=True, capture_output=True, text=True,
        )
        names = set(result.stdout.splitlines()) | set(untracked.stdout.splitlines())
        candidates = [root / name for name in names]
    else:
        candidates = [path for path in root.rglob("*.py")
                      if not EXCLUDED_DIRECTORIES.intersection(path.relative_to(root).parts)]
    return sorted(path for path in candidates
                  if path.suffix == ".py" and path.is_file()
                  and not EXCLUDED_DIRECTORIES.intersection(path.relative_to(root).parts))


def _function_findings(node: ast.FunctionDef | ast.AsyncFunctionDef, path: Path) -> list[str]:
    """Validate annotations and Google-style docstring coverage for one function.

    Args:
        node (ast.FunctionDef | ast.AsyncFunctionDef): Function declaration.
        path (Path): Source file containing the declaration.

    Returns:
        list[str]: Human-readable findings associated with the declaration.
    """
    findings: list[str] = []
    prefix = f"{path}:{node.lineno}: {node.name}"
    for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
        if argument.arg not in {"self", "cls"} and argument.annotation is None:
            findings.append(f"{prefix}: parameter {argument.arg!r} lacks a native type")
    if node.args.vararg and node.args.vararg.annotation is None:
        findings.append(f"{prefix}: variadic parameter lacks a native type")
    if node.args.kwarg and node.args.kwarg.annotation is None:
        findings.append(f"{prefix}: keyword variadic parameter lacks a native type")
    if node.returns is None:
        findings.append(f"{prefix}: return value lacks a native type")
    doc = ast.get_docstring(node, clean=False)
    if not doc or not doc.splitlines()[0].strip():
        findings.append(f"{prefix}: missing purpose docstring")
        return findings
    explicit = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                if arg.arg not in {"self", "cls"}]
    explicit.extend(arg.arg for arg in (node.args.vararg, node.args.kwarg) if arg)
    args_match = re.search(r"(?m)^\s*Args:\s*\n(?P<body>(?:[ \t]+.*\n?)*)", doc)
    parameter_nodes = [arg for arg in (*node.args.posonlyargs, *node.args.args,
                       *node.args.kwonlyargs) if arg.arg not in {"self", "cls"}]
    parameter_nodes.extend(arg for arg in (node.args.vararg, node.args.kwarg) if arg)
    for argument in parameter_nodes:
        name = argument.arg
        annotation = _annotation_text(argument.annotation)
        match = (re.search(rf"(?m)^\s+{re.escape(name)}\s*\(([^)]+)\):\s*\S",
                           args_match.group("body")) if args_match else None)
        if not match:
            findings.append(f"{prefix}: docstring Args lacks typed description for {name!r}")
        elif match.group(1).strip() != annotation:
            findings.append(f"{prefix}: docstring type for {name!r} must match {annotation!r}")
    returns = re.search(r"(?m)^\s*Returns:\s*\n\s+([^:\n]+):\s*\S", doc)
    expected_return = _annotation_text(node.returns)
    if not returns:
        findings.append(f"{prefix}: docstring must document its return value, including None")
    elif returns.group(1).strip() != expected_return:
        findings.append(f"{prefix}: docstring return type must match {expected_return!r}")
    return findings


def _annotation_text(annotation: ast.expr | None) -> str:
    """Normalize a native annotation for its typed docstring comparison.

    Args:
        annotation (ast.expr | None): AST annotation expression.

    Returns:
        str: Display type, unquoting a string forward reference.
    """
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return annotation.value
    return ast.unparse(annotation) if annotation is not None else ""


def _header_findings(source: str, relative: str, path: Path) -> list[str]:
    """Validate the native eight-field project header.

    Args:
        source (str): Full source text.
        relative (str): Repository-relative path.
        path (Path): Source path for reporting.

    Returns:
        list[str]: Header violations.
    """
    lines = source.splitlines()[:8]
    fields = {line[2:].split(":", 1)[0]: line[2:].split(":", 1)[1].strip()
              for line in lines if line.startswith("# ") and ":" in line}
    findings = []
    for field in HEADER_FIELDS:
        if not fields.get(field):
            findings.append(f"{path}: missing header field {field!r}")
    if fields.get("File") != relative:
        findings.append(f"{path}: File header must equal {relative!r}")
    if fields.get("License") != "GPL-3.0-only":
        findings.append(f"{path}: project source license must be GPL-3.0-only")
    return findings


def inspect_file(path: Path, root: Path) -> list[str]:
    """Inspect one Python source file for mandatory authoring rules.

    Args:
        path (Path): Source file to inspect.
        root (Path): Repository root used for relative header checks.

    Returns:
        list[str]: All findings for the file.
    """
    source = path.read_text(encoding="utf-8")
    relative = path.relative_to(root).as_posix()
    findings = _header_findings(source, relative, path)
    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as error:
        findings.append(f"{path}:{error.lineno}: invalid Python syntax: {error.msg}")
        return findings
    if any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
           for node in tree.body):
        findings.append(f"{path}: from __future__ imports are prohibited")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            findings.extend(_function_findings(node, path))
            if any(isinstance(child, (ast.Import, ast.ImportFrom))
                   for child in ast.walk(node) if child is not node):
                findings.append(f"{path}:{node.lineno}: local imports are prohibited")
        elif isinstance(node, ast.ClassDef) and not ast.get_docstring(node):
            findings.append(f"{path}:{node.lineno}: class {node.name!r} lacks purpose docstring")
        elif isinstance(node, ast.Assign):
            value = node.value
            numeric_value = isinstance(value, (ast.Constant, ast.UnaryOp)) and isinstance(
                getattr(value, "operand", value), ast.Constant
            ) and isinstance(getattr(value, "operand", value).value, (int, float))
            if numeric_value:
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.isupper() and NUMERIC_POLICY_NAMES.search(target.id):
                        source_lines = source.splitlines()
                        preceding_comments: list[str] = []
                        comment_line = node.lineno - 2
                        while comment_line >= 0 and source_lines[comment_line].lstrip().startswith("#"):
                            preceding_comments.append(source_lines[comment_line])
                            comment_line -= 1
                        metadata = " ".join((*preceding_comments,
                                              ast.get_docstring(tree, clean=False) or ""))
                        if not all(f"{label}:" in metadata for label in ("Type", "Units", "Scope", "Consumers", "Rationale")):
                            findings.append(f"{path}:{node.lineno}: numeric policy {target.id} needs Type/Units/Scope/Consumers/Rationale documentation")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            module = node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
            relative_parts = path.relative_to(root).parts
            package_index = 1 if relative_parts[:1] == ("src",) else 0
            if len(relative_parts) > package_index + 2 and relative_parts[package_index] == "fbw_recorder":
                layer = relative_parts[package_index + 1]
                forbidden = LAYER_FORBIDDEN_IMPORTS.get(layer, set())
                if module and module.startswith("fbw_recorder."):
                    imported_layer = module.split(".")[1]
                    if imported_layer in forbidden:
                        findings.append(f"{path}:{node.lineno}: {layer} layer cannot import {imported_layer}")
    return findings


def source_contract_report(root: Path, changed_only: bool = False,
                           base: str | None = None) -> dict[str, object]:
    """Build a machine-readable source-contract result.

    Args:
        root (Path): Repository root.
        changed_only (bool): Inspect only changed files when true.
        base (str | None): Git base revision for changed-file selection.

    Returns:
        dict[str, object]: Status, counts, and individual findings.
    """
    files = _tracked_python_files(root, changed_only, base)
    findings = [finding for path in files for finding in inspect_file(path, root)]
    return {"status": "FAIL" if findings else "PASS", "files": len(files),
            "finding_count": len(findings), "findings": findings}


def main(argv: list[str] | None = None) -> int:
    """Print a source-contract JSON report.

    Args:
        argv (list[str] | None): Optional command-line argument list.

    Returns:
        int: Zero for a clean report and one when violations exist.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Inspect only files changed from this revision")
    arguments = parser.parse_args(argv)
    report = source_contract_report(REPOSITORY_ROOT, changed_only=bool(arguments.base),
                                    base=arguments.base)
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["finding_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
