# FBW Recorder authoring contract

Read this file and `.agent-local/CONTRACTS.md` before changing application code.
The contract there owns shared APIs and project path boundaries.

## Python

- Target standard GIL CPython 3.14.10 and use four-space indentation and modern
  native types. Do not add a Python 3.12/3.13 compatibility fallback.
- Annotate every explicit parameter (including callbacks) and return value.
- Do not use `Any`, `from __future__ import annotations`, or local imports.
- Give each named function and method a typed Google-style docstring with a
  purpose sentence, every parameter, and every return outcome including `None`.
- Give each class a factual purpose docstring. Each owned Python file starts
  with the eight-field native comment header shown in `docs/AGENT_AUTHORING.md`.
- Keep imports at module scope. Put optional platform imports at module scope and
  keep platform behavior behind explicit boundaries.
- Catch exceptions only at real isolation boundaries, with explicit accounting.
- Explain numeric operational constants with Type, Units, Scope, Consumers,
  and Rationale. The policy scanner has no baseline or exception registry.
- Preserve upstream copyright and license notices in adapted vendor source.

## Boundaries and verification

Keep GUI, worker/engine, collector, persistence, and analysis ownership aligned
with `.agent-local/CONTRACTS.md`. Avoid upward imports across those layers.
Never add machine-specific paths, credentials, or personal recordings.

Run the central audit profile appropriate to the change. Hosted CI is the
qualification record; local checks are focused diagnostics. `basic` accepts
`--base SHA --report PATH`; `full` runs registered suites and requires Windows
packaging qualification. Readability findings are advisory.
