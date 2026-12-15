"""Read-only, bounded response and protection projections for production fixtures.

The supplied adapters must represent complete authenticated GET responses
in a future qualified integration. This module has no network transport,
credential acquisition, or write operations. A caller assertion of
completeness is not itself proof of response provenance or freshness.
"""
from __future__ import annotations

from dataclasses import dataclass

from chatgpt_exec_canary_rest import strict_json
from resolve_chatgpt_exec_canary_policy import _ruleset_timestamp
from validate_chatgpt_exec_github_claim import (
    ContractError, canonical, full_hash, positive_id, record, same_id,
)
from validate_chatgpt_exec_production_authority import snapshot
from validate_chatgpt_report_transition import require

MAX_RESPONSE_BYTES = 65536


@dataclass(frozen=True)
class ReadResponse:
    status: int
    body: bytes
    complete: bool


def read_json(reader, path: str):
    """Reject partial, redirected, oversized or malformed supplied responses."""
    try:
        response = reader("GET", path, None)
    except (OSError, ValueError, TypeError) as exc:
        raise ContractError("Read-only evidence acquisition failed") from exc
    require(type(response) is ReadResponse
            and type(response.status) is int and response.status == 200
            and response.complete is True and type(response.body) is bytes
            and 0 < len(response.body) <= MAX_RESPONSE_BYTES,
            "Incomplete, unsuccessful or oversized GET evidence")
    try:
        value = snapshot(strict_json(response.body))
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ContractError("Malformed bounded GET evidence") from exc
    if type(value) is dict:
        for flag in ("truncated", "incomplete_results"):
            require(flag not in value or value[flag] is False,
                    "Truncated GET evidence")
    return value


def private_repository(reader, root: str, policy: dict) -> dict:
    value = record(read_json(reader, root), "Missing destination identity")
    require(value.get("full_name") == policy["data_repository"]
            and same_id(value.get("id"), policy["data_repository_id"])
            and value.get("private") is True
            and value.get("visibility") == "private"
            and value.get("fork") is False
            and value.get("archived") is False
            and value.get("disabled") is False,
            "Expected the independently pinned active private data repository")
    return value


def environment_projection(reader, root: str, *, name: str, identity: int,
                           reviewer: int, prevent_self_review: bool) -> dict:
    value = record(read_json(reader, root + "/environments/" + name),
                   "Missing protected environment")
    require(value.get("name") == name and same_id(value.get("id"), identity)
            and value.get("can_admins_bypass") is False,
            "Environment identity or explicit no-bypass policy mismatch")
    branch = record(value.get("deployment_branch_policy"),
                    "Missing deployment branch policy")
    require(branch == {"protected_branches": True, "custom_branch_policies": False}
            and branch["protected_branches"] is True
            and branch["custom_branch_policies"] is False,
            "Environment does not use protected branches only")
    rules = value.get("protection_rules")
    require(type(rules) is list and 1 <= len(rules) <= 2
            and all(type(rule) is dict and positive_id(rule.get("id"))
                    and rule.get("type") in ("required_reviewers", "branch_policy")
                    for rule in rules), "Unexpected environment protection rules")
    require(len({rule["id"] for rule in rules}) == len(rules)
            and len({rule["type"] for rule in rules}) == len(rules),
            "Duplicate environment protection rules")
    matches = [rule for rule in rules if rule["type"] == "required_reviewers"]
    require(len(matches) == 1, "Missing independent required reviewer")
    rule = matches[0]
    require(rule.get("prevent_self_review") is prevent_self_review,
            "Environment self-review setting differs from pinned policy")
    reviewers = rule.get("reviewers")
    require(type(reviewers) is list and len(reviewers) == 1,
            "Ambiguous required reviewer")
    user = record(reviewers[0], "Malformed required reviewer")
    require(user.get("type") == "User"
            and same_id(record(user.get("reviewer"), "Missing reviewer").get("id"), reviewer),
            "Wrong protected environment reviewer")
    # Include the complete bounded environment in the independent digest.
    return value


def destination_projection(policy: dict, admin_reader) -> dict:
    """Require a separately supplied administrative view with explicit bypass lists."""
    root = "/repos/" + policy["data_repository"]
    private_repository(admin_reader, root, policy)
    branch = record(read_json(admin_reader, root + "/branches/chatgpt-reports"),
                    "Missing protected report branch")
    require(branch.get("name") == "chatgpt-reports" and branch.get("protected") is True
            and full_hash(record(branch.get("commit"), "Missing report tip").get("sha")),
            "Report branch protection is not observed")
    entries = read_json(admin_reader, root + "/rulesets?includes_parents=true&per_page=100")
    # This first fixture lane accepts exactly the two known repository-owned
    # protections, not arbitrary inherited, paginated or extra active policies.
    require(type(entries) is list and len(entries) == 2,
            "Incomplete or unexpected destination ruleset inventory")
    required = {
        "branch": (policy["report_ref"], {"creation", "deletion", "non_fast_forward"}),
        "tag": ("refs/tags/chatgpt-exec-claims/*", {"update", "deletion"}),
    }
    seen_ids, seen_targets = set(), set()
    evidence = []
    for entry in entries:
        entry = record(entry, "Malformed ruleset summary")
        identity = entry.get("id")
        target = entry.get("target")
        require(positive_id(identity) and identity not in seen_ids
                and type(target) is str and target in required and target not in seen_targets
                and entry.get("source_type") == "Repository"
                and entry.get("source") == policy["data_repository"]
                and entry.get("enforcement") == "active",
                "Unqualified or ambiguous ruleset inventory")
        seen_ids.add(identity)
        seen_targets.add(target)
        value = record(read_json(admin_reader, root + "/rulesets/" + str(identity)),
                       "Missing ruleset detail")
        require(same_id(value.get("id"), identity)
                and all(value.get(key) == entry[key] for key in
                        ("source_type", "source", "target", "enforcement"))
                and value.get("bypass_actors") == [],
                "Ruleset identity drift or missing explicit empty bypass list")
        ref, types = required[target]
        conditions = value.get("conditions")
        require(conditions == {"ref_name": {"include": [ref], "exclude": []}},
                "Ruleset does not cover the exact configured ref")
        rules = value.get("rules")
        require(type(rules) is list and len(rules) == len(types)
                and all(type(rule) is dict and set(rule) == {"type"}
                        and type(rule["type"]) is str for rule in rules)
                and {rule["type"] for rule in rules} == types,
                "Missing or unexpected destination protection rule")
        created = _ruleset_timestamp(value.get("created_at"))
        updated = _ruleset_timestamp(value.get("updated_at"))
        require(created <= updated, "Invalid ruleset revision order")
        evidence.append({
            "id": identity, "source_type": "Repository", "source": policy["data_repository"],
            "target": target, "enforcement": "active", "bypass_actors": [],
            "conditions": conditions, "rules": sorted(rules, key=canonical),
            "created_at": created.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "updated_at": updated.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        })
    require(seen_targets == set(required), "Incomplete required destination protections")
    # The report tip can advance normally; it is not part of the policy digest.
    return {"repository": policy["data_repository"],
            "repository_id": policy["data_repository_id"],
            "rulesets": sorted(evidence, key=lambda rule: rule["id"])}
