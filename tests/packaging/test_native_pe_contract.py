# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/packaging/test_native_pe_contract.py
# Module Type: Packaging contract tests
# Purpose: Verify strict x64 PE validation in the Windows release builder.
# Responsibilities: Exercise valid, wrong-architecture, and malformed native fixtures.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Check the native binary architecture parser with synthetic PE headers."""

import runpy
from pathlib import Path
import struct
from typing import Callable, TypedDict, cast

import pytest


ROOT = Path(__file__).resolve().parents[2]

# Purpose: Place fixture PE data after a conventional DOS stub.
# Type: int. Units: bytes. Scope: synthetic packaging PE images.
# Consumers: _pe_fixture. Rationale: Keep headers realistic and compact.
TEST_PE_HEADER_OFFSET_BYTES = 128
# Purpose: Include the minimal fields consumed from an optional PE32+ header.
# Type: int. Units: bytes. Scope: synthetic packaging PE images.
# Consumers: _pe_fixture. Rationale: The parser requires only the magic value.
TEST_OPTIONAL_HEADER_BYTES = 2


class PEMetadata(TypedDict):
    """Describe the validated architecture fields returned by the builder."""

    machine: str
    optional_header: str
    machine_code: int
    optional_header_magic: int


def _pe_fixture(machine: int, optional_magic: int = 0x020B) -> bytes:
    """Build a minimal bounded MZ/PE image for architecture tests.

    Args:
        machine (int): COFF machine value.
        optional_magic (int): PE optional-header magic value.

    Returns:
        bytes: Synthetic image containing DOS, PE, COFF and optional headers.
    """
    coff_offset = TEST_PE_HEADER_OFFSET_BYTES + 4
    optional_offset = coff_offset + 20
    data = bytearray(optional_offset + TEST_OPTIONAL_HEADER_BYTES)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, TEST_PE_HEADER_OFFSET_BYTES)
    data[TEST_PE_HEADER_OFFSET_BYTES:coff_offset] = b"PE\0\0"
    struct.pack_into("<H", data, coff_offset, machine)
    struct.pack_into("<H", data, coff_offset + 16, TEST_OPTIONAL_HEADER_BYTES)
    struct.pack_into("<H", data, optional_offset, optional_magic)
    return bytes(data)


def _builder_helpers() -> tuple[
    Callable[[Path], PEMetadata],
    Callable[[Path, str], PEMetadata],
]:
    """Load only the builder's pure PE helpers without running a build.

    Returns:
        tuple[Callable[[Path], PEMetadata], Callable[[Path, str], PEMetadata]]:
            Parser and strict x64 validator functions.
    """
    namespace = runpy.run_path(str(ROOT / "scripts/build_windows.py"))
    return (
        cast(Callable[[Path], PEMetadata], namespace["_read_pe_metadata"]),
        cast(
            Callable[[Path, str], PEMetadata],
            namespace["_require_x64_pe"],
        ),
    )


def test_native_pe_parser_identifies_x64_pe32_plus(
    tmp_path: Path,
) -> None:
    """Accept only the expected AMD64 and PE32+ field combination.

    Args:
        tmp_path (Path): Temporary synthetic executable path.

    Returns:
        None: Parsed metadata records both readable and numeric fields.
    """
    image = tmp_path / "x64.exe"
    image.write_bytes(_pe_fixture(0x8664))
    read_metadata, require_x64 = _builder_helpers()

    metadata = read_metadata(image)
    validated = require_x64(image, "test executable")

    assert metadata == {
        "machine": "AMD64",
        "optional_header": "PE32+",
        "machine_code": 0x8664,
        "optional_header_magic": 0x020B,
    }
    assert validated == metadata


@pytest.mark.parametrize(
    ("machine", "optional_magic"),
    ((0x014C, 0x010B), (0x8664, 0x010B), (0x014C, 0x020B)),
)
def test_native_pe_validator_rejects_non_x64_pe32_plus(
    tmp_path: Path,
    machine: int,
    optional_magic: int,
) -> None:
    """Reject x86 or PE32 binaries even when their headers are otherwise valid.

    Args:
        tmp_path (Path): Temporary synthetic executable path.
        machine (int): COFF architecture value.
        optional_magic (int): Optional-header architecture value.

    Returns:
        None: The strict release validator rejects every non-x64 combination.
    """
    image = tmp_path / "wrong-architecture.exe"
    image.write_bytes(_pe_fixture(machine, optional_magic))
    _read_metadata, require_x64 = _builder_helpers()

    with pytest.raises(RuntimeError, match=r"must be AMD64 PE32\+"):
        require_x64(image, "test installer")


def test_native_pe_parser_rejects_truncated_headers(tmp_path: Path) -> None:
    """Reject truncated data instead of accepting a plausible DOS prefix.

    Args:
        tmp_path (Path): Temporary malformed image path.

    Returns:
        None: Invalid image framing raises a bounded parser error.
    """
    image = tmp_path / "truncated.exe"
    image.write_bytes(b"MZ" + bytes(8))
    read_metadata, _require_x64 = _builder_helpers()

    with pytest.raises(RuntimeError, match="MZ image|PE header"):
        read_metadata(image)
