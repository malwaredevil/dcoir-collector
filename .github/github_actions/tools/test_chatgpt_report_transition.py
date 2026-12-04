#!/usr/bin/env python3
"""Real Git and bare-remote tests for #642's report transition contract."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = ROOT / ".github/scripts/validation/validate_chatgpt_report_transition.py"
WRITER = ROOT / ".github/scripts/write_chatgpt_progress_report.py"
TARGET = "refs/heads/chatgpt-reports"
REQUEST = "issue642-transition"
REPORT = f".github/chatgpt_staging/status_reports/chatgpt-exec/{REQUEST}"
REQUEST_PATH = f".github/chatgpt_staging/exec_requests/{REQUEST}.json"
BINDING = {
    "request_id": REQUEST,
    "github_run_id": "123456",
    "github_run_attempt": "1",
    "github_sha": "a" * 40,
    "github_ref": "refs/heads/approved-request",
}
PHASES = ("request-resolved", "running-harness", "harness-finished", "final-readback-commit")


class TransitionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="report-transition-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "work"
        self.repo.mkdir()
        self.remote = self.root / "remote.git"
        self.git("init", "--quiet", "--object-format=sha1")
        self.git("config", "user.name", "Contract Test")
        self.git("config", "user.email", "contract@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("read-tree", "--empty")
        self.base = self.git("commit-tree", self.git("write-tree"), "-m", "base")
        self.git("init", "--quiet", "--bare", "--object-format=sha1", str(self.remote))
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "origin", f"{self.base}:{TARGET}")

    def git(self, *args, data=None):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            input=data, capture_output=True, check=True,
        ).stdout.decode("ascii").strip()

    def commit(self, parent, changes):
        self.git("read-tree", parent)
        for path, data in changes.items():
            if data is None:
                self.git("update-index", "--force-remove", "--", path)
            else:
                blob = self.git("hash-object", "-w", "--stdin", data=data)
                self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        return self.git("commit-tree", self.git("write-tree"), "-p", parent, "-m", "report")

    def snapshot(self, count, binding=None, result="success"):
        """Use the actual progressive report writer, not a substitute schema."""
        binding = dict(BINDING if binding is None else binding)
        output = self.root / f"snapshot-{count}-{len(list(self.root.glob('snapshot-*')))}"
        output.mkdir()
        env = os.environ.copy()
        for key in ("github_run_id", "github_run_attempt", "github_sha", "github_ref"):
            env[key.upper()] = binding[key]
        env["GITHUB_REPOSITORY"] = "example/report-contract"
        for index, phase in enumerate(PHASES[:count]):
            status = "running" if index < 2 else result
            args = [sys.executable, str(WRITER), "--workflow", "chatgpt-exec",
                    "--request-id", REQUEST, "--request-path", REQUEST_PATH,
                    "--report-root", str(output), "--phase", phase, "--result", status]
            if index >= 2:
                args += ["--exit-code", "0" if result == "success" else "7",
                         "--artifact-name", "test-artifact"]
            subprocess.run(args, cwd=self.repo, env=env, capture_output=True, check=True)
        directory = output / "chatgpt-exec" / REQUEST
        if count == 4:
            marker = {"schema": "dcoir.chatgpt_staging.exec_final_readback_marker.v2",
                      **binding, "result": result,
                      "exit_code": "0" if result == "success" else "7",
                      "artifact_name": "test-artifact"}
            (directory / "final_readback_marker.json").write_text(json.dumps(marker), encoding="utf-8")
            # Preserve the final PowerShell producer's repeated run metadata.
            with (directory / "workflow_report.md").open("a", encoding="utf-8") as report:
                report.write("\n## GitHub Actions run\n\n")
                for key in ("github_run_id", "github_run_attempt", "github_sha", "github_ref"):
                    report.write(f"- {key}: {binding[key]}\n")
                report.write(f"- workflow_run_url: https://github.com/example/report-contract/actions/runs/{binding['github_run_id']}\n")
        return {f"{REPORT}/{p.name}": p.read_bytes() for p in directory.iterdir()}

    def append_phase(self, previous, count, *, result="success"):
        """Preserve exact prior history bytes while producing the next phase."""
        next_snapshot = self.snapshot(count, result=result)
        history = REPORT + "/progress_history.jsonl"
        rows = next_snapshot[history].splitlines(keepends=True)
        next_snapshot[history] = previous[history] + rows[-1]
        return next_snapshot

    def run_contract(self, observed, proposal, base=None, candidate=None, *, mode="qualify", binding=None):
        b = BINDING if binding is None else binding
        return subprocess.run(
            [sys.executable, str(VALIDATOR), mode,
             "--repo-root", str(self.repo), "--observed", observed,
             "--proposal", proposal, "--base", base or observed,
             "--candidate", candidate or proposal, "--target-ref", TARGET,
             "--request-id", b["request_id"], "--run-id", b["github_run_id"],
             "--run-attempt", b["github_run_attempt"], "--event-sha", b["github_sha"],
             "--event-ref", b["github_ref"]],
            capture_output=True, text=True,
        )

    def assert_pass(self, result):
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["result"], "pass")
        return receipt

    def assert_rejected(self, result):
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertNotIn('"result": "pass"', result.stdout)

    def test_exact_first_phase_with_binding(self):
        proposal = self.commit(self.base, self.snapshot(1))
        receipt = self.assert_pass(self.run_contract(self.base, proposal))
        self.assertEqual(receipt["phase"], "request-resolved")
        self.assertEqual(receipt["candidate_sha"], proposal)
        self.assertEqual(receipt["binding"], BINDING)

    def test_all_four_phases_including_final_marker(self):
        previous = self.base
        snapshot = self.snapshot(1, result="failure")
        for count in range(1, 5):
            if count > 1:
                snapshot = self.append_phase(snapshot, count, result="failure")
            candidate = self.commit(previous, snapshot)
            receipt = self.assert_pass(self.run_contract(previous, candidate))
            self.assertEqual(receipt["phase"], PHASES[count - 1])
            previous = candidate
        self.assertEqual(receipt["phase_result"], "failure")

    def test_rejects_replaced_history_and_skipped_phase(self):
        initial = self.snapshot(1)
        first = self.commit(self.base, initial)
        second = self.append_phase(initial, 2)
        history = REPORT + "/progress_history.jsonl"
        changed = dict(second)
        changed[history] = changed[history].replace(b'"message": ""', b'"message": "rewritten"', 1)
        self.assertNotEqual(second[history], changed[history])
        self.assert_rejected(self.run_contract(first, self.commit(first, changed)))
        skipped = self.append_phase(initial, 3)
        self.assert_rejected(self.run_contract(first, self.commit(first, skipped)))

    def test_rejects_binding_or_marker_mismatch(self):
        good = self.snapshot(1)
        first = self.commit(self.base, good)
        self.assert_rejected(self.run_contract(self.base, first, binding={**BINDING, "github_run_attempt": "2"}))
        path = REPORT + "/latest_progress_marker.json"
        bad = dict(good)
        marker = json.loads(bad[path])
        marker["github_sha"] = "b" * 40
        bad[path] = json.dumps(marker).encode()
        self.assert_rejected(self.run_contract(self.base, self.commit(self.base, bad)))

    def test_rebase_preserves_unrelated_concurrent_publication(self):
        snapshot = self.snapshot(1)
        proposal = self.commit(self.base, snapshot)
        advanced = self.commit(self.base, {"other-report.md": b"concurrent report"})
        self.git("push", "origin", f"{advanced}:{TARGET}")
        stale = subprocess.run(
            ["git", "-C", str(self.repo), "push", "origin", f"{proposal}:{TARGET}"],
            capture_output=True,
        )
        self.assertNotEqual(stale.returncode, 0)
        candidate = self.commit(advanced, snapshot)
        self.assert_pass(self.run_contract(self.base, proposal, advanced, candidate))
        self.git("push", "origin", f"{candidate}:{TARGET}")
        receipt = self.assert_pass(self.run_contract(self.base, proposal, advanced, candidate, mode="readback"))
        self.assertEqual(receipt["remote_head_sha"], candidate)
        self.assertEqual(receipt["publication_status"], "verified")
        self.assertEqual(self.git("show", candidate + ":other-report.md"), "concurrent report")

    def test_rejects_same_request_advance_even_if_reverted(self):
        snapshot = self.snapshot(1)
        proposal = self.commit(self.base, snapshot)
        touched = self.commit(self.base, {REPORT + "/summary.md": b"unobserved"})
        reverted = self.commit(touched, {REPORT + "/summary.md": None})
        candidate = self.commit(reverted, snapshot)
        self.assert_rejected(self.run_contract(self.base, proposal, reverted, candidate))

    def test_rejects_polling_field_outside_authoritative_section(self):
        snapshot = self.snapshot(1)
        path = REPORT + "/workflow_report.md"
        original = snapshot[path]
        for injected in (b"- result: success\n" + original,
                         original + b"\n- phase: final-readback-commit\n"):
            snapshot[path] = injected
            self.assert_rejected(self.run_contract(self.base, self.commit(self.base, snapshot)))

    def test_remote_readback_fetches_unknown_commit_without_updating_refs(self):
        proposal = self.commit(self.base, self.snapshot(1))
        self.git("push", "origin", f"{proposal}:{TARGET}")
        other = self.root / "other-writer"
        def git_other(*args):
            return subprocess.run(
                ["git", "-C", str(other), *args],
                capture_output=True, check=True,
            ).stdout.decode("ascii").strip()
        subprocess.run(["git", "clone", "--quiet", "-b", "chatgpt-reports",
                        str(self.remote), str(other)], capture_output=True, check=True)
        git_other("config", "user.name", "Other Writer")
        git_other("config", "user.email", "other@example.invalid")
        rel = ".github/chatgpt_staging/status_reports/chatgpt-exec/another-request/summary.md"
        path = other / rel
        path.parent.mkdir(parents=True)
        path.write_text("unrelated report", encoding="utf-8")
        git_other("add", "--", rel)
        git_other("commit", "-m", "Unrelated publication")
        advanced = git_other("rev-parse", "HEAD")
        git_other("push", "origin", f"HEAD:{TARGET}")
        self.assertNotEqual(subprocess.run(
            ["git", "-C", str(self.repo), "cat-file", "-e", advanced],
            capture_output=True,
        ).returncode, 0)
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        receipt = self.assert_pass(self.run_contract(self.base, proposal, mode="readback"))
        self.assertEqual(receipt["remote_head_sha"], advanced)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"), refs)
        self.assertFalse((self.repo / ".git/FETCH_HEAD").exists())

    def test_rejects_rebase_with_altered_summary(self):
        snapshot = self.snapshot(1)
        snapshot[REPORT + "/summary.md"] = b"approved"
        proposal = self.commit(self.base, snapshot)
        advanced = self.commit(self.base, {"other-report.md": b"other"})
        snapshot[REPORT + "/summary.md"] = b"tampered"
        candidate = self.commit(advanced, snapshot)
        self.assert_rejected(self.run_contract(self.base, proposal, advanced, candidate))

    def test_readback_requires_actual_remote_candidate_and_unchanged_scope(self):
        snapshot = self.snapshot(1)
        candidate = self.commit(self.base, snapshot)
        self.assert_rejected(self.run_contract(self.base, candidate, mode="readback"))
        self.git("push", "origin", f"{candidate}:{TARGET}")
        later = self.commit(candidate, {"other-report.md": b"unrelated"})
        self.git("push", "origin", f"{later}:{TARGET}")
        receipt = self.assert_pass(self.run_contract(self.base, candidate, mode="readback"))
        self.assertEqual(receipt["remote_head_sha"], later)
        changed = self.commit(later, {REPORT + "/summary.md": b"new same-request state"})
        self.git("push", "origin", f"{changed}:{TARGET}")
        self.assert_rejected(self.run_contract(self.base, candidate, mode="readback"))


if __name__ == "__main__":
    unittest.main()
