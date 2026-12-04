#!/usr/bin/env python3
"""Bind fixed canary artifacts to trusted job outputs and first-attempt readback.

GitHub lists artifacts by run, not by attempt or producer job. These checks
combine the run-scoped list with independently supplied trusted upload-action
outputs, actual first-attempt job identities and completed-job time windows.
They do not attest the uploader cryptographically or verify downloaded bytes.
The reviewed workflow must restrict uploads to the fixed producer jobs.
"""
from __future__ import annotations

from datetime import datetime, timezone

from bind_chatgpt_exec_canary_jobs import PHASES, read_job_binding, read_jobs, snapshot
from prepare_chatgpt_exec_canary import verify_run
from validate_chatgpt_exec_github_claim import (
    DIGEST, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, get, full_hash,
    positive_id, record, same_id,
)
from validate_chatgpt_report_transition import parse_timestamp, require

SCHEMA = "dcoir.chatgpt_exec_canary_artifacts.v1"
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
ARTIFACT_PRODUCERS = {
    "chatgpt-canary-progress-seed": "claim",
    "chatgpt-canary-claim-handoff": "claim",
    "chatgpt-canary-execution-result": "execute",
    "chatgpt-canary-publication-bundle": "prepare_publication",
}


def expected_uploads(phase: str, outputs: dict) -> dict:
    require(phase in ("execute", "prepare_publication", "finalize"),
            "Unexpected artifact consumer job")
    names = {name for name, producer in ARTIFACT_PRODUCERS.items()
             if PHASES.index(producer) < PHASES.index(phase)}
    require(isinstance(outputs, dict) and set(outputs) == names,
            "Expected exact trusted predecessor artifact outputs")
    seen = set()
    for value in outputs.values():
        require(isinstance(value, dict) and set(value) == {"id", "digest"}
                and positive_id(value["id"]) and value["id"] not in seen
                and full_hash(value["digest"], DIGEST),
                "Malformed or duplicate trusted artifact identity")
        seen.add(value["id"])
    return outputs


def check_chronology(binding: dict, now: datetime) -> None:
    jobs = binding["jobs"]
    for job in jobs.values():
        require(parse_timestamp(job["started_at"]) <= now
                and (job["completed_at"] is None
                     or parse_timestamp(job["completed_at"]) <= now),
                "Canary job window extends into the future")
    for earlier, later in zip(PHASES, PHASES[1:]):
        if later not in jobs:
            break
        require(parse_timestamp(jobs[earlier]["completed_at"])
                <= parse_timestamp(jobs[later]["started_at"]),
                "Canary predecessor and successor job windows overlap")


def read_artifacts(policy, request, outputs, binding, source_api, now):
    endpoint = (f"/repos/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}"
                "/artifacts?per_page=100")
    result = record(get(source_api, endpoint), "Missing run artifact listing")
    rows = result.get("artifacts")
    require(isinstance(rows, list) and len(rows) == len(outputs)
            and same_id(result.get("total_count"), len(rows)),
            "Incomplete or unexpected run artifact listing")
    artifacts, ids = {}, set()
    for value in rows:
        row = record(value, "Malformed run artifact metadata")
        name, identity = row.get("name"), row.get("id")
        require(isinstance(name, str) and name in outputs and name not in artifacts
                and same_id(identity, outputs[name]["id"]) and identity not in ids,
                "Unexpected or duplicate artifact identity")
        require(row.get("digest") == "sha256:" + outputs[name]["digest"],
                "Artifact digest disagrees with trusted upload output")
        size = row.get("size_in_bytes")
        require(type(size) is int and 0 < size <= MAX_ARCHIVE_BYTES
                and row.get("expired") is False,
                "Artifact is expired or has invalid archive size")
        run = record(row.get("workflow_run"), "Missing artifact run identity")
        require(same_id(run.get("id"), request["run_id"])
                and same_id(run.get("repository_id"), SOURCE_REPOSITORY_ID)
                and same_id(run.get("head_repository_id"), SOURCE_REPOSITORY_ID)
                and run.get("head_branch") == "main"
                and run.get("head_sha") == policy["source_sha"],
                "Artifact is not from the exact trusted source run")
        producer = ARTIFACT_PRODUCERS[name]
        job = binding["jobs"][producer]
        created = parse_timestamp(row.get("created_at"))
        updated = parse_timestamp(row.get("updated_at"))
        expires = parse_timestamp(row.get("expires_at"))
        require(parse_timestamp(job["started_at"]) <= created
                <= parse_timestamp(job["completed_at"])
                and created <= updated <= now < expires,
                "Artifact chronology is outside the completed producer window")
        artifacts[name] = {
            "id": identity, "name": name, "digest": row["digest"],
            "size_in_bytes": size, "expired": False,
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
            "workflow_run": {key: run[key] for key in
                             ("id", "repository_id", "head_repository_id", "head_branch", "head_sha")},
            "producer_job": producer, "producer_job_id": job["id"],
        }
        ids.add(identity)
    return artifacts


def read_artifact_binding(policy: dict, request: dict, context: dict,
                          expected: dict, source_api, *, now=None) -> dict:
    """Reject missing, substituted, expired, additional or unstable evidence."""
    policy, request, context, expected = map(snapshot, (policy, request, context, expected))
    require(isinstance(context, dict) and isinstance(context.get("job"), str),
            "Missing actual artifact consumer context")
    phase = context["job"]
    outputs = expected_uploads(phase, expected)
    require(now is None or isinstance(now, datetime) and now.tzinfo is not None
            and now.utcoffset() is not None, "Invalid artifact verification clock")
    current_time = (now if now is not None else datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    binding = read_job_binding(policy, request, context, phase, source_api,
                               include_completion=True)
    check_chronology(binding, current_time)
    first = read_artifacts(policy, request, outputs, binding, source_api, current_time)
    require(read_job_binding(policy, request, context, phase, source_api,
                             include_completion=True) == binding,
            "First-attempt job evidence changed during artifact readback")
    current_time = (now if now is not None else datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    require(read_artifacts(policy, request, outputs, binding, source_api, current_time) == first,
            "Artifact metadata changed during readback")
    require(read_jobs(policy, request, phase, source_api,
                      include_completion=True) == binding,
            "First-attempt job evidence changed after artifact readback")
    verify_run(policy, request, source_api)
    return {"schema": SCHEMA, "job_binding": binding, "artifacts": first}
