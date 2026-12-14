#!/usr/bin/env python3
"""Regression coverage for the early, read-only PowerShell inventory gate."""
from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import unittest
from unittest.mock import patch

import run_pr_draft_fail_fast as runner


class DraftInventoryGateTests(unittest.TestCase):
    def setUp(self):
        self.command = [
            sys.executable, "-B",
            str(runner.ROOT / "project_sources/collector/tools/verify_powershell_surface_inventory_ci.py"),
            "--repo-root", ".", "--inventory",
            "project_sources/collector/powershell_surface_inventory.json",
        ]

    def test_inventory_runs_once_before_workflow_contracts(self):
        with patch.object(runner.subprocess, "check_output", return_value=b""), \
                patch.object(runner, "check_python_syntax"), \
                patch.object(runner.subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(), 0)
        self.assertEqual(run.call_args_list[0].args, (self.command,))
        self.assertEqual(run.call_args_list[0].kwargs, {"cwd": runner.ROOT, "check": True})
        self.assertEqual(sum(call.args == (self.command,) for call in run.call_args_list), 1)
        self.assertEqual(sum(call.args[0][-1] == str(runner.ROOT /
            ".github/github_actions/tools/test_pr_draft_inventory_gate.py")
            for call in run.call_args_list), 1)
        self.assertGreater(len(run.call_args_list), 1)

    def test_nonzero_inventory_result_stops_fast_gate(self):
        with patch.object(runner.subprocess, "check_output", return_value=b""), \
                patch.object(runner, "check_python_syntax"), \
                patch.object(runner.subprocess, "run", side_effect=
                             subprocess.CalledProcessError(1, self.command)) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                runner.main()
        run.assert_called_once_with(self.command, cwd=runner.ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
