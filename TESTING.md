# Testing and audit profiles

Use standard GIL CPython 3.14.10 and install the locked groups with
`uv sync --locked --python 3.14.10 --group test --group build`. Invoke the
central registry inside that environment with
`uv run --locked --python 3.14.10 python scripts/audit.py PROFILE`. Available profiles
are `basic`, `full`, `source-contracts`, `contracts`, `unit`, `integration`,
`replay`, `gui`, `packaging`, and `readability`.

Use standard GIL CPython 3.14.10 on x64 and the pinned dependency lock. The
hosted FULL candidate job runs on Windows x64; Linux GUI tests use offscreen Qt
and do not substitute for native Windows qualification.

For CI, `python scripts/audit.py basic --base SHA --report PATH` checks source
contracts and writes compact JSON. `full --report PATH` runs registered suites;
Windows packaging qualification is mandatory for a complete full pass. On
non-Windows hosts that qualification is reported BLOCKED. Missing test roots are
reported SKIP, not represented as passing coverage.

Unit and replay tests are not proof of native Windows GUI, installer, or live
MSFS behavior. Record those evidence classes separately. Readability is
advisory. Hosted CI is the qualification record; avoid repeatedly running the
full suite locally.
