#!/usr/bin/env python3
"""Offline immutable request and local single-consumption claim tests."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
REQUEST = "issue642-authority"
REQUEST_PATH = f".github/chatgpt_staging/exec_requests/{REQUEST}.json"
SCRIPT_PATH = ".github/chatgpt_staging/exec_scripts/approved.ps1"


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="report-authority-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet", "--object-format=sha1")
        self.git("config", "user.name", "Contract Test")
        self.git("config", "user.email", "contract@example.invalid")
        self.git("config", "core.ignorecase", "false")
        self.git("read-tree", "--empty")
        self.source = self.git("commit-tree", self.git("write-tree"), "-m", "source")
        self.git("update-ref", "refs/heads/main", self.source)
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.payload = {
            "schema": "dcoir.chatgpt_staging.exec_request.v1",
            "request_id": REQUEST,
            "operator_approved": True,
            "approved_at_utc": "2026-12-04T10:00:00Z",
            "shell": "powershell_5",
            "timeout_seconds": 60,
            "artifact_retention_days": 3,
            "cleanup_request_after_run": True,
            "command": "Write-Output 'offline test only'",
            "approved_command_preview": "Write-Output 'offline test only'",
        }
        self.context = {
            "repository": "malwaredevil/dcoir-collector",
            "workflow": ".github/workflows/chatgpt-exec.yml",
            "event_name": "workflow_dispatch",
            "source_ref": "refs/heads/main",
            "source_sha": self.source,
            "request_ref": "refs/heads/chatgpt-requests",
            "request_id": REQUEST,
            "request_path": REQUEST_PATH,
            "actor": "approved-test-dispatcher",
            "run_id": "123456",
            "run_attempt": "1",
        }
        self.ledger = self.root / "claims.sqlite3"

    def git(self, *args, data=None):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            input=data, capture_output=True, check=True,
        ).stdout.decode("ascii").strip()

    def prepare(self, payload=None, *, script=None, raw=None, mode="100644", extra=None):
        payload = self.payload if payload is None else payload
        if raw is None:
            raw = json.dumps(payload).encode("utf-8")
        self.git("read-tree", "--empty")
        request_blob = self.git("hash-object", "-w", "--stdin", data=raw)
        self.git("update-index", "--add", "--cacheinfo", f"{mode},{request_blob},{REQUEST_PATH}")
        binding = dict(self.context)
        script_record = None
        if script is not None:
            oid = self.git("hash-object", "-w", "--stdin", data=script)
            self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},{SCRIPT_PATH}")
            script_record = {"path": SCRIPT_PATH, "blob": oid,
                             "sha256": hashlib.sha256(script).hexdigest()}
        for path, data in (extra or {}).items():
            oid = self.git("hash-object", "-w", "--stdin", data=data)
            self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},{path}")
        binding["request_commit"] = self.git("commit-tree", self.git("write-tree"), "-m", "request")
        self.git("read-tree", "HEAD")
        approval = {
            "schema": "dcoir.chatgpt_exec_approval.v1",
            "approval_id": "approval-123",
            "approver": "test-operator",
            "approved_at_utc": "2026-12-04T10:00:00Z",
            **binding,
            "request_blob": request_blob,
            "request_sha256": hashlib.sha256(raw).hexdigest(),
            "script": script_record,
        }
        return approval, binding

    def test_exact_approved_request_and_durable_claim(self):
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        authority.initialize_local_claim_ledger(self.ledger)
        receipt = authority.authorize_and_claim(self.repo, self.ledger, approval, context)
        self.assertEqual(receipt["result"], "claimed")
        self.assertEqual(receipt["request_sha256"], approval["request_sha256"])
        self.assertEqual(receipt["approval_id"], approval["approval_id"])
        self.assertNotIn("command", receipt)
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)
        with self.assertRaises(authority.ContractError):
            authority.initialize_local_claim_ledger(self.ledger)

    def test_rejects_missing_approval_and_context_mismatch(self):
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        for bad in (None, {}, self.payload):
            with self.assertRaises(authority.ContractError):
                authority.validate_approved_request(self.repo, bad, context)
        for key, value in (("actor", "other"), ("run_attempt", "2"),
                           ("source_sha", "b"*40), ("source_ref", "refs/heads/untrusted"),
                           ("request_commit", self.source), ("request_ref", "refs/heads/main"),
                           ("event_name", "pull_request_target")):
            with self.subTest(key=key):
                with self.assertRaises(authority.ContractError):
                    authority.validate_approved_request(self.repo, approval, {**context, key: value})

    def test_rejects_wrong_digest_nonregular_alias_and_duplicate_keys(self):
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        with self.assertRaises(authority.ContractError):
            authority.validate_approved_request(self.repo, {**approval, "request_sha256": "0"*64}, context)
        for kwargs in (
            {"mode": "120000"},
            {"extra": {REQUEST_PATH.upper(): b"alias"}},
            {"raw": json.dumps(self.payload).encode()[:-1] + b', "operator_approved": false}'},
        ):
            with self.subTest(kwargs=kwargs):
                approval, context = self.prepare(**kwargs)
                with self.assertRaises(authority.ContractError):
                    authority.validate_approved_request(self.repo, approval, context)

    def test_script_identity_is_exact_and_no_mixed_command(self):
        import validate_chatgpt_exec_authority as authority
        payload = dict(self.payload)
        payload.pop("command")
        payload["script_path"] = SCRIPT_PATH
        approval, context = self.prepare(payload, script=b"Write-Output 'test'")
        receipt = authority.validate_approved_request(self.repo, approval, context)
        self.assertEqual(receipt["script"], approval["script"])
        for bad in (None, {**approval["script"], "sha256": "0"*64}):
            with self.assertRaises(authority.ContractError):
                authority.validate_approved_request(self.repo, {**approval, "script": bad}, context)
        approval, context = self.prepare({**payload, "command": "other"}, script=b"test")
        with self.assertRaises(authority.ContractError):
            authority.validate_approved_request(self.repo, approval, context)

    def test_rejects_new_attempt_for_consumed_request_even_with_new_approval(self):
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        authority.initialize_local_claim_ledger(self.ledger)
        authority.authorize_and_claim(self.repo, self.ledger, approval, context)
        context = {**context, "run_attempt": "2"}
        approval = {**approval, "run_attempt": "2", "approval_id": "approval-124"}
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)

    def test_rejects_misconfigured_ledger_and_silently_ignored_insert(self):
        import sqlite3
        from contextlib import closing
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        authority.initialize_local_claim_ledger(self.ledger)
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute("CREATE TRIGGER ignore_claim BEFORE INSERT ON request_claims BEGIN SELECT RAISE(IGNORE); END")
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)
        with closing(sqlite3.connect(self.ledger)) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM request_claims").fetchone()[0], 0)
            db.execute("DROP TRIGGER ignore_claim")
            db.execute("DROP TABLE request_claims")
            db.execute("CREATE TABLE request_claims (repository TEXT, request_key TEXT, approval_id TEXT, run_id TEXT, run_attempt TEXT, receipt TEXT)")
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)

    def test_atomic_claim_one_winner_and_missing_ledger_fail_closed(self):
        import validate_chatgpt_exec_authority as authority
        approval, context = self.prepare()
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)
        self.assertFalse(self.ledger.exists())
        authority.initialize_local_claim_ledger(self.ledger)

        def attempt(_):
            try:
                authority.authorize_and_claim(self.repo, self.ledger, approval, context)
                return True
            except authority.ContractError:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)
        with self.assertRaises(authority.ContractError):
            authority.authorize_and_claim(self.repo, self.ledger, approval, context)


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

    def test_production_dispatch_and_policy_mismatches(self):
        from validate_chatgpt_exec_production_authority import ContractError
        policy, dispatch = self.production_fixture()
        for key, value in (("actor_id", 99), ("triggering_actor_id", 99),
                           ("run_attempt", 2), ("run_attempt", True),
                           ("source_sha", "b" * 40), ("source_ref", "refs/heads/other"),
                           ("workflow_id", 999), ("event_name", "push"),
                           ("data_repository_id", 999), ("request_ref", "refs/heads/main"),
                           ("request_id", "Prod-fixture-001"), ("policy_sha256", "0" * 64)):
            with self.subTest(key=key):
                with self.assertRaises(ContractError):
                    self.production_proposal(policy, {**dispatch, key: value})
        for change in ({"data_repository": "malwaredevil/dcoir-ops-data-canary"},
                       {"data_repository_id": policy["source_repository_id"]},
                       {"claim_environment_id": policy["report_environment_id"]},
                       {"workflow_sha256": "0"*64},
                       {"profile": {**policy["profile"], "credential_mode": "writer"}},
                       {"profile": {**policy["profile"], "script_sha256": True}}):
            from validate_chatgpt_exec_github_claim import canonical
            bad = {**policy, **change}
            context = {**dispatch, **{k: v for k, v in change.items() if k in dispatch},
                       "policy_sha256": hashlib.sha256(canonical(bad)).hexdigest()}
            with self.subTest(change=change):
                with self.assertRaises(ContractError):
                    self.production_proposal(bad, context)

    def test_production_malformed_and_unapproved_inputs(self):
        from validate_chatgpt_exec_production_authority import ContractError
        for kwargs in (
            {"payload_changes": {"operator_approved": True}},
            {"payload_changes": {"command": "Write-Output 'not permitted'"}},
            {"payload_changes": {"profile": "admin"}},
            {"payload_changes": {"arguments": ["unexpected"]}},
            {"payload_changes": {"inputs": []}},
            {"payload_changes": {"inputs": [{"path": "../input.txt", "sha256": "0"*64}]}},
            {"payload_changes": {"inputs": [{"path": ".github/chatgpt_staging/exec_inputs/prod-fixture-001/input.txt", "sha256": "0"*64}]}},
            {"options": {"timeout_seconds": True}},
            {"options": {"timeout_seconds": 121}},
            {"options": {"cleanup_request_after_run": 1}},
            {"options": {"extra": "ambient"}},
            {"raw": b'{"schema":"x","schema":"y"}'},
            {"request_mode": "120000"},
            {"extra": {".github/chatgpt_staging/exec_requests/PROD-FIXTURE-001.json": b"alias"}},
            {"extra": {".github/chatgpt_staging/exec_inputs/prod-fixture-001/undeclared.txt": b"extra"}},
        ):
            with self.subTest(kwargs=kwargs):
                policy, dispatch = self.production_fixture(**kwargs)
                with self.assertRaises(ContractError):
                    self.production_proposal(policy, dispatch)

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

    def test_production_rejects_bad_or_changing_approval_evidence(self):
        from copy import deepcopy
        from validate_chatgpt_exec_production_authority import ContractError
        policy, dispatch = self.production_fixture()
        digest = self.production_proposal(policy, dispatch)["proposal_sha256"]
        good = self.production_observation(policy, dispatch, digest)
        changes = (
            ("reviews", []), ("reviews", good["reviews"] * 2),
            ("protection_sha256", "0"*64), ("request_tip", "0"*40),
            ("data_repository_id", 55), ("policy_sha256", "0"*64),
            ("run", {**good["run"], "status": "completed", "conclusion": "success"}),
            ("run", {**good["run"], "run_attempt": True}),
            ("run", {**good["run"], "head_sha": "0"*40}),
        )
        for key, value in changes:
            with self.subTest(key=key):
                bad = {**good, key: value}
                with self.assertRaises(ContractError):
                    self.production_approved(policy, dispatch, digest, bad)
                with self.assertRaises(ContractError):
                    self.production_approved(policy, dispatch, digest, good, bad)
        for key, value in (("state", "rejected"), ("comment", "approved"),
                           ("user", {"id": policy["reviewer_id"], "type": "Bot"}),
                           ("user", {"id": True, "type": "User"}),
                           ("environments", [{"id": policy["report_environment_id"]}])):
            bad = deepcopy(good)
            bad["reviews"][0][key] = value
            with self.subTest(review=key):
                with self.assertRaises(ContractError):
                    self.production_approved(policy, dispatch, digest, good, bad)
        with self.assertRaises(ContractError):
            self.production_approved(policy, dispatch, "0"*64, good)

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

    def test_production_malformed_numeric_and_structural_evidence(self):
        from validate_chatgpt_exec_production_authority import ContractError
        for raw in (b'{"x":1e309}', b'{"x":' + b"9"*4500 + b'}',
                    b'{"x":' + b"["*40 + b"0" + b"]"*40 + b'}'):
            policy, dispatch = self.production_fixture(raw=raw)
            with self.subTest(raw=raw[:30]), self.assertRaises(ContractError):
                self.production_proposal(policy, dispatch)
        policy, dispatch = self.production_fixture()
        digest = self.production_proposal(policy, dispatch)["proposal_sha256"]
        good = self.production_observation(policy, dispatch, digest)
        with self.assertRaises(ContractError):
            self.production_approved(policy, dispatch, digest, {**good, "reviews": tuple(good["reviews"])})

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

    def test_production_rejects_empty_tree_and_corrupt_object_bytes(self):
        import zlib
        from validate_chatgpt_exec_production_authority import ContractError
        policy, dispatch = self.production_fixture()
        original = dispatch["request_commit"]
        empty = self.git("hash-object", "-t", "tree", "-w", "--stdin", data=b"")
        root = self.git("ls-tree", original) + "\n040000 tree " + empty + "\tunexpected\n"
        tree = self.git("mktree", data=root.encode("ascii"))
        commit = self.git("commit-tree", tree, "-m", "undeclared empty tree")
        with self.assertRaises(ContractError):
            self.production_proposal(policy, {**dispatch, "request_commit": commit})
        proposal = self.production_proposal(policy, dispatch)
        oid = proposal["inputs"][0]["blob"]
        obj = self.repo / ".git" / "objects" / oid[:2] / oid[2:]
        self.assertTrue(obj.is_file())
        obj.chmod(0o600)
        obj.write_bytes(zlib.compress(b"blob 14\x00tampered input"))
        with self.assertRaises(ContractError):
            self.production_proposal(policy, dispatch)

    def test_production_tree_reads_are_bounded(self):
        from unittest.mock import patch
        import chatgpt_exec_production_git as production_git
        policy, dispatch = self.production_fixture()
        source = policy["source_sha"]
        output = production_git.git_read(
            self.repo, "ls-tree", "-r", "-t", "-z", "--full-tree", source)
        with patch.object(production_git, "MAX_SOURCE_TREE", len(output)):
            self.assertTrue(production_git.read_source_tree(self.repo, source))
        with patch.object(production_git, "MAX_SOURCE_TREE", len(output) - 1):
            with self.assertRaises(production_git.ContractError):
                self.production_proposal(policy, dispatch)

        blob = self.git("hash-object", "-w", "--stdin", data=b"extra")
        entries = "".join(f"100644 blob {blob}\tentry-{i:04d}\n" for i in range(600))
        large = self.git("mktree", data=entries.encode("ascii"))
        root = self.git("mktree", data=f"040000 tree {large}\t.github\n".encode("ascii"))
        for tree, path in ((large, ".github/file"), (root, ".github/file")):
            with self.subTest(tree=tree), patch.object(
                    production_git, "git_read", wraps=production_git.git_read) as read:
                with self.assertRaises(production_git.ContractError):
                    production_git.data_leaf(self.repo, tree, path)
                self.assertNotIn((self.repo, "cat-file", "tree", large),
                                 [call.args for call in read.call_args_list])
        original_entries = self.git("ls-tree", dispatch["request_commit"]) + "\n"
        large_root = self.git("mktree", data=(original_entries + entries).encode("ascii"))
        commit = self.git("commit-tree", large_root, "-m", "oversized data snapshot")
        with patch.object(production_git, "git_read", wraps=production_git.git_read) as read:
            with self.assertRaises(production_git.ContractError):
                self.production_proposal(policy, {**dispatch, "request_commit": commit})
            self.assertNotIn((self.repo, "cat-file", "tree", large_root),
                             [call.args for call in read.call_args_list])

if __name__ == "__main__":
    unittest.main()
