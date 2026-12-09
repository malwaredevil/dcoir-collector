#!/usr/bin/env python3
"""Offline candidate-tree guard for #642's prospective Exec report-only lane.

This is not a publisher or authorization service. A trusted caller must bind
request/run/source identity, fetch the destination, preserve report history,
publish without force, and verify remote readback. This guard only proves the
supplied immutable candidate is one report-only child of the supplied base.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

TARGET_REF = "refs/heads/chatgpt-reports"
REPORT_ROOT = ".github/chatgpt_staging/status_reports/chatgpt-exec/"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
DATA_SUFFIXES = {".md", ".json", ".jsonl", ".txt"}
RESERVED = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}


class ContractError(ValueError):
    """Candidate does not satisfy the report-only publication contract."""


def segment_ok(value: str) -> bool:
    return bool(
        SEGMENT.fullmatch(value)
        and not value.endswith(".")
        and value.split(".", 1)[0].lower() not in RESERVED
    )


def git_read(repo: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-c", "safe.bareRepository=all",
             "-C", str(repo), *args],
            check=True, capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ContractError("Cannot read required Git object evidence") from exc
    return result.stdout


def read_commit(repo: Path, oid: str) -> list[bytes]:
    if not SHA.fullmatch(oid):
        raise ContractError("Commit identity must be a full lowercase SHA-1")
    if git_read(repo, "cat-file", "-t", oid).strip() != b"commit":
        raise ContractError("Expected a commit object, not a ref or tag")
    data = git_read(repo, "cat-file", "commit", oid)
    headers, separator, _ = data.partition(b"\n\n")
    if not separator:
        raise ContractError("Malformed commit header")
    return [line[7:] for line in headers.splitlines() if line.startswith(b"parent ")]


def read_tree(repo: Path, oid: str) -> dict[bytes, tuple[bytes, bytes, bytes]]:
    output = git_read(repo, "ls-tree", "-r", "-t", "-z", "--full-tree", oid)
    if output and not output.endswith(b"\0"):
        raise ContractError("Incomplete tree evidence")
    entries = {}
    for record in output.split(b"\0")[:-1]:
        fields, separator, path = record.partition(b"\t")
        metadata = tuple(fields.split(b" "))
        if not separator or not path or len(metadata) != 3 or path in entries:
            raise ContractError("Malformed or duplicate tree entry")
        entries[path] = metadata
    return entries


def folded_parts(path: bytes) -> tuple[str, ...]:
    # Compare portable Windows-style aliases without checking out untrusted trees.
    return tuple(
        part.rstrip(" .").casefold()
        for part in path.decode("utf-8", errors="surrogateescape").replace("\\", "/").split("/")
    )


def check_aliases(tree: dict, changed: list[bytes]) -> None:
    # Each changed leaf and its directory components must have a unique
    # spelling across the complete candidate tree, including unchanged entries.
    spellings = {}
    for path in tree:
        parts = path.split(b"/")
        folded = folded_parts(path)
        for length in range(1, len(parts) + 1):
            key = folded[:length]
            spelling = tuple(parts[:length])
            previous = spellings.get(key)
            if previous is None:
                spellings[key] = spelling
            elif previous != spelling:
                spellings[key] = ()
    for path in changed:
        folded = folded_parts(path)
        for length in range(1, len(folded) + 1):
            if spellings.get(folded[:length]) == ():
                raise ContractError("Candidate introduces or uses ambiguous path spelling")


def validate_candidate(
    repo: Path, base: str, candidate: str, target_ref: str, request_id: str,
) -> dict:
    if target_ref != TARGET_REF:
        raise ContractError("Destination is not the fixed report-only ref")
    if not segment_ok(request_id):
        raise ContractError("Request ID is not a portable canonical segment")
    read_commit(repo, base)
    if read_commit(repo, candidate) != [base.encode("ascii")]:
        raise ContractError("Candidate must have the exact base as its only parent")
    before = read_tree(repo, base)
    after = read_tree(repo, candidate)
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    if not changed:
        raise ContractError("No report changes to qualify")
    prefix = f"{REPORT_ROOT}{request_id}/"
    approved = []
    changed_leaves = []
    changed_trees = []
    for path in changed:
        entry = after.get(path)
        previous = before.get(path)
        old_tree = previous is not None and previous[:2] == (b"040000", b"tree")
        new_tree = entry is not None and entry[:2] == (b"040000", b"tree")
        if old_tree or new_tree:
            if not new_tree or (previous is not None and not old_tree):
                raise ContractError("Cannot remove a tree or replace an entry with a tree")
            changed_trees.append(path)
            continue
        try:
            name = path.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ContractError("Nonportable changed path") from exc
        if not name.startswith(prefix) or len(name) > 240:
            raise ContractError("Changed path is outside the authorized report scope")
        leaf = name[len(prefix):]
        if not segment_ok(leaf) or Path(leaf).suffix not in DATA_SUFFIXES:
            raise ContractError("Changed file is not an allowed direct data leaf")
        if entry is None or entry[:2] != (b"100644", b"blob"):
            raise ContractError("Only added or modified regular nonexecutable blobs are allowed")
        if previous is not None and previous[:2] != (b"100644", b"blob"):
            raise ContractError("Cannot replace a nonregular or executable entry")
        approved.append(name)
        changed_leaves.append(path)
    if not changed_leaves:
        raise ContractError("No report data changes to qualify")
    allowed_ancestors = {
        b"/".join(path.split(b"/")[:length])
        for path in changed_leaves
        for length in range(1, len(path.split(b"/")))
    }
    # A leaf-only walk hides empty tree mutations. Require every changed tree
    # to be an ancestor of an actual authorized changed data leaf.
    if any(path not in allowed_ancestors for path in changed_trees):
        raise ContractError("Unrelated directory change in report candidate")
    check_aliases(after, changed)
    return {
        "schema": "dcoir.chatgpt_report_candidate.v1",
        "result": "pass",
        "base_sha": base,
        "candidate_sha": candidate,
        "target_ref": target_ref,
        "request_id": request_id,
        "changed_paths": approved,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--target-ref", required=True)
    parser.add_argument("--request-id", required=True)
    args = parser.parse_args()
    try:
        receipt = validate_candidate(
            args.repo_root, args.base, args.candidate, args.target_ref, args.request_id,
        )
    except ContractError as exc:
        print(f"Report candidate rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
