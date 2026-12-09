#!/usr/bin/env python3
"""Trusted workflow/environment policy and read-only canary preview tests."""
from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

import test_chatgpt_exec_github_claim as fixtures
import test_chatgpt_exec_canary_preparation as prep

SOURCE = fixtures.SOURCE
RUN = fixtures.RUN
CLAIM_ENV = "/repos/" + SOURCE + "/environments/chatgpt-claim-canary"
REPORT_ENV = "/repos/" + SOURCE + "/environments/chatgpt-report-canary"
MAIN_BRANCH = "/repos/" + SOURCE + "/branches/main"
TOKEN = "synthetic-token-never-real"


def environment(identity, name, reviewer=789):
    return {
        "id": identity, "name": name,
        "protection_rules": [{
            "id": identity + 100, "type": "required_reviewers",
            "prevent_self_review": False,
            "reviewers": [{"type": "User", "reviewer": {"id": reviewer}}],
        }],
        "deployment_branch_policy": {
            "protected_branches": True, "custom_branch_policies": False,
        },
    }


def main_branch(sha):
    return {"name": "main", "protected": True, "commit": {"sha": sha}}


from test_canary_destination_protection import DestinationMock, DestinationTests


class PolicyMock:
    def __init__(self):
        source = fixtures.MockRest()
        self.run = {**source.run, "path": prep.WORKFLOW,
                     "actor": {"id": 456, "type": "User"},
                     "triggering_actor": {"id": 456, "type": "User"}}
        self.workflow = {"id": 123, "path": prep.WORKFLOW, "state": "active"}
        self.source_sha = self.run["head_sha"]
        self.claim = environment(321, "chatgpt-claim-canary")
        self.report = environment(322, "chatgpt-report-canary")
        self.calls = []
        self.change_run = False
        self.run_reads = 0
        self.workflow_blobs = {}

    @property
    def context(self):
        return {
            "repository": SOURCE, "repository_id": fixtures.SOURCE_ID,
            "event_name": "workflow_dispatch", "ref": "refs/heads/main",
            "sha": self.source_sha,
            "workflow_ref": SOURCE + "/" + prep.WORKFLOW + "@refs/heads/main",
            "workflow_sha": self.source_sha, "checkout_sha": self.source_sha,
            "actor_id": 456, "run_id": RUN, "run_attempt": 1, "job": "prepare",
        }

    def source_api(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "GET" and body is None
        if path == f"/repos/{SOURCE}/actions/runs/{RUN}":
            self.run_reads += 1
            if self.change_run and self.run_reads > 1:
                return 200, {**self.run, "head_sha": "0"*40}
            return 200, copy.deepcopy(self.run)
        if path == "/repos/" + SOURCE + "/actions/workflows/manual-chatgpt-exec-claim-canary.yml":
            return 200, copy.deepcopy(self.workflow)
        if path == MAIN_BRANCH:
            return 200, main_branch(self.source_sha)
        prefix = f"/repos/{SOURCE}/contents/{prep.WORKFLOW}?ref="
        if path.startswith(prefix):
            return 200, copy.deepcopy(self.workflow_blobs[path[len(prefix):]])
        if path == CLAIM_ENV:
            return 200, copy.deepcopy(self.claim)
        if path == REPORT_ENV:
            return 200, copy.deepcopy(self.report)
        raise AssertionError(path)


class PolicyTests(unittest.TestCase):
    def resolver(self):
        import resolve_chatgpt_exec_canary_policy as contract
        value = getattr(contract, "resolve_canary_policy", None)
        self.assertTrue(callable(value), "resolve_canary_policy is not implemented")
        return value

    def resolve(self, m):
        return self.resolver()(m.context, fixtures.DATA_ID, m.source_api)

    def test_derives_policy_from_actual_run_and_both_protected_environments(self):
        m = PolicyMock()
        policy, report_environment_id = self.resolve(m)
        self.assertEqual(policy, {
            "source_repository": SOURCE, "source_repository_id": fixtures.SOURCE_ID,
            "source_sha": m.run["head_sha"], "workflow_id": 123,
            "workflow_path": prep.WORKFLOW, "actor_id": 456, "reviewer_id": 789,
            "environment_id": 321, "data_repository": prep.DATA,
            "data_repository_id": fixtures.DATA_ID,
        })
        self.assertEqual(report_environment_id, 322)
        self.assertEqual([p for _, p in m.calls].count(MAIN_BRANCH), 2)
        self.assertEqual(m.run_reads, 2)
        self.assertEqual([p for _, p in m.calls].count(CLAIM_ENV), 1)
        self.assertEqual([p for _, p in m.calls].count(REPORT_ENV), 1)

    def test_rejects_untrusted_runner_context_before_environment_reads(self):
        from validate_chatgpt_exec_github_claim import ContractError
        resolver = self.resolver()
        for key, value in (
            ("repository", "malwaredevil/other"), ("repository_id", 9),
            ("event_name", "pull_request"), ("ref", "refs/heads/feature"),
            ("sha", "0"*40),
            ("workflow_ref", SOURCE + "/.github/workflows/chatgpt-exec.yml@refs/heads/main"),
            ("workflow_sha", "invalid"), ("checkout_sha", "0"*40),
            ("actor_id", 999), ("run_attempt", 2), ("job", "execute"),
        ):
            m = PolicyMock()
            context = dict(m.context, **{key: value})
            with self.subTest(key=key), self.assertRaises(ContractError):
                resolver(context, fixtures.DATA_ID, m.source_api)
            self.assertFalse(any(path in (CLAIM_ENV, REPORT_ENV) for _, path in m.calls))

    def test_reads_active_workflow_file_identity_independently_of_run(self):
        m = PolicyMock()
        self.resolve(m)
        self.assertIn(("GET", "/repos/" + SOURCE +
                       "/actions/workflows/manual-chatgpt-exec-claim-canary.yml"), m.calls)

    def test_workflow_sha_may_differ_from_dispatch_and_checkout(self):
        m = PolicyMock()
        context = dict(m.context, workflow_sha="0"*40)
        blob = {"type": "file", "path": prep.WORKFLOW, "sha": "b"*40}
        m.workflow_blobs = {context["sha"]: blob, context["workflow_sha"]: blob}
        policy, _ = self.resolver()(context, fixtures.DATA_ID, m.source_api)
        self.assertEqual(policy["source_sha"], context["sha"])

    def test_distinct_workflow_sha_requires_matching_workflow_blob(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for invalid in (
            {"type": "file", "path": prep.WORKFLOW, "sha": "c"*40},
            {"type": "symlink", "path": prep.WORKFLOW, "sha": "b"*40},
            {"type": "file", "path": ".github/workflows/other.yml", "sha": "b"*40},
            {"type": "file", "path": prep.WORKFLOW, "sha": "bad"},
        ):
            m = PolicyMock()
            context = dict(m.context, workflow_sha="0"*40)
            m.workflow_blobs = {
                context["sha"]: {"type": "file", "path": prep.WORKFLOW, "sha": "b"*40},
                context["workflow_sha"]: invalid,
            }
            with self.subTest(invalid=invalid), self.assertRaises(ContractError):
                self.resolver()(context, fixtures.DATA_ID, m.source_api)
    def test_rejects_wrong_run_identity_or_changed_run(self):
        from validate_chatgpt_exec_github_claim import ContractError
        resolver = self.resolver()
        for key, value in (
            ("workflow_id", 999), ("run_attempt", 2), ("event", "push"),
            ("head_branch", "feature"), ("head_sha", "0"*40),
            ("path", ".github/workflows/chatgpt-exec.yml"),
            ("actor", {"id": 999}), ("triggering_actor", {"id": 999}),
            ("status", "completed"), ("conclusion", "success"),
        ):
            m = PolicyMock()
            m.run[key] = value
            with self.subTest(key=key), self.assertRaises(ContractError):
                resolver(m.context, fixtures.DATA_ID, m.source_api)
        m = PolicyMock()
        m.change_run = True
        with self.assertRaises(ContractError):
            resolver(m.context, fixtures.DATA_ID, m.source_api)

    def test_rejects_environment_identity_or_protection_drift(self):
        from validate_chatgpt_exec_github_claim import ContractError
        resolver = self.resolver()
        variants = (
            ("wrong name", lambda m: m.claim.update(name="other")),
            ("wrong id", lambda m: m.report.update(id=321)),
            ("missing rules", lambda m: m.claim.update(protection_rules=[])),
            ("extra rule", lambda m: m.claim["protection_rules"].append({"type":"wait_timer"})),
            ("duplicate reviewer", lambda m: m.claim["protection_rules"][0]["reviewers"].append(
                {"type":"User","reviewer":{"id":999}})),
            ("team reviewer", lambda m: m.claim["protection_rules"][0].update(
                reviewers=[{"type":"Team","reviewer":{"id":789}}])),
            ("self review", lambda m: m.claim["protection_rules"][0].update(prevent_self_review=True)),
            ("unprotected branches", lambda m: m.claim.update(deployment_branch_policy={
                "protected_branches":False,"custom_branch_policies":False})),
            ("custom branches", lambda m: m.report.update(deployment_branch_policy={
                "protected_branches":False,"custom_branch_policies":True})),
            ("different reviewers", lambda m: m.report["protection_rules"][0]["reviewers"][0]["reviewer"].update(id=999)),
        )
        for name, mutate in variants:
            m = PolicyMock()
            mutate(m)
            with self.subTest(name=name), self.assertRaises(ContractError):
                resolver(m.context, fixtures.DATA_ID, m.source_api)

    def test_rejects_unprotected_or_unverifiable_main_even_with_environment_rules(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for branch, status in (
            ({"name":"main","protected":False,"commit":{"sha":"a"*40}},200),
            ({"name":"main","protected":1,"commit":{"sha":"a"*40}},200),
            ({"name":"other","protected":True,"commit":{"sha":"a"*40}},200),
            ({"name":"main","protected":True,"commit":{"sha":"bad"}},200),
            ({"name":"main","commit":{"sha":"a"*40}},200),
            ({},404), ({},403),
        ):
            m=PolicyMock()
            def source(method,path,body=None):
                if path == MAIN_BRANCH:
                    self.assertEqual((method,body),("GET",None))
                    return status,copy.deepcopy(branch)
                return m.source_api(method,path,body)
            with self.subTest(branch=branch,status=status), self.assertRaises(ContractError):
                self.resolver()(m.context,fixtures.DATA_ID,source)
            self.assertFalse(any(path in (CLAIM_ENV,REPORT_ENV) for _,path in m.calls))

    def test_late_main_protection_loss_is_rejected_but_protected_tip_advance_is_safe(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for protected in (False,True):
            m=PolicyMock()
            reads=[]
            def source(method,path,body=None):
                if path == MAIN_BRANCH:
                    reads.append(path)
                    branch=main_branch(m.source_sha if len(reads)==1 else "f"*40)
                    if len(reads)>1:
                        branch["protected"]=protected
                    return 200,branch
                return m.source_api(method,path,body)
            if protected:
                policy,_=self.resolver()(m.context,fixtures.DATA_ID,source)
                self.assertEqual(policy["source_sha"],m.source_sha)
            else:
                with self.assertRaises(ContractError):
                    self.resolver()(m.context,fixtures.DATA_ID,source)
            self.assertEqual(len(reads),2)

    def test_rejects_invalid_private_repository_identity(self):
        from validate_chatgpt_exec_github_claim import ContractError
        resolver = self.resolver()
        for value in (0, True, "123", fixtures.SOURCE_ID, None):
            m = PolicyMock()
            with self.subTest(value=value), self.assertRaises(ContractError):
                resolver(m.context, value, m.source_api)


class PreviewTests(unittest.TestCase):
    def preview(self):
        import prepare_chatgpt_exec_canary as contract
        value = getattr(contract, "prepare_canary_preview", None)
        self.assertTrue(callable(value), "prepare_canary_preview is not implemented")
        return value

    def test_exact_fixed_request_preview_has_no_private_data_api_dependency(self):
        m = prep.MockPreparation()
        policy = dict(m.policy, workflow_id=123, actor_id=456, reviewer_id=789, environment_id=321)
        result = self.preview()(policy, prep.REQUEST, prep.COMMIT, fixtures.RUN, 1,
                                policy["source_sha"], m.source_api)
        self.assertEqual(result["result"], "prepared")
        self.assertEqual(result["operation"], "fixed-sentinel")
        self.assertEqual(result["request"]["request_blob"], m.blob)
        self.assertEqual(result["request"]["request_sha256"],
                         __import__("hashlib").sha256(m.payload).hexdigest())
        self.assertEqual(m.run_reads, 2)
        self.assertEqual(len(m.calls), 2)

    def test_preview_rejects_wrong_checkout_and_rerun_before_data_access(self):
        from validate_chatgpt_exec_github_claim import ContractError
        preview = self.preview()
        m = prep.MockPreparation()
        policy = dict(m.policy, workflow_id=123, actor_id=456, reviewer_id=789, environment_id=321)
        args = {"policy": policy, "request_id": prep.REQUEST, "request_commit": prep.COMMIT,
                "run_id": fixtures.RUN, "run_attempt": 1, "checkout_sha": policy["source_sha"],
                "source_api": m.source_api}
        for kwargs in ({"checkout_sha":"0"*40}, {"run_attempt":2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError):
                preview(**(args | kwargs))
        self.assertEqual(m.calls, [])


class EnvironmentRouteTests(unittest.TestCase):
    def test_only_fixed_environment_workflow_and_main_read_routes_are_allowed(self):
        from chatgpt_exec_canary_rest import CanaryRest
        from validate_chatgpt_exec_github_claim import ContractError
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            response = connection.getresponse.return_value
            response.status = 200
            response.getheaders.return_value = [
                ("Content-Type", "application/json"), ("Content-Length", "2")]
            response.read.return_value = b"{}"
            try:
                first = CanaryRest("source", TOKEN)("GET", CLAIM_ENV)
                second = CanaryRest("source", TOKEN)("GET", REPORT_ENV)
                branch = CanaryRest("source", TOKEN)("GET", MAIN_BRANCH)
                workflow = CanaryRest("source", TOKEN)("GET",
                    "/repos/" + SOURCE + "/actions/workflows/manual-chatgpt-exec-claim-canary.yml")
            except ContractError:
                self.fail("fixed environment and workflow read routes are not allowlisted")
            self.assertEqual(first, (200, {}))
            self.assertEqual(second, (200, {}))
            self.assertEqual(branch, (200, {}))
            self.assertEqual(workflow, (200, {}))
            for path in (CLAIM_ENV + "?x=1", "/repos/" + SOURCE + "/environments/other",
                         CLAIM_ENV + "/secrets/x",
                         MAIN_BRANCH + "/protection", MAIN_BRANCH + "?x=1",
                         MAIN_BRANCH.removesuffix("main") + "other",
                         "/repos/" + SOURCE + "/actions/workflows/other.yml"):
                with self.subTest(path=path), self.assertRaises(ContractError):
                    CanaryRest("source", TOKEN)("GET", path)
            with self.assertRaises(ContractError):
                CanaryRest("source", TOKEN)("POST", CLAIM_ENV, {})
            with self.assertRaises(ContractError):
                CanaryRest("source", TOKEN)("POST", MAIN_BRANCH, {})
            for role in ("data_read", "claim"):
                with self.assertRaises(ContractError):
                    CanaryRest(role, TOKEN)("GET", MAIN_BRANCH)


if __name__ == "__main__":
    unittest.main(verbosity=2)
