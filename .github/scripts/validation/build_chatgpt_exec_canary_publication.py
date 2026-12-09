#!/usr/bin/env python3
"""Build and reproduce the prospective fixed-sentinel publication bundle.

Inputs are authenticated source readbacks, verified exact artifact member maps,
and the protected claim job's trusted seed receipt and handoff digest. This
pure builder does not create commits, mutate refs, prove remote ancestry,
request approval, execute the sentinel, or attest actual final publication.
The finalizer must independently re-read the initial report commits and both
approvals, then qualify and verify each proposed terminal publication.
"""
from __future__ import annotations

import hashlib

from bind_chatgpt_exec_canary_jobs import PHASES as JOB_PHASES, snapshot
from prepare_chatgpt_exec_canary import OPERATION
from validate_chatgpt_exec_canary_archive import MANIFEST_NAME, member_limits
from validate_chatgpt_exec_canary_contents import (
    BUNDLE, HANDOFF, RESULT, SEED, exact, object_bytes, validate_predecessor_contents,
)
from validate_chatgpt_exec_github_claim import DIGEST, canonical, full_hash, positive_id
from validate_chatgpt_report_candidate import TARGET_REF
from validate_chatgpt_report_transition import (
    FINAL, HISTORY, MARKER, REPORT, expected_identity, parse_timestamp, require,
)

SCHEMA = "dcoir.chatgpt_exec_canary_publication_manifest.v1"
SEED_SCHEMA = "dcoir.chatgpt_exec_canary_progress_seed.v1"


def file_rows(files: dict[str, bytes]) -> list[dict]:
    return [{"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for path, raw in sorted(files.items())]


def validate_seed_receipt(receipt: dict, verified: dict) -> None:
    """Bind the trusted protected-job receipt to the exact downloaded seed."""
    require(isinstance(receipt, dict)
            and set(receipt) == {"schema", "result", "operation", "job_binding",
                                "claim_handoff_sha256", "phase_receipts", "progress_seed"}
            and receipt["schema"] == SEED_SCHEMA and receipt["result"] == "published"
            and receipt["operation"] == OPERATION,
            "Malformed initial publication receipt")
    exact(receipt["job_binding"], verified["claim_handoff"]["job_binding"],
          "Initial publication receipt belongs to a different claim job")
    require(receipt["claim_handoff_sha256"] == verified["claim_handoff_sha256"],
            "Initial publication receipt belongs to a different claim handoff")
    phases = receipt["phase_receipts"]
    require(isinstance(phases, list) and len(phases) == 2,
            "Expected two initial publication receipts")
    for row, phase in zip(phases, ("request-resolved", "running-harness")):
        require(isinstance(row, dict)
                and set(row) == {"phase", "phase_result", "observed_sha", "candidate_sha", "remote_head_sha",
                                 "publication_status", "publication_disposition"}
                and row["phase"] == phase and row["phase_result"] == "running"
                and row["publication_status"] == "verified"
                and row["publication_disposition"] in ("published", "already_published")
                and full_hash(row["observed_sha"])
                and full_hash(row["candidate_sha"]) and full_hash(row["remote_head_sha"]),
                "Unexpected initial publication phase evidence")
    require(phases[1]["observed_sha"] == phases[0]["candidate_sha"],
            "Initial publication phases do not share the recorded base")
    first = {phases[0]["candidate_sha"], phases[0]["remote_head_sha"]}
    second = {phases[1]["candidate_sha"], phases[1]["remote_head_sha"]}
    require(not first & second, "Initial publication phases reuse the same commit identity")
    exact(receipt["progress_seed"], {"file_count": 3, "files": file_rows(verified["seed_files"])},
          "Initial publication receipt does not identify the exact seed bytes")


def prepare_job_binding(binding: dict) -> dict:
    # Freeze the original prepare_publication view. During finalize, the
    # producer has completed and the new active finalize job is also present.
    # Those facts are validated by the live job reader but cannot alter the
    # already approved manifest core.
    jobs = {name: dict(binding["jobs"][name]) for name in JOB_PHASES[:4]}
    jobs["prepare_publication"]["completed_at"] = None
    return {**binding, "phase": "prepare_publication", "jobs": jobs}


def terminal_report(seed: bytes, row: dict, history: list[dict]) -> bytes:
    """Render fixed terminal polling fields using the already verified seed."""
    lines = seed.decode("utf-8").splitlines()
    result_start = lines.index("## Result")
    routing_start = lines.index("## Report routing")
    current_start = lines.index("## Current status")
    next_start = lines.index("## Next ChatGPT action")
    updates = {
        "result": row["result"], "phase": row["phase"],
        "report_updated_utc": row["timestamp_utc"],
    }
    fields = []
    for line in lines[result_start+1:routing_start]:
        key, sep, _ = line[2:].partition(": ") if line.startswith("- ") else ("", "", "")
        fields.append(f"- {key}: {updates[key]}" if sep and key in updates else line)
    require(fields and fields[-1] == "", "Unexpected verified seed report layout")
    fields[-1:] = [f"- artifact_name: {row['artifact_name']}", f"- exit_code: {row['exit_code']}", ""]
    report = [
        *lines[:result_start+1], *fields, *lines[routing_start:current_start+1],
        "", row["message"], "", "## Phase history", "",
        *(f"- {item['timestamp_utc']} | phase={item['phase']} | result={item['result']} | {item['message']}"
          for item in history),
        "", *lines[next_start:],
    ]
    return ("\n".join(report) + "\n").encode("utf-8")


def terminal_snapshots(policy, request, verified, jobs) -> dict[str, bytes]:
    prefix = "chatgpt-exec/" + request["request_id"] + "/"
    seed = verified["seed_files"]
    original = seed[prefix + HISTORY]
    history = list(verified["history"])
    execution = verified["execution_result"]
    binding = {"request_id": request["request_id"], "github_run_id": str(request["run_id"]),
               "github_run_attempt": "1", "github_sha": policy["source_sha"],
               "github_ref": "refs/heads/main"}
    outcome = {"result": execution["result"], "exit_code": str(execution["exit_code"]),
               "artifact_name": RESULT}
    # These are reproducible source-job evidence timestamps, not the time of
    # a future final report commit or a claim that remote readback has occurred.
    stamps = (jobs["jobs"]["execute"]["completed_at"],
              jobs["jobs"]["prepare_publication"]["started_at"])
    last = parse_timestamp(history[-1]["timestamp_utc"])
    result = {}
    for number, phase, stamp in zip((3, 4), ("harness-finished", "final-readback-commit"), stamps):
        current = parse_timestamp(stamp)
        require(current >= last, "Terminal snapshot timestamp regresses")
        last = current
        message = (f"Fixed sentinel returned exit code {outcome['exit_code']}. "
                   + ("Final report publication requires a separate approval and readback."
                      if number == 3 else
                      "Final report publication requires independent remote readback."))
        row = {**expected_identity(binding), **outcome, "phase": phase,
               "timestamp_utc": stamp, "message": message, "extra": []}
        history.append(row)
        original += canonical(row) + b"\n"
        marker = {**expected_identity(binding), **outcome, "phase": phase,
                  "schema": "dcoir.chatgpt_staging.latest_progress_marker.v1",
                  "updated_utc": stamp}
        root = f"phase-{number}/" + prefix
        result.update({
            root + HISTORY: original,
            root + MARKER: canonical(marker) + b"\n",
            root + REPORT: terminal_report(seed[prefix + REPORT], row, history),
        })
        if number == 4:
            result[root + FINAL] = canonical({
                **binding, **outcome, "schema": "dcoir.chatgpt_staging.exec_final_readback_marker.v2",
            }) + b"\n"
    return result


def build_publication_bundle(*, policy: dict, request: dict, artifact_binding: dict,
                             approval: dict, expected_handoff_sha256: str,
                             report_environment_id: int,
                             contents: dict, seed_receipt: dict) -> dict[str, bytes]:
    """Produce canonical manifest and exact phase-3/4 files, without publishing."""
    policy, request, artifact_binding, approval, seed_receipt = map(snapshot, (
        policy, request, artifact_binding, approval, seed_receipt))
    verified = validate_predecessor_contents(
        policy=policy, request=request, artifact_binding=artifact_binding,
        approval=approval, expected_handoff_sha256=expected_handoff_sha256, contents=contents)
    require(positive_id(report_environment_id)
            and report_environment_id != policy["environment_id"],
            "Publication environment must be distinct from claim environment")
    validate_seed_receipt(seed_receipt, verified)
    jobs = prepare_job_binding(artifact_binding["job_binding"])
    files = terminal_snapshots(policy, request, verified, jobs)
    core = {
        "schema": SCHEMA, "operation": OPERATION, "target_ref": TARGET_REF,
        "policy": policy, "report_environment_id": report_environment_id,
        "request": request, "claim_handoff": verified["claim_handoff"],
        "claim_handoff_sha256": verified["claim_handoff_sha256"],
        "initial_publication": seed_receipt, "execution_result": verified["execution_result"],
        "job_binding": jobs,
        "artifacts": {name: artifact_binding["artifacts"][name] for name in (SEED, HANDOFF, RESULT)},
        "files": file_rows(files),
    }
    manifest = {**core, "publication_sha256": hashlib.sha256(canonical(core)).hexdigest()}
    files[MANIFEST_NAME] = canonical(manifest) + b"\n"
    limits = member_limits(BUNDLE, request["request_id"])
    require(set(files) == set(limits) and all(0 < len(raw) <= limits[path]
                                            for path, raw in files.items()),
            "Prospective publication bundle exceeds its exact member contract")
    return files


def verify_publication_bundle(*, bundle: dict, expected_publication_sha256: str,
                              policy: dict, request: dict, artifact_binding: dict,
                              approval: dict, expected_handoff_sha256: str,
                              report_environment_id: int,
                              contents: dict, seed_receipt: dict) -> dict:
    """Rebuild from independently bound predecessors; never trust self-hashes."""
    require(full_hash(expected_publication_sha256, DIGEST), "Invalid trusted publication digest")
    expected = build_publication_bundle(
        policy=policy, request=request, artifact_binding=artifact_binding,
        approval=approval, expected_handoff_sha256=expected_handoff_sha256,
        contents=contents, seed_receipt=seed_receipt,
        report_environment_id=report_environment_id)
    require(isinstance(bundle, dict) and set(bundle) == set(expected)
            and all(type(raw) is bytes and raw == expected[path]
                    for path, raw in bundle.items()),
            "Publication bundle differs from independently reconstructed exact bytes")
    manifest = object_bytes(expected[MANIFEST_NAME], compact=True)
    require(manifest["publication_sha256"] == expected_publication_sha256,
            "Publication digest differs from the trusted approval digest")
    return manifest
