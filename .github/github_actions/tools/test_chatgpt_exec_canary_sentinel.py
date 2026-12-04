#!/usr/bin/env python3
"""Offline tests of the fixed, first-attempt canary execution result."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_jobs as fixtures
from validate_chatgpt_exec_github_claim import ContractError, canonical

SCHEMA = "dcoir.chatgpt_exec_canary_execution_result.v1"
NAME = "execution_result.json"


class SentinelTests(unittest.TestCase):
    def setUp(self):
        self.mock = fixtures.MockJobs()
        self.handoff = fixtures.JobTests().claim(self.mock)
        self.mock.phase("execute")
        self.temp = tempfile.TemporaryDirectory(prefix="sentinel-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "result"

    def module(self):
        try:
            import execute_chatgpt_exec_canary_sentinel as mod
        except ModuleNotFoundError as exc:
            if exc.name != "execute_chatgpt_exec_canary_sentinel":
                raise
            self.fail("Fixed-sentinel execution helper is not implemented")
        return mod

    def execute(self, **overrides):
        args = {
            "policy": self.mock.policy,
            "request": self.mock.request,
            "context": self.mock.context,
            "handoff": self.handoff,
            "expected_handoff_sha256": hashlib.sha256(canonical(self.handoff)).hexdigest(),
            "source_api": self.mock.source_api,
            "output_dir": self.output,
        }
        return self.module().execute_fixed_sentinel(**(args | overrides))

    def test_exact_canonical_result_binds_actual_job_and_request(self):
        mod = self.module()
        with patch.object(mod, "run_fixed_sentinel",
                          wraps=mod.run_fixed_sentinel) as run:
            result = self.execute()
        run.assert_called_once_with()
        self.assertEqual(set(result), {
            "schema", "operation", "sentinel", "request", "job_binding",
            "claim_handoff_sha256", "result", "exit_code",
        })
        self.assertEqual(result["schema"], SCHEMA)
        self.assertEqual(result["operation"], "fixed-sentinel")
        self.assertEqual(result["sentinel"], "sha256-known-answer-v1")
        self.assertEqual(result["request"], self.mock.request)
        self.assertEqual(result["job_binding"]["phase"], "execute")
        self.assertEqual(result["job_binding"]["source_sha"], self.mock.policy["source_sha"])
        self.assertEqual(result["job_binding"]["run_attempt"], 1)
        self.assertEqual(result["job_binding"]["jobs"]["execute"]["id"], 8002)
        self.assertEqual(result["claim_handoff_sha256"],
                         hashlib.sha256(canonical(self.handoff)).hexdigest())
        self.assertEqual(result["result"], "success")
        self.assertIs(type(result["exit_code"]), int)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(list(self.output.iterdir()), [self.output / NAME])
        self.assertEqual((self.output / NAME).read_bytes(), canonical(result) + b"\n")
        self.assertEqual(self.mock.claim_posts, 1)

    def test_sentinel_failure_is_a_result_not_an_authorization_failure(self):
        mod = self.module()
        with patch.object(mod, "run_fixed_sentinel", return_value=1) as run:
            result = self.execute()
        run.assert_called_once_with()
        self.assertEqual((result["result"], result["exit_code"]), ("failure", 1))
        self.assertEqual((self.output / NAME).read_bytes(), canonical(result) + b"\n")

    def test_known_answer_check_rejects_wrong_digest(self):
        mod = self.module()
        self.assertEqual(mod.run_fixed_sentinel(), 0)
        with patch.object(mod.hashlib, "sha256") as sha:
            sha.return_value.hexdigest.return_value = "0"*64
            self.assertEqual(mod.run_fixed_sentinel(), 1)
            sha.assert_called_once_with(b"abc")

    def test_forged_handoff_or_rerun_does_not_invoke_operation(self):
        mod = self.module()
        forged = copy.deepcopy(self.handoff)
        forged["job_binding"]["jobs"]["claim"]["id"] = 42
        with patch.object(mod, "run_fixed_sentinel") as run:
            for overrides in (
                {"handoff": forged},
                {"expected_handoff_sha256": "0"*64},
                {"expected_handoff_sha256": "not-a-digest"},
                {"request": dict(self.mock.request, script={"path": "script.ps1"})},
                {"context": dict(self.mock.context, run_attempt=2)},
                {"context": dict(self.mock.context, job="claim")},
            ):
                with self.subTest(overrides=overrides), self.assertRaises(ContractError):
                    self.execute(**overrides)
            run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_substituted_valid_claim_commit_never_invokes_sentinel(self):
        mod = self.module()
        changed = copy.deepcopy(self.handoff)
        changed["claim"]["claim_commit"] = "f"*40
        self.assertNotEqual(changed["claim"]["claim_commit"], self.handoff["claim"]["claim_commit"])
        with patch.object(mod, "run_fixed_sentinel", return_value=0) as run:
            with self.assertRaises(ContractError):
                self.execute(handoff=changed)
            run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_late_execution_runner_change_denies_result(self):
        mod = self.module()

        def drift():
            self.mock.jobs[2]["runner_id"] += 1
            return 0

        with patch.object(mod, "run_fixed_sentinel", side_effect=drift):
            with self.assertRaises(ContractError):
                self.execute()
        self.assertFalse((self.output / NAME).exists())

    def test_late_approval_change_never_exports_execution_result(self):
        mod = self.module()

        def drift():
            self.mock.reviews[0]["comment"] += " changed"
            return 0

        with patch.object(mod, "run_fixed_sentinel", side_effect=drift) as run:
            with self.assertRaises(ContractError):
                self.execute()
        run.assert_called_once_with()
        self.assertFalse((self.output / NAME).exists())
        self.assertEqual(self.mock.claim_posts, 1)

    def test_existing_output_directory_prevents_duplicate_operation(self):
        mod = self.module()
        self.execute()
        original = (self.output / NAME).read_bytes()
        with patch.object(mod, "run_fixed_sentinel") as run:
            with self.assertRaises(ContractError):
                self.execute()
            run.assert_not_called()
        self.assertEqual((self.output / NAME).read_bytes(), original)

    def test_noncanonical_result_status_fails_closed(self):
        mod = self.module()
        for code in (True, "0", -1, 2, None):
            with self.subTest(code=code):
                self.output = self.root / ("bad-" + str(code))
                with patch.object(mod, "run_fixed_sentinel", return_value=code):
                    with self.assertRaises(ContractError):
                        self.execute()
                self.assertFalse((self.output / NAME).exists())

    def test_strict_input_read_rejects_duplicates_and_nonfinite_values(self):
        mod = self.module()
        p = self.root / "input.json"
        for raw in (b'{"x":1,"x":2}', b'{"x":1e9999}', b'[]', b'{"x":NaN}',
                    b'\xff', b'x' * (32768 + 1)):
            with self.subTest(raw=raw[:30]), self.assertRaises(ContractError):
                p.write_bytes(raw)
                mod.read_input(p)
        p.write_bytes(canonical(self.handoff) + b"\n")
        self.assertEqual(mod.read_input(p, canonical_file=True), self.handoff)
        p.write_bytes(json.dumps(self.handoff, indent=2).encode())
        with self.assertRaises(ContractError):
            mod.read_input(p, canonical_file=True)

    def test_cli_records_success_and_failure_with_only_source_read_transport(self):
        mod = self.module()
        args = []
        for name in ("policy", "request", "context", "handoff"):
            path = self.root / (name + ".json")
            value = self.handoff if name == "handoff" else getattr(self.mock, name)
            path.write_bytes(canonical(value) + b"\n")
            args += ["--" + name + "-file", str(path)]
        args += ["--expected-handoff-sha256",
                 hashlib.sha256(canonical(self.handoff)).hexdigest()]
        for code in (0, 1):
            output = self.root / ("cli-" + str(code))
            with patch.dict(mod.os.environ, {"GITHUB_TOKEN": "synthetic-source-token"},
                            clear=True), patch.object(mod, "CanaryRest",
                            return_value=self.mock.source_api) as rest, patch.object(
                                mod, "run_fixed_sentinel", return_value=code):
                self.assertEqual(mod.main(args + ["--output-dir", str(output)]), 0)
                rest.assert_called_once_with("source", "synthetic-source-token")
            result = json.loads((output / NAME).read_bytes())
            self.assertEqual(result["exit_code"], code)
            self.assertEqual(result["result"], "success" if code == 0 else "failure")

    def test_cli_rejects_arbitrary_command_and_writer_credential(self):
        mod = self.module()
        args = []
        for name in ("policy", "request", "context", "handoff"):
            path = self.root / (name + ".json")
            value = self.handoff if name == "handoff" else getattr(self.mock, name)
            path.write_bytes(canonical(value) + b"\n")
            args += ["--" + name + "-file", str(path)]
        args += ["--output-dir", str(self.output), "--expected-handoff-sha256",
                 hashlib.sha256(canonical(self.handoff)).hexdigest()]
        with patch.object(mod, "CanaryRest") as rest:
            with self.assertRaises(SystemExit) as exc:
                mod.main(args + ["--command", "echo arbitrary"])
            self.assertEqual(exc.exception.code, 2)
            with patch.dict(mod.os.environ, {
                "GITHUB_TOKEN": "synthetic-source-token",
                "CANARY_DATA_TOKEN": "synthetic-writer-token",
            }, clear=True):
                self.assertEqual(mod.main(args), 1)
            rest.assert_not_called()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
