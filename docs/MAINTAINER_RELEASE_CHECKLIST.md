# Maintainer release checklist

## Repository setup (once)

- [ ] Confirm the bootstrapped `main` and `develop` refs.
- [ ] Install the reviewed workflow/control-script changes on `main` through
      the approved CI-only PR.
- [ ] Enable non-bypass, no-force-push, no-delete protection on `main` and
      `develop`; require `FBW Recorder Release` and human-reviewed standard PR
      on `main`, plus `FBW Recorder FULL` on `develop`.
- [ ] Restrict `develop` updates to the authorized publisher's checked,
      non-forced fast-forward; do not require a develop PR for that update.
- [ ] Configure approval-required environments `protected-develop`,
      `release-maintainer`, and `release-retirement`, each restricted to `main`
      and the approved maintainer reviewers.
- [ ] Add a repository-only `FBW_PROTECTED_TOKEN` with only the required content,
      Actions, status, and PR permissions. Keep it out of candidate jobs.
- [ ] Verify normal feature workflows expose no write credentials.

## Integrate a candidate

- [ ] Confirm the candidate is one direct commit above the current `develop`
      head and has a fresh successful hosted BASIC run.
- [ ] Dispatch Integrate into develop from `main` with exact branch, candidate,
      base, and `basic_run`; initially select qualification-only.
- [ ] Read the compact report first; require every FULL row to PASS and inspect
      failure artifacts only when a row fails.
- [ ] Re-dispatch with the same inputs and exact `qualified_run` to publish.
- [ ] Verify the FULL status and `develop` head name the candidate SHA.

## Qualify and promote a release

- [ ] Verify `VERSION`, release notes, protected `main`/`develop`, and the
      latest stable tag. For the first release, verify predecessor is absent.
- [ ] Dispatch Begin Release from `main` with exact source and base; retain
      `begin_run` and verify `release/v_<version>` names the frozen source.
- [ ] Dispatch Release Qualification with that `begin_run`.
- [ ] Confirm the Windows manifest, installer and portable ZIP, complete source
      notices, converter source archive, native smoke evidence and checksum
      list. Confirm signing is stated as unsigned.
- [ ] Use the separate protected proposal job to create the release review PR.
- [ ] Human-review the exact PR head and qualification evidence. Merge through
      normal protected GitHub PR controls.
- [ ] Dispatch promotion with the exact `qualification_run`, `begin_run`, and
      `pr_number`; verify the version tag and `develop` point at the same
      reviewed merge commit and the GitHub release remains draft; confirm its
      tree is identical to the qualified source tree and the reused FULL status
      is present on the merge commit.
- [ ] Inspect draft notes, assets, license notices and hashes before the
      separate publication action.
- [ ] If retiring a temporary ref, use the independent retirement approval and
      verify its lease before accepting removal.

## Stop conditions

- [ ] Any changed ref, stale report, mismatched digest, missing required test,
      ambiguous PR state, absent approval, or incomplete package evidence stops
      the transition.
- [ ] Reuse only the exact verified integration seal after publication failure.
      Requalify if candidate identity or evidence has changed.
- [ ] Do not bypass protections, push tags manually, overwrite an existing
      version tag, or publish a release while its status is ambiguous.
