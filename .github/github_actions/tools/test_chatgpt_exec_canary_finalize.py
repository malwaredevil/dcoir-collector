#!/usr/bin/env python3
"""Finalize against real local Git history and verified producer ZIP fixtures."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_initial_publication as initial
import test_chatgpt_exec_canary_publication_approval as approvals
import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_exec_canary_archive as archives
import test_chatgpt_report_network as network
from build_chatgpt_exec_canary_publication import build_publication_bundle
from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
from validate_chatgpt_exec_canary_archive import read_verified_archive
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_github_claim import ContractError, canonical
from validate_chatgpt_report_transition import read_blob, scope_snapshot

SEED, HANDOFF, RESULT, BUNDLE = artifacts.NAMES
TOKEN = "synthetic-source-read-token"


class FinalizeTests(unittest.TestCase):
    def setUp(self):
        self.i = initial.InitialPublicationTests()
        self.i.setUp()
        self.addCleanup(self.i.doCleanups)
        self.f = self.i.f
        self.m = self.f.m
        for key in ("actor", "triggering_actor"):
            self.m.run[key]["type"] = "User"
        self.receipt = self.i.receipt
        self.receipt_digest = hashlib.sha256(canonical(self.receipt)).hexdigest()
        self.archives = {name: archives.make_zip(files.items())
                         for name, files in self.f.contents.items()}
        for row in self.m.artifacts:
            self.bind_archive(row)
        binding = read_artifact_binding(self.m.policy, self.m.request,
                    self.m.context, self.m.expected, self.m.source_api, now=artifacts.NOW)
        self.bundle = build_publication_bundle(
            policy=self.m.policy, request=self.m.request, artifact_binding=binding,
            approval=self.f.approval, expected_handoff_sha256=self.f.digest,
            contents=self.f.contents, seed_receipt=self.receipt,
            report_environment_id=approvals.ENV)
        self.digest = json.loads(self.bundle["publication_manifest.json"])["publication_sha256"]
        self.archives[BUNDLE] = archives.make_zip(self.bundle.items())
        final = artifacts.MockArtifacts("finalize")
        self.m.jobs, self.m.context = final.jobs, final.context
        self.m.expected[BUNDLE] = final.expected[BUNDLE]
        self.m.artifacts.append(final.artifacts[-1])
        self.bind_archive(self.m.artifacts[-1])
        self.a = approvals.ApprovalTests()
        self.a.setUp()
        self.a.m = self.m
        self.m.reviews = [copy.deepcopy(self.a.claim_review), copy.deepcopy(self.a.report_review)]
        self.m.reviews[1]["comment"] = ("approve-chatgpt-report sha256:" + self.digest
                                         + " protection sha256:" + self.m.protection_digest)
        # The real local snapshot builder is retained. Only network acquisition
        # and remote transport are replaced with a disposable bare Git remote.
        env = patch.dict(os.environ, LOCAL_CONFIG_ENV)
        env.start()
        self.addCleanup(env.stop)
        t = CanaryReportGit(self.m.policy["data_repository_id"], "synthetic-data-token",
                            root=self.i.g.root)
        self.transport = t.__enter__()
        self.addCleanup(t.__exit__, None, None, None)
        self.local = network.LocalTransport(t.repo, self.i.g.remote)
        t.tip, t.fetch_tip, t.push = self.local.tip, self.local.fetch_tip, self.local.push
        self.downloads = []
        self.after_download = None

    def bind_archive(self, row):
        raw = self.archives[row["name"]]
        digest = hashlib.sha256(raw).hexdigest()
        row.update(size_in_bytes=len(raw), digest="sha256:"+digest)
        self.m.expected[row["name"]]["digest"] = digest

    def data(self, method, path, body=None):
        self.assertEqual((method, body), ("GET", None))
        return self.m.data_api(method, path, body)

    def download(self, metadata, request_id, token):
        self.assertEqual(token, TOKEN)
        name = metadata["name"]
        self.assertEqual(metadata["id"], self.m.expected[name]["id"])
        self.downloads.append(name)
        value = read_verified_archive(metadata, request_id, self.archives[name])
        if self.after_download:
            self.after_download(name)
        return value

    def finalize(self, **overrides):
        try:
            import finalize_chatgpt_exec_canary_publication as mod
        except ModuleNotFoundError as exc:
            if exc.name != "finalize_chatgpt_exec_canary_publication":
                raise
            self.fail("Final publication coordinator is not implemented")
        args = dict(policy=self.m.policy, request=self.m.request, context=self.m.context,
                    report_environment_id=approvals.ENV, expected_uploads=self.m.expected,
                    seed_receipt=self.receipt, expected_seed_receipt_sha256=self.receipt_digest,
                    expected_handoff_sha256=self.f.digest, publication_sha256=self.digest,
                    source_api=self.a.source, source_token=TOKEN, data_api=self.data,
                    transport=self.transport, now=artifacts.NOW)
        with patch.object(mod, "download_verified_archive", side_effect=self.download):
            return mod.finalize_publication(**(args | overrides))

    def test_exact_approved_bundle_publishes_two_append_only_phases(self):
        result = self.finalize()
        self.assertEqual(self.downloads, [SEED, HANDOFF, RESULT, BUNDLE])
        self.assertEqual(result["publication_sha256"], self.digest)
        self.assertEqual(result["publication_status"], "verified")
        self.assertEqual(result["execution_result"]["result"], "success")
        self.assertEqual([x["phase"] for x in result["phase_receipts"]],
                         ["harness-finished", "final-readback-commit"])
        self.assertEqual(len(self.local.pushes), 2)
        self.assertEqual(result["remote_head_sha"], self.local.tip())
        self.assertEqual(self.m.claim_posts, 1)
        snap = scope_snapshot(self.transport.repo, self.local.tip(), self.m.request["request_id"])
        for path, raw in self.bundle.items():
            if path.startswith("phase-4/"):
                repo_path = self.i.repo_files({path.removeprefix("phase-4/"): raw})
                for name, expected in repo_path.items():
                    self.assertEqual(read_blob(self.transport.repo, snap, name.encode()), expected)

    def test_missing_approval_or_bad_protected_receipt_denies_all_publication(self):
        with self.assertRaises(ContractError):
            self.finalize(expected_seed_receipt_sha256="0"*64)
        self.m.reviews.pop()
        with self.assertRaises(ContractError):
            self.finalize()
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.local.pushes, [])
        self.assertEqual(self.local.tip(), self.i.latest)

    def test_self_rehashed_archive_cannot_replace_approved_snapshot(self):
        forged = dict(self.bundle)
        forged["phase-4/"+self.f.report] += b"tampered\n"
        manifest = json.loads(forged["publication_manifest.json"])
        del manifest["publication_sha256"]
        for row in manifest["files"]:
            if row["path"] == "phase-4/"+self.f.report:
                data = forged[row["path"]]
                row.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        manifest["publication_sha256"] = hashlib.sha256(canonical(manifest)).hexdigest()
        forged["publication_manifest.json"] = canonical(manifest)+b"\n"
        self.archives[BUNDLE] = archives.make_zip(forged.items())
        self.bind_archive(self.m.artifacts[-1])
        with self.assertRaises(ContractError):
            self.finalize()
        self.assertEqual(self.local.pushes, [])
        self.assertEqual(self.local.tip(), self.i.latest)

    def test_late_approval_change_after_first_push_stops_without_reclaim_or_retry(self):
        self.local.before_push = lambda: self.m.reviews[1].update(state="rejected")
        with self.assertRaises(ContractError):
            self.finalize()
        self.assertEqual(len(self.local.pushes), 1)
        self.assertEqual(self.m.claim_posts, 1)
        self.m.reviews[1]["state"] = "approved"
        # A partial report is an operator reconciliation case, not a second run.
        with self.assertRaises(ContractError):
            self.finalize()
        self.assertEqual(len(self.local.pushes), 1)

    def test_candidate_builder_cannot_substitute_otherwise_qualified_report_text(self):
        original = self.transport.create_commit_from_files
        def tamper(base, request_id, files):
            files = dict(files)
            path = next(p for p in files if p.endswith("workflow_report.md"))
            files[path] += b"\nUnexpected extra report text.\n"
            return original(base, request_id, files)
        with patch.object(self.transport, "create_commit_from_files", side_effect=tamper):
            with self.assertRaises(ContractError):
                self.finalize()
        self.assertEqual(self.local.pushes, [])
        self.assertEqual(self.local.tip(), self.i.latest)

    def test_unrelated_branch_advance_during_first_push_preserves_approved_bytes(self):
        def advance():
            commit = self.i.g.commit(self.i.latest, {"other/concurrent.txt": b"unrelated\n"})
            self.i.set_tip(commit)
        self.local.before_push = advance
        result = self.finalize()
        self.assertEqual(result["publication_status"], "verified")
        self.assertEqual(len(result["phase_receipts"]), 2)
        self.assertEqual(result["remote_head_sha"], self.local.tip())
        self.assertEqual(network.git(self.i.g.remote, "show",
                         self.local.tip()+":other/concurrent.txt"), "unrelated")

    def test_reportable_sentinel_failure_is_published_without_reexecution(self):
        result = json.loads(self.f.contents[RESULT]["execution_result.json"])
        result.update(result="failure", exit_code=1)
        self.f.contents[RESULT]["execution_result.json"] = canonical(result)+b"\n"
        self.archives[RESULT] = archives.make_zip(self.f.contents[RESULT].items())
        self.bind_archive(self.m.artifacts[2])
        binding = read_artifact_binding(self.m.policy, self.m.request,
                    self.m.context, self.m.expected, self.a.source, now=artifacts.NOW)
        self.bundle = build_publication_bundle(
            policy=self.m.policy, request=self.m.request, artifact_binding=binding,
            approval=self.f.approval, expected_handoff_sha256=self.f.digest,
            contents=self.f.contents, seed_receipt=self.receipt,
            report_environment_id=approvals.ENV)
        self.digest = json.loads(self.bundle["publication_manifest.json"])["publication_sha256"]
        self.archives[BUNDLE] = archives.make_zip(self.bundle.items())
        self.bind_archive(self.m.artifacts[-1])
        self.m.reviews[1]["comment"] = ("approve-chatgpt-report sha256:"+self.digest
                                         + " protection sha256:" + self.m.protection_digest)
        value = self.finalize()
        self.assertEqual(value["publication_status"], "verified")
        self.assertEqual(value["execution_result"]["result"], "failure")
        self.assertEqual([r["phase_result"] for r in value["phase_receipts"]], ["failure","failure"])
        self.assertEqual(len(self.local.pushes), 2)
        self.assertEqual(self.m.claim_posts, 1)

    def test_cli_wires_scoped_read_roles_and_real_finalization(self):
        import contextlib
        import io
        import finalize_chatgpt_exec_canary_publication as mod
        args = []
        for name, value in (("policy",self.m.policy),("request",self.m.request),
                            ("context",self.m.context),("uploads",self.m.expected),
                            ("seed-receipt",self.receipt)):
            path = self.i.g.root/(name+".json")
            path.write_bytes(canonical(value)+b"\n")
            args += ["--"+name+"-file",str(path)]
        args += ["--report-environment-id",str(approvals.ENV),
                 "--expected-seed-receipt-sha256",self.receipt_digest,
                 "--expected-handoff-sha256",self.f.digest,"--publication-sha256",self.digest]
        original = mod.finalize_publication
        def at_fixture_time(**kwargs):
            return original(**kwargs,now=artifacts.NOW)
        roles = []
        def rest(role, token):
            roles.append((role,token))
            return {"source":self.a.source,"data_read":self.data}[role]
        output = io.StringIO()
        with patch.dict(os.environ,{"GITHUB_TOKEN":TOKEN,"CANARY_DATA_TOKEN":"synthetic-data-token"}), \
                patch.object(mod,"CanaryRest",side_effect=rest), \
                patch.object(mod,"CanaryReportGit",return_value=contextlib.nullcontext(self.transport)), \
                patch.object(mod,"finalize_publication",side_effect=at_fixture_time), \
                patch.object(mod,"download_verified_archive",side_effect=self.download), \
                contextlib.redirect_stdout(output):
            self.assertEqual(mod.main(args),0)
        value = json.loads(output.getvalue())
        self.assertEqual(roles,[("source",TOKEN),("data_read","synthetic-data-token")])
        self.assertEqual(value["publication_sha256"],self.digest)
        self.assertNotIn(TOKEN,output.getvalue())
        self.assertNotIn("synthetic-data-token",output.getvalue())
        self.assertEqual(len(self.local.pushes),2)

    def test_metadata_drift_after_acquisition_denies_publication(self):
        def drift(name):
            if name == BUNDLE:
                self.m.artifacts[0]["size_in_bytes"] += 1
        self.after_download = drift
        with self.assertRaises(ContractError):
            self.finalize()
        self.assertEqual(self.local.pushes, [])
        self.assertEqual(self.local.tip(), self.i.latest)


if __name__ == "__main__":
    unittest.main(verbosity=2)
