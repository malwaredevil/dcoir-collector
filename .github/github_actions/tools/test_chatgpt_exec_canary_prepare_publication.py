#!/usr/bin/env python3
"""Read-only publication preparation using exact producer outputs and real ZIPs."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_publication as publication
import test_chatgpt_exec_canary_policy as policies
import test_chatgpt_exec_canary_archive as archives
import test_chatgpt_exec_canary_artifacts as artifacts
from validate_chatgpt_exec_canary_archive import read_verified_archive
from validate_chatgpt_exec_github_claim import ContractError, canonical

SEED, HANDOFF, RESULT, BUNDLE = publication.contents_fixture.NAMES
TOKEN = "synthetic-source-read-token"


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = publication.PublicationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f
        self.m = self.f.m
        for key in ("actor", "triggering_actor"):
            self.m.run[key]["type"] = "User"
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "bundle"
        self.receipt = self.fixture.receipt
        self.receipt_digest = hashlib.sha256(canonical(self.receipt)).hexdigest()
        self.report_environment_id = 322
        self.env = {
            policies.MAIN_BRANCH: policies.main_branch(self.m.policy["source_sha"]),
            policies.CLAIM_ENV: policies.environment(
                self.m.policy["environment_id"], "chatgpt-claim-canary", self.m.policy["reviewer_id"]),
            policies.REPORT_ENV: policies.environment(
                self.report_environment_id, "chatgpt-report-canary", self.m.policy["reviewer_id"]),
        }
        self.workflow = {"id": self.m.policy["workflow_id"],
                         "path": self.m.policy["workflow_path"], "state": "active"}
        self.archives = {name: archives.make_zip(files.items())
                         for name, files in self.f.contents.items()}
        for row in self.m.artifacts:
            raw = self.archives[row["name"]]
            digest = hashlib.sha256(raw).hexdigest()
            row.update(size_in_bytes=len(raw), digest="sha256:"+digest)
            self.m.expected[row["name"]]["digest"] = digest
        self.downloads = []
        self.after_download = None

    def module(self):
        try:
            import prepare_chatgpt_exec_canary_publication as mod
        except ModuleNotFoundError as exc:
            if exc.name != "prepare_chatgpt_exec_canary_publication":
                raise
            self.fail("Publication orchestration is not implemented")
        return mod

    def source(self, method, path, body=None):
        self.assertEqual((method, body), ("GET", None))
        if path in self.env:
            return 200, copy.deepcopy(self.env[path])
        if path.endswith("/actions/workflows/manual-chatgpt-exec-claim-canary.yml"):
            return 200, copy.deepcopy(self.workflow)
        return self.m.source_api(method, path, body)

    def download(self, metadata, request_id, token):
        self.assertEqual(token, TOKEN)
        name = metadata["name"]
        self.assertEqual(metadata["id"], self.m.expected[name]["id"])
        self.downloads.append(name)
        result = read_verified_archive(metadata, request_id, self.archives[name])
        if self.after_download:
            self.after_download(name)
        return result

    def inputs(self, **overrides):
        return dict(policy=self.m.policy, request=self.m.request, context=self.m.context,
                    report_environment_id=self.report_environment_id,
                    expected_uploads=self.m.expected, seed_receipt=self.receipt,
                    expected_seed_receipt_sha256=self.receipt_digest,
                    expected_handoff_sha256=self.f.digest, source_api=self.source,
                    source_token=TOKEN, output_dir=self.output, now=artifacts.NOW) | overrides

    def prepare(self, **overrides):
        mod = self.module()
        with patch.object(mod, "download_verified_archive", side_effect=self.download):
            return mod.prepare_publication(**self.inputs(**overrides))

    def test_exact_verified_archive_bundle_and_approval_instruction(self):
        value = self.prepare()
        self.assertEqual(self.downloads, [SEED,HANDOFF,RESULT])
        manifest_bytes = (self.output/"publication_manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        digest = hashlib.sha256(canonical({k:v for k,v in manifest.items()
                                          if k != "publication_sha256"})).hexdigest()
        self.assertEqual(value["publication_sha256"], digest)
        self.assertEqual(value["approval_comment"], "approve-chatgpt-report sha256:"+digest
                         + " protection sha256:" + self.m.protection_digest)
        self.assertEqual(value["file_count"], 8)
        self.assertEqual(manifest["initial_publication"], self.receipt)
        self.assertEqual(manifest["report_environment_id"], self.report_environment_id)
        self.assertEqual(manifest["job_binding"]["phase"], "prepare_publication")
        files = {p.relative_to(self.output).as_posix():p.read_bytes()
                 for p in self.output.rglob("*") if p.is_file()}
        self.assertEqual(len(files), 8)
        for row in manifest["files"]:
            self.assertEqual(row["sha256"], hashlib.sha256(files[row["path"]]).hexdigest())
        self.assertEqual(manifest["artifacts"][SEED]["digest"], self.m.artifacts[0]["digest"])
        self.assertNotIn(TOKEN, manifest_bytes.decode("utf-8"))
        self.assertGreaterEqual(self.m.artifact_reads, 4)
        self.assertEqual(self.m.claim_posts, 1)

    def test_untrusted_receipt_digest_or_wrong_phase_denies_before_download(self):
        for overrides in (
            {"expected_seed_receipt_sha256":"0"*64},
            {"expected_handoff_sha256":"not-a-digest"},
            {"context":dict(self.m.context,job="execute")},
            {"context":dict(self.m.context,run_attempt=2)},
            {"report_environment_id":self.m.policy["environment_id"]},
            {"report_environment_id":999},
        ):
            with self.subTest(overrides=overrides),self.assertRaises(ContractError):
                self.prepare(**overrides)
            self.assertEqual(self.downloads, [])
            self.assertFalse(self.output.exists())

    def test_recomputed_receipt_digest_does_not_override_seed_bytes(self):
        receipt = copy.deepcopy(self.receipt)
        receipt["progress_seed"]["files"][0]["sha256"] = "0"*64
        with self.assertRaises(ContractError):
            self.prepare(seed_receipt=receipt,
                         expected_seed_receipt_sha256=hashlib.sha256(canonical(receipt)).hexdigest())
        self.assertFalse(self.output.exists())

    def test_unexpected_claim_or_artifact_evidence_denies_output(self):
        self.m.expected[RESULT]["digest"] = "0"*64
        with self.assertRaises(ContractError):
            self.prepare()
        self.assertFalse(self.output.exists())
        self.assertEqual(self.downloads, [])

    def test_late_approval_job_artifact_or_environment_drift_rejects_bundle(self):
        for kind in ("approval","job","artifact","environment","main-protection"):
            m_saved = copy.deepcopy((self.m.reviews,self.m.jobs,self.m.artifacts,self.env))
            def drift(name):
                if name != RESULT:
                    return
                if kind == "approval":
                    self.m.reviews[0]["comment"] += " changed"
                elif kind == "job":
                    self.m.jobs[2]["runner_id"] += 1
                elif kind == "artifact":
                    self.m.artifacts[0]["size_in_bytes"] += 1
                elif kind == "main-protection":
                    self.env[policies.MAIN_BRANCH]["protected"] = False
                else:
                    self.env[policies.REPORT_ENV]["id"] += 1
            self.after_download = drift
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                self.prepare()
            self.assertFalse(self.output.exists())
            self.m.reviews,self.m.jobs,self.m.artifacts,self.env = m_saved

    def test_existing_destination_or_writer_credential_rejects_without_download(self):
        self.output.mkdir()
        (self.output/"keep").write_bytes(b"keep")
        with self.assertRaises(ContractError):
            self.prepare()
        self.assertEqual((self.output/"keep").read_bytes(),b"keep")
        self.output = self.root/"fresh"
        for name in ("CANARY_DATA_TOKEN","DCOIR_CANARY_APP_PRIVATE_KEY"):
            with patch.dict(os.environ,{name:"synthetic-writer"}):
                with self.assertRaises(ContractError):
                    self.prepare()
        self.assertFalse(self.output.exists())
        self.assertEqual(self.downloads, [])

    def test_late_output_directory_and_content_tampering_denies_success(self):
        mod = self.module()
        original = mod.write_bundle
        for kind in ("empty-directory", "file-content", "approval"):
            self.output = self.root / kind
            def altered(path, bundle):
                original(path, bundle)
                if kind == "empty-directory":
                    (path / "unexpected").mkdir()
                elif kind == "file-content":
                    (path / "publication_manifest.json").write_bytes(b"tampered")
                else:
                    self.m.reviews[0]["comment"] += " changed"
            with self.subTest(kind=kind), patch.object(mod, "write_bundle", side_effect=altered):
                with self.assertRaises(ContractError):
                    self.prepare()
            # A failed job may retain forensic output but cannot export success.
            self.assertTrue(self.output.is_dir())

    def test_cli_wires_source_only_and_emits_exact_digest(self):
        mod = self.module()
        args = []
        for name, obj in (("policy",self.m.policy),("request",self.m.request),
                          ("context",self.m.context),("uploads",self.m.expected),
                          ("seed-receipt",self.receipt)):
            path = self.root/(name+".json")
            path.write_bytes(canonical(obj)+b"\n")
            args += ["--"+name+"-file",str(path)]
        args += ["--output-dir",str(self.output),
                 "--report-environment-id",str(self.report_environment_id),
                 "--expected-seed-receipt-sha256",self.receipt_digest,
                 "--expected-handoff-sha256",self.f.digest]
        # The CLI uses the actual clock. Move only expiry into the future.
        for row in self.m.artifacts:
            row["expires_at"]="2099-01-01T00:00:00Z"
        stream = io.StringIO()
        with patch.dict(os.environ,{"GITHUB_TOKEN":TOKEN},clear=True), \
                patch.object(mod,"CanaryRest",return_value=self.source) as rest, \
                patch.object(mod,"download_verified_archive",side_effect=self.download), \
                contextlib.redirect_stdout(stream):
            self.assertEqual(mod.main(args),0)
            rest.assert_called_once_with("source",TOKEN)
        receipt = json.loads(stream.getvalue())
        manifest = json.loads((self.output/"publication_manifest.json").read_bytes())
        self.assertEqual(receipt["publication_sha256"],manifest["publication_sha256"])
        self.assertNotIn(TOKEN,stream.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
