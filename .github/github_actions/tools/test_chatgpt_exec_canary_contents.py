#!/usr/bin/env python3
"""Offline semantic validation of actual claim, sentinel and seed outputs."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_artifacts as fixtures
import test_chatgpt_exec_canary_jobs as jobs
from bind_chatgpt_exec_canary_jobs import claim_for_job
from execute_chatgpt_exec_canary_sentinel import execute_fixed_sentinel
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_github_claim import ContractError, canonical, read_approval

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import write_chatgpt_progress_report as writer

NAMES = fixtures.NAMES
MESSAGES = (
    "The fixed-sentinel request and protected claim are verified.",
    "The claim-bound harness is ready for its fixed harmless sentinel job.",
)


class ContentTests(unittest.TestCase):
    def setUp(self):
        self.m = fixtures.MockArtifacts()
        saved_jobs, saved_context = copy.deepcopy(self.m.jobs), copy.deepcopy(self.m.context)
        self.m.phase("claim")
        self.m.jobs[:2] = copy.deepcopy(saved_jobs[:2])
        self.m.jobs[1].update(status="in_progress", conclusion=None, completed_at=None)
        handoff = claim_for_job(self.m.policy, self.m.request, self.m.context,
                                self.m.source_api, self.m.data_api)
        self.digest = hashlib.sha256(canonical(handoff)).hexdigest()

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        scratch = Path(self.temp.name)
        self.m.phase("execute")
        self.m.jobs[:3] = copy.deepcopy(saved_jobs[:3])
        self.m.jobs[2].update(status="in_progress", conclusion=None, completed_at=None)
        result = execute_fixed_sentinel(policy=self.m.policy, request=self.m.request,
                    context=self.m.context, handoff=handoff,
                    expected_handoff_sha256=self.digest, source_api=self.m.source_api,
                    output_dir=scratch / "result")
        self.m.jobs, self.m.context = saved_jobs, saved_context
        self.binding = read_artifact_binding(self.m.policy, self.m.request,
                    self.m.context, self.m.expected, self.m.source_api, now=fixtures.NOW)
        self.approval = read_approval(self.m.policy, self.m.request, self.m.source_api)
        request_id = self.m.request["request_id"]
        self.root = "chatgpt-exec/" + request_id + "/"
        self.history = self.root + "progress_history.jsonl"
        self.marker = self.root + "latest_progress_marker.json"
        self.report = self.root + "workflow_report.md"
        report_root = ".github/chatgpt_staging/status_reports"
        env = {"GITHUB_REPOSITORY": self.m.policy["source_repository"],
               "GITHUB_SHA": self.m.policy["source_sha"],
               "GITHUB_RUN_ID": str(self.m.request["run_id"]),
               "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main"}
        original = Path.cwd()
        try:
            os.chdir(scratch)
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                for i, phase in enumerate(("request-resolved", "running-harness")):
                    args = ["writer", "--workflow", "chatgpt-exec", "--request-id", request_id,
                            "--request-path", self.m.request["request_path"], "--report-root",
                            report_root, "--phase", phase, "--result", "running",
                            "--message", MESSAGES[i]]
                    with patch.object(sys, "argv", args), patch.object(
                            writer, "utc_now", return_value=fixtures.timestamp(10+i)):
                        self.assertEqual(writer.main(), 0)
        finally:
            os.chdir(original)
        self.contents = {
            NAMES[0]: {path: (scratch / report_root / path).read_bytes().replace(b"\r\n", b"\n")
                       for path in (self.history, self.marker, self.report)},
            NAMES[1]: {"claim-handoff.json": canonical(handoff) + b"\n"},
            NAMES[2]: {"execution_result.json": (scratch / "result" / "execution_result.json").read_bytes()},
        }
        self.assertEqual(result["result"], "success")

    def validate(self, **overrides):
        try:
            from validate_chatgpt_exec_canary_contents import validate_predecessor_contents
        except ModuleNotFoundError as exc:
            if exc.name != "validate_chatgpt_exec_canary_contents":
                raise
            self.fail("Canary content validator is not implemented")
        args = dict(policy=self.m.policy, request=self.m.request,
                    artifact_binding=self.binding, approval=self.approval,
                    expected_handoff_sha256=self.digest, contents=self.contents)
        return validate_predecessor_contents(**(args | overrides))

    def test_exact_producer_outputs_and_report_rows(self):
        value = self.validate()
        self.assertEqual(value["claim_handoff_sha256"], self.digest)
        self.assertEqual(value["execution_result"]["result"], "success")
        self.assertEqual(value["execution_result"]["exit_code"], 0)
        self.assertEqual([x["phase"] for x in value["history"]],
                         ["request-resolved", "running-harness"])
        self.assertEqual(value["seed_files"], self.contents[NAMES[0]])
        self.assertEqual(self.m.claim_posts, 1)

    def test_reportable_failure_is_not_an_authorization_failure(self):
        value = json.loads(self.contents[NAMES[2]]["execution_result.json"])
        value.update(result="failure", exit_code=1)
        self.contents[NAMES[2]]["execution_result.json"] = canonical(value) + b"\n"
        self.assertEqual(self.validate()["execution_result"]["result"], "failure")

    def test_noncanonical_handoff_or_result_rejected(self):
        for name, file in ((NAMES[1], "claim-handoff.json"), (NAMES[2], "execution_result.json")):
            original = self.contents[name][file]
            for bad in (original[:-1], b"\xef\xbb\xbf"+original,
                        original.replace(b"{", b'{"schema":"duplicate",', 1),
                        json.dumps(json.loads(original), indent=2).encode(), b"[]\n"):
                self.contents[name][file] = bad
                with self.subTest(name=name, bad=bad[:40]), self.assertRaises(ContractError):
                    self.validate()
            self.contents[name][file] = original

    def test_substituted_claim_commit_or_job_identity_rejected(self):
        original = self.contents[NAMES[1]]["claim-handoff.json"]
        for mutate in (lambda h: h["claim"].update(claim_commit="f"*40),
                       lambda h: h["job_binding"]["jobs"]["claim"].update(id=999)):
            handoff = json.loads(original)
            mutate(handoff)
            self.contents[NAMES[1]]["claim-handoff.json"] = canonical(handoff)+b"\n"
            with self.assertRaises(ContractError):
                self.validate()

    def test_result_must_match_exact_request_job_claim_and_status(self):
        original = self.contents[NAMES[2]]["execution_result.json"]
        for mutate in (
            lambda v: v.update(exit_code=False),
            lambda v: v.update(result="failure"),
            lambda v: v.update(exit_code=2),
            lambda v: v.update(sentinel="arbitrary"),
            lambda v: v.update(claim_handoff_sha256="0"*64),
            lambda v: v["request"].update(run_attempt=True),
            lambda v: v["job_binding"]["jobs"]["execute"].update(runner_id=999),
            lambda v: v.update(extra="unexpected"),
        ):
            value = json.loads(original)
            mutate(value)
            self.contents[NAMES[2]]["execution_result.json"] = canonical(value)+b"\n"
            with self.assertRaises(ContractError):
                self.validate()

    def test_seed_wrong_history_or_time_window_rejected(self):
        original = self.contents[NAMES[0]][self.history]
        for mutate in (
            lambda h: h.reverse(),
            lambda h: h.pop(),
            lambda h: h[0].update(result="success"),
            lambda h: h[0].update(timestamp_utc=fixtures.timestamp(9)),
            lambda h: h[1].update(timestamp_utc=fixtures.timestamp(13)),
            lambda h: h[0].update(message="untrusted instructions"),
            lambda h: h[0].update(extra=["result: success"]),
            lambda h: h[0].update(artifact_name="other"),
            lambda h: h[0].update(github_run_attempt=True),
            lambda h: h[0].update(unknown="unexpected"),
        ):
            rows = [json.loads(line) for line in original.splitlines()]
            mutate(rows)
            self.contents[NAMES[0]][self.history] = b"".join(canonical(row)+b"\n" for row in rows)
            with self.assertRaises(ContractError):
                self.validate()

    def test_seed_marker_or_polling_report_cannot_disagree(self):
        marker = self.contents[NAMES[0]][self.marker]
        report = self.contents[NAMES[0]][self.report]
        for file, original, bad in (
            (self.marker, marker, marker.replace(b"running-harness", b"final-readback-commit")),
            (self.marker, marker, marker.replace(b'"schema":', b'"schema":"duplicate","schema":', 1)),
            (self.report, report, report.replace(b"- result: running", b"- result: success")),
            (self.report, report, report.replace(b"## Current status", b"- result: success\n## Current status")),
            (self.report, report, report+b"\nUntrusted extra instructions\n"),
        ):
            self.contents[NAMES[0]][file] = bad
            with self.assertRaises(ContractError):
                self.validate()
            self.contents[NAMES[0]][file] = original

    def test_wrong_file_set_or_untrusted_handoff_digest_rejected(self):
        for name in NAMES[:3]:
            contents = copy.deepcopy(self.contents)
            contents[name]["unexpected.txt"] = b"x"
            with self.assertRaises(ContractError):
                self.validate(contents=contents)
        with self.assertRaises(ContractError):
            self.validate(expected_handoff_sha256="0"*64)

    def test_consistent_seed_after_artifact_upload_is_rejected(self):
        # Alter all three files coherently, not just one field. An artifact
        # cannot contain a heartbeat timestamped after its recorded upload.
        for path in (self.history, self.marker, self.report):
            self.contents[NAMES[0]][path] = self.contents[NAMES[0]][path].replace(
                fixtures.timestamp(11).encode(), fixtures.timestamp(13).encode())
        with self.assertRaises(ContractError):
            self.validate()

    def test_consumer_binding_rejects_replayed_or_mistyped_job_evidence(self):
        for mutate in (
            lambda v: v["job_binding"].update(run_attempt=True),
            lambda v: v["job_binding"].update(source_sha="0"*40),
            lambda v: v["job_binding"]["jobs"]["claim"].update(id=8000),
            lambda v: v["job_binding"]["jobs"]["execute"].update(runner_id=False),
            lambda v: v["job_binding"]["jobs"]["claim"].update(completed_at=fixtures.timestamp(21)),
            lambda v: v["artifacts"][NAMES[2]].update(producer_job="claim"),
            lambda v: v["artifacts"][NAMES[0]].update(producer_job_id=8002),
            lambda v: v["job_binding"].update(phase="execute"),
        ):
            value = copy.deepcopy(self.binding)
            mutate(value)
            with self.assertRaises(ContractError):
                self.validate(artifact_binding=value)

    def test_matching_handoff_digest_cannot_override_bound_approval(self):
        handoff = json.loads(self.contents[NAMES[1]]["claim-handoff.json"])
        handoff["claim"]["record"]["approval_sha256"] = "0"*64
        self.contents[NAMES[1]]["claim-handoff.json"] = canonical(handoff)+b"\n"
        with self.assertRaises(ContractError):
            self.validate(expected_handoff_sha256=hashlib.sha256(canonical(handoff)).hexdigest())

    def test_finalizer_can_reuse_content_checks_with_same_predecessors(self):
        final = fixtures.MockArtifacts("finalize")
        binding = read_artifact_binding(final.policy, final.request, final.context,
                    final.expected, final.source_api, now=fixtures.NOW)
        self.assertEqual(self.validate(artifact_binding=binding)["claim_handoff_sha256"], self.digest)


if __name__ == "__main__":
    unittest.main(verbosity=2)
