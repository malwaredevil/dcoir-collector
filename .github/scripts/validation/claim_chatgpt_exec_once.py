#!/usr/bin/env python3
"""Create-only claim mutation with independently verified authority."""
from __future__ import annotations

import json

from validate_chatgpt_exec_github_claim import (
    CANARY_WORKFLOW, api_call, canonical, check_claim_object, check_ref,
    check_repository, claim_reference, full_hash, get, read_approval, validate_prepared,
)
from validate_chatgpt_report_transition import require


def claim_once(policy: dict, request: dict, claim_commit: str, source_api, data_api) -> dict:
    """One create attempt, exact fresh acknowledgement and post-create readback.

    Only the trusted writer may call this function. Do not retry an uncertain
    outcome or use its receipt as a reusable execution permit. Final execution
    must independently enforce the trusted job/attempt and credential boundary.
    """
    validate_prepared(policy, request)
    # Detach the approved snapshot from caller-owned mutable dictionaries.
    policy, request = json.loads(canonical(policy)), json.loads(canonical(request))
    require(full_hash(claim_commit), "Expected an exact claim commit SHA")
    receipt = read_approval(policy, request, source_api)
    prefix = "/repos/" + policy["data_repository"]

    def protection():
        if policy["workflow_path"] == CANARY_WORKFLOW:
            # Local import keeps the generic claim contract independent.
            from resolve_chatgpt_exec_canary_policy import require_destination_protection
            require_destination_protection(policy["data_repository_id"], data_api,
                                           receipt["protection_sha256"])

    def verify_destination():
        identity = check_repository(get(data_api, prefix), policy["data_repository"],
                                    policy["data_repository_id"])
        require(identity.get("private") is True, "Claim destination is not private")
        check_claim_object(data_api, prefix, claim_commit, receipt)

    verify_destination()
    protection()
    ref = claim_reference(policy, request)
    endpoint = prefix + "/git/ref/" + ref.removeprefix("refs/")
    status, _ = api_call(data_api, "GET", endpoint)
    require(status == 404, "Claim already exists or its absence is unverified; reconcile")
    require(read_approval(policy, request, source_api) == receipt,
            "Approval changed before claim creation")
    protection()
    status, created = api_call(data_api, "POST", prefix + "/git/refs",
                               {"ref": ref, "sha": claim_commit})
    require(status == 201, "Fresh claim creation not acknowledged; reconcile without execution")
    check_ref(created, ref, claim_commit)
    check_ref(get(data_api, endpoint), ref, claim_commit)
    verify_destination()
    require(read_approval(policy, request, source_api) == receipt,
            "Approval or run changed after claim creation; do not execute")
    check_ref(get(data_api, endpoint), ref, claim_commit)
    protection()
    return {
        "schema": "dcoir.chatgpt_exec_github_claim.v1", "result": "claimed",
        "claim_ref": ref, "claim_commit": claim_commit, "record": receipt,
    }
