#!/usr/bin/env python3
"""Verified sentinel failures advance to publication; integrity errors do not."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stderr
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_archive as archives
import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_exec_canary_contents as contents
from test_chatgpt_exec_canary_runner import ROOT, TOKEN, env_for, prior, source_for
from test_canary_destination_protection import DestinationMock
import run_chatgpt_exec_canary_job as runner
from validate_chatgpt_exec_canary_archive import read_verified_archive
from validate_chatgpt_exec_github_claim import ContractError, approval_digest, canonical


class RunnerOutcomeTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
