#!/usr/bin/env python3
"""Offline tests of the isolated canary Git transport."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_chatgpt_report_network import DATA, URL, TOKEN, TARGET, git, claim_fixtures


class TransportTests(unittest.TestCase):
    def test_fixed_https_command_and_sanitized_credentials(self):
        from canary_report_git_transport import CanaryReportGit
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            # Instantiate only a local isolated repository; no live API.
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=path) as transport:
                self.assertEqual(git(transport.repo, "rev-parse", "--is-bare-repository"), "true")
                self.assertNotIn(TOKEN, (transport.repo / "config").read_text())
                repo_response = {"id": claim_fixtures.DATA_ID, "full_name": DATA,
                                 "private": True, "visibility": "private",
                                 "fork": False, "archived": False}
                oid = "a"*40
                with patch.object(transport, "_api", return_value=(200, repo_response)), \
                     patch("canary_report_git_transport.subprocess.run") as run:
                    run.return_value = subprocess.CompletedProcess([], 0,
                        f"{oid}\t{TARGET}\n".encode(), b"")
                    self.assertEqual(transport.tip(), oid)
                    args, kwargs = run.call_args.args[0], run.call_args.kwargs
                    self.assertEqual(args[-4:], ["ls-remote", "--exit-code", "--refs", URL, TARGET][-4:])
                    self.assertNotIn(TOKEN, " ".join(args))
                    env = kwargs["env"]
                    encoded = base64.b64encode(("x-access-token:" + TOKEN).encode()).decode()
                    self.assertTrue(any("Authorization: Basic " + encoded == v for v in env.values()))
                    self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
                    self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
                    self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
                    self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
                    self.assertNotIn("HTTPS_PROXY", env)
                    self.assertNotIn("GH_TOKEN", env)
                    self.assertTrue(kwargs["capture_output"])
                    self.assertEqual(run.call_count, 1)
                self.assertNotIn(TOKEN, (transport.repo / "config").read_text())

    def test_wrong_repository_and_ambiguous_ref_fail_closed(self):
        from canary_report_git_transport import CanaryReportGit, ContractError
        with tempfile.TemporaryDirectory() as temp:
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                repo = {"id": claim_fixtures.DATA_ID, "full_name": DATA,
                        "private": True, "visibility": "private", "fork": False, "archived": False}
                with patch.object(transport, "_api", return_value=(200, dict(repo, private=False))), \
                     patch("canary_report_git_transport.subprocess.run") as run:
                    with self.assertRaises(ContractError):
                        transport.tip()
                    run.assert_not_called()
                with patch.object(transport, "_api", return_value=(200, repo)), \
                     patch("canary_report_git_transport.subprocess.run") as run:
                    run.return_value = subprocess.CompletedProcess([], 0, b"wrong\n", b"")
                    with self.assertRaises(ContractError):
                        transport.tip()
                    run.side_effect = subprocess.TimeoutExpired(TOKEN, 2)
                    with self.assertRaises(ContractError) as error:
                        transport.tip()
                    self.assertNotIn(TOKEN, str(error.exception))
                    self.assertIsNone(error.exception.__cause__)

    def test_rejects_context_override_and_invalid_token(self):
        from canary_report_git_transport import CanaryReportGit, ContractError
        with tempfile.TemporaryDirectory() as temp:
            for token in ("", "bad\r\nheader", None):
                with self.assertRaises(ContractError):
                    CanaryReportGit(claim_fixtures.DATA_ID, token, root=Path(temp))
            with patch.dict(os.environ, {"GIT_DIR": "untrusted"}):
                with self.assertRaises(ContractError):
                    with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)):
                        pass


    def test_exact_fetch_and_nonforced_single_ref_push(self):
        from canary_report_git_transport import CanaryReportGit, ContractError
        with tempfile.TemporaryDirectory() as temp:
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                base, candidate = "a"*40, "b"*40
                with patch.object(transport, "tip", return_value=base), \
                     patch.object(transport, "_git") as run:
                    run.side_effect = [b"", b"commit\n"]
                    self.assertEqual(transport.fetch_tip(), base)
                    self.assertEqual(run.call_args_list[0].args, (
                        "fetch", "--no-tags", "--no-recurse-submodules", "--no-prune",
                        "--no-prune-tags", "--no-write-fetch-head", "--refmap=", URL, base))
                    self.assertEqual(run.call_args_list[0].kwargs, {"network": True})
                with patch.object(transport, "tip", return_value=base), \
                     patch.object(transport, "_git") as run:
                    commit = ("tree " + "c"*40 + "\nparent " + base + "\n\nreport").encode()
                    run.side_effect = [b"commit\n", commit, b""]
                    transport.push(candidate, base)
                    self.assertEqual(run.call_args.args, (
                        "push", "--porcelain", "--no-verify", "--no-follow-tags",
                        "--recurse-submodules=no", URL, candidate + ":" + TARGET))
                    self.assertEqual(run.call_args.kwargs, {"network": True})
                with patch.object(transport, "_git") as run:
                    run.side_effect = [b"commit\n", b"tree " + b"c"*40 + b"\n\nroot"]
                    with self.assertRaises(ContractError):
                        transport.push(candidate, base)
                    self.assertEqual(run.call_count, 2)

    def test_validation_requires_isolated_git_configuration(self):
        from canary_report_git_transport import CanaryReportGit, ContractError, LOCAL_CONFIG_ENV
        with tempfile.TemporaryDirectory() as temp:
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                with patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "0"}):
                    with self.assertRaises(ContractError):
                        transport.check_validation_context()
                with patch.dict(os.environ, LOCAL_CONFIG_ENV):
                    transport.check_validation_context()

if __name__ == "__main__":
    unittest.main(verbosity=2)
