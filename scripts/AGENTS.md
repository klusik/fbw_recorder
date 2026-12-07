# Scripts guidance

Follow root `AGENTS.md`. Keep scripts deterministic, bounded, and callable from
the central `scripts/audit.py` registry. Emit compact JSON with PASS, FAIL, SKIP,
or BLOCKED states. Do not create a second test registry or policy baseline.
