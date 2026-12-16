"""Offline bridge tests using actual legacy progress writer and immutable local Git objects."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from dataclasses import replace
from unittest.mock import patch

from production_finalizer_cases import fixture_environment, run_real_finalizer
from validate_chatgpt_exec_github_claim import ContractError
from validate_chatgpt_report_readback import ReportObservation, ReportRoute
from validate_chatgpt_report_transition import FINAL, HISTORY, MARKER, PHASES, REPORT

ROOT = Path(__file__).resolve().parents[3]
WRITER = ROOT / ".github/scripts/write_chatgpt_progress_report.py"
ARTIFACT = b"bounded offline fixture output"
NAME = "fixture-artifact"


class ProductionCompatibilityCases:
    def wire_commit(self, parent, changes):
        self.git("read-tree", parent)
        for path, data in changes.items():
            if data is None:
                self.git("update-index", "--force-remove", "--", path)
            else:
                blob = self.git("hash-object", "-w", "--stdin", data=data)
                self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        return self.git("commit-tree", self.git("write-tree"), "-p", parent, "-m", "fixture report")

    def wire_fixture(self, code=0, artifact=ARTIFACT, count=4, legacy_code=None, *, real_finalizer=False):
        f = self.publication_fixture()
        args = self.report_args(f)
        dispatch, policy = args["dispatch"], args["policy"]
        request = dispatch["request_id"]
        binding = dict(request_id=request, github_run_id=str(dispatch["run_id"]),
                       github_run_attempt=str(dispatch["run_attempt"]),
                       github_sha=dispatch["source_sha"], github_ref=dispatch["source_ref"])
        path = f".github/chatgpt_staging/status_reports/chatgpt-exec/{request}"
        request_path = f".github/chatgpt_staging/exec_requests/{request}.json"
        working = Path(tempfile.mkdtemp(prefix="wire-", dir=self.root))
        directory = working / path
        route = ReportRoute(policy["data_repository_id"], policy["data_repository"], policy["report_ref"])
        name = NAME if artifact is not None else ""
        artifact_digest = hashlib.sha256(artifact).hexdigest() if artifact is not None else None
        env = fixture_environment(working) if real_finalizer else os.environ.copy()
        env.update({k.upper(): v for k, v in binding.items() if k != "request_id"})
        env["GITHUB_REPOSITORY"] = policy["source_repository"]
        commits = []
        snapshots = []
        parent = self.source
        lc = code if legacy_code is None else legacy_code
        result = "success" if lc == 0 else "failure"
        for i, phase in enumerate(PHASES[:count]):
            receipt = self.publication_attempt(f, phase, None if i < 2 else code,
                                               None if i < 2 else artifact_digest)
            params = [sys.executable, str(WRITER), "--workflow", "chatgpt-exec",
                      "--request-id", request, "--request-path",
                      request_path,
                      "--phase", phase, "--result", "running" if i < 2 else result]
            if i >= 2:
                params += ["--exit-code", str(lc), "--artifact-name", name]
            if i == 3 and real_finalizer:
                run_real_finalizer(self, working, request, request_path, env, lc, name)
            else:
                subprocess.run(params, cwd=working, env=env, capture_output=True, check=True)
            if i == 3 and not real_finalizer:
                # Model only the PowerShell finalizer's data shape, never invoke cleanup.
                stamp = json.loads((directory / MARKER).read_bytes())["updated_utc"]
                marker = {"schema": "dcoir.chatgpt_staging.exec_final_readback_marker.v2",
                          **binding, "result": result, "exit_code": str(lc), "artifact_name": name,
                          "artifact_readback_committed": False,
                          "artifact_readback_policy": "not_committed_for_chatgpt_exec; .gitignore intentionally excludes artifact_readback to avoid long-path checkout problems",
                          "tracked_summary_policy": "requests/tools should write concise sanitized summaries beside workflow_report.md when ChatGPT connector-readable results are needed",
                          "created_utc": stamp}
                (directory / FINAL).write_text(json.dumps(marker), encoding="utf-8-sig")
                with (directory / REPORT).open("a", encoding="utf-8") as report:
                    report.write("\n## GitHub Actions run\n\n")
                    for key in ("github_run_id", "github_run_attempt", "github_sha", "github_ref"):
                        report.write(f"- {key}: {binding[key]}\n")
                    report.write(f"- workflow_run_url: https://github.com/{policy['source_repository']}/actions/runs/{binding['github_run_id']}\n")
            if i == 1:
                parent = self.wire_commit(parent, {"unrelated.txt": b"unrelated"})
            changes = {f"{path}/{p.name}": p.read_bytes() for p in directory.iterdir()}
            parent = self.wire_commit(parent, changes)
            commits.append(parent)
            snapshots.append(changes)
        tip = self.wire_commit(parent, {"unrelated.txt": b"later"})
        self.git("read-tree", "HEAD")
        return {"args": args, "receipt": receipt, "commits": tuple(commits), "snapshots": snapshots,
                "observation": ReportObservation(route, tip, tip), "path": path, "name": name,
                "artifact": artifact, "fixture": f}

    def wire_verify(self, f, **changes):
        from chatgpt_exec_production_compatibility import verify_wire_compatibility
        kwargs = dict(expected_phase_receipt=f["receipt"], legacy_commits=f["commits"],
                      legacy_observation=f["observation"], artifact_name=f["name"],
                      artifact_bytes=f["artifact"], **f["args"])
        kwargs.update(changes)
        return verify_wire_compatibility(self.repo, self.repo, self.repo, **kwargs)

    def test_production_wire_success_and_exact_readback(self):
        f = self.wire_fixture()
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        index = self.git("write-tree")
        r = self.wire_verify(f)
        self.assertEqual(r["execution_result"], "success")
        self.assertIs(r["workflow_success_offline"], True)
        self.assertIs(r["require_push_satisfied_offline"], True)
        self.assertEqual(r["legacy_publication_sha"], f["commits"][-1])
        self.assertEqual(r["legacy_observed_tip_sha"], f["observation"].tip_after)
        self.assertEqual(r["artifact_sha256"], hashlib.sha256(ARTIFACT).hexdigest())
        for key in ("execution_authorized", "live_publication_verified", "request_cleanup_authorized"):
            self.assertIs(r[key], False)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"), refs)
        self.assertEqual(self.git("write-tree"), index)

    def test_production_wire_verified_failure_no_artifact_no_cleanup(self):
        r = self.wire_verify(self.wire_fixture(code=-7, artifact=None))
        self.assertEqual(r["execution_result"], "failure")
        self.assertEqual(r["exit_code"], -7)
        self.assertIsNone(r["artifact_sha256"])
        self.assertIs(r["require_push_satisfied_offline"], True)
        self.assertIs(r["workflow_success_offline"], False)
        self.assertIs(r["request_cleanup_authorized"], False)

    def test_production_wire_early_terminal_never_satisfies_require_push(self):
        f = self.wire_fixture(count=3)
        with self.assertRaises(ContractError):
            self.wire_verify(f)
        self.assertEqual(len(f["commits"]), 3)

    def test_production_wire_rejects_mismatched_independent_inputs(self):
        f = self.wire_fixture()
        observation = f["observation"]
        for changes in ({"artifact_bytes": b"wrong"}, {"artifact_name": "other"},
                        {"artifact_name": "../other"}, {"artifact_bytes": None},
                        {"legacy_observation": replace(observation, tip_before=f["commits"][-1])},
                        {"legacy_observation": replace(observation, route=replace(observation.route, repository_id=999))},
                        {"legacy_commits": (*f["commits"][:3], f["commits"][2])},
                        {"expected_phase_receipt": {**f["receipt"], "bundle_sha256": "0"*64}}):
            with self.subTest(keys=list(changes)), self.assertRaises(ContractError):
                self.wire_verify(f, **changes)

    def test_production_wire_rejects_missing_marker_and_early_or_wrong_outcome(self):
        f = self.wire_fixture()
        final = dict(f["snapshots"][-1])
        marker = json.loads(final[f["path"] + "/" + FINAL])
        mutations = ({"artifact_readback_committed": 0}, {"created_utc": "2000-01-01T00:00:00Z"},
                     {"github_run_attempt": "2"})
        variants = [json.dumps({**marker, **change}).encode() for change in mutations]
        for bad in (None, b'{"bad":"marker"}', *variants):
            final[f["path"] + "/" + FINAL] = bad
            commit = self.wire_commit(f["commits"][-2], final)
            with self.assertRaises(ContractError):
                self.wire_verify(f, legacy_commits=(*f["commits"][:3], commit),
                                 legacy_observation=replace(f["observation"], tip_before=commit, tip_after=commit))
        # Even an internally consistent legacy failure cannot replace a synthetic success.
        self.assertRaises(ContractError, self.wire_verify, self.wire_fixture(legacy_code=9))

    def test_production_wire_rejects_ref_scope_replacement_and_uncertain_publication(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        f = self.wire_fixture()
        commit = self.wire_commit(f["commits"][-1], {f["path"] + "/summary.md": b"substitution"})
        with self.assertRaises(ContractError):
            self.wire_verify(f, legacy_observation=replace(f["observation"], tip_before=commit, tip_after=commit))
        with patch.object(SimulatedReportStore, "read", side_effect=ContractError("uncertain")):
            with self.assertRaises(ContractError):
                self.wire_verify(f)

    def test_production_wire_rejects_noncanonical_polling_line_separator(self):
        f = self.wire_fixture()
        final = dict(f["snapshots"][-1])
        report = f["path"] + "/" + REPORT
        normalized = final[report].replace(b"\r\n", b"\n")
        changed = normalized.replace(b"\n- result: ", "\u2028- result: ".encode(), 1)
        self.assertNotEqual(normalized, changed)
        final[report] = changed
        commit = self.wire_commit(f["commits"][-2], final)
        with self.assertRaises(ContractError):
            self.wire_verify(f, legacy_commits=(*f["commits"][:3], commit),
                             legacy_observation=replace(f["observation"], tip_before=commit, tip_after=commit))

    def test_production_wire_rejects_early_wrong_polling_pointer_even_if_restored(self):
        f = self.wire_fixture()
        parent = self.source
        commits = []
        report = f["path"] + "/" + REPORT
        for i, original in enumerate(f["snapshots"]):
            changes = dict(original)
            if i == 0:
                value = changes[report]
                changes[report] = value.replace(b"progress_history.jsonl", b"other.jsonl")
                self.assertNotEqual(changes[report], value)
            parent = self.wire_commit(parent, changes)
            commits.append(parent)
        with self.assertRaises(ContractError):
            self.wire_verify(f, legacy_commits=tuple(commits),
                             legacy_observation=replace(f["observation"], tip_before=parent, tip_after=parent))

    def test_production_wire_artifact_bound_and_type(self):
        from chatgpt_exec_production_compatibility import MAX_FIXTURE_ARTIFACT, verify_artifact
        raw = b"x" * MAX_FIXTURE_ARTIFACT
        verify_artifact(NAME, raw, hashlib.sha256(raw).hexdigest())
        raw += b"x"
        with self.assertRaises(ContractError):
            verify_artifact(NAME, raw, hashlib.sha256(raw).hexdigest())
        with self.assertRaises(ContractError):
            verify_artifact(NAME, bytearray(ARTIFACT), hashlib.sha256(ARTIFACT).hexdigest())

    def test_production_wire_rejects_interphase_scope_aba(self):
        f = self.wire_fixture()
        summary = f["path"] + "/summary.md"
        changed = self.wire_commit(f["commits"][0], {summary: b"unauthorized replacement"})
        parent = self.wire_commit(changed, {summary: None})
        commits = [f["commits"][0]]
        for changes in f["snapshots"][1:]:
            parent = self.wire_commit(parent, changes)
            commits.append(parent)
        with self.assertRaises(ContractError):
            self.wire_verify(f, legacy_commits=tuple(commits),
                             legacy_observation=replace(f["observation"], tip_before=parent, tip_after=parent))
