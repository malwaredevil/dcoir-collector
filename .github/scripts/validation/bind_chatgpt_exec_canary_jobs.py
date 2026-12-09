#!/usr/bin/env python3
"""First-attempt job binding and fresh claim handoff for the #642 canary.

Only a reviewed, fixed five-job workflow may call these helpers with actual
runner context, authenticated source Actions readback and trusted job outputs.
The execution job needs no data-repository credential. The handoff is not a
bearer permit, and is not sufficient without exact trusted workflow wiring,
initial report publication and successful predecessor job readback.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from claim_chatgpt_exec_once import claim_once
from create_chatgpt_exec_canary_claim import create_claim_commit
from prepare_chatgpt_exec_canary import (
    DATA_REPOSITORY, OPERATION, WORKFLOW, prepare_canary, request_bytes,
    verify_destination, verify_run,
)
from validate_chatgpt_exec_github_claim import (
    SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, ContractError, api_call,
    canonical, check_claim_object, check_ref, claim_reference,
    full_hash, get, git_oid,
    positive_id, read_approval, record, same_id, validate_prepared,
)
from validate_chatgpt_report_transition import parse_timestamp, require

PHASES = ("prepare", "claim", "execute", "prepare_publication", "finalize")
RUNNER_LABEL = "ubuntu-24.04"
JOB_SCHEMA = "dcoir.chatgpt_exec_canary_job_binding.v1"
HANDOFF_SCHEMA = "dcoir.chatgpt_exec_canary_claim_handoff.v1"
EXECUTION_SCHEMA = "dcoir.chatgpt_exec_canary_execution_binding.v1"


def snapshot(value):
    try:
        return json.loads(canonical(value))
    except (TypeError, ValueError, RecursionError):
        raise ContractError("Malformed canary evidence") from None


def expected_context(policy: dict, request: dict, phase: str, workflow_sha=None) -> dict:
    validate_prepared(policy, request)
    require(isinstance(phase, str) and phase in PHASES,
            "Unexpected canary job phase")
    require(policy["workflow_path"] == WORKFLOW
            and policy["data_repository"] == DATA_REPOSITORY
            and request["script"] is None, "Unexpected canary policy or operation")
    raw = request_bytes(request["request_id"])
    require(request["request_blob"] == git_oid("blob", raw)
            and request["request_sha256"] == hashlib.sha256(raw).hexdigest(),
            "Request does not match the fixed synthetic canary")
    return {
        "repository": SOURCE_REPOSITORY, "repository_id": SOURCE_REPOSITORY_ID,
        "event_name": "workflow_dispatch", "ref": "refs/heads/main",
        "sha": policy["source_sha"], "checkout_sha": policy["source_sha"],
        "workflow_ref": SOURCE_REPOSITORY + "/" + WORKFLOW + "@refs/heads/main",
        "workflow_sha": policy["source_sha"] if workflow_sha is None else workflow_sha,
        "actor_id": policy["actor_id"],
        "run_id": request["run_id"], "run_attempt": 1, "job": phase,
    }


def require_context(policy: dict, request: dict, phase: str, context: dict, message: str) -> None:
    require(isinstance(context, dict) and full_hash(context.get("workflow_sha")),
            message)
    require(canonical(context) == canonical(
        expected_context(policy, request, phase, context["workflow_sha"])), message)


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


def _project_binding(binding, include_completion):
    if not include_completion:
        for job in binding["jobs"].values():
            del job["completed_at"]
    return binding


def read_jobs(policy: dict, request: dict, phase: str, source_api, *, include_completion=False) -> dict:
    """Read the exact attempt-specific list, never the latest-attempt alias."""
    path = (f"/repos/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}"
            "/attempts/1/jobs?per_page=100")
    result = record(get(source_api, path), "Missing canary job list")
    jobs = result.get("jobs")
    require(isinstance(jobs, list) and 1 <= len(jobs) <= len(PHASES)
            and same_id(result.get("total_count"), len(jobs)),
            "Incomplete or unexpected canary job list")
    active = PHASES.index(phase)
    seen_names, seen_ids = set(), set()
    identities = {}
    for value in jobs:
        job = record(value, "Malformed job record")
        name, identity = job.get("name"), job.get("id")
        require(isinstance(name, str) and name in PHASES and name not in seen_names
                and positive_id(identity) and identity not in seen_ids,
                "Unexpected or duplicate canary job identity")
        seen_names.add(name)
        seen_ids.add(identity)
        require(same_id(job.get("run_id"), request["run_id"])
                and same_id(job.get("run_attempt"), 1)
                and job.get("head_sha") == policy["source_sha"]
                and job.get("labels") == [RUNNER_LABEL]
                and "conclusion" in job and "completed_at" in job,
                "Job does not belong to the exact trusted attempt")
        index = PHASES.index(name)
        if index > active:
            require(job.get("status") in ("queued", "waiting", "pending", "requested")
                    and job["conclusion"] is None and job["completed_at"] is None
                    and (job.get("runner_id") is None
                         or type(job["runner_id"]) is int and job["runner_id"] == 0),
                    "A downstream canary job has already run or been assigned")
            continue
        require(positive_id(job.get("runner_id")), "Missing active hosted runner identity")
        started = parse_timestamp(job.get("started_at"))
        if index < active:
            require(job.get("status") == "completed" and job["conclusion"] == "success",
                    "Canary predecessor did not complete successfully")
            require(parse_timestamp(job["completed_at"]) >= started,
                    "Invalid predecessor job chronology")
        else:
            require(job.get("status") == "in_progress" and job["conclusion"] is None
                    and job["completed_at"] is None,
                    "Expected the current first-attempt job to be active")
        identities[name] = {"id": identity, "runner_id": job["runner_id"],
                            "started_at": job["started_at"]}
        identities[name]["completed_at"] = job["completed_at"]
    require(set(identities) == set(PHASES[:active + 1]),
            "Missing required canary job readback")
    binding = {
        "schema": JOB_SCHEMA, "phase": phase, "source_repository_id": SOURCE_REPOSITORY_ID,
        "source_sha": policy["source_sha"], "run_id": request["run_id"],
        "run_attempt": 1, "jobs": identities,
    }
    # Enforce completed predecessor chronology even before the claim job can
    # create any object or ref. Preserve the existing projected receipt shape.
    check_chronology(binding, datetime.now(timezone.utc).replace(tzinfo=None))
    return _project_binding(binding, include_completion)


def read_job_binding(policy: dict, request: dict, context: dict, phase: str, source_api, *, include_completion=False) -> dict:
    from resolve_chatgpt_exec_canary_policy import _require_matching_workflow_source

    policy, request, context = snapshot(policy), snapshot(request), snapshot(context)
    require_context(policy, request, phase, context,
                    "Actual runner context does not match the trusted canary job")
    verify_run(policy, request, source_api)
    _require_matching_workflow_source(context, source_api)
    # Compare complete observations, even when the caller's receipt omits
    # completion timestamps. Project only after the stable readback.
    first = read_jobs(policy, request, phase, source_api, include_completion=True)
    verify_run(policy, request, source_api)
    require(read_jobs(policy, request, phase, source_api, include_completion=True) == first,
            "Canary job identity changed during readback")
    verify_run(policy, request, source_api)
    return _project_binding(first, include_completion)


def claim_for_job(policy: dict, request: dict, context: dict, source_api, data_api) -> dict:
    """Only the live protected claim job may create and hand off a fresh claim."""
    policy, request, context = snapshot(policy), snapshot(request), snapshot(context)
    jobs = read_job_binding(policy, request, context, "claim", source_api)
    verify_destination(policy, request, data_api)
    ref = claim_reference(policy, request)
    endpoint = "/repos/" + DATA_REPOSITORY + "/git/ref/" + ref.removeprefix("refs/")
    status, _ = api_call(data_api, "GET", endpoint)
    require(status == 404, "Existing or uncertain claim; do not create or hand off")
    commit = create_claim_commit(policy, request, context["checkout_sha"], source_api, data_api)
    require(read_job_binding(policy, request, context, "claim", source_api) == jobs,
            "Claim job identity changed before claim creation")
    fresh = claim_once(policy, request, commit, source_api, data_api)
    # The create-only claim adapter checks the claim ref and canonical object,
    # but does not read the frozen request ref. Independently re-prepare the
    # exact request and strict repository identity before handing off.
    prepared = prepare_canary(policy, request["request_id"], request["request_commit"],
                              request["run_id"], request["run_attempt"],
                              context["checkout_sha"], source_api, data_api)
    require(canonical(prepared["request"]) == canonical(request),
            "Prepared request changed after claim; retain claim without execution")
    require(read_job_binding(policy, request, context, "claim", source_api) == jobs,
            "Claim job identity changed; retain claim without execution")
    require(canonical(read_approval(policy, request, source_api)) == canonical(fresh["record"]),
            "Claim approval changed; retain claim without execution")
    check_claim_object(data_api, "/repos/" + DATA_REPOSITORY, commit, fresh["record"])
    verify_destination(policy, request, data_api)
    check_ref(get(data_api, endpoint), ref, commit)
    return {"schema": HANDOFF_SCHEMA, "operation": OPERATION,
            "job_binding": jobs, "claim": fresh}


def validate_handoff(policy: dict, request: dict, handoff: dict,
                     jobs: dict, approval: dict) -> None:
    require(isinstance(handoff, dict)
            and set(handoff) == {"schema", "operation", "job_binding", "claim"}
            and handoff["schema"] == HANDOFF_SCHEMA and handoff["operation"] == OPERATION,
            "Malformed claim job handoff")
    expected = {**jobs, "phase": "claim",
                "jobs": {name: jobs["jobs"][name] for name in PHASES[:2]}}
    require(canonical(handoff["job_binding"]) == canonical(expected),
            "Claim handoff does not bind the actual successful predecessor jobs")
    fresh = record(handoff["claim"], "Missing fresh claim receipt")
    require(set(fresh) == {"schema", "result", "claim_ref", "claim_commit", "record"}
            and fresh["schema"] == "dcoir.chatgpt_exec_github_claim.v1"
            and fresh["result"] == "claimed"
            and fresh["claim_ref"] == claim_reference(policy, request)
            and full_hash(fresh["claim_commit"])
            and canonical(fresh["record"]) == canonical(approval),
            "Claim handoff disagrees with exact first-attempt approval")


def verify_execution_handoff(policy: dict, request: dict, context: dict,
                             handoff: dict, source_api) -> dict:
    """Verify trusted predecessor output plus live run/job/approval evidence.

    No data writer or arbitrary command is accepted. The eventual workflow
    must emit the handoff only after the claim job publishes both initial
    progress phases; this standalone helper cannot attest that workflow yet.
    """
    policy, request, context, handoff = map(snapshot, (policy, request, context, handoff))
    jobs = read_job_binding(policy, request, context, "execute", source_api)
    approval = read_approval(policy, request, source_api)
    validate_handoff(policy, request, handoff, jobs, approval)
    require(read_job_binding(policy, request, context, "execute", source_api) == jobs,
            "Execution job changed during authority readback")
    require(read_approval(policy, request, source_api) == approval,
            "Claim approval changed during execution authorization")
    return {"schema": EXECUTION_SCHEMA, "operation": OPERATION, "job_binding": jobs,
            "claim_handoff_sha256": hashlib.sha256(canonical(handoff)).hexdigest()}
