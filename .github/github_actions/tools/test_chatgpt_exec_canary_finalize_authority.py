#!/usr/bin/env python3
"""Read-only finalization authority against actual claim producer fixtures."""
from __future__ import annotations

import copy
import hashlib
import unittest

import test_chatgpt_exec_canary_publication_approval as approvals
import test_chatgpt_exec_canary_artifacts as artifacts
from bind_chatgpt_exec_canary_jobs import claim_for_job
from validate_chatgpt_exec_github_claim import ContractError, canonical


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.f = approvals.ApprovalTests()
        self.f.setUp()
        self.m = self.f.m
        jobs, context, reviews = copy.deepcopy((self.m.jobs, self.m.context, self.m.reviews))
        self.m.phase("claim")
        self.m.jobs[:2] = copy.deepcopy(jobs[:2])
        self.m.jobs[1].update(status="in_progress", conclusion=None, completed_at=None)
        self.m.reviews = [copy.deepcopy(self.f.claim_review)]
        self.handoff = claim_for_job(self.m.policy, self.m.request, self.m.context,
                                     self.m.source_api, self.m.data_api)
        self.m.jobs, self.m.context, self.m.reviews = jobs, context, reviews
        self.digest = hashlib.sha256(canonical(self.handoff)).hexdigest()
        self.reads = []
        self.after_read = None

    def data(self, method, path, body=None):
        self.assertEqual((method, body), ("GET", None))
        self.reads.append(path)
        status, response = self.m.data_api(method, path, body)
        if self.after_read:
            return self.after_read(path, status, response)
        return status, response

    def read(self, **overrides):
        try:
            from verify_chatgpt_exec_canary_finalize_authority import read_finalize_authority
        except ModuleNotFoundError as exc:
            if exc.name != "verify_chatgpt_exec_canary_finalize_authority":
                raise
            self.fail("Durable finalize authority verifier is not implemented")
        args = dict(policy=self.m.policy, request=self.m.request, context=self.m.context,
                    handoff=self.handoff, expected_handoff_sha256=self.digest,
                    report_environment_id=approvals.ENV, publication_sha256=approvals.DIGEST,
                    source_api=self.f.source, data_api=self.data, now=artifacts.NOW)
        return read_finalize_authority(**(args | overrides))

    def test_exact_existing_claim_and_request_are_read_only(self):
        value = self.read()
        self.assertEqual(value["claim_commit"], self.m.claim_commit)
        self.assertEqual(value["claim_ref"], self.m.claim_ref)
        self.assertEqual(value["claim_handoff_sha256"], self.digest)
        self.assertEqual(value["request_commit"], self.m.request["request_commit"])
        self.assertEqual(value["authority"]["publication_approval"]["publication_sha256"],
                         approvals.DIGEST)
        self.assertEqual(value["authority"]["job_binding"]["phase"], "finalize")
        self.assertEqual(self.m.claim_posts, 1)
        self.assertGreaterEqual(self.reads.count(self.m.claim_endpoint), 2)
        self.assertTrue(any(p.endswith("/git/blobs/"+self.m.blob) for p in self.reads))
        self.assertTrue(any(p.endswith("/git/blobs/"+self.m.claim_blob) for p in self.reads))

    def test_bad_handoff_digest_or_prior_job_identity_denies_data_access(self):
        bad = copy.deepcopy(self.handoff)
        bad["job_binding"]["jobs"]["claim"]["runner_id"] += 1
        for overrides in ({"expected_handoff_sha256":"0"*64},
                          {"handoff":bad,"expected_handoff_sha256":hashlib.sha256(canonical(bad)).hexdigest()},
                          {"publication_sha256":"0"*64},
                          {"context":dict(self.m.context,job="execute")}):
            with self.subTest(overrides=overrides), self.assertRaises(ContractError):
                self.read(**overrides)
            self.assertEqual(self.reads, [])

    def test_missing_claim_or_changed_claim_object_denies_authority(self):
        self.m.claim_exists = False
        with self.assertRaises(ContractError):
            self.read()
        self.m.claim_exists = True
        self.m.tamper = True
        with self.assertRaises(ContractError):
            self.read()
        self.assertEqual(self.m.claim_posts, 1)

    def test_frozen_request_and_private_destination_must_still_match(self):
        for kind in ("ref","tree","blob","repo"):
            saved = copy.deepcopy((self.m.ref,self.m.tree,self.m.blob_response,self.m.repo))
            if kind == "ref":
                self.m.ref["object"]["sha"] = "0"*40
            elif kind == "tree":
                self.m.tree["truncated"] = True
            elif kind == "blob":
                self.m.blob_response["content"] = "e30="
            else:
                self.m.repo["private"] = False
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.read()
            self.m.ref,self.m.tree,self.m.blob_response,self.m.repo = saved

    def test_correct_ref_with_substituted_claim_blob_or_annotated_tag_is_denied(self):
        for kind in ("blob", "tag"):
            def substitute(path, status, response):
                if kind == "blob" and path.endswith("/git/blobs/"+self.m.claim_blob):
                    response["content"] = "e30="
                if kind == "tag" and path == self.m.claim_endpoint:
                    response["object"]["type"] = "tag"
                return status, response
            self.after_read = substitute
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.read()
        self.assertEqual(self.m.claim_posts, 1)

    def test_destination_identity_cannot_drift_during_second_approval_read(self):
        self.f.history_reads = 0
        def drift(count):
            if count == 4:
                self.m.repo["id"] += 1
        self.f.after_history = drift
        with self.assertRaises(ContractError):
            self.read()

    def test_late_approval_change_during_claim_object_read_denies_authority(self):
        def drift(path,status,response):
            if path.endswith("/git/blobs/"+self.m.claim_blob):
                self.m.reviews[1]["state"] = "rejected"
            return status,response
        self.after_read = drift
        with self.assertRaises(ContractError):
            self.read()
        self.assertEqual(self.m.claim_posts,1)

    def test_late_claim_or_request_ref_drift_during_second_source_read_denies_authority(self):
        for kind in ("claim","request"):
            saved = copy.deepcopy(self.m.ref)
            self.f.history_reads = 0
            def drift(count):
                if count == 4:
                    if kind == "claim":
                        self.m.claim_exists = False
                    else:
                        self.m.ref["object"]["sha"] = "0"*40
            self.f.after_history = drift
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.read()
            self.m.claim_exists = True
            self.m.ref = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
