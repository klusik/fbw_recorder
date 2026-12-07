# Release operations

This document describes the guarded GitHub release path for FBW Recorder. The
workflow is owner-dispatched from protected `main`; feature and fix branches
never receive publication credentials. A completed workflow run, its uploaded
evidence, and live ref checks are the release record. Do not treat a local
build or an audit run on another commit as qualification.

## First-time repository setup

The initial `main` and `develop` branches have been bootstrapped. Branch
protection is not yet configured; do not use publication workflows until the
maintainer completes this setup. Install `.github/workflows/` and
`.github/scripts/` on `main` through the approved, reviewed CI-only pull
request. Confirm the workflow and control script revisions on `main` before
dispatching them.

Configure non-bypass protection for `main` and `develop` without an
administrator bypass. On `main`, require the `FBW Recorder Release` status and
a human-reviewed standard pull request; disallow force pushes and deletion. On
`develop`, require the `FBW Recorder FULL` status and restrict direct updates to
the protected publisher identity. Allow its checked non-forced fast-forward
without a PR rule that would block publication. Disallow force pushes and
deletion there too. Configure approval-required protected environments named
`protected-develop`, `release-maintainer`, and `release-retirement`. Put the
maintainer approval rules on those environments, limit their deployment
branch policy to `main`, and prevent self-review where the provider permits it.
Do not rely on an input flag as approval or use a protected environment for
candidate test jobs.

Create `FBW_PROTECTED_TOKEN` as a repository-scoped, narrowly granted token for
the protected publication jobs only. It needs the repository's contents write,
Actions read, commit status write, and pull request write operations used by
the workflows. Keep it out of candidate jobs, artifacts, build logs, and local
developer configuration. Workflow `GITHUB_TOKEN` permissions should remain
read-only except for the individual job permissions explicitly required by the
protected publisher. The workflow never changes branch protection or
environment settings itself.

If the proposal job will create a PR using `GITHUB_TOKEN`, a maintainer may need
to enable the repository setting that allows GitHub Actions to create pull
requests. Configure that setting deliberately for this repository; proposal
remains limited to the main-dispatched, approval-gated release workflow.

## Integrate a feature or fix

1. Push a single direct commit on a branch named `feature/<issue>-<slug>` or
   `fix/<issue>-<slug>`. The hosted Basic workflow runs on the exact pushed
   commit and retains its compact report for seven days.
2. From `main`, dispatch **Integrate into develop** with `source_branch`, the
   exact `candidate` SHA, the observed `base` SHA from `develop`, and that
   candidate's successful `basic_run` ID. Start with `qualify_only` enabled and
   leave `qualified_run` empty.
3. The trusted selector checks the branch head, direct parent, current refs,
   exact hosted Basic report and run attempt, and freshness. A Windows runner
   runs the central FULL audit against the candidate and the selected base. The
   seal job authenticates and stores the exact successful outputs.
4. Review the sealed result. When ready to publish, dispatch again from `main`
   with the same candidate, base, and Basic run; set `qualify_only` off and set
   `qualified_run` to the successful sealed integration run ID. The publisher
   repeats admission and seal checks, uses the `protected-develop` environment,
   writes the exact FULL status, and requests a non-forced fast-forward of
   `develop`.

If publication is interrupted after sealing, reuse that exact `qualified_run`.
Do not rerun FULL merely to retry a failed publication. If the branch, base,
Basic evidence, seal, or source SHA changed or expired, qualify a new candidate.
The publisher verifies the current refs again before moving `develop`.
Basic admission rejects evidence older than three days. BASIC artifacts are
retained for seven days; FULL and integration seal artifacts are retained for
fourteen days. Complete the next transition within those provider retention
windows.

## Prepare and qualify a release

1. Confirm `develop` is the intended release source, `main` is the reviewed
   release base, `VERSION` is the intended three-part version, the matching
   patch notes are complete, and prior stable tags are on `main`.
2. From protected `main`, dispatch **Begin Release** with `version`, `source`,
   and `main_base` set to the exact `VERSION`, `develop` SHA, and observed
   `main` SHA. It verifies both protected refs and
   creates `release/v_<version>` at the frozen `develop` commit. Its origin
   artifact records the source tree, `main`, branch, tag name, and stable-tag
   predecessor. For the first release, the predecessor is recorded as absent.
3. From `main`, dispatch **Release Qualification** with the successful
   `begin_run` ID. The selector validates the origin and live ref leases. The
   Windows reusable package workflow builds and install-tests the exact frozen
   source; qualification verifies its manifest, files, checksums, and smoke
   results, then seals the assembly. It does not substitute a newer source
   commit or rerun FULL.
4. Use the separate protected proposal job to open a release review pull
   request from `release/v_<version>` to `main`. Review the exact source SHA and
   attached qualification evidence as a human reviewer. The pull request is not
   a public release.

The Windows output is one standard CPython 3.14.10 x64 PyInstaller onedir
payload. The installer uses Inno Setup 7.1.1 x64 with a native x64 setup stub
and per-user installation. The same payload supplies the portable ZIP. Native
smoke records source, frozen and installed launches, same-build reinstall,
and uninstall. Feature qualification also upgrades the preceding built 0.1.0
candidate over a disposable profile with real settings, sessions and an
incident. Startup failures retain the native launch stage or exception.
The manifest records the unsigned state and tested compiler architecture.

The packaging workflow builds the FDR converter from the pinned FlyByWire
aircraft source commit `9cc12dd9035b112a2acc45e98ef76643b1ce1079`, using Rust
1.91.1, the locked Cargo inputs, and the required LLVM/Clang bindgen toolchain.
The converter binary and matching source archive are included in the package
evidence under GPL-3.0-only terms and upstream notices. The Windows build
uses the checked-in PHP Gallery SimConnect reference DLL and verifies its
digest from the source checkout. Both distributions contain that DLL, and
the native loading evidence records the exact package paths. Review
`THIRD_PARTY_NOTICES.md` and the package manifest before approval.
[Binary provenance](docs/REFERENCE_PROVENANCE.md)

## Promote, draft, publish, and retire

Promotion is a separate owner-dispatched workflow from `main`. Supply the exact
successful `qualification_run`, its `begin_run`, and the reviewed release
`pr_number`. The workflow verifies the provider-authenticated qualification,
the release lease, the PR identity and review, and that the standard GitHub PR
merge has completed at the expected source and retains the qualified source
tree. The publisher reuses the authenticated FULL result for that unchanged
tree and posts `FBW Recorder FULL` on the verified merge commit before the
protected fast-forward. It then creates the version tag on that merge commit,
moves `develop` to the same commit, and creates a **draft** GitHub release with
the verified Windows assets and checksums. Inspect the draft and evidence
before using GitHub's separate release-publish action.

Retirement is a separate owner-dispatched operation with `begin_run`, protected
by the `release-retirement` environment. It checks the release lease and reviewed
retirement target independently before removing an eligible temporary release
ref. Do not combine retirement with promotion, and do not retire a ref whose
origin or current value is ambiguous.

## Evidence and limits

Hosted BASIC, Windows FULL and package runs are required evidence. The
unprivileged candidate FULL verifies the exact pushed runtime change.
Protected integration still requires its owner-selected, sealed result.
Live simulator compatibility has its own evidence record for each simulator
version. Keep user flight recordings out of public release artifacts.
