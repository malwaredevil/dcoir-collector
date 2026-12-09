#!/usr/bin/env python3
"""Offline claim-bound publication of the two initial canary report phases."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))

import test_chatgpt_exec_canary_jobs as jobs_fixtures
import test_chatgpt_report_network as network_fixtures
from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
from validate_chatgpt_exec_github_claim import canonical
from validate_chatgpt_report_candidate import ContractError, REPORT_ROOT

TOKEN = "synthetic-token-never-real"
SEED_NAMES = {
    "progress_history.jsonl", "latest_progress_marker.json", "workflow_report.md",
}


class SnapshotTransport:
    """Use the production local Git snapshot builder with the real local publisher."""
    def __init__(self, base, builder):
        self.base = base
        self.builder = builder

    def __getattr__(self, name):
        return getattr(self.base, name)

    def create_commit_from_files(self, base, request_id, files):
        return self.builder.create_commit_from_files(base, request_id, files)


class FailSecondPush(SnapshotTransport):
    def push(self, candidate, base):
        if len(self.base.pushes) == 1:
            self.base.pushes.append((candidate, base))
            raise ContractError("Synthetic second-phase refusal")
        return self.base.push(candidate, base)


class ReportSeedTests(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs_fixtures.MockJobs()
        self.handoff = jobs_fixtures.JobTests().claim(self.jobs)
        self.network = network_fixtures.NetworkPublicationTests()
        self.network.setUp()
        self.addCleanup(self.network.doCleanups)
        self.builder_temp = tempfile.TemporaryDirectory(prefix="seed-builder-")
        self.addCleanup(self.builder_temp.cleanup)
        builder = CanaryReportGit(self.jobs.policy["data_repository_id"], TOKEN)
        builder._temp = self.builder_temp
        builder.repo = self.network.transport.repo
        self.transport = SnapshotTransport(self.network.transport, builder)
        self.seed_dir = self.network.f.root / "progress-seed"
        self.handoff_path = self.network.f.root / "claim-handoff.json"

    def publisher(self):
        try:
            from publish_chatgpt_exec_progress_seed import publish_progress_seed
        except ModuleNotFoundError:
            self.fail("publish_progress_seed is not implemented")
        return publish_progress_seed

    def publish(self, *, transport=None, handoff=None):
        return self.publisher()(
            policy=self.jobs.policy,
            request=self.jobs.request,
            context=self.jobs.context,
            handoff=self.handoff if handoff is None else handoff,
            source_api=self.jobs.source_api,
            data_api=self.jobs.data_api,
            transport=self.transport if transport is None else transport,
            repo_root=ROOT,
            seed_dir=self.seed_dir,
            handoff_output=self.handoff_path,
        )

    def test_publishes_two_initial_phases_and_exports_exact_three_file_seed(self):
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            result = self.publish()

        self.assertEqual(result["schema"], "dcoir.chatgpt_exec_canary_progress_seed.v1")
        self.assertEqual(result["result"], "published")
        self.assertEqual([row["phase"] for row in result["phase_receipts"]],
                         ["request-resolved", "running-harness"])
        self.assertTrue(all(row["phase_result"] == "running" for row in result["phase_receipts"]))
        self.assertTrue(all(row["publication_status"] == "verified"
                            for row in result["phase_receipts"]))
        self.assertEqual(len(self.network.transport.pushes), 2)
        self.assertEqual(result["claim_handoff_sha256"],
                         hashlib.sha256(canonical(self.handoff)).hexdigest())
        self.assertEqual(self.handoff_path.read_bytes(), canonical(self.handoff) + b"\n")

        request_id = self.jobs.request["request_id"]
        report_dir = self.seed_dir / "chatgpt-exec" / request_id
        actual = {p.name for p in report_dir.iterdir()}
        self.assertEqual(actual, SEED_NAMES)
        self.assertTrue(all(p.is_file() and not p.is_symlink() for p in report_dir.iterdir()))
        history = (report_dir / "progress_history.jsonl").read_bytes()
        rows = [json.loads(line) for line in history.splitlines()]
        self.assertEqual([row["phase"] for row in rows],
                         ["request-resolved", "running-harness"])
        self.assertEqual([row["result"] for row in rows], ["running", "running"])
        self.assertFalse((report_dir / "final_readback_marker.json").exists())

        expected_paths = {
            f"chatgpt-exec/{request_id}/{name}" for name in SEED_NAMES
        }
        self.assertEqual({row["path"] for row in result["progress_seed"]["files"]},
                         expected_paths)
        for row in result["progress_seed"]["files"]:
            content = (self.seed_dir / row["path"]).read_bytes()
            self.assertEqual(row["size"], len(content))
            self.assertEqual(row["sha256"], hashlib.sha256(content).hexdigest())

        remote = self.network.f.remote
        remote_history = subprocess.run(
            ["git", "--git-dir", str(remote), "show",
             "refs/heads/chatgpt-reports:" + REPORT_ROOT + request_id + "/progress_history.jsonl"],
            capture_output=True, check=True,
        ).stdout
        self.assertEqual(remote_history, history)
        self.assertEqual(self.network.transport.tip(),
                         result["phase_receipts"][-1]["remote_head_sha"])

    def test_changed_claim_handoff_is_rejected_before_publication(self):
        bad = copy.deepcopy(self.handoff)
        bad["job_binding"]["jobs"]["claim"]["id"] += 1
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with self.assertRaises(ContractError):
                self.publish(handoff=bad)
        self.assertEqual(self.network.transport.pushes, [])
        self.assertFalse(self.seed_dir.exists())
        self.assertFalse(self.handoff_path.exists())

    def test_second_phase_failure_retains_first_remote_phase_without_seed_export(self):
        transport = FailSecondPush(self.network.transport, self.transport.builder)
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with self.assertRaises(ContractError):
                self.publish(transport=transport)
        self.assertEqual(len(self.network.transport.pushes), 2)
        self.assertFalse(self.seed_dir.exists())
        self.assertFalse(self.handoff_path.exists())
        request_id = self.jobs.request["request_id"]
        path = REPORT_ROOT + request_id + "/progress_history.jsonl"
        remote_history = subprocess.run(
            ["git", "--git-dir", str(self.network.f.remote), "show",
             "refs/heads/chatgpt-reports:" + path],
            capture_output=True, check=True,
        ).stdout
        rows = [json.loads(line) for line in remote_history.splitlines()]
        self.assertEqual([row["phase"] for row in rows], ["request-resolved"])

    def assert_rejected_before_publication(self, bad_phase, mutate):
        import publish_chatgpt_exec_progress_seed as seed

        writer = seed._write_phase
        publisher = seed.publish_network

        def malformed(writer_path, scratch, policy, request, phase, message):
            writer(writer_path, scratch, policy, request, phase, message)
            if phase == bad_phase:
                report_dir = (scratch / REPORT_ROOT / request["request_id"])
                mutate(report_dir)

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                seed, "_write_phase", side_effect=malformed), patch.object(
                seed, "publish_network", wraps=publisher) as publish:
            with self.assertRaises(ContractError):
                self.publish()
        expected = 0 if bad_phase == "request-resolved" else 1
        self.assertEqual(publish.call_count, expected)
        self.assertEqual(len(self.network.transport.pushes), expected)
        self.assertFalse(self.seed_dir.exists())
        self.assertFalse(self.handoff_path.exists())

    def test_duplicate_history_keys_are_rejected_before_first_publication(self):
        def mutate(report_dir):
            path = report_dir / "progress_history.jsonl"
            path.write_bytes(path.read_bytes().replace(b"{", b'{"phase":"request-resolved",', 1))
        self.assert_rejected_before_publication("request-resolved", mutate)

    def test_marker_mismatch_is_rejected_before_second_publication(self):
        def mutate(report_dir):
            path = report_dir / "latest_progress_marker.json"
            marker = json.loads(path.read_bytes())
            marker["phase"] = "request-resolved"
            path.write_text(json.dumps(marker), encoding="utf-8")
        self.assert_rejected_before_publication("running-harness", mutate)

    def test_injected_polling_field_is_rejected_before_first_publication(self):
        def mutate(report_dir):
            path = report_dir / "workflow_report.md"
            with path.open("a", encoding="utf-8") as report:
                report.write("\n- result: success\n")
        self.assert_rejected_before_publication("request-resolved", mutate)

    def test_second_phase_requires_two_records_before_publication(self):
        import publish_chatgpt_exec_progress_seed as seed

        writer = seed._write_phase
        publisher = seed.publish_network

        def omit_second(writer_path, scratch, policy, request, phase, message):
            if phase == "request-resolved":
                writer(writer_path, scratch, policy, request, phase, message)

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                seed, "_write_phase", side_effect=omit_second), patch.object(
                seed, "publish_network", wraps=publisher) as publish:
            with self.assertRaisesRegex(ContractError, "Unexpected number"):
                self.publish()
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(len(self.network.transport.pushes), 1)
        self.assertFalse(self.seed_dir.exists())

    def test_first_phase_requires_one_record_before_publication(self):
        import publish_chatgpt_exec_progress_seed as seed

        writer = seed._write_phase

        def extra_phase(writer_path, scratch, policy, request, phase, message):
            writer(writer_path, scratch, policy, request, phase, message)
            writer(writer_path, scratch, policy, request, "running-harness", message)

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                seed, "_write_phase", side_effect=extra_phase), patch.object(
                seed, "publish_network") as publish:
            with self.assertRaisesRegex(ContractError, "Unexpected number"):
                self.publish()
        publish.assert_not_called()
        self.assertEqual(self.network.transport.pushes, [])
        self.assertFalse(self.seed_dir.exists())

    def test_lost_ack_reconciles_each_phase_without_an_extra_push(self):
        self.network.transport.lose_ack = True
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            result = self.publish()
        self.assertEqual(len(self.network.transport.pushes), 2)
        self.assertEqual([r["publication_disposition"] for r in result["phase_receipts"]],
                         ["already_published", "already_published"])

    def test_request_ref_drift_after_first_push_denies_seed_export(self):
        original = self.network.transport.push

        def drift(candidate, base):
            original(candidate, base)
            self.jobs.change_ref = True

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                self.network.transport, "push", side_effect=drift):
            with self.assertRaises(ContractError):
                self.publish()
        self.assertEqual(len(self.network.transport.pushes), 1)
        self.assertTrue(self.jobs.claim_exists)
        self.assertFalse(self.seed_dir.exists())
        self.assertFalse(self.handoff_path.exists())

    def test_existing_request_scope_denies_seed_publication(self):
        f = self.network.f
        path = REPORT_ROOT + self.jobs.request["request_id"] + "/unexpected.txt"
        advanced = f.commit(f.base, {path: b"old"})
        f.git("push", "origin", advanced + ":" + network_fixtures.TARGET)
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with self.assertRaises(ContractError):
                self.publish()
        self.assertEqual(self.network.transport.pushes, [])
        self.assertFalse(self.seed_dir.exists())

    def test_existing_output_path_is_never_overwritten(self):
        self.seed_dir.mkdir()
        (self.seed_dir / "existing.txt").write_bytes(b"retain")
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            with self.assertRaises(ContractError):
                self.publish()
        self.assertEqual((self.seed_dir / "existing.txt").read_bytes(), b"retain")
        self.assertEqual(self.network.transport.pushes, [])

    def test_final_readback_failure_does_not_export_seed_or_handoff(self):
        original = self.network.transport.fetch_tip
        final_reads = 0

        def fail_final_readback():
            nonlocal final_reads
            if len(self.network.transport.pushes) == 2:
                final_reads += 1
                if final_reads > 1:
                    raise ContractError("Synthetic final readback failure")
            return original()

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                self.network.transport, "fetch_tip", side_effect=fail_final_readback):
            with self.assertRaises(ContractError):
                self.publish()
        self.assertEqual(len(self.network.transport.pushes), 2)
        self.assertFalse(self.seed_dir.exists())
        self.assertFalse(self.handoff_path.exists())
        self.assertTrue(self.jobs.claim_exists)

    def test_report_uses_canonical_paths_not_temporary_runner_paths(self):
        with patch.dict(os.environ, LOCAL_CONFIG_ENV):
            self.publish()
        directory = self.seed_dir / "chatgpt-exec" / self.jobs.request["request_id"]
        report = (directory / "workflow_report.md").read_text(encoding="utf-8")
        prefix = REPORT_ROOT + self.jobs.request["request_id"] + "/"
        self.assertIn("- progress_history_path: " + prefix + "progress_history.jsonl", report)
        self.assertIn("- latest_progress_marker_path: " + prefix + "latest_progress_marker.json", report)

if __name__ == "__main__":
    unittest.main(verbosity=2)