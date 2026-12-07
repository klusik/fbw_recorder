# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/analysis/fdr/__init__.py
# Module Type: Python package
# Purpose: Detect and convert FBW FDR files and analyze converted CSV data.
# Responsibilities: Expose safe conversion and bounded, column-aware analyses.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""FBW FDR format conversion and diagnostic analysis."""

import csv
import gzip
import math
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import zlib
from pathlib import Path

from fbw_recorder.models.records import JsonObject


class FdrError(RuntimeError):
    """Report an invalid FDR input or an unsuccessful conversion."""


# Type: int; Units: points; Scope: each analysis series; Consumers: plot UI; Rationale: bound memory and rendering work for long recordings.
MAX_SERIES_POINTS = 5000
# Type: int; Units: bytes; Scope: CSV input; Consumers: parser; Rationale: cap resource use when opening user-provided files.
MAX_CSV_BYTES = 512 * 1024 * 1024
# Type: int. Units: bytes. Scope: one conversion input.
# Consumers: FDR snapshot copy. Rationale: match the recorder artifact limit
# and avoid unbounded temporary copies of user-selected source files.
MAX_FDR_INPUT_BYTES = 512 * 1024 * 1024
# Type: int. Units: bytes. Scope: private working copy.
# Consumers: FDR snapshot copy. Rationale: bound memory and cancellation delay.
COPY_BLOCK_BYTES = 1024 * 1024
# Type: int; Units: rows; Scope: input CSV; Consumers: analysis parser; Rationale: cap in-memory field parsing for exceptionally long files.
MAX_CSV_ROWS = 100_000
# Type: float; Units: seconds; Scope: external converter process; Consumers: subprocess runner; Rationale: prevent hung conversion jobs.
CONVERTER_TIMEOUT_SECONDS = 300.0
# Type: float. Units: seconds. Scope: a running external FDR converter.
# Consumers: conversion waiter. Rationale: check output growth and cancellation
# without a busy loop.
CONVERTER_POLL_SECONDS = 0.05


def _copy_input(
    source: Path, destination: Path, cancel: threading.Event | None
) -> None:
    """Create a bounded working copy and verify the source stayed stable.

    Args:
        source (Path): Original local recording selected for conversion.
        destination (Path): Private temporary input file.
        cancel (threading.Event | None): Optional cancellation during copy.

    Returns:
        None: A complete, stable snapshot is available to the converter.
    """
    try:
        with source.open("rb") as reader, destination.open("xb") as writer:
            original = os.fstat(reader.fileno())
            if not stat.S_ISREG(original.st_mode):
                raise FdrError("Select a regular FDR recording file")
            if not 0 < original.st_size <= MAX_FDR_INPUT_BYTES:
                raise FdrError("FDR input is empty or exceeds the conversion limit")
            remaining = original.st_size
            while remaining:
                if cancel is not None and cancel.is_set():
                    raise FdrError("FDR conversion cancelled")
                block = reader.read(min(remaining, COPY_BLOCK_BYTES))
                if not block:
                    raise FdrError("FDR recording changed during snapshot")
                writer.write(block)
                remaining -= len(block)
            final = os.fstat(reader.fileno())
            if final.st_size != original.st_size or final.st_mtime_ns != original.st_mtime_ns:
                raise FdrError("FDR recording changed during snapshot")
    except OSError as error:
        raise FdrError(f"Unable to create safe FDR working copy: {error}") from error


def detect_version(input_file: Path) -> int:
    """Read the interface version from a gzip-compressed FBW FDR.

    Args:
        input_file (Path): Path to an FBW FDR file.

    Returns:
        int: The little-endian 64-bit interface version.

    Raises:
        FdrError: If the input is unreadable, incomplete, or not compressed FBW FDR.
    """
    if not input_file.is_file():
        raise FdrError("Select an existing FDR recording file")
    try:
        with input_file.open("rb") as raw:
            if raw.read(2) != b"\x1f\x8b":
                raise FdrError("Unsupported FDR: expected gzip-compressed FBW data")
            raw.seek(0)
            with gzip.GzipFile(fileobj=raw) as stream:
                version_bytes = stream.read(8)
    except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as error:
        raise FdrError(f"Unable to read FDR version: {error}") from error
    if len(version_bytes) != 8:
        raise FdrError("FDR is truncated before its version header")
    version = int.from_bytes(version_bytes, byteorder="little", signed=False)
    if version > 100_000_000:
        raise FdrError(f"Unknown FDR interface version: {version}")
    return version


def convert_fdr(
    input_file: Path,
    output_file: Path,
    converter_directory: Path | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Convert an FDR using a version-matched converter.

    The source is copied into a private temporary directory; conversion never
    writes beside or modifies the original recording. With no configured
    directory, the packaged source-built converter handles only the two exact
    current interface versions. Explicit directories may contain that current
    tool or historical ``fdr2csv_vNN.exe`` tools.

    Args:
        input_file (Path): Original FDR path.
        output_file (Path): Destination CSV path.
        converter_directory (Path | None): Explicit directory containing
            converter tools.
        cancel (threading.Event | None): Optional cancellation event checked
            before and during execution.

    Returns:
        Path: The validated output CSV path.

    Raises:
        FdrError: If format is unsupported, tool is absent, conversion fails, or
            cancellation occurs.
    """
    version = detect_version(input_file)
    current_version = version in {3_200_006, 3_800_010}
    if converter_directory is None:
        if not current_version:
            raise FdrError(f"FDR version {version} requires an explicitly configured historical converter")
        resource_root = Path(__file__).resolve().parents[2] / "resources" / "fdr"
        executable = resource_root / ("fdr2csv.exe" if os.name == "nt" else "fdr2csv")
    elif current_version:
        tool_name = "fdr2csv.exe" if os.name == "nt" else "fdr2csv"
        executable = converter_directory.resolve() / tool_name
    elif version <= 99:
        executable = converter_directory.resolve() / f"fdr2csv_v{version:02d}.exe"
    else:
        raise FdrError(f"No supported converter mapping exists for FDR version {version}")
    if not executable.is_file() or executable.is_symlink():
        raise FdrError(f"No trusted converter is available for FDR version {version}")
    if cancel is not None and cancel.is_set():
        raise FdrError("FDR conversion cancelled")
    destination = output_file.resolve()
    if input_file.resolve() == destination or output_file.is_symlink():
        raise FdrError("CSV output must be a separate, non-symlink path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fbw-fdr-") as temporary:
        work = Path(temporary)
        safe_input = work / "input.fdr"
        partial_output = work / "output.csv"
        _copy_input(input_file, safe_input, cancel)
        if detect_version(safe_input) != version:
            raise FdrError("FDR format changed before conversion")
        arguments = [str(executable.resolve()), "-i", str(safe_input), "-o", str(partial_output)]
        process: subprocess.Popen[bytes] | None = None
        try:
            process = subprocess.Popen(
                arguments,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            deadline = time.monotonic() + CONVERTER_TIMEOUT_SECONDS
            while process.poll() is None:
                if cancel is not None and cancel.is_set():
                    raise FdrError("FDR conversion cancelled")
                if time.monotonic() >= deadline:
                    raise FdrError("FDR converter timed out")
                if partial_output.exists() and partial_output.stat().st_size > MAX_CSV_BYTES:
                    raise FdrError("Converted CSV exceeds the supported size")
                time.sleep(CONVERTER_POLL_SECONDS)
        except OSError as error:
            raise FdrError(f"Unable to launch configured converter: {error}") from error
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode != 0:
            raise FdrError(f"FDR converter exited with {process.returncode}")
        _validate_csv(partial_output)
        try:
            with tempfile.TemporaryDirectory(prefix="fbw-csv-", dir=destination.parent) as output_temporary:
                staged_output = Path(output_temporary) / "result.csv"
                shutil.copyfile(partial_output, staged_output)
                os.replace(staged_output, destination)
        except OSError as error:
            raise FdrError(f"Unable to save converted CSV: {error}") from error
    return destination


def _validate_csv(csv_file: Path) -> tuple[list[str], int]:
    """Validate CSV structure and return its header and data-row count.

    Args:
        csv_file (Path): CSV file to validate.

    Returns:
        tuple[list[str], int]: Complete header fields and data-row count.

    Raises:
        FdrError: If the file is empty, oversized, malformed or has invalid headers.
    """
    try:
        if csv_file.stat().st_size == 0 or csv_file.stat().st_size > MAX_CSV_BYTES:
            raise FdrError("Converted CSV is empty or exceeds the size limit")
        with csv_file.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader)
            if not header or any(not item for item in header) or len(set(header)) != len(header):
                raise FdrError("Converted CSV has an invalid header")
            row_count = 0
            for row_number, row in enumerate(reader, start=1):
                if len(row) != len(header):
                    raise FdrError(f"CSV row {row_number} does not match the header width")
                if row_number > MAX_CSV_ROWS:
                    raise FdrError("CSV exceeds the row limit")
                row_count = row_number
    except (OSError, UnicodeError, csv.Error, StopIteration) as error:
        raise FdrError(f"Converted CSV is invalid: {error}") from error
    return header, row_count


def analyze_csv(csv_file: Path) -> JsonObject:
    """Compute available upstream-style diagnostic series from a CSV file.

    Args:
        csv_file (Path): Converted FBW FDR CSV file.

    Returns:
        JsonObject: JSON-compatible analyses, each with availability, missing
            fields, bounded plotted series and basic numeric summaries.

    Raises:
        FdrError: If the CSV is unreadable or malformed.
    """
    header, row_count = _validate_csv(csv_file)
    time_column = "fbw.sim.time.simulation_time"
    if "base.simulation_time_s" in header:
        time_column = "base.simulation_time_s"
        is_a380 = "master_prim.fg_logic.ap_1_engaged" in header
        if is_a380:
            lateral = "master_prim.fg_mode_logic.lateral_modes."
            vertical = "master_prim.fg_mode_logic.longitudinal_modes."
            armed = "master_prim.fg_mode_logic.armed_modes."
            ap_one = "master_prim.fg_logic.ap_1_engaged"
            ap_two = "master_prim.fg_logic.ap_2_engaged"
            athr_active = "master_prim.fg_mode_logic.athr_active"
            athr_mode = "master_prim.fg_mode_logic.athr_fma_mode"
            pitch_rate = "master_prim.general_logic.ir_computation_data.theta_dot_deg_s"
            roll_rate = "master_prim.general_logic.ir_computation_data.phi_dot_deg_s"
            aoa_limit = "master_prim.fctl_logic.alpha_prot_deg"
            lever_one = "specific.simulation_input_throttle_lever_1_angle"
            lever_two = "specific.simulation_input_throttle_lever_2_angle"
        else:
            lateral = "fmgc_1.ap_fd_logic.lateral_modes."
            vertical = "fmgc_1.ap_fd_logic.longitudinal_modes."
            armed = "fmgc_1.ap_fd_logic.armed_modes."
            ap_one = "elac_1.discrete_outputs.ap_1_authorised"
            ap_two = "elac_1.discrete_outputs.ap_2_authorised"
            athr_active = "fmgc_1.athr.athr_active"
            athr_mode = "fmgc_1.athr.fma_mode"
            pitch_rate = "fmgc_1.logic.ir_computation_data.body_pitch_rate_deg_s.Data"
            roll_rate = "fmgc_1.logic.ir_computation_data.body_roll_rate_deg_s.Data"
            aoa_limit = "specific.aircraft_is_alpha_floor_condition_active"
            lever_one = "sec_1.bus_outputs.thrust_lever_angle_1_deg.Data"
            lever_two = "sec_1.bus_outputs.thrust_lever_angle_2_deg.Data"
        definitions: list[tuple[str, tuple[tuple[str, str, str], ...]]] = [
            ("Autopilot Disconnect Analysis", (("base.simulation_input_sidestick_pitch_pos", "Elevator input", "normalized"), ("base.simulation_input_sidestick_roll_pos", "Aileron input", "normalized"), ("base.simulation_input_rudder_pos", "Rudder input", "normalized"), (ap_one, "AP1 engaged" if is_a380 else "AP1 authorized", "boolean"), (ap_two, "AP2 engaged" if is_a380 else "AP2 authorized", "boolean"))),
            ("Autopilot Lateral Mode Analysis", tuple((lateral + field, field.removesuffix("_active").replace("_", " ").title(), "boolean") for field in ("hdg_active", "trk_active", "nav_active", "loc_cpt_active", "loc_trk_active", "land_active", "rollout_submode_active")) + ((armed + "nav_armed", "NAV armed", "boolean"), (armed + "loc_armed", "LOC armed", "boolean"))),
            ("Autopilot Vertical Mode Analysis", tuple((vertical + field, field.removesuffix("_active").replace("_", " ").title(), "boolean") for field in ("clb_active", "des_active", "op_clb_active", "op_des_active", "vs_active", "fpa_active", "alt_acq_active", "alt_hold_active", "gs_capt_active", "gs_trk_active", "flare_active")) + ((armed + "alt_acq_armed", "ALT armed", "boolean"), (armed + "clb_armed", "CLB armed", "boolean"), (armed + "des_armed", "DES armed", "boolean"))),
            ("Autothrust Analysis", ((athr_active, "Autothrust active", "boolean"), (athr_mode, "Autothrust mode", "mode"), (lever_one, "Lever angle 1", "deg"), (lever_two, "Lever angle 2", "deg"))),
            ("Controller Input Analysis", (("base.simulation_input_sidestick_pitch_pos", "Elevator", "normalized"), ("base.simulation_input_sidestick_roll_pos", "Aileron", "normalized"), ("base.simulation_input_rudder_pos", "Rudder", "normalized"))),
            ("Thrust Analysis", (("specific.aircraft_engine_1_N1_percent", "Engine 1 N1", "%"), ("specific.aircraft_engine_2_N1_percent", "Engine 2 N1", "%"), (lever_one, "Lever angle 1", "deg"), (lever_two, "Lever angle 2", "deg"))),
            ("Flight Time Analysis", (("base.simulation_rate", "Simulation rate", "ratio"), ("base.simulation_delta_time_s", "Simulation delta", "s"))),
            ("Pitch and Roll Analysis", (("base.aircraft_Theta_deg", "Pitch", "deg"), ("base.aircraft_Phi_deg", "Roll", "deg"), (pitch_rate, "Pitch rate", "deg/s"), (roll_rate, "Roll rate", "deg/s"))),
            ("Engine Analysis", (("specific.aircraft_engine_1_N1_percent", "Engine 1 N1", "%"), ("specific.aircraft_engine_2_N1_percent", "Engine 2 N1", "%"))),
            ("AoA Analysis", (("base.aircraft_alpha_deg", "Angle of attack", "deg"), (aoa_limit, "AoA protection", "state" if is_a380 else "boolean"))),
            ("Flight Route Analysis", (("base.aircraft_position_latitude_deg", "Latitude", "deg"), ("base.aircraft_position_longitude_deg", "Longitude", "deg"))),
        ]
    else:
        definitions = [
            ("Autopilot Disconnect Analysis", (("fbw.sim.input.delta_eta_pos", "Elevator input", "normalized"), ("fbw.sim.input.delta_xi_pos", "Aileron input", "normalized"), ("fbw.sim.input.delta_zeta_pos", "Rudder input", "normalized"), ("ap_sm.output.enabled_AP1", "AP1", "boolean"), ("ap_sm.output.enabled_AP2", "AP2", "boolean"))),
            ("Autopilot Lateral Mode Analysis", (("ap_sm.output.lateral_mode", "Lateral mode", "mode"), ("ap_sm.output.lateral_mode_armed", "Armed lateral mode", "mode"), ("ap_sm.input.HDG_push", "Heading push", "boolean"), ("ap_sm.input.APPR_push", "Approach push", "boolean"))),
            ("Autopilot Vertical Mode Analysis", (("ap_sm.output.vertical_mode", "Vertical mode", "mode"), ("ap_sm.output.vertical_mode_armed", "Armed vertical mode", "mode"), ("ap_sm.data.H_radio_ft", "Radio altitude", "ft"))),
            ("Autothrust Analysis", (("athr.output.status", "Status", "mode"), ("athr.output.mode", "Mode", "mode"), ("athr.input.TLA_1_deg", "Lever angle 1", "deg"), ("athr.input.TLA_2_deg", "Lever angle 2", "deg"))),
            ("Controller Input Analysis", (("fbw.sim.input.delta_eta_pos", "Elevator", "normalized"), ("fbw.sim.input.delta_xi_pos", "Aileron", "normalized"), ("fbw.sim.input.delta_zeta_pos", "Rudder", "normalized"))),
            ("Thrust Analysis", (("fbw.sim.data.engine_1_thrust_lbf", "Engine 1 thrust", "lbf"), ("fbw.sim.data.engine_2_thrust_lbf", "Engine 2 thrust", "lbf"), ("fbw.sim.data.thrust_lever_1_pos", "Lever 1", "normalized"), ("fbw.sim.data.thrust_lever_2_pos", "Lever 2", "normalized"))),
            ("Flight Time Analysis", (("fbw.sim.data.simulation_rate", "Simulation rate", "ratio"), ("fbw.sim.time.dt", "Simulation delta", "s"))),
            ("Pitch and Roll Analysis", (("fbw.sim.data.Theta_deg", "Pitch", "deg"), ("fbw.sim.data.Phi_deg", "Roll", "deg"), ("fbw.sim.data.qk_deg_s", "Pitch rate", "deg/s"), ("fbw.sim.data.pk_deg_s", "Roll rate", "deg/s"))),
            ("Engine Analysis", (("engine.engineEngine1N1", "Engine 1 N1", "%"), ("engine.engineEngine2N1", "Engine 2 N1", "%"), ("engine.engineEngine1EGT", "Engine 1 EGT", "deg"), ("engine.engineEngine2EGT", "Engine 2 EGT", "deg"))),
            ("AoA Analysis", (("fbw.sim.data.alpha_deg", "Angle of attack", "deg"), ("fbw.sim.data_speeds_aoa.alpha_filtered_deg", "Filtered AoA", "deg"), ("fbw.sim.data_speeds_aoa.alpha_prot_deg", "Protection AoA", "deg"))),
            ("Flight Route Analysis", (("fbw.sim.data.latitude_deg", "Latitude", "deg"), ("fbw.sim.data.longitude_deg", "Longitude", "deg"))),
        ]
    missing_columns: list[list[str]] = []
    sample_indexes = set(_sample_indexes(row_count, MAX_SERIES_POINTS))
    vectors_x: list[list[list[float]]] = []
    vectors_y: list[list[list[float]]] = []
    summaries: list[list[dict[str, float | int]]] = []
    for _, signals in definitions:
        missing_columns.append(sorted({time_column, *(field for field, _, _ in signals)}.difference(header)))
        vectors_x.append([[] for _ in signals])
        vectors_y.append([[] for _ in signals])
        summaries.append([{"min": math.inf, "max": -math.inf, "samples": 0} for _ in signals])
    try:
        with csv_file.open("r", encoding="utf-8-sig", newline="") as handle:
            for row_index, row in enumerate(csv.DictReader(handle)):
                for analysis_index, (_, signals) in enumerate(definitions):
                    if missing_columns[analysis_index]:
                        continue
                    try:
                        timestamp = float(row[time_column])
                        parsed = [float(row[field]) for field, _, _ in signals]
                    except (ValueError, TypeError, KeyError):
                        continue
                    if not math.isfinite(timestamp) or not all(math.isfinite(value) for value in parsed):
                        continue
                    for signal_index, value in enumerate(parsed):
                        summary = summaries[analysis_index][signal_index]
                        summary["min"] = min(float(summary["min"]), value)
                        summary["max"] = max(float(summary["max"]), value)
                        summary["samples"] = int(summary["samples"]) + 1
                        if row_index in sample_indexes:
                            vectors_x[analysis_index][signal_index].append(timestamp)
                            vectors_y[analysis_index][signal_index].append(value)
    except (OSError, UnicodeError, csv.Error) as error:
        raise FdrError(f"Unable to read analysis CSV: {error}") from error
    analyses: list[JsonObject] = []
    for analysis_index, (name, signals) in enumerate(definitions):
        series: list[JsonObject] = []
        analysis_summary: JsonObject = {}
        if not missing_columns[analysis_index]:
            for signal_index, (_, label, unit) in enumerate(signals):
                x_values = vectors_x[analysis_index][signal_index]
                y_values = vectors_y[analysis_index][signal_index]
                series.append({"name": label, "unit": unit, "x": x_values, "y": y_values})
                summary = summaries[analysis_index][signal_index]
                if int(summary["samples"]):
                    analysis_summary[label] = summary
        analyses.append({
            "name": name,
            "available": not missing_columns[analysis_index] and row_count > 0,
            "missing": missing_columns[analysis_index],
            "series": series,
            "summary": analysis_summary,
        })
    return {"columns": header, "row_count": row_count, "analyses": analyses}


def _sample_indexes(length: int, maximum: int) -> list[int]:
    """Return deterministic evenly spaced indexes bounded by maximum.

    Args:
        length (int): Number of source samples.
        maximum (int): Maximum indexes to return.

    Returns:
        list[int]: Ordered source indexes, no longer than maximum.
    """
    if length <= maximum:
        return list(range(length))
    return [round(index * (length - 1) / (maximum - 1)) for index in range(maximum)]
