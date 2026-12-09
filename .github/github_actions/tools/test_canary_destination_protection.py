#!/usr/bin/env python3
"""Offline destination ruleset preflight and zero-write boundary tests."""
from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_github_claim as fixtures
import test_chatgpt_exec_canary_preparation as prep
from validate_chatgpt_exec_github_claim import ContractError, approval_digest, canonical


class DestinationMock:
    def __init__(self, fallback=None, hide_bypass=None):
        self.hide_bypass = (fallback is not None if hide_bypass is None else hide_bypass)
        self.root = "/repos/" + prep.DATA
        self.repository = {"full_name": prep.DATA, "id": fixtures.DATA_ID, "private": True,
                           "visibility": "private", "fork": False, "archived": False}
        self.branch = {"name": "chatgpt-reports", "protected": True,
                       "commit": {"sha": "a"*40}}
        self.rulesets = {}
        self.calls = []
        self.fallback = fallback
        for identity, target, ref, types in (
            (1, "branch", "refs/heads/chatgpt-reports",
             ("creation", "deletion", "non_fast_forward")),
            (2, "tag", "refs/tags/chatgpt-exec-claims/*", ("update", "deletion")),
        ):
            self.rulesets[identity] = {
                "id": identity, "source_type": "Repository", "source": prep.DATA,
                "target": target, "enforcement": "active", "bypass_actors": [],
                "created_at": "2025-01-01T00:00:00Z", "updated_at": "2025-01-02T00:00:00Z",
                "conditions": {"ref_name": {"include": [ref], "exclude": []}},
                "rules": [{"type": value} for value in types],
            }
        self.inventory = list(self.rulesets.values())

    def __call__(self, method, path, body=None):
        self.calls.append((method, path))
        if method == "GET" and body is None:
            if path == self.root:
                return 200, copy.deepcopy(self.repository)
            if path == self.root + "/branches/chatgpt-reports":
                return 200, copy.deepcopy(self.branch)
            if path == self.root + "/rulesets?includes_parents=true&per_page=100":
                return 200, copy.deepcopy(self.inventory)
            for identity, value in self.rulesets.items():
                if path == self.root + f"/rulesets/{identity}":
                    result = copy.deepcopy(value)
                    if self.hide_bypass:
                        result.pop("bypass_actors", None)
                    return 200, result
        if self.fallback:
            return self.fallback(method, path, body)
        raise AssertionError(path)


class DestinationTests(unittest.TestCase):
    def check(self, m):
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        return destination_protection_digest(fixtures.DATA_ID, m, admin=True)

    def test_active_fixed_ref_rules_are_read_with_destination_identity(self):
        m = DestinationMock()
        self.check(m)
        self.assertEqual(len(m.calls), 5)
        self.assertTrue(all(method == "GET" for method, _ in m.calls))

    def test_relaxed_or_incomplete_protections_fail_closed(self):
        variants = (
            lambda m: m.repository.update(id=1),
            lambda m: m.repository.update(private=False),
            lambda m: m.branch.update(protected=False),
            lambda m: m.branch.update(name="main"),
            lambda m: m.branch.update(commit={"sha": "invalid"}),
            lambda m: setattr(m, "inventory", []),
            lambda m: setattr(m, "inventory", m.inventory * 50),
            lambda m: setattr(m, "inventory", [m.inventory[0]] * 2),
            lambda m: m.rulesets[1].update(enforcement="evaluate"),
            lambda m: m.rulesets[2].update(enforcement="disabled"),
            lambda m: m.rulesets[1].update(bypass_actors=[{"actor_type": "Integration"}]),
            lambda m: m.rulesets[2].pop("bypass_actors"),
            lambda m: m.rulesets[1]["conditions"]["ref_name"].update(exclude=["refs/heads/chatgpt-reports"]),
            lambda m: m.rulesets[2]["conditions"]["ref_name"].update(include=["refs/tags/other/*"]),
            lambda m: m.rulesets[2]["conditions"].update(repository_name={}),
            lambda m: m.rulesets[1].update(source="malwaredevil/other"),
            lambda m: m.rulesets[2].update(rules=None),
        )
        for mutate in variants:
            m = DestinationMock()
            mutate(m)
            with self.subTest(mutate=mutate), self.assertRaises(ContractError):
                self.check(m)
        for identity in (1, 2):
            for index in range(len(DestinationMock().rulesets[identity]["rules"])):
                m = DestinationMock()
                m.rulesets[identity]["rules"].pop(index)
                with self.subTest(identity=identity, index=index), self.assertRaises(ContractError):
                    self.check(m)

    def test_contents_only_readback_requires_exact_independent_admin_proof(self):
        from resolve_chatgpt_exec_canary_policy import (
            destination_protection_digest, require_destination_protection)
        admin = DestinationMock()
        digest = destination_protection_digest(fixtures.DATA_ID, admin, admin=True)
        for value in admin.rulesets.values():
            value.pop("bypass_actors")
        require_destination_protection(fixtures.DATA_ID, admin, digest)
        with self.assertRaises(ContractError):
            destination_protection_digest(fixtures.DATA_ID, admin, admin=True)
        for wrong in ("0"*64, None, "not-a-digest"):
            with self.assertRaises(ContractError):
                require_destination_protection(fixtures.DATA_ID, admin, wrong)
        admin.rulesets[1]["updated_at"] = "2025-01-03T00:00:00Z"
        with self.assertRaises(ContractError):
            require_destination_protection(fixtures.DATA_ID, admin, digest)

    def test_visible_bypass_is_rejected_even_with_matching_proof(self):
        from resolve_chatgpt_exec_canary_policy import (
            destination_protection_digest, require_destination_protection)
        m = DestinationMock()
        digest = destination_protection_digest(fixtures.DATA_ID, m, admin=True)
        m.rulesets[2]["bypass_actors"] = [{"actor_type": "Integration"}]
        with self.assertRaises(ContractError):
            require_destination_protection(fixtures.DATA_ID, m, digest)

    def test_operator_readback_is_stable_and_only_uses_fixed_gets(self):
        import subprocess
        import verify_canary_destination_protection as verifier
        m = DestinationMock()
        digest = verifier.verified_digest(fixtures.DATA_ID, m)
        self.assertEqual(len(m.calls), 10)
        m.branch["commit"]["sha"] = "b"*40
        self.assertEqual(verifier.verified_digest(fixtures.DATA_ID, m), digest)
        count = 0

        def drift(method, path, body=None):
            nonlocal count
            count += 1
            if count == 6:
                m.rulesets[1]["updated_at"] = "2025-01-03T00:00:00Z"
            return m(method, path, body)

        with self.assertRaises(ContractError):
            verifier.verified_digest(fixtures.DATA_ID, drift)
        with patch.object(verifier.subprocess, "run") as run, patch.dict(
                verifier.os.environ, {"PATH": "fixture"}, clear=True):
            run.return_value = subprocess.CompletedProcess([], 0, stdout=b'{"id":123}')
            self.assertEqual(verifier.operator_api("GET", verifier.ROOT), (200, {"id": 123}))
            self.assertEqual(run.call_args.args[0],
                             ["gh", "api", "--hostname", "github.com", "--method", "GET",
                              "-H", "X-GitHub-Api-Version: 2022-11-28", verifier.ROOT])
            run.reset_mock()
            for method, path in (("POST", verifier.ROOT),
                                 ("GET", verifier.ROOT + "/rulesets/1/history"),
                                 ("GET", "https://example.invalid")):
                with self.assertRaises(ContractError):
                    verifier.operator_api(method, path)
            run.assert_not_called()
            with patch.dict(verifier.os.environ, {"GITHUB_ACTIONS": "true"}):
                with self.assertRaises(ContractError):
                    verifier.operator_api("GET", verifier.ROOT)
            run.assert_not_called()

    def test_approval_proof_is_required_and_fresh_before_writes(self):
        from create_chatgpt_exec_canary_claim import create_claim_commit
        from test_chatgpt_exec_canary_rest import MockObjects
        for bad in ("", " protection sha256:" + "0"*64,
                    " protection sha256:" + "f"*64 + "\n"):
            m = MockObjects()
            m.reviews[0]["comment"] = "approve-chatgpt-exec sha256:" + m.prepared["approval_sha256"] + bad
            with self.subTest(bad=bad), self.assertRaises(ContractError):
                create_claim_commit(m.policy, m.prepared["request"], m.policy["source_sha"],
                                    m.source_api, m.data_api)
            self.assertEqual(m.posts, [])
        m = MockObjects()
        reads = 0

        def source(method, path, body=None):
            nonlocal reads
            if path.endswith("/approvals"):
                reads += 1
                if reads == 2:
                    m.reviews[0]["comment"] = (
                        "approve-chatgpt-exec sha256:" + m.prepared["approval_sha256"]
                        + " protection sha256:" + "0"*64)
            return m.source_api(method, path, body)

        with self.assertRaises(ContractError):
            create_claim_commit(m.policy, m.prepared["request"], m.policy["source_sha"],
                                source, m.data_api)
        self.assertEqual(m.posts, [])

    def test_late_protection_drift_stops_further_claim_mutations(self):
        from create_chatgpt_exec_canary_claim import create_claim_commit
        from test_chatgpt_exec_canary_rest import MockObjects
        m = MockObjects()

        def data(method, path, body=None):
            result = m.data_api(method, path, body)
            if method == "POST" and path.endswith("/git/blobs"):
                m.protection_api.rulesets[1]["updated_at"] = "2025-01-03T00:00:00Z"
            return result

        with self.assertRaises(ContractError):
            create_claim_commit(m.policy, m.prepared["request"], m.policy["source_sha"],
                                m.source_api, data)
        self.assertEqual(len(m.posts), 1)
        self.assertTrue(m.posts[0][0].endswith("/git/blobs"))

    def test_publication_requires_same_independently_approved_protection(self):
        from test_chatgpt_exec_canary_publication_approval import ApprovalTests
        f = ApprovalTests()
        f.setUp()
        approval = f.read()
        self.assertEqual(approval["claim_approval"]["protection_sha256"],
                         approval["publication_approval"]["protection_sha256"])
        f.m.reviews[1]["comment"] = (
            f.m.reviews[1]["comment"].split(" protection sha256:")[0]
            + " protection sha256:" + "0"*64)
        with self.assertRaises(ContractError):
            f.read()

    def test_denied_or_malformed_api_read_is_not_protection_evidence(self):
        for status, value in ((403, {}), (404, {}), (200, {}), (200, None)):
            m = DestinationMock()
            def api(method, path, body=None):
                if "/rulesets" in path:
                    return status, value
                return m(method, path, body)
            with self.subTest(status=status, value=value), self.assertRaises(ContractError):
                self.check(api)

    def test_writer_jobs_reject_protection_drift_before_any_mutation(self):
        import run_chatgpt_exec_canary_job as runner
        import test_chatgpt_exec_canary_artifacts as artifacts
        from test_chatgpt_exec_canary_runner import source_for, prior
        for phase in ("claim", "finalize"):
            m = artifacts.MockArtifacts(phase)
            for key in ("actor", "triggering_actor"):
                m.run[key]["type"] = "User"
            prepared = {"policy": m.policy, "request": m.request, "report_environment_id": 322,
                        "claim_sha256": approval_digest(m.policy, m.request)}
            needs = prior(prepared, {}, "a"*64)
            if phase == "claim":
                needs = {"prepare": needs["prepare"]}
            else:
                needs["execute"] = {"result": "success", "outputs": {
                    "result_id": "7002", "result_digest": "3"*64}}
                needs["prepare_publication"] = {"result": "success", "outputs": {
                    "publication_sha256": "4"*64, "bundle_id": "7003", "bundle_digest": "5"*64}}
            if phase == "finalize":
                m.reviews.append({
                    "state": "approved",
                    "comment": "approve-chatgpt-report sha256:" + "4"*64
                               + " protection sha256:" + m.protection_digest,
                    "user": {"id": m.policy["reviewer_id"], "type": "User"},
                    "environments": [{"id": 322}],
                })
            data = DestinationMock(m.data_api, hide_bypass=True)
            data.rulesets[2]["rules"].pop()
            with tempfile.TemporaryDirectory() as temp, \
                    patch.object(runner, "claim_for_job") as claim, \
                    patch.object(runner, "publish_progress_seed") as seed, \
                    patch.object(runner, "finalize_publication") as finalize:
                with self.subTest(phase=phase), self.assertRaisesRegex(
                        ContractError, "immutable claim-tag protections"):
                    runner.run_phase(context=m.context, env={
                        "CANARY_NEEDS": canonical(needs).decode(), "CANARY_DATA_TOKEN": "synthetic-data"},
                        root=Path(__file__).resolve().parents[3], scratch=Path(temp),
                        source_api=source_for(m), source_token="synthetic-source",
                        data_api=data, transport=object())
                claim.assert_not_called()
                seed.assert_not_called()
                finalize.assert_not_called()
                self.assertEqual(m.claim_posts, 0)
                self.assertEqual(list(Path(temp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
