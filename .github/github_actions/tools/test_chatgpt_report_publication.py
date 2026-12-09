#!/usr/bin/env python3
"""Real-Git tests for the local-only report publication pilot."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_chatgpt_report_transition as fixtures

ROOT = Path(__file__).resolve().parents[3]
PUBLISHER = ROOT / ".github/scripts/validation/publish_chatgpt_report_local.py"
sys.path.insert(0, str(PUBLISHER.parent))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.TransitionTests("test_exact_first_phase_with_binding")
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        f = self.f
        f.git("update-ref", "refs/heads/main", f.base)
        f.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.remote_git("config", "receive.denyNonFastForwards", "true")
        self.remote_git("config", "receive.denyDeletes", "true")
        self.remote_git("update-ref", "refs/heads/main", f.base)

    def remote_git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.f.remote), *args],
            capture_output=True, check=True,
        ).stdout.decode("ascii").strip()

    def proposal(self, changes=None):
        f = self.f
        candidate = f.commit(f.base, f.snapshot(1) if changes is None else changes)
        f.git("read-tree", "HEAD")
        return candidate

    def publish(self, proposal, *, remote=None, required=True):
        f = self.f
        b = fixtures.BINDING
        return subprocess.run(
            [sys.executable, str(PUBLISHER),
             "--repo-root", str(f.repo), "--local-remote", str(remote or f.remote),
             "--observed", f.base, "--proposal", proposal,
             "--request-id", b["request_id"], "--run-id", b["github_run_id"],
             "--run-attempt", b["github_run_attempt"], "--event-sha", b["github_sha"],
             "--event-ref", b["github_ref"], *([] if required else ["--best-effort"])],
            capture_output=True, text=True,
        )

    def assert_verified(self, result):
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["result"], "pass")
        self.assertEqual(receipt["publication_status"], "verified")
        self.assertEqual(receipt["remote_head_sha"], self.remote_git("rev-parse", fixtures.TARGET))
        self.assertEqual(self.remote_git("rev-parse", "refs/heads/main"), self.f.base)
        return receipt

    def assert_rejected(self, result, *, expected_tip=None, required=True):
        self.assertEqual(result.returncode, 1 if required else 0, (result.stdout, result.stderr))
        self.assertNotIn('"publication_status": "verified"', result.stdout)
        self.assertNotIn('"result": "pass"', result.stdout)
        self.assertEqual(self.remote_git("rev-parse", fixtures.TARGET), expected_tip or self.f.base)

    def test_publishes_and_idempotently_reconciles_exact_proposal(self):
        proposal = self.proposal()
        receipt = self.assert_verified(self.publish(proposal))
        first = receipt["candidate_sha"]
        self.assertEqual(first, proposal)
        second = self.assert_verified(self.publish(proposal))
        self.assertEqual(second["candidate_sha"], first)
        self.assertEqual(second["publication_disposition"], "already_published")
        self.assertEqual(self.remote_git("rev-list", "--count", fixtures.TARGET), "2")
        self.assertEqual(self.f.git("status", "--porcelain"), "")

    def test_reconstructs_on_unrelated_advance_without_touching_main(self):
        f = self.f
        proposal = self.proposal()
        advanced = f.commit(f.base, {"other-report.md": b"concurrent"})
        f.git("push", "origin", f"{advanced}:{fixtures.TARGET}")
        f.git("read-tree", "HEAD")
        receipt = self.assert_verified(self.publish(proposal))
        candidate = receipt["candidate_sha"]
        self.assertEqual(self.remote_git("rev-parse", candidate + "^"), advanced)
        self.assertEqual(self.remote_git("show", candidate + ":other-report.md"), "concurrent")
        self.assertEqual(self.f.git("status", "--porcelain"), "")
        self.assert_verified(self.publish(proposal))
        self.assertEqual(self.remote_git("rev-list", "--count", fixtures.TARGET), "3")

    def test_equal_scope_cannot_reconcile_disconnected_nonlinear_or_aba_history(self):
        f = self.f
        changes = f.snapshot(1)
        proposal = self.proposal(changes)
        tree = f.git("rev-parse", f.base+"^{tree}")
        root = f.git("commit-tree", tree, "-m", "disconnected root")
        disconnected = f.commit(root, {"other-report.md": b"disconnected"})
        merged = f.git("commit-tree", tree, "-p", f.base, "-p", root, "-m", "merge")
        path = fixtures.REPORT + "/summary.md"
        altered = f.commit(f.base, {path: b"unobserved"})
        restored = f.commit(altered, {path: None})
        for base in (disconnected, merged, restored):
            candidate = f.commit(base, changes)
            f.git("read-tree", "HEAD")
            self.remote_git("fetch", "--no-tags", str(f.repo), candidate)
            self.remote_git("update-ref", fixtures.TARGET, candidate)
            with self.subTest(base=base):
                self.assert_rejected(self.publish(proposal), expected_tip=candidate)

    def test_rejects_mixed_proposal_and_unrelated_index(self):
        f = self.f
        snapshot = f.snapshot(1)
        snapshot["maintained-source.py"] = b"unapproved"
        mixed = self.proposal(snapshot)
        self.assert_rejected(self.publish(mixed))
        proposal = self.proposal()
        path = f.repo / "maintained-source.py"
        path.write_text("staged change", encoding="utf-8")
        f.git("add", "--", path.name)
        before = f.git("write-tree")
        self.assert_rejected(self.publish(proposal))
        self.assertEqual(f.git("write-tree"), before)

    def test_rejects_unseen_same_request_and_best_effort_is_not_success(self):
        f = self.f
        proposal = self.proposal()
        advanced = f.commit(f.base, {fixtures.REPORT + "/summary.md": b"unobserved"})
        f.git("push", "origin", f"{advanced}:{fixtures.TARGET}")
        f.git("read-tree", "HEAD")
        self.assert_rejected(self.publish(proposal), expected_tip=advanced)
        self.assert_rejected(self.publish(proposal, required=False),
                             expected_tip=advanced, required=False)

    def test_rejects_wrong_remote_or_missing_protection(self):
        f = self.f
        proposal = self.proposal()
        self.assert_rejected(self.publish(proposal, remote=f.repo))
        other = f.root / "other.git"
        f.git("init", "--quiet", "--bare", str(other))
        f.git("remote", "set-url", "--push", "origin", str(other))
        self.assert_rejected(self.publish(proposal))
        f.git("remote", "set-url", "--push", "origin", str(f.remote))
        self.remote_git("config", "receive.denyDeletes", "false")
        self.assert_rejected(self.publish(proposal))

    def test_rejects_custom_transport_commands(self):
        f = self.f
        proposal = self.proposal()
        for key, command in (("receivepack", "git-receive-pack"), ("uploadpack", "git-upload-pack")):
            with self.subTest(key=key):
                f.git("config", "remote.origin." + key, command)
                try:
                    self.assert_rejected(self.publish(proposal))
                finally:
                    f.git("config", "--unset", "remote.origin." + key)

    def test_does_not_retry_failure_without_remote_advance(self):
        import publish_chatgpt_report_local as publisher
        proposal = self.proposal()
        f = self.f
        with patch.object(publisher, "push_candidate",
                          side_effect=publisher.ContractError("synthetic transport refusal")) as push:
            with self.assertRaises(publisher.ContractError):
                publisher.publish(f.repo, f.remote, f.base, proposal, fixtures.BINDING)
        self.assertEqual(push.call_count, 1)
        self.assertEqual(self.remote_git("rev-parse", fixtures.TARGET), f.base)

    def test_retries_real_nonfastforward_race_and_reconciles_lost_ack(self):
        import publish_chatgpt_report_local as publisher
        f = self.f
        proposal = self.proposal()
        original = publisher.push_candidate
        calls = []

        def racing_push(repo, candidate):
            calls.append(candidate)
            if len(calls) == 1:
                advance = f.commit(f.base, {"other-report.md": b"race"})
                f.git("push", "origin", f"{advance}:{fixtures.TARGET}")
                f.git("read-tree", "HEAD")
                return original(repo, candidate)
            original(repo, candidate)
            raise publisher.ContractError("simulated lost acknowledgement")

        with patch.object(publisher, "push_candidate", side_effect=racing_push):
            receipt = publisher.publish(f.repo, f.remote, f.base, proposal, fixtures.BINDING)
        self.assertEqual(len(calls), 2)
        self.assertEqual(receipt["publication_status"], "verified")
        self.assertEqual(receipt["remote_head_sha"], self.remote_git("rev-parse", fixtures.TARGET))
        self.assertEqual(self.remote_git("show", fixtures.TARGET + ":other-report.md"), "race")
        self.assertEqual(self.remote_git("rev-list", "--count", fixtures.TARGET), "3")
        self.assertEqual(self.remote_git("rev-parse", "refs/heads/main"), f.base)


if __name__ == "__main__":
    unittest.main()
