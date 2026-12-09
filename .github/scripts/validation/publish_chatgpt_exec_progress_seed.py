#!/usr/bin/env python3
"""Publish the claim-bound initial two-phase report and export its exact seed."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from bind_chatgpt_exec_canary_jobs import read_job_binding, validate_handoff
from canary_report_git_transport import CanaryReportGit
from chatgpt_exec_canary_rest import CanaryRest
from prepare_chatgpt_exec_canary import (
    DATA_REPOSITORY, OPERATION, WORKFLOW, prepare_canary, verify_destination,
)
from publish_chatgpt_report_network import binding_for, publish_network, require_canary_scope
from resolve_chatgpt_exec_canary_policy import require_destination_protection
from validate_chatgpt_exec_github_claim import (
    ContractError, canonical, check_claim_object, check_ref, get, read_approval,
)
from validate_chatgpt_report_candidate import REPORT_ROOT
from validate_chatgpt_report_transition import (
    MAX_BLOB, read_blob, require, require_unchanged_scope, scope_snapshot, validate_snapshot,
)

SCHEMA = "dcoir.chatgpt_exec_canary_progress_seed.v1"
PHASES = ("request-resolved", "running-harness")
SEED_NAMES = ("progress_history.jsonl", "latest_progress_marker.json", "workflow_report.md")
OS_ENV = {
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
}


def _copy(value):
    return json.loads(canonical(value))


def _validate_claim(policy, request, context, handoff, source_api, data_api, expected_jobs=None):
    prepared = prepare_canary(
        policy, request["request_id"], request["request_commit"], request["run_id"],
        request["run_attempt"], context["checkout_sha"], source_api, data_api,
    )
    require(prepared["request"] == request, "Frozen canary request changed")
    jobs = read_job_binding(policy, request, context, "claim", source_api)
    require(expected_jobs is None or canonical(jobs) == canonical(expected_jobs),
            "Claim job identity changed during progress publication")
    approval = read_approval(policy, request, source_api)
    validate_handoff(policy, request, handoff, jobs, approval)
    claim = handoff["claim"]
    prefix = "/repos/" + DATA_REPOSITORY
    check_claim_object(data_api, prefix, claim["claim_commit"], approval)
    ref = claim["claim_ref"]
    check_ref(get(data_api, prefix + "/git/ref/" + ref.removeprefix("refs/")),
              ref, claim["claim_commit"])
    verify_destination(policy, request, data_api)
    require(read_job_binding(policy, request, context, "claim", source_api) == jobs
            and read_approval(policy, request, source_api) == approval,
            "Claim authority changed during progress publication readback")
    require_destination_protection(policy["data_repository_id"], data_api,
                                   approval["protection_sha256"])
    return jobs


def _writer_environment(policy, request) -> dict:
    env = {key: value for key, value in os.environ.items() if key.upper() in OS_ENV}
    env.update({
        "GITHUB_REPOSITORY": policy["source_repository"],
        "GITHUB_SHA": policy["source_sha"],
        "GITHUB_RUN_ID": str(request["run_id"]),
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF": "refs/heads/main",
    })
    return env


def _write_phase(writer, scratch, policy, request, phase, message):
    args = [
        sys.executable, "-I", str(writer), "--workflow", "chatgpt-exec",
        "--request-id", request["request_id"], "--request-path", request["request_path"],
        "--report-root", ".github/chatgpt_staging/status_reports",
        "--phase", phase, "--result", "running",
        "--message", message,
    ]
    try:
        subprocess.run(args, cwd=scratch, env=_writer_environment(policy, request),
                       capture_output=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise ContractError("Cannot create canonical initial progress snapshot") from None


def _read_snapshot(report_dir, request_id):
    require(report_dir.is_dir() and not report_dir.is_symlink(),
            "Progress writer did not create its request directory")
    entries = list(report_dir.iterdir())
    require(len(entries) == len(SEED_NAMES) and {path.name for path in entries} == set(SEED_NAMES),
            "Initial progress snapshot must contain exactly three report files")
    files = {}
    prefix = REPORT_ROOT + request_id + "/"
    for name in SEED_NAMES:
        path = report_dir / name
        require(path.is_file() and not path.is_symlink(),
                "Progress seed contains a nonregular file")
        size = path.stat().st_size
        require(0 < size <= MAX_BLOB, "Progress seed file is empty or oversized")
        data = path.read_bytes()
        require(len(data) == size, "Incomplete progress seed file read")
        files[prefix + name] = data
    history = [json.loads(line) for line in files[prefix + "progress_history.jsonl"].splitlines()]
    require(len(history) in (1, 2)
            and [row.get("phase") for row in history] == list(PHASES[:len(history)])
            and all(row.get("result") == "running" and row.get("exit_code") == ""
                    for row in history),
            "Initial progress history is not the exact running two-phase prefix")
    return files


def _export_seed(seed_dir, request_id, files):
    require(not seed_dir.exists() and not seed_dir.is_symlink(),
            "Progress seed output path already exists")
    seed_dir.mkdir(parents=True, exist_ok=False)
    report_dir = seed_dir / "chatgpt-exec" / request_id
    report_dir.mkdir(parents=True, exist_ok=False)
    prefix = REPORT_ROOT + request_id + "/"
    for name in SEED_NAMES:
        with (report_dir / name).open("xb") as stream:
            stream.write(files[prefix + name])
    actual = sorted(path.relative_to(seed_dir).as_posix()
                    for path in seed_dir.rglob("*") if path.is_file())
    expected = sorted(f"chatgpt-exec/{request_id}/{name}" for name in SEED_NAMES)
    require(actual == expected and not any(path.is_symlink() for path in seed_dir.rglob("*")),
            "Exported progress seed contains unexpected files or links")
    return [{
        "path": name,
        "size": len((seed_dir / name).read_bytes()),
        "sha256": hashlib.sha256((seed_dir / name).read_bytes()).hexdigest(),
    } for name in expected]


def publish_progress_seed(*, policy: dict, request: dict, context: dict, handoff: dict,
                          source_api, data_api, transport, repo_root: Path,
                          seed_dir: Path, handoff_output: Path) -> dict:
    """Publish request-resolved and running-harness with live claim revalidation."""
    policy, request, context, handoff = map(_copy, (policy, request, context, handoff))
    repo_root, seed_dir, handoff_output = map(Path, (repo_root, seed_dir, handoff_output))
    writer = repo_root.resolve() / ".github/scripts/write_chatgpt_progress_report.py"
    require(writer.is_file() and not writer.is_symlink(),
            "Canonical progress report writer is unavailable")
    require(not seed_dir.exists() and not seed_dir.is_symlink()
            and not handoff_output.exists() and not handoff_output.is_symlink(),
            "Progress seed or handoff output already exists")
    seed_path, handoff_path = seed_dir.resolve(), handoff_output.resolve()
    require(seed_path != handoff_path and seed_path not in handoff_path.parents
            and handoff_path not in seed_path.parents,
            "Claim handoff must be separate from the three-file progress seed")
    require(seed_dir.parent.is_dir() and handoff_output.parent.is_dir()
            and not seed_dir.parent.is_symlink() and not handoff_output.parent.is_symlink(),
            "Seed and handoff require existing trusted output parents")

    expected_binding = binding_for(policy, request, transport)
    jobs = _validate_claim(policy, request, context, handoff, source_api, data_api)
    require(callable(getattr(transport, "create_commit_from_files", None)),
            "Report transport lacks the isolated snapshot commit builder")
    transport.check_validation_context()
    observed = transport.fetch_tip()
    require(not scope_snapshot(transport.repo, observed, request["request_id"]),
            "Request report scope already exists; reconcile without another seed")
    receipts = []
    with tempfile.TemporaryDirectory(prefix="chatgpt-exec-progress-") as temp:
        scratch = Path(temp)
        report_dir = (scratch / ".github/chatgpt_staging/status_reports/chatgpt-exec"
                      / request["request_id"])
        messages = (
            "The fixed-sentinel request and protected claim are verified.",
            "The claim-bound harness is ready for its fixed harmless sentinel job.",
        )
        for index, (phase, message) in enumerate(zip(PHASES, messages), start=1):
            _validate_claim(policy, request, context, handoff, source_api, data_api, jobs)
            _write_phase(writer, scratch, policy, request, phase, message)
            files = _read_snapshot(report_dir, request["request_id"])
            proposal = transport.create_commit_from_files(observed, request["request_id"], files)
            snapshot = scope_snapshot(transport.repo, proposal, request["request_id"])
            _, rows = validate_snapshot(transport.repo, snapshot, expected_binding)
            require(len(rows) == index, "Unexpected number of initial progress phases")

            def authorize(receipt):
                require(receipt.get("phase") == phase and receipt.get("phase_result") == "running"
                        and receipt.get("binding") == expected_binding
                        and receipt.get("observed_sha") == observed
                        and receipt.get("proposal_sha") == proposal,
                        "Publication proposal does not match the authorized initial phase")
                _validate_claim(policy, request, context, handoff, source_api, data_api, jobs)
                return True

            receipt = publish_network(transport, policy, request, observed, proposal, authorize)
            require(receipt.get("publication_status") == "verified"
                    and receipt.get("phase") == phase and receipt.get("phase_result") == "running",
                    "Initial report phase was not independently verified")
            receipts.append(receipt)
            # Preserve the exact qualified phase commit as the next base.
            observed = receipt["candidate_sha"]

        final_files = _read_snapshot(report_dir, request["request_id"])
        transport.check_validation_context()
        tip = transport.fetch_tip()
        require_unchanged_scope(transport.repo, observed, tip, request["request_id"])
        require_canary_scope(transport.repo, tip, expected_binding, PHASES[1])
        snapshot = scope_snapshot(transport.repo, tip, request["request_id"])
        _, rows = validate_snapshot(transport.repo, snapshot, expected_binding)
        require(len(rows) == 2, "Expected exactly two verified report phases")
        actual = {path: read_blob(transport.repo, snapshot, path.encode("ascii"))
                  for path in final_files}
        require(actual == final_files, "Remote report seed differs from proposed bytes")
        _validate_claim(policy, request, context, handoff, source_api, data_api, jobs)
        require(transport.tip() == tip, "Report ref changed before progress seed export")
        file_rows = _export_seed(seed_dir, request["request_id"], actual)

    with handoff_output.open("xb") as stream:
        stream.write(canonical(handoff) + b"\n")
    return {
        "schema": SCHEMA, "result": "published", "operation": OPERATION,
        "job_binding": jobs,
        "claim_handoff_sha256": hashlib.sha256(canonical(handoff)).hexdigest(),
        "phase_receipts": [{
            key: receipt[key] for key in (
                "phase", "phase_result", "observed_sha", "candidate_sha", "remote_head_sha",
                "publication_status", "publication_disposition",
            )
        } for receipt in receipts],
        "progress_seed": {"file_count": len(file_rows), "files": file_rows},
    }


def _read_json_object(path):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate key in canary input JSON")
            result[key] = value
        return result

    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"),
                           object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(
                               ContractError("Nonstandard JSON constant")))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ContractError("Cannot read canonical canary input JSON") from None
    require(isinstance(value, dict), "Canary input must be a JSON object")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo-root", "policy-file", "request-file", "context-file",
                 "handoff-file", "seed-dir", "handoff-output"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        source_token = os.environ.get("GITHUB_TOKEN", "")
        data_token = os.environ.get("CANARY_DATA_TOKEN", "")
        require(bool(source_token) and bool(data_token),
                "Missing source read token or scoped canary data token")
        policy = _read_json_object(args.policy_file)
        request = _read_json_object(args.request_file)
        context = _read_json_object(args.context_file)
        handoff = _read_json_object(args.handoff_file)
        source_api = CanaryRest("source", source_token)
        data_api = CanaryRest("claim", data_token)
        with CanaryReportGit(policy["data_repository_id"], data_token) as transport:
            result = publish_progress_seed(
                policy=policy, request=request, context=context, handoff=handoff,
                source_api=source_api, data_api=data_api, transport=transport,
                repo_root=Path(args.repo_root), seed_dir=Path(args.seed_dir),
                handoff_output=Path(args.handoff_output),
            )
    except (ContractError, KeyError, TypeError, ValueError) as exc:
        print(f"Progress seed publication rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())