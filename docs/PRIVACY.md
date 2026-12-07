# Privacy and support archive policy

FBW Recorder stores diagnostic data locally. It does not send archives or
telemetry to a service. Archive export is an explicit user action.

## Default export

The exporter uses a consistent SQLite incident snapshot and streams the event
timeline into a temporary ZIP beside the destination. It finishes with an
atomic replace, preserving an earlier completed archive if construction fails.
Every member except the manifest and checksum list is covered by SHA-256
digests. Import validates member names, regular file types, declared and
expanded sizes, compression ratios, schema, and checksums before exposing
events. Import does not extract files to disk.

On admission, the recorder preserves structured diagnostic fields while
replacing known credential values and sensitive credential fields. Export then
applies a conservative field allowlist, removes common credential strings,
personal filesystem paths and IPv4 addresses, and retains only validated
relative FDR artifact references. Fields not recognized by the export
allowlist may be omitted, so archive content can be less detailed than the
original local recording. This is a risk reduction measure, not a promise that
the resulting archive is anonymous.

## Raw FDR

Raw FDR files are excluded unless the user explicitly enables the raw FDR
option for that export. Included source files are identified in the manifest
and marked unredacted. They may contain information that cannot be safely
removed without changing the source data. Review this content before sharing.
Only regular `.fdr` files inside the recorder data directory are eligible.

## Missing and dropped evidence

The manifest records source states, reported drops, event count, unavailable
sources and reasons where known. Missing sources are not represented as empty
successful data. The support report names the incident time and indicates
that evidence may be incomplete. Replay-based verification does not establish
coverage with a running MSFS installation.
