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


from production_authority_binding_cases import ProductionBindingCases
from production_authority_adversarial_cases import ProductionAdversarialCases


from production_policy_evidence_cases import ProductionPolicyEvidenceCases


from production_transport_cases import ProductionTransportCases


from production_claim_cases import ProductionClaimCases
from production_admission_cases import ProductionAdmissionCases
from production_publication_cases import ProductionPublicationCases
from production_compatibility_cases import ProductionCompatibilityCases
from production_finalizer_cases import ProductionFinalizerCases
from production_consumption_cases import ProductionConsumptionCases


class AuthorityTests(ProductionBindingCases, ProductionAdversarialCases, ProductionPolicyEvidenceCases, ProductionTransportCases, ProductionClaimCases, ProductionAdmissionCases, ProductionPublicationCases, ProductionCompatibilityCases, ProductionFinalizerCases, ProductionConsumptionCases, unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
