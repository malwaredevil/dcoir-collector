"""Bounded immutable Git-object reads for offline production qualification."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import subprocess

from validate_chatgpt_exec_github_claim import full_hash, git_oid
from validate_chatgpt_report_candidate import ContractError, git_read
from validate_chatgpt_report_transition import require

MAX_BLOB = 16384
MAX_COMMIT = 65536
MAX_SOURCE_TREE = 2 * 1024 * 1024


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


def read_source_tree(repo: Path, oid: str) -> dict:
    try:
        with subprocess.Popen(
            ["git", "--no-replace-objects", "-c", "safe.bareRepository=all",
             "-C", str(repo), "ls-tree", "-r", "-t", "-z", "--full-tree", oid],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            output = process.stdout.read(MAX_SOURCE_TREE + 1)
            if len(output) > MAX_SOURCE_TREE:
                process.kill()
                raise ContractError("Source tree enumeration exceeds byte bound")
            require(process.wait() == 0, "Cannot read required Git tree evidence")
    except OSError as exc:
        raise ContractError("Cannot read required Git tree evidence") from exc
    require(not output or output.endswith(b"\0"), "Incomplete tree evidence")
    entries = {}
    for record in output.split(b"\0")[:-1]:
        fields, separator, path = record.partition(b"\t")
        metadata = tuple(fields.split(b" "))
        require(bool(separator) and bool(path) and len(metadata) == 3 and path not in entries,
                "Malformed or duplicate tree entry")
        entries[path] = metadata
    return entries


def leaf(repo: Path, sha: str, path: str, limit: int = MAX_BLOB) -> tuple[dict, bytes]:
    entry = git_read(repo, "ls-tree", "-z", "--full-tree", sha, "--", path)
    match = re.fullmatch(rb"100644 blob ([0-9a-f]{40})\t([^\x00]+)\x00", entry)
    require(match is not None and match[2] == path.encode("ascii"),
            "Missing or nonregular exact leaf")
    oid = match[1].decode("ascii")
    raw = checked_object(repo, "blob", oid, limit)
    return {"path": path, "blob": oid, "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw)}, raw


def data_leaf(repo: Path, root: str, path: str, limit: int = MAX_BLOB) -> tuple[dict, bytes]:
    oid = root
    parts = path.encode("ascii").split(b"/")
    for index, part in enumerate(parts):
        raw = checked_object(repo, "tree", oid, MAX_BLOB)
        matches = []
        offset = 0
        while offset < len(raw):
            end = raw.find(b"\0", offset)
            require(end >= 0 and end + 21 <= len(raw), "Malformed tree evidence")
            mode, separator, name = raw[offset:end].partition(b" ")
            require(bool(separator) and bool(name), "Malformed tree evidence")
            if name == part:
                matches.append((mode, raw[end + 1:end + 21].hex()))
            offset = end + 21
        expected = b"100644" if index == len(parts) - 1 else b"40000"
        require(len(matches) == 1 and matches[0][0] == expected,
                "Missing or nonregular exact leaf")
        oid = matches[0][1]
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
