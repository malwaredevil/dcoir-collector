#!/usr/bin/env python3
"""Offline deterministic publication bundle and approval-digest contract."""
from __future__ import annotations

import copy
import hashlib
import json
import unittest

import test_chatgpt_exec_canary_contents as contents_fixture
import test_chatgpt_exec_canary_artifacts as artifacts_fixture
import test_chatgpt_exec_canary_archive as archive_fixture
import test_chatgpt_report_transition as transition_fixture
from validate_chatgpt_exec_canary_archive import read_verified_archive
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_github_claim import ContractError, canonical
from validate_chatgpt_report_candidate import REPORT_ROOT, TARGET_REF
from validate_chatgpt_report_transition import qualify, read_report_fields

SEED, HANDOFF, RESULT, BUNDLE = contents_fixture.NAMES
MANIFEST = "publication_manifest.json"


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.f = contents_fixture.ContentTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.receipt = {
            "schema": "dcoir.chatgpt_exec_canary_progress_seed.v1",
            "result": "published", "operation": "fixed-sentinel",
            "job_binding": json.loads(self.f.contents[HANDOFF]["claim-handoff.json"])["job_binding"],
            "claim_handoff_sha256": self.f.digest,
            "phase_receipts": [
                {"phase": phase, "phase_result": "running", "observed_sha": observed,
                 "candidate_sha": sha,
                 "remote_head_sha": sha, "publication_status": "verified",
                 "publication_disposition": "published"}
                for phase, observed, sha in (
                    ("request-resolved", "0"*40, "a"*40),
                    ("running-harness", "a"*40, "b"*40),
                )
            ],
            "progress_seed": {"file_count": 3, "files": [
                {"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in sorted(self.f.contents[SEED].items())
            ]},
        }

    def module(self):
        try:
            import build_chatgpt_exec_canary_publication as mod
        except ModuleNotFoundError as exc:
            if exc.name != "build_chatgpt_exec_canary_publication":
                raise
            self.fail("Publication bundle builder is not implemented")
        return mod

    def inputs(self, **overrides):
        return dict(policy=self.f.m.policy, request=self.f.m.request,
                    artifact_binding=self.f.binding, approval=self.f.approval,
                    expected_handoff_sha256=self.f.digest, contents=self.f.contents,
                    seed_receipt=self.receipt, report_environment_id=322) | overrides

    def build(self, **overrides):
        return self.module().build_publication_bundle(**self.inputs(**overrides))

    def test_exact_terminal_snapshots_and_canonical_digest(self):
        bundle = self.build()
        self.assertEqual(bundle, self.build())
        manifest = json.loads(bundle[MANIFEST])
        core = {k:v for k,v in manifest.items() if k != "publication_sha256"}
        digest = hashlib.sha256(canonical(core)).hexdigest()
        self.assertEqual(manifest["publication_sha256"], digest)
        self.assertEqual(bundle[MANIFEST], canonical(manifest)+b"\n")
        self.assertEqual(manifest["request"], self.f.m.request)
        self.assertEqual(manifest["initial_publication"], self.receipt)
        self.assertEqual(manifest["target_ref"], "refs/heads/chatgpt-reports")
        self.assertEqual(manifest["job_binding"]["phase"], "prepare_publication")
        self.assertEqual(set(manifest["artifacts"]), {SEED, HANDOFF, RESULT})
        self.assertEqual(manifest["execution_result"]["exit_code"], 0)
        self.assertEqual(set(bundle), {MANIFEST, *("phase-3/"+p for p in self.f.contents[SEED]),
                                      *("phase-4/"+p for p in self.f.contents[SEED]),
                                      "phase-4/"+self.f.root+"final_readback_marker.json"})
        self.assertEqual(manifest["files"], [
            {"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for path, raw in sorted(bundle.items()) if path != MANIFEST])
        h2 = self.f.contents[SEED][self.f.history]
        h3, h4 = (bundle[f"phase-{n}/"+self.f.history] for n in (3,4))
        self.assertTrue(h3.startswith(h2))
        self.assertTrue(h4.startswith(h3))
        rows = [json.loads(line) for line in h4.splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual([row["phase"] for row in rows],
                         ["request-resolved","running-harness","harness-finished","final-readback-commit"])
        self.assertEqual([row["result"] for row in rows], ["running","running","success","success"])
        self.assertEqual([row["timestamp_utc"] for row in rows[-2:]],
                         [artifacts_fixture.timestamp(25), artifacts_fixture.timestamp(30)])
        for n in (3,4):
            marker = json.loads(bundle[f"phase-{n}/"+self.f.marker])
            report = read_report_fields(bundle[f"phase-{n}/"+self.f.report])
            self.assertEqual(marker["phase"], rows[n-1]["phase"])
            self.assertEqual(report["phase"], rows[n-1]["phase"])
            self.assertEqual(report["result"], "success")
            self.assertEqual(report["exit_code"], "0")
            self.assertEqual(report["artifact_name"], RESULT)
        final = json.loads(bundle["phase-4/"+self.f.root+"final_readback_marker.json"])
        self.assertEqual(final["result"], "success")
        self.assertEqual(final["exit_code"], "0")
        self.assertEqual(final["artifact_name"], RESULT)
        self.assertNotIn("publication_status", final)
        self.assertNotIn("remote_head_sha", final)
        raw = archive_fixture.make_zip(bundle.items())
        self.assertEqual(read_verified_archive(archive_fixture.metadata(BUNDLE, raw),
                         self.f.m.request["request_id"], raw), bundle)

    def test_failure_remains_failure_in_both_terminal_reports(self):
        result = json.loads(self.f.contents[RESULT]["execution_result.json"])
        result.update(result="failure", exit_code=1)
        self.f.contents[RESULT]["execution_result.json"] = canonical(result)+b"\n"
        bundle = self.build()
        for n in (3,4):
            rows = [json.loads(line) for line in bundle[f"phase-{n}/"+self.f.history].splitlines()]
            self.assertEqual((rows[-1]["result"], rows[-1]["exit_code"]), ("failure","1"))
            self.assertEqual(read_report_fields(bundle[f"phase-{n}/"+self.f.report])["result"], "failure")
        self.assertEqual(json.loads(bundle["phase-4/"+self.f.root+"final_readback_marker.json"])["result"],
                         "failure")

    def test_initial_receipt_must_match_seed_claim_and_verified_phases(self):
        for mutate in (
            lambda r: r["phase_receipts"].reverse(),
            lambda r: r["phase_receipts"][0].pop("observed_sha"),
            lambda r: r["phase_receipts"][0].update(observed_sha="invalid"),
            lambda r: r["phase_receipts"][1].update(observed_sha="c"*40),
            lambda r: r["phase_receipts"][0].update(publication_status="not_verified"),
            lambda r: r["phase_receipts"][1].update(candidate_sha="a"*40),
            lambda r: r["phase_receipts"][1].update(remote_head_sha="a"*40),
            lambda r: r["phase_receipts"][1].update(candidate_sha="invalid"),
            lambda r: r["phase_receipts"][1].update(publication_disposition="force_pushed"),
            lambda r: r["progress_seed"].update(file_count=True),
            lambda r: r["progress_seed"]["files"][0].update(sha256="0"*64),
            lambda r: r["job_binding"]["jobs"]["claim"].update(id=999),
            lambda r: r.update(claim_handoff_sha256="0"*64),
        ):
            receipt = copy.deepcopy(self.receipt)
            mutate(receipt)
            with self.assertRaises(ContractError):
                self.build(seed_receipt=receipt)
        receipt = copy.deepcopy(self.receipt)
        receipt["phase_receipts"][1].update(publication_disposition="already_published",
                                           remote_head_sha="c"*40)
        self.assertEqual(json.loads(self.build(seed_receipt=receipt)[MANIFEST])["initial_publication"],
                         receipt)

    def test_exact_bundle_reproduces_from_live_finalize_binding(self):
        bundle = self.build()
        digest = json.loads(bundle[MANIFEST])["publication_sha256"]
        final = artifacts_fixture.MockArtifacts("finalize")
        bound = read_artifact_binding(final.policy, final.request, final.context,
                                      final.expected, final.source_api, now=artifacts_fixture.NOW)
        verified = self.module().verify_publication_bundle(
            bundle=bundle, expected_publication_sha256=digest,
            **self.inputs(artifact_binding=bound))
        self.assertEqual(verified, json.loads(bundle[MANIFEST]))
        bound["job_binding"]["jobs"]["prepare_publication"]["runner_id"] += 1
        with self.assertRaises(ContractError):
            self.module().verify_publication_bundle(
                bundle=bundle, expected_publication_sha256=digest,
                **self.inputs(artifact_binding=bound))

    def test_bundle_mutation_and_self_rehashed_forgery_rejected(self):
        bundle = self.build()
        digest = json.loads(bundle[MANIFEST])["publication_sha256"]
        for mutation in ("byte", "extra", "missing", "digest", "rehashed"):
            forged = dict(bundle)
            path = "phase-4/"+self.f.report
            expected = digest
            if mutation == "byte":
                forged[path] += b"tampered\n"
            elif mutation == "extra":
                forged["extra.txt"] = b"x"
            elif mutation == "missing":
                del forged[path]
            elif mutation == "digest":
                expected = "0"*64
            else:
                forged[path] += b"tampered\n"
                core = json.loads(forged[MANIFEST])
                del core["publication_sha256"]
                for row in core["files"]:
                    if row["path"] == path:
                        row.update(size=len(forged[path]), sha256=hashlib.sha256(forged[path]).hexdigest())
                expected = hashlib.sha256(canonical(core)).hexdigest()
                forged[MANIFEST] = canonical(dict(core,publication_sha256=expected))+b"\n"
            with self.subTest(mutation=mutation), self.assertRaises(ContractError):
                self.module().verify_publication_bundle(
                    bundle=forged, expected_publication_sha256=expected, **self.inputs())

    def test_manifest_binds_distinct_report_environment_identity(self):
        manifest = json.loads(self.build()[MANIFEST])
        self.assertEqual(manifest.get("report_environment_id"), 322)
        for invalid in (False, 0, "322", self.f.m.policy["environment_id"]):
            with self.subTest(invalid=invalid), self.assertRaises(ContractError):
                self.build(report_environment_id=invalid)
        changed = json.loads(self.build(report_environment_id=323)[MANIFEST])
        self.assertNotEqual(manifest["publication_sha256"], changed["publication_sha256"])
        with self.assertRaises(ContractError):
            self.module().verify_publication_bundle(
                bundle=self.build(), expected_publication_sha256=manifest["publication_sha256"],
                **self.inputs(report_environment_id=323))

    def test_manifest_binds_initial_commit_and_source_artifact_identity(self):
        original = json.loads(self.build()[MANIFEST])["publication_sha256"]
        receipt = copy.deepcopy(self.receipt)
        receipt["phase_receipts"][1].update(candidate_sha="c"*40,remote_head_sha="c"*40)
        self.assertNotEqual(json.loads(self.build(seed_receipt=receipt)[MANIFEST])["publication_sha256"],
                            original)
        binding = copy.deepcopy(self.f.binding)
        binding["artifacts"][RESULT]["digest"] = "sha256:"+"9"*64
        self.assertNotEqual(json.loads(self.build(artifact_binding=binding)[MANIFEST])["publication_sha256"],
                            original)

    def test_generated_snapshots_qualify_as_real_append_only_git_transitions(self):
        bundle = self.build()
        f = transition_fixture.TransitionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        request_id = self.f.m.request["request_id"]
        binding = {"request_id": request_id, "github_run_id": str(self.f.m.request["run_id"]),
                   "github_run_attempt": "1","github_sha":self.f.m.policy["source_sha"],
                   "github_ref":"refs/heads/main"}
        def repo_files(files):
            return {REPORT_ROOT+path.removeprefix("chatgpt-exec/"): raw for path,raw in files.items()}
        current = f.commit(f.base, repo_files(self.f.contents[SEED]))
        for n, phase in ((3,"harness-finished"),(4,"final-readback-commit")):
            prefix = f"phase-{n}/"
            files = {path[len(prefix):]:raw for path,raw in bundle.items() if path.startswith(prefix)}
            candidate = f.commit(current, repo_files(files))
            receipt = qualify(f.repo, current, candidate, current, candidate, TARGET_REF, binding)
            self.assertEqual(receipt["phase"], phase)
            self.assertEqual(receipt["phase_result"], "success")
            self.assertEqual(receipt["publication_status"], "not_verified")
            current = candidate


if __name__ == "__main__":
    unittest.main(verbosity=2)
