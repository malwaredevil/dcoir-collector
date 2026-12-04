#!/usr/bin/env python3
"""Synthetic canary request preparation; mocked API, no live credentials."""
from __future__ import annotations

import base64
import copy
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_chatgpt_exec_github_claim as fixtures

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
DATA = "malwaredevil/dcoir-ops-data-canary"
WORKFLOW = ".github/workflows/manual-chatgpt-exec-claim-canary.yml"
REQUEST = fixtures.REQUEST
COMMIT = "b" * 40
REF = "refs/heads/chatgpt-requests"
PATH = f".github/chatgpt_staging/exec_requests/{REQUEST}.json"


def tree_objects(path, blob):
    entries = []
    parts = path.split("/")
    child = blob
    for i in range(len(parts)-1, -1, -1):
        is_leaf = i == len(parts)-1
        mode = "100644" if is_leaf else "040000"
        raw_mode = "100644" if is_leaf else "40000"
        oid = fixtures.git_oid("tree", f"{raw_mode} {parts[i]}\0".encode("ascii") + bytes.fromhex(child))
        entry = {"path": "/".join(parts[:i+1]), "mode": mode,
                 "type": "blob" if is_leaf else "tree", "sha": child}
        entries.append(entry)
        child = oid
    return child, list(reversed(entries))


class MockPreparation:
    def __init__(self):
        m = fixtures.MockRest()
        self.policy = {**m.policy, "workflow_path": WORKFLOW, "data_repository": DATA}
        self.run = {**m.run, "path": WORKFLOW}
        self.payload = fixtures.canonical({
            "schema": "dcoir.chatgpt_exec_canary_request.v1",
            "request_id": REQUEST,
            "operation": "fixed-sentinel",
        })
        self.rebuild()
        self.repo = {"id": fixtures.DATA_ID, "full_name": DATA, "private": True,
                     "visibility": "private", "fork": False, "archived": False}
        self.ref = {"ref": REF, "object": {"type": "commit", "sha": COMMIT}}
        self.calls = []
        self.ref_reads = 0
        self.change_ref = False
        self.change_run = False
        self.run_reads = 0

    def rebuild(self):
        self.blob = fixtures.git_oid("blob", self.payload)
        self.tree_sha, entries = tree_objects(PATH, self.blob)
        entries[-1]["size"] = len(self.payload)
        self.tree = {"sha": self.tree_sha, "truncated": False, "tree": entries}
        self.commit = {"sha": COMMIT, "tree": {"sha": self.tree_sha}}
        self.blob_response = {"sha": self.blob, "encoding": "base64",
                              "size": len(self.payload),
                              "content": base64.encodebytes(self.payload).decode("ascii")}

    def source_api(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "GET" and body is None
        assert path == f"/repos/{fixtures.SOURCE}/actions/runs/{fixtures.RUN}"
        self.run_reads += 1
        if self.change_run and self.run_reads > 1:
            return 200, {**self.run, "run_attempt": 2}
        return 200, copy.deepcopy(self.run)

    def data_api(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "GET" and body is None
        prefix = "/repos/" + DATA
        if path == prefix:
            return 200, copy.deepcopy(self.repo)
        if path == prefix + "/git/ref/heads/chatgpt-requests":
            self.ref_reads += 1
            if self.change_ref and self.ref_reads > 1:
                return 200, {**self.ref, "object": {"type": "commit", "sha": "0"*40}}
            return 200, copy.deepcopy(self.ref)
        if path == prefix + "/git/commits/" + COMMIT:
            return 200, copy.deepcopy(self.commit)
        if path == prefix + "/git/trees/" + self.tree_sha + "?recursive=1":
            return 200, copy.deepcopy(self.tree)
        if path == prefix + "/git/blobs/" + self.blob:
            return 200, copy.deepcopy(self.blob_response)
        raise AssertionError(path)


class PreparationTests(unittest.TestCase):
    def prepare(self, m, **overrides):
        import prepare_chatgpt_exec_canary as contract
        args = {"policy": m.policy, "request_id": REQUEST, "request_commit": COMMIT,
                "run_id": fixtures.RUN, "run_attempt": 1, "checkout_sha": m.policy["source_sha"],
                "source_api": m.source_api, "data_api": m.data_api}
        return contract.prepare_canary(**(args | overrides))

    def reject(self, m, **overrides):
        import prepare_chatgpt_exec_canary as contract
        with self.assertRaises(contract.ContractError):
            self.prepare(m, **overrides)
        self.assertTrue(all(method == "GET" for method, _ in m.calls))

    def test_exact_frozen_request_and_digest(self):
        import validate_chatgpt_exec_github_claim as claim
        m = MockPreparation()
        result = self.prepare(m)
        expected = {"request_id": REQUEST, "request_ref": REF, "request_path": PATH,
                    "request_commit": COMMIT, "request_blob": m.blob,
                    "request_sha256": hashlib.sha256(m.payload).hexdigest(),
                    "script": None, "run_id": fixtures.RUN, "run_attempt": 1}
        self.assertEqual(result["request"], expected)
        self.assertEqual(result["approval_sha256"], claim.approval_digest(m.policy, expected))
        self.assertEqual(result["operation"], "fixed-sentinel")
        self.assertEqual(result["result"], "prepared")
        self.assertNotIn("command", result)
        self.assertGreaterEqual(m.ref_reads, 2)
        self.assertGreaterEqual(m.run_reads, 2)

    def test_rejects_noncanonical_or_arbitrary_request(self):
        for payload in (
            b'{"operation":"arbitrary","request_id":"issue642-claim"}',
            b'{"operation":"fixed-sentinel","operation":"fixed-sentinel"}',
            b'{"operation":"fixed-sentinel","request_id":"issue642-claim","schema":"dcoir.chatgpt_exec_canary_request.v1","command":"echo anything"}',
            b" " + MockPreparation().payload,
            b"{}",
        ):
            m = MockPreparation()
            m.payload = payload
            m.rebuild()
            self.reject(m)

    def test_rejects_noncanonical_tree_or_blob(self):
        for variant in ("extra", "alias", "truncated", "mode", "directory-sha",
                        "commit-sha", "blob-sha", "blob-size", "blob-content", "duplicate"):
            m = MockPreparation()
            if variant == "extra":
                m.tree["tree"].append({"path": "source.py", "mode": "100644", "type": "blob"})
            elif variant == "alias":
                m.tree["tree"][-1]["path"] = PATH.upper()
            elif variant == "truncated":
                m.tree["truncated"] = True
            elif variant == "mode":
                m.tree["tree"][-1]["mode"] = "120000"
            elif variant == "directory-sha":
                m.tree["tree"][0]["sha"] = "0"*40
            elif variant == "commit-sha":
                m.commit["sha"] = "0"*40
            elif variant == "blob-sha":
                m.blob_response["sha"] = "0"*40
            elif variant == "blob-size":
                m.blob_response["size"] += 1
            elif variant == "blob-content":
                m.blob_response["content"] = base64.b64encode(b"tampered").decode("ascii")
            else:
                m.tree["tree"].append(copy.deepcopy(m.tree["tree"][-1]))
            with self.subTest(variant=variant):
                self.reject(m)

    def test_rejects_wrong_repository_ref_or_dispatch(self):
        for field, value in (("id", 1), ("private", False), ("full_name", "example/other")):
            m = MockPreparation()
            m.repo[field] = value
            self.reject(m)
        for field, value in (("head_sha", "0"*40), ("head_branch", "other"),
                             ("event", "push"), ("run_attempt", 2),
                             ("actor", {"id": 1}), ("status", "completed"),
                             ("conclusion", "cancelled")):
            m = MockPreparation()
            m.run[field] = value
            self.reject(m)
        m = MockPreparation()
        m.ref["object"]["sha"] = "0"*40
        self.reject(m)
        for key, value in (("request_commit", "HEAD"), ("request_id", "../escape"),
                           ("run_attempt", True), ("run_attempt", 2),
                           ("checkout_sha", "0"*40)):
            self.reject(MockPreparation(), **{key: value})

    def test_rejects_intervening_ref_or_run_change(self):
        for field in ("change_ref", "change_run"):
            m = MockPreparation()
            setattr(m, field, True)
            self.reject(m)

    def test_rejects_internal_fork_or_archived_destination(self):
        for key, value in (("visibility", "internal"), ("fork", True),
                           ("archived", True), ("visibility", None)):
            m = MockPreparation()
            m.repo[key] = value
            with self.subTest(key=key, value=value):
                self.reject(m)

    def test_rejects_valid_but_different_trusted_policy(self):
        for key, value in (("workflow_path", ".github/workflows/chatgpt-exec.yml"),
                           ("data_repository", "example/other-private"),
                           ("source_repository_id", 1), ("reviewer_id", True)):
            m = MockPreparation()
            m.policy[key] = value
            self.reject(m)
            self.assertEqual(m.calls, [])

    def test_native_git_matches_exact_synthetic_tree(self):
        m = MockPreparation()
        with tempfile.TemporaryDirectory(prefix="canary-request-") as tmp:
            repo = Path(tmp) / "repo.git"
            subprocess.run(["git", "init", "--quiet", "--bare", "--object-format=sha1", str(repo)],
                           check=True, capture_output=True)
            def git(*args, data=None):
                return subprocess.run(["git", "-C", str(repo), *args], input=data,
                                      check=True, capture_output=True).stdout.decode("ascii").strip()
            blob = git("hash-object", "-w", "--stdin", data=m.payload)
            self.assertEqual(blob, m.blob)
            child = blob
            for i, leaf in enumerate(reversed(PATH.split("/"))):
                mode_kind = "100644 blob" if i == 0 else "040000 tree"
                child = git("mktree", data=f"{mode_kind} {child}\t{leaf}\n".encode("ascii"))
            self.assertEqual(child, m.tree_sha)
            self.assertEqual(git("for-each-ref", "--format=%(refname)"), "")


if __name__ == "__main__":
    unittest.main()
