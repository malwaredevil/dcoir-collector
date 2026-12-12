#!/usr/bin/env python3
"""Real disposable Git publication tests for canary protection drift."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stderr
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
from validate_chatgpt_exec_github_claim import ContractError, approval_digest, canonical
import test_chatgpt_exec_canary_archive as archives
import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_exec_canary_contents as contents
from test_chatgpt_exec_canary_runner import TOKEN, env_for, prior, source_for
from test_canary_destination_protection import DestinationMock
import run_chatgpt_exec_canary_job as runner
from validate_chatgpt_exec_canary_archive import read_verified_archive


class DestinationPublicationTests(unittest.TestCase):
    def test_seed_protection_drift_after_first_push_stops_export_and_second_push(self):
        import os
        from canary_report_git_transport import LOCAL_CONFIG_ENV
        from test_chatgpt_exec_canary_report import ReportSeedTests
        f = ReportSeedTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        original = f.transport.base.push

        def drift(candidate, base):
            original(candidate, base)
            f.jobs.protection_api.rulesets[1]["updated_at"] = "2025-01-03T00:00:00Z"

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                f.transport.base, "push", side_effect=drift):
            with self.assertRaisesRegex(ContractError, "Destination protection differs"):
                f.publish()
        self.assertEqual(len(f.transport.base.pushes), 1)
        self.assertFalse(f.seed_dir.exists())
        self.assertFalse(f.handoff_path.exists())
        self.assertEqual(f.jobs.claim_posts, 1)

    def test_finalizer_protection_drift_during_acquisition_denies_publication(self):
        from test_chatgpt_exec_canary_finalize import FinalizeTests
        f = FinalizeTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        def drift(_name):
            f.m.protection_api.rulesets[2]["updated_at"] = "2025-01-03T00:00:00Z"
        f.after_download = drift
        with self.assertRaisesRegex(ContractError, "Destination protection differs"):
            f.finalize()
        self.assertEqual(f.local.pushes, [])
        self.assertEqual(f.m.claim_posts, 1)

class RunnerOutcomeTests(unittest.TestCase):
    def test_extra_active_rulesets_with_unverifiable_conditions_fail_closed(self):
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        import test_chatgpt_exec_github_claim as fixtures
        for identity, include in ((1, ["refs/heads/*"]), (2, ["refs/tags/*"])):
            for admin in (True, False):
                for bypass in ([], [{"actor_type": "Integration"}]):
                    m = DestinationMock(hide_bypass=not admin)
                    extra = copy.deepcopy(m.rulesets[identity])
                    extra.update(id=3, bypass_actors=bypass)
                    extra["conditions"]["ref_name"]["include"] = include
                    m.inventory.append(extra)
                    m.rulesets[3] = extra
                    with self.subTest(identity=identity, admin=admin, bypass=bypass), \
                            self.assertRaisesRegex(ContractError, "Unverifiable destination ruleset conditions"):
                        destination_protection_digest(fixtures.DATA_ID, m, admin=admin)
                    self.assertTrue(all(method == "GET" for method, _ in m.calls))

    def test_extra_unverifiable_rulesets_fail_closed_in_both_readback_modes(self):
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        import test_chatgpt_exec_github_claim as fixtures
        for source_type, source in (
            ("Organization", "malwaredevil"),
            ("Enterprise", "example"),
            ("Repository", "malwaredevil/other"),
            (None, None),
        ):
            for admin in (True, False):
                m = DestinationMock(hide_bypass=not admin)
                inherited = copy.deepcopy(m.rulesets[1])
                inherited.update(id=3, source_type=source_type, source=source,
                                 bypass_actors=[{"actor_type": "Integration"}])
                m.inventory.append(inherited)
                m.rulesets[3] = inherited
                with self.subTest(source_type=source_type, admin=admin), \
                        self.assertRaisesRegex(ContractError, "Unverifiable destination ruleset source"):
                    destination_protection_digest(fixtures.DATA_ID, m, admin=admin)
                self.assertTrue(all(method == "GET" for method, _ in m.calls))

    def test_verified_failure_exports_result_directory_but_not_terminal_failure_output(self):
        f = contents.ContentTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        m = f.m
        execute = artifacts.MockArtifacts("execute")
        m.jobs, m.context, m.artifacts, m.expected = (
            execute.jobs, execute.context, execute.artifacts, execute.expected)
        for key in ("actor", "triggering_actor"):
            m.run[key]["type"] = "User"
        preparation = {"policy": m.policy, "request": m.request, "report_environment_id": 322,
                       "claim_sha256": approval_digest(m.policy, m.request)}
        needs = prior(preparation, {"seed": "receipt"}, f.digest)
        handoff = artifacts.NAMES[1]
        raw = archives.make_zip(f.contents[handoff].items())
        digest = hashlib.sha256(raw).hexdigest()
        needs["claim"]["outputs"]["handoff_digest"] = digest
        m.expected[handoff]["digest"] = digest
        m.artifacts[1].update(size_in_bytes=len(raw), digest="sha256:" + digest)

        def download(metadata, request_id, token):
            self.assertEqual(token, TOKEN)
            return read_verified_archive(metadata, request_id, raw)

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(runner, "download_verified_archive", side_effect=download), \
                patch("execute_chatgpt_exec_canary_sentinel.run_fixed_sentinel", return_value=1) as sentinel:
            out, summary = runner.run_phase(
                context=m.context, env={"CANARY_NEEDS": canonical(needs).decode()},
                root=ROOT, scratch=Path(temp), source_api=source_for(m),
                source_token=TOKEN, now=artifacts.NOW)
            self.assertEqual(set(out), {"result_dir"})
            result = json.loads((Path(out["result_dir"]) / "execution_result.json").read_bytes())
            self.assertEqual((result["result"], result["exit_code"]), ("failure", 1))
            self.assertIn("Fixed sentinel recorded: failure.", summary)
            sentinel.assert_called_once_with()

    def test_main_defers_failure_exit_until_finalization_and_never_exports_rejection(self):
        for phase, outputs, error, expected_exit in (
            ("execute", {"result_dir": "/verified/execution"}, None, 0),
            ("finalize", {"sentinel_result": "failure"}, None, 1),
            ("finalize", {"sentinel_result": "success"}, None, 0),
            ("execute", None, ContractError("integrity rejected"), 1),
            ("finalize", None, ContractError("authorization rejected"), 1),
        ):
            with self.subTest(phase=phase, outputs=outputs, error=error), \
                    tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
                context = artifacts.MockArtifacts(phase).context
                output = Path(temp) / "output"
                summary = Path(temp) / "summary"
                output.touch()
                summary.touch()
                env = env_for(context) | {
                    "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux",
                    "RUNNER_TEMP": temp, "GITHUB_WORKSPACE": str(ROOT),
                    "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary),
                    "GITHUB_TOKEN": TOKEN,
                }
                if phase == "finalize":
                    env.update(CANARY_DATA_TOKEN="synthetic-data", CANARY_NEEDS="{}")
                    stack.enter_context(patch.object(runner, "read_needs", return_value={
                        "prepare": {"preparation": '{"policy":{"data_repository_id":123}}'}}))
                    stack.enter_context(patch.object(runner, "CanaryReportGit"))
                stack.enter_context(patch.dict(runner.os.environ, env, clear=True))
                stack.enter_context(patch.object(runner, "guard_inherited_git_context"))
                git = stack.enter_context(patch.object(runner.subprocess, "run"))
                git.return_value.stdout = (context["checkout_sha"] + "\n").encode()
                stack.enter_context(patch.object(
                    runner, "run_phase", return_value=(outputs, "verified\n"), side_effect=error))
                stack.enter_context(redirect_stderr(io.StringIO()))
                self.assertEqual(runner.main(), expected_exit)
                if error:
                    self.assertEqual(output.read_bytes(), b"")
                    self.assertEqual(summary.read_bytes(), b"")
                else:
                    self.assertEqual(output.read_text(), "".join(
                        key + "=" + value + "\n" for key, value in outputs.items()))
                    self.assertEqual(summary.read_text(), "verified\n")


class RulesetTimestampTests(unittest.TestCase):
    def test_live_timestamp_format_and_exact_revision_binding(self):
        from resolve_chatgpt_exec_canary_policy import (
            destination_protection_digest, require_destination_protection)
        from verify_canary_destination_protection import verified_digest
        import test_chatgpt_exec_github_claim as fixtures

        m = DestinationMock()
        # Observed API shape: fractional seconds and an explicit UTC offset.
        m.rulesets[1].update(created_at="2025-12-09T20:18:30.173+01:00",
                             updated_at="2025-12-09T20:18:30.194+01:00")
        m.rulesets[2].update(created_at="2025-12-09T20:18:57.431+01:00",
                             updated_at="2025-12-09T20:18:57.457+01:00")
        digest = verified_digest(fixtures.DATA_ID, m)
        self.assertEqual(len(m.calls), 10)
        self.assertTrue(all(method == "GET" for method, _ in m.calls))
        m.hide_bypass = True
        require_destination_protection(fixtures.DATA_ID, m, digest)
        # Equivalent API timestamp spellings must agree.
        m.rulesets[1].update(created_at="2025-12-09T19:18:30.173Z",
                             updated_at="2025-12-09T19:18:30.194000+00:00")
        m.rulesets[2].update(created_at="2025-12-09T14:18:57.431000-05:00",
                             updated_at="2025-12-10T00:48:57.4570+05:30")
        self.assertEqual(destination_protection_digest(
            fixtures.DATA_ID, m, admin=False), digest)
        require_destination_protection(fixtures.DATA_ID, m, digest)
        rows = copy.deepcopy(list(m.rulesets.values()))
        for row in rows:
            del row["source_type"]
            row["rules"] = sorted(row["rules"], key=canonical)
        rows[0].update(created_at="2025-12-09T19:18:30.173000Z",
                       updated_at="2025-12-09T19:18:30.194000Z")
        rows[1].update(created_at="2025-12-09T19:18:57.431000Z",
                       updated_at="2025-12-09T19:18:57.457000Z")
        payload = {"schema": "dcoir.canary_destination_protection.v2",
                   "repository": m.repository["full_name"],
                   "repository_id": fixtures.DATA_ID, "rulesets": rows}
        self.assertEqual(hashlib.sha256(canonical(payload)).hexdigest(), digest)
        # Genuine microsecond drift or precision loss must still be rejected.
        for key, changed in (("created_at", "2025-12-09T19:18:30.173001Z"),
                             ("updated_at", "2025-12-09T19:18:30.194001Z"),
                             ("updated_at", "2025-12-09T19:18:30.19Z")):
            previous = m.rulesets[1][key]
            m.rulesets[1][key] = changed
            with self.subTest(key=key, changed=changed), self.assertRaisesRegex(
                    ContractError, "Destination protection differs"):
                require_destination_protection(fixtures.DATA_ID, m, digest)
            m.rulesets[1][key] = previous

    def test_ruleset_revision_order_uses_utc_instant(self):
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        import test_chatgpt_exec_github_claim as fixtures

        m = DestinationMock()
        m.rulesets[1].update(created_at="2025-01-02T00:00:00.000001+02:00",
                             updated_at="2025-01-01T22:00:00.000002Z")
        destination_protection_digest(fixtures.DATA_ID, m, admin=True)
        m.rulesets[1]["updated_at"] = "2025-01-01T22:00:00.000000Z"
        with self.assertRaises(ContractError):
            destination_protection_digest(fixtures.DATA_ID, m, admin=True)

    def test_malformed_and_future_revision_timestamps_fail_closed(self):
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        import test_chatgpt_exec_github_claim as fixtures

        for bad in (None, 123, "2025-01-02T00:00:00", "2025-01-02 00:00:00Z",
                    "2025-01-02T00:00:00Z\n", "2025-01-02T00:00:00+00:60",
                    "2025-01-02T00:00:00+24:00", "2025-01-02T00:00:00+0100",
                    "2025-01-02T00:00:00-00:00", "2025-02-30T00:00:00Z",
                    "2025-01-02T00:00:60Z", "2025-01-02T00:00:00.1234567Z",
                    "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",
                    "9999-01-01T00:00:00.001Z"):
            for admin in (True, False):
                m = DestinationMock(hide_bypass=not admin)
                m.rulesets[1]["updated_at"] = bad
                with self.subTest(bad=bad, admin=admin), self.assertRaises(ContractError):
                    destination_protection_digest(fixtures.DATA_ID, m, admin=admin)
                self.assertTrue(all(method == "GET" for method, _ in m.calls))

    def test_internal_progress_timestamp_contract_is_not_relaxed(self):
        from validate_chatgpt_report_transition import parse_timestamp

        parse_timestamp("2025-01-02T00:00:00Z")
        for value in ("2025-01-02T00:00:00.001Z", "2025-01-02T01:00:00+01:00"):
            with self.assertRaises(ContractError):
                parse_timestamp(value)


if __name__ == "__main__":
    unittest.main()
