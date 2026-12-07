# Diagnostic source coverage

## SimConnect SDK backend

The Windows collector adapts PHP Gallery's read-only ctypes transport for a
continuous recorder connection. Its serial owner loads the runtime, handles
HRESULTs and OPEN, QUIT and exception packets, and validates the size and
identity of data replies before decoding them. A dropped or restarted simulator
enters bounded reconnect while other collectors keep running.

The Windows installer and portable ZIP include the pinned SimConnect DLL.
Automatic lookup uses the bundled runtime before searching local SDK
locations. Settings and `FBW_SIMCONNECT_DLL` provide explicit diagnostic
overrides. The worker records the loaded DLL's origin, absolute path, PE
architecture, hash and available file version. The SDK package version is
available separately for the exact reference hash.

The retained SimVars in `src/fbw_recorder/resources/simvars-v1.json` are
read-only and sampled once per second. Missing title and data packets stay
absent. Non-finite numeric values are recorded as null with the affected names
in `invalid_fields`. The collector uses SDK read requests exclusively,
including on reconnect.

Keep live simulator coverage separate from protocol fixtures and native DLL
loading checks. The application can identify MSFS 2020 and 2024 by server
metadata. A real flight on each simulator remains a qualification step.
For the pinned source and DLL provenance see the
[reference provenance](REFERENCE_PROVENANCE.md) and
[MSFS 2024 SimConnect SDK](https://docs.flightsimulator.com/msfs2024/retail/programming-apis/simconnect/simconnect-sdk/).

## Aircraft package discovery

Configured package/work roots are combined with two known MSFS 2024 Windows
locations when present:

* Store MSFS 2024: `%LOCALAPPDATA%/Packages/Microsoft.Limitless_8wekyb3d8bbwe/LocalState/packages/{flybywire-aircraft-a320-neo,flybywire-aircraft-a380-842}/work`
* Steam MSFS 2024: `%APPDATA%/Microsoft Flight Simulator 2024/Packages/{flybywire-aircraft-a320-neo,flybywire-aircraft-a380-842}/work`

These are narrow work-directory candidates from the known 2024 package/account
roots and FBW package names; they do not trigger recursive scans of common
Community or Official package trees. The upstream FDR documentation directly
verifies the analogous MSFS 2020 Store and Steam work-folder convention. Since
the reference tree has no live MSFS 2024 installation, the 2024 locations still
need user simulator qualification. Configured work paths remain supported.

For aircraft metadata, the collector inspects direct package candidates and
common `Community`, `Official`, `Packages`, and `work` children. It records manifest identity and
version for package names/titles containing A32NX or A380X. Installation is not
evidence the aircraft is active; only SimConnect title data can establish an
active title. User work roots remain necessary for custom package locations.

## SimBridge

The [SimBridge logger at commit `eff4d5f`](https://github.com/flybywiresim/simbridge/blob/eff4d5f8a04632b31769cded854fc0b93cfb42be/apps/server/src/config/winston.service.ts)
defines logs under `resources/logs`, names them `fbw-simbridge-%DATE%.log`, and
rotates by date, size, and retention. Its path utility selects
`Documents/FlyByWireSim/Simbridge`, falling back to
`AppData/FlyByWireSim/Simbridge` in its [path utility](https://github.com/flybywiresim/simbridge/blob/eff4d5f8a04632b31769cded854fc0b93cfb42be/apps/server/src/utilities/pathUtil.ts).
The collector follows that layout, tails only
these text logs, bounds reads to 64 KiB, and resets its cursor on truncation or
file replacement. It records process names but does not copy configuration
files or claim a SimBridge version without a verified manifest.

## Performance and Windows events

`psutil` is a pinned runtime dependency and supplies per-process CPU, working
set, private memory when available, thread count, handles and I/O counters
where supported, PID, and process creation time, plus recorder process metrics.
It also samples system RAM and free space on the recorder data volume. GPU
utilization and per-process GPU memory are not yet collected. Total GPU memory
is never attributed to a process.

On Windows, a bounded PowerShell `Get-WinEvent` query reads recent Application
Error and Windows Error Reporting events. It does not launch ProcDump, create
dumps, or terminate processes. Query access failures are reported as degraded.

## FDR artifacts

The upstream FDR README at
[commit ba28508](https://github.com/flybywiresim/fdr-analysis/blob/ba28508a221c05f535ef05a92e5e7f5658d00d0d/README.md)
documents A32NX `.fdr` files in its package `work` folder and lists older
MSFS Store/Steam paths. The current A380X package folder,
`flybywire-aircraft-a380-842`, is identified in the
[aircraft source](https://github.com/flybywiresim/aircraft/tree/9cc12dd9035b112a2acc45e98ef76643b1ce1079/fbw-a380x).
The collector copies only `.fdr` files that have not changed for 30 seconds,
and verifies size after reading. It copies at most 16 MiB per poll. Copies live in `data_directory/artifacts/fdr`
and observations store POSIX-relative paths. The artifact cache uses no more
than 75% of the configured disk budget, with a 512 MiB per-file maximum. Active,
oversized, changing, or over-budget inputs are skipped. The cache currently
does not coordinate an artifact lease with an in-progress archive read; archive
retention must therefore avoid pruning referenced paths until snapshot/archive
coordination is implemented. No user FDR input is copied outside the recorder
data directory.
