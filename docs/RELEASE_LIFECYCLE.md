# Release lifecycle

The lifecycle keeps source selection, qualification, review, publication, and
retirement as separate transitions. The authenticated run artifacts are the
evidence for a transition; branch names and manually supplied success claims
are not evidence.

```mermaid
stateDiagram-v2
    [*] --> Feature
    Feature --> Basic: hosted exact-SHA checks
    Basic --> Selected: main dispatch and exact admission
    Selected --> Sealed: Windows FULL and evidence seal
    Sealed --> Develop: protected non-forced fast-forward
    Develop --> Frozen: Begin Release records source and predecessor
    Frozen --> Qualified: Windows package and install smoke
    Qualified --> Reviewed: release PR and human review
    Reviewed --> Promoted: standard merge, tag, same merge commit on develop
    Promoted --> Draft: create draft release only
    Draft --> Published: separate maintainer publication
    Draft --> Retired: independently approved, lease-checked retirement
```

## Transition invariants

| Transition | Required evidence | Authority and effect |
| --- | --- | --- |
| Feature → Basic | Hosted run for exact branch and SHA | Unprivileged push workflow; read-only. |
| Basic → Selected | Fresh successful BASIC artifact, direct parent and live ref checks | Owner-dispatched workflow on `main`; no ref write. |
| Selected → Sealed | Successful Windows FULL audit and digest-verified artifacts | Unprivileged FULL then trusted evidence-seal job. |
| Sealed → Develop | Exact reusable seal, fresh lease checks, required protected environment | Protected publisher writes `FBW Recorder FULL` and uses a non-forced fast-forward; no develop PR is required. |
| Develop → Frozen | Exact `develop` source, expected `main`, version, predecessor | Begin Release records origin and creates `release/v_<version>`. |
| Frozen → Qualified | Origin lease plus exact Windows build, installer tests, manifest and checksums | Release qualification seals assembly; no source substitution. |
| Qualified → Reviewed | Verified assembly from the successful qualification run | Separate protected proposal job opens a release review PR. |
| Reviewed → Promoted | Human approval of exact PR head, standard merged PR, matching qualification and begin runs | Protected promotion verifies the merge's parent/tree, posts the reused FULL status on that commit, creates its tag, and moves `develop` to it. |
| Promoted → Draft | Exact verified package and release tag | Creates a draft GitHub release; does not publish it. |
| Draft → Published | Maintainer's separate publication decision | Publish only after inspecting draft assets, notes, checksums and evidence. |
| Draft → Retired | Independent approval and current origin/ref lease | Retirement workflow only; never coupled to promotion. |

`main` requires `FBW Recorder Release` and a human-reviewed standard PR.
`develop` requires `FBW Recorder FULL` and permits the controlled non-forced
fast-forward without a PR rule that would block the publisher. Both refs must
be protected against force push and deletion with no bypass. Protected
environments gate sensitive effects. The environment approver and release
reviewer remain human authority; workflow validation does not replace review.

## Interrupted operations

An integration whose publication failed after sealing can retry with the exact
`qualified_run`; the publisher reauthenticates its jobs and artifacts. A moved
candidate, changed base, expired BASIC, or changed seal requires new
qualification. A release ref lease failure requires a new Begin Release record
and build; never silently rebuild from a moved branch. If PR, tag, or release
creation has an ambiguous result, inspect provider state and run evidence before
retrying. Do not create a replacement tag or publish a second draft by guess.

The first release may have no predecessor tag. Begin Release records that as
`null`; later releases must advance the latest stable `v_X.Y.Z` tag that is
already on protected `main`.
