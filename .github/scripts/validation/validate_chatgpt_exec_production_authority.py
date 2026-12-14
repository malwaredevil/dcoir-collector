#!/usr/bin/env python3
"""Offline production Exec proposal and approval-evidence qualification.

Only inert, credential-free fixture capabilities are supported. This module
does not fetch or authenticate observations, claim a request, grant execution,
execute code, or publish anything. Callers must supply independently trusted
policy, dispatch, immutable object stores and stable approval observations.
The expected digest must come from the trusted preparation/approval lane.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from validate_chatgpt_exec_github_claim import (
    CLAIM_PREFIX, DIGEST, REPOSITORY_NAME, REQUEST_REF, REQUEST_ROOT,
    SCRIPT_ROOT, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, CANARY_WORKFLOW,
    canonical, full_hash, git_oid, positive_id, same_id,
)
from prepare_chatgpt_exec_canary import DATA_REPOSITORY as CANARY_DATA_REPOSITORY
from validate_chatgpt_report_candidate import (
    ContractError, TARGET_REF, check_aliases, git_read, read_tree, segment_ok,
)
from validate_chatgpt_report_transition import json_object, require

POLICY_SCHEMA = "dcoir.chatgpt_exec_production_policy.v1"
REQUEST_SCHEMA = "dcoir.chatgpt_exec_production_request.v1"
PROPOSAL_SCHEMA = "dcoir.chatgpt_exec_production_proposal.v1"
PROFILE = "offline-fixtures-v1"
INPUT_ROOT = ".github/chatgpt_staging/exec_inputs/"
POLICY_KEYS = {
    "schema", "source_repository", "source_repository_id", "source_sha",
    "workflow_id", "workflow_path", "workflow_blob", "workflow_sha256",
    "actor_id", "reviewer_id", "claim_environment_id", "report_environment_id",
    "data_repository", "data_repository_id", "request_ref", "report_ref",
    "protection_sha256", "profile",
}
DISPATCH_MATCH = (
    "source_repository", "source_repository_id", "source_sha", "workflow_id",
    "workflow_path", "actor_id", "data_repository", "data_repository_id", "request_ref",
)
DISPATCH_KEYS = set(DISPATCH_MATCH) | {
    "triggering_actor_id", "source_ref", "event_name", "run_id", "run_attempt",
    "request_id", "request_commit", "policy_sha256",
}
MAX_BLOB = 16384
MAX_REQUEST = 8192
MAX_COMMIT = 65536
MAX_SOURCE_TREE = 2 * 1024 * 1024
MAX_SNAPSHOT = 65536


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def exact(value: object, keys: set[str], message: str) -> None:
    require(type(value) is dict and set(value) == keys, message)


def snapshot(value: object) -> object:
    """Detach only bounded JSON-shaped evidence, without type coercion."""
    count = 0

    def inspect(node, depth):
        nonlocal count
        count += 1
        require(depth <= 12 and count <= 2048, "Observation exceeds structural bounds")
        if type(node) is dict:
            for key, child in node.items():
                require(type(key) is str and 0 < len(key) <= 128,
                        "Noncanonical observation key")
                inspect(child, depth + 1)
        elif type(node) is list:
            for child in node:
                inspect(child, depth + 1)
        elif type(node) is str:
            require(len(node) <= 8192, "Observation string exceeds bound")
        elif type(node) is int:
            require(-10**20 < node < 10**20, "Observation integer exceeds bound")
        else:
            require(node is None or type(node) is bool, "Non-JSON observation value")

    inspect(value, 0)
    raw = canonical(value)
    require(len(raw) <= MAX_SNAPSHOT, "Observation exceeds byte bound")
    return json.loads(raw)


def checked_object(repo: Path, kind: str, oid: str, limit: int) -> bytes:
    require(full_hash(oid), "Expected full immutable Git object identity")
    require(git_read(repo, "cat-file", "-t", oid).strip() == kind.encode("ascii"),
            "Unexpected Git object type")
    size = int(git_read(repo, "cat-file", "-s", oid))
    require(0 < size <= limit, "Git object is empty or outside size bound")
    raw = git_read(repo, "cat-file", kind, oid)
    require(len(raw) == size and git_oid(kind, raw) == oid,
            "Git object bytes disagree with immutable identity")
    return raw


def commit_tree(repo: Path, sha: str) -> str:
    raw = checked_object(repo, "commit", sha, MAX_COMMIT)
    headers, sep, _ = raw.partition(b"\n\n")
    trees = [line[5:] for line in headers.splitlines() if line.startswith(b"tree ")]
    require(bool(sep) and len(trees) == 1, "Malformed commit tree identity")
    try:
        tree = trees[0].decode("ascii")
    except UnicodeError as exc:
        raise ContractError("Malformed commit tree identity") from exc
    require(full_hash(tree), "Malformed commit tree identity")
    return tree


def leaf(repo: Path, sha: str, path: str, limit: int = MAX_BLOB) -> tuple[dict, bytes]:
    """Read one exact regular leaf from a frozen commit, never a worktree."""
    entry = git_read(repo, "ls-tree", "-z", "--full-tree", sha, "--", path)
    match = re.fullmatch(rb"100644 blob ([0-9a-f]{40})\t([^\x00]+)\x00", entry)
    require(match is not None and match[2] == path.encode("ascii"),
            "Missing or nonregular exact leaf")
    oid = match[1].decode("ascii")
    raw = checked_object(repo, "blob", oid, limit)
    return {"path": path, "blob": oid, "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw)}, raw


def verify_data_tree(repo: Path, root: str, records: list[dict]) -> None:
    """Reconstruct the entire small snapshot; no undeclared leaf or empty tree."""
    tree = {}
    for item in records:
        node = tree
        parts = item["path"].split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            require(type(node) is dict, "Overlapping proposal paths")
        require(parts[-1] not in node, "Duplicate proposal path")
        node[parts[-1]] = item["blob"]

    def build(node):
        encoded = []
        for name, child in node.items():
            name_bytes = name.encode("ascii")
            directory = type(child) is dict
            oid = build(child) if directory else child
            mode = b"40000" if directory else b"100644"
            encoded.append((name_bytes + (b"/" if directory else b""),
                            mode + b" " + name_bytes + b"\0" + bytes.fromhex(oid)))
        raw = b"".join(item for _, item in sorted(encoded))
        oid = git_oid("tree", raw)
        require(checked_object(repo, "tree", oid, MAX_BLOB) == raw,
                "Proposal tree evidence differs from exact manifest")
        return oid

    require(build(tree) == root, "Frozen snapshot contains undeclared or aliased data")


def validate_policy(policy: dict) -> None:
    exact(policy, POLICY_KEYS, "Malformed production policy")
    require(policy["schema"] == POLICY_SCHEMA, "Unexpected policy schema")
    require(policy["source_repository"] == SOURCE_REPOSITORY
            and same_id(policy["source_repository_id"], SOURCE_REPOSITORY_ID),
            "Wrong maintained source repository")
    for key in ("workflow_id", "actor_id", "reviewer_id", "claim_environment_id",
                "report_environment_id", "data_repository_id"):
        require(positive_id(policy[key]), "Invalid trusted numeric identity")
    require(policy["claim_environment_id"] != policy["report_environment_id"],
            "Claim and publication approval environments must be distinct")
    require(policy["data_repository_id"] != SOURCE_REPOSITORY_ID
            and type(policy["data_repository"]) is str
            and REPOSITORY_NAME.fullmatch(policy["data_repository"])
            and policy["data_repository"] not in (SOURCE_REPOSITORY, CANARY_DATA_REPOSITORY),
            "Expected distinct production data route")
    require(policy["request_ref"] == REQUEST_REF and policy["report_ref"] == TARGET_REF,
            "Unexpected data ref")
    for key in ("source_sha", "workflow_blob"):
        require(full_hash(policy[key]), "Malformed source object identity")
    for key in ("workflow_sha256", "protection_sha256"):
        require(full_hash(policy[key], DIGEST), "Malformed trusted digest")
    path = policy["workflow_path"]
    prefix = ".github/workflows/"
    require(type(path) is str and path.startswith(prefix)
            and segment_ok(path[len(prefix):]) and path.endswith((".yml", ".yaml"))
            and path == path.lower() and path != CANARY_WORKFLOW, "Unexpected production workflow path")
    profile = policy["profile"]
    exact(profile, {"id", "credential_mode", "script_sha256"}, "Malformed fixture profile")
    require(profile["id"] == PROFILE and profile["credential_mode"] == "none"
            and (profile["script_sha256"] is None
                 or full_hash(profile["script_sha256"], DIGEST)),
            "Unqualified or privileged capability profile")


def validate_dispatch(policy: dict, dispatch: dict) -> None:
    exact(dispatch, DISPATCH_KEYS, "Malformed observed dispatch")
    require(canonical({k: dispatch[k] for k in DISPATCH_MATCH})
            == canonical({k: policy[k] for k in DISPATCH_MATCH}),
            "Observed dispatch differs from trusted policy")
    require(same_id(dispatch["triggering_actor_id"], policy["actor_id"])
            and positive_id(dispatch["run_id"]) and same_id(dispatch["run_attempt"], 1)
            and dispatch["event_name"] == "workflow_dispatch"
            and dispatch["source_ref"] == "refs/heads/main"
            and dispatch["policy_sha256"] == digest(policy),
            "Unqualified dispatch or policy identity")
    rid = dispatch["request_id"]
    require(type(rid) is str and rid.startswith("prod-") and len(rid) > 5
            and rid == rid.lower() and segment_ok(rid), "Noncanonical production request ID")
    require(full_hash(dispatch["request_commit"]), "Missing frozen request commit")


def validate_payload(payload: dict, rid: str, profile: dict) -> None:
    exact(payload, {"schema", "request_id", "profile", "operation", "arguments",
                    "script", "inputs", "options"}, "Unexpected request fields")
    require(payload["schema"] == REQUEST_SCHEMA and payload["request_id"] == rid
            and payload["profile"] == PROFILE, "Request identity or profile mismatch")
    kind = payload["operation"]
    require(kind in ("sha256-input", "direct-script-fixture"), "Unsupported operation")
    args = payload["arguments"]
    require(type(args) is list and len(args) <= 8
            and all(type(arg) is str and 0 < len(arg) <= 128
                    and re.fullmatch(r"[ -~]+", arg) for arg in args),
            "Invalid bounded fixture arguments")
    options = payload["options"]
    exact(options, {"shell", "timeout_seconds", "artifact_retention_days",
                    "cleanup_request_after_run"}, "Unexpected execution options")
    require(type(options["timeout_seconds"]) is int and 1 <= options["timeout_seconds"] <= 120
            and type(options["artifact_retention_days"]) is int
            and 1 <= options["artifact_retention_days"] <= 3
            and type(options["cleanup_request_after_run"]) is bool,
            "Unqualified fixture options")
    inputs = payload["inputs"]
    require(type(inputs) is list and 1 <= len(inputs) <= 4, "Expected bounded declared inputs")
    paths = []
    prefix = INPUT_ROOT + rid + "/"
    for item in inputs:
        exact(item, {"path", "sha256"}, "Malformed input declaration")
        path = item["path"]
        require(type(path) is str and path.startswith(prefix)
                and segment_ok(path[len(prefix):]) and path.endswith((".txt", ".json"))
                and len(path) <= 240 and full_hash(item["sha256"], DIGEST),
                "Unqualified input path or digest")
        paths.append(path)
    require(paths == sorted(paths) and len(set(p.casefold() for p in paths)) == len(paths),
            "Duplicate, aliased or unordered input declaration")
    if kind == "sha256-input":
        require(not args and len(inputs) == 1 and payload["script"] is None
                and options["shell"] == "none", "Unexpected digest-operation options")
    else:
        script = payload["script"]
        exact(script, {"path", "sha256"}, "Missing direct script declaration")
        path = script["path"]
        require(type(path) is str and path.startswith(SCRIPT_ROOT)
                and segment_ok(path[len(SCRIPT_ROOT):]) and path.endswith(".ps1")
                and full_hash(script["sha256"], DIGEST)
                and script["sha256"] == profile["script_sha256"]
                and options["shell"] == "powershell_5", "Unapproved script fixture")


def prepare_proposal(source_repo: Path, data_repo: Path, *, policy: dict, dispatch: dict) -> dict:
    """Compute a deterministic offline proposal from exact immutable objects."""
    policy, dispatch = snapshot(policy), snapshot(dispatch)
    validate_policy(policy)
    validate_dispatch(policy, dispatch)
    source = policy["source_sha"]
    source_root = commit_tree(source_repo, source)
    source_tree = read_tree(source_repo, source)
    workflow_path = policy["workflow_path"]
    path = workflow_path.encode("ascii")
    check_aliases(source_tree, [path])
    checked_object(source_repo, "tree", source_root, MAX_SOURCE_TREE)
    for i in range(1, len(path.split(b"/"))):
        ancestor = b"/".join(path.split(b"/")[:i])
        entry = source_tree.get(ancestor)
        require(entry is not None and entry[:2] == (b"040000", b"tree"),
                "Malformed trusted workflow ancestor")
        checked_object(source_repo, "tree", entry[2].decode("ascii"), MAX_SOURCE_TREE)
    workflow, _ = leaf(source_repo, source, workflow_path)
    require(workflow["blob"] == policy["workflow_blob"]
            and workflow["sha256"] == policy["workflow_sha256"],
            "Trusted workflow bytes disagree with policy")
    commit = dispatch["request_commit"]
    root = commit_tree(data_repo, commit)
    rid = dispatch["request_id"]
    request, raw = leaf(data_repo, commit, REQUEST_ROOT + rid + ".json", MAX_REQUEST)
    try:
        payload = snapshot(json_object(raw))
        require(raw == canonical(payload), "Request must use exact canonical JSON bytes")
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ContractError("Malformed or noncanonical production request") from exc
    validate_payload(payload, rid, policy["profile"])
    records = [request]
    inputs = []
    for item in payload["inputs"]:
        bound, _ = leaf(data_repo, commit, item["path"])
        require(bound["sha256"] == item["sha256"], "Input bytes disagree with declaration")
        inputs.append(bound)
    records.extend(inputs)
    script = None
    if payload["script"] is not None:
        script, _ = leaf(data_repo, commit, payload["script"]["path"])
        require(script["sha256"] == payload["script"]["sha256"],
                "Script bytes disagree with trusted profile")
        records.append(script)
    verify_data_tree(data_repo, root, records)
    key = digest([policy["source_repository_id"], rid.casefold()])
    core = {"schema": PROPOSAL_SCHEMA, "policy": policy, "dispatch": dispatch,
            "request": request, "payload": payload, "script": script, "inputs": inputs,
            "claim_ref": CLAIM_PREFIX + key, "execution_authorized": False}
    return {**core, "proposal_sha256": digest(core)}


def verify_observation(policy: dict, dispatch: dict, expected: str, value: dict) -> None:
    exact(value, {"policy_sha256", "protection_sha256", "data_repository",
                  "data_repository_id", "request_ref", "request_tip", "run", "reviews"},
          "Missing compact independently acquired observation")
    require(value["policy_sha256"] == dispatch["policy_sha256"]
            and value["protection_sha256"] == policy["protection_sha256"]
            and value["data_repository"] == policy["data_repository"]
            and same_id(value["data_repository_id"], policy["data_repository_id"])
            and value["request_ref"] == REQUEST_REF
            and value["request_tip"] == dispatch["request_commit"],
            "Observed route, policy, protection or frozen request mismatch")
    run = value["run"]
    exact(run, {"id", "run_attempt", "workflow_id", "event", "head_branch",
                "head_sha", "path", "status", "conclusion", "repository",
                "head_repository", "actor", "triggering_actor"}, "Malformed run observation")
    require(same_id(run["id"], dispatch["run_id"]) and same_id(run["run_attempt"], 1)
            and same_id(run["workflow_id"], policy["workflow_id"])
            and run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["head_sha"] == policy["source_sha"]
            and run["path"] in (policy["workflow_path"], policy["workflow_path"] + "@refs/heads/main")
            and run["status"] == "in_progress" and run["conclusion"] is None,
            "Wrong or inactive first-attempt run")
    for key in ("repository", "head_repository"):
        repo = run[key]
        exact(repo, {"id", "full_name"}, "Malformed repository observation")
        require(repo["full_name"] == SOURCE_REPOSITORY
                and same_id(repo["id"], SOURCE_REPOSITORY_ID), "Wrong run repository")
    for key in ("actor", "triggering_actor"):
        exact(run[key], {"id"}, "Malformed actor observation")
        require(same_id(run[key]["id"], policy["actor_id"]), "Wrong run actor")
    reviews = value["reviews"]
    require(type(reviews) is list and len(reviews) == 1, "Missing or ambiguous approval history")
    review = reviews[0]
    exact(review, {"state", "comment", "user", "environments"}, "Malformed review observation")
    require(review["state"] == "approved"
            and review["comment"] == ("approve-chatgpt-production sha256:" + expected
                                     + " protection sha256:" + policy["protection_sha256"]),
            "Approval does not match exact proposal and protection")
    exact(review["user"], {"id", "type"}, "Malformed reviewer")
    require(review["user"]["type"] == "User"
            and same_id(review["user"]["id"], policy["reviewer_id"]), "Wrong human reviewer")
    envs = review["environments"]
    require(type(envs) is list and len(envs) == 1, "Ambiguous reviewed environment")
    exact(envs[0], {"id"}, "Malformed reviewed environment")
    require(same_id(envs[0]["id"], policy["claim_environment_id"]), "Wrong claim environment")


def verify_approval_evidence(source_repo: Path, data_repo: Path, *, policy: dict,
                             dispatch: dict, expected_proposal_sha256: str,
                             before: dict, after: dict) -> dict:
    """Match independently supplied evidence; never authorize live execution."""
    before, after = snapshot(before), snapshot(after)
    require(full_hash(expected_proposal_sha256, DIGEST), "Missing independent proposal digest")
    proposal = prepare_proposal(source_repo, data_repo, policy=policy, dispatch=dispatch)
    require(proposal["proposal_sha256"] == expected_proposal_sha256, "Proposal digest mismatch")
    policy, dispatch = proposal["policy"], proposal["dispatch"]
    verify_observation(policy, dispatch, expected_proposal_sha256, before)
    verify_observation(policy, dispatch, expected_proposal_sha256, after)
    require(canonical(before) == canonical(after), "Approval observation changed")
    return {"schema": "dcoir.chatgpt_exec_production_approval_binding.v1",
            "result": "approval_bound_offline", "execution_authorized": False,
            "proposal_sha256": expected_proposal_sha256,
            "protection_sha256": policy["protection_sha256"],
            "policy_sha256": dispatch["policy_sha256"],
            "source_repository_id": policy["source_repository_id"],
            "data_repository_id": policy["data_repository_id"],
            "request_id": dispatch["request_id"], "request_commit": dispatch["request_commit"],
            "run_id": dispatch["run_id"], "run_attempt": 1,
            "reviewer_id": policy["reviewer_id"], "environment_id": policy["claim_environment_id"],
            "claim_ref": proposal["claim_ref"], "observation_sha256": digest(before)}
