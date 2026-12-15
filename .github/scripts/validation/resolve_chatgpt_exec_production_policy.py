"""Acquire production policy/approval evidence from injected GET fixtures.

All pins, the independently attested protection digest and the expected
proposal digest must originate outside the request and supplied API
responses. Two matching bounded observations are necessary, not proof of
authenticity or continuous freshness. No live authority or execution
permission is produced. No HTTP, credentials, or workflow entry point.
"""
from __future__ import annotations

import re

from chatgpt_exec_production_protection import (
    destination_projection, environment_projection, private_repository, read_json,
)
from chatgpt_exec_production_observation import verify_observation
from validate_chatgpt_exec_github_claim import (
    DIGEST, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, REQUEST_REF,
    full_hash, positive_id, record, same_id, canonical,
)
from validate_chatgpt_exec_production_authority import (
    DISPATCH_KEYS, digest, exact, snapshot, validate_dispatch, validate_policy,
)
from validate_chatgpt_report_transition import require

PIN_KEYS = {
    "policy", "dispatch", "claim_environment", "report_environment",
    "prevent_self_review", "canary_repository_id",
}
RUN_KEYS = (
    "id", "run_attempt", "workflow_id", "event", "head_branch", "head_sha",
    "path", "status", "conclusion",
)


def freeze_pins(pins: dict) -> tuple[dict, dict, dict]:
    """Only independent configuration and independently bound dispatch are inputs."""
    pins = snapshot(pins)
    exact(pins, PIN_KEYS, "Malformed trusted production configuration")
    policy = pins["policy"]
    validate_policy(policy)
    raw_dispatch = pins["dispatch"]
    exact(raw_dispatch, DISPATCH_KEYS - {"policy_sha256"}, "Malformed pinned dispatch")
    dispatch = {**raw_dispatch, "policy_sha256": digest(policy)}
    validate_dispatch(policy, dispatch)
    canary_id = pins["canary_repository_id"]
    require(positive_id(canary_id) and canary_id != SOURCE_REPOSITORY_ID
            and canary_id != policy["data_repository_id"],
            "Production route must exclude the independently pinned canary identity")
    names = [pins["claim_environment"], pins["report_environment"]]
    require(all(type(name) is str and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name)
                and name not in ("chatgpt-claim-canary", "chatgpt-report-canary")
                for name in names) and names[0] != names[1],
            "Unqualified production approval environment names")
    prevent = pins["prevent_self_review"]
    require(type(prevent) is bool
            and (not prevent or policy["actor_id"] != policy["reviewer_id"]),
            "Unqualified pinned reviewer separation")
    return pins, policy, dispatch


def run_projection(source_reader, root: str, policy: dict, dispatch: dict) -> dict:
    value = record(read_json(source_reader, root + "/actions/runs/" + str(dispatch["run_id"])),
                   "Missing active run")
    require(all(key in value for key in RUN_KEYS), "Incomplete run identity")
    run = {key: value[key] for key in RUN_KEYS}
    require(same_id(run["id"], dispatch["run_id"])
            and same_id(run["run_attempt"], 1)
            and same_id(run["workflow_id"], policy["workflow_id"])
            and run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["head_sha"] == policy["source_sha"]
            and run["path"] in (policy["workflow_path"], policy["workflow_path"] + "@refs/heads/main")
            and run["status"] == "in_progress" and run["conclusion"] is None,
            "Run is not the pinned active first-attempt dispatch")
    for key in ("repository", "head_repository"):
        repo = record(value.get(key), "Missing run repository identity")
        require(same_id(repo.get("id"), SOURCE_REPOSITORY_ID)
                and repo.get("full_name") == SOURCE_REPOSITORY, "Wrong run repository")
        run[key] = {"id": repo["id"], "full_name": repo["full_name"]}
    for key in ("actor", "triggering_actor"):
        actor = record(value.get(key), "Missing dispatch actor")
        require(actor.get("type") == "User" and same_id(actor.get("id"), policy["actor_id"]),
                "Wrong human dispatch actor")
        run[key] = {"id": actor["id"]}
    return run


def check_workflow(source_reader, root: str, policy: dict) -> None:
    path = policy["workflow_path"]
    workflow = record(read_json(source_reader, root + "/actions/workflows/" + path.rsplit("/", 1)[1]),
                      "Missing independently identified workflow")
    require(same_id(workflow.get("id"), policy["workflow_id"])
            and workflow.get("path") == path and workflow.get("state") == "active",
            "Wrong or inactive workflow")
    source = record(read_json(source_reader, root + "/contents/" + path + "?ref=" +
                              policy["source_sha"]), "Missing immutable workflow file")
    require(source.get("type") == "file" and source.get("path") == path
            and source.get("sha") == policy["workflow_blob"],
            "Workflow blob differs from pinned reviewed source")
    branch = record(read_json(source_reader, root + "/branches/main"),
                    "Missing source main protection")
    # Narrow fixture contract: no source-main advance is accepted here.
    # A later qualified ancestry-aware adapter may allow report-only advances.
    require(branch.get("name") == "main" and branch.get("protected") is True
            and record(branch.get("commit"), "Missing main tip").get("sha") == policy["source_sha"],
            "Protected source main differs from pinned source commit")


def review_projection(source_reader, root: str, pins: dict, dispatch: dict,
                      expected: str | None) -> list:
    history = read_json(source_reader, root + "/actions/runs/" + str(dispatch["run_id"]) + "/approvals")
    require(type(history) is list, "Missing complete protected review history")
    if expected is None:
        require(not history, "Unexpected approval before proposal preparation")
        return []
    require(len(history) == 1, "Missing or ambiguous protected approval history")
    review = record(history[0], "Malformed protected review")
    require(all(key in review for key in ("state", "comment", "user", "environments")),
            "Incomplete protected review")
    user = record(review["user"], "Missing protected reviewer")
    envs = review["environments"]
    require(type(envs) is list and len(envs) == 1, "Ambiguous reviewed environment")
    env = record(envs[0], "Malformed reviewed environment")
    require("name" not in env or env["name"] == pins["claim_environment"],
            "Reviewed environment name differs from pinned identity")
    return [{"state": review["state"], "comment": review["comment"],
             "user": {"id": user.get("id"), "type": user.get("type")},
             "environments": [{"id": env.get("id")}]}]


def observe(pins: dict, policy: dict, dispatch: dict, source_reader, data_reader,
            admin_reader, expected: str | None, *, closing: bool = False) -> dict:
    source = "/repos/" + SOURCE_REPOSITORY
    data = "/repos/" + policy["data_repository"]
    run = None if closing else run_projection(source_reader, source, policy, dispatch)
    check_workflow(source_reader, source, policy)
    claim = environment_projection(source_reader, source, name=pins["claim_environment"],
                                   identity=policy["claim_environment_id"],
                                   reviewer=policy["reviewer_id"],
                                   prevent_self_review=pins["prevent_self_review"])
    report = environment_projection(source_reader, source, name=pins["report_environment"],
                                    identity=policy["report_environment_id"],
                                    reviewer=policy["reviewer_id"],
                                    prevent_self_review=pins["prevent_self_review"])
    private_repository(data_reader, data, policy)
    ref = record(read_json(data_reader, data + "/git/ref/heads/chatgpt-requests"),
                 "Missing frozen request ref")
    obj = record(ref.get("object"), "Missing request ref target")
    require(ref.get("ref") == REQUEST_REF and obj.get("type") == "commit"
            and obj.get("sha") == dispatch["request_commit"],
            "Frozen request ref does not match independently pinned commit")
    protection = digest({
        "schema": "dcoir.chatgpt_exec_production_protection.v1",
        "source_repository_id": policy["source_repository_id"],
        "claim_environment": claim, "report_environment": report,
        "destination": destination_projection(policy, admin_reader),
    })
    require(protection == policy["protection_sha256"],
            "Protection evidence disagrees with independently attested digest")
    reviews = review_projection(source_reader, source, pins, dispatch, expected)
    if closing:
        run = run_projection(source_reader, source, policy, dispatch)
    observation = {
        "policy_sha256": dispatch["policy_sha256"], "protection_sha256": protection,
        "data_repository": policy["data_repository"],
        "data_repository_id": policy["data_repository_id"],
        "request_ref": REQUEST_REF, "request_tip": obj["sha"], "run": run, "reviews": reviews,
    }
    if expected is not None:
        verify_observation(policy, dispatch, expected, observation)
    return observation


def acquire_production_evidence(pins: dict, source_reader, data_reader, admin_reader, *,
                                expected_proposal_sha256: str | None = None) -> dict:
    """Return policy/dispatch and compact before/after offline observations.

    The preparation phase requires empty approval history. The claim-evidence
    phase requires an independently supplied proposal digest and one matching
    protected review. The separately injected administrative reader must
    expose actual empty bypass lists; no elevated reader is granted here.
    """
    pins, policy, dispatch = freeze_pins(pins)
    require(expected_proposal_sha256 is None or full_hash(expected_proposal_sha256, DIGEST),
            "Missing or malformed independent proposal digest")
    before = observe(pins, policy, dispatch, source_reader, data_reader, admin_reader,
                     expected_proposal_sha256)
    after = observe(pins, policy, dispatch, source_reader, data_reader, admin_reader,
                    expected_proposal_sha256, closing=True)
    require(canonical(before) == canonical(after), "Acquired approval or policy evidence changed")
    return {"schema": "dcoir.chatgpt_exec_production_acquisition.v1",
            "policy": policy, "dispatch": dispatch, "before": before, "after": after,
            "evidence_class": "offline_response_fixture", "execution_authorized": False}
