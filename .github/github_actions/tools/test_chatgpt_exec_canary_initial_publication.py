#!/usr/bin/env python3
"""Read-only proof of initial canary publication using real Git history."""
from __future__ import annotations

import contextlib
import copy
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_publication as publication
import test_chatgpt_exec_canary_contents as contents
import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_report_network as network
import test_chatgpt_report_transition as transition
from validate_chatgpt_report_candidate import ContractError, REPORT_ROOT, TARGET_REF


class InitialPublicationTests(unittest.TestCase):
    def setUp(self):
        self.p = publication.PublicationTests()
        self.p.setUp()
        self.addCleanup(self.p.doCleanups)
        self.f = self.p.f
        self.verified = self.f.validate()
        self.g = transition.TransitionTests()
        self.g.setUp()
        self.addCleanup(self.g.doCleanups)
        g = self.g
        self.request_id = self.f.m.request["request_id"]
        self.prefix = REPORT_ROOT + self.request_id + "/"
        self.seed = self.repo_files(self.verified["seed_files"])
        # Generate the first phase with the actual producer and identical
        # fixed context, not a reconstruction of the validator's logic.
        scratch = g.root / "phase-one"
        scratch.mkdir()
        report_root = ".github/chatgpt_staging/status_reports"
        env = {
            "GITHUB_REPOSITORY": self.f.m.policy["source_repository"],
            "GITHUB_SHA": self.f.m.policy["source_sha"],
            "GITHUB_RUN_ID": str(self.f.m.request["run_id"]),
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main",
        }
        cwd = Path.cwd()
        try:
            os.chdir(scratch)
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(contents.writer, "utc_now", return_value=artifacts.timestamp(10)), \
                    patch.object(sys, "argv", ["writer", "--workflow", "chatgpt-exec",
                        "--request-id", self.request_id, "--request-path", self.f.m.request["request_path"],
                        "--report-root", report_root, "--phase", "request-resolved",
                        "--result", "running", "--message", contents.MESSAGES[0]]):
                self.assertEqual(contents.writer.main(), 0)
        finally:
            os.chdir(cwd)
        self.phase_one = {path: (scratch / path).read_bytes().replace(b"\r\n", b"\n")
                          for path in self.seed}
        self.assertTrue(self.seed[self.prefix+"progress_history.jsonl"].startswith(
            self.phase_one[self.prefix+"progress_history.jsonl"]))
        self.first = g.commit(g.base, self.phase_one)
        self.first_head = g.commit(self.first, {"other/first.txt": b"unrelated\n"})
        self.second = g.commit(self.first_head, self.seed)
        self.second_head = g.commit(self.second, {"other/second.txt": b"unrelated\n"})
        self.latest = g.commit(self.second_head, {"other/third.txt": b"unrelated\n"})
        client = g.root / "readback.git"
        g.git("init", "--quiet", "--bare", "--object-format=sha1", str(client))
        self.transport = network.LocalTransport(client, g.remote)
        self.transport.data_repository_id = self.f.m.policy["data_repository_id"]
        self.set_tip(self.latest)
        self.receipt = copy.deepcopy(self.p.receipt)
        for row, observed, candidate, head in zip(self.receipt["phase_receipts"],
                (g.base, self.first), (self.first, self.second),
                (self.first_head, self.second_head)):
            row.update(observed_sha=observed, candidate_sha=candidate, remote_head_sha=head)

    def repo_files(self, files):
        return {REPORT_ROOT+path.removeprefix("chatgpt-exec/"): raw
                for path, raw in files.items()}

    def set_tip(self, commit):
        # Only the disposable fixture remote is mutated.
        self.g.git("push", "--quiet", "--force", "origin", commit+":"+TARGET_REF)

    def verify(self, receipt=None):
        try:
            from verify_chatgpt_exec_canary_initial_publication import verify_initial_publication
        except ModuleNotFoundError as exc:
            if exc.name != "verify_chatgpt_exec_canary_initial_publication":
                raise
            self.fail("Initial publication ancestry verifier is not implemented")
        return verify_initial_publication(
            self.transport, self.f.m.policy, self.f.m.request,
            self.receipt if receipt is None else receipt, self.verified)

    def test_exact_initial_ancestry_with_unrelated_advances(self):
        result = self.verify()
        self.assertEqual(result["initial_candidate_sha"], self.first)
        self.assertEqual(result["seed_candidate_sha"], self.second)
        self.assertEqual(result["remote_head_sha"], self.latest)
        self.assertEqual(result["publication_status"], "verified")
        self.assertEqual(result["phase"], "running-harness")
        self.assertEqual(self.transport.pushes, [])
        self.assertEqual(self.transport.tip(), self.latest)

    def test_forged_candidate_or_reported_head_does_not_prove_publication(self):
        for index, key, value in (
            (0, "candidate_sha", self.first_head),
            (0, "remote_head_sha", self.g.base),
            (1, "candidate_sha", self.second_head),
            (1, "remote_head_sha", self.first_head),
            (1, "remote_head_sha", "f"*40),
        ):
            receipt = copy.deepcopy(self.receipt)
            receipt["phase_receipts"][index][key] = value
            with self.subTest(index=index, key=key), self.assertRaises(ContractError):
                self.verify(receipt)

    def test_same_request_changes_and_aba_after_seed_are_denied(self):
        path = self.prefix+"workflow_report.md"
        altered = self.g.commit(self.latest, {path: self.seed[path]+b"tamper\n"})
        restored = self.g.commit(altered, {path:self.seed[path]})
        for tip in (altered, restored):
            self.set_tip(tip)
            with self.subTest(tip=tip), self.assertRaises(ContractError):
                self.verify()

    def test_same_request_aba_between_claim_phases_is_denied(self):
        path = self.prefix+"workflow_report.md"
        altered = self.g.commit(self.first_head, {path: self.phase_one[path]+b"tamper\n"})
        restored = self.g.commit(altered, {path: self.phase_one[path]})
        second = self.g.commit(restored, self.seed)
        self.set_tip(second)
        receipt = copy.deepcopy(self.receipt)
        receipt["phase_receipts"][1].update(candidate_sha=second, remote_head_sha=second)
        with self.assertRaises(ContractError):
            self.verify(receipt)

    def test_seed_commit_must_be_exact_bytes_and_scope(self):
        path = self.prefix+"workflow_report.md"
        for changes in (dict(self.seed, **{path:self.seed[path]+b"tamper\n"}),
                        dict(self.seed, **{self.prefix+"extra.txt":b"extra\n"})):
            second = self.g.commit(self.first_head, changes)
            self.set_tip(second)
            receipt = copy.deepcopy(self.receipt)
            receipt["phase_receipts"][1].update(candidate_sha=second, remote_head_sha=second)
            with self.assertRaises(ContractError):
                self.verify(receipt)

    def test_equal_tree_on_disconnected_or_nonlinear_history_is_not_proof(self):
        tree = self.g.git("rev-parse", self.latest+"^{tree}")
        disconnected = self.g.git("commit-tree", tree, "-m", "unrelated root")
        merged = self.g.git("commit-tree", tree, "-p", self.latest,
                            "-p", disconnected, "-m", "nonlinear readback")
        for tip in (disconnected, merged):
            self.assertEqual(self.g.git("rev-parse", tip+"^{tree}"), tree)
            self.set_tip(tip)
            with self.subTest(tip=tip), self.assertRaises(ContractError):
                self.verify()
        self.assertEqual(self.transport.pushes, [])

    def test_late_remote_advance_denies_stale_receipt(self):
        original = self.transport.fetch_tip
        def fetch_then_advance():
            value = original()
            self.set_tip(self.g.commit(self.latest, {"other/late.txt":b"later\n"}))
            return value
        with patch.object(self.transport, "fetch_tip", side_effect=fetch_then_advance):
            with self.assertRaises(ContractError):
                self.verify()
        self.assertEqual(self.transport.pushes, [])

    def test_seed_chain_must_descend_from_recorded_observed_head(self):
        tree = self.g.git("rev-parse", self.g.base+"^{tree}")
        disconnected = self.g.git("commit-tree", tree, "-m", "disconnected base")
        merged = self.g.git("commit-tree", tree, "-p", self.g.base,
                            "-p", disconnected, "-m", "nonlinear base")
        path = self.prefix+"workflow_report.md"
        altered = self.g.commit(self.g.base, {path: b"unobserved\n"})
        restored = self.g.commit(altered, {path: None})
        for base in (disconnected, merged, restored):
            first = self.g.commit(base, self.phase_one)
            second = self.g.commit(first, self.seed)
            self.set_tip(second)
            receipt = copy.deepcopy(self.receipt)
            receipt["phase_receipts"][0].update(candidate_sha=first, remote_head_sha=first)
            receipt["phase_receipts"][1].update(
                observed_sha=first, candidate_sha=second, remote_head_sha=second)
            with self.subTest(base=base), self.assertRaises(ContractError):
                self.verify(receipt)
        self.assertEqual(self.transport.pushes, [])

    def test_first_transition_can_rebase_over_unrelated_advance(self):
        base = self.g.commit(self.g.base, {"other/before.txt": b"unrelated\n"})
        first = self.g.commit(base, self.phase_one)
        second = self.g.commit(first, self.seed)
        self.set_tip(second)
        receipt = copy.deepcopy(self.receipt)
        receipt["phase_receipts"][0].update(candidate_sha=first, remote_head_sha=first)
        receipt["phase_receipts"][1].update(
            observed_sha=first, candidate_sha=second, remote_head_sha=second)
        self.assertEqual(self.verify(receipt)["remote_head_sha"], second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
