"""Offline production authorization regression mixin."""
from __future__ import annotations

import hashlib


class ProductionBindingCases:
    """Shared fixtures and positive/changed-binding regression cases."""

    def production_fixture(self, *, kind="sha256-input", payload_changes=None,
                           options=None, script=b"Write-Output 'offline fixture'",
                           input_bytes=b"harmless input", raw=None, extra=None,
                           request_mode="100644"):
        from validate_chatgpt_exec_github_claim import canonical
        request_id = "prod-fixture-001"
        request_path = ".github/chatgpt_staging/exec_requests/" + request_id + ".json"
        input_path = ".github/chatgpt_staging/exec_inputs/" + request_id + "/input.txt"
        script_path = ".github/chatgpt_staging/exec_scripts/fixture.ps1"
        workflow_path = ".github/workflows/production-fixture.yml"
        def add(path, data, mode="100644"):
            oid = self.git("hash-object", "-w", "--stdin", data=data)
            self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
            return oid
        self.git("read-tree", "--empty")
        workflow = b"name: offline fixture\n"
        workflow_blob = add(workflow_path, workflow)
        source = self.git("commit-tree", self.git("write-tree"), "-m", "trusted source")
        script_hash = hashlib.sha256(script).hexdigest()
        policy = {
            "schema": "dcoir.chatgpt_exec_production_policy.v1",
            "source_repository": "malwaredevil/dcoir-collector",
            "source_repository_id": 1195607911,
            "source_sha": source, "workflow_id": 1234,
            "workflow_path": workflow_path, "workflow_blob": workflow_blob,
            "workflow_sha256": hashlib.sha256(workflow).hexdigest(),
            "actor_id": 15, "reviewer_id": 16,
            "claim_environment_id": 17, "report_environment_id": 18,
            "data_repository": "example/private-production-fixture",
            "data_repository_id": 4321,
            "request_ref": "refs/heads/chatgpt-requests",
            "report_ref": "refs/heads/chatgpt-reports",
            "protection_sha256": "a" * 64,
            "profile": {"id": "offline-fixtures-v1", "credential_mode": "none",
                        "script_sha256": script_hash},
        }
        payload = {
            "schema": "dcoir.chatgpt_exec_production_request.v1",
            "request_id": request_id, "profile": "offline-fixtures-v1",
            "operation": kind, "arguments": [] if kind == "sha256-input" else ["fixture"],
            "script": None if kind == "sha256-input" else {"path": script_path, "sha256": script_hash},
            "inputs": [{"path": input_path, "sha256": hashlib.sha256(input_bytes).hexdigest()}],
            "options": {"shell": "none" if kind == "sha256-input" else "powershell_5",
                        "timeout_seconds": 60, "artifact_retention_days": 3,
                        "cleanup_request_after_run": True},
        }
        if options:
            payload["options"].update(options)
        if payload_changes:
            payload.update(payload_changes)
        self.git("read-tree", "--empty")
        add(request_path, canonical(payload) if raw is None else raw, request_mode)
        add(input_path, input_bytes)
        if kind == "direct-script-fixture":
            add(script_path, script)
        for path, data in (extra or {}).items():
            add(path, data)
        commit = self.git("commit-tree", self.git("write-tree"), "-m", "frozen fixture")
        self.git("read-tree", "HEAD")
        dispatch = {
            **{key: policy[key] for key in ("source_repository", "source_repository_id",
                "source_sha", "workflow_id", "workflow_path", "actor_id",
                "data_repository", "data_repository_id", "request_ref")},
            "triggering_actor_id": policy["actor_id"], "source_ref": "refs/heads/main",
            "event_name": "workflow_dispatch", "run_id": 123456, "run_attempt": 1,
            "request_id": request_id, "request_commit": commit,
            "policy_sha256": hashlib.sha256(canonical(policy)).hexdigest(),
        }
        return policy, dispatch

    def production_proposal(self, policy, dispatch):
        from validate_chatgpt_exec_production_authority import prepare_proposal
        return prepare_proposal(self.repo, self.repo, policy=policy, dispatch=dispatch)

    def production_observation(self, policy, dispatch, digest):
        return {
            "policy_sha256": dispatch["policy_sha256"],
            "protection_sha256": policy["protection_sha256"],
            "data_repository": policy["data_repository"],
            "data_repository_id": policy["data_repository_id"],
            "request_ref": policy["request_ref"], "request_tip": dispatch["request_commit"],
            "run": {"id": dispatch["run_id"], "run_attempt": 1,
                    "workflow_id": policy["workflow_id"], "event": "workflow_dispatch",
                    "head_branch": "main", "head_sha": policy["source_sha"],
                    "path": policy["workflow_path"], "status": "in_progress", "conclusion": None,
                    "repository": {"id": policy["source_repository_id"],
                                   "full_name": policy["source_repository"]},
                    "head_repository": {"id": policy["source_repository_id"],
                                        "full_name": policy["source_repository"]},
                    "actor": {"id": policy["actor_id"]},
                    "triggering_actor": {"id": policy["actor_id"]}},
            "reviews": [{"state": "approved",
                         "comment": "approve-chatgpt-production sha256:" + digest
                             + " protection sha256:" + policy["protection_sha256"],
                         "user": {"id": policy["reviewer_id"], "type": "User"},
                         "environments": [{"id": policy["claim_environment_id"]}]}],
        }

    def production_approved(self, policy, dispatch, digest, before, after=None):
        from validate_chatgpt_exec_production_authority import verify_approval_evidence
        return verify_approval_evidence(self.repo, self.repo, policy=policy, dispatch=dispatch,
            expected_proposal_sha256=digest, before=before, after=before if after is None else after)

    def test_production_fixture_proposal_and_approval_evidence(self):
        for kind in ("sha256-input", "direct-script-fixture"):
            with self.subTest(kind=kind):
                policy, dispatch = self.production_fixture(kind=kind)
                proposal = self.production_proposal(policy, dispatch)
                digest = proposal["proposal_sha256"]
                observation = self.production_observation(policy, dispatch, digest)
                receipt = self.production_approved(policy, dispatch, digest, observation)
                self.assertEqual(receipt["result"], "approval_bound_offline")
                self.assertIs(receipt["execution_authorized"], False)
                self.assertEqual(receipt["proposal_sha256"], digest)
                self.assertEqual(receipt["claim_ref"], proposal["claim_ref"])
                self.assertEqual(proposal["payload"]["operation"], kind)
                self.assertEqual(proposal["request"]["path"].split("/")[-1], "prod-fixture-001.json")
                self.assertEqual(len(proposal["inputs"]), 1)
                self.assertEqual(proposal["script"] is None, kind == "sha256-input")
                self.assertNotIn("approved_at_utc", receipt)

    def test_production_request_options_and_input_bytes_bind_digest(self):
        policy, dispatch = self.production_fixture()
        original = self.production_proposal(policy, dispatch)
        digest = original["proposal_sha256"]
        observation = self.production_observation(policy, dispatch, digest)
        for kw in ({"options": {"timeout_seconds": 61}},
                   {"options": {"artifact_retention_days": 2}},
                   {"options": {"cleanup_request_after_run": False}},
                   {"input_bytes": b"different fixture"}):
            with self.subTest(kw=kw):
                new_policy, new_dispatch = self.production_fixture(**kw)
                new = self.production_proposal(new_policy, new_dispatch)
                self.assertNotEqual(new["proposal_sha256"], digest)
                self.assertEqual(new["claim_ref"], original["claim_ref"])
                from validate_chatgpt_exec_production_authority import ContractError
                with self.assertRaises(ContractError):
                    self.production_approved(new_policy, new_dispatch, digest, observation)

    def test_production_script_policy_and_bytes_must_match(self):
        from validate_chatgpt_exec_production_authority import ContractError
        from validate_chatgpt_exec_github_claim import canonical
        policy, dispatch = self.production_fixture(kind="direct-script-fixture")
        for allowed in (None, "0" * 64):
            changed = {**policy, "profile": {**policy["profile"], "script_sha256": allowed}}
            context = {**dispatch, "policy_sha256": hashlib.sha256(canonical(changed)).hexdigest()}
            with self.assertRaises(ContractError):
                self.production_proposal(changed, context)
        policy, dispatch = self.production_fixture(kind="direct-script-fixture",
            payload_changes={"script": {"path": ".github/chatgpt_staging/exec_scripts/fixture.ps1",
                                        "sha256": "0"*64}})
        with self.assertRaises(ContractError):
            self.production_proposal(policy, dispatch)

    def test_production_receipts_are_detached_and_do_not_mutate_git(self):
        policy, dispatch = self.production_fixture()
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        index = self.git("write-tree")
        proposal = self.production_proposal(policy, dispatch)
        digest = proposal["proposal_sha256"]
        observation = self.production_observation(policy, dispatch, digest)
        receipt = self.production_approved(policy, dispatch, digest, observation)
        policy["profile"]["credential_mode"] = "changed"
        dispatch["run_id"] = 9
        observation["reviews"][0]["comment"] = "changed"
        self.assertEqual(proposal["policy"]["profile"]["credential_mode"], "none")
        self.assertEqual(receipt["proposal_sha256"], digest)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"), refs)
        self.assertEqual(self.git("write-tree"), index)
        self.assertFalse(self.ledger.exists())

    def test_production_changed_script_arguments_and_route_require_new_approval(self):
        from validate_chatgpt_exec_github_claim import canonical
        from validate_chatgpt_exec_production_authority import ContractError
        policy, dispatch = self.production_fixture(kind="direct-script-fixture")
        original = self.production_proposal(policy, dispatch)
        digest = original["proposal_sha256"]
        approved = self.production_observation(policy, dispatch, digest)
        for kwargs in ({"script": b"Write-Output 'different offline fixture'"},
                       {"payload_changes": {"arguments": ["different"]}}):
            new_policy, new_dispatch = self.production_fixture(kind="direct-script-fixture", **kwargs)
            new = self.production_proposal(new_policy, new_dispatch)
            self.assertNotEqual(new["proposal_sha256"], digest)
            self.assertEqual(new["claim_ref"], original["claim_ref"])
            with self.assertRaises(ContractError):
                self.production_approved(new_policy, new_dispatch, digest, approved)
        # A caller cannot repoint an existing approval to a second claim store.
        reroute = {**policy, "data_repository": "example/other-fixture", "data_repository_id": 4322}
        context = {**dispatch, "data_repository": reroute["data_repository"],
                   "data_repository_id": reroute["data_repository_id"],
                   "policy_sha256": hashlib.sha256(canonical(reroute)).hexdigest()}
        new = self.production_proposal(reroute, context)
        self.assertNotEqual(new["proposal_sha256"], digest)
        self.assertEqual(new["claim_ref"], original["claim_ref"])
        with self.assertRaises(ContractError):
            self.production_approved(reroute, context, new["proposal_sha256"], approved)
