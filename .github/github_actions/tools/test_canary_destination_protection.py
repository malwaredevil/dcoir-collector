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
    def __init__(self, fallback=None):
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
                    return 200, copy.deepcopy(value)
        if self.fallback:
            return self.fallback(method, path, body)
        raise AssertionError(path)


class DestinationTests(unittest.TestCase):
    def check(self, m):
        from resolve_chatgpt_exec_canary_policy import require_destination_protection
        require_destination_protection(fixtures.DATA_ID, m)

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
            data = DestinationMock(m.data_api)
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
