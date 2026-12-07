# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/packaging/test_release_contract.py
# Module Type: Packaging contract tests
# Purpose: Verify version identity and protected release publication guards.
# Responsibilities: Catch inconsistent metadata and invalid release evidence.
# Author: Rudolf Klusal
# License: GPL-3.0-only

import ast
import runpy
import tomllib
from pathlib import Path
from typing import Callable, cast

import pytest

from fbw_recorder import __version__


ROOT = Path(__file__).resolve().parents[2]


def _literal_dict(node: ast.AST) -> dict[str, ast.AST]:
    """Return direct string-key entries from one literal dictionary node.

    Args:
        node (ast.AST): Expression expected to be an ``ast.Dict``.

    Returns:
        dict[str, ast.AST]: Entries whose keys are literal strings.
    """
    if not isinstance(node, ast.Dict):
        raise AssertionError("Expected a literal dictionary in the release manifest.")
    return {
        key.value: value
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }


def test_python_and_installer_read_the_supported_version() -> None:
    """Check that the application and builder agree on release identity.

    Returns:
        None: Tests use the actual Python metadata and installation definition.
    """
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    installer = (ROOT / "packaging/installer.iss").read_text(encoding="utf-8")
    assert version == __version__
    assert metadata["tool"]["setuptools"]["dynamic"]["version"]["attr"] == (
        "fbw_recorder.__version__"
    )
    assert (ROOT / ".python-version").read_text().strip() == "3.14.10"
    assert metadata["project"]["requires-python"] == ">=3.14,<3.15"
    assert "AppVersion={#AppVersion}" in installer
    assert "PrivilegesRequired=lowest" in installer
    assert "ArchitecturesAllowed=x64compatible" in installer
    assert "ArchitecturesInstallIn64BitMode=x64compatible" in installer
    assert "[UninstallDelete]" not in installer


def test_release_runtime_and_compiler_provisioning_are_pinned() -> None:
    """Keep the native release toolchain fixed to the approved x64 versions.

    Returns:
        None: Runtime selection and compiler source/version agree with the
            update contract.
    """
    workflow = (ROOT / ".github/workflows/windows-package.yml").read_text(
        encoding="utf-8"
    )
    provisioning = (ROOT / ".github/scripts/install-inno.ps1").read_text(
        encoding="utf-8"
    )
    builder = (ROOT / "scripts/build_windows.py").read_text(encoding="utf-8")
    assert "python-version-file: .python-version" in workflow
    assert "3.14.10" in (ROOT / ".python-version").read_text(encoding="utf-8")
    assert "7.1.1" in provisioning
    assert "is-7_1_1" in provisioning
    assert "sha256" in provisioning.lower()
    assert "platform.python_version() != pinned_version" in builder
    assert "runtime_dll = f\"python{version.major}{version.minor}.dll\"" in builder
    assert "INNO_SETUP_VERSION = \"7.1.1\"" in builder


def test_build_manifest_keeps_native_architecture_and_update_evidence() -> None:
    """Require release metadata for native architecture and upgrade claims.

    Returns:
        None: Runtime, PE architecture, SimConnect probe, and update fields stay
            machine-readable in the exact build manifest.
    """
    builder_source = (ROOT / "scripts/build_windows.py").read_text(encoding="utf-8")
    builder = ast.parse(builder_source)
    build_function = next(
        node
        for node in builder.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_staged_windows_release"
    )
    manifest_assignment = next(
        node
        for node in ast.walk(build_function)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "manifest"
            for target in node.targets
        )
    )
    manifest = _literal_dict(manifest_assignment.value)
    runtime_function = next(
        node
        for node in builder.body
        if isinstance(node, ast.FunctionDef) and node.name == "_validate_runtime"
    )
    runtime_return = next(
        node
        for node in ast.walk(runtime_function)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)
    )
    runtime = _literal_dict(runtime_return.value)
    packaging = _literal_dict(manifest["packaging"])
    inno = _literal_dict(packaging["inno_setup"])
    simconnect = _literal_dict(manifest["simconnect"])
    native_smoke = _literal_dict(manifest["native_smoke"])

    assert {
        "version", "implementation", "architecture", "free_threaded", "embedded_dll",
    } <= runtime.keys()
    assert {
        "compiler_version", "compiler_architecture", "compiler_pe", "installer_pe",
        "installer_stub_architecture",
    } <= inno.keys()
    assert {
        "distribution", "source_commit", "source_path", "sha256",
        "sdk_version", "pe", "probes",
    } <= simconnect.keys()
    assert isinstance(simconnect["distribution"], ast.Constant)
    assert simconnect["distribution"].value == "bundled"
    assert "previous_version_upgrade" in native_smoke
    assert all(
        f'"{key}"' in builder_source
        for key in (
            "settings_preserved", "sessions_preserved", "incident_preserved",
        )
    )


def test_sealing_refuses_wrong_identity_missing_rows_and_skips() -> None:
    """Exercise mandatory FULL evidence validation without GitHub credentials.

    Returns:
        None: Only an exact source and base with every successful row pass.
    """
    control = runpy.run_path(str(ROOT / ".github/scripts/control.py"))
    verify = cast(
        Callable[[dict[str, object], str, str, str], None], control["check_audit"]
    )
    candidate = "a" * 40
    base = "b" * 40
    rows = [
        {"name": suite, "status": "PASS"}
        for suite in sorted(control["FULL_RESULTS"])
    ]
    report: dict[str, object] = {
        "profile": "full", "head": candidate, "base": base, "results": rows
    }
    verify(report, "full", candidate, base)
    with pytest.raises(RuntimeError, match="incomplete"):
        verify(report, "full", base, candidate)
    with pytest.raises(RuntimeError, match="incomplete"):
        verify(report | {"results": rows[:-1]}, "full", candidate, base)
    rows[0]["status"] = "SKIP"
    with pytest.raises(RuntimeError, match="incomplete"):
        verify(report, "full", candidate, base)
