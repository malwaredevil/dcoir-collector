#!/usr/bin/env python3
"""Read-only prepare_publication job for the fixed-sentinel canary.

Only a reviewed workflow may supply actual runner context and independent
needs outputs from the protected claim and successful execute jobs. No data
repository token, arbitrary commands, artifact uploads or approval mutations
are used here. On any failure, the workflow must not upload the output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from bind_chatgpt_exec_canary_jobs import require_context, snapshot
from build_chatgpt_exec_canary_publication import build_publication_bundle
from chatgpt_exec_canary_rest import CanaryRest
from download_chatgpt_exec_canary_archive import TOKEN_PATTERN, download_verified_archive
from execute_chatgpt_exec_canary_sentinel import WRITER_ENV, read_input
from resolve_chatgpt_exec_canary_policy import resolve_canary_policy
from validate_chatgpt_exec_canary_archive import MANIFEST_NAME, parent_directories
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_canary_contents import HANDOFF, RESULT, SEED, exact, object_bytes
from validate_chatgpt_exec_github_claim import (
    ContractError, DIGEST, canonical, full_hash, positive_id, read_approval,
)
from validate_chatgpt_report_transition import require

SCHEMA = "dcoir.chatgpt_exec_canary_publication_prepared.v1"
APPROVAL_PREFIX = "approve-chatgpt-report sha256:"


def fresh_output(output_dir: Path) -> None:
    require(not output_dir.exists() and not output_dir.is_symlink()
            and output_dir.parent.is_dir() and not output_dir.parent.is_symlink(),
            "Publication bundle requires a fresh trusted output directory")


def write_bundle(output_dir: Path, bundle: dict[str, bytes]) -> None:
    """Write only fixed, already validated members, with exclusive creation."""
    fresh_output(output_dir)
    try:
        output_dir.mkdir(parents=False, exist_ok=False)
        for name, raw in sorted(bundle.items()):
            path = output_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                require(stream.write(raw) == len(raw), "Incomplete publication bundle write")
    except OSError:
        raise ContractError("Cannot create fresh publication bundle") from None
    verify_written_bundle(output_dir, bundle)


def verify_written_bundle(output_dir: Path, bundle: dict[str, bytes]) -> None:
    try:
        paths = list(output_dir.rglob("*"))
        require(output_dir.is_dir() and not output_dir.is_symlink()
                and all(not p.is_symlink() and (p.is_dir() or p.is_file()) for p in paths),
                "Unexpected publication bundle output type")
        actual = {p.relative_to(output_dir).as_posix():p for p in paths if p.is_file()}
        directories = {p.relative_to(output_dir).as_posix() + "/" for p in paths if p.is_dir()}
        require(set(actual) == set(bundle) and directories == parent_directories(bundle),
                "Unexpected publication bundle output files or directories")
        for name, path in actual.items():
            raw = bundle[name]
            require(path.stat().st_size == len(raw), "Publication bundle output size changed")
            with path.open("rb") as stream:
                require(stream.read(len(raw)+1) == raw, "Publication bundle output bytes changed")
    except OSError:
        raise ContractError("Cannot verify fresh publication bundle") from None


def prepare_publication(*, policy: dict, request: dict, context: dict,
                        report_environment_id: int, expected_uploads: dict,
                        seed_receipt: dict, expected_seed_receipt_sha256: str,
                        expected_handoff_sha256: str, source_api, source_token: str,
                        output_dir: Path, now=None) -> dict:
    """Bind actual first-attempt evidence, acquire archives, and export a proposal."""
    require(not any(name in os.environ for name in WRITER_ENV),
            "Read-only publication preparation must not receive data writer credentials")
    require(isinstance(source_token, str) and bool(TOKEN_PATTERN.fullmatch(source_token)),
            "Missing or malformed source credential")
    policy, request, context, expected_uploads, seed_receipt = map(snapshot, (
        policy, request, context, expected_uploads, seed_receipt))
    require_context(policy, request, "prepare_publication", context,
                    "Unexpected actual publication preparation context")
    require(positive_id(report_environment_id)
            and report_environment_id != policy["environment_id"],
            "Publication environment must be distinct from claim environment")
    require(full_hash(expected_seed_receipt_sha256, DIGEST)
            and hashlib.sha256(canonical(seed_receipt)).hexdigest() == expected_seed_receipt_sha256
            and full_hash(expected_handoff_sha256, DIGEST),
            "Missing or mismatched independently trusted protected-job output digest")
    output_dir = Path(output_dir)
    fresh_output(output_dir)

    def read_evidence():
        actual_policy, actual_report = resolve_canary_policy(
            context, policy["data_repository_id"], source_api, phase="prepare_publication")
        exact(actual_policy, policy, "Trusted canary policy changed")
        require(actual_report == report_environment_id, "Publication environment identity changed")
        binding = read_artifact_binding(
            policy, request, context, expected_uploads, source_api, now=now)
        approval = read_approval(policy, request, source_api)
        return {"artifact_binding": binding, "approval": approval}

    evidence = read_evidence()
    contents = {
        name: download_verified_archive(
            evidence["artifact_binding"]["artifacts"][name], request["request_id"], source_token)
        for name in (SEED, HANDOFF, RESULT)
    }
    bundle = build_publication_bundle(
        policy=policy, request=request, **evidence,
        expected_handoff_sha256=expected_handoff_sha256, contents=contents,
        seed_receipt=seed_receipt, report_environment_id=report_environment_id)
    exact(read_evidence(), evidence, "Publication preparation evidence changed during acquisition")
    write_bundle(output_dir, bundle)
    exact(read_evidence(), evidence, "Publication preparation evidence changed during output")
    verify_written_bundle(output_dir, bundle)
    manifest = object_bytes(bundle[MANIFEST_NAME], compact=True)
    digest = manifest["publication_sha256"]
    return {
        "schema": SCHEMA, "result": "prepared", "file_count": len(bundle),
        "publication_sha256": digest, "report_environment_id": report_environment_id,
        "approval_comment": APPROVAL_PREFIX + digest + " protection sha256:"
                            + evidence["approval"]["protection_sha256"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("policy-file", "request-file", "context-file", "uploads-file",
                 "seed-receipt-file", "expected-seed-receipt-sha256",
                 "expected-handoff-sha256", "output-dir"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--report-environment-id", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        require(not any(name in os.environ for name in WRITER_ENV),
                "Publication preparation must not receive data writer credentials")
        token = os.environ.get("GITHUB_TOKEN", "")
        require(bool(TOKEN_PATTERN.fullmatch(token)), "Missing source read token")
        receipt = prepare_publication(
            policy=read_input(Path(args.policy_file)),
            request=read_input(Path(args.request_file)),
            context=read_input(Path(args.context_file)),
            expected_uploads=read_input(Path(args.uploads_file)),
            seed_receipt=read_input(Path(args.seed_receipt_file)),
            expected_seed_receipt_sha256=args.expected_seed_receipt_sha256,
            expected_handoff_sha256=args.expected_handoff_sha256,
            report_environment_id=args.report_environment_id,
            source_api=CanaryRest("source", token), source_token=token,
            output_dir=Path(args.output_dir),
        )
    except (ContractError, KeyError, TypeError, ValueError, OSError, RecursionError):
        print("Canary publication preparation rejected; do not upload incomplete output.", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
