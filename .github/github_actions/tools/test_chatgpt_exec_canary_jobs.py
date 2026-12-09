#!/usr/bin/env python3
"""Offline first-attempt job and fresh claim handoff contract tests."""
from __future__ import annotations

import copy
import hashlib
import unittest

import test_chatgpt_exec_canary_rest as rest
import test_chatgpt_exec_canary_preparation as prep
import test_chatgpt_exec_github_claim as fixtures

SOURCE = rest.SOURCE
DATA = rest.DATA
RUN = rest.RUN
JOBS = RUN + "/attempts/1/jobs?per_page=100"
PHASES = ("prepare", "claim", "execute", "prepare_publication", "finalize")
START = "2026-01-01T00:00:00Z"


class MockJobs(rest.MockObjects):
    def __init__(self):
        super().__init__()
        self.request = self.prepared["request"]
        self.claim_ref = "refs/tags/chatgpt-exec-claims/" + hashlib.sha256(
            fixtures.canonical([fixtures.SOURCE_ID, self.request["request_id"].casefold()])
        ).hexdigest()
        self.claim_endpoint = DATA + "/git/ref/" + self.claim_ref.removeprefix("refs/")
        self.claim_exists = False
        self.claim_posts = 0
        self.lose_claim_ack = False
        self.job_reads = 0
        self.change_job_on_read = False
        self.phase("claim")

    def phase(self, current):
        self.context = {
            "repository": fixtures.SOURCE,
            "repository_id": fixtures.SOURCE_ID,
            "event_name": "workflow_dispatch",
            "ref": "refs/heads/main",
            "sha": self.policy["source_sha"],
            "workflow_ref": fixtures.SOURCE + "/" + prep.WORKFLOW + "@refs/heads/main",
            "workflow_sha": self.policy["source_sha"],
            "checkout_sha": self.policy["source_sha"],
            "actor_id": self.policy["actor_id"],
            "run_id": fixtures.RUN,
            "run_attempt": 1,
            "job": current,
        }
        active = PHASES.index(current)
        self.jobs = [{
            "id": 8000 + i, "run_id": fixtures.RUN, "run_attempt": 1,
            "name": name, "head_sha": self.policy["source_sha"],
            "status": "completed" if i < active else "in_progress" if i == active else "queued",
            "conclusion": "success" if i < active else None,
            "runner_id": 9000 + i if i <= active else None,
            "labels": ["ubuntu-24.04"], "started_at": START if i <= active else None,
            "completed_at": START if i < active else None,
        } for i, name in enumerate(PHASES)]
        self.job_reads = 0
        self.total_count = None

    def source_api(self, method, path, body=None):
        prefix = SOURCE + "/contents/" + prep.WORKFLOW + "?ref="
        if path.startswith(prefix):
            return 200, {"type": "file", "path": prep.WORKFLOW, "sha": "b"*40}
        if path == JOBS:
            assert method == "GET" and body is None
            self.job_reads += 1
            jobs = copy.deepcopy(self.jobs)
            if self.change_job_on_read and self.job_reads >= 2:
                jobs[1]["id"] = 9876
            count = len(jobs) if self.total_count is None else self.total_count
            return 200, {"total_count": count, "jobs": jobs}
        return super().source_api(method, path, body)

    def data_api(self, method, path, body=None):
        if path == getattr(self, "claim_endpoint", None):
            assert method == "GET" and body is None
            if not self.claim_exists:
                return 404, {}
            return 200, {"ref": self.claim_ref,
                         "object": {"type": "commit", "sha": self.claim_commit}}
        if method == "POST" and path == DATA + "/git/refs":
            assert body == {"ref": self.claim_ref, "sha": self.claim_commit}
            self.claim_posts += 1
            if self.claim_exists:
                return 422, {}
            self.claim_exists = True
            if self.lose_claim_ack:
                raise TimeoutError("Synthetic lost claim acknowledgement")
            return 201, {"ref": self.claim_ref,
                         "object": {"type": "commit", "sha": self.claim_commit}}
        return super().data_api(method, path, body)


class JobTests(unittest.TestCase):
    def bind(self, m):
        from bind_chatgpt_exec_canary_jobs import read_job_binding
        return read_job_binding(m.policy, m.request, m.context, m.context["job"], m.source_api)

    def claim(self, m):
        from bind_chatgpt_exec_canary_jobs import claim_for_job
        return claim_for_job(m.policy, m.request, m.context, m.source_api, m.data_api)

    def execute(self, m, handoff):
        from bind_chatgpt_exec_canary_jobs import verify_execution_handoff
        return verify_execution_handoff(m.policy, m.request, m.context, handoff, m.source_api)

    def test_exact_attempt_jobs_and_future_unstarted(self):
        m = MockJobs()
        binding = self.bind(m)
        self.assertEqual(binding["phase"], "claim")
        self.assertEqual(binding["run_id"], fixtures.RUN)
        self.assertEqual(binding["run_attempt"], 1)
        self.assertEqual(binding["jobs"]["prepare"]["id"], 8000)
        self.assertEqual(binding["jobs"]["claim"]["id"], 8001)
        self.assertNotIn("execute", binding["jobs"])
        # GitHub may not materialize downstream jobs yet.
        m.jobs = m.jobs[:2]
        self.assertEqual(self.bind(m), binding)

    def test_exact_context_and_request_bytes(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for key, value in (
            ("run_attempt", True), ("run_attempt", 2), ("run_id", "987654321"),
            ("repository_id", 1), ("sha", "0"*40), ("checkout_sha", "0"*40),
            ("workflow_sha", "invalid"), ("workflow_ref", prep.WORKFLOW),
            ("ref", "refs/heads/feature"), ("event_name", "pull_request"),
            ("actor_id", 1), ("repository", "example/other"), ("job", "arbitrary"),
        ):
            m = MockJobs()
            m.context[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ContractError):
                self.bind(m)
            self.assertEqual(m.job_reads, 0)
        m = MockJobs()
        m.request = dict(m.request, request_sha256="0"*64)
        with self.assertRaises(ContractError):
            self.bind(m)

    def test_distinct_workflow_sha_is_accepted_for_every_phase(self):
        for phase in PHASES:
            m = MockJobs()
            m.phase(phase)
            m.context["workflow_sha"] = "0"*40
            with self.subTest(phase=phase):
                self.assertEqual(self.bind(m)["phase"], phase)

    def test_rejects_bad_job_identity_or_status(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for index, key, value in (
            (0, "conclusion", "failure"), (0, "status", "in_progress"),
            (1, "id", 8000), (1, "id", True), (1, "run_attempt", 2),
            (1, "run_id", 123), (1, "head_sha", "0"*40), (1, "status", "queued"),
            (1, "conclusion", "success"), (1, "runner_id", None),
            (1, "labels", ["self-hosted"]), (1, "completed_at", START),
            (2, "status", "in_progress"), (2, "conclusion", "success"),
            (2, "name", "extra"), (3, "id", 8002),
        ):
            m = MockJobs()
            m.jobs[index][key] = value
            with self.subTest(index=index, key=key, value=value), self.assertRaises(ContractError):
                self.bind(m)
        m = MockJobs()
        m.total_count = 6
        with self.assertRaises(ContractError):
            self.bind(m)
        m = MockJobs()
        m.jobs = [m.jobs[1], m.jobs[2]]
        with self.assertRaises(ContractError):
            self.bind(m)

    def test_impossible_job_windows_deny_claim_before_data_mutation(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for index,key,value in (
            (0,"completed_at","2026-01-01T00:00:01Z"),
            (1,"started_at","2025-12-31T23:59:59Z"),
            (1,"started_at","2099-01-01T00:00:00Z"),
        ):
            m=MockJobs()
            m.jobs[index][key]=value
            with self.subTest(index=index,key=key,value=value),self.assertRaises(ContractError):
                self.claim(m)
            self.assertEqual(m.posts,[])
            self.assertEqual(m.claim_posts,0)

    def test_completion_readback_drift_denied_without_changing_handoff_schema(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m=MockJobs()
        m.jobs[0]["started_at"]="2025-12-31T23:59:58Z"
        m.jobs[0]["completed_at"]="2025-12-31T23:59:59Z"
        good=self.bind(m)
        self.assertNotIn("completed_at",good["jobs"]["prepare"])
        original=m.source_api
        def drift(method,path,body=None):
            status,value=original(method,path,body)
            if path==JOBS and m.job_reads%2==0:
                value["jobs"][0]["completed_at"]=START
            return status,value
        m.source_api=drift
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertEqual(m.posts,[])
        self.assertEqual(m.claim_posts,0)

    def test_rejects_changed_run_and_job_snapshot(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        m.change_job_on_read = True
        with self.assertRaises(ContractError):
            self.bind(m)
        m = MockJobs()
        m.change_run = True
        with self.assertRaises(ContractError):
            self.bind(m)

    def test_fresh_claim_bound_to_actual_claim_job_then_execute(self):
        m = MockJobs()
        handoff = self.claim(m)
        self.assertEqual(m.claim_posts, 1)
        self.assertTrue(m.claim_exists)
        self.assertEqual(handoff["claim"]["claim_ref"], m.claim_ref)
        self.assertEqual(handoff["job_binding"]["jobs"]["claim"]["id"], 8001)
        m.phase("execute")
        execution = self.execute(m, handoff)
        self.assertEqual(execution["operation"], "fixed-sentinel")
        self.assertEqual(execution["job_binding"]["jobs"]["execute"]["id"], 8002)
        self.assertEqual(m.claim_posts, 1)
        self.assertEqual(execution["claim_handoff_sha256"],
                         hashlib.sha256(fixtures.canonical(handoff)).hexdigest())

    def test_duplicate_or_unknown_claim_never_hands_off(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        self.claim(m)
        posts = len(m.posts)
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertEqual(m.claim_posts, 1)
        self.assertEqual(len(m.posts), posts)
        m = MockJobs()
        m.lose_claim_ack = True
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertTrue(m.claim_exists)
        self.assertEqual(m.claim_posts, 1)
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertEqual(m.claim_posts, 1)

    def test_execution_rejects_forged_handoff_or_unfinished_claim(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        handoff = self.claim(m)
        m.phase("execute")
        for key, value in (
            ("claim_commit", "invalid"), ("claim_ref", "refs/tags/wrong"),
            ("record", dict(handoff["claim"]["record"], run_attempt=True)),
            ("result", "already_claimed"),
        ):
            bad = copy.deepcopy(handoff)
            bad["claim"][key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.execute(m, bad)
        bad = copy.deepcopy(handoff)
        bad["job_binding"]["jobs"]["claim"]["id"] = 42
        with self.assertRaises(ContractError):
            self.execute(m, bad)
        m.jobs[1]["conclusion"] = "failure"
        with self.assertRaises(ContractError):
            self.execute(m, handoff)

    def test_execution_rejects_later_attempt_or_changed_approval(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        handoff = self.claim(m)
        m.phase("execute")
        m.context["run_attempt"] = 2
        with self.assertRaises(ContractError):
            self.execute(m, handoff)
        m.phase("execute")
        m.reviews[0]["comment"] += " changed"
        with self.assertRaises(ContractError):
            self.execute(m, handoff)
        self.assertEqual(m.claim_posts, 1)

    def test_request_ref_drift_after_fresh_claim_denies_handoff(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        original = m.data_api

        def drift(method, path, body=None):
            result = original(method, path, body)
            if method == "POST" and path == DATA + "/git/refs":
                m.change_ref = True
            return result

        m.data_api = drift
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertTrue(m.claim_exists)
        self.assertEqual(m.claim_posts, 1)

    def test_private_repository_drift_after_fresh_claim_denies_handoff(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        original = m.data_api

        def drift(method, path, body=None):
            result = original(method, path, body)
            if method == "POST" and path == DATA + "/git/refs":
                m.repo["fork"] = True
            return result

        m.data_api = drift
        with self.assertRaises(ContractError):
            self.claim(m)
        self.assertTrue(m.claim_exists)
        self.assertEqual(m.claim_posts, 1)

    def test_prepare_publication_and_finalize_bind_all_successful_predecessors(self):
        m = MockJobs()
        m.phase("prepare_publication")
        preview = self.bind(m)
        self.assertEqual(preview["phase"], "prepare_publication")
        self.assertEqual(list(preview["jobs"]), list(PHASES[:4]))
        m.phase("finalize")
        final = self.bind(m)
        self.assertEqual(final["phase"], "finalize")
        self.assertEqual(list(final["jobs"]), list(PHASES))

    def test_finalizer_requires_successful_publication_predecessor(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockJobs()
        m.phase("finalize")
        m.jobs[3]["conclusion"] = "failure"
        with self.assertRaises(ContractError):
            self.bind(m)
    def test_source_rest_allows_only_fixed_first_attempt_jobs_route(self):
        t = rest.RestTests()
        self.assertEqual(t.call("source", "GET", JOBS), (200, {"ok": True}))
        for path in (RUN + "/jobs", RUN + "/attempts/2/jobs?per_page=100",
                     RUN + "/attempts/1/jobs", JOBS + "&page=2",
                     RUN + "/attempts/1/jobs?per_page=1"):
            with self.subTest(path=path):
                t.reject("source", "GET", path)
        t.reject("claim", "GET", JOBS)
        t.reject("source", "POST", JOBS, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
