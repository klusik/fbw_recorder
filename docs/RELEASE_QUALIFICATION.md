# Release qualification

Release claims must point to evidence for the exact source commit and tree.
Qualification stages are distinct; a result from one stage cannot substitute
for another.

## Required evidence

| Evidence | Producer | Establishes | Does not establish |
| --- | --- | --- | --- |
| BASIC source report | Hosted Ubuntu candidate workflow | Changed-source authoring contracts and packaging/workflow declaration checks for its exact SHA and merge base | Runtime correctness, Windows behavior, or live simulator compatibility. |
| FULL audit | Unprivileged Windows candidate run and owner-selected integration | Mandatory source, contracts, unit, integration, replay, GUI, and packaging test results for the exact candidate | Installer creation unless the separate package job also ran. |
| Windows package manifest | Reusable Windows x64 package workflow | Pinned runtime/tool versions, exact source/tree, asset digest set and unsigned status | Authenticode signing, general Windows hardware coverage, or user machine compatibility. |
| Native smoke evidence | Same package workflow | Source, frozen and installed launches, same-build reinstall, prior-candidate upgrade, uninstall and native DLL loading through qualified runtime layouts | Upgrade behavior across all prior versions or a live MSFS flight. |
| Live simulator record | Separate, explicitly identified live environment | Only the simulator, aircraft, OS, SDK and scenario actually exercised | Other environments, aircraft versions, or failure classes. |

Every required audit row must be PASS. Missing suite roots or platform evidence
are BLOCKED, never treated as success. The release selector binds the origin,
build, qualification run and PR to the exact source identity; manually written
summary text cannot override those checks.

## Build inputs and licensing

The project supports standard CPython `>=3.14,<3.15`. Hosted checks and
Windows packaging use 3.14.10 with the standard GIL build and x64 wheels.
Runtime and build dependencies come from committed `uv.lock`.

The package builds an x64 PyInstaller onedir directory and an Inno Setup
per-user installer, then produces a portable ZIP from that same tested payload.
The workflow provisions official Inno Setup 7.1.1 x64, verifies the
distribution SHA-256, and records the actual compiler version and PE
architecture. `SetupArchitecture=x64` selects the installer stub. Packaging
checks the resulting PE separately from the compiler.
The pinned FDR converter is built from FlyByWire aircraft commit
`9cc12dd9035b112a2acc45e98ef76643b1ce1079`, with Rust 1.91.1, locked Cargo
dependencies, and LLVM/Clang for bindgen. The build carries a corresponding
source archive and preserves upstream GPL and other notices. Windows builds
verify the checked-in Microsoft SimConnect DLL and package it in both
distributions. Native loading checks cover the source checkout, frozen build,
installed application and extracted portable ZIP.

The manifest includes asset hashes, source and tree IDs, tool versions,
converter provenance, native smoke results and `signing: unsigned`. The smoke
results record initial native Windows hotkey registration on each launch. The
workflow verifies all required files against `SHA256SUMS.txt`; checksum
verification establishes integrity relative to that manifest, not authenticity
or a digital signature. Review `LICENSE`, `THIRD_PARTY_NOTICES.md`, and bundled
licenses before distribution.

## Coverage limits

Headless Qt execution is used only for the Linux GUI suite. Windows FULL runs
native Qt tests; package smoke launches frozen and installed Windows binaries.
Neither is evidence of real-time performance on a pilot's hardware. Replay
tests use deterministic synthetic inputs and do not demonstrate live
SimConnect, aircraft, SimBridge, or Coherent availability. The current docs
record live MSFS 2020 and 2024 simulator validation separately from native DLL
loading and replay evidence.
