#!/usr/bin/env python3
"""Read back both initial report publications before terminal publication.

The caller supplies the protected claim-job seed receipt and already verified
predecessor contents, bound to the approved publication manifest. This is a
read-only ancestry/byte proof, not a substitute for live claim, artifact or
approval verification. Run it before constructing the first terminal proposal;
a previously advanced same-request scope must be reconciled, not re-executed.
"""
from __future__ import annotations

import copy

from build_chatgpt_exec_canary_publication import validate_seed_receipt
from publish_chatgpt_report_network import binding_for, qualify_canary, require_canary_scope
from validate_chatgpt_exec_canary_archive import member_limits
from validate_chatgpt_exec_canary_contents import SEED
from validate_chatgpt_report_candidate import REPORT_ROOT, git_read, read_commit
from validate_chatgpt_report_transition import (
    PHASES, read_blob, require, require_unchanged_scope, scope_snapshot,
)

SCHEMA = "dcoir.chatgpt_exec_canary_initial_publication.v1"


def verify_initial_publication(transport, policy: dict, request: dict,
                               seed_receipt: dict, verified: dict) -> dict:
    """Prove exact ordered initial commits on the fetched, still-current ref."""
    policy, request, seed_receipt, verified = map(
        copy.deepcopy, (policy, request, seed_receipt, verified))
    binding = binding_for(policy, request, transport)
    request_id = binding["request_id"]
    validate_seed_receipt(seed_receipt, verified)
    seed = verified["seed_files"]
    limits = member_limits(SEED, request_id)
    require(isinstance(seed, dict) and set(seed) == set(limits)
            and all(type(raw) is bytes and 0 < len(raw) <= limits[path]
                    for path, raw in seed.items()),
            "Expected exact verified three-file progress seed")
    expected = {(REPORT_ROOT + path.removeprefix("chatgpt-exec/")).encode("ascii"): raw
                for path, raw in seed.items()}

    transport.check_validation_context()
    repo = transport.repo
    require(git_read(repo, "rev-parse", "--is-bare-repository").strip() == b"true",
            "Initial report readback requires isolated bare object store")
    tip = transport.fetch_tip()
    first, second = seed_receipt["phase_receipts"]
    previous_head = None
    for phase, receipt in zip(PHASES[:2], (first, second)):
        candidate = receipt["candidate_sha"]
        observed_head = receipt["remote_head_sha"]
        parents = read_commit(repo, candidate)
        require(len(parents) == 1, "Initial report commit must have one parent")
        parent = parents[0].decode("ascii")
        if previous_head is not None:
            # The next qualified transition must descend from the first
            # recorded readback, not merely from an equal endpoint subtree.
            require_unchanged_scope(repo, previous_head, parent, request_id)
        qualified = qualify_canary(repo, parent, candidate, parent, candidate, binding)
        require(qualified["phase"] == phase and qualified["phase_result"] == "running",
                "Initial receipt does not identify its exact qualified transition")
        require_unchanged_scope(repo, candidate, observed_head, request_id)
        previous_head = observed_head

    require_unchanged_scope(repo, second["remote_head_sha"], tip, request_id)
    require_canary_scope(repo, tip, binding, PHASES[1])
    snapshot = scope_snapshot(repo, tip, request_id)
    actual = {path: read_blob(repo, snapshot, path) for path in expected}
    require(actual == expected, "Remote initial report differs from the verified seed bytes")
    transport.check_validation_context()
    require(transport.tip() == tip, "Report ref advanced during initial publication readback")
    return {
        "schema": SCHEMA, "binding": binding,
        "initial_candidate_sha": first["candidate_sha"],
        "initial_remote_head_sha": first["remote_head_sha"],
        "seed_candidate_sha": second["candidate_sha"],
        "seed_remote_head_sha": second["remote_head_sha"],
        "remote_head_sha": tip, "phase": PHASES[1],
        "publication_status": "verified",
    }
