#!/usr/bin/env python3
"""Real-Git publication tests plus isolated, mocked HTTPS command boundary."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_chatgpt_report_transition as fixtures
import test_chatgpt_exec_canary_preparation as prep
import test_chatgpt_exec_github_claim as claim_fixtures

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
DATA = prep.DATA
URL = "https://github.com/" + DATA + ".git"
TOKEN = "synthetic-token-never-real"
TARGET = fixtures.TARGET
BINDING = dict(fixtures.BINDING, github_ref="refs/heads/main")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True).stdout.decode("ascii").strip()


class LocalTransport:
    """Synthetic transport over a real protected local bare Git remote."""
    def __init__(self, client, remote):
        self.repo = client
        self.remote = remote
        self.data_repository_id = claim_fixtures.DATA_ID
        self.pushes = []
        self.before_push = None
        self.lose_ack = False
        self.refuse = False

    def check_validation_context(self):
        pass

    def tip(self):
        return git(self.remote, "rev-parse", TARGET)

    def fetch_tip(self):
        tip = self.tip()
        git(self.repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
            str(self.remote), tip)
        return tip

    def push(self, candidate, base):
        from validate_chatgpt_report_candidate import ContractError
        self.pushes.append((candidate, base))
        if self.before_push:
            callback, self.before_push = self.before_push, None
            callback()
        if self.refuse:
            raise ContractError("Synthetic refusal")
        try:
            git(self.repo, "push", "--quiet", str(self.remote), f"{candidate}:{TARGET}")
        except subprocess.CalledProcessError:
            raise ContractError("Synthetic non-fast-forward") from None
        if self.lose_ack:
            raise ContractError("Synthetic lost acknowledgement")


class NetworkPublicationTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.TransitionTests("test_exact_first_phase_with_binding")
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        f = self.f
        git(f.remote, "config", "receive.denyNonFastForwards", "true")
        git(f.remote, "config", "receive.denyDeletes", "true")
        git(f.remote, "update-ref", "refs/heads/main", f.base)
        client = f.root / "isolated.git"
        git(f.repo, "init", "--quiet", "--bare", "--object-format=sha1", str(client))
        git(client, "config", "user.name", "Canary Test")
        git(client, "config", "user.email", "canary@example.invalid")
        self.transport = LocalTransport(client, f.remote)
        self.transport.fetch_tip()
        m = prep.MockPreparation()
        self.policy = {**m.policy, "source_sha": BINDING["github_sha"]}
        self.request = {**claim_fixtures.MockRest().request,
                        "request_id": fixtures.REQUEST, "request_path": fixtures.REQUEST_PATH,
                        "run_id": int(BINDING["github_run_id"]), "script": None}
        raw = claim_fixtures.canonical({"schema": "dcoir.chatgpt_exec_canary_request.v1",
                                        "request_id": fixtures.REQUEST, "operation": "fixed-sentinel"})
        self.request.update(request_blob=claim_fixtures.git_oid("blob", raw),
                            request_sha256=hashlib.sha256(raw).hexdigest())
        self.authorizations = []

    def authorize(self, receipt):
        self.authorizations.append(receipt)
        return True

    def proposal(self, base=None, changes=None):
        f = self.f
        commit = f.commit(base or f.base, f.snapshot(1, binding=BINDING)
                          if changes is None else changes)
        git(self.transport.repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
            str(f.repo), commit)
        return commit

    def publish(self, proposal, observed=None, authorize=None, **overrides):
        from publish_chatgpt_report_network import publish_network
        return publish_network(self.transport, overrides.get("policy", self.policy),
                               overrides.get("request", self.request),
                               observed or self.f.base, proposal,
                               authorize or self.authorize)

    def assert_verified(self, receipt):
        self.assertEqual(receipt["publication_status"], "verified")
        self.assertEqual(receipt["remote_head_sha"], self.transport.tip())
        self.assertEqual(git(self.f.remote, "rev-parse", "refs/heads/main"), self.f.base)

    def test_exact_publication_and_idempotent_readback(self):
        proposal = self.proposal()
        first = self.publish(proposal)
        self.assert_verified(first)
        self.assertEqual(first["candidate_sha"], proposal)
        second = self.publish(proposal)
        self.assert_verified(second)
        self.assertEqual(second["publication_disposition"], "already_published")
        self.assertEqual(len(self.transport.pushes), 1)
        self.assertEqual(git(self.f.remote, "rev-list", "--count", TARGET), "2")
        self.assertTrue(all(r["binding"] == BINDING for r in self.authorizations))

    def test_concurrent_unrelated_advance_and_lost_ack(self):
        f = self.f
        proposal = self.proposal()

        def advance():
            concurrent = f.commit(f.base, {"other-report.md": b"concurrent"})
            f.git("push", "origin", f"{concurrent}:{TARGET}")

        self.transport.before_push = advance
        self.transport.lose_ack = True
        receipt = self.publish(proposal)
        self.assert_verified(receipt)
        self.assertEqual(len(self.transport.pushes), 2)
        self.assertEqual(git(f.remote, "show", TARGET + ":other-report.md"), "concurrent")
        self.assertEqual(git(f.remote, "rev-list", "--count", TARGET), "3")

    def test_refusal_without_advance_does_not_retry(self):
        from validate_chatgpt_report_candidate import ContractError
        proposal = self.proposal()
        self.transport.refuse = True
        with self.assertRaises(ContractError):
            self.publish(proposal)
        self.assertEqual(len(self.transport.pushes), 1)
        self.assertEqual(self.transport.tip(), self.f.base)

    def test_equal_scope_cannot_reconcile_disconnected_nonlinear_or_aba_history(self):
        from validate_chatgpt_report_candidate import ContractError
        f = self.f
        changes = f.snapshot(1, binding=BINDING)
        proposal = self.proposal(changes=changes)
        tree = f.git("rev-parse", f.base+"^{tree}")
        root = f.git("commit-tree", tree, "-m", "disconnected root")
        disconnected = f.commit(root, {"other-report.md": b"disconnected"})
        merged = f.git("commit-tree", tree, "-p", f.base, "-p", root, "-m", "merge")
        path = fixtures.REPORT + "/summary.md"
        altered = f.commit(f.base, {path: b"unobserved"})
        restored = f.commit(altered, {path: None})
        for base in (disconnected, merged, restored):
            candidate = self.proposal(base=base, changes=changes)
            git(f.remote, "fetch", "--no-tags", str(f.repo), candidate)
            git(f.remote, "update-ref", TARGET, candidate)
            with self.subTest(base=base), self.assertRaises(ContractError):
                self.publish(proposal)
            self.assertEqual(self.transport.tip(), candidate)
        self.assertEqual(self.authorizations, [])
        self.assertEqual(self.transport.pushes, [])

    def test_wrong_binding_and_unauthorized_mutation_are_rejected(self):
        from validate_chatgpt_report_candidate import ContractError
        proposal = self.proposal()
        for overrides in (
            {"request": dict(self.request, run_attempt=2)},
            {"policy": dict(self.policy, data_repository="example/elsewhere")},
            {"policy": dict(self.policy, data_repository_id=9876543)},
            {"request": dict(self.request, run_id=999)},
            {"request": dict(self.request, request_sha256="0"*64)},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ContractError):
                    self.publish(proposal, **overrides)
        with self.assertRaises(ContractError):
            self.publish(proposal, authorize=lambda _: False)
        self.assertEqual(self.transport.pushes, [])

    def test_mixed_or_extra_canary_payload_cannot_publish(self):
        from validate_chatgpt_report_candidate import ContractError
        for path in ("source.py", fixtures.REPORT + "/extra.txt"):
            changes = self.f.snapshot(1, binding=BINDING)
            changes[path] = b"unapproved"
            proposal = self.proposal(changes=changes)
            with self.subTest(path=path):
                with self.assertRaises(ContractError):
                    self.publish(proposal)
        self.assertEqual(self.transport.pushes, [])

    def test_unseen_same_request_change_cannot_be_overwritten(self):
        from validate_chatgpt_report_candidate import ContractError
        proposal = self.proposal()
        advance = self.f.commit(self.f.base, {fixtures.REPORT + "/extra.txt": b"conflict"})
        self.f.git("push", "origin", f"{advance}:{TARGET}")
        with self.assertRaises(ContractError):
            self.publish(proposal)
        self.assertEqual(self.transport.pushes, [])
        self.assertEqual(self.transport.tip(), advance)

    def test_unverified_readback_is_not_success(self):
        from validate_chatgpt_report_candidate import ContractError
        proposal = self.proposal()
        original = self.transport.fetch_tip

        def fail_after_push():
            if self.transport.pushes:
                raise ContractError("No verified readback")
            return original()

        with patch.object(self.transport, "fetch_tip", side_effect=fail_after_push):
            with self.assertRaises(ContractError):
                self.publish(proposal)
        self.assertEqual(self.transport.tip(), proposal)
        self.assertEqual(len(self.transport.pushes), 1)

    def test_ref_change_during_final_authority_check_is_not_verified(self):
        from validate_chatgpt_report_candidate import ContractError
        proposal = self.proposal()

        def advance_after_push(_):
            if self.transport.pushes:
                advanced = self.f.commit(proposal, {fixtures.REPORT + "/extra.txt": b"late"})
                self.f.git("push", "origin", f"{advanced}:{TARGET}")
            return True

        with self.assertRaises(ContractError):
            self.publish(proposal, authorize=advance_after_push)
        self.assertEqual(len(self.transport.pushes), 1)
        self.assertNotEqual(self.transport.tip(), proposal)

    def test_all_four_progress_phases_retain_exact_history(self):
        observed = self.f.base
        previous = b""
        history = fixtures.REPORT + "/progress_history.jsonl"
        for count, phase in enumerate(fixtures.PHASES, 1):
            changes = self.f.snapshot(count, binding=BINDING)
            changes[history] = previous + changes[history].splitlines(keepends=True)[-1]
            proposal = self.proposal(base=observed, changes=changes)
            receipt = self.publish(proposal, observed=observed)
            self.assert_verified(receipt)
            self.assertEqual(receipt["phase"], phase)
            self.assertEqual(receipt["candidate_sha"], proposal)
            previous = changes[history]
            observed = proposal
        actual = subprocess.run(["git", "-C", str(self.f.remote), "show", TARGET + ":" + history],
                                capture_output=True, check=True).stdout
        self.assertEqual(actual, previous)
        self.assertEqual(len(self.transport.pushes), 4)

if __name__ == "__main__":
    unittest.main(verbosity=2)
