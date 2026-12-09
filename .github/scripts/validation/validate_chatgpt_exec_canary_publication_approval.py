#!/usr/bin/env python3
"""Read separate claim and publication approvals for the exact finalize job.

The GitHub approval-history API is run-scoped, not attempt-scoped, and does
not provide an approval timestamp. Require the reviewed fixed first-attempt
workflow, actual active finalize job, completed predecessors, and distinct
protected environments. The publication digest must come from trusted
prepare_publication job output and be independently reconstructed from the
verified artifact bundle before any publication. This readback is not a
reusable permit, artifact proof, or authority to create another claim.
"""
from __future__ import annotations

from datetime import datetime, timezone

from bind_chatgpt_exec_canary_jobs import (
    expected_context, read_job_binding, read_jobs, snapshot,
)
from prepare_chatgpt_exec_canary import verify_run
from resolve_chatgpt_exec_canary_policy import resolve_canary_policy
from validate_chatgpt_exec_canary_artifacts import check_chronology
from validate_chatgpt_exec_github_claim import (
    DIGEST, SOURCE_REPOSITORY, canonical, full_hash, get,
    normalize_approval, positive_id, protection_from_comment, record, same_id,
)
from validate_chatgpt_report_transition import require

SCHEMA = "dcoir.chatgpt_exec_canary_publication_approval.v1"
APPROVAL_PREFIX = "approve-chatgpt-report sha256:"


def _normalize_two(policy, request, run, reviews, report_environment_id,
                   publication_sha256):
    require(isinstance(reviews, list) and len(reviews) == 2,
            "Expected exactly two distinct protected approval records")
    by_environment = {}
    expected = {policy["environment_id"], report_environment_id}
    for value in reviews:
        review = record(value, "Malformed protected approval record")
        environments = review.get("environments")
        require(isinstance(environments, list) and len(environments) == 1,
                "Expected one environment per approval record")
        environment = record(environments[0], "Malformed reviewed environment")
        identity = environment.get("id")
        require(positive_id(identity) and identity in expected
                and identity not in by_environment,
                "Unexpected or duplicate approved environment")
        by_environment[identity] = review

    # Do not relax the original claim adapter's single-approval contract.
    # Classify the complete history first, then validate only its exact claim
    # record with the existing run and claim-digest validator.
    claim = normalize_approval(policy, request, run,
                               [by_environment[policy["environment_id"]]])
    for key in ("actor", "triggering_actor"):
        require(record(run.get(key), "Missing dispatch actor").get("type") == "User",
                "Unexpected dispatch actor type")
    require(publication_sha256 != claim["approval_sha256"],
            "Publication digest must be distinct from the claim digest")
    report = by_environment[report_environment_id]
    require(report.get("state") == "approved", "Missing approved publication")
    protection = protection_from_comment(report.get("comment"), APPROVAL_PREFIX + publication_sha256)
    require(protection == claim["protection_sha256"],
            "Report protection proof differs from the original claim approval")
    reviewer = record(report.get("user"), "Missing report reviewer identity")
    require(reviewer.get("type") == "User"
            and same_id(reviewer.get("id"), policy["reviewer_id"]),
            "Wrong protected report reviewer")
    return {
        "claim_approval": claim,
        "publication_approval": {
            "schema": SCHEMA,
            "publication_sha256": publication_sha256,
            "protection_sha256": protection,
            "claim_approval_sha256": claim["approval_sha256"],
            "source_repository_id": policy["source_repository_id"],
            "data_repository_id": policy["data_repository_id"],
            "source_sha": policy["source_sha"],
            "workflow_id": policy["workflow_id"],
            "request_id": request["request_id"],
            "run_id": request["run_id"],
            "run_attempt": 1,
            "reviewer_id": policy["reviewer_id"],
            "environment_id": report_environment_id,
        },
    }


def read_publication_approval(*, policy: dict, request: dict, context: dict,
                              report_environment_id: int, publication_sha256: str,
                              source_api, now=None) -> dict:
    """Return bounded, authenticated two-approval and exact job readback."""
    policy, request, context = map(snapshot, (policy, request, context))
    require(canonical(context) == canonical(expected_context(policy, request, "finalize")),
            "Actual finalize context does not match the trusted canary job")
    require(positive_id(report_environment_id)
            and report_environment_id != policy["environment_id"]
            and full_hash(publication_sha256, DIGEST),
            "Invalid separate publication approval identity or digest")
    require(now is None or (isinstance(now, datetime) and now.tzinfo is not None
                            and now.utcoffset() is not None),
            "Invalid publication approval verification clock")
    path = f"/repos/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}"

    def observe():
        jobs = read_job_binding(
            policy, request, context, "finalize", source_api, include_completion=True)
        current = now if now is not None else datetime.now(timezone.utc)
        check_chronology(jobs, current.astimezone(timezone.utc).replace(tzinfo=None))
        run = record(get(source_api, path), "Missing trusted active source run")
        reviews = get(source_api, path + "/approvals")
        approvals = _normalize_two(policy, request, run, reviews, report_environment_id,
                                   publication_sha256)
        # Re-resolve policy after the approvals response so environment or actor
        # drift during that response cannot survive the bounded observation.
        actual, report = resolve_canary_policy(
            context, policy["data_repository_id"], source_api, phase="finalize")
        require(canonical(actual) == canonical(policy) and report == report_environment_id,
                "Protected canary environment or policy identity changed")
        return {**approvals, "job_binding": jobs}

    first = observe()
    require(canonical(observe()) == canonical(first),
            "Publication approval or exact finalize job evidence changed")
    require(canonical(read_jobs(policy, request, "finalize", source_api,
                                include_completion=True)) == canonical(first["job_binding"]),
            "Finalize job identities changed during approval readback")
    verify_run(policy, request, source_api)
    return first
