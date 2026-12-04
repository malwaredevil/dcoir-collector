#!/usr/bin/env python3
"""Read-only preparation of a fixed synthetic #642 canary request.

Trusted callers supply separately verified policy, actual checkout SHA and
authenticated read-only API transports. No request-derived command execution,
credential provisioning or live workflow integration occurs here.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json

from validate_chatgpt_exec_github_claim import (
    ContractError, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, REQUEST_ROOT,
    REQUEST_REF, approval_digest, canonical, check_ref, check_repository,
    get, git_oid, record, same_id, segment_ok,
    validate_prepared,
)
from validate_chatgpt_report_transition import require

DATA_REPOSITORY = "malwaredevil/dcoir-ops-data-canary"
WORKFLOW = ".github/workflows/manual-chatgpt-exec-claim-canary.yml"
OPERATION = "fixed-sentinel"
REQUEST_SCHEMA = "dcoir.chatgpt_exec_canary_request.v1"


def request_bytes(request_id: str) -> bytes:
    require(isinstance(request_id, str) and segment_ok(request_id),
            "Invalid canary request identity")
    return canonical({"schema": REQUEST_SCHEMA, "request_id": request_id,
                      "operation": OPERATION})
def expected_tree(path: str, blob: str) -> tuple[str, dict]:
    """Independently derive the only permitted tree and every ancestor OID."""
    parts = path.split("/")
    child = blob
    entries = {}
    for i in range(len(parts) - 1, -1, -1):
        leaf = i == len(parts) - 1
        entries["/".join(parts[:i+1])] = (
            "100644" if leaf else "040000", "blob" if leaf else "tree", child
        )
        mode = "100644" if leaf else "40000"
        child = git_oid("tree", f"{mode} {parts[i]}\0".encode("ascii")
                        + bytes.fromhex(child))
    return child, entries


def verify_run(policy: dict, request: dict, source_api) -> None:
    run = record(get(source_api, f"/repos/{SOURCE_REPOSITORY}/actions/runs/{request['run_id']}"),
                 "Missing trusted run")
    for key, expected in (("id", request["run_id"]), ("run_attempt", 1),
                          ("workflow_id", policy["workflow_id"])):
        require(same_id(run.get(key), expected), "Wrong canary run identity")
    require(run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("head_sha") == policy["source_sha"]
            and run.get("path") in (WORKFLOW, WORKFLOW + "@refs/heads/main")
            and run.get("status") == "in_progress"
            and "conclusion" in run and run["conclusion"] is None,
            "Not the expected active trusted canary dispatch")
    for key in ("repository", "head_repository"):
        check_repository(run.get(key), SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID)
    for key in ("actor", "triggering_actor"):
        actor = record(run.get(key), "Missing dispatch actor")
        require(same_id(actor.get("id"), policy["actor_id"]), "Wrong dispatch actor")


def prepare_canary_preview(policy: dict, request_id: str, request_commit: str,
                           run_id: int, run_attempt: int, checkout_sha: str,
                           source_api) -> dict:
    """Compute the fixed request and claim digest without private-data access."""
    expected = request_bytes(request_id)
    request = {
        "request_id": request_id, "request_ref": REQUEST_REF,
        "request_path": REQUEST_ROOT + request_id + ".json",
        "request_commit": request_commit, "request_blob": git_oid("blob", expected),
        "request_sha256": hashlib.sha256(expected).hexdigest(),
        "script": None, "run_id": run_id, "run_attempt": run_attempt,
    }
    validate_prepared(policy, request)
    require(policy["workflow_path"] == WORKFLOW
            and policy["data_repository"] == DATA_REPOSITORY,
            "Unexpected trusted canary workflow or destination")
    require(checkout_sha == policy["source_sha"],
            "Checkout does not match trusted source commit")
    verify_run(policy, request, source_api)
    result = {
        "schema": "dcoir.chatgpt_exec_canary_preparation.v1",
        "result": "prepared", "operation": OPERATION,
        "request": request, "approval_sha256": approval_digest(policy, request),
    }
    verify_run(policy, request, source_api)
    return result


def verify_destination(policy: dict, request: dict, data_api) -> None:
    prefix = "/repos/" + DATA_REPOSITORY
    repo = check_repository(get(data_api, prefix), DATA_REPOSITORY,
                            policy["data_repository_id"])
    require(repo.get("private") is True and repo.get("visibility") == "private"
            and repo.get("fork") is False and repo.get("archived") is False,
            "Canary repository must be private, non-fork and active")
    check_ref(get(data_api, prefix + "/git/ref/heads/chatgpt-requests"),
              REQUEST_REF, request["request_commit"])


def verify_request_object(request: dict, expected: bytes, data_api) -> None:
    prefix = "/repos/" + DATA_REPOSITORY
    blob_sha = request["request_blob"]
    tree_sha, allowed = expected_tree(request["request_path"], blob_sha)
    commit_sha = request["request_commit"]
    commit = record(get(data_api, prefix + "/git/commits/" + commit_sha),
                    "Missing immutable request commit")
    tree_link = record(commit.get("tree"), "Missing request tree identity")
    require(commit.get("sha") == commit_sha and tree_link.get("sha") == tree_sha,
            "Request commit does not contain the exact synthetic tree")
    tree = record(get(data_api, prefix + "/git/trees/" + tree_sha + "?recursive=1"),
                  "Missing complete request tree")
    entries = tree.get("tree")
    require(tree.get("sha") == tree_sha and tree.get("truncated") is False
            and isinstance(entries, list) and len(entries) == len(allowed),
            "Request tree is incomplete or contains unrelated entries")
    seen = set()
    for entry in entries:
        entry = record(entry, "Invalid tree entry")
        path = entry.get("path")
        require(isinstance(path, str) and path in allowed and path not in seen,
                "Unexpected or duplicate tree path")
        seen.add(path)
        require(tuple(entry.get(k) for k in ("mode", "type", "sha")) == allowed[path],
                "Request tree entry disagrees with expected object")
        if path == request["request_path"]:
            require(same_id(entry.get("size"), len(expected)), "Wrong request entry size")
    blob = record(get(data_api, prefix + "/git/blobs/" + blob_sha), "Missing request blob")
    content = blob.get("content")
    require(blob.get("sha") == blob_sha and blob.get("encoding") == "base64"
            and same_id(blob.get("size"), len(expected)) and isinstance(content, str)
            and len(content) <= 2 * len(expected) + 32, "Invalid request blob evidence")
    try:
        actual = base64.b64decode(content.replace("\r", "").replace("\n", ""), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ContractError("Malformed request encoding") from exc
    require(actual == expected and git_oid("blob", actual) == blob_sha,
            "Only the exact canonical fixed-sentinel request is permitted")


def prepare_canary(policy: dict, request_id: str, request_commit: str,
                   run_id: int, run_attempt: int, checkout_sha: str,
                   source_api, data_api) -> dict:
    require(isinstance(policy, dict), "Missing trusted policy")
    expected = request_bytes(request_id)
    request = {
        "request_id": request_id, "request_ref": REQUEST_REF,
        "request_path": REQUEST_ROOT + request_id + ".json",
        "request_commit": request_commit, "request_blob": git_oid("blob", expected),
        "request_sha256": hashlib.sha256(expected).hexdigest(),
        "script": None, "run_id": run_id, "run_attempt": run_attempt,
    }
    validate_prepared(policy, request)
    policy = json.loads(canonical(policy))
    require(policy["workflow_path"] == WORKFLOW
            and policy["data_repository"] == DATA_REPOSITORY,
            "Unexpected trusted canary workflow or destination")
    require(checkout_sha == policy["source_sha"], "Checkout does not match trusted source")
    verify_run(policy, request, source_api)
    verify_destination(policy, request, data_api)
    verify_request_object(request, expected, data_api)
    verify_destination(policy, request, data_api)
    verify_run(policy, request, source_api)
    return {
        "schema": "dcoir.chatgpt_exec_canary_preparation.v1",
        "result": "prepared", "operation": OPERATION,
        "request": request, "approval_sha256": approval_digest(policy, request),
    }
