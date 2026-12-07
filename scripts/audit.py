# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: scripts/audit.py
# Module Type: Quality Tool
# Purpose: Run the repository's centrally registered verification profiles.
# Responsibilities: Execute source, test, packaging, and readability checks and report outcomes.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Run named audit profiles and emit compact machine-readable results."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("basic", "full", "source-contracts", "contracts", "unit", "integration",
            "replay", "gui", "packaging", "readability")
TEST_PATHS = {"contracts": "tests/contracts", "unit": "tests/unit", "integration": "tests/integration",
              "replay": "tests/replay", "gui": "tests/gui",
              "packaging": "tests/packaging"}


def _result(name: str, status: str, detail: str = "") -> dict[str, str]:
    """Construct one compact profile result.

    Args:
        name (str): Registered profile or check name.
        status (str): PASS, FAIL, SKIP, or BLOCKED.
        detail (str): Short human-readable explanation.

    Returns:
        dict[str, str]: Normalized report row.
    """
    return {"name": name, "status": status, "detail": detail}


def _run(name: str, command: Sequence[str], timeout: int = 900,
        environment: dict[str, str] | None = None) -> dict[str, str]:
    """Run a bounded check and convert its outcome into a report row.

    Args:
        name (str): Check name.
        command (Sequence[str]): Executable and argument list.
        timeout (int): Maximum runtime in seconds.
        environment (dict[str, str] | None): Optional process environment.

    Returns:
        dict[str, str]: Normalized check outcome.
    """
    try:
        completed = subprocess.run(command, cwd=ROOT, timeout=timeout, env=environment,
                                   check=False, capture_output=True, text=True)
    except FileNotFoundError as error:
        return _result(name, "BLOCKED", str(error))
    except subprocess.TimeoutExpired:
        return _result(name, "FAIL", f"exceeded {timeout}s timeout")
    output = (completed.stdout + completed.stderr).strip()
    detail = ""
    if output:
        try:
            parsed = json.loads(output)
            if parsed.get("advisory"):
                detail = f"{len(parsed.get('findings', []))} advisory findings"
            else:
                detail = f"{parsed.get('finding_count', 0)} source findings"
            if parsed.get("findings"):
                detail = str(parsed["findings"][0])[:240]
        except json.JSONDecodeError:
            lines = output.splitlines()
            failure = next(
                (line for line in lines if line.startswith(("FAILED ", "ERROR "))),
                "",
            )
            detail = (failure or lines[-1])[:240]
    if completed.returncode != 0 and "No module named pytest" in output:
        return _result(name, "BLOCKED", "pytest is not installed in this environment")
    return _result(name, "PASS" if completed.returncode == 0 else "FAIL", detail)


def _declaration_checks(base: str | None) -> list[dict[str, str]]:
    """Parse packaging specifications and validate workflow YAML headers.

    Args:
        base (str | None): Optional revision used to select changed declarations.

    Returns:
        list[dict[str, str]]: One result per applicable declarative file check.
    """
    command = ["git", "diff", "--name-only", "--diff-filter=ACMR"]
    if base:
        command.append(base)
    command.extend(["--", "*.spec", ".github/workflows/*.yml", ".github/workflows/*.yaml"])
    try:
        names = subprocess.run(command, cwd=ROOT, check=True, capture_output=True,
                               text=True).stdout.splitlines()
        untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"],
                                   cwd=ROOT, check=True, capture_output=True,
                                   text=True).stdout.splitlines()
        names = sorted(name for name in set(names) | set(untracked)
                       if name.endswith(".spec") or
                       (name.startswith(".github/workflows/") and
                        name.endswith((".yml", ".yaml"))))
    except (OSError, subprocess.CalledProcessError) as error:
        return [_result("declarative-inputs", "BLOCKED", str(error))]
    if not base:
        names = [path.relative_to(ROOT).as_posix() for pattern in
                 ("*.spec", ".github/workflows/*.yml", ".github/workflows/*.yaml")
                 for path in ROOT.glob(pattern)]
    results = []
    for name in sorted(set(names)):
        path = ROOT / name
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        if path.suffix == ".spec":
            try:
                compile(source, str(path), "exec")
            except SyntaxError as error:
                results.append(_result(f"spec:{name}", "FAIL", str(error)))
            else:
                results.append(_result(f"spec:{name}", "PASS", "Python syntax valid"))
        else:
            required = ("name:", "on:", "permissions:", "jobs:")
            missing = [field for field in required if not any(
                line.startswith(field) for line in source.splitlines())]
            results.append(_result(f"workflow:{name}", "FAIL" if missing else "PASS",
                                   "missing headers: " + ", ".join(missing) if missing else "required headers present"))
    if not results:
        results.append(_result("declarative-inputs", "SKIP", "no packaging spec or workflow files selected"))
    return results


def _run_suite(profile: str, directory: Path) -> dict[str, str]:
    """Run an owned suite and check its actual pytest result inventory.

    Args:
        profile (str): Registered test owner.
        directory (Path): Suite directory for the registered test owner.

    Returns:
        dict[str, str]: Compact status and verified outcome counts.
    """
    environment = os.environ.copy()
    if profile == "gui" and sys.platform.startswith("linux"):
        environment["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory(prefix="fbw-audit-") as work:
        report = Path(work) / "pytest.xml"
        result = _run(
            profile,
            [sys.executable, "-m", "pytest", "-q", "--junitxml", str(report),
             "-o", "junit_family=xunit1", str(directory)],
            environment=environment,
        )
        if result["status"] != "PASS":
            return result
        try:
            inventory = ElementTree.parse(report).getroot()
            suites = list(inventory.iter("testsuite"))
            total = sum(int(suite.attrib["tests"]) for suite in suites)
            skipped = sum(int(suite.get("skipped", "0")) for suite in suites)
            failures = sum(
                int(suite.get("failures", "0")) + int(suite.get("errors", "0"))
                for suite in suites
            )
        except (ElementTree.ParseError, OSError, KeyError, ValueError):
            return _result(profile, "BLOCKED", "Missing or invalid pytest inventory")
    if total < 1:
        return _result(profile, "BLOCKED", "No test results were collected")
    if skipped or failures:
        return _result(
            profile, "FAIL", f"{total} tests, {skipped} skipped, {failures} failed"
        )
    return _result(profile, "PASS", f"{total} tests passed")


def _profile(profile: str, base: str | None) -> list[dict[str, str]]:
    """Resolve one profile through the central registry.

    Args:
        profile (str): Registered profile to run.
        base (str | None): Base revision used to scope basic source checks.

    Returns:
        list[dict[str, str]]: Check outcomes in execution order.
    """
    if profile in ("basic", "full", "source-contracts"):
        source_command = [sys.executable, "scripts/source_contracts.py"]
        if profile == "basic" and base:
            source_command.extend(["--base", base])
        checks = [_run("source-contracts", source_command)]
        if profile in {"basic", "full"}:
            checks.extend(_declaration_checks(base))
        if profile == "full":
            for name in TEST_PATHS:
                checks.extend(_profile(name, base))
            if sys.platform != "win32":
                checks.append(_result("native-windows-packaging", "BLOCKED",
                                      "full packaging qualification requires Windows"))
            checks = [
                _result(row["name"], "BLOCKED", "full qualification does not allow SKIP")
                if row["status"] == "SKIP" else row
                for row in checks
            ]
        return checks
    if profile == "readability":
        return [_run("readability", [sys.executable, "scripts/readability_report.py"])]
    if profile in TEST_PATHS:
        directory = ROOT / TEST_PATHS[profile]
        if not directory.is_dir():
            return [_result(profile, "SKIP", f"{TEST_PATHS[profile]} is not present")]
        return [_run_suite(profile, directory)]
    return [_result(profile, "SKIP", "profile has no registered command")]


def main(argv: Sequence[str] | None = None) -> int:
    """Parse options, execute a profile, and write its compact report.

    Args:
        argv (Sequence[str] | None): Optional argument list, excluding program name.

    Returns:
        int: Zero when no checks fail or are blocked, otherwise one.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("--base", help="Git base revision for incremental checks")
    parser.add_argument("--report", type=Path, help="Write JSON report to this path")
    arguments = parser.parse_args(argv)
    results = _profile(arguments.profile, arguments.base)
    head_result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                 check=False, capture_output=True, text=True)
    report = {"head": head_result.stdout.strip() if head_result.returncode == 0 else None,
              "base": arguments.base, "profile": arguments.profile, "results": results}
    encoded = json.dumps(report, separators=(",", ":"))
    print(encoded)
    if arguments.report:
        arguments.report.parent.mkdir(parents=True, exist_ok=True)
        arguments.report.write_text(encoded + "\n", encoding="utf-8")
    return 1 if any(row["status"] in {"FAIL", "BLOCKED"} for row in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
