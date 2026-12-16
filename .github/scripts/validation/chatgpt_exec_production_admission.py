"""Offline-only job-bound admission of a qualified simulated claim.

Neither inputs nor results constitute a live execution credential. The
caller supplies independent trusted fixture pins and observations.
"""
from __future__ import annotations

from pathlib import Path

from chatgpt_exec_production_claim import (
    ClaimConflict, ClaimObject, SimulatedClaimStore, claim_fields, claim_receipt, exact_object,
    exact_tuple, object_for_binding,
)
from validate_chatgpt_exec_github_claim import ContractError, canonical, positive_id
from validate_chatgpt_exec_production_authority import (
    digest, exact, snapshot, validate_dispatch, validate_policy, verify_approval_evidence,
)
from validate_chatgpt_report_transition import require

JOB_SCHEMA = "dcoir.chatgpt_exec_offline_job_observation.v1"
RECEIPT_SCHEMA = "dcoir.chatgpt_exec_production_admission_simulation.v1"


def expected_job(policy: dict, dispatch: dict, binding: dict, obj, pins: dict) -> dict:
    """Derive the exact synthetic running-job observation from trusted pins."""
    return {
        "schema": JOB_SCHEMA, **pins, "job_name": "offline_fixture_execution",
        "status": "in_progress", "conclusion": None,
        "source_repository_id": policy["source_repository_id"],
        "source_sha": policy["source_sha"], "workflow_id": policy["workflow_id"],
        "workflow_path": policy["workflow_path"], "workflow_blob": policy["workflow_blob"],
        "run_id": dispatch["run_id"], "run_attempt": dispatch["run_attempt"],
        "request_id": dispatch["request_id"], "request_commit": dispatch["request_commit"],
        "data_repository": policy["data_repository"],
        "data_repository_id": policy["data_repository_id"],
        "profile_sha256": digest(policy["profile"]),
        "proposal_sha256": binding["proposal_sha256"],
        "claim_ref": obj.ref, "claim_commit": obj.commit_sha,
        "approval_binding_sha256": digest(binding),
    }


def simulate_admission_once(source_repo: Path, data_repo: Path, *,
                            policy: dict, dispatch: dict, expected_proposal_sha256: str,
                            handoff: dict, job_pin: dict, observe,
                            store: SimulatedClaimStore) -> dict:
    """Requalify evidence and consume one admission in the same fixture store.

    Two fresh fixture observation pairs bracket claim readback. Each contains
    an approval observation and a distinct job observation. Independent pins
    must not be derived from a presented handoff. This is not authenticated
    job identity, continuous freshness, distributed state, or execution.
    """
    policy, dispatch, handoff, job_pin = map(snapshot, (policy, dispatch, handoff, job_pin))
    validate_policy(policy)
    validate_dispatch(policy, dispatch)
    exact(job_pin, {"job_id", "runner_id"}, "Malformed independently pinned job")
    require(all(positive_id(job_pin[k]) for k in job_pin), "Invalid fixture job identity")
    route = (policy["data_repository"], policy["data_repository_id"])
    require(type(store) is SimulatedClaimStore and exact_tuple(store.route, route),
            "Wrong independently pinned fixture claim store")

    def fresh():
        try:
            pair = observe()
            require(type(pair) is tuple and len(pair) == 2, "Expected paired fixture observations")
            before, after = snapshot(pair[0]), snapshot(pair[1])
            for frame in (before, after):
                exact(frame, {"approval", "job"}, "Malformed admission observation")
            require(canonical(before["job"]) == canonical(after["job"]),
                    "Fixture job observation changed")
            binding = verify_approval_evidence(
                source_repo, data_repo, policy=policy, dispatch=dispatch,
                expected_proposal_sha256=expected_proposal_sha256,
                before=before["approval"], after=after["approval"])
            obj = object_for_binding(policy, binding)
            require(canonical(handoff) == canonical(claim_receipt(binding, obj)),
                    "Claim handoff disagrees with independently reconstructed evidence")
            job = expected_job(policy, dispatch, binding, obj, job_pin)
            require(canonical(before["job"]) == canonical(job),
                    "Fixture job is not the independently pinned active job")
            return obj, job
        except Exception:
            raise ContractError("Offline admission evidence unavailable or changed") from None

    obj, job = fresh()
    require(exact_object(store.read(obj.ref), obj), "Missing or mismatched claim readback")
    current_obj, current_job = fresh()
    require(exact_object(current_obj, obj) and canonical(current_job) == canonical(job)
            and exact_tuple(store.route, route), "Admission evidence changed")
    job_digest = digest(job)
    expected_ack = ("admitted_offline", obj.ref, obj.commit_sha, job_digest)
    try:
        # Atomic eligibility/replay check against the actual immutable stored
        # record and its completed claim qualification, not the handoff alone.
        acknowledgement = store._consume_admission(ClaimObject(*claim_fields(obj)), job_digest)
    except ClaimConflict:
        raise
    except Exception:
        store._quarantine(obj.ref)
        raise ContractError("Unknown offline admission outcome; reconcile without retry") from None

    try:
        require(exact_tuple(acknowledgement, expected_ack)
                and exact_tuple(store._read_admission(ClaimObject(*claim_fields(obj))), expected_ack)
                and exact_tuple(store.route, route),
                "Missing or mismatched admission acknowledgement/readback")
        store._mark_admission_qualified(ClaimObject(*claim_fields(obj)), job_digest)
    except Exception:
        store._quarantine(obj.ref)
        raise ContractError("Unqualified offline admission outcome; reconcile without retry") from None

    return {
        "schema": RECEIPT_SCHEMA, "result": "admitted_offline_simulation",
        "execution_authorized": False, "job_id": job_pin["job_id"],
        "runner_id": job_pin["runner_id"], "job_observation_sha256": job_digest,
        "claim_ref": obj.ref, "claim_commit": obj.commit_sha,
        "proposal_sha256": expected_proposal_sha256,
    }
