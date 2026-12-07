# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: scripts/build_fdr_converter.py
# Module Type: Build tool
# Purpose: Build and source-package the pinned FBW current FDR converter.
# Responsibilities: Verify upstream provenance, compile locked sources and archive corresponding source.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Build the pinned source-based FBW FDR converter and its source archive."""

import argparse
import csv
import gzip
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


# Type: float; Units: seconds; Scope: converter compilation and archive;
# Consumers: build subprocesses; Rationale: bound external build duration.
BUILD_TIMEOUT_SECONDS = 900.0
UPSTREAM_COMMIT = "9cc12dd9035b112a2acc45e98ef76643b1ce1079"
SOURCE_ARCHIVE_README = """FBW FDR converter source\n\nUpstream: FlyByWire aircraft tools/fdr2csv\nCommit: 9cc12dd9035b112a2acc45e98ef76643b1ce1079\nLicense: GPL-3.0-only (see the included original LICENSE).\n\nBuild with Rust 1.91.1, Cargo.lock, and LLVM/Clang/libclang available to bindgen:\n  cargo +1.91.1 build --locked --release --manifest-path tools/fdr2csv/Cargo.toml\n\nThe binary is built from source during packaging; no upstream executable is included.\n"""
HEADER_DIRECTORIES = (
    "fbw-a32nx/src/wasm/fbw_a320/src",
    "fbw-a380x/src/wasm/fbw_a380/src",
)
SOURCE_PATHS = (
    "LICENSE",
    "tools/fdr2csv/Cargo.toml",
    "tools/fdr2csv/Cargo.lock",
    "tools/fdr2csv/build.rs",
    "tools/fdr2csv/a320_wrapper.hpp",
    "tools/fdr2csv/a380_wrapper.hpp",
    "tools/fdr2csv/src",
    *HEADER_DIRECTORIES,
)


def build_converter(checkout: Path, output: Path) -> Path:
    """Build the pinned converter and save its binary and source archive.

    Args:
        checkout (Path): Directory containing the FlyByWire Aircraft checkout.
        output (Path): Output directory for the converter and corresponding source.

    Returns:
        Path: Path to the built converter binary.

    Raises:
        RuntimeError: If the checkout, required source, build or validation is invalid.
    """
    checkout_root = checkout.resolve(strict=True)
    output_root = output.resolve()
    revision = _capture(("git", "rev-parse", "HEAD"), checkout_root)
    if revision != UPSTREAM_COMMIT:
        raise RuntimeError(f"Aircraft checkout must be pinned at {UPSTREAM_COMMIT}, found {revision}")
    missing = [path for path in SOURCE_PATHS if not (checkout_root / path).exists()]
    if missing:
        raise RuntimeError(f"Aircraft checkout is missing required source paths: {', '.join(missing)}")
    for directory in HEADER_DIRECTORIES:
        if not any((checkout_root / directory).rglob("*.h")):
            raise RuntimeError(f"Required C header tree is empty: {directory}")
    output_root.mkdir(parents=True, exist_ok=True)
    target_root = output_root / ".fbw-fdr-cargo-target"
    cargo = "cargo.exe" if os.name == "nt" else "cargo"
    rustc = "rustc.exe" if os.name == "nt" else "rustc"
    rustc_version = _capture((rustc, "+1.91.1", "--version"), checkout_root)
    if not rustc_version.startswith("rustc 1.91.1 "):
        raise RuntimeError(f"Expected Rust 1.91.1, found {rustc_version}")
    _run(
        (
            cargo,
            "+1.91.1",
            "build",
            "--locked",
            "--release",
            "--manifest-path",
            str(checkout_root / "tools/fdr2csv/Cargo.toml"),
            "--target-dir",
            str(target_root),
        ),
        checkout_root,
    )
    executable_name = "fdr2csv.exe" if os.name == "nt" else "fdr2csv"
    built_binary = target_root / "release" / executable_name
    if not built_binary.is_file():
        raise RuntimeError(f"Cargo did not produce the expected binary: {built_binary}")
    version = _capture((str(built_binary), "--version"), checkout_root)
    if not version.startswith("fdr2csv 0.2.0"):
        raise RuntimeError(f"Unexpected converter binary version: {version}")
    smoke_test_converter(built_binary)
    binary_destination = output_root / executable_name
    shutil.copyfile(built_binary, binary_destination)
    if os.name != "nt":
        binary_destination.chmod(0o755)
    _write_source_archive(checkout_root, output_root / "fbw-fdr-converter-source.zip")
    return binary_destination


def smoke_test_converter(converter: Path) -> None:
    """Convert synthetic valid records for both officially supported interfaces.

    Args:
        converter (Path): Built current FDR converter executable.

    Returns:
        None: Both formats emitted a nonempty CSV with at least one data row.

    Raises:
        RuntimeError: If a format fails conversion or produces an invalid CSV.
    """
    with tempfile.TemporaryDirectory(prefix="fbw-fdr-smoke-") as temporary:
        work_directory = Path(temporary)
        for version in (3_200_006, 3_800_010):
            input_path = work_directory / f"input-{version}.fdr"
            output_path = work_directory / f"output-{version}.csv"
            input_path.write_bytes(gzip.compress(version.to_bytes(8, "little") + bytes(100_000)))
            _run((str(converter), "-i", str(input_path), "-o", str(output_path)), work_directory)
            try:
                with output_path.open("r", encoding="utf-8-sig", newline="") as handle:
                    reader = csv.reader(handle)
                    header = next(reader)
                    first_row = next(reader)
            except (OSError, UnicodeError, csv.Error, StopIteration) as error:
                raise RuntimeError(f"Converter smoke test failed for interface {version}: {error}") from error
            if not header or len(first_row) != len(header):
                raise RuntimeError(f"Converter smoke test produced an invalid row for interface {version}")


def _capture(arguments: tuple[str, ...], cwd: Path) -> str:
    """Run a bounded command and return its standard output.

    Args:
        arguments (tuple[str, ...]): Executable and its arguments.
        cwd (Path): Working directory for the command.

    Returns:
        str: Stripped standard output.

    Raises:
        RuntimeError: If the command fails or exceeds its timeout.
    """
    try:
        result = subprocess.run(
            arguments,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=BUILD_TIMEOUT_SECONDS,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Unable to run {arguments[0]}: {error}") from error
    if result.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {result.returncode}: {arguments[0]}")
    return result.stdout.strip()


def _run(arguments: tuple[str, ...], cwd: Path) -> None:
    """Run a bounded build command with output discarded.

    Args:
        arguments (tuple[str, ...]): Executable and its arguments.
        cwd (Path): Working directory for the command.

    Returns:
        None: The command completed successfully.

    Raises:
        RuntimeError: If the command fails or exceeds its timeout.
    """
    try:
        result = subprocess.run(
            arguments,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=BUILD_TIMEOUT_SECONDS,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Unable to run {arguments[0]}: {error}") from error
    if result.returncode != 0:
        raise RuntimeError(f"Build command failed with exit code {result.returncode}: {arguments[0]}")


def _write_source_archive(checkout: Path, archive: Path) -> None:
    """Write the pinned converter source and required include trees as a zip.

    Args:
        checkout (Path): Verified FlyByWire aircraft checkout.
        archive (Path): Destination zip path.

    Returns:
        None: The source archive was written with its license and instructions.

    Raises:
        RuntimeError: If git cannot create the archive.
    """
    command = ("git", "archive", "--format=zip", "--prefix=fbw-fdr-converter-source/", "HEAD", *SOURCE_PATHS)
    try:
        with archive.open("wb") as handle:
            result = subprocess.run(
                command,
                cwd=checkout,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=BUILD_TIMEOUT_SECONDS,
                shell=False,
            )
    except (OSError, subprocess.TimeoutExpired) as error:
        archive.unlink(missing_ok=True)
        raise RuntimeError(f"Unable to archive pinned converter source: {error}") from error
    if result.returncode != 0:
        archive.unlink(missing_ok=True)
        raise RuntimeError(f"git archive failed with exit code {result.returncode}")
    try:
        with zipfile.ZipFile(archive, mode="a", compression=zipfile.ZIP_DEFLATED) as source_zip:
            source_zip.writestr("fbw-fdr-converter-source/README.txt", SOURCE_ARCHIVE_README)
    except (OSError, zipfile.BadZipFile) as error:
        archive.unlink(missing_ok=True)
        raise RuntimeError(f"Unable to finalize source archive: {error}") from error


def main(arguments: list[str] | None = None) -> int:
    """Parse command-line paths and run the pinned source build.

    Args:
        arguments (list[str] | None): Optional command-line arguments.

    Returns:
        int: Zero after a successful converter build.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path, help="Absolute path to pinned aircraft checkout")
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    parsed = parser.parse_args(arguments)
    try:
        binary = build_converter(parsed.checkout, parsed.output)
    except RuntimeError as error:
        parser.error(str(error))
    print(binary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
