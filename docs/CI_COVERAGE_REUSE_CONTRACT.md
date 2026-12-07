# CI coverage and evidence reuse contract

## One central registry

`.github/workflows/` invokes `scripts/audit.py`; it does not define a second
list of Python suites. `basic` checks changed source contracts against its
observed merge base and parses changed packaging/workflow declarations. `full`
runs the mandatory `source-contracts`, `contracts`, `unit`, `integration`,
`replay`, `gui`, and `packaging` results. A missing required suite is BLOCKED,
not an implicit pass. Linux runs Qt GUI tests with offscreen rendering; FULL
qualification is Windows-native and separately includes the package workflow.
Readability remains advisory and is not a release gate.

The audit report binds `head`, `base`, and `profile` to compact rows whose
statuses are `PASS`, `FAIL`, `SKIP`, or `BLOCKED`. Protected selection checks the
report's exact candidate SHA and base and requires every result it consumes to
be PASS. A local report cannot stand in for the hosted run and artifact.

## Candidate admission and sealed FULL

Feature/fix push jobs are unprivileged and have read-only repository access.
They upload the exact BASIC report as `basic-source-<attempt>` for seven days.
The trusted `main` dispatch selector authenticates run identity, event, branch,
commit, attempt, artifact digest and report contents. It also checks that the
candidate is one direct commit above the unchanged `develop` base and that a
fresh successful BASIC run exists for that exact branch and SHA. Admission
rejects BASIC evidence older than three days. BASIC artifacts are retained for
seven days; FULL and integration seal artifacts are retained for fourteen days.

The Windows FULL job checks out the selected immutable candidate SHA, uses the
locked Python/dependency inputs, and uploads `full-audit-<attempt>` for fourteen
days. The seal job independently retrieves and verifies the artifact and
records its digest, exact run/attempt, workflow SHA, candidate, tree and base in
`integration-execution-<attempt>`. It does not trust a candidate-supplied claim
of success.

After sealing, a publication retry supplies that exact successful
`qualified_run`. Selection and current ref leases are checked again, then the
publisher verifies the same successful FULL and seal jobs and artifacts. It
does not rerun FULL or combine evidence from different runs. If the candidate,
base, branch head, artifact, workflow revision, or validity window changed,
qualify a new candidate instead of reusing the seal.

## Privilege boundary

Candidate tests and package builds never receive `FBW_PROTECTED_TOKEN`. The
token is used only by owner-dispatched jobs running from the reviewed `main`
workflow revision inside the relevant protected environment. Those jobs
revalidate the provider run, exact artifact bytes and current remote refs
before writing a status, opening a review PR, moving a protected ref, tagging,
or creating a draft release. Environments and ref protections require
independent human configuration and are never edited by the candidate.

The `windows-package.yml` workflow is reusable for a frozen release SHA. It
builds the converter from its pinned source checkout, creates the installer and
portable image, runs native smoke, checksums named assets, and uploads a
manifest-bound package. Qualification accepts only the exact expected assets
and digest set. The BUILD manifest currently labels signing as `unsigned`.

Release promotion checks that the standard `main` merge commit has exactly the
recorded base and release source as parents and the same tree as the qualified
source. It then posts the previously verified `FBW Recorder FULL` status on
that merge commit before the protected non-forced `develop` update. The status
reuse is bound to the tree check; it is not a claim that FULL ran on a different
tree.
