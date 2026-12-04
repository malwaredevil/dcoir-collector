#!/usr/bin/env python3
"""Offline Exec request binding and local claim pilot for #642.

Approval and observed context MUST come from a separately trusted caller.
This module checks their binding to Git objects; it does not authenticate
an approver, establish ref provenance, verify live workflow permissions, or
execute requests. The pre-provisioned SQLite ledger is local-only, not a
distributed Actions claim store. Never provision a fresh ledger on retry.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from validate_chatgpt_report_candidate import (
    ContractError, SHA, check_aliases, git_read, read_commit, read_tree, segment_ok,
)
from validate_chatgpt_report_transition import (
    POSITIVE, json_object, parse_timestamp, read_blob, require,
)

REPOSITORY = "malwaredevil/dcoir-collector"
WORKFLOW = ".github/workflows/chatgpt-exec.yml"
SOURCE_REF = "refs/heads/main"
REQUEST_REF = "refs/heads/chatgpt-requests"
REQUEST_ROOT = ".github/chatgpt_staging/exec_requests/"
SCRIPT_ROOT = ".github/chatgpt_staging/exec_scripts/"
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
CONTEXT_KEYS = {
    "repository", "workflow", "event_name", "source_ref", "source_sha",
    "request_ref", "request_id", "request_path", "request_commit",
    "actor", "run_id", "run_attempt",
}
APPROVAL_KEYS = CONTEXT_KEYS | {
    "schema", "approval_id", "approver", "approved_at_utc",
    "request_blob", "request_sha256", "script",
}

LEDGER_DDL = """CREATE TABLE request_claims (
    repository TEXT NOT NULL,
    request_key TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    run_attempt TEXT NOT NULL,
    receipt TEXT NOT NULL,
    PRIMARY KEY (repository, request_key),
    UNIQUE (repository, approval_id),
    UNIQUE (repository, run_id, run_attempt)
)"""


def nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 128


def object_record(repo: Path, tree: dict, path: str) -> tuple[dict, bytes]:
    encoded = path.encode("ascii")
    check_aliases(tree, [encoded])
    data = read_blob(repo, tree, encoded)
    oid = tree[encoded][2].decode("ascii")
    return {"path": path, "blob": oid, "sha256": hashlib.sha256(data).hexdigest()}, data


def validate_approved_request(repo: Path, approval: dict, context: dict) -> dict:
    """Bind independent trusted inputs; never accept request approval flags alone."""
    require(isinstance(approval, dict) and set(approval) == APPROVAL_KEYS,
            "Missing or malformed trusted approval receipt")
    require(isinstance(context, dict) and set(context) == CONTEXT_KEYS,
            "Missing or malformed observed dispatch context")
    require(all(isinstance(value, str) for value in context.values()),
            "Dispatch identity must use canonical strings")
    require(approval["schema"] == "dcoir.chatgpt_exec_approval.v1",
            "Unsupported approval receipt")
    require(all(approval[key] == context[key] for key in CONTEXT_KEYS),
            "Approved identity disagrees with observed dispatch")
    require(context["repository"] == REPOSITORY and context["workflow"] == WORKFLOW
            and context["event_name"] == "workflow_dispatch"
            and context["source_ref"] == SOURCE_REF and context["request_ref"] == REQUEST_REF,
            "Unexpected repository, workflow, event or ref")
    for key in ("run_id", "run_attempt"):
        require(bool(POSITIVE.fullmatch(context[key])), "Invalid run identity")
    for key in ("approval_id", "approver"):
        require(nonblank(approval[key]), "Missing independent approval identity")
    require(nonblank(context["actor"]), "Missing dispatch actor")
    parse_timestamp(approval["approved_at_utc"])
    request = context["request_id"]
    require(segment_ok(request), "Invalid request identity")
    path = REQUEST_ROOT + request + ".json"
    require(context["request_path"] == path, "Request path does not match identity")
    for key in ("source_sha", "request_commit"):
        require(bool(SHA.fullmatch(context[key])), "Expected immutable commit identity")
        read_commit(repo, context[key])
    require(git_read(repo, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
            == context["source_sha"], "Checkout does not match approved source commit")
    tree = read_tree(repo, context["request_commit"])
    record, raw = object_record(repo, tree, path)
    require(isinstance(approval["request_blob"], str)
            and bool(SHA.fullmatch(approval["request_blob"]))
            and isinstance(approval["request_sha256"], str)
            and bool(DIGEST.fullmatch(approval["request_sha256"])),
            "Invalid approved request object identity")
    require(record["blob"] == approval["request_blob"]
            and record["sha256"] == approval["request_sha256"],
            "Request bytes do not match trusted approval")
    payload = json_object(raw)
    require(payload.get("schema") == "dcoir.chatgpt_staging.exec_request.v1"
            and payload.get("request_id") == request
            and payload.get("operator_approved") is True
            and payload.get("approved_at_utc") == approval["approved_at_utc"],
            "Request identity or legacy approval fields disagree")
    # Bind the complete request bytes, including all arguments and options.
    # This pilot intentionally supports one direct script leaf or one command.
    # It does not replace existing shell/argument/privilege validation.
    require(("command" in payload) != ("script_path" in payload),
            "Expected exactly one approved command or script")
    script = None
    if "command" in payload:
        require(isinstance(payload["command"], str) and bool(payload["command"].strip()),
                "Missing approved command")
        require(approval["script"] is None, "Unexpected script approval")
    else:
        script_path = payload["script_path"]
        require(isinstance(script_path, str) and script_path.startswith(SCRIPT_ROOT),
                "Script is outside the approved script directory")
        leaf = script_path[len(SCRIPT_ROOT):]
        require(segment_ok(leaf) and leaf.endswith(".ps1"),
                "Expected a canonical direct PowerShell script leaf")
        script, _ = object_record(repo, tree, script_path)
        require(approval["script"] == script, "Script bytes do not match trusted approval")
    return {
        "schema": "dcoir.chatgpt_exec_request_binding.v1",
        "result": "bound",
        **context,
        "approval_id": approval["approval_id"],
        "approver": approval["approver"],
        "approved_at_utc": approval["approved_at_utc"],
        "request_blob": record["blob"],
        "request_sha256": record["sha256"],
        "script": script,
    }


def open_ledger(path: Path) -> sqlite3.Connection:
    require(path.is_file() and not path.is_symlink(),
            "Trusted local claim ledger is missing or not a regular file")
    db = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=rw",
                         uri=True, timeout=5, isolation_level=None)
    try:
        db.execute("PRAGMA synchronous=FULL")
    except sqlite3.Error:
        db.close()
        raise
    return db


def initialize_local_claim_ledger(path: Path) -> None:
    """Explicit local provisioning only; never reset or reopen as new."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        db = open_ledger(path)
        try:
            db.execute(LEDGER_DDL)
        finally:
            db.close()
    except (OSError, sqlite3.Error) as exc:
        # A partial initialization is not recoverable by automatic reset.
        raise ContractError("Cannot provision fresh local claim ledger") from exc


def authorize_and_claim(repo: Path, ledger: Path, approval: dict, context: dict) -> dict:
    """Validate first, then commit exactly one durable local consumption claim."""
    receipt = validate_approved_request(repo, approval, context)
    claimed = {**receipt, "schema": "dcoir.chatgpt_exec_local_claim.v1", "result": "claimed"}
    try:
        db = open_ledger(ledger)
        try:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall()
            expected_schema = [
                ("index", f"sqlite_autoindex_request_claims_{i}", None)
                for i in range(1, 4)
            ] + [("table", "request_claims", LEDGER_DDL)]
            require(schema == expected_schema, "Local claim ledger schema drift")
            encoded = json.dumps(claimed, sort_keys=True)
            cursor = db.execute(
                "INSERT INTO request_claims VALUES (?, ?, ?, ?, ?, ?)",
                (receipt["repository"], receipt["request_id"].casefold(),
                 receipt["approval_id"], receipt["run_id"], receipt["run_attempt"],
                 encoded),
            )
            require(cursor.rowcount == 1, "Local claim insertion was not recorded")
            stored = db.execute(
                "SELECT receipt FROM request_claims WHERE repository=? AND request_key=?",
                (receipt["repository"], receipt["request_id"].casefold()),
            ).fetchall()
            require(stored == [(encoded,)], "Local claim readback mismatch")
            db.execute("COMMIT")
        finally:
            db.close()
    except (OSError, sqlite3.Error) as exc:
        # Duplicate, contention, missing schema, or uncertain commit all fail
        # closed. Do not retry execution, release the claim, or recreate it.
        raise ContractError("Local claim unavailable or already consumed; reconcile") from exc
    return claimed
