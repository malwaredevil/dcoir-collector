#!/usr/bin/env python3
"""Separate, exact-digest approval evidence for the protected finalize job."""
from __future__ import annotations

import copy
import unittest

import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_exec_canary_policy as policies
from validate_chatgpt_exec_github_claim import ContractError, normalize_approval

DIGEST = "9" * 64
ENV = 322


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.m = artifacts.MockArtifacts("finalize")
        for key in ("actor", "triggering_actor"):
            self.m.run[key]["type"] = "User"
        self.claim_review = copy.deepcopy(self.m.reviews[0])
        self.report_review = {
            "state": "approved",
            "comment": "approve-chatgpt-report sha256:" + DIGEST
                       + " protection sha256:" + self.m.protection_digest,
            "user": {"type": "User", "id": self.m.policy["reviewer_id"]},
            "environments": [{"id": ENV, "created_at": "not-an-approval-time"}],
        }
        self.m.reviews = [copy.deepcopy(self.claim_review), copy.deepcopy(self.report_review)]
        self.env = {
            policies.MAIN_BRANCH: policies.main_branch(self.m.policy["source_sha"]),
            policies.CLAIM_ENV: policies.environment(
                self.m.policy["environment_id"], "chatgpt-claim-canary", self.m.policy["reviewer_id"]),
            policies.REPORT_ENV: policies.environment(
                ENV, "chatgpt-report-canary", self.m.policy["reviewer_id"]),
        }
        self.workflow = {"id": self.m.policy["workflow_id"],
                         "path": self.m.policy["workflow_path"], "state": "active"}
        self.history_reads = 0
        self.after_history = None

    def source(self, method, path, body=None):
        self.assertEqual((method, body), ("GET", None))
        if path in self.env:
            return 200, copy.deepcopy(self.env[path])
        if path.endswith("/actions/workflows/manual-chatgpt-exec-claim-canary.yml"):
            return 200, copy.deepcopy(self.workflow)
        response = self.m.source_api(method, path, body)
        if path.endswith("/approvals"):
            self.history_reads += 1
            if self.after_history:
                self.after_history(self.history_reads)
        return response

    def read(self, **overrides):
        try:
            from validate_chatgpt_exec_canary_publication_approval import read_publication_approval
        except ModuleNotFoundError as exc:
            if exc.name != "validate_chatgpt_exec_canary_publication_approval":
                raise
            self.fail("Separate publication approval validator is not implemented")
        args = dict(policy=self.m.policy, request=self.m.request, context=self.m.context,
                    report_environment_id=ENV, publication_sha256=DIGEST,
                    source_api=self.source, now=artifacts.NOW)
        return read_publication_approval(**(args | overrides))

    def test_two_distinct_approvals_bind_exact_active_finalizer(self):
        first = self.read()
        self.assertEqual(first["claim_approval"], normalize_approval(
            self.m.policy, self.m.request, self.m.run, [self.claim_review]))
        report = first["publication_approval"]
        self.assertEqual(report["schema"], "dcoir.chatgpt_exec_canary_publication_approval.v1")
        self.assertEqual(report["publication_sha256"], DIGEST)
        self.assertEqual(report["claim_approval_sha256"], first["claim_approval"]["approval_sha256"])
        self.assertEqual(report["environment_id"], ENV)
        self.assertEqual(report["reviewer_id"], self.m.policy["reviewer_id"])
        self.assertEqual(report["run_id"], self.m.request["run_id"])
        self.assertEqual(report["run_attempt"], 1)
        self.assertEqual(report["request_id"], self.m.request["request_id"])
        self.assertEqual(first["job_binding"]["phase"], "finalize")
        self.assertEqual(first["job_binding"]["jobs"]["finalize"]["id"], 8004)
        self.assertEqual(first["job_binding"]["jobs"]["prepare_publication"]["completed_at"],
                         artifacts.timestamp(35))
        self.assertNotIn("approved_at", report)
        self.assertGreaterEqual(self.history_reads, 2)
        self.m.reviews.reverse()
        self.assertEqual(self.read(), first)
        # The original protected claim boundary remains single-approval only.
        with self.assertRaises(ContractError):
            normalize_approval(self.m.policy, self.m.request, self.m.run, self.m.reviews)

    def test_missing_duplicate_or_multiple_environment_approvals_fail_closed(self):
        for reviews in ([], [self.claim_review], [self.report_review],
                        [self.claim_review, self.claim_review],
                        [self.report_review, self.report_review],
                        [self.claim_review, self.report_review, self.report_review],
                        [self.claim_review, dict(self.report_review, environments=[])],
                        [self.claim_review, dict(self.report_review, environments=[
                            {"id": 321}, {"id": ENV}])],
                        [self.claim_review, dict(self.report_review, environments=[{"id": 999}])],
                        [self.claim_review, dict(self.report_review, environments=[{"id": True}])]):
            self.m.reviews = copy.deepcopy(reviews)
            with self.subTest(reviews=reviews), self.assertRaises(ContractError):
                self.read()

    def test_each_review_must_bind_its_own_exact_digest_and_reviewer(self):
        for index in (0, 1):
            for change in ({"state": "rejected"}, {"state": "pending"},
                           {"comment": "approved"},
                           {"user": {"type": "User", "id": 999}},
                           {"user": {"type": "Bot", "id": self.m.policy["reviewer_id"]}},
                           {"user": {"type": "User", "id": True}}):
                self.m.reviews = copy.deepcopy([self.claim_review, self.report_review])
                self.m.reviews[index].update(change)
                with self.subTest(index=index, change=change), self.assertRaises(ContractError):
                    self.read()
        self.m.reviews = copy.deepcopy([self.claim_review, self.report_review])
        self.m.reviews[1]["comment"] = self.claim_review["comment"]
        with self.assertRaises(ContractError):
            self.read()

    def test_wrong_digest_or_environment_cannot_authorize_finalize(self):
        for overrides in (
            {"publication_sha256": "0"*64}, {"publication_sha256": "not-a-digest"},
            {"publication_sha256": self.claim_review["comment"].split(":")[1]},
            {"report_environment_id": 321}, {"report_environment_id": 999},
            {"report_environment_id": True}, {"report_environment_id": "322"},
            {"context": dict(self.m.context, job="prepare_publication")},
            {"context": dict(self.m.context, run_attempt=2)},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ContractError):
                self.read(**overrides)

    def test_rerun_failed_or_overlapping_predecessor_job_is_rejected(self):
        saved = copy.deepcopy((self.m.run, self.m.jobs))
        for mutate in (
            lambda: self.m.run.update(run_attempt=2),
            lambda: self.m.run.update(status="completed", conclusion="success"),
            lambda: self.m.jobs[3].update(conclusion="failure"),
            lambda: self.m.jobs[4].update(status="waiting"),
            lambda: self.m.jobs[4].update(runner_id=None),
            lambda: self.m.jobs[3].update(completed_at=artifacts.timestamp(41)),
            lambda: self.m.jobs[4].update(started_at="2099-01-01T00:00:00Z"),
        ):
            self.m.run, self.m.jobs = copy.deepcopy(saved)
            mutate()
            with self.assertRaises(ContractError):
                self.read()

    def test_policy_environment_drift_denies_authority(self):
        for mutate in (
            lambda env: env.update(id=999),
            lambda env: env["protection_rules"][0].update(prevent_self_review=True),
            lambda env: env["protection_rules"][0]["reviewers"][0]["reviewer"].update(id=999),
            lambda env: env["deployment_branch_policy"].update(protected_branches=False),
        ):
            original = copy.deepcopy(self.env[policies.REPORT_ENV])
            mutate(self.env[policies.REPORT_ENV])
            with self.assertRaises(ContractError):
                self.read()
            self.env[policies.REPORT_ENV] = original

    def test_change_after_second_approval_listing_denies_readback(self):
        for kind in ("environment", "runner", "rerun", "actor", "main-protection"):
            saved = copy.deepcopy((self.m.run, self.m.jobs, self.env))
            self.history_reads = 0
            def drift(count):
                if count != 2:
                    return
                if kind == "environment":
                    self.env[policies.REPORT_ENV]["id"] += 1
                elif kind == "runner":
                    self.m.jobs[4]["runner_id"] += 1
                elif kind == "rerun":
                    self.m.run["run_attempt"] = 2
                elif kind == "main-protection":
                    self.env[policies.MAIN_BRANCH]["protected"] = False
                else:
                    self.m.run["actor"]["type"] = "Bot"
            self.after_history = drift
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.read()
            self.m.run, self.m.jobs, self.env = saved

    def test_late_review_runner_or_policy_change_rejects_receipt(self):
        for kind in ("review", "runner", "environment"):
            saved = copy.deepcopy((self.m.reviews, self.m.jobs, self.env))
            self.history_reads = 0
            def drift(count):
                if count != 1:
                    return
                if kind == "review":
                    self.m.reviews[1]["state"] = "rejected"
                elif kind == "runner":
                    self.m.jobs[4]["runner_id"] += 1
                else:
                    self.env[policies.REPORT_ENV]["id"] += 1
            self.after_history = drift
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.read()
            self.m.reviews, self.m.jobs, self.env = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
