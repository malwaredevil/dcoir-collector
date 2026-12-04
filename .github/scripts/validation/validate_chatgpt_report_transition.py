#!/usr/bin/env python3
"""Prospective report-only transition qualification and read-only remote proof.

The trusted caller supplies the authorized request/event/run binding and both
immutable candidate commits. This does not authorize requests, construct or push
commits, migrate existing workflows, or grant access to the report branch.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import subprocess
import sys

from validate_chatgpt_report_candidate import (
    ContractError, REPORT_ROOT, SHA, TARGET_REF, folded_parts, git_read,
    read_commit, read_tree, segment_ok, validate_candidate,
)

PHASES = ("request-resolved", "running-harness", "harness-finished", "final-readback-commit")
HISTORY = "progress_history.jsonl"
MARKER = "latest_progress_marker.json"
FINAL = "final_readback_marker.json"
REPORT = "workflow_report.md"
MAX_BLOB = 1024 * 1024
MAX_ADVANCES = 128
POSITIVE = re.compile(r"[1-9][0-9]{0,19}\Z")


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ContractError(message)


def scope_snapshot(repo: Path, commit: str, request_id: str) -> dict:
    """Capture the whole request subtree, including aliases and ancestor collisions."""
    canonical = (REPORT_ROOT + request_id).encode("ascii").split(b"/")
    scope = folded_parts(b"/".join(canonical))
    result = {}
    for path, entry in read_tree(repo, commit).items():
        folded = folded_parts(path)
        if folded[:len(scope)] == scope:
            result[path] = entry
        elif folded == scope[:len(folded)] and len(folded) < len(scope):
            if path.split(b"/") != canonical[:len(folded)] or entry[:2] != (b"040000", b"tree"):
                result[path] = entry
    return result


def require_unchanged_scope(repo: Path, observed: str, tip: str, request_id: str) -> None:
    """Inspect every intervening commit, not just endpoint equality (ABA safe)."""
    read_commit(repo, observed)
    expected = scope_snapshot(repo, observed, request_id)
    current = tip
    for _ in range(MAX_ADVANCES + 1):
        parents = read_commit(repo, current)
        if current == observed:
            return
        require(scope_snapshot(repo, current, request_id) == expected,
                "Unobserved change to request scope; reconcile before retry")
        require(len(parents) == 1, "Report ref is not a continuous single-parent history")
        current = parents[0].decode("ascii")
    raise ContractError("Cannot establish report ancestry within bounded history")


def unique_keys(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON object key in progress evidence")
        result[key] = value
    return result


def reject_constant(value: str):
    raise ContractError("Nonstandard JSON constant in progress evidence")


def json_object(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys,
                           parse_constant=reject_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ContractError("Malformed progress JSON") from exc
    require(isinstance(value, dict), "Progress record is not a JSON object")
    return value


def read_blob(repo: Path, snapshot: dict, path: bytes) -> bytes:
    entry = snapshot.get(path)
    require(entry is not None and entry[:2] == (b"100644", b"blob"),
            "Missing or nonregular required report evidence")
    oid = entry[2].decode("ascii")
    require(bool(SHA.fullmatch(oid)), "Invalid blob identity")
    size = int(git_read(repo, "cat-file", "-s", oid))
    require(0 < size <= MAX_BLOB, "Required report evidence exceeds size bound or is empty")
    data = git_read(repo, "cat-file", "blob", oid)
    require(len(data) == size, "Incomplete blob read")
    return data


def validate_binding(repo: Path, binding: dict) -> None:
    require(segment_ok(binding["request_id"]), "Invalid request ID")
    require(bool(SHA.fullmatch(binding["github_sha"])), "Expected full event SHA")
    for key in ("github_run_id", "github_run_attempt"):
        require(bool(POSITIVE.fullmatch(binding[key])), "Expected canonical positive run identity")
    ref = binding["github_ref"]
    require(ref.startswith("refs/heads/"), "Event ref must name an authorized branch")
    git_read(repo, "check-ref-format", ref)


def expected_identity(binding: dict) -> dict:
    return {**binding, "workflow": "chatgpt-exec",
            "request_path": f".github/chatgpt_staging/exec_requests/{binding['request_id']}.json"}


def matches(record: dict, expected: dict, description: str) -> None:
    require(all(key in record and record[key] == value for key, value in expected.items()), description)


def parse_timestamp(value: object) -> dt.datetime:
    require(isinstance(value, str), "Missing progress timestamp")
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ContractError("Noncanonical progress timestamp") from exc
    require(parsed.strftime("%Y-%m-%dT%H:%M:%SZ") == value, "Noncanonical progress timestamp")
    return parsed


def read_history(repo: Path, snapshot: dict, prefix: bytes, binding: dict) -> tuple[bytes, list]:
    data = read_blob(repo, snapshot, prefix + HISTORY.encode("ascii"))
    require(data.endswith(b"\n"), "Unterminated progress history")
    rows = [json_object(line) for line in data.splitlines()]
    require(1 <= len(rows) <= len(PHASES), "Unexpected number of progress records")
    previous = None
    for index, row in enumerate(rows):
        matches(row, expected_identity(binding), "Progress history binding mismatch")
        require(row.get("phase") == PHASES[index], "Missing, duplicate or reordered phase")
        status = row.get("result")
        if index < 2:
            require(status == "running" and row.get("exit_code") == "",
                    "Early progress cannot be terminal")
        else:
            code = row.get("exit_code")
            require(isinstance(code, str) and bool(re.fullmatch(r"(?:0|-?[1-9][0-9]{0,19})", code)),
                    "Terminal progress requires a canonical exit code")
            require(status == ("success" if code == "0" else "failure"),
                    "Terminal result disagrees with exit code")
            if index == 3:
                matches(row, {k: rows[2][k] for k in ("result", "exit_code", "artifact_name")},
                        "Final readback disagrees with harness outcome")
        require(isinstance(row.get("artifact_name"), str), "Invalid artifact name")
        stamp = parse_timestamp(row.get("timestamp_utc"))
        require(previous is None or stamp >= previous, "Progress timestamp regressed")
        previous = stamp
    return data, rows


def read_report_fields(raw: bytes) -> dict:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ContractError("Invalid UTF-8 report") from exc
    lines = text.splitlines()
    require(lines.count("## Result") == 1 and lines.count("## Report routing") == 1,
            "Missing or ambiguous report result section")
    start = lines.index("## Result")
    end = lines.index("## Report routing")
    require(start < end, "Malformed report result section")
    fields = {}
    for line in lines[start + 1:end]:
        if line.startswith("- "):
            key, separator, value = line[2:].partition(": ")
            if not separator:
                continue
            require(key not in fields, "Duplicate polling field")
            fields[key] = value
    # The existing PowerShell poller searches the entire document for the
    # first result/phase line. Do not let a message or appendix impersonate
    # authoritative metadata. The final producer repeats its exact run
    # identity in a separate section; allow that specific legacy layout.
    protected = set(fields) | {"exit_code", "artifact_name"}
    run_fields = {"github_run_id", "github_run_attempt", "github_sha",
                  "github_ref", "workflow_run_url"}
    repeated = set()
    section = ""
    for index, line in enumerate(lines):
        if line.startswith("## "):
            section = line
        if start < index < end or not line.startswith("- "):
            continue
        key, separator, value = line[2:].partition(": ")
        if not separator or key not in protected:
            continue
        require(
            index > end and section == "## GitHub Actions run"
            and fields.get("phase") == PHASES[-1]
            and lines.count(section) == 1
            and key in run_fields and key not in repeated
            and fields.get(key) == value,
            "Polling metadata outside authoritative result section",
        )
        repeated.add(key)
    return fields


def validate_snapshot(repo: Path, snapshot: dict, binding: dict) -> tuple[bytes, list]:
    if not snapshot:
        return b"", []
    prefix = (REPORT_ROOT + binding["request_id"] + "/").encode("ascii")
    data, rows = read_history(repo, snapshot, prefix, binding)
    row = rows[-1]
    expected = {**expected_identity(binding),
                **{k: row[k] for k in ("phase", "result", "exit_code", "artifact_name")}}
    marker = json_object(read_blob(repo, snapshot, prefix + MARKER.encode("ascii")))
    matches(marker, {**expected, "schema": "dcoir.chatgpt_staging.latest_progress_marker.v1",
                     "updated_utc": row["timestamp_utc"]}, "Latest marker disagrees with progress history")
    fields = read_report_fields(read_blob(repo, snapshot, prefix + REPORT.encode("ascii")))
    polling = {k: v for k, v in expected.items() if k not in ("exit_code", "artifact_name") or v}
    matches(fields, {**polling, "report_updated_utc": row["timestamp_utc"]},
            "Polling report disagrees with progress history")
    for key in ("exit_code", "artifact_name"):
        require(fields.get(key, "") == expected[key], "Polling report has unexpected terminal metadata")
    final_path = prefix + FINAL.encode("ascii")
    if len(rows) == len(PHASES):
        final = json_object(read_blob(repo, snapshot, final_path))
        matches(final, {**binding, "schema": "dcoir.chatgpt_staging.exec_final_readback_marker.v2",
                        **{k: row[k] for k in ("result", "exit_code", "artifact_name")}},
                "Final marker disagrees with progress history")
    else:
        require(final_path not in snapshot, "Final marker appeared before final phase")
    return data, rows


def qualify(repo: Path, observed: str, proposal: str, base: str, candidate: str,
            target_ref: str, binding: dict) -> dict:
    validate_binding(repo, binding)
    request_id = binding["request_id"]
    validate_candidate(repo, observed, proposal, target_ref, request_id)
    receipt = validate_candidate(repo, base, candidate, target_ref, request_id)
    require_unchanged_scope(repo, observed, base, request_id)
    before = scope_snapshot(repo, observed, request_id)
    after = scope_snapshot(repo, proposal, request_id)
    require(after == scope_snapshot(repo, candidate, request_id),
            "Rebased candidate does not preserve the exact proposed report subtree")
    old_data, old_rows = validate_snapshot(repo, before, binding)
    new_data, new_rows = validate_snapshot(repo, after, binding)
    require(new_data.startswith(old_data) and len(new_rows) == len(old_rows) + 1,
            "Progress history must append exactly one record without rewriting prior bytes")
    return {**receipt, "schema": "dcoir.chatgpt_report_transition.v1",
            "observed_sha": observed, "proposal_sha": proposal, "binding": binding,
            "phase": new_rows[-1]["phase"], "phase_result": new_rows[-1]["result"],
            "publication_status": "not_verified"}


def remote_tip(repo: Path) -> str:
    """Read only the fixed destination on the caller's trusted origin."""
    try:
        raw = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), "ls-remote",
             "--exit-code", "--refs", "origin", TARGET_REF],
            capture_output=True, check=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContractError("Cannot read remote report ref") from exc
    match = re.fullmatch(rb"([0-9a-f]{40})\trefs/heads/chatgpt-reports\r?\n", raw)
    require(match is not None, "Ambiguous remote report ref evidence")
    return match.group(1).decode("ascii")


def verify_remote(repo: Path, candidate: str, binding: dict) -> str:
    """Fetch immutable remote evidence without modifying remote or local refs."""
    tip = remote_tip(repo)
    try:
        subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), "fetch", "--no-tags",
             "--no-recurse-submodules", "--no-write-fetch-head", "--refmap=",
             "origin", tip], capture_output=True, check=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContractError("Cannot fetch exact remote report commit") from exc
    require_unchanged_scope(repo, candidate, tip, binding["request_id"])
    require(remote_tip(repo) == tip, "Remote report ref advanced during readback; retry")
    return tip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("qualify", "readback"))
    parser.add_argument("--repo-root", type=Path, required=True)
    for name in ("observed", "proposal", "base", "candidate", "target-ref",
                 "request-id", "run-id", "run-attempt", "event-sha", "event-ref"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    binding = {"request_id": args.request_id, "github_run_id": args.run_id,
               "github_run_attempt": args.run_attempt, "github_sha": args.event_sha,
               "github_ref": args.event_ref}
    try:
        receipt = qualify(args.repo_root, args.observed, args.proposal, args.base,
                          args.candidate, args.target_ref, binding)
        if args.mode == "readback":
            tip = verify_remote(args.repo_root, args.candidate, binding)
            receipt.update(publication_status="verified", remote_head_sha=tip)
    except (ContractError, ValueError, UnicodeError, KeyError) as exc:
        print(f"Report transition rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
