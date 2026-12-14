"""Validate independently supplied offline production approval observations."""
from validate_chatgpt_exec_github_claim import (
    REQUEST_REF, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, same_id,
)
from validate_chatgpt_report_transition import require


def exact(value: object, keys: set[str], message: str) -> None:
    require(type(value) is dict and set(value) == keys, message)


def verify_observation(policy: dict, dispatch: dict, expected: str, value: dict) -> None:
    exact(value, {"policy_sha256", "protection_sha256", "data_repository",
                  "data_repository_id", "request_ref", "request_tip", "run", "reviews"},
          "Missing compact independently acquired observation")
    require(value["policy_sha256"] == dispatch["policy_sha256"]
            and value["protection_sha256"] == policy["protection_sha256"]
            and value["data_repository"] == policy["data_repository"]
            and same_id(value["data_repository_id"], policy["data_repository_id"])
            and value["request_ref"] == REQUEST_REF
            and value["request_tip"] == dispatch["request_commit"],
            "Observed route, policy, protection or frozen request mismatch")
    run = value["run"]
    exact(run, {"id", "run_attempt", "workflow_id", "event", "head_branch",
                "head_sha", "path", "status", "conclusion", "repository",
                "head_repository", "actor", "triggering_actor"}, "Malformed run observation")
    require(same_id(run["id"], dispatch["run_id"]) and same_id(run["run_attempt"], 1)
            and same_id(run["workflow_id"], policy["workflow_id"])
            and run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["head_sha"] == policy["source_sha"]
            and run["path"] in (policy["workflow_path"], policy["workflow_path"] + "@refs/heads/main")
            and run["status"] == "in_progress" and run["conclusion"] is None,
            "Wrong or inactive first-attempt run")
    for key in ("repository", "head_repository"):
        repo = run[key]
        exact(repo, {"id", "full_name"}, "Malformed repository observation")
        require(repo["full_name"] == SOURCE_REPOSITORY
                and same_id(repo["id"], SOURCE_REPOSITORY_ID), "Wrong run repository")
    for key in ("actor", "triggering_actor"):
        exact(run[key], {"id"}, "Malformed actor observation")
        require(same_id(run[key]["id"], policy["actor_id"]), "Wrong run actor")
    reviews = value["reviews"]
    require(type(reviews) is list and len(reviews) == 1, "Missing or ambiguous approval history")
    review = reviews[0]
    exact(review, {"state", "comment", "user", "environments"}, "Malformed review observation")
    require(review["state"] == "approved"
            and review["comment"] == ("approve-chatgpt-production sha256:" + expected
                                     + " protection sha256:" + policy["protection_sha256"]),
            "Approval does not match exact proposal and protection")
    exact(review["user"], {"id", "type"}, "Malformed reviewer")
    require(review["user"]["type"] == "User"
            and same_id(review["user"]["id"], policy["reviewer_id"]), "Wrong human reviewer")
    envs = review["environments"]
    require(type(envs) is list and len(envs) == 1, "Ambiguous reviewed environment")
    exact(envs[0], {"id"}, "Malformed reviewed environment")
    require(same_id(envs[0]["id"], policy["claim_environment_id"]), "Wrong claim environment")
