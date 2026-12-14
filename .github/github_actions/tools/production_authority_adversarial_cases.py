"""Offline production authorization regression mixin."""
from __future__ import annotations

import hashlib


class ProductionAdversarialCases:
    """Hostile and malformed-evidence regression cases."""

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
