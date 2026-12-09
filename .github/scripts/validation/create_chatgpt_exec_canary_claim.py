#!/usr/bin/env python3
"""Prepare a canonical, unreferenced root claim object for the #642 canary.

Object creation is not authorization to execute. The trusted protected claim
job must independently obtain a fresh create-only claim ref via claim_once.
This helper neither creates that ref nor runs the request.
"""
from __future__ import annotations

import base64
import json

from prepare_chatgpt_exec_canary import DATA_REPOSITORY, prepare_canary, verify_destination
from resolve_chatgpt_exec_canary_policy import require_destination_protection
from validate_chatgpt_exec_github_claim import (
    api_call, canonical, check_claim_object, full_hash, git_oid, read_approval,
    record, validate_prepared,
)
from validate_chatgpt_report_transition import require


def create_object(api, path: str, body: dict, expected: str | None = None) -> str:
    status, payload = api_call(api, "POST", path, body)
    require(status == 201, "Claim object creation unacknowledged; reconcile without claiming")
    value = record(payload, "Missing claim object acknowledgement")
    sha = value.get("sha")
    require(full_hash(sha) and (expected is None or sha == expected),
            "Unexpected claim object identity; reconcile without claiming")
    return sha


def create_claim_commit(policy: dict, request: dict, checkout_sha: str,
                        source_api, data_api) -> str:
    validate_prepared(policy, request)
    policy, request = json.loads(canonical(policy)), json.loads(canonical(request))

    def verify_preparation():
        actual = prepare_canary(policy, request["request_id"], request["request_commit"],
                                request["run_id"], request["run_attempt"], checkout_sha,
                                source_api, data_api)
        require(actual["request"] == request, "Claim request disagrees with frozen preparation")

    verify_preparation()
    receipt = read_approval(policy, request, source_api)
    verify_destination(policy, request, data_api)
    prefix = "/repos/" + DATA_REPOSITORY + "/git"
    raw = canonical(receipt)
    blob = git_oid("blob", raw)
    tree = git_oid("tree", b"100644 claim.json\0" + bytes.fromhex(blob))
    def protection():
        require(read_approval(policy, request, source_api) == receipt,
                "Claim approval changed before object mutation")
        require_destination_protection(policy["data_repository_id"], data_api,
                                       receipt["protection_sha256"])

    protection()
    create_object(data_api, prefix + "/blobs",
                  {"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"}, blob)
    protection()
    create_object(data_api, prefix + "/trees",
                  {"tree": [{"path": "claim.json", "mode": "100644",
                             "type": "blob", "sha": blob}]}, tree)
    protection()
    commit = create_object(data_api, prefix + "/commits",
                           {"message": "ChatGPT Exec claim", "tree": tree, "parents": []})
    check_claim_object(data_api, "/repos/" + DATA_REPOSITORY, commit, receipt)
    verify_preparation()
    require(read_approval(policy, request, source_api) == receipt,
            "Approval changed during claim object creation")
    protection()
    return commit
