# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: .github/scripts/control.py
# Module Type: Hosted lifecycle control
# Purpose: Verify GitHub-owned evidence and protect ref publication.
# Responsibilities: Authenticate exact candidates, verify artifacts and release leases.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Adapted from PHP Gallery CI/release controls. Original MIT notice in licenses/.

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast
from urllib.parse import quote
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / ".audit"
REPOSITORY = "klusik/fbw_recorder"
OWNER = "klusik"
BASIC_WORKFLOW = "candidate-preparation.yml"
INTEGRATION_WORKFLOW = "develop-integration.yml"
BEGIN_WORKFLOW = "begin-release.yml"
QUALIFICATION_WORKFLOW = "release-qualification.yml"
FULL_RESULTS = {
    "source-contracts", "contracts", "unit", "integration", "replay", "gui",
    "packaging",
}
SHA = re.compile(r"[a-f0-9]{40}")
BRANCH = re.compile(r"(feature|fix)/[0-9]+-[a-z0-9-]+")
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
SAFE_FILE = re.compile(r"[A-Za-z0-9][-A-Za-z0-9_.]*")

# Type: int. Units: seconds. Scope: one GitHub JSON or Git command.
# Consumers: lifecycle admission probes. Rationale: fail promptly on stalled
# provider calls while accommodating runner and service latency.
API_TIMEOUT = 45

# Type: int. Units: seconds. Scope: authenticated package artifact transfer.
# Consumers: archive download and upload. Rationale: accommodate Windows
# packages without indefinite publication or approval-window waits.
ASSET_TIMEOUT = 300

# Type: timedelta. Units: days. Scope: fresh candidate BASIC admission.
# Consumers: integration selection. Rationale: retain recent exact source
# evidence and require refresh before reusing a stale candidate.
MAX_BASIC_AGE = timedelta(days=3)

# Type: int. Units: bytes. Scope: compressed and expanded hosted artifact.
# Consumers: artifact admission. Rationale: limit publisher disk consumption
# while allowing installer, portable image and corresponding source.
MAX_ARTIFACT_BYTES = 2 * 1024**3

# Type: int. Units: files. Scope: one authenticated Actions artifact.
# Consumers: evidence extractor. Rationale: only admit expected result files.
MAX_ARTIFACT_FILES = 32


def require(condition: bool, message: str) -> None:
    """Stop the operation before moving a ref if the evidence fails validation.

    Args:
        condition (bool): Required invariant.
        message (str): Specific reason presented to the maintainer.

    Returns:
        None: The invariant holds.
    """
    if not condition:
        raise RuntimeError(message)


def command(arguments: list[str], timeout: int = API_TIMEOUT) -> str:
    """Read output from a checked Git or GitHub CLI process.

    Args:
        arguments (list[str]): Executable followed by its exact arguments.
        timeout (int): Child process deadline in seconds, default API_TIMEOUT.

    Returns:
        str: Stripped standard output.
    """
    result = subprocess.run(
        arguments, cwd=ROOT, timeout=timeout, check=True, text=True,
        stdout=subprocess.PIPE,
    )
    return result.stdout.strip()


def api(endpoint: str, *arguments: str) -> dict[str, object]:
    """Read one GitHub REST object for the exact target repository.

    Args:
        endpoint (str): API resource path relative to the repository.
        arguments (str): Constant options and typed request fields.

    Returns:
        dict[str, object]: GitHub response fields.
    """
    response = json.loads(command(["gh", "api", f"repos/{REPOSITORY}/{endpoint}", *arguments]))
    require(isinstance(response, dict), "GitHub returned an unexpected response.")
    return response


def sha(value: object) -> str:
    """Validate a full lowercase Git SHA before using it as a ref selector.

    Args:
        value (object): User input or immutable GitHub field.

    Returns:
        str: Exact validated commit or tree ID.
    """
    if isinstance(value, str) and SHA.fullmatch(value):
        return value
    raise RuntimeError("Supply the exact 40-character Git SHA.")


def run_number(value: object) -> str:
    """Validate a GitHub run or pull request identifier.

    Args:
        value (object): Raw string input or an integer provider identifier.

    Returns:
        str: Positive decimal identifier.
    """
    number = str(value)
    require(number.isascii() and number.isdigit() and int(number) > 0,
            "Supply a positive GitHub run or PR number.")
    return number


def remote_ref(ref: str) -> str:
    """Resolve the current server-side ref and return its verified SHA.

    Args:
        ref (str): Full head or tag name selected by a workflow.

    Returns:
        str: Exact live ref value.
    """
    result = command(["git", "ls-remote", "--refs", "--exit-code", "origin", ref])
    fields = result.split()
    require(len(fields) == 2 and fields[1] == ref, f"Remote ref changed: {ref}")
    return sha(fields[0])


def tree(commit: str) -> str:
    """Resolve the whole-tree identity for a validated source commit.

    Args:
        commit (str): Exact locally fetched commit SHA.

    Returns:
        str: Git tree SHA.
    """
    return sha(command(["git", "rev-parse", f"{sha(commit)}^{{tree}}"]))


def provider_run(
    run: str, workflow: str, event: str | tuple[str, ...], *, finished: bool = True
) -> dict[str, object]:
    """Authenticate Actions execution through the repository API.

    Args:
        run (str): GitHub run number.
        workflow (str): Required tracked workflow filename.
        event (str | tuple[str, ...]): Admitted trigger name or alternatives.
        finished (bool): Require completed success by default.

    Returns:
        dict[str, object]: Provider-authenticated run and attempt metadata.
    """
    info = api(f"actions/runs/{run_number(run)}")
    repository = cast(dict[str, object], info.get("head_repository") or {})
    path = str(info.get("path", "")).split("@", maxsplit=1)[0]
    allowed_events = (event,) if isinstance(event, str) else event
    require(
        repository.get("full_name") == REPOSITORY
        and path == f".github/workflows/{workflow}"
        and info.get("event") in allowed_events,
        "GitHub run does not belong to the requested workflow and repository.",
    )
    if info.get("event") == "workflow_dispatch":
        actor = cast(dict[str, object], info.get("actor") or {})
        require(actor.get("login") == OWNER, "The run requires the repository owner.")
    if finished:
        require(info.get("status") == "completed" and info.get("conclusion") == "success",
                "The upstream GitHub run has no completed success.")
    return info


def completed_job(run: str, attempt: object, title: str) -> None:
    """Require one unambiguous successful job result in the given attempt.

    Args:
        run (str): Actions run ID.
        attempt (object): Provider attempt number.
        title (str): Exact job name or reusable-workflow job suffix.

    Returns:
        None: GitHub reported success for one uniquely identified job.
    """
    record = api(f"actions/runs/{run}/attempts/{run_number(attempt)}/jobs?per_page=100")
    jobs = cast(list[dict[str, object]], record.get("jobs", []))
    matching = [
        job for job in jobs
        if str(job.get("name")).split(" / ")[-1] == title
    ]
    require(
        len(matching) == 1 and matching[0].get("status") == "completed"
        and matching[0].get("conclusion") == "success",
        f"Required successful Actions job missing: {title}",
    )


def digest(path: Path) -> str:
    """Read an artifact's SHA-256 without buffering its contents.

    Args:
        path (Path): Local file to hash.

    Returns:
        str: Lowercase SHA-256 digest.
    """
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifact(run: str, name: str, output: Path) -> str:
    """Fetch an immutable GitHub artifact and admit only regular root files.

    Args:
        run (str): Provider-authenticated Actions run.
        name (str): Exact expected artifact name for the run attempt.
        output (Path): Empty private scratch output directory.

    Returns:
        str: Provider artifact digest, verified against the archive bytes.
    """
    record = api(f"actions/runs/{run}/artifacts?name={quote(name)}&per_page=100")
    entries = cast(list[dict[str, object]], record.get("artifacts", []))
    require(len(entries) == 1 and entries[0].get("name") == name,
            f"Missing or ambiguous GitHub artifact: {name}")
    entry = entries[0]
    size = int(str(entry.get("size_in_bytes")))
    stored_digest = str(entry.get("digest"))
    require(
        not entry.get("expired") and 0 < size <= MAX_ARTIFACT_BYTES
        and re.fullmatch(r"sha256:[a-f0-9]{64}", stored_digest) is not None,
        f"Artifact is expired or has invalid size or digest: {name}",
    )
    output.mkdir()
    with tempfile.TemporaryDirectory() as work:
        archive_path = Path(work) / "artifact.zip"
        with archive_path.open("wb") as stream:
            subprocess.run(
                ["gh", "api", f"repos/{REPOSITORY}/actions/artifacts/{run_number(entry['id'])}/zip"],
                check=True, stdout=stream, timeout=ASSET_TIMEOUT,
            )
        require(stored_digest == f"sha256:{digest(archive_path)}",
                "Actions artifact download differs from GitHub's digest.")
        with ZipFile(archive_path) as archive:
            members = archive.infolist()
            require(
                0 < len(members) <= MAX_ARTIFACT_FILES
                and sum(info.file_size for info in members) <= MAX_ARTIFACT_BYTES,
                "Actions artifact exceeds its expected file or byte count.",
            )
            for info in members:
                require(
                    SAFE_FILE.fullmatch(info.filename) is not None and not info.is_dir()
                    and not stat.S_ISLNK(info.external_attr >> 16),
                    "Unexpected non-regular file in Actions artifact.",
                )
                with archive.open(info) as source, (output / info.filename).open("xb") as target:
                    shutil.copyfileobj(source, target)
    return stored_digest


def json_file(path: Path) -> dict[str, object]:
    """Open one required structured evidence record.

    Args:
        path (Path): Validated evidence file to decode.

    Returns:
        dict[str, object]: Evidence fields.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict), f"Invalid evidence document: {path.name}")
    return data


def write_report(name: str, data: dict[str, object]) -> None:
    """Persist a structured compact report for the workflow artifact step.

    Args:
        name (str): Controlled report filename.
        data (dict[str, object]): JSON-compatible integrity and result fields.

    Returns:
        None: Complete report is available for upload.
    """
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def check_audit(
    report: dict[str, object], profile: str, candidate: str, base: str
) -> None:
    """Require successful mandatory audit results for the selected SHA and base.

    Args:
        report (dict[str, object]): Decoded central audit artifact.
        profile (str): Expected BASIC or FULL profile.
        candidate (str): Exact audited source SHA.
        base (str): Observed immutable comparison base.

    Returns:
        None: The report contains the complete required successful results.
    """
    rows = cast(list[dict[str, object]], report.get("results", []))
    required = FULL_RESULTS if profile == "full" else {"source-contracts"}
    names = {row.get("name") for row in rows}
    require(
        report.get("profile") == profile and report.get("head") == candidate
        and report.get("base") == base and required.issubset(names)
        and len(names) == len(rows) and all(row.get("status") == "PASS" for row in rows),
        f"{profile} is incomplete or bound to a different candidate.",
    )


def admission() -> dict[str, object]:
    """Verify one direct candidate commit and its recent, exact hosted BASIC.

    Returns:
        dict[str, object]: Locked branch, SHA, base, tree and BASIC provenance.
    """
    source = os.environ["SOURCE_BRANCH"]
    candidate = sha(os.environ["CANDIDATE_SHA"])
    base = sha(os.environ["BASE_SHA"])
    require(BRANCH.fullmatch(source) is not None, "Select a feature or fix branch.")
    require(
        remote_ref(f"refs/heads/{source}") == candidate
        and remote_ref("refs/heads/develop") == base
        and command(["git", "show", "-s", "--format=%P", candidate]) == base,
        "The candidate must be exactly one commit above the unchanged develop base.",
    )
    main = remote_ref("refs/heads/main")
    merge_base = sha(command(["git", "merge-base", candidate, main]))
    basic_run = run_number(os.environ["BASIC_RUN"])
    basic = provider_run(basic_run, BASIC_WORKFLOW, ("push", "workflow_dispatch"))
    require(
        basic.get("head_sha") == candidate and basic.get("head_branch") == source,
        "BASIC run does not match the selected source branch and SHA.",
    )
    created = datetime.fromisoformat(str(basic.get("run_started_at")))
    require(
        timedelta(0) <= datetime.now(timezone.utc) - created <= MAX_BASIC_AGE,
        "A fresh hosted BASIC run of the same candidate is required.",
    )
    attempt = run_number(basic["run_attempt"])
    completed_job(basic_run, attempt, "basic")
    with tempfile.TemporaryDirectory() as folder:
        result = Path(folder) / "basic"
        proof = artifact(basic_run, f"basic-source-{attempt}", result)
        check_audit(json_file(result / "basic.json"), "basic", candidate, merge_base)
    return {
        "source": source, "candidate": candidate, "tree": tree(candidate),
        "base": base, "basic_run": basic_run, "basic_attempt": attempt,
        "basic_artifact": proof, "basic_base": merge_base,
    }


def trusted_dispatch() -> None:
    """Require a maintainer-selected trusted main workflow and target repo.

    Returns:
        None: The protected path came from its installed authority.
    """
    require(
        os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("GITHUB_ACTOR") == OWNER
        and os.environ.get("GITHUB_REF") == "refs/heads/main"
        and command(["git", "rev-parse", "HEAD"]) == sha(os.environ["WORKFLOW_SHA"]),
        "Protected publication requires the owner-dispatched main workflow.",
    )


def protect(branch: str) -> None:
    """Require the provider to report protection on a maintained branch.

    Args:
        branch (str): Permanent branch to check.

    Returns:
        None: GitHub has effective protection on the branch.
    """
    status = api(f"branches/{branch}")
    require(status.get("protected") is True, f"Configure protection on {branch}.")


def seal() -> None:
    """Retain independently verified FULL and BASIC evidence before publishing.

    Returns:
        None: The exact candidate execution seal has been written.
    """
    admitted = admission()
    run = run_number(os.environ["GITHUB_RUN_ID"])
    attempt = run_number(os.environ["GITHUB_RUN_ATTEMPT"])
    completed_job(run, attempt, "full")
    with tempfile.TemporaryDirectory() as folder:
        result = Path(folder) / "full"
        proof = artifact(run, f"full-audit-{attempt}", result)
        check_audit(json_file(result / "full.json"), "full",
                    str(admitted["candidate"]), str(admitted["base"]))
    write_report("integration.json", {
        "schema": 1, "admission": admitted, "run": run, "attempt": attempt,
        "workflow_sha": sha(os.environ["WORKFLOW_SHA"]), "full_artifact": proof,
    })


def publish() -> None:
    """Verify the seal again and ask GitHub for a non-forced develop update.

    Returns:
        None: The exact qualified commit is the live develop head.
    """
    trusted_dispatch()
    admitted = admission()
    current_run = run_number(os.environ["GITHUB_RUN_ID"])
    run = run_number(os.environ.get("QUALIFIED_RUN") or current_run)
    record = provider_run(
        run, INTEGRATION_WORKFLOW, "workflow_dispatch", finished=False
    )
    require(
        record.get("head_branch") == "main"
        and record.get("head_sha") == os.environ["WORKFLOW_SHA"],
        "Sealed FULL must come from the same trusted main workflow revision.",
    )
    require(
        run == current_run or (
            record.get("status") == "completed"
            and record.get("conclusion") in {"success", "failure"}
        ),
        "A reused seal requires a completed integration attempt.",
    )
    attempt = run_number(record["run_attempt"])
    completed_job(run, attempt, "full")
    completed_job(run, attempt, "seal")
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        sealed = base / "sealed"
        artifact(run, f"integration-execution-{attempt}", sealed)
        frozen = json_file(sealed / "integration.json")
        full_report = base / "full"
        full_proof = artifact(run, f"full-audit-{attempt}", full_report)
        require(
            frozen == {
                "schema": 1, "admission": admitted, "run": run, "attempt": attempt,
                "workflow_sha": os.environ["WORKFLOW_SHA"], "full_artifact": full_proof,
            },
            "The sealed candidate, workflow or evidence has changed.",
        )
        check_audit(json_file(full_report / "full.json"), "full",
                    str(admitted["candidate"]), str(admitted["base"]))
    protect("develop")
    candidate = sha(admitted["candidate"])
    status = api(
        f"statuses/{candidate}", "--method", "POST", "-f", "state=success",
        "-f", "context=FBW Recorder FULL",
        "-f", f"target_url=https://github.com/{REPOSITORY}/actions/runs/{run}",
    )
    require(status.get("state") == "success", "GitHub did not accept the FULL status.")
    require(
        remote_ref("refs/heads/develop") == admitted["base"]
        and remote_ref(f"refs/heads/{admitted['source']}") == candidate,
        "A reviewed branch moved before publication.",
    )
    updated = api(
        "git/refs/heads/develop", "--method", "PATCH", "-f", f"sha={candidate}",
        "-F", "force=false",
    )
    updated_object = cast(dict[str, object], updated.get("object") or {})
    require(updated_object.get("sha") == candidate
            and remote_ref("refs/heads/develop") == candidate,
            "Develop publication could not be verified.")
    write_report("integration-publication.json", {
        "candidate": candidate, "base": admitted["base"], "sealed_run": run,
        "status_id": status.get("id"), "publication_run": current_run,
    })


def begin_release() -> None:
    """Freeze the protected develop source, expected main and predecessor.

    Returns:
        None: A new release branch and authenticated origin record exist.
    """
    trusted_dispatch()
    protect("main")
    protect("develop")
    version = os.environ["RELEASE_VERSION"]
    source = sha(os.environ["CANDIDATE_SHA"])
    main = sha(os.environ["BASE_SHA"])
    require(VERSION.fullmatch(version) is not None, "Use three numeric version components.")
    require(
        remote_ref("refs/heads/develop") == source
        and remote_ref("refs/heads/main") == main
        and command(["git", "show", f"{source}:VERSION"]) == version,
        "The selected protected refs or source version have changed.",
    )
    known = command(["git", "tag", "--list", "v_*"]).splitlines()
    stable = command(["git", "tag", "--merged", main, "--list", "v_*"]).splitlines()
    require(set(known) == set(stable), "A release tag is outside protected main history.")
    versions = [
        tuple(map(int, tag[2:].split(".")))
        for tag in stable if VERSION.fullmatch(tag[2:])
    ]
    require(len(versions) == len(stable), "Main contains a malformed release tag.")
    predecessor = max(versions, default=None)
    require(predecessor is None or tuple(map(int, version.split("."))) > predecessor,
            "A release version must increase past the last stable tag.")
    branch = f"release/v_{version}"
    created = api("git/refs", "--method", "POST", "-f",
                  f"ref=refs/heads/{branch}", "-f", f"sha={source}")
    require(created.get("ref") == f"refs/heads/{branch}"
            and remote_ref(f"refs/heads/{branch}") == source,
            "Release branch creation was not verified.")
    write_report("release-origin.json", {
        "schema": 1, "version": version, "source": source, "tree": tree(source),
        "main": main, "branch": branch, "tag": f"v_{version}",
        "predecessor": None if predecessor is None else
        "v_" + ".".join(map(str, predecessor)),
        "run": run_number(os.environ["GITHUB_RUN_ID"]),
        "attempt": run_number(os.environ["GITHUB_RUN_ATTEMPT"]),
    })


def release_origin() -> dict[str, object]:
    """Load the authenticated release origin from a successful Begin Release run.

    Returns:
        dict[str, object]: Frozen version, source, main and predecessor record.
    """
    run = run_number(os.environ["BEGIN_RUN"])
    info = provider_run(run, BEGIN_WORKFLOW, "workflow_dispatch")
    require(info.get("head_branch") == "main", "Begin Release must run from main.")
    attempt = run_number(info["run_attempt"])
    completed_job(run, attempt, "begin")
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "begin"
        artifact(run, f"release-origin-{attempt}", output)
        origin = json_file(output / "release-origin.json")
    version = str(origin.get("version"))
    require(
        origin.get("schema") == 1 and origin.get("run") == run
        and origin.get("attempt") == attempt and VERSION.fullmatch(version) is not None
        and origin.get("branch") == f"release/v_{version}"
        and origin.get("tag") == f"v_{version}"
        and origin.get("tree") == tree(sha(origin.get("source"))),
        "Release origin is inconsistent.",
    )
    sha(origin.get("main"))
    return origin


def release_leases(origin: dict[str, object]) -> None:
    """Ensure the release source, reviewed base and develop still match.

    Args:
        origin (dict[str, object]): Authenticated Begin Release record.

    Returns:
        None: All release refs still name their frozen commits.
    """
    require(
        remote_ref(f"refs/heads/{origin['branch']}") == origin["source"]
        and remote_ref("refs/heads/develop") == origin["source"]
        and remote_ref("refs/heads/main") == origin["main"],
        "A frozen release ref moved. Prepare a new release candidate.",
    )


def select_release() -> None:
    """Publish immutable source selection to the unprivileged build job.

    Returns:
        None: The dependent build is bound to the exact source SHA.
    """
    origin = release_origin()
    release_leases(origin)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print(f"source={origin['source']}", file=stream)


def checked_package(
    run: str, attempt: str, origin: dict[str, object], output: Path
) -> str:
    """Verify the installer, portable payload and native smoke claims.

    Args:
        run (str): Trusted qualification run ID.
        attempt (str): Exact run attempt.
        origin (dict[str, object]): Authenticated release identities.
        output (Path): Private directory for checked release assets.

    Returns:
        str: Verified GitHub package artifact digest.
    """
    completed_job(run, attempt, "Windows x64 onedir and install smoke")
    proof = artifact(run, f"windows-package-{attempt}", output)
    manifest = json_file(output / "BUILD.json")
    version = str(origin["version"])
    python_version = command([
        "git", "show", f"{sha(origin['source'])}:.python-version",
    ])
    runtime = cast(dict[str, object], manifest.get("runtime", {}))
    packaging = cast(dict[str, object], manifest.get("packaging", {}))
    compiler = cast(dict[str, object], packaging.get("inno_setup", {}))
    pyinstaller = cast(dict[str, object], packaging.get("pyinstaller", {}))
    assets = cast(dict[str, str], manifest.get("assets", {}))
    checks = cast(dict[str, object], manifest.get("native_smoke", {}))
    expected = {
        f"FBWRecorder-{version}-Setup.exe", f"FBWRecorder-{version}-portable.zip",
        "PATCH_NOTES.md", "THIRD_PARTY_NOTICES.md", "fbw-fdr-converter-source.zip",
    }
    require(
        manifest.get("schema") == 2 and manifest.get("version") == version
        and manifest.get("source") == origin["source"] and manifest.get("tree") == origin["tree"]
        and runtime.get("implementation") == "CPython"
        and runtime.get("version") == python_version
        and re.fullmatch(r"3\.14\.[0-9]+", python_version) is not None
        and runtime.get("architecture") == "x64"
        and runtime.get("free_threaded") is False
        and runtime.get("embedded_dll") == "python314.dll"
        and pyinstaller.get("mode") == "onedir"
        and str(compiler.get("compiler_version", "")).startswith("7.")
        and compiler.get("compiler_architecture") == "x64"
        and compiler.get("installer_stub_architecture") == "x64"
        and bool(manifest.get("converter")) and checks.get("uninstall_retained_data") is True
        and all(
            isinstance(checks.get(name), dict)
            and cast(dict[str, object], checks[name]).get("status") == "PASS"
            and cast(dict[str, object], checks[name]).get("worker_endpoint_removed") is True
            for name in ("source", "frozen", "installed", "in_place_reinstall")
        )
        and set(assets) == expected
        and {path.name for path in output.iterdir()} == expected | {"BUILD.json", "SHA256SUMS.txt"}
        and all(digest(output / name) == hash_value for name, hash_value in assets.items()),
        "Windows package metadata, evidence or required assets are inconsistent.",
    )
    hashes = assets | {"BUILD.json": digest(output / "BUILD.json")}
    expected_lines = {f"{value}  {name}" for name, value in hashes.items()}
    actual_lines = (output / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    require(len(actual_lines) == len(hashes) and set(actual_lines) == expected_lines,
            "Windows release checksum index is inconsistent.")
    simconnect = cast(dict[str, object], manifest.get("simconnect", {}))
    source_path = "runtime/simconnect/SimConnect.dll"
    packaged_path = f"_internal/{source_path}"
    source_dll = subprocess.check_output(
        ["git", "cat-file", "blob", f"{sha(origin['source'])}:{source_path}"],
        cwd=ROOT, timeout=API_TIMEOUT,
    )
    dll_digest = hashlib.sha256(source_dll).hexdigest()
    probes = cast(dict[str, dict[str, object]], simconnect.get("probes", {}))
    require(
        simconnect.get("distribution") == "bundled"
        and simconnect.get("source_path") == source_path
        and simconnect.get("sha256") == dll_digest,
        "The SimConnect package manifest must match the checked-in DLL.",
    )
    for stage in ("source", "frozen", "installed", "portable"):
        probe = probes.get(stage, {})
        expected_path = source_path if stage == "source" else packaged_path
        require(
            probe.get("loaded") is True
            and probe.get("sha256") == dll_digest
            and probe.get("architecture") == "x64"
            and probe.get("path") == expected_path,
            f"The checked-in SimConnect DLL must load from the {stage} runtime layout.",
        )
    with ZipFile(output / f"FBWRecorder-{version}-portable.zip") as portable:
        member = f"FBWRecorder/{packaged_path}"
        require(
            portable.namelist().count(member) == 1,
            "Portable SimConnect DLL is missing or duplicated.",
        )
        require(
            portable.getinfo(member).file_size == len(source_dll)
            and portable.read(member) == source_dll,
            "Portable SimConnect DLL differs from the source commit.",
        )
    return proof


def qualify_release() -> None:
    """Seal the prepared release assembly without rerunning source FULL.

    Returns:
        None: Exact release origin and package evidence are recorded.
    """
    origin = release_origin()
    release_leases(origin)
    run = run_number(os.environ["GITHUB_RUN_ID"])
    attempt = run_number(os.environ["GITHUB_RUN_ATTEMPT"])
    with tempfile.TemporaryDirectory() as directory:
        proof = checked_package(run, attempt, origin, Path(directory) / "assets")
    write_report("release-assembly.json", {
        "schema": 1, "origin": origin, "run": run, "attempt": attempt,
        "package": proof,
    })


def propose_release() -> None:
    """Open the version-specific release PR after the Windows build passed.

    Returns:
        None: The GitHub PR URL is emitted for review.
    """
    trusted_dispatch()
    origin = release_origin()
    release_leases(origin)
    run = run_number(os.environ["GITHUB_RUN_ID"])
    attempt = run_number(os.environ["GITHUB_RUN_ATTEMPT"])
    completed_job(run, attempt, "qualify")
    completed_job(run, attempt, "Windows x64 onedir and install smoke")
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "seal"
        artifact(run, f"release-assembly-{attempt}", output)
        record = json_file(output / "release-assembly.json")
        require(record.get("origin") == origin and record.get("run") == run,
                "Release PR must match the verified assembly.")
        candidate = sha(origin["source"])
        api(
            f"statuses/{candidate}", "--method", "POST", "-f", "state=success",
            "-f", "context=FBW Recorder Release",
            "-f", f"target_url=https://github.com/{REPOSITORY}/actions/runs/{run}",
            "-f", "description=Exact Windows package assembly verified",
        )
        body = Path(directory) / "review.md"
        body.write_text(
            f"Review Windows release {origin['version']} from source {origin['source']}.\n\n"
            f"Build and verification: https://github.com/{REPOSITORY}/actions/runs/{run}\n",
            encoding="utf-8",
        )
        print(command([
            "gh", "pr", "create", "--repo", REPOSITORY, "--head", str(origin["branch"]),
            "--base", "main", "--title", f"Release {origin['version']}",
            "--body-file", str(body),
        ]))


def approval(pr: dict[str, object], number: str, candidate: str) -> None:
    """Require a current human PR approval of the reviewed source head.

    Args:
        pr (dict[str, object]): Provider pull request metadata.
        number (str): Verified pull request ID for review lookup.
        candidate (str): Exact source commit under review.

    Returns:
        None: At least one eligible reviewer approved this commit.
    """
    pages = json.loads(command([
        "gh", "api", f"repos/{REPOSITORY}/pulls/{number}/reviews?per_page=100",
        "--paginate", "--slurp",
    ]))
    latest: dict[str, dict[str, object]] = {}
    author = cast(dict[str, object], pr.get("user") or {}).get("login")
    for page in pages:
        for review in page:
            user = review.get("user") or {}
            login = user.get("login")
            if (
                login and login != author and user.get("type") == "User"
                and review.get("author_association") in {"OWNER", "MEMBER", "COLLABORATOR"}
                and review.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
            ):
                latest[login] = review
    states = list(latest.values())
    require(
        any(row.get("state") == "APPROVED" and row.get("commit_id") == candidate
            for row in states)
        and not any(row.get("state") == "CHANGES_REQUESTED" for row in states),
        "Require a current collaborator's approval of the exact release commit.",
    )


def promoted_commit(origin: dict[str, object], pr_number: str) -> str:
    """Merge a reviewed release by standard merge and verify its two parents.

    Args:
        origin (dict[str, object]): Frozen release source and base.
        pr_number (str): Exact GitHub PR selected by the maintainer.

    Returns:
        str: Real, verified main merge commit.
    """
    pr = api(f"pulls/{pr_number}")
    head = cast(dict[str, object], pr.get("head") or {})
    head_repo = cast(dict[str, object], head.get("repo") or {})
    base = cast(dict[str, object], pr.get("base") or {})
    require(
        head_repo.get("full_name") == REPOSITORY and head.get("ref") == origin["branch"]
        and head.get("sha") == origin["source"] and base.get("ref") == "main",
        "This pull request does not match the reviewed release branch and source.",
    )
    source = sha(origin["source"])
    protect("main")
    protect("develop")
    if pr.get("merged") is not True:
        approval(pr, pr_number, source)
        release_leases(origin)
        result = api(
            f"pulls/{pr_number}/merge", "--method", "PUT",
            "-f", "merge_method=merge", "-f", f"sha={source}",
        )
        require(result.get("merged") is True, "GitHub refused the reviewed standard merge.")
        merge = sha(result.get("sha"))
    else:
        merge = sha(pr.get("merge_commit_sha"))
    command(["git", "fetch", "--no-tags", "origin", "refs/heads/main"])
    parents = command(["git", "show", "-s", "--format=%P", merge]).split()
    require(
        parents == [origin["main"], source] and tree(merge) == origin["tree"]
        and remote_ref("refs/heads/main") == merge,
        "Main merge differs from the frozen reviewed release. No tag was created.",
    )
    return merge


def sealed_release(output: Path) -> tuple[dict[str, object], str]:
    """Authenticate matching release-origin and qualified Windows build evidence.

    Args:
        output (Path): Empty private destination for verified package files.

    Returns:
        tuple[dict[str, object], str]: Release origin and actual qualification run.
    """
    origin = release_origin()
    run = run_number(os.environ["QUALIFICATION_RUN"])
    record = provider_run(run, QUALIFICATION_WORKFLOW, "workflow_dispatch", finished=False)
    require(
        record.get("head_branch") == "main" and record.get("status") == "completed"
        and record.get("conclusion") in {"success", "failure"},
        "Release assembly must be completed from the trusted main workflow.",
    )
    attempt = run_number(record["run_attempt"])
    completed_job(run, attempt, "qualify")
    completed_job(run, attempt, "select")
    proof = checked_package(run, attempt, origin, output)
    with tempfile.TemporaryDirectory() as folder:
        result = Path(folder) / "assembly"
        artifact(run, f"release-assembly-{attempt}", result)
        require(
            json_file(result / "release-assembly.json") == {
                "schema": 1, "origin": origin, "run": run, "attempt": attempt,
                "package": proof,
            },
            "Release seal is inconsistent with approved source or retrieved Windows bytes.",
        )
    return origin, run


def tag_and_sync(origin: dict[str, object], commit: str) -> None:
    """Create the immutable version tag and fast-forward unchanged develop.

    Args:
        origin (dict[str, object]): Reviewed and verified release identity.
        commit (str): Exact standard merge currently on main.

    Returns:
        None: Tag, main and develop all point to the release merge.
    """
    tag = str(origin["tag"])
    require(remote_ref("refs/heads/main") == commit, "Main moved after review.")
    develop = remote_ref("refs/heads/develop")
    require(develop in {origin["source"], commit}, "Develop moved after approval.")
    existing = command(["git", "ls-remote", "--refs", "origin", f"refs/tags/{tag}"])
    if existing:
        require(remote_ref(f"refs/tags/{tag}") == commit, "The release tag already exists.")
    else:
        tagged = api(
            "git/refs", "--method", "POST", "-f", f"ref=refs/tags/{tag}",
            "-f", f"sha={commit}",
        )
        require(tagged.get("ref") == f"refs/tags/{tag}", "Version tag creation failed.")
    if develop != commit:
        require(remote_ref("refs/heads/develop") == develop, "Develop moved before sync.")
        api(
            f"statuses/{commit}", "--method", "POST", "-f", "state=success",
            "-f", "context=FBW Recorder FULL",
            "-f", "description=Reviewed release merge matches the qualified develop tree",
        )
        api(
            "git/refs/heads/develop", "--method", "PATCH", "-f", f"sha={commit}",
            "-F", "force=false",
        )
    require(
        remote_ref("refs/heads/develop") == commit
        and remote_ref("refs/heads/main") == commit
        and remote_ref(f"refs/tags/{tag}") == commit,
        "The tag and synchronized protected branches could not be verified.",
    )


def _release_by_tag(tag: str) -> dict[str, object] | None:
    """Find one GitHub release, including a private draft.

    Args:
        tag (str): Exact canonical tag selected from the verified release origin.

    Returns:
        dict[str, object] | None: Matching REST release record or None.
    """
    pages = json.loads(command([
        "gh", "api", f"repos/{REPOSITORY}/releases?per_page=100", "--paginate", "--slurp"
    ]))
    matches = [
        release for page in pages for release in page if release.get("tag_name") == tag
    ]
    require(len(matches) <= 1, "More than one GitHub release uses the canonical tag.")
    return matches[0] if matches else None


def draft_release(origin: dict[str, object], assets: Path) -> None:
    """Create or safely recover a draft bound to the immutable release tag.

    Args:
        origin (dict[str, object]): Approved release version and tag.
        assets (Path): Verified release attachments.

    Returns:
        None: The canonical set of attachments is present on a draft.
    """
    tag = str(origin["tag"])
    release = _release_by_tag(tag)
    if release is None:
        print(command([
            "gh", "release", "create", tag, "--repo", REPOSITORY, "--draft", "--verify-tag",
            "--title", f"FBW Recorder {origin['version']}",
            "--notes-file", str(assets / "PATCH_NOTES.md"),
        ]))
        release = _release_by_tag(tag)
    require(release is not None, "The created draft could not be read back.")
    published = cast(dict[str, object], release)
    require(published.get("draft") is True, "The selected tag is already public.")
    ident = run_number(published.get("id"))
    existing = json.loads(command([
        "gh", "api", f"repos/{REPOSITORY}/releases/{ident}/assets?per_page=100"
    ]))
    local = {path.name: path for path in assets.iterdir()}
    require(all(
        item.get("name") in local
        and item.get("digest") == f"sha256:{digest(local[item['name']])}"
        for item in existing
    ), "An existing draft asset differs from the qualified bytes.")
    present = {item["name"] for item in existing}
    missing = [str(path) for name, path in local.items() if name not in present]
    if missing:
        command(["gh", "release", "upload", tag, *missing, "--repo", REPOSITORY], ASSET_TIMEOUT)
    confirmed = json.loads(command([
        "gh", "api", f"repos/{REPOSITORY}/releases/{ident}/assets?per_page=100"
    ]))
    require(
        {item.get("name") for item in confirmed} == set(local)
        and all(item.get("digest") == f"sha256:{digest(local[item['name']])}"
                for item in confirmed),
        "Draft release attachment verification did not match the qualified build.",
    )
    print(published["html_url"])


def promote_release() -> None:
    """Complete an explicitly approved PR, immutable tag and private draft.

    Returns:
        None: The draft and aligned Git objects have been verified.
    """
    trusted_dispatch()
    number = run_number(os.environ["PR_NUMBER"])
    with tempfile.TemporaryDirectory() as folder:
        assets = Path(folder) / "assets"
        origin, run = sealed_release(assets)
        require(remote_ref(f"refs/heads/{origin['branch']}") == origin["source"],
                "The approved release branch moved.")
        commit = promoted_commit(origin, number)
        tag_and_sync(origin, commit)
        draft_release(origin, assets)
        write_report("release-promotion.json", {
            "origin": origin, "merge": commit, "pr": number, "qualification_run": run,
        })


def retire_release() -> None:
    """Retire only the unchanged release ref whose immutable draft exists.

    Returns:
        None: The authorized release branch is absent.
    """
    trusted_dispatch()
    origin = release_origin()
    branch = f"refs/heads/{origin['branch']}"
    expected = sha(origin["source"])
    merge = remote_ref(f"refs/tags/{origin['tag']}")
    require(
        remote_ref(branch) == expected
        and tree(merge) == origin["tree"]
        and command(["git", "show", "-s", "--format=%P", merge]).split()
        == [origin["main"], expected],
        "Retirement requires the exact release ref and verified tagged merge.",
    )
    release = _release_by_tag(str(origin["tag"]))
    require(release is not None, "Retirement requires a retained release.")
    retained = cast(dict[str, object], release)
    assets = cast(list[dict[str, object]], retained.get("assets", []))
    names = {item.get("name") for item in assets}
    require(
        {"BUILD.json", "SHA256SUMS.txt"}.issubset(names)
        and f"FBWRecorder-{origin['version']}-Setup.exe" in names,
        "Retirement requires a retained release with canonical evidence.",
    )
    command([
        "git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "push", f"--force-with-lease={branch}:{expected}", "origin", f":{branch}",
    ])
    require(not command(["git", "ls-remote", "origin", branch]),
            "Release retirement was not verified.")


def main() -> None:
    """Dispatch an authored workflow command for its explicit scope.

    Returns:
        None: The selected operation completed and emitted its evidence.
    """
    operations = {
        "select": admission,
        "seal": seal,
        "publish": publish,
        "begin": begin_release,
        "select-release": select_release,
        "qualify-release": qualify_release,
        "propose-release": propose_release,
        "promote": promote_release,
        "retire": retire_release,
    }
    selected = sys.argv[1] if len(sys.argv) == 2 else None
    require(selected in operations, "Unknown lifecycle workflow command.")
    operations[cast(str, selected)]()


if __name__ == "__main__":
    main()
