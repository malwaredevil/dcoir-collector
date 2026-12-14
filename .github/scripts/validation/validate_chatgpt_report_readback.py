#!/usr/bin/env python3
"""Offline qualification of a terminal Exec report against trusted observations.

The caller supplies the authorized destination, exact expected final publication
commit and execution identity, plus independently obtained stable remote ref
observations and their fetched immutable Git objects. This module does not
authenticate the observer, fetch a remote, choose a route, or authorize a
request. Never derive expectations from the report being checked. Verification
against supplied observations is not proof of fresh live network acquisition.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from validate_chatgpt_report_candidate import (
    DATA_SUFFIXES, REPORT_ROOT, SHA, TARGET_REF, ContractError,
    check_aliases, read_commit, segment_ok,
)
from validate_chatgpt_exec_github_claim import git_oid
from validate_chatgpt_report_transition import (
    FINAL, PHASES, qualify, read_blob, require, require_unchanged_scope,
    scope_snapshot, validate_binding, validate_snapshot,
)


@dataclass(frozen=True)
class ReportRoute:
    repository_id: int
    repository: str
    ref: str


@dataclass(frozen=True)
class ReportObservation:
    """Trusted remote metadata before and after the caller's object acquisition."""

    route: ReportRoute
    tip_before: str
    tip_after: str


BINDING_KEYS = frozenset({
    "request_id", "github_run_id", "github_run_attempt", "github_sha", "github_ref",
})


def validate_route(route: ReportRoute) -> None:
    require(type(route) is ReportRoute, "Expected explicit report route")
    require(type(route.repository_id) is int and route.repository_id > 0,
            "Expected positive repository ID")
    require(type(route.repository) is str, "Expected canonical repository name")
    parts = route.repository.split("/")
    require(len(parts) == 2 and all(segment_ok(part) for part in parts),
            "Expected canonical owner/repository identity")
    require(type(route.ref) is str and route.ref == TARGET_REF, "Expected the fixed report-only ref")


def require_commit_sha(value: str) -> None:
    require(type(value) is str and SHA.fullmatch(value) is not None,
            "Expected full lowercase commit SHA")


def report_blobs(repo: Path, snapshot: dict, request_id: str) -> dict[str, str]:
    """Bind all direct data leaves, including pre-existing bounded summaries."""
    root = (REPORT_ROOT + request_id).encode("ascii")
    require(root in snapshot and snapshot[root][:2] == (b"040000", b"tree"),
            "Missing canonical report subtree")
    check_aliases(snapshot, list(snapshot))
    prefix = root + b"/"
    blobs = {}
    for path in sorted(snapshot):
        if path == root:
            continue
        require(path.startswith(prefix), "Ambiguous report path or ancestor")
        try:
            leaf = path[len(prefix):].decode("ascii")
        except UnicodeError as exc:
            raise ContractError("Nonportable report leaf") from exc
        require(segment_ok(leaf) and len(path) <= 240
                and Path(leaf).suffix in DATA_SUFFIXES,
                "Unexpected noncanonical report leaf")
        # Existing unchanged leaves must satisfy the same regular-blob and
        # size checks, not just paths changed by the final append.
        raw = read_blob(repo, snapshot, path)
        oid = snapshot[path][2].decode("ascii")
        require(git_oid("blob", raw) == oid, "Report blob bytes disagree with Git identity")
        blobs[leaf] = oid
    return blobs


def verify_terminal_readback(
    repo: Path, *, expected_route: ReportRoute, binding: dict[str, str],
    publication_sha: str, observation: ReportObservation,
) -> dict:
    """Validate a final append and its unchanged scope at the observed ref tip.

    The expected publication SHA must be independently bound to the approved
    publication, not selected from a success marker or the observed branch.
    Both observed tips must have been acquired from the stated repository/ref
    by a trusted caller. Git objects must come from the trusted fetch context.
    Unknown, stale, changed or incomplete evidence raises ContractError.
    A verified failure report remains an execution failure.
    """
    validate_route(expected_route)
    require(type(observation) is ReportObservation, "Missing remote observation")
    validate_route(observation.route)
    require(observation.route == expected_route, "Report repository/ref mismatch")
    for value in (publication_sha, observation.tip_before, observation.tip_after):
        require_commit_sha(value)
    require(observation.tip_before == observation.tip_after,
            "Report ref advanced during observation; acquire fresh evidence")
    require(type(binding) is dict and set(binding) == BINDING_KEYS
            and all(type(value) is str for value in binding.values()),
            "Malformed expected execution binding")
    binding = dict(binding)
    validate_binding(repo, binding)

    parents = read_commit(repo, publication_sha)
    require(len(parents) == 1, "Final publication must be a single-parent append")
    parent = parents[0].decode("ascii")
    transition = qualify(repo, parent, publication_sha, parent, publication_sha,
                         expected_route.ref, binding)
    require(transition["phase"] == PHASES[-1], "Final publication is incomplete")
    snapshot = scope_snapshot(repo, publication_sha, binding["request_id"])
    blobs = report_blobs(repo, snapshot, binding["request_id"])
    _, rows = validate_snapshot(repo, snapshot, binding)
    require(len(rows) == len(PHASES) and FINAL in blobs,
            "Missing complete history or final marker")
    require_unchanged_scope(repo, publication_sha, observation.tip_after,
                            binding["request_id"])
    final = rows[-1]
    return {
        "schema": "dcoir.chatgpt_exec_terminal_readback.v1",
        "publication_status": "verified_against_observation",
        "route": asdict(expected_route),
        "binding": binding,
        "publication_sha": publication_sha,
        "observed_tip_sha": observation.tip_after,
        "report_blobs": blobs,
        "execution_result": final["result"],
        "exit_code": final["exit_code"],
        "artifact_name": final["artifact_name"],
    }
