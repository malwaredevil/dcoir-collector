#!/usr/bin/env python3
"""Qualified network report publication for the isolated #642 canary.

The protected publisher supplies a trusted transport, immutable prepared
request, exact proposal commit and phase-specific authority callback. The
callback must independently authenticate the live run, claim and applicable
operator approval; a caller-supplied flag is not an authorization service.
No workflow dispatch, credential issuance or request execution occurs here.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path

from prepare_chatgpt_exec_canary import DATA_REPOSITORY, WORKFLOW, request_bytes
from validate_chatgpt_exec_github_claim import git_oid, validate_prepared
from validate_chatgpt_report_candidate import ContractError, REPORT_ROOT, TARGET_REF, git_read, read_commit
from validate_chatgpt_report_transition import (
    FINAL, HISTORY, MARKER, REPORT, MAX_ADVANCES, PHASES,
    qualify, require, require_unchanged_scope, scope_snapshot,
)
from publish_chatgpt_report_local import rebuild_candidate

MAX_ATTEMPTS = 3


def binding_for(policy: dict, request: dict, transport) -> dict:
    validate_prepared(policy, request)
    require(policy["workflow_path"] == WORKFLOW
            and policy["data_repository"] == DATA_REPOSITORY
            and policy["data_repository_id"] == transport.data_repository_id
            and request["script"] is None,
            "Unexpected canary publication authority")
    raw = request_bytes(request["request_id"])
    require(request["request_blob"] == git_oid("blob", raw)
            and request["request_sha256"] == hashlib.sha256(raw).hexdigest(),
            "Publication request does not match the fixed synthetic payload")
    return {
        "request_id": request["request_id"],
        "github_run_id": str(request["run_id"]),
        "github_run_attempt": "1",
        "github_sha": policy["source_sha"],
        "github_ref": "refs/heads/main",
    }


def require_canary_scope(repo: Path, commit: str, binding: dict, phase: str) -> None:
    root = (REPORT_ROOT + binding["request_id"]).encode("ascii")
    leaves = {HISTORY, MARKER, REPORT}
    if phase == PHASES[-1]:
        leaves.add(FINAL)
    snapshot = scope_snapshot(repo, commit, binding["request_id"])
    require(set(snapshot) == {root} | {root + b"/" + name.encode("ascii") for name in leaves}
            and snapshot[root][:2] == (b"040000", b"tree"),
            "Canary publication must contain exactly the required data leaves")
    require(all(snapshot[root + b"/" + name.encode("ascii")][:2] == (b"100644", b"blob")
                for name in leaves), "Canary report contains a nonregular data leaf")


def qualify_canary(repo, observed, proposal, base, candidate, binding):
    receipt = qualify(repo, observed, proposal, base, candidate, TARGET_REF, binding)
    require_canary_scope(repo, candidate, binding, receipt["phase"])
    return receipt


def find_existing(repo, observed, proposal, tip, binding) -> dict | None:
    request = binding["request_id"]
    desired = scope_snapshot(repo, proposal, request)
    if scope_snapshot(repo, tip, request) != desired:
        return None
    current = tip
    for _ in range(MAX_ADVANCES + 1):
        require(current != observed, "Proposal is not a new qualified transition")
        parents = read_commit(repo, current)
        require(len(parents) == 1, "Cannot reconcile nonlinear publication history")
        parent = parents[0].decode("ascii")
        if scope_snapshot(repo, parent, request) != desired:
            return qualify_canary(repo, observed, proposal, parent, current, binding)
        current = parent
    raise ContractError("Cannot reconcile existing report within bounded history")


def verify_publication(transport, receipt, authorize, disposition):
    repo = transport.repo
    transport.check_validation_context()
    tip = transport.fetch_tip()
    require_unchanged_scope(repo, receipt["candidate_sha"], tip,
                            receipt["binding"]["request_id"])
    # Repeat authority checks after observing the actual publication. A failed
    # final check denies a success receipt even if the ref really advanced.
    require(authorize(copy.deepcopy(receipt)) is True, "Publication authority unverified")
    transport.check_validation_context()
    require(transport.tip() == tip, "Destination advanced during final publication readback")
    return {**receipt, "publication_status": "verified",
            "publication_disposition": disposition, "remote_head_sha": tip}


def publish_network(transport, policy: dict, request: dict, observed: str,
                    proposal: str, authorize) -> dict:
    """Publish a qualified immutable proposal, with bounded reconciliation.

    The transport is a trusted dependency; live callers use CanaryReportGit.
    The callback receives the exact transition receipt, including binding,
    original proposal and actual candidate. A rebase must preserve the
    original scope and must be reauthorized before a new push.
    """
    binding = binding_for(policy, request, transport)
    require(callable(authorize), "Missing trusted publication authority checker")
    repo = transport.repo
    transport.check_validation_context()
    require(git_read(repo, "rev-parse", "--is-bare-repository").strip() == b"true",
            "Network publication requires an isolated bare object store")
    qualify_canary(repo, observed, proposal, observed, proposal, binding)
    for _ in range(MAX_ATTEMPTS):
        transport.check_validation_context()
        base = transport.fetch_tip()
        existing = find_existing(repo, observed, proposal, base, binding)
        if existing is not None:
            require(authorize(copy.deepcopy(existing)) is True, "Publication authority unverified")
            return verify_publication(transport, existing, authorize, "already_published")
        candidate = rebuild_candidate(repo, observed, proposal, base, binding)
        receipt = qualify_canary(repo, observed, proposal, base, candidate, binding)
        require(authorize(copy.deepcopy(receipt)) is True, "Publication authority unverified")
        if transport.tip() != base:
            continue
        try:
            transport.push(candidate, base)
        except ContractError:
            # Unknown or failed mutation may have succeeded. Do not retry
            # until exact remote readback establishes a safe disposition.
            tip = transport.fetch_tip()
            existing = find_existing(repo, observed, proposal, tip, binding)
            if existing is not None:
                require(authorize(copy.deepcopy(existing)) is True, "Publication authority unverified")
                return verify_publication(transport, existing, authorize, "already_published")
            require(tip != base, "Push failed without an independently observed advance")
            require_unchanged_scope(repo, observed, tip, binding["request_id"])
            continue
        return verify_publication(transport, receipt, authorize, "published")
    raise ContractError("Publication attempts exhausted; reconcile destination")
