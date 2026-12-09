#!/usr/bin/env python3
"""Resolve fixed canary policy from live source run and environment readback."""
from __future__ import annotations

from prepare_chatgpt_exec_canary import DATA_REPOSITORY, WORKFLOW
from validate_chatgpt_exec_github_claim import (
    SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, check_repository, full_hash,
    get, positive_id, record, same_id,
)
from validate_chatgpt_report_transition import require

CLAIM_ENVIRONMENT = "chatgpt-claim-canary"
REPORT_ENVIRONMENT = "chatgpt-report-canary"


def require_destination_protection(data_repository_id: int, data_api) -> None:
    """Read effective fixed-ref protections with the destination credential."""
    root = f"/repos/{DATA_REPOSITORY}"
    repository = check_repository(get(data_api, root), DATA_REPOSITORY, data_repository_id)
    require(repository.get("private") is True, "Canary destination must be private")
    branch = record(get(data_api, root + "/branches/chatgpt-reports"),
                    "Missing report branch")
    require(branch.get("name") == "chatgpt-reports"
            and branch.get("protected") is True
            and full_hash(record(branch.get("commit"), "Missing report tip").get("sha")),
            "Report branch protection is not verified")
    entries = get(data_api, root + "/rulesets?includes_parents=true&per_page=100")
    require(isinstance(entries, list) and 0 < len(entries) < 100,
            "Missing or incomplete destination ruleset inventory")
    required = {
        "branch": ("refs/heads/chatgpt-reports", {"creation", "deletion", "non_fast_forward"}),
        "tag": ("refs/tags/chatgpt-exec-claims/*", {"update", "deletion"}),
    }
    covered = {target: set() for target in required}
    seen = set()
    for entry in entries:
        entry = record(entry, "Malformed destination ruleset")
        identity = entry.get("id")
        require(positive_id(identity) and identity not in seen,
                "Invalid or duplicate destination ruleset identity")
        seen.add(identity)
        # Only repository-owned rulesets can be read through this fixed API lane.
        if entry.get("source_type") != "Repository" or entry.get("source") != DATA_REPOSITORY:
            continue
        value = record(get(data_api, root + f"/rulesets/{identity}"),
                       "Missing destination ruleset detail")
        require(same_id(value.get("id"), identity)
                and value.get("source_type") == "Repository"
                and value.get("source") == DATA_REPOSITORY,
                "Destination ruleset identity mismatch")
        target = value.get("target")
        if value.get("enforcement") != "active" or target not in required:
            continue
        conditions = record(value.get("conditions"), "Missing ruleset conditions")
        refs = record(conditions.get("ref_name"), "Missing ruleset ref conditions")
        # Fail closed on exclusions, unknown conditions and broader glob semantics.
        if (set(conditions) != {"ref_name"}
                or refs.get("include") != [required[target][0]]
                or refs.get("exclude") != []):
            continue
        require(value.get("bypass_actors") == [],
                "Destination protections must not permit bypass")
        rules = value.get("rules")
        require(isinstance(rules, list) and all(
            isinstance(rule, dict) and isinstance(rule.get("type"), str) for rule in rules),
            "Malformed destination protection rules")
        covered[target].update(rule["type"] for rule in rules
                               if set(rule) == {"type"})
    require(all(types <= covered[target] for target, (_, types) in required.items()),
            "Required report branch or immutable claim-tag protections are absent")


def _trusted_run(context: dict, source_api) -> dict:
    run = record(get(source_api,
                     f"/repos/{SOURCE_REPOSITORY}/actions/runs/{context['run_id']}"),
                 "Missing trusted canary workflow run")
    require(same_id(run.get("id"), context["run_id"])
            and same_id(run.get("run_attempt"), 1)
            and positive_id(run.get("workflow_id"))
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("head_sha") == context["sha"]
            and run.get("path") in (WORKFLOW, WORKFLOW + "@refs/heads/main")
            and run.get("status") == "in_progress"
            and "conclusion" in run and run["conclusion"] is None,
            "Workflow run is not the expected active first-attempt dispatch")
    for key in ("repository", "head_repository"):
        check_repository(run.get(key), SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID)
    for key in ("actor", "triggering_actor"):
        actor = record(run.get(key), "Missing dispatch actor")
        require(actor.get("type") == "User"
                and same_id(actor.get("id"), context["actor_id"]),
                "Workflow actor disagrees with actual runner context")
    return run


def _require_protected_main(source_api) -> None:
    # "Protected branches only" allows all branches when no protection rules
    # exist. Confirm the branch itself without requesting Administration read.
    branch = record(get(source_api, f"/repos/{SOURCE_REPOSITORY}/branches/main"),
                    "Missing trusted main branch readback")
    commit = record(branch.get("commit"), "Missing main branch commit identity")
    require(branch.get("name") == "main" and branch.get("protected") is True
            and full_hash(commit.get("sha")),
            "Source main branch protection is not verified")
    # Main may advance during an approved run. Run/workflow/checkout identity
    # remains bound to the exact dispatch SHA by the independent checks below.
    # This flag alone is not proof of effective rules or bypass restrictions.


def _environment_policy(source_api, name: str) -> tuple[int, int]:
    value = record(get(source_api, f"/repos/{SOURCE_REPOSITORY}/environments/{name}"),
                   "Missing protected canary environment")
    require(value.get("name") == name and positive_id(value.get("id")),
            "Canary environment identity mismatch")
    rules = value.get("protection_rules")
    require(isinstance(rules, list)
            and all(isinstance(rule, dict)
                    and rule.get("type") in ("required_reviewers", "branch_policy")
                    for rule in rules),
            "Unexpected canary environment protection rules")
    required = [rule for rule in rules if rule.get("type") == "required_reviewers"]
    require(len(required) == 1
            and sum(rule.get("type") == "branch_policy" for rule in rules) <= 1,
            "Canary environment must have exactly one required-reviewer rule")
    rule = record(required[0], "Malformed required-reviewer rule")
    require(rule.get("prevent_self_review") is False,
            "Canary environment self-review setting is not the approved single-operator model")
    reviewers = rule.get("reviewers")
    require(isinstance(reviewers, list) and len(reviewers) == 1,
            "Canary environment must have exactly one reviewer")
    reviewer = record(reviewers[0], "Malformed environment reviewer")
    user = record(reviewer.get("reviewer"), "Missing environment reviewer identity")
    require(reviewer.get("type") == "User" and positive_id(user.get("id")),
            "Canary environment reviewer must be one named user")
    branch = record(value.get("deployment_branch_policy"),
                    "Missing protected-branch deployment policy")
    require(branch.get("protected_branches") is True
            and branch.get("custom_branch_policies") is False,
            "Canary environment must allow protected branches only")
    return value["id"], user["id"]


def resolve_canary_policy(context: dict, data_repository_id: int, source_api, *, phase="prepare") -> tuple[dict, int]:
    """Resolve immutable policy from actual runner, workflow and environment readback."""
    expected = {
        "repository", "repository_id", "event_name", "ref", "sha", "workflow_ref",
        "workflow_sha", "checkout_sha", "actor_id", "run_id", "run_attempt", "job",
    }
    require(isinstance(context, dict) and set(context) == expected,
            "Missing or unexpected actual canary runner context")
    require(context["repository"] == SOURCE_REPOSITORY
            and same_id(context["repository_id"], SOURCE_REPOSITORY_ID)
            and context["event_name"] == "workflow_dispatch"
            and context["ref"] == "refs/heads/main"
            and full_hash(context["sha"])
            and context["workflow_ref"] == SOURCE_REPOSITORY + "/" + WORKFLOW + "@refs/heads/main"
            and context["workflow_sha"] == context["sha"]
            and context["checkout_sha"] == context["sha"]
            and positive_id(context["actor_id"])
            and positive_id(context["run_id"])
            and same_id(context["run_attempt"], 1)
            and phase in ("prepare", "claim", "execute", "prepare_publication", "finalize")
            and context["job"] == phase,
            "Actual runner context is outside the fixed trusted canary workflow")
    require(positive_id(data_repository_id)
            and data_repository_id != SOURCE_REPOSITORY_ID,
            "Invalid private canary repository identity")
    before = _trusted_run(context, source_api)
    workflow = record(get(source_api,
                          f"/repos/{SOURCE_REPOSITORY}/actions/workflows/{WORKFLOW.rsplit('/', 1)[1]}"),
                     "Missing trusted canary workflow")
    require(same_id(workflow.get("id"), before["workflow_id"])
            and workflow.get("path") == WORKFLOW
            and workflow.get("state") == "active",
            "Run is not associated with the active fixed canary workflow")
    _require_protected_main(source_api)
    claim_id, claim_reviewer = _environment_policy(source_api, CLAIM_ENVIRONMENT)
    report_id, report_reviewer = _environment_policy(source_api, REPORT_ENVIRONMENT)
    require(claim_id != report_id and claim_reviewer == report_reviewer,
            "Canary environments must be distinct and share one required reviewer")
    after = _trusted_run(context, source_api)
    _require_protected_main(source_api)
    identity = ("id", "run_attempt", "workflow_id", "event", "head_branch",
                "head_sha", "path", "status", "conclusion")
    require({key: before.get(key) for key in identity}
            == {key: after.get(key) for key in identity},
            "Workflow run changed during environment policy readback")
    return ({
        "source_repository": SOURCE_REPOSITORY,
        "source_repository_id": SOURCE_REPOSITORY_ID,
        "source_sha": context["sha"],
        "workflow_id": before["workflow_id"],
        "workflow_path": WORKFLOW,
        "actor_id": context["actor_id"],
        "reviewer_id": claim_reviewer,
        "environment_id": claim_id,
        "data_repository": DATA_REPOSITORY,
        "data_repository_id": data_repository_id,
    }, report_id)
