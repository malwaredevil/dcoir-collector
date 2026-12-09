#!/usr/bin/env python3
"""Execute only the harmless #642 known-answer sentinel after claim readback.

A trusted first-attempt execute job supplies its real runner context and the
successful protected claim job's exact handoff. No command, script, data
writer credential or remote mutation is accepted. Artifact provenance and
once-only job invocation remain requirements of the reviewed workflow.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys

from bind_chatgpt_exec_canary_jobs import snapshot, verify_execution_handoff
from chatgpt_exec_canary_rest import CanaryRest, strict_json
from prepare_chatgpt_exec_canary import OPERATION
from validate_chatgpt_exec_github_claim import ContractError, DIGEST, canonical, full_hash
from validate_chatgpt_report_transition import require

SCHEMA = "dcoir.chatgpt_exec_canary_execution_result.v1"
SENTINEL = "sha256-known-answer-v1"
RESULT_NAME = "execution_result.json"
MAX_INPUT = 32768
WRITER_ENV = ("CANARY_DATA_TOKEN", "DCOIR_CANARY_APP_PRIVATE_KEY")


def run_fixed_sentinel() -> int:
    """One deterministic, in-process SHA-256 known-answer check."""
    return 0 if hashlib.sha256(b"abc").hexdigest() == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    ) else 1


def read_input(path: Path, *, canonical_file=False) -> dict:
    """Read a bounded regular JSON object without duplicate keys."""
    path = Path(path)
    try:
        require(path.is_file() and not path.is_symlink(),
                "Canary input must be a regular file")
        size = path.stat().st_size
        require(0 < size <= MAX_INPUT, "Canary input size is outside bounds")
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT + 1)
        require(len(raw) == size, "Incomplete or changed canary input")
        value = strict_json(raw)
        require(isinstance(value, dict), "Canary input must be a JSON object")
        if canonical_file:
            require(raw == canonical(value) + b"\n", "Canary handoff is not canonical")
        return value
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        raise ContractError("Cannot read bounded canary input") from None


def execute_fixed_sentinel(*, policy: dict, request: dict, context: dict,
                           handoff: dict, expected_handoff_sha256: str,
                           source_api, output_dir: Path) -> dict:
    """Record the sentinel outcome only after stable first-attempt authority."""
    policy, request, context, handoff = map(snapshot, (policy, request, context, handoff))
    require(full_hash(expected_handoff_sha256, DIGEST)
            and hashlib.sha256(canonical(handoff)).hexdigest() == expected_handoff_sha256,
            "Claim handoff differs from the trusted claim-job output digest")
    output_dir = Path(output_dir)
    require(not output_dir.exists() and not output_dir.is_symlink()
            and output_dir.parent.is_dir() and not output_dir.parent.is_symlink(),
            "Execution result requires a fresh trusted output directory")
    binding = verify_execution_handoff(policy, request, context, handoff, source_api)
    # Reserve the output directory before invoking the operation. Never resume
    # or overwrite a previous local outcome, even an incomplete one.
    try:
        output_dir.mkdir(parents=False, exist_ok=False)
    except OSError:
        raise ContractError("Cannot reserve fresh execution result directory") from None
    exit_code = run_fixed_sentinel()
    require(type(exit_code) is int and exit_code in (0, 1),
            "Unexpected fixed-sentinel exit code")
    require(verify_execution_handoff(policy, request, context, handoff, source_api) == binding,
            "Execution authority changed; do not export result")
    require(output_dir.is_dir() and not output_dir.is_symlink()
            and not any(output_dir.iterdir()), "Execution result directory changed")
    result = {
        "schema": SCHEMA, "operation": OPERATION, "sentinel": SENTINEL,
        "request": request, "job_binding": binding["job_binding"],
        "claim_handoff_sha256": binding["claim_handoff_sha256"],
        "result": "success" if exit_code == 0 else "failure", "exit_code": exit_code,
    }
    raw = canonical(result) + b"\n"
    try:
        path = output_dir / RESULT_NAME
        with path.open("xb") as stream:
            require(stream.write(raw) == len(raw), "Incomplete execution result write")
        require(path.read_bytes() == raw and list(output_dir.iterdir()) == [path],
                "Execution result readback mismatch")
    except OSError:
        raise ContractError("Cannot write and read back execution result") from None
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("policy-file", "request-file", "context-file", "handoff-file", "output-dir", "expected-handoff-sha256"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        require(not any(name in os.environ for name in WRITER_ENV),
                "Execution job must not receive data writer credentials")
        source_token = os.environ.get("GITHUB_TOKEN", "")
        require(bool(source_token), "Missing source read token")
        policy = read_input(Path(args.policy_file))
        request = read_input(Path(args.request_file))
        context = read_input(Path(args.context_file))
        handoff = read_input(Path(args.handoff_file), canonical_file=True)
        result = execute_fixed_sentinel(
            policy=policy, request=request, context=context, handoff=handoff,
            expected_handoff_sha256=args.expected_handoff_sha256,
            source_api=CanaryRest("source", source_token), output_dir=Path(args.output_dir),
        )
    except (ContractError, KeyError, TypeError, ValueError, OSError, RecursionError):
        print("Fixed-sentinel authorization, execution or result integrity failed.", file=sys.stderr)
        return 1
    # A verified sentinel failure is a reportable result, not a workflow
    # authorization error. Later protected publication records the outcome.
    print("Fixed-sentinel result recorded: " + result["result"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
