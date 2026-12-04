#!/usr/bin/env python3
"""Check exact predecessor content after independent artifact/approval readback.

No network calls, filesystem writes, credential reads or execution. The caller
must supply a fresh authenticated read_artifact_binding result, independently
verified claim approval, and protected claim-job handoff digest. Each member
map must be returned by the exact-ID archive verifier for that bound artifact.
The finalizer can reuse this check with its separately validated two approvals.
This helper neither establishes artifact provenance nor authorizes publication.
"""
from __future__ import annotations

import hashlib

from bind_chatgpt_exec_canary_jobs import (
    JOB_SCHEMA, PHASES as JOB_PHASES, expected_context, snapshot, validate_handoff,
)
from chatgpt_exec_canary_rest import strict_json
from execute_chatgpt_exec_canary_sentinel import SCHEMA as RESULT_SCHEMA, SENTINEL
from prepare_chatgpt_exec_canary import OPERATION
from validate_chatgpt_exec_canary_archive import member_limits
from validate_chatgpt_exec_canary_artifacts import SCHEMA as ARTIFACT_SCHEMA
from validate_chatgpt_exec_github_claim import (
    ContractError, DIGEST, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, canonical,
    full_hash, positive_id,
)
from validate_chatgpt_report_candidate import REPORT_ROOT
from validate_chatgpt_report_transition import (
    HISTORY, MARKER, REPORT, expected_identity, parse_timestamp, read_report_fields, require,
)

SEED, HANDOFF, RESULT = (
    "chatgpt-canary-progress-seed", "chatgpt-canary-claim-handoff",
    "chatgpt-canary-execution-result",
)
BUNDLE = "chatgpt-canary-publication-bundle"
MESSAGES = (
    "The fixed-sentinel request and protected claim are verified.",
    "The claim-bound harness is ready for its fixed harmless sentinel job.",
)


def object_bytes(raw: bytes, *, compact=False) -> dict:
    try:
        value = strict_json(raw)
        require(isinstance(value, dict), "Expected evidence object")
        if compact:
            require(raw == canonical(value) + b"\n", "Evidence object is not canonical")
        return value
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise ContractError("Malformed canary evidence object") from None


def exact(value, expected, message):
    # Python equality aliases bool/int and integral floats.
    require(canonical(value) == canonical(expected), message)


def predecessor_jobs(policy, request, binding):
    phase = binding.get("phase")
    require(phase in ("prepare_publication", "finalize"), "Unexpected content consumer")
    expected_context(policy, request, phase)
    active = JOB_PHASES.index(phase)
    jobs = binding.get("jobs")
    require(isinstance(jobs, dict) and set(jobs) == set(JOB_PHASES[:active+1]),
            "Missing exact predecessor job identities")
    normalized = {}
    seen = set()
    previous = None
    for name in JOB_PHASES[:active+1]:
        job = jobs[name]
        require(isinstance(job, dict)
                and set(job) == {"id", "runner_id", "started_at", "completed_at"}
                and positive_id(job["id"]) and positive_id(job["runner_id"])
                and job["id"] not in seen, "Malformed bound job identity")
        seen.add(job["id"])
        start = parse_timestamp(job["started_at"])
        require(previous is None or previous <= start, "Overlapping predecessor windows")
        if name == phase:
            require(job["completed_at"] is None, "Current consumer already completed")
        else:
            previous = parse_timestamp(job["completed_at"])
            require(previous >= start, "Invalid completed predecessor window")
        normalized[name] = {key: job[key] for key in ("id", "runner_id", "started_at")}
    exact(binding, {
        "schema": JOB_SCHEMA, "phase": phase, "source_repository_id": SOURCE_REPOSITORY_ID,
        "source_sha": policy["source_sha"], "run_id": request["run_id"], "run_attempt": 1,
        "jobs": jobs,
    }, "Unexpected bound job receipt")
    return {**binding, "phase": "execute",
            "jobs": {name: normalized[name] for name in JOB_PHASES[:3]}}


def verify_seed(policy, request, files, claim_job, seed_metadata):
    binding = {"request_id": request["request_id"], "github_run_id": str(request["run_id"]),
               "github_run_attempt": "1", "github_sha": policy["source_sha"],
               "github_ref": "refs/heads/main"}
    common = {**expected_identity(binding), "result": "running", "exit_code": "",
              "artifact_name": ""}
    prefix = "chatgpt-exec/" + request["request_id"] + "/"
    raw = files[prefix + HISTORY]
    require(raw.endswith(b"\n") and b"\r" not in raw, "Invalid seed history framing")
    lines = raw[:-1].split(b"\n")
    require(len(lines) == 2, "Seed must contain exactly two progress records")
    rows = [object_bytes(line) for line in lines]
    begin = parse_timestamp(claim_job["started_at"])
    end = parse_timestamp(claim_job["completed_at"])
    uploaded = parse_timestamp(seed_metadata.get("created_at"))
    previous = begin
    for index, row in enumerate(rows):
        stamp = parse_timestamp(row.get("timestamp_utc"))
        require(previous <= stamp <= end and stamp <= uploaded,
                "Seed timestamp outside completed claim/upload chronology")
        exact(row, {**common, "timestamp_utc": row["timestamp_utc"],
                    "phase": ("request-resolved", "running-harness")[index],
                    "message": MESSAGES[index], "extra": []},
              "Unexpected initial seed progress record")
        previous = stamp

    latest = rows[-1]
    expected = {**common, "phase": "running-harness"}
    marker = object_bytes(files[prefix + MARKER])
    exact(marker, {**expected, "schema": "dcoir.chatgpt_staging.latest_progress_marker.v1",
                   "updated_utc": latest["timestamp_utc"]},
          "Seed marker differs from exact latest progress record")
    report = files[prefix + REPORT]
    fields = read_report_fields(report)
    # Match the existing writer's fixed polling contract, with no arbitrary
    # extras, report path/URL substitutions or injected free-form instructions.
    report_prefix = REPORT_ROOT + request["request_id"] + "/"
    expected_fields = {
        "workflow": "chatgpt-exec",
        "report_scope": "progressive-in-session", "report_family": "live-heartbeat",
        "assistant_polling_target": "true", "identifier_type": "request_id",
        "poll_until_result": "success_or_failure", "do_not_use_repo_workflows_for_live_polling": "true",
        "result": "running", "phase": "running-harness", "request_id": request["request_id"],
        "request_path": request["request_path"], "github_run_id": binding["github_run_id"],
        "github_run_attempt": "1", "github_sha": binding["github_sha"],
        "github_ref": "refs/heads/main",
        "workflow_run_url": f"https://github.com/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}",
        "report_updated_utc": latest["timestamp_utc"],
        "progress_history_path": report_prefix + HISTORY,
        "latest_progress_marker_path": report_prefix + MARKER,
    }
    exact(fields, expected_fields, "Seed polling fields disagree with fixed report contract")
    expected_report = [
        "# ChatGPT workflow report", "", "## Result", "",
        *(f"- {key}: {value}" for key, value in expected_fields.items()),
        "", "## Report routing", "",
        "This is the live heartbeat report for an active ChatGPT-staged job. Poll this exact request_id path until result is success or failure. Do not use repo-workflows completed-run summaries for live progress polling.",
        "", "## Current status", "", MESSAGES[1], "", "## Phase history", "",
        *(f"- {row['timestamp_utc']} | phase={row['phase']} | result=running | {row['message']}"
          for row in rows),
        "", "## Next ChatGPT action", "",
        "Poll this same report path until result is success or failure. If result is running, use the phase history to decide whether to wait, inspect the run URL, or report a blocker.",
    ]
    require(report == ("\n".join(expected_report) + "\n").encode("utf-8"),
            "Unexpected seed report text")
    return rows


def validate_predecessor_contents(*, policy: dict, request: dict, artifact_binding: dict,
                                  approval: dict, expected_handoff_sha256: str,
                                  contents: dict) -> dict:
    """Return checked evidence without interpreting artifact text as instructions."""
    policy, request, artifact_binding, approval = map(snapshot, (
        policy, request, artifact_binding, approval))
    require(isinstance(artifact_binding, dict)
            and set(artifact_binding) == {"schema", "job_binding", "artifacts"}
            and artifact_binding["schema"] == ARTIFACT_SCHEMA
            and isinstance(artifact_binding["job_binding"], dict)
            and isinstance(artifact_binding["artifacts"], dict),
            "Malformed trusted artifact binding")
    jobs = artifact_binding["job_binding"]
    execute = predecessor_jobs(policy, request, jobs)
    artifacts = artifact_binding["artifacts"]
    require(set(artifacts) == ({SEED, HANDOFF, RESULT, BUNDLE}
                              if jobs["phase"] == "finalize" else {SEED, HANDOFF, RESULT}),
            "Unexpected bound predecessor artifact set")
    require(isinstance(contents, dict) and set(contents) == {SEED, HANDOFF, RESULT},
            "Expected exactly the three predecessor archive member maps")
    files = {}
    for name in (SEED, HANDOFF, RESULT):
        row = artifacts[name]
        producer = "execute" if name == RESULT else "claim"
        require(isinstance(row, dict) and row.get("name") == name
                and row.get("producer_job") == producer
                and type(row.get("producer_job_id")) is int
                and row["producer_job_id"] == jobs["jobs"][producer]["id"],
                "Unexpected bound artifact producer")
        limits = member_limits(name, request["request_id"])
        members = contents[name]
        require(isinstance(members, dict) and set(members) == set(limits),
                "Unexpected predecessor member paths")
        files[name] = dict(members)
        require(all(type(raw) is bytes and 0 < len(raw) <= limits[path]
                    for path, raw in files[name].items()), "Predecessor member outside byte bound")

    handoff = object_bytes(files[HANDOFF]["claim-handoff.json"], compact=True)
    digest = hashlib.sha256(canonical(handoff)).hexdigest()
    require(full_hash(expected_handoff_sha256, DIGEST) and digest == expected_handoff_sha256,
            "Handoff differs from independently trusted claim digest")
    validate_handoff(policy, request, handoff, execute, approval)
    result = object_bytes(files[RESULT]["execution_result.json"], compact=True)
    code = result.get("exit_code")
    require(type(code) is int and code in (0, 1), "Unexpected sentinel outcome")
    exact(result, {"schema": RESULT_SCHEMA, "operation": OPERATION, "sentinel": SENTINEL,
                   "request": request, "job_binding": execute, "claim_handoff_sha256": digest,
                   "result": "success" if code == 0 else "failure", "exit_code": code},
          "Execution result differs from the exact request, jobs, claim or outcome")
    history = verify_seed(policy, request, files[SEED], jobs["jobs"]["claim"], artifacts[SEED])
    return {"claim_handoff": handoff, "claim_handoff_sha256": digest,
            "execution_result": result, "history": history, "seed_files": files[SEED]}
