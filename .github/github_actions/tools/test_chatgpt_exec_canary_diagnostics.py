#!/usr/bin/env python3
"""Adversarial tests for bounded canary failure diagnostics, without network."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
from chatgpt_exec_canary_diagnostics import (begin, checkpoint, end, failure_line,
                                             note_phase, note_rest, note_status)
from chatgpt_exec_canary_rest import CanaryRest, SOURCE, DATA
from validate_chatgpt_exec_github_claim import ContractError, get, protection_from_comment
from test_chatgpt_exec_canary_rest import FakeResponse

SECRET = "synthetic-only-secret-\\n::error::not-a-diagnostic"
APPROVALS = SOURCE + "/actions/runs/987654321/approvals"


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        token = begin()
        self.addCleanup(end, token)
        note_phase("claim")
        checkpoint("approval")

    def rejected(self, action):
        try:
            action()
        except ContractError as error:
            return failure_line(error)
        self.fail("Expected original fail-closed rejection")

    def test_exact_local_check_and_no_exception_message(self):
        line = self.rejected(lambda: protection_from_comment(SECRET, "expected"))
        self.assertRegex(line, r"phase=claim stage=approval site=claim_contract:[0-9]+")
        self.assertNotIn(SECRET, line)
        self.assertNotIn("Approval does not bind", line)
        self.assertNotIn(str(ROOT), line)
        self.assertNotIn("\n", line)

    def test_rest_denial_records_class_and_status_without_response_content(self):
        checkpoint("protection")
        path = DATA + "/rulesets/123"
        raw = ('{"message":"' + SECRET.replace("\\", "") + '"}').encode()
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = FakeResponse(403, raw=raw)
            line = self.rejected(lambda: get(CanaryRest("claim", SECRET), path))
            connection.request.assert_called_once()
            connection.close.assert_called_once()
        self.assertIn("last_rest_role=claim last_rest_method=GET", line)
        self.assertIn("last_rest_endpoint=data_ruleset last_http_status=403", line)
        self.assertNotIn(SECRET, line)
        self.assertNotIn(path, line)
        self.assertNotIn("123", line.split("last_rest_endpoint=")[1])
        self.assertNotIn("not-a-diagnostic", line)

    def test_wrapped_parser_failure_preserves_safe_deepest_site(self):
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = FakeResponse(
                200, raw=b'{"bad":"not-a-diagnostic","bad":2}')
            line = self.rejected(lambda: get(CanaryRest("source", SECRET), APPROVALS))
            connection.request.assert_called_once()
            connection.close.assert_called_once()
        self.assertRegex(line, r"site=rest:[0-9]+")
        self.assertIn("last_rest_endpoint=source_approvals last_http_status=200", line)
        self.assertNotIn("Duplicate REST JSON key", line)
        self.assertNotIn("not-a-diagnostic", line)

    def test_unavailable_transport_and_invalid_route_remain_fail_closed(self):
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.side_effect = TimeoutError(SECRET)
            line = self.rejected(lambda: get(CanaryRest("source", SECRET), APPROVALS))
            connection.request.assert_called_once()
            self.assertIn("last_rest_endpoint=source_approvals last_http_status=unknown", line)
            self.assertNotIn("not-a-diagnostic", line)
            connection.request.reset_mock()
            line = self.rejected(lambda: CanaryRest("source", SECRET)(
                "GET", APPROVALS + "?token=" + SECRET))
            connection.request.assert_not_called()
            self.assertIn("last_rest_endpoint=unknown last_http_status=unknown", line)
            self.assertNotIn("not-a-diagnostic", line)

    def test_fixed_labels_bounded_status_and_fresh_scopes(self):
        note_phase(SECRET)
        checkpoint(SECRET)
        note_rest(SECRET, SECRET, SECRET)
        note_status(True)
        line = failure_line(ValueError(SECRET))
        self.assertIn("phase=unknown stage=unknown site=unknown", line)
        self.assertIn("last_http_status=unknown", line)
        self.assertNotIn("not-a-diagnostic", line)
        note_phase("finalize")
        checkpoint("protection")
        note_rest("data_read", "GET", "data_rulesets")
        note_status(200)
        nested = begin()
        try:
            line = failure_line(ValueError(SECRET))
            self.assertIn("phase=unknown stage=runner_setup", line)
            self.assertIn("last_rest_endpoint=unknown last_http_status=unknown", line)
        finally:
            end(nested)
        self.assertIn("last_http_status=200", failure_line(ValueError(SECRET)))
        checkpoint("publication_finalize")
        self.assertIn("last_rest_endpoint=unknown last_http_status=unknown",
                      failure_line(ValueError(SECRET)))

    def test_cyclic_exception_chain_and_unprintable_exception_are_safe(self):
        class Hostile(ValueError):
            def __str__(self):
                raise AssertionError(SECRET)
            def __repr__(self):
                raise AssertionError(SECRET)
        first = Hostile(SECRET)
        second = Hostile(SECRET)
        first.__context__ = second
        second.__context__ = first
        line = failure_line(first)
        self.assertIn("site=unknown", line)
        self.assertNotIn("not-a-diagnostic", line)
        self.assertLess(len(line), 512)

    def test_runner_emits_safe_failure_and_never_continues(self):
        import run_chatgpt_exec_canary_job as runner
        env = {"RUNNER_ENVIRONMENT":"github-hosted", "RUNNER_OS":"Linux",
               "GITHUB_WORKSPACE":str(ROOT), "GITHUB_JOB":"claim", "GITHUB_TOKEN":SECRET}
        err, out = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(runner, "guard_inherited_git_context",
                             side_effect=ContractError(SECRET)), \
                patch.object(runner, "run_phase") as run, \
                redirect_stderr(err), redirect_stdout(out):
            self.assertEqual(runner.main(), 1)
            run.assert_not_called()
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Canary job rejected; reconcile any durable claim/report", err.getvalue())
        self.assertIn("Canary diagnostic: phase=claim stage=runner_setup", err.getvalue())
        self.assertNotIn("not-a-diagnostic", err.getvalue())
        self.assertEqual(len(err.getvalue().splitlines()), 2)


    def test_allowed_read_categories_and_expected_missing_claim(self):
        cases = (
            ("source", SOURCE + "/actions/runs/987654321", "source_run"),
            ("source", APPROVALS, "source_approvals"),
            ("source", SOURCE + "/actions/runs/987654321/attempts/1/jobs?per_page=100", "source_jobs"),
            ("source", SOURCE + "/actions/runs/987654321/artifacts?per_page=100", "source_artifacts"),
            ("source", SOURCE + "/environments/chatgpt-claim-canary", "source_environment"),
            ("source", SOURCE + "/branches/main", "source_main"),
            ("source", SOURCE + "/actions/workflows/manual-chatgpt-exec-claim-canary.yml", "source_workflow"),
            ("source", SOURCE + "/contents/.github/workflows/manual-chatgpt-exec-claim-canary.yml?ref=" + "a"*40, "source_workflow_content"),
            ("claim", DATA, "data_repository"),
            ("claim", DATA + "/branches/chatgpt-reports", "data_report_branch"),
            ("claim", DATA + "/rulesets?includes_parents=true&per_page=100", "data_rulesets"),
            ("claim", DATA + "/rulesets/123", "data_ruleset"),
            ("claim", DATA + "/git/ref/heads/chatgpt-requests", "data_request_ref"),
            ("claim", DATA + "/git/ref/tags/chatgpt-exec-claims/" + "b"*64, "data_claim_ref"),
            ("claim", DATA + "/git/blobs/" + "c"*40, "data_blob"),
            ("claim", DATA + "/git/trees/" + "d"*40 + "?recursive=1", "data_tree"),
            ("claim", DATA + "/git/commits/" + "e"*40, "data_commit"),
        )
        for role, path, label in cases:
            with self.subTest(label=label), \
                    patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
                status = 404 if label == "data_claim_ref" else 200
                connection = factory.return_value
                connection.getresponse.return_value = FakeResponse(status)
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    actual = CanaryRest(role, SECRET)("GET", path)
                self.assertEqual(actual, (status, {} if status == 404 else {"ok": True}))
                self.assertEqual(out.getvalue() + err.getvalue(), "")
                line = failure_line(ValueError(SECRET))
                self.assertIn(f"last_rest_endpoint={label} last_http_status={status}", line)
                self.assertNotIn(path, line)
                connection.request.assert_called_once()

    def test_failed_claim_mutation_diagnostic_is_bounded_and_not_retried(self):
        from create_chatgpt_exec_canary_claim import create_object
        checkpoint("claim")
        path = DATA + "/git/refs"
        body = {"ref": "refs/tags/chatgpt-exec-claims/" + "f"*64, "sha": "a"*40}
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = FakeResponse(409, raw=b'{"message":"not-a-diagnostic"}')
            line = self.rejected(lambda: create_object(CanaryRest("claim", SECRET), path, body))
            connection.request.assert_called_once()
            connection.close.assert_called_once()
        self.assertIn("last_rest_method=POST last_rest_endpoint=data_create_ref last_http_status=409", line)
        self.assertNotIn("not-a-diagnostic", line)
        self.assertNotIn("f"*64, line)
        self.assertNotIn(path, line)

    def test_real_log_injection_and_formatter_failure_do_not_leak(self):
        injected = "synthetic\\nsecret".replace("\\n", "\n") + "::error::unexpected"
        note_phase(injected)
        checkpoint(injected)
        note_rest(injected, injected, injected)
        note_status("403")
        line = failure_line(ValueError(injected))
        self.assertEqual(len(line.splitlines()), 1)
        self.assertNotIn("::error::", line)
        self.assertIn("phase=unknown stage=unknown", line)
        self.assertIn("last_http_status=unknown", line)
        with patch("chatgpt_exec_canary_diagnostics._failure_sites",
                   side_effect=ValueError(injected)):
            self.assertEqual(failure_line(ValueError(injected)), "Canary diagnostic unavailable.")



if __name__ == "__main__":
    unittest.main(verbosity=2)
