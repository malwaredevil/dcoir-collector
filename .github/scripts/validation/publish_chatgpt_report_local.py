#!/usr/bin/env python3
"""Local-only report publication pilot for issue #642.

Requires an explicitly supplied, protected local bare origin and immutable
caller-approved proposal. No live workflow integration or authorization claim.
Never checks out a report commit, stages the caller's worktree, or force-pushes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from validate_chatgpt_report_candidate import (
    ContractError, TARGET_REF, SHA, git_read, read_commit, read_tree,
)
from validate_chatgpt_report_transition import (
    MAX_ADVANCES, qualify, require, require_unchanged_scope, scope_snapshot,
)

MAX_ATTEMPTS = 3
GIT_CONTEXT = {
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS",
    "GIT_NAMESPACE", "GIT_QUARANTINE_PATH", "GIT_REPLACE_REF_BASE",
    "GIT_ALLOW_PROTOCOL", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
}


def git_run(repo: Path, *args: str, env: dict | None = None) -> bytes:
    env = dict(os.environ if env is None else env, GIT_ALLOW_PROTOCOL="file")
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "-c", "safe.bareRepository=all", "-C", str(repo),
             "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
             *args],
            capture_output=True, check=True, timeout=30, env=env,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContractError("Local publication Git operation failed") from exc


def guard_context(repo: Path, remote: Path) -> None:
    require(not GIT_CONTEXT.intersection(os.environ), "Inherited Git context override")
    remote = remote.resolve(strict=True)
    require(remote.is_dir(), "Expected an explicit local bare repository")
    require(git_run(remote, "rev-parse", "--is-bare-repository").strip() == b"true",
            "Destination is not a bare repository")
    for args in (("remote", "get-url", "--all", "origin"),
                 ("remote", "get-url", "--push", "--all", "origin")):
        urls = git_run(repo, *args).decode("utf-8").splitlines()
        require(len(urls) == 1, "Expected exactly one origin URL")
        path = Path(urls[0])
        require(path.is_absolute() and path.resolve() == remote,
                "Origin does not match the authorized local destination")
    try:
        overrides = subprocess.run(
            ["git", "-C", str(repo), "config", "--name-only", "--get-regexp",
             r"^remote[.]origin[.](receivepack|uploadpack|vcs)$"],
            capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContractError("Cannot inspect origin transport configuration") from exc
    require(overrides.returncode == 1 and not overrides.stdout,
            "Custom origin transport or unreadable transport configuration")
    for key in ("receive.denyNonFastForwards", "receive.denyDeletes"):
        require(git_run(remote, "config", "--bool", "--get", key).strip() == b"true",
                "Local report destination lacks required monotonic protection")
    require(git_read(repo, "rev-parse", "--is-inside-work-tree").strip() == b"true",
            "Expected an isolated worktree")
    require(not git_read(repo, "diff", "--cached", "--no-ext-diff",
                         "--name-only", "-z", "HEAD", "--"),
            "Refusing publication with unrelated staged changes")


def remote_tip(repo: Path) -> str:
    lines = git_run(repo, "ls-remote", "--exit-code", "--refs", "origin", TARGET_REF).splitlines()
    require(len(lines) == 1, "Ambiguous local destination evidence")
    oid, separator, ref = lines[0].partition(b"\t")
    require(bool(separator) and ref == TARGET_REF.encode("ascii")
            and bool(SHA.fullmatch(oid.decode("ascii"))), "Invalid local destination identity")
    return oid.decode("ascii")


def fetch_tip(repo: Path) -> str:
    tip = remote_tip(repo)
    git_run(repo, "fetch", "--no-tags", "--no-recurse-submodules",
            "--no-prune", "--no-prune-tags", "--no-write-fetch-head",
            "--refmap=", "origin", tip)
    return tip


def verify_remote(repo: Path, candidate: str, binding: dict) -> str:
    # Use the same file-only transport for all local reads and writes.
    tip = fetch_tip(repo)
    require_unchanged_scope(repo, candidate, tip, binding["request_id"])
    require(remote_tip(repo) == tip, "Destination changed during local readback")
    return tip


def rebuild_candidate(repo: Path, observed: str, proposal: str, base: str,
                      binding: dict) -> str:
    """Rebuild only the originally qualified blob changes in a temporary index."""
    original = qualify(repo, observed, proposal, observed, proposal, TARGET_REF, binding)
    require_unchanged_scope(repo, observed, base, binding["request_id"])
    if base == observed:
        return proposal
    approved = read_tree(repo, proposal)
    with tempfile.TemporaryDirectory(prefix="report-publish-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git_run(repo, "read-tree", base, env=env)
        for path in original["changed_paths"]:
            mode, kind, oid = approved[path.encode("ascii")]
            require((mode, kind) == (b"100644", b"blob"), "Unapproved blob mode")
            git_run(repo, "update-index", "--add", "--cacheinfo",
                    f"100644,{oid.decode('ascii')},{path}", env=env)
        tree = git_run(repo, "write-tree", env=env).decode("ascii").strip()
        require(bool(SHA.fullmatch(tree)), "Missing candidate tree identity")
        candidate = git_run(repo, "-c", "commit.gpgsign=false",
                            "commit-tree", tree, "-p", base,
                            "-m", "Publish qualified ChatGPT Exec report", env=env).decode("ascii").strip()
    qualify(repo, observed, proposal, base, candidate, TARGET_REF, binding)
    return candidate


def existing_publication(repo: Path, observed: str, proposal: str, tip: str,
                         binding: dict) -> dict | None:
    """Find a qualified already-published transition, not just equal endpoints."""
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
            receipt = qualify(repo, observed, proposal, parent, current, TARGET_REF, binding)
            receipt.update(publication_status="verified",
                           publication_disposition="already_published",
                           remote_head_sha=verify_remote(repo, current, binding))
            return receipt
        current = parent
    raise ContractError("Cannot reconcile existing publication within bounded history")


def push_candidate(repo: Path, candidate: str) -> None:
    """Only this single refspec; no force, tags, mirror, submodule or hook pushes."""
    require(bool(SHA.fullmatch(candidate)), "Invalid candidate commit identity")
    git_run(repo, "-c", "remote.origin.mirror=false", "-c", "push.followTags=false",
            "push", "--porcelain", "--no-verify", "--no-follow-tags",
            "--recurse-submodules=no", "origin", f"{candidate}:{TARGET_REF}")


def publish(repo: Path, remote: Path, observed: str, proposal: str, binding: dict) -> dict:
    guard_context(repo, remote)
    qualify(repo, observed, proposal, observed, proposal, TARGET_REF, binding)
    for _ in range(MAX_ATTEMPTS):
        guard_context(repo, remote)
        base = fetch_tip(repo)
        existing = existing_publication(repo, observed, proposal, base, binding)
        if existing is not None:
            return existing
        candidate = rebuild_candidate(repo, observed, proposal, base, binding)
        receipt = qualify(repo, observed, proposal, base, candidate, TARGET_REF, binding)
        guard_context(repo, remote)
        # Re-read before push. If another writer advanced, reconstruct rather
        # than attempting to overwrite a newer ref.
        if remote_tip(repo) != base:
            continue
        try:
            push_candidate(repo, candidate)
        except ContractError:
            # A failed command might have published successfully. Reconcile
            # the actual destination before any retry, never blindly repush.
            tip = fetch_tip(repo)
            existing = existing_publication(repo, observed, proposal, tip, binding)
            if existing is not None:
                return existing
            require(tip != base, "Push failed without an independently observed advance")
            require_unchanged_scope(repo, observed, tip, binding["request_id"])
            continue
        receipt.update(publication_status="verified",
                       publication_disposition="published",
                       remote_head_sha=verify_remote(repo, candidate, binding))
        return receipt
    raise ContractError("Publication attempts exhausted; reconcile destination")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--local-remote", type=Path, required=True)
    for name in ("observed", "proposal", "request-id", "run-id", "run-attempt",
                 "event-sha", "event-ref"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--best-effort", action="store_true",
                        help="Return zero on a structured non-success receipt")
    args = parser.parse_args()
    binding = {"request_id": args.request_id, "github_run_id": args.run_id,
               "github_run_attempt": args.run_attempt, "github_sha": args.event_sha,
               "github_ref": args.event_ref}
    try:
        receipt = publish(args.repo_root, args.local_remote, args.observed,
                          args.proposal, binding)
    except (ContractError, OSError, ValueError, UnicodeError, KeyError) as exc:
        print(f"Local report publication not verified: {exc}", file=sys.stderr)
        print(json.dumps({"schema": "dcoir.chatgpt_report_publication.v1",
                          "result": "not_verified", "publication_status": "not_verified",
                          "request_id": args.request_id, "proposal_sha": args.proposal},
                         sort_keys=True))
        return 0 if args.best_effort else 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
