#!/usr/bin/env python3
"""Offline GitHub approval and create-only claim contract for #642.

The caller supplies separately trusted policy, immutable request-object
evidence and authenticated, repository-bound REST transports. Transports must
return complete responses without redirects or automatic mutation retries.
This module does not provision repositories, permissions or claim commits,
authenticate transports, execute requests, or establish live enforcement.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re

from validate_chatgpt_report_candidate import ContractError, SHA, segment_ok
from validate_chatgpt_report_transition import require

SOURCE_REPOSITORY = "malwaredevil/dcoir-collector"
SOURCE_REPOSITORY_ID = 1195607911
REQUEST_ROOT = ".github/chatgpt_staging/exec_requests/"
SCRIPT_ROOT = ".github/chatgpt_staging/exec_scripts/"
REQUEST_REF = "refs/heads/chatgpt-requests"
CLAIM_PREFIX = "refs/tags/chatgpt-exec-claims/"
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
REPOSITORY_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9][a-z0-9_.-]{0,99}\Z")
POLICY_KEYS = {
    "source_repository", "source_repository_id", "source_sha", "workflow_id",
    "workflow_path", "actor_id", "reviewer_id", "environment_id",
    "data_repository", "data_repository_id",
}
REQUEST_KEYS = {
    "request_id", "request_ref", "request_path", "request_commit",
    "request_blob", "request_sha256", "script", "run_id", "run_attempt",
}


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def positive_id(value: object) -> bool:
    return type(value) is int and 0 < value < 10**20


def same_id(value: object, expected: int) -> bool:
    return positive_id(value) and value == expected


def full_hash(value: object, pattern=SHA) -> bool:
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def record(value: object, description: str) -> dict:
    require(isinstance(value, dict), description)
    return value


def validate_prepared(policy: dict, request: dict) -> None:
    require(isinstance(policy, dict) and set(policy) == POLICY_KEYS,
            "Missing or unexpected trusted policy fields")
    require(isinstance(request, dict) and set(request) == REQUEST_KEYS,
            "Missing or unexpected prepared request fields")
    for key in ("source_repository_id", "workflow_id", "actor_id", "reviewer_id",
                "environment_id", "data_repository_id"):
        require(positive_id(policy[key]), "Invalid trusted numeric identity")
    require(policy["source_repository"] == SOURCE_REPOSITORY
            and policy["source_repository_id"] == SOURCE_REPOSITORY_ID,
            "Unexpected maintained-source repository")
    data = policy["data_repository"]
    require(isinstance(data, str) and bool(REPOSITORY_NAME.fullmatch(data))
            and data != SOURCE_REPOSITORY
            and policy["data_repository_id"] != SOURCE_REPOSITORY_ID,
            "Claim destination must be a distinct configured data repository")
    require(full_hash(policy["source_sha"]), "Invalid trusted workflow source SHA")
    workflow = policy["workflow_path"]
    prefix = ".github/workflows/"
    require(isinstance(workflow, str) and workflow.startswith(prefix)
            and segment_ok(workflow[len(prefix):])
            and workflow.endswith((".yml", ".yaml")), "Invalid trusted workflow path")
    request_id = request["request_id"]
    require(isinstance(request_id, str) and segment_ok(request_id),
            "Invalid canonical request identity")
    require(request["request_ref"] == REQUEST_REF
            and request["request_path"] == REQUEST_ROOT + request_id + ".json",
            "Request path or ref disagrees with identity")
    require(full_hash(request["request_commit"]) and full_hash(request["request_blob"])
            and full_hash(request["request_sha256"], DIGEST),
            "Invalid immutable request-object evidence")
    require(positive_id(request["run_id"]) and same_id(request["run_attempt"], 1),
            "Only the initial run attempt can be authorized")
    script = request["script"]
    if script is not None:
        require(isinstance(script, dict) and set(script) == {"path", "blob", "sha256"},
                "Invalid immutable script evidence")
        path = script["path"]
        require(isinstance(path, str) and path.startswith(SCRIPT_ROOT)
                and segment_ok(path[len(SCRIPT_ROOT):]) and path.endswith(".ps1")
                and full_hash(script["blob"]) and full_hash(script["sha256"], DIGEST),
                "Invalid script scope or identity")


def approval_digest(policy: dict, request: dict) -> str:
    """Bind the complete request byte digest (all options), not its preview."""
    validate_prepared(policy, request)
    return hashlib.sha256(canonical({
        "schema": "dcoir.chatgpt_exec_approval_digest.v1",
        "policy": policy, "request": request,
    })).hexdigest()


def claim_reference(policy: dict, request: dict) -> str:
    validate_prepared(policy, request)
    # Scope to the stable source repository and case-insensitive request ID,
    # deliberately NOT the approval digest, run, attempt or data commit.
    key = hashlib.sha256(canonical([
        policy["source_repository_id"], request["request_id"].casefold(),
    ])).hexdigest()
    return CLAIM_PREFIX + key


def check_repository(value: object, name: str, identity: int) -> dict:
    data = record(value, "Missing repository identity")
    require(data.get("full_name") == name and same_id(data.get("id"), identity),
            "Repository readback disagrees with trusted policy")
    return data


def normalize_approval(policy: dict, request: dict, run: dict, reviews: list) -> dict:
    digest = approval_digest(policy, request)
    run = record(run, "Malformed workflow run response")
    for key, expected in (("id", request["run_id"]), ("run_attempt", 1),
                          ("workflow_id", policy["workflow_id"])):
        require(same_id(run.get(key), expected), "Wrong workflow run or attempt identity")
    require(run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("head_sha") == policy["source_sha"]
            and run.get("path") in (policy["workflow_path"],
                                   policy["workflow_path"] + "@refs/heads/main")
            and run.get("status") == "in_progress"
            and "conclusion" in run and run["conclusion"] is None,
            "Workflow run is not the expected active trusted dispatch")
    for key in ("repository", "head_repository"):
        check_repository(run.get(key), SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID)
    for key in ("actor", "triggering_actor"):
        actor = record(run.get(key), "Missing dispatch actor identity")
        require(same_id(actor.get("id"), policy["actor_id"]), "Wrong dispatch actor")
    # Initial canary has exactly one protected approval environment. The
    # run-scoped API cannot establish approval of any subsequent attempt.
    require(isinstance(reviews, list) and len(reviews) == 1,
            "Missing or ambiguous environment approval history")
    review = record(reviews[0], "Malformed environment approval")
    require(review.get("state") == "approved"
            and review.get("comment") == "approve-chatgpt-exec sha256:" + digest,
            "Approval does not bind the exact digest")
    user = record(review.get("user"), "Missing reviewer identity")
    require(user.get("type") == "User" and same_id(user.get("id"), policy["reviewer_id"]),
            "Wrong protected-environment reviewer")
    environments = review.get("environments")
    require(isinstance(environments, list) and len(environments) == 1,
            "Ambiguous reviewed environment")
    environment = record(environments[0], "Malformed reviewed environment")
    require(same_id(environment.get("id"), policy["environment_id"]),
            "Wrong protected approval environment")
    # The approvals response does not provide an approval timestamp. Do not
    # derive one from environment creation or payload-supplied timestamps.
    return {
        "schema": "dcoir.chatgpt_exec_claim_record.v1",
        "approval_sha256": digest,
        "source_repository_id": policy["source_repository_id"],
        "data_repository_id": policy["data_repository_id"],
        "request_id": request["request_id"],
        "run_id": request["run_id"], "run_attempt": 1,
        "reviewer_id": policy["reviewer_id"],
        "environment_id": policy["environment_id"],
    }


def api_call(api, method: str, path: str, body=None) -> tuple[int, object]:
    try:
        response = api(method, path, body)
    except Exception as exc:
        # Never include transport headers or bodies in an error receipt.
        raise ContractError("REST outcome unavailable; reconcile without execution") from exc
    require(isinstance(response, tuple) and len(response) == 2
            and type(response[0]) is int and 100 <= response[0] <= 599,
            "Invalid REST response")
    return response


def get(api, path: str) -> object:
    status, payload = api_call(api, "GET", path)
    require(status == 200, "Required REST readback unavailable")
    return payload


def read_approval(policy: dict, request: dict, api) -> dict:
    path = f"/repos/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}"
    before = get(api, path)
    history = get(api, path + "/approvals")
    receipt = normalize_approval(policy, request, before, history)
    require(normalize_approval(policy, request, get(api, path), history) == receipt,
            "Run changed during approval readback")
    return receipt


def git_oid(kind: str, data: bytes) -> str:
    # Git's SHA-1 object identifier, not the authorization digest.
    return hashlib.sha1(f"{kind} {len(data)}\0".encode("ascii") + data).hexdigest()


def check_claim_object(api, prefix: str, commit_sha: str, receipt: dict) -> None:
    """Read the exact pre-created, root, one-file data commit from its repository."""
    expected = canonical(receipt)
    blob_sha = git_oid("blob", expected)
    tree_sha = git_oid("tree", b"100644 claim.json\0" + bytes.fromhex(blob_sha))
    commit = record(get(api, prefix + "/git/commits/" + commit_sha),
                    "Missing claim commit")
    tree_link = record(commit.get("tree"), "Missing claim tree identity")
    require(commit.get("sha") == commit_sha and commit.get("parents") == []
            and commit.get("message") == "ChatGPT Exec claim"
            and tree_link.get("sha") == tree_sha,
            "Claim commit is not the expected data-only root tree")
    tree = record(get(api, prefix + "/git/trees/" + tree_sha), "Missing claim tree")
    entries = tree.get("tree")
    require(tree.get("sha") == tree_sha and tree.get("truncated") is False
            and isinstance(entries, list) and len(entries) == 1,
            "Claim tree is incomplete or contains unrelated entries")
    entry = record(entries[0], "Malformed claim tree entry")
    require(entry.get("path") == "claim.json" and entry.get("mode") == "100644"
            and entry.get("type") == "blob" and entry.get("sha") == blob_sha
            and same_id(entry.get("size"), len(expected)), "Claim tree entry mismatch")
    blob = record(get(api, prefix + "/git/blobs/" + blob_sha), "Missing claim blob")
    content = blob.get("content")
    require(blob.get("sha") == blob_sha and blob.get("encoding") == "base64"
            and same_id(blob.get("size"), len(expected))
            and isinstance(content, str) and len(content) <= 2 * len(expected) + 32,
            "Claim blob identity or size mismatch")
    try:
        actual = base64.b64decode(content.replace("\r", "").replace("\n", ""), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ContractError("Malformed claim blob encoding") from exc
    require(actual == expected and git_oid("blob", actual) == blob_sha,
            "Claim content disagrees with exact approval receipt")


def check_ref(payload: object, ref: str, commit_sha: str) -> None:
    value = record(payload, "Malformed claim reference")
    obj = record(value.get("object"), "Missing claim reference object")
    require(value.get("ref") == ref and obj.get("type") == "commit"
            and obj.get("sha") == commit_sha, "Claim reference identity mismatch")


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

    def verify_destination():
        identity = check_repository(get(data_api, prefix), policy["data_repository"],
                                    policy["data_repository_id"])
        require(identity.get("private") is True, "Claim destination is not private")
        check_claim_object(data_api, prefix, claim_commit, receipt)

    verify_destination()
    ref = claim_reference(policy, request)
    endpoint = prefix + "/git/ref/" + ref.removeprefix("refs/")
    status, _ = api_call(data_api, "GET", endpoint)
    require(status == 404, "Claim already exists or its absence is unverified; reconcile")
    require(read_approval(policy, request, source_api) == receipt,
            "Approval changed before claim creation")
    status, created = api_call(data_api, "POST", prefix + "/git/refs",
                               {"ref": ref, "sha": claim_commit})
    require(status == 201, "Fresh claim creation not acknowledged; reconcile without execution")
    check_ref(created, ref, claim_commit)
    check_ref(get(data_api, endpoint), ref, claim_commit)
    verify_destination()
    require(read_approval(policy, request, source_api) == receipt,
            "Approval or run changed after claim creation; do not execute")
    check_ref(get(data_api, endpoint), ref, claim_commit)
    return {
        "schema": "dcoir.chatgpt_exec_github_claim.v1", "result": "claimed",
        "claim_ref": ref, "claim_commit": claim_commit, "record": receipt,
    }
