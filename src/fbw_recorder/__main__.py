# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/__main__.py
# Module Type: Composition root
# Purpose: Start the desktop or independent recorder command.
# Responsibilities: Inject the user profile and platform collectors at startup.
# Author: Rudolf Klusal
# License: GPL-3.0-only

import argparse
import json
import logging
import sys
import traceback
from pathlib import Path

from fbw_recorder import __version__
from fbw_recorder.infrastructure.settings import (
    SettingsError,
    default_data_directory,
    load_settings,
)
from fbw_recorder.services.client import (
    RecorderClient,
    RecorderRejected,
    RecorderUnavailable,
)

# Keep the worker's dependency graph independent of Qt. At the application
# boundary, preserve import failures for a windowed build's explicit smoke run.
_STARTUP_FAILURE: str | None = None
_SIMCONNECT_PROBE = any(
    argument == "--verify-simconnect" or argument.startswith("--verify-simconnect=")
    for argument in sys.argv[1:]
)
try:
    if _SIMCONNECT_PROBE:
        from fbw_recorder.collectors.simconnect_loader import probe_simconnect_runtime
    elif "--worker" in sys.argv:
        from fbw_recorder.collectors import make_collectors
        from fbw_recorder.services.worker import run_worker
    elif "--stop" not in sys.argv and "--status" not in sys.argv:
        from fbw_recorder.application.desktop import run_desktop
except Exception:
    if "--smoke-result" not in sys.argv and not _SIMCONNECT_PROBE:
        raise
    _STARTUP_FAILURE = traceback.format_exc()


def _smoke_failure(result_path: Path, detail: str) -> int:
    """Keep the original startup exception in an explicit smoke result.

    Args:
        result_path (Path): Temporary caller-owned verification output.
        detail (str): Traceback from the failed native launch.

    Returns:
        int: Nonzero exit status for the failed smoke.
    """
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(
        json.dumps({"status": "FAIL", "startup_error": detail}), encoding="utf-8"
    )
    return 1


def main() -> int:
    """Parse the launch mode and run the associated entry point.

    Returns:
        int: Zero for successful completion, otherwise a nonzero process code.
    """
    parser = argparse.ArgumentParser(prog="fbw-recorder", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--status", action="store_true", help="Show recorder state.")
    modes.add_argument("--stop", action="store_true", help="Stop the recorder.")
    modes.add_argument("--smoke-result", type=Path, help=argparse.SUPPRESS)
    modes.add_argument("--verify-simconnect", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, default=default_data_directory())
    parser.add_argument("--version", action="version", version=__version__)
    arguments = parser.parse_args()
    data_directory = arguments.data_dir.expanduser().resolve()

    if arguments.verify_simconnect is not None:
        result = (
            {"loaded": False, "reason": _STARTUP_FAILURE}
            if _STARTUP_FAILURE is not None else probe_simconnect_runtime()
        )
        report = arguments.verify_simconnect
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return 0 if result.get("loaded") is True else 1
    if _STARTUP_FAILURE is not None:
        return _smoke_failure(arguments.smoke_result, _STARTUP_FAILURE)
    if arguments.worker:
        try:
            settings = load_settings(data_directory)
            collectors = make_collectors(data_directory, settings)
            return run_worker(data_directory, collectors, settings)
        except (SettingsError, OSError) as error:
            logging.getLogger(__name__).error("Recorder startup failed: %s", error)
            return 1
    if arguments.stop or arguments.status:
        client = RecorderClient(data_directory)
        try:
            result = client.request("stop" if arguments.stop else "status")
        except (RecorderUnavailable, RecorderRejected) as error:
            if sys.stderr is not None:
                print(str(error), file=sys.stderr)
            return 1
        if sys.stdout is not None:
            print(json.dumps(result, indent=2))
        return 0
    if arguments.smoke_result is None:
        return run_desktop(data_directory)
    try:
        return run_desktop(data_directory, smoke_result=arguments.smoke_result)
    except Exception:
        return _smoke_failure(arguments.smoke_result, traceback.format_exc())


if __name__ == "__main__":
    raise SystemExit(main())
