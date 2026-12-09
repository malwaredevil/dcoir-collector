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
                    options = {
                        env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
                        for i in range(int(env["GIT_CONFIG_COUNT"]))
                    }
                    self.assertEqual(options["safe.bareRepository"], "all")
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

    def test_isolated_bare_repository_read_and_rebuild_commands(self):
        from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
        from validate_chatgpt_report_candidate import git_read
        from publish_chatgpt_report_local import git_run

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                transport.check_validation_context()
                real_run = subprocess.run

                def run_with_explicit_policy(*args, **kwargs):
                    env = dict(kwargs.get("env", os.environ))
                    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.bareRepository",
                               GIT_CONFIG_VALUE_0="explicit")
                    return real_run(*args, **dict(kwargs, env=env))

                with patch("subprocess.run", side_effect=run_with_explicit_policy):
                    self.assertEqual(git_read(transport.repo, "rev-parse", "--is-bare-repository").strip(), b"true")
                    self.assertEqual(git_run(transport.repo, "rev-parse", "--is-bare-repository").strip(), b"true")

    def test_create_commit_from_exact_report_files_without_remote_ref_mutation(self):
        from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
        from validate_chatgpt_report_candidate import REPORT_ROOT
        from test_chatgpt_report_transition import REQUEST
        from validate_chatgpt_exec_github_claim import ContractError

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                env = transport._environment(False)

                def run(*args, data=b""):
                    return subprocess.run(
                        ["git", "--no-replace-objects", "--git-dir", str(transport.repo), *args],
                        input=data, env=env, capture_output=True, check=True, timeout=30,
                    ).stdout.strip()

                blob = run("hash-object", "-w", "--stdin", data=b"base")
                tree = run("mktree", data=b"100644 blob " + blob + b"\tREADME.md\n")
                base = run("commit-tree", tree.decode(), "-m", "base").decode()
                root = REPORT_ROOT + REQUEST + "/"
                files = {
                    root + "progress_history.jsonl": b"{}\n",
                    root + "latest_progress_marker.json": b"{}\n",
                    root + "workflow_report.md": b"# report\n",
                }
                builder = getattr(transport, "create_commit_from_files", None)
                self.assertTrue(callable(builder), "create_commit_from_files is not implemented")
                candidate = builder(base, REQUEST, files)
                commit = run("cat-file", "commit", candidate)
                self.assertIn(b"parent " + base.encode(), commit)
                changed = run("diff-tree", "--no-commit-id", "--name-only", "-r",
                              base, candidate).decode().splitlines()
                self.assertEqual(set(changed), set(files))
                self.assertEqual(run("show", candidate + ":" + root + "workflow_report.md"),
                                 files[root + "workflow_report.md"].strip())
                self.assertEqual(run("for-each-ref"), b"")

                final_files = {**files, root + "final_readback_marker.json": b"marker"}
                final_candidate = builder(base, REQUEST, final_files)
                final_paths = run("diff-tree", "--no-commit-id", "--name-only", "-r",
                                  base, final_candidate).decode().splitlines()
                self.assertEqual(set(final_paths), set(final_files))
                self.assertEqual(run("show", final_candidate + ":" + root +
                                     "final_readback_marker.json"), b"marker")
                self.assertEqual(run("for-each-ref"), b"")

    def test_create_commit_rejects_paths_and_leaf_sets_outside_report_contract(self):
        from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
        from validate_chatgpt_report_candidate import REPORT_ROOT
        from test_chatgpt_report_transition import REQUEST
        from validate_chatgpt_exec_github_claim import ContractError

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with CanaryReportGit(claim_fixtures.DATA_ID, TOKEN, root=Path(temp)) as transport:
                env = transport._environment(False)

                def run(*args, data=b""):
                    return subprocess.run(
                        ["git", "--no-replace-objects", "--git-dir", str(transport.repo), *args],
                        input=data, env=env, capture_output=True, check=True, timeout=30,
                    ).stdout.strip()

                blob = run("hash-object", "-w", "--stdin", data=b"base")
                tree = run("mktree", data=b"100644 blob " + blob + b"\tREADME.md\n")
                base = run("commit-tree", tree.decode(), "-m", "base").decode()
                root = REPORT_ROOT + REQUEST + "/"
                valid = {
                    root + "progress_history.jsonl": b"{}\n",
                    root + "latest_progress_marker.json": b"{}\n",
                    root + "workflow_report.md": b"# report\n",
                }
                builder = getattr(transport, "create_commit_from_files", None)
                self.assertTrue(callable(builder), "create_commit_from_files is not implemented")
                for files in (
                    {**valid, ".github/other.txt": b"bad"},
                    {**valid, root + "../other.txt": b"bad"},
                    {root + "workflow_report.md": b"partial"},
                    {**valid, root + "unexpected.txt": b"bad"},
                ):
                    with self.subTest(paths=tuple(files)), self.assertRaises(ContractError):
                        builder(base, REQUEST, files)
if __name__ == "__main__":
    unittest.main(verbosity=2)
