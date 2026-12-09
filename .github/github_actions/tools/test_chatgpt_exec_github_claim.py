#!/usr/bin/env python3
"""Mocked REST contract tests; no network, credentials or command execution."""
from __future__ import annotations

import base64
import concurrent.futures
import copy
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
SOURCE = "malwaredevil/dcoir-collector"
DATA = "example/private-report-canary"
SOURCE_ID = 1195607911
DATA_ID = 123456789
REQUEST = "issue642-claim"
RUN = 987654321
COMMIT = "e" * 40


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def git_oid(kind, data):
    return hashlib.sha1(f"{kind} {len(data)}\0".encode("ascii") + data).hexdigest()


class MockRest:
    """Minimal thread-safe mock of exact REST endpoints used by the adapter."""

    def __init__(self):
        self.policy = {
            "source_repository": SOURCE, "source_repository_id": SOURCE_ID,
            "source_sha": "a" * 40, "workflow_id": 123,
            "workflow_path": ".github/workflows/chatgpt-exec.yml",
            "actor_id": 456, "reviewer_id": 789, "environment_id": 321,
            "data_repository": DATA, "data_repository_id": DATA_ID,
        }
        self.request = {
            "request_id": REQUEST, "request_ref": "refs/heads/chatgpt-requests",
            "request_path": f".github/chatgpt_staging/exec_requests/{REQUEST}.json",
            "request_commit": "b" * 40, "request_blob": "c" * 40,
            "request_sha256": "d" * 64, "script": None,
            "run_id": RUN, "run_attempt": 1,
        }
        self.run = {
            "id": RUN, "run_attempt": 1, "workflow_id": 123,
            "event": "workflow_dispatch", "head_sha": "a" * 40,
            "head_branch": "main", "path": self.policy["workflow_path"],
            "repository": {"id": SOURCE_ID, "full_name": SOURCE},
            "head_repository": {"id": SOURCE_ID, "full_name": SOURCE},
            "actor": {"id": 456}, "triggering_actor": {"id": 456},
            "status": "in_progress", "conclusion": None,
        }
        self.digest = hashlib.sha256(canonical({
            "schema": "dcoir.chatgpt_exec_approval_digest.v1",
            "policy": self.policy, "request": self.request,
        })).hexdigest()
        self.reviews = [{
            "state": "approved", "comment": "approve-chatgpt-exec sha256:" + self.digest,
            "environments": [{"id": 321, "created_at": "not-an-approval-time"}],
            "user": {"id": 789, "type": "User"},
        }]
        self.receipt = {
            "schema": "dcoir.chatgpt_exec_claim_record.v1",
            "approval_sha256": self.digest, "source_repository_id": SOURCE_ID,
            "data_repository_id": DATA_ID, "request_id": REQUEST,
            "run_id": RUN, "run_attempt": 1, "reviewer_id": 789,
            "environment_id": 321,
        }
        self.data_repo = {"id": DATA_ID, "full_name": DATA, "private": True}
        self.blob = canonical(self.receipt)
        self.blob_sha = git_oid("blob", self.blob)
        self.tree_sha = git_oid("tree", b"100644 claim.json\0" + bytes.fromhex(self.blob_sha))
        self.commit = {"sha": COMMIT, "tree": {"sha": self.tree_sha}, "parents": [],
                       "message": "ChatGPT Exec claim"}
        self.tree = {"sha": self.tree_sha, "truncated": False, "tree": [
            {"path": "claim.json", "mode": "100644", "type": "blob",
             "sha": self.blob_sha, "size": len(self.blob)}
        ]}
        self.blob_response = {
            "sha": self.blob_sha, "encoding": "base64", "size": len(self.blob),
            "content": base64.encodebytes(self.blob).decode("ascii"),
        }
        key = hashlib.sha256(canonical([SOURCE_ID, REQUEST.casefold()])).hexdigest()
        self.ref = "refs/tags/chatgpt-exec-claims/" + key
        self.ref_value = {"ref": self.ref, "object": {"type": "commit", "sha": COMMIT}}
        self.exists = False
        self.posts = 0
        self.calls = []
        self.post_status = 201
        self.lose_ack = False
        self.bad_readback = False
        self.bad_create_response = False
        self.rerun_after_post = False
        self.barrier = None
        self.lock = threading.Lock()

    def source_api(self, method, path, body=None):
        self.calls.append(("source", method, path))
        assert method == "GET" and body is None
        prefix = f"/repos/{SOURCE}/actions/runs/{RUN}"
        if path == prefix:
            return 200, copy.deepcopy(self.run)
        if path == prefix + "/approvals":
            return 200, copy.deepcopy(self.reviews)
        raise AssertionError(path)

    def data_api(self, method, path, body=None):
        self.calls.append(("data", method, path))
        prefix = f"/repos/{DATA}"
        if method == "POST":
            assert path == prefix + "/git/refs"
            assert body == {"ref": self.ref, "sha": COMMIT}
            with self.lock:
                self.posts += 1
                if self.exists:
                    return 422, {}
                if self.post_status != 201:
                    return self.post_status, {}
                self.exists = True
                if self.rerun_after_post:
                    self.run["run_attempt"] = 2
                if self.lose_ack:
                    raise TimeoutError("synthetic lost acknowledgement")
                if self.bad_create_response:
                    return 201, {"ref": self.ref, "object": {"type": "tag", "sha": COMMIT}}
                return 201, copy.deepcopy(self.ref_value)
        assert method == "GET" and body is None
        if path == prefix:
            return 200, copy.deepcopy(self.data_repo)
        if path == prefix + "/git/commits/" + COMMIT:
            return 200, copy.deepcopy(self.commit)
        if path == prefix + "/git/trees/" + self.tree_sha:
            return 200, copy.deepcopy(self.tree)
        if path == prefix + "/git/blobs/" + self.blob_sha:
            return 200, copy.deepcopy(self.blob_response)
        if path == prefix + "/git/ref/" + self.ref.removeprefix("refs/"):
            with self.lock:
                exists = self.exists
            if not exists:
                if self.barrier is not None:
                    self.barrier.wait(timeout=5)
                return 404, {}
            if self.bad_readback:
                return 200, {"ref": self.ref, "object": {"type": "commit", "sha": "0"*40}}
            return 200, copy.deepcopy(self.ref_value)
        raise AssertionError(path)


class GithubClaimTests(unittest.TestCase):
    def claim(self, m):
        import validate_chatgpt_exec_github_claim as contract
        from claim_chatgpt_exec_once import claim_once
        return claim_once(m.policy, m.request, COMMIT, m.source_api, m.data_api)

    def reject(self, m, posts=0):
        import validate_chatgpt_exec_github_claim as contract
        with self.assertRaises(contract.ContractError):
            self.claim(m)
        self.assertEqual(m.posts, posts)

    def test_digest_and_approval_are_exact_and_no_timestamp_invented(self):
        import validate_chatgpt_exec_github_claim as contract
        m = MockRest()
        self.assertEqual(contract.approval_digest(m.policy, m.request), m.digest)
        receipt = contract.normalize_approval(m.policy, m.request, m.run, m.reviews)
        self.assertEqual(receipt, m.receipt)
        self.assertNotIn("approved_at_utc", receipt)
        self.assertEqual(contract.claim_reference(m.policy, m.request), m.ref)

    def test_fresh_create_and_readback_only(self):
        m = MockRest()
        r = self.claim(m)
        self.assertEqual(r["result"], "claimed")
        self.assertEqual(r["claim_ref"], m.ref)
        self.assertEqual(r["claim_commit"], COMMIT)
        self.assertEqual(r["record"], m.receipt)
        self.assertTrue(m.exists)
        self.reject(m, posts=1)
        self.assertTrue(all(method in ("GET", "POST") for _, method, _ in m.calls))

    def test_rejects_mismatched_review_and_run(self):
        for field, value in (("id", RUN+1), ("run_attempt", 2),
                             ("head_sha", "0"*40), ("event", "pull_request_target"),
                             ("actor", {"id": 1234}), ("triggering_actor", {"id": 1234}),
                             ("head_repository", {"id": DATA_ID, "full_name": DATA}),
                             ("status", "completed"), ("conclusion", "cancelled"),
                             ("workflow_id", 124)):
            with self.subTest(field=field):
                m = MockRest()
                m.run[field] = value
                self.reject(m)
        for field, value in (("state", "rejected"), ("comment", "approved"),
                             ("user", {"id": 789, "type": "Bot"}),
                             ("user", {"id": 1234, "type": "User"}),
                             ("environments", [{"id": 322}])):
            with self.subTest(review=field, value=value):
                m = MockRest()
                m.reviews[0][field] = value
                self.reject(m)
        for count in (0, 2):
            m = MockRest()
            m.reviews *= count
            self.reject(m)

    def test_digest_binds_request_bytes_script_and_exact_identity(self):
        import validate_chatgpt_exec_github_claim as contract
        m = MockRest()
        for field, value in (("request_sha256", "0"*64),
                             ("request_commit", "f"*40), ("run_id", RUN+1),
                             ("script", {"path": ".github/chatgpt_staging/exec_scripts/test.ps1",
                                         "blob": "a"*40, "sha256": "b"*64})):
            with self.subTest(field=field):
                altered = {**m.request, field: value}
                self.assertNotEqual(contract.approval_digest(m.policy, altered), m.digest)
                with self.assertRaises(contract.ContractError):
                    contract.normalize_approval(m.policy, altered, m.run, m.reviews)
        upper = {**m.request, "request_id": REQUEST.upper(),
                 "request_path": f".github/chatgpt_staging/exec_requests/{REQUEST.upper()}.json"}
        self.assertEqual(contract.claim_reference(m.policy, upper), m.ref)

    def test_rejects_invalid_policy_request_and_public_destination(self):
        for field, value in (("request_id", "../unsafe"), ("run_attempt", True),
                             ("request_ref", "refs/heads/main"), ("request_path", "other.json"),
                             ("run_attempt", 2), ("run_id", "987654321")):
            m = MockRest()
            m.request[field] = value
            self.reject(m)
        for field, value in (("data_repository_id", SOURCE_ID),
                             ("data_repository", SOURCE), ("reviewer_id", True)):
            m = MockRest()
            m.policy[field] = value
            self.reject(m)
        m = MockRest()
        m.data_repo["private"] = False
        self.reject(m)

    def test_rejects_wrong_claim_object_before_creation(self):
        for change in ("wrong-commit", "parents", "truncated", "extra", "mode", "content"):
            m = MockRest()
            if change == "wrong-commit":
                m.commit["sha"] = "0"*40
            elif change == "parents":
                m.commit["parents"] = [{"sha": "0"*40}]
            elif change == "truncated":
                m.tree["truncated"] = True
            elif change == "extra":
                m.tree["tree"].append({"path": "source.py", "mode": "100644", "type": "blob"})
            elif change == "mode":
                m.tree["tree"][0]["mode"] = "100755"
            else:
                m.blob_response["content"] = base64.b64encode(b"tampered").decode("ascii")
            with self.subTest(change=change):
                self.reject(m)

    def test_failure_and_uncertainty_never_retry_or_grant_execution(self):
        for status in (200, 202, 403, 409, 422, 500):
            m = MockRest()
            m.post_status = status
            self.reject(m, posts=1)
        for field in ("lose_ack", "bad_readback", "bad_create_response", "rerun_after_post"):
            m = MockRest()
            setattr(m, field, True)
            self.reject(m, posts=1)
            self.assertTrue(m.exists)
            self.reject(m, posts=1)

    def test_rejects_unexpected_claim_commit_message(self):
        m = MockRest()
        m.commit["message"] = "Unapproved command or other arbitrary content"
        self.reject(m)

    def test_claim_tree_identity_matches_native_bare_git(self):
        import validate_chatgpt_exec_github_claim as contract
        m = MockRest()
        with tempfile.TemporaryDirectory(prefix="claim-object-") as tmp:
            repo = Path(tmp) / "claims.git"
            subprocess.run(["git", "init", "--quiet", "--bare", "--object-format=sha1", str(repo)],
                           capture_output=True, check=True)
            def git(*args, data=None):
                return subprocess.run(["git", "-C", str(repo), *args], input=data,
                                      capture_output=True, check=True).stdout
            blob = git("hash-object", "-w", "--stdin", data=m.blob).decode("ascii").strip()
            self.assertEqual(blob, m.blob_sha)
            tree = git("mktree", data=f"100644 blob {blob}\tclaim.json\n".encode("ascii")).decode("ascii").strip()
            self.assertEqual(tree, m.tree_sha)
            self.assertEqual(contract.git_oid("tree", git("cat-file", "tree", tree)), tree)
            self.assertEqual(git("cat-file", "blob", blob), m.blob)
            self.assertEqual(git("for-each-ref", "--format=%(refname)"), b"")

    def test_concurrent_create_only_one_winner(self):
        import validate_chatgpt_exec_github_claim as contract
        m = MockRest()
        m.barrier = threading.Barrier(2)
        def contender(_):
            try:
                return self.claim(m)["result"] == "claimed"
            except contract.ContractError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(contender, range(2))), 1)
        self.assertEqual(m.posts, 2)
        self.assertTrue(m.exists)


if __name__ == "__main__":
    unittest.main()
