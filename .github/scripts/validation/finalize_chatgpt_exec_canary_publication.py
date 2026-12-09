#!/usr/bin/env python3
"""Finalize an exact approved fixed-sentinel publication; never re-execute.

The reviewed workflow must supply actual runner context and independent
protected predecessor outputs. The only writer is the isolated report Git
transport. A failure after a possible push requires readback/reconciliation,
not another claim, request execution, or blind retry of this job.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from bind_chatgpt_exec_canary_jobs import snapshot
from build_chatgpt_exec_canary_publication import verify_publication_bundle
from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV, guard_inherited_git_context
from chatgpt_exec_canary_rest import CanaryRest
from download_chatgpt_exec_canary_archive import TOKEN_PATTERN, download_verified_archive
from execute_chatgpt_exec_canary_sentinel import read_input
from publish_chatgpt_report_network import binding_for, publish_network, require_canary_scope
from resolve_chatgpt_exec_canary_policy import require_destination_protection
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_canary_contents import (
    BUNDLE, HANDOFF, RESULT, SEED, exact, validate_predecessor_contents,
)
from validate_chatgpt_exec_canary_publication_approval import read_publication_approval
from validate_chatgpt_exec_github_claim import DIGEST, canonical, full_hash
from validate_chatgpt_report_candidate import ContractError, REPORT_ROOT
from validate_chatgpt_report_transition import (
    PHASES, read_blob, require, require_unchanged_scope, scope_snapshot,
)
from verify_chatgpt_exec_canary_finalize_authority import read_finalize_authority
from verify_chatgpt_exec_canary_initial_publication import verify_initial_publication

SCHEMA = "dcoir.chatgpt_exec_canary_finalized.v1"


def check_snapshot(transport, commit, binding, phase, files):
    require_canary_scope(transport.repo, commit, binding, phase)
    observed = scope_snapshot(transport.repo, commit, binding["request_id"])
    require(all(read_blob(transport.repo, observed, name.encode("ascii")) == raw
                for name, raw in files.items()),
            "Actual report bytes differ from the approved snapshot")


def finalize_publication(*, policy: dict, request: dict, context: dict,
                         report_environment_id: int, expected_uploads: dict,
                         seed_receipt: dict, expected_seed_receipt_sha256: str,
                         expected_handoff_sha256: str, publication_sha256: str,
                         source_api, source_token: str, data_api, transport,
                         now=None) -> dict:
    """Verify all four artifacts, durable authority and exact terminal commits."""
    policy, request, context, expected_uploads, seed_receipt = map(snapshot, (
        policy, request, context, expected_uploads, seed_receipt))
    require(isinstance(source_token, str) and bool(TOKEN_PATTERN.fullmatch(source_token)),
            "Missing or malformed source credential")
    require(full_hash(expected_seed_receipt_sha256, DIGEST)
            and hashlib.sha256(canonical(seed_receipt)).hexdigest() == expected_seed_receipt_sha256
            and full_hash(expected_handoff_sha256, DIGEST)
            and full_hash(publication_sha256, DIGEST),
            "Missing or mismatched trusted protected-job output digest")
    binding = binding_for(policy, request, transport)
    transport.check_validation_context()
    require(callable(getattr(transport, "create_commit_from_files", None)),
            "Missing isolated snapshot commit builder")

    approval_inputs = dict(policy=policy, request=request, context=context,
                           report_environment_id=report_environment_id,
                           publication_sha256=publication_sha256, source_api=source_api, now=now)
    approvals = read_publication_approval(**approval_inputs)
    protection = approvals["publication_approval"]["protection_sha256"]
    require_destination_protection(policy["data_repository_id"], data_api, protection)

    def read_artifacts():
        return read_artifact_binding(policy, request, context, expected_uploads, source_api, now=now)

    artifact_binding = read_artifacts()
    exact(artifact_binding["job_binding"], approvals["job_binding"],
          "Artifact and approval evidence disagree on the active finalizer")
    downloaded = {name: download_verified_archive(artifact_binding["artifacts"][name],
                        request["request_id"], source_token)
                  for name in (SEED, HANDOFF, RESULT, BUNDLE)}
    bundle = downloaded.pop(BUNDLE)
    inputs = dict(policy=policy, request=request, artifact_binding=artifact_binding,
                  approval=approvals["claim_approval"],
                  expected_handoff_sha256=expected_handoff_sha256, contents=downloaded)
    manifest = verify_publication_bundle(
        bundle=bundle, expected_publication_sha256=publication_sha256,
        report_environment_id=report_environment_id, seed_receipt=seed_receipt, **inputs)
    verified = validate_predecessor_contents(**inputs)
    authority_inputs = dict(**approval_inputs, handoff=verified["claim_handoff"],
                            expected_handoff_sha256=expected_handoff_sha256, data_api=data_api)

    def refresh_authority():
        actual = read_finalize_authority(**authority_inputs)
        exact(actual["authority"], approvals, "Protected finalizer authority changed")
        exact(read_artifacts(), artifact_binding, "Verified artifact binding changed")
        require_destination_protection(policy["data_repository_id"], data_api, protection)
        return actual

    authority = refresh_authority()
    initial = verify_initial_publication(transport, policy, request, seed_receipt, verified)
    observed = initial["remote_head_sha"]
    receipts = []
    outcome = verified["execution_result"]
    for number, phase in zip((3, 4), PHASES[2:]):
        prefix = f"phase-{number}/chatgpt-exec/"
        files = {REPORT_ROOT + path[len(prefix):]: raw
                 for path, raw in bundle.items() if path.startswith(prefix)}
        proposal = transport.create_commit_from_files(observed, request["request_id"], files)

        def authorize(receipt):
            require(receipt.get("phase") == phase and receipt.get("phase_result") == outcome["result"]
                    and receipt.get("binding") == binding and receipt.get("observed_sha") == observed
                    and receipt.get("proposal_sha") == proposal,
                    "Unexpected terminal publication proposal")
            check_snapshot(transport, receipt["candidate_sha"], binding, phase, files)
            exact(refresh_authority(), authority, "Durable claim or finalizer authority changed")
            return True

        receipt = publish_network(transport, policy, request, observed, proposal, authorize)
        require(receipt.get("publication_status") == "verified"
                and receipt.get("phase") == phase and receipt.get("phase_result") == outcome["result"],
                "Terminal report publication was not independently verified")
        receipts.append(receipt)
        observed = receipt["remote_head_sha"]

    # The final marker is prospective until both actual transitions and the
    # final remote bytes have been independently read back.
    transport.check_validation_context()
    tip = transport.fetch_tip()
    require_unchanged_scope(transport.repo, observed, tip, binding["request_id"])
    check_snapshot(transport, tip, binding, PHASES[-1], files)
    exact(refresh_authority(), authority, "Final publication authority changed")
    transport.check_validation_context()
    require(transport.tip() == tip, "Report ref advanced during terminal readback")
    return {
        "schema": SCHEMA, "publication_status": "verified",
        "publication_sha256": manifest["publication_sha256"],
        "execution_result": outcome, "authority": authority,
        "initial_publication": initial, "phase_receipts": receipts, "remote_head_sha": tip,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("policy-file", "request-file", "context-file", "uploads-file",
                 "seed-receipt-file", "expected-seed-receipt-sha256",
                 "expected-handoff-sha256", "publication-sha256"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--report-environment-id", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        source_token = os.environ.get("GITHUB_TOKEN", "")
        data_token = os.environ.get("CANARY_DATA_TOKEN", "")
        require(bool(TOKEN_PATTERN.fullmatch(source_token)) and bool(TOKEN_PATTERN.fullmatch(data_token))
                and source_token != data_token
                and "DCOIR_CANARY_APP_PRIVATE_KEY" not in os.environ,
                "Expected separate source and scoped data credentials, not an App key")
        policy = read_input(Path(args.policy_file))
        guard_inherited_git_context()
        os.environ.update(LOCAL_CONFIG_ENV)
        with CanaryReportGit(policy["data_repository_id"], data_token) as transport:
            result = finalize_publication(
                policy=policy, request=read_input(Path(args.request_file)),
                context=read_input(Path(args.context_file)),
                expected_uploads=read_input(Path(args.uploads_file)),
                seed_receipt=read_input(Path(args.seed_receipt_file)),
                expected_seed_receipt_sha256=args.expected_seed_receipt_sha256,
                expected_handoff_sha256=args.expected_handoff_sha256,
                publication_sha256=args.publication_sha256,
                report_environment_id=args.report_environment_id,
                source_api=CanaryRest("source", source_token), source_token=source_token,
                data_api=CanaryRest("data_read", data_token), transport=transport)
    except (ContractError, KeyError, TypeError, ValueError, OSError, RecursionError):
        print("Canary finalization rejected; reconcile actual report ref without re-executing.",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
