#!/usr/bin/env python3
"""Read-only finalization authority for an existing durable canary claim.

The reviewed finalize job supplies actual runner context, trusted predecessor
outputs and a publication digest independently reconstructed from the verified
bundle. This helper does not establish artifact provenance, issue credentials,
create claims, execute requests or publish reports. Call again around each
publication transition; server-side frozen-ref/claim-tag rules are separate
live prerequisites, not proved by these bounded observations.
"""
from __future__ import annotations

import hashlib

from bind_chatgpt_exec_canary_jobs import snapshot, validate_handoff
from prepare_chatgpt_exec_canary import DATA_REPOSITORY, prepare_canary, verify_destination
from validate_chatgpt_exec_canary_contents import exact, predecessor_jobs
from validate_chatgpt_exec_canary_publication_approval import read_publication_approval
from validate_chatgpt_exec_github_claim import (
    DIGEST, canonical, check_claim_object, check_ref, full_hash, get,
)
from validate_chatgpt_report_transition import require

SCHEMA = "dcoir.chatgpt_exec_canary_finalize_authority.v1"


def read_finalize_authority(*, policy: dict, request: dict, context: dict,
                            handoff: dict, expected_handoff_sha256: str,
                            report_environment_id: int, publication_sha256: str,
                            source_api, data_api, now=None) -> dict:
    """Revalidate both approvals, actual frozen request and exact existing claim."""
    policy, request, context, handoff = map(snapshot, (policy, request, context, handoff))
    digest = hashlib.sha256(canonical(handoff)).hexdigest()
    require(full_hash(expected_handoff_sha256, DIGEST) and digest == expected_handoff_sha256,
            "Claim handoff differs from the protected job output digest")

    def read_source():
        return read_publication_approval(
            policy=policy, request=request, context=context,
            report_environment_id=report_environment_id, publication_sha256=publication_sha256,
            source_api=source_api, now=now)

    authority = read_source()
    jobs = predecessor_jobs(policy, request, authority["job_binding"])
    approval = authority["claim_approval"]
    validate_handoff(policy, request, handoff, jobs, approval)
    claim = handoff["claim"]
    prefix = "/repos/" + DATA_REPOSITORY
    ref = claim["claim_ref"]
    commit = claim["claim_commit"]
    endpoint = prefix + "/git/ref/" + ref.removeprefix("refs/")

    def check_refs():
        verify_destination(policy, request, data_api)
        check_ref(get(data_api, endpoint), ref, commit)

    # Reuse the exact original fixed request preparation checks. They read
    # the active run and private destination but do not require a one-review
    # history or create any claim objects.
    prepared = prepare_canary(
        policy, request["request_id"], request["request_commit"],
        request["run_id"], request["run_attempt"], context["checkout_sha"],
        source_api, data_api)
    exact(prepared["request"], request, "Frozen request differs from the approved request")
    require(prepared["approval_sha256"] == approval["approval_sha256"],
            "Frozen request differs from the original claim approval")
    check_refs()
    check_claim_object(data_api, prefix, commit, approval)
    check_refs()
    exact(read_source(), authority, "Finalize authority changed during durable claim readback")
    # Catch late ref or private repository drift during the second source read.
    check_refs()
    return {
        "schema": SCHEMA, "authority": authority, "claim_ref": ref,
        "claim_commit": commit, "claim_handoff_sha256": digest,
        "request_commit": request["request_commit"],
    }
