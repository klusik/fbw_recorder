# FDR analysis and conversion

## Format detection and conversion

`detect_version` follows the current FBW reader's framing rule: FDR bytes are
gzip-compressed, and the decompressed stream begins with a little-endian
unsigned 64-bit interface version. A missing gzip signature, short header,
corrupt stream, or implausibly large version is rejected. The result is a file
interface version, not a simulator version or aircraft guess.

`convert_fdr` uses the packaged source-built converter for current interface
versions `3200006` and `3800010`. It locates that tool relative to the installed
Python package, never relative to the working directory. When an explicit
converter directory is given, that directory is used: current formats look for
`fdr2csv.exe` on Windows or `fdr2csv` elsewhere; legacy versions 0 through 99
look for the exact `fdr2csv_vNN.exe`. It never chooses a converter based only
on aircraft or selects a mismatched version. Unknown versions fail closed.
It copies the original into a private temporary directory, invokes an argument
vector without a shell, sends process output to the null device, enforces
cancellation and a five-minute timeout, checks the exit code and CSV structure,
then writes the result atomically. It does not modify the source FDR.

The upstream historical EXEs are deliberately not distributed: matching source
and corresponding-source status were not established. Historic conversion
requires an explicitly configured matching user tool. The current Rust source
converter is built at packaging time from aircraft commit
`9cc12dd9035b112a2acc45e98ef76643b1ce1079`, using locked Cargo dependencies,
Rust 1.91.1 and LLVM/Clang/libclang for bindgen. The build helper produces the
binary and a source archive containing the original license, Cargo.lock,
converter sources, wrappers and the A320/A380 include trees. No converter
binary is committed. This path claims support only for exact A320 interface
`3200006` and A380 interface `3800010`; historic interfaces are not covered by
the bundled converter.

## Analyses and coverage

`analyze_csv` prepares JSON-compatible data while the UI owns rendering. Each
named analysis includes `available`, exact missing column names, data series
and numeric summaries. Historical converter series use
`fbw.sim.time.simulation_time` for x; current source-converter series use
`base.simulation_time_s`. Vectors are deterministically sampled to at most
5,000 points; CSV input is bounded to 512 MiB and 100,000 rows. Non-numeric and
non-finite sample rows are skipped. The full header is retained for diagnosis.

The diagnostic categories follow upstream commit
`ba28508a221c05f535ef05a92e5e7f5658d00d0d`. For current source-converter CSVs,
the analysis maps actual flattened A320/A380 fields such as
`base.simulation_input_sidestick_pitch_pos`, `fmgc_1.ap_fd_logic.*`, and
`master_prim.fg_mode_logic.*` into the same report categories.

| Analysis | Data represented |
| --- | --- |
| Autopilot Disconnect | Sidestick axes and AP1/AP2 states |
| Autopilot Lateral Mode | Active/armed lateral modes |
| Autopilot Vertical Mode | Active/armed vertical modes |
| Autothrust | Status, mode and thrust lever angles |
| Controller Input | Elevator, aileron and rudder normalized inputs |
| Thrust | Engine N1 and thrust lever angles |
| Flight Time | Simulation rate and simulation delta |
| Pitch and Roll | Attitude and angular rates |
| Engine | N1 for engines one and two |
| AoA | Angle of attack and available protection state/threshold |
| Flight Route | Local latitude/longitude series only; no external map or route sharing |

Current converter records expose mode booleans rather than legacy integer mode
codes; these remain individual mode series. Some older/current fields such as
engine EGT, FDR-only disconnect button inputs and some AoA thresholds are not
emitted by every schema, so those views may contain fewer series. Flight Time
currently returns source signals; it does not calculate the upstream FPS or
sample-rate derived series. No claim is made that every original visual panel
or every FDR interface is covered.

## Provenance and license

The upstream FDR Analysis repository is GPL-3.0 at commit
`ba28508a221c05f535ef05a92e5e7f5658d00d0d`. Its README, LICENSE,
`docs/data_fields.txt`, support HOWTO and Python analysis scripts were reviewed.
This module implements the fields and diagnostic intent; upstream GUI and
plotting code were not copied. The source converter reference is FlyByWire
aircraft commit `9cc12dd9035b112a2acc45e98ef76643b1ce1079` at
`tools/fdr2csv`. Its `main.rs` implements gzip framing and reads the u64
version. The build helper preserves the original aircraft LICENSE and
corresponding source. This project's GPL-3.0-only licensing is compatible with
the reviewed GPLv3 terms.
