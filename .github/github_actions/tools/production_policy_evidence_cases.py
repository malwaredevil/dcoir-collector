"""Offline production policy/approval acquisition regression mixin."""
from __future__ import annotations

from copy import deepcopy

from validate_chatgpt_exec_production_authority import digest, ContractError
from validate_chatgpt_exec_github_claim import canonical


class ProductionPolicyEvidenceCases:
    def policy_evidence_fixture(self):
        from chatgpt_exec_production_protection import ReadResponse
        policy, dispatch = self.production_fixture()
        pins = {"policy": policy, "dispatch": {k: v for k, v in dispatch.items()
                                                if k != "policy_sha256"},
                "claim_environment": "chatgpt-claim-production-fixture",
                "report_environment": "chatgpt-report-production-fixture",
                "prevent_self_review": True, "canary_repository_id": 4322}
        source = "/repos/" + policy["source_repository"]
        data = "/repos/" + policy["data_repository"]
        run_path = source + "/actions/runs/" + str(dispatch["run_id"])
        observation = self.production_observation(policy, dispatch, "0" * 64)
        run = deepcopy(observation["run"])
        for key in ("actor", "triggering_actor"):
            run[key]["type"] = "User"
        def environment(name, identity):
            return {"id": identity, "name": name, "can_admins_bypass": False,
                    "deployment_branch_policy": {"protected_branches": True,
                                                 "custom_branch_policies": False},
                    "protection_rules": [{"id": identity + 100, "type": "required_reviewers",
                                          "prevent_self_review": True,
                                          "reviewers": [{"type": "User",
                                                         "reviewer": {"id": policy["reviewer_id"]}}]}]}
        def ruleset(identity, target, ref, types):
            return {"id": identity, "source_type": "Repository",
                    "source": policy["data_repository"], "target": target,
                    "enforcement": "active", "bypass_actors": [],
                    "conditions": {"ref_name": {"include": [ref], "exclude": []}},
                    "rules": [{"type": kind} for kind in sorted(types)],
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-02T00:00:00.123456Z"}
        rules = [
            ruleset(101, "branch", policy["report_ref"],
                    {"creation", "deletion", "non_fast_forward"}),
            ruleset(102, "tag", "refs/tags/chatgpt-exec-claims/*", {"update", "deletion"}),
        ]
        claim = environment(pins["claim_environment"], policy["claim_environment_id"])
        report = environment(pins["report_environment"], policy["report_environment_id"])
        repo = {"id": policy["data_repository_id"], "full_name": policy["data_repository"],
                "private": True, "visibility": "private", "fork": False, "archived": False,
                "disabled": False}
        source_values = {
            run_path: run, run_path + "/approvals": [],
            source + "/actions/workflows/" + policy["workflow_path"].rsplit("/", 1)[1]:
                {"id": policy["workflow_id"], "path": policy["workflow_path"], "state": "active"},
            source + "/contents/" + policy["workflow_path"] + "?ref=" + policy["source_sha"]:
                {"type": "file", "path": policy["workflow_path"], "sha": policy["workflow_blob"]},
            source + "/branches/main": {"name": "main", "protected": True,
                                         "commit": {"sha": policy["source_sha"]}},
            source + "/environments/" + pins["claim_environment"]: claim,
            source + "/environments/" + pins["report_environment"]: report,
        }
        data_values = {
            data: deepcopy(repo),
            data + "/git/ref/heads/chatgpt-requests":
                {"ref": policy["request_ref"], "object": {"type": "commit",
                                                         "sha": dispatch["request_commit"]}},
        }
        admin_values = {
            data: deepcopy(repo),
            data + "/branches/chatgpt-reports": {"name": "chatgpt-reports", "protected": True,
                                                "commit": {"sha": "e" * 40}},
            data + "/rulesets?includes_parents=true&per_page=100":
                [{k: rule[k] for k in ("id", "source", "source_type", "target", "enforcement")}
                 for rule in rules],
            **{data + "/rulesets/" + str(rule["id"]): rule for rule in rules},
        }
        # Pin the independently specified canonical protection projection.
        normalized_rules = [{**r, "created_at": "2026-01-01T00:00:00.000000Z"} for r in rules]
        policy["protection_sha256"] = digest({
            "schema": "dcoir.chatgpt_exec_production_protection.v1",
            "source_repository_id": policy["source_repository_id"],
            "claim_environment": claim, "report_environment": report,
            "destination": {"repository": policy["data_repository"],
                            "repository_id": policy["data_repository_id"],
                            "rulesets": normalized_rules},
        })
        calls = []
        overrides = {}
        def reader(lane, values):
            def get(method, path, body=None):
                self.assertEqual((method, body), ("GET", None))
                self.assertIn(path, values)
                calls.append((lane, path))
                override = overrides.get((lane, path))
                if override is not None:
                    return override(values[path], calls.count((lane, path)))
                return ReadResponse(200, canonical(values[path]), True)
            return get
        return {"pins": pins, "source": source_values, "data": data_values,
                "admin": admin_values, "calls": calls, "overrides": overrides,
                "readers": (reader("source", source_values), reader("data", data_values),
                            reader("admin", admin_values)),
                "run_path": run_path, "source_root": source, "data_root": data}

    def acquire_policy_fixture(self, fixture, expected=None):
        from resolve_chatgpt_exec_production_policy import acquire_production_evidence
        return acquire_production_evidence(fixture["pins"], *fixture["readers"],
                                           expected_proposal_sha256=expected)

    def test_policy_adapter_end_to_end_offline_binding(self):
        f = self.policy_evidence_fixture()
        prepared = self.acquire_policy_fixture(f)
        self.assertEqual(prepared["policy"], f["pins"]["policy"])
        self.assertFalse(prepared["execution_authorized"])
        self.assertEqual(prepared["before"]["reviews"], [])
        self.assertEqual(prepared["before"], prepared["after"])
        self.assertTrue(all(f["calls"].count(call) == 2 for call in set(f["calls"])))
        proposal = self.production_proposal(prepared["policy"], prepared["dispatch"])
        expected = proposal["proposal_sha256"]
        f["source"][f["run_path"] + "/approvals"] = self.production_observation(
            prepared["policy"], prepared["dispatch"], expected)["reviews"]
        f["calls"].clear()
        result = self.acquire_policy_fixture(f, expected)
        receipt = self.production_approved(result["policy"], result["dispatch"], expected,
                                           result["before"], result["after"])
        self.assertEqual(receipt["result"], "approval_bound_offline")
        self.assertFalse(receipt["execution_authorized"])
        self.assertEqual(result["policy"], prepared["policy"])
        self.assertEqual(result["dispatch"], prepared["dispatch"])
        self.assertTrue(all(f["calls"].count(call) == 2 for call in set(f["calls"])))
        self.assertFalse(self.ledger.exists())

    def test_policy_adapter_rejects_bad_response_contract(self):
        from chatgpt_exec_production_protection import ReadResponse
        for override in (
            lambda v, n: ReadResponse(302, canonical(v), True),
            lambda v, n: ReadResponse(200, canonical(v), False),
            lambda v, n: ReadResponse(True, canonical(v), True),
            lambda v, n: ReadResponse(200, b'{"id":1,"id":2}', True),
            lambda v, n: ReadResponse(200, b"[" * 70000, True),
            lambda v, n: ReadResponse(200, b'{"x":1e309}', True),
        ):
            f = self.policy_evidence_fixture()
            f["overrides"][("source", f["run_path"])] = override
            with self.subTest(override=override), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)

    def test_policy_adapter_rejects_run_and_route_substitutions(self):
        for key, value in (("run_attempt", 2), ("run_attempt", True),
                           ("head_sha", "0" * 40), ("conclusion", "success"),
                           ("actor", {"id": 15, "type": "Bot"}),
                           ("repository", {"id": 7, "full_name": "example/wrong"}),
                           ("workflow_id", 9)):
            f = self.policy_evidence_fixture()
            f["source"][f["run_path"]][key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)
        for key, value in (("id", 4322), ("private", False), ("fork", True),
                           ("full_name", "malwaredevil/dcoir-ops-data-canary")):
            f = self.policy_evidence_fixture()
            f["data"][f["data_root"]][key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)
        f = self.policy_evidence_fixture()
        f["pins"]["canary_repository_id"] = f["pins"]["policy"]["data_repository_id"]
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f)
        self.assertEqual(f["calls"], [])

    def test_policy_adapter_rejects_weakened_protections(self):
        for key, value in (("can_admins_bypass", True), ("can_admins_bypass", None),
                           ("deployment_branch_policy", {"protected_branches": False,
                                                         "custom_branch_policies": False})):
            f = self.policy_evidence_fixture()
            f["source"][f["source_root"] + "/environments/" +
                        f["pins"]["claim_environment"]][key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)
        for key, value in (("bypass_actors", [{"actor_id": 9}]), ("bypass_actors", None),
                           ("enforcement", "evaluate"), ("rules", [{"type": "deletion"}]),
                           ("conditions", {"ref_name": {"include": ["~ALL"], "exclude": []}})):
            f = self.policy_evidence_fixture()
            f["admin"][f["data_root"] + "/rulesets/101"][key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)
        f = self.policy_evidence_fixture()
        f["pins"]["policy"]["protection_sha256"] = "0" * 64
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f)

    def test_policy_adapter_rejects_evidence_drift_and_conflicting_approvals(self):
        from chatgpt_exec_production_protection import ReadResponse
        for lane, path_key, changed in (
            ("source", "run_path", lambda v: {**v, "head_sha": "0"*40}),
            ("source", "run_path", lambda v: {**v, "status": "completed"}),
            ("data", "data_root", lambda v: {**v, "id": 9}),
            ("admin", "data_root", lambda v: {**v, "archived": True}),
        ):
            f = self.policy_evidence_fixture()
            def drift(value, count):
                return ReadResponse(200, canonical(changed(value) if count > 1 else value), True)
            f["overrides"][(lane, f[path_key])] = drift
            with self.subTest(lane=lane, path=path_key), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f)
        f = self.policy_evidence_fixture()
        pre = self.acquire_policy_fixture(f)
        expected = self.production_proposal(pre["policy"], pre["dispatch"])["proposal_sha256"]
        review = self.production_observation(pre["policy"], pre["dispatch"], expected)["reviews"][0]
        path = f["run_path"] + "/approvals"
        for reviews in ([], [review, review], [{**review, "state": "rejected"}],
                        [{**review, "comment": "approved"}],
                        [{**review, "user": {"id": 99, "type": "User"}}]):
            f["source"][path] = reviews
            with self.subTest(reviews=reviews), self.assertRaises(ContractError):
                self.acquire_policy_fixture(f, expected)
        f["source"][path] = [review]
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f)
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f, "0"*64)

    def test_policy_adapter_final_run_read_brackets_approval_and_revision_drift(self):
        from chatgpt_exec_production_protection import ReadResponse
        f = self.policy_evidence_fixture()
        pre = self.acquire_policy_fixture(f)
        expected = self.production_proposal(pre["policy"], pre["dispatch"])["proposal_sha256"]
        path = f["run_path"] + "/approvals"
        f["source"][path] = self.production_observation(pre["policy"], pre["dispatch"],
                                                         expected)["reviews"]
        f["calls"].clear()
        def finish_during_final_review(value, count):
            if count == 2:
                f["source"][f["run_path"]]["status"] = "completed"
                f["source"][f["run_path"]]["conclusion"] = "cancelled"
            return ReadResponse(200, canonical(value), True)
        f["overrides"][("source", path)] = finish_during_final_review
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f, expected)
        f = self.policy_evidence_fixture()
        f["admin"][f["data_root"] + "/rulesets/101"]["updated_at"] = "2026-01-03T00:00:00Z"
        with self.assertRaises(ContractError):
            self.acquire_policy_fixture(f)
        f = self.policy_evidence_fixture()
        path = f["data_root"] + "/branches/chatgpt-reports"
        f["overrides"][("admin", path)] = lambda v, n: ReadResponse(
            200, canonical({**v, "commit": {"sha": ("f" if n == 2 else "e") * 40}}), True)
        self.assertFalse(self.acquire_policy_fixture(f)["execution_authorized"])
