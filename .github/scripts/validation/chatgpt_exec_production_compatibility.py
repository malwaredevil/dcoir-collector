"""Fixture-only bridge between qualified production publication and legacy report readback.

No network, payload execution, credentials, publication, workflow handoff or cleanup.
The caller supplies separately pinned local Git commit IDs and stable fixture observations.
This is not a live reader or an authorization credential.
"""
from __future__ import annotations

from pathlib import Path

from chatgpt_exec_production_publication import hash_bytes, qualify_binding, verify_final
from validate_chatgpt_exec_production_authority import digest, snapshot
from validate_chatgpt_report_candidate import REPORT_ROOT, read_commit, segment_ok
from validate_chatgpt_report_readback import (
    ReportObservation, ReportRoute, require_commit_sha, verify_terminal_readback,
)
from validate_chatgpt_report_transition import (
    FINAL, HISTORY, MARKER, PHASES, REPORT, json_object, parse_timestamp, qualify,
    read_blob, read_report_fields, require, require_unchanged_scope, scope_snapshot,
    validate_snapshot,
)

SCHEMA = "dcoir.chatgpt_exec_offline_wire_compatibility.v1"
MAX_FIXTURE_ARTIFACT = 1024 * 1024
ARTIFACT_POLICY = (
    "not_committed_for_chatgpt_exec; .gitignore intentionally excludes artifact_readback "
    "to avoid long-path checkout problems"
)
SUMMARY_POLICY = (
    "requests/tools should write concise sanitized summaries beside workflow_report.md "
    "when ChatGPT connector-readable results are needed"
)


def check_legacy_polling(raw: bytes, binding: dict, source_repository: str) -> None:
    fields = read_report_fields(raw)
    # Python splitlines also recognizes Unicode/control separators that the
    # deployed PowerShell poller's newline-anchored regex does not. Accept
    # the real Python/Windows producer's LF/CRLF and optional UTF-8 BOM only.
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    require(not any(c in text for c in ("\r", "\x00", "\x0b", "\x0c", "\x1c", "\x1d",
                                        "\x1e", "\x85", "\u2028", "\u2029")),
            "Legacy polling report uses noncanonical line separators")
    prefix = REPORT_ROOT + binding["request_id"] + "/"
    require(fields.get("progress_history_path") == prefix + HISTORY
            and fields.get("latest_progress_marker_path") == prefix + MARKER
            and fields.get("workflow_run_url") ==
            f"https://github.com/{source_repository}/actions/runs/{binding['github_run_id']}",
            "Legacy polling route or evidence pointer mismatch")
    expected = {"report_scope": "progressive-in-session", "report_family": "live-heartbeat",
                "assistant_polling_target": "true", "identifier_type": "request_id",
                "poll_until_result": "success_or_failure",
                "do_not_use_repo_workflows_for_live_polling": "true"}
    require(all(fields.get(key) == value for key, value in expected.items()),
            "Legacy polling metadata mismatch")


def verify_legacy_phases(repo: Path, commits: tuple, route: ReportRoute, binding: dict,
                         source_repository: str) -> None:
    """Check all four separately pinned append commits, not just a final-looking tree."""
    require(type(commits) is tuple and len(commits) == len(PHASES),
            "Expected four independent legacy publication identities")
    for sha in commits:
        require_commit_sha(sha)
    require(len(set(commits)) == len(PHASES), "Repeated legacy publication identity")
    prior = None
    for phase, commit in zip(PHASES, commits):
        parents = read_commit(repo, commit)
        require(len(parents) == 1, "Legacy phase must be a single-parent append")
        parent = parents[0].decode("ascii")
        if prior is not None:
            require_unchanged_scope(repo, prior, parent, binding["request_id"])
        transition = qualify(repo, parent, commit, parent, commit, route.ref, binding)
        require(transition["phase"] == phase, "Legacy publication phase order mismatch")
        tree = scope_snapshot(repo, commit, binding["request_id"])
        path = (REPORT_ROOT + binding["request_id"] + "/" + REPORT).encode("ascii")
        check_legacy_polling(read_blob(repo, tree, path), binding, source_repository)
        prior = commit


def check_legacy_wire(repo: Path, publication: str, binding: dict, receipt: dict) -> None:
    """Verify the bounded legacy layout, including the finalizer's v2 marker."""
    require(set(receipt["report_blobs"]) == {REPORT, HISTORY, MARKER, FINAL},
            "Fixture bridge accepts only the four typed direct report leaves")
    tree = scope_snapshot(repo, publication, binding["request_id"])
    prefix = (REPORT_ROOT + binding["request_id"] + "/").encode("ascii")
    _, rows = validate_snapshot(repo, tree, binding)
    require(all(row["artifact_name"] == "" for row in rows[:2]),
            "Early legacy phase contains terminal artifact metadata")
    marker = json_object(read_blob(repo, tree, prefix + FINAL.encode("ascii")))
    expected = {**binding, "schema": "dcoir.chatgpt_staging.exec_final_readback_marker.v2",
                "result": receipt["execution_result"], "exit_code": receipt["exit_code"],
                "artifact_name": receipt["artifact_name"], "artifact_readback_committed": False,
                "artifact_readback_policy": ARTIFACT_POLICY, "tracked_summary_policy": SUMMARY_POLICY}
    require(set(marker) == {*expected, "created_utc"}
            and all(type(marker[k]) is type(v) and marker[k] == v for k, v in expected.items()),
            "Legacy final marker layout or bounded artifact policy mismatch")
    require(parse_timestamp(marker["created_utc"]) >= parse_timestamp(rows[-1]["timestamp_utc"]),
            "Legacy final marker predates final phase")


def verify_artifact(artifact_name, artifact_bytes, artifact_sha256) -> None:
    """Bind independently supplied fixture artifact name and exact bounded bytes."""
    if artifact_sha256 is None:
        require(type(artifact_name) is str and artifact_name == "" and artifact_bytes is None,
                "Unexpected artifact for report without artifact digest")
        return
    require(type(artifact_name) is str and segment_ok(artifact_name)
            and type(artifact_bytes) is bytes and 0 < len(artifact_bytes) <= MAX_FIXTURE_ARTIFACT
            and hash_bytes(artifact_bytes) == artifact_sha256,
            "Missing or mismatched independently supplied fixture artifact")


def verify_wire_compatibility(source_repo: Path, data_repo: Path, legacy_repo: Path, *,
                              expected_phase_receipt, legacy_commits, legacy_observation,
                              artifact_name, artifact_bytes, **inputs) -> dict:
    """Qualify two independently observed fixture formats before modeling RequirePush.

    Unknown/missing evidence raises ContractError; never returns a success receipt.
    Verified harness failure may satisfy publication, but remains workflow failure.
    Nothing returned may authorize execution, live publication or request removal.
    """
    inputs = {k: v if k in ("claim_store", "report_store") else snapshot(v)
              for k, v in inputs.items()}
    expected_phase_receipt = snapshot(expected_phase_receipt)
    production_binding, _ = qualify_binding(source_repo, data_repo, **inputs)
    policy, dispatch = inputs["policy"], inputs["dispatch"]
    binding = {"request_id": production_binding["request_id"],
               "github_run_id": str(production_binding["run_id"]),
               "github_run_attempt": str(production_binding["run_attempt"]),
               "github_sha": production_binding["source_sha"],
               "github_ref": dispatch["source_ref"]}
    route = ReportRoute(production_binding["data_repository_id"],
                        production_binding["data_repository"], production_binding["report_ref"])
    require(type(legacy_observation) is ReportObservation, "Missing legacy ref observation")
    require(legacy_observation.route == route
            and legacy_observation.tip_before == legacy_observation.tip_after,
            "Unexpected or moving legacy report route")
    verify_legacy_phases(legacy_repo, legacy_commits, route, binding, policy["source_repository"])
    publication = legacy_commits[-1]
    legacy = verify_terminal_readback(legacy_repo, expected_route=route, binding=binding,
                                      publication_sha=publication, observation=legacy_observation)
    check_legacy_wire(legacy_repo, publication, binding, legacy)

    # Re-observe the qualified synthetic publication at the consumer boundary;
    # neither a fabricated receipt nor a terminal harness phase is sufficient.
    final = verify_final(source_repo, data_repo, expected_receipt=expected_phase_receipt, **inputs)
    require(final["binding_sha256"] == digest(production_binding),
            "Production publication scope changed while verifying legacy readback")
    verify_artifact(artifact_name, artifact_bytes, final["artifact_sha256"])
    require(legacy["execution_result"] == final["result"]
            and legacy["exit_code"] == str(final["exit_code"])
            and legacy["artifact_name"] == artifact_name,
            "Legacy terminal outcome disagrees with separately qualified publication")
    return {"schema": SCHEMA, "publication_status": "fixture_wire_verified_offline",
            "production_binding_sha256": final["binding_sha256"],
            "production_final_commit_sha256": final["commit_sha256"],
            "legacy_phase_commits": list(legacy_commits),
            "legacy_publication_sha": publication, "legacy_observed_tip_sha": legacy["observed_tip_sha"],
            "legacy_report_blobs": legacy["report_blobs"],
            "execution_result": final["result"], "exit_code": final["exit_code"],
            "artifact_name": artifact_name, "artifact_sha256": final["artifact_sha256"],
            "require_push_satisfied_offline": True, "workflow_success_offline": final["result"] == "success",
            "execution_authorized": False, "live_publication_verified": False,
            "request_cleanup_authorized": False}
