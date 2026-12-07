# FBW Recorder

FBW Recorder is an unofficial local flight diagnostics application for
FlyByWire aircraft, developed independently of FlyByWire Simulations.

The supported release target is Microsoft Flight Simulator 2024 on Windows
11 x64, with the FlyByWire A32NX or A380X. See the [user guide](docs/USER_GUIDE.md)
and [diagnostic sources](docs/DIAGNOSTIC_SOURCES.md) for activation and limits.
No data is automatically uploaded.

## Run from source

Use standard GIL CPython 3.14.10 and the shared dependency lock. From the
repository directory:

    uv sync --locked --python 3.14.10
    uv run --locked --python 3.14.10 fbw-recorder

Installations keep recordings and settings in the user's local data directory.
The command `fbw-recorder --stop` gracefully stops a running recorder, including
one left running after an unexpected desktop exit. Use `--data-dir` to select
an independent local profile.

The [tests](TESTING.md), [architecture](ARCHITECTURE.md) and
[release procedure](RELEASE.md) describe the contributor workflow.
