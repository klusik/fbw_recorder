# FBW Recorder 0.1.0

**Release state:** draft candidate. This document is prepared for the Windows
qualification artifact; it does not claim that a public release has been
published.

## Included

- Local flight diagnostics for FlyByWire A32NX and A380X use with MSFS 2024 on
  Windows x64.
- Incident marking, bounded pre/post event history, timeline review, and
  explicit support archive export/import.
- Local diagnostic sources for SimConnect, aircraft package discovery,
  SimBridge logs, process performance, and Windows application error events.
- Offline CSV analysis and optional FDR conversion through a user-selected or
  packaged source-built converter.
- A native Windows onedir application, per-user installer, and portable ZIP are
  produced by the Windows qualification workflow.
- Standard CPython 3.14.10 x64 and an Inno Setup 7.1.1 x64 setup stub.
- A PHP Gallery-derived SimConnect transport with automatic loading of the
  bundled DLL, binary diagnostics and bounded reconnect.

## Qualification notes

This candidate's release status depends on exact hosted FULL and Windows
package evidence. Package output is unsigned. Live MSFS qualification is
tracked separately from replay, DLL loading and installer smoke.

The application is independent and is not an official product of FlyByWire
Simulations. It does not automatically upload recordings. Raw FDR is excluded
from an export unless the user opts in; included raw data may contain personal
information. Review the archive before sharing.
