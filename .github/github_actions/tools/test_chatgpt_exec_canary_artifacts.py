#!/usr/bin/env python3
"""Offline run-scoped artifact metadata and first-attempt provenance tests."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import unittest

import test_chatgpt_exec_canary_jobs as fixtures
import test_chatgpt_exec_canary_rest as rest
from validate_chatgpt_exec_github_claim import ContractError

ARTIFACTS = fixtures.RUN + "/artifacts?per_page=100"
NAMES = ("chatgpt-canary-progress-seed", "chatgpt-canary-claim-handoff",
         "chatgpt-canary-execution-result", "chatgpt-canary-publication-bundle")
PRODUCERS = ("claim", "claim", "execute", "prepare_publication")
NOW = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)


def timestamp(minute):
    return f"2026-01-01T00:{minute:02d}:00Z"


class MockArtifacts(fixtures.MockJobs):
    def __init__(self, phase="prepare_publication"):
        super().__init__()
        self.phase(phase)
        active = fixtures.PHASES.index(phase)
        for i, job in enumerate(self.jobs):
            job["started_at"] = timestamp(i*10) if i <= active else None
            job["completed_at"] = timestamp(i*10+5) if i < active else None
        self.artifacts = []
        self.expected = {}
        self.artifact_reads = 0
        self.mutate_on_read = 1
        self.mutate_after_read = None
        self.artifact_count = None
        self.artifact_status = 200
        for i, (name, producer) in enumerate(zip(NAMES, PRODUCERS)):
            index = fixtures.PHASES.index(producer)
            if index >= active:
                continue
            identity = 7000+i
            digest = str(i+1)*64
            self.expected[name] = {"id": identity, "digest": digest}
            self.artifacts.append({
                "id": identity, "name": name, "size_in_bytes": 100+i,
                "digest": "sha256:"+digest, "expired": False,
                "created_at": timestamp(index*10+2),
                "updated_at": timestamp(index*10+2),
                "expires_at": "2026-01-03T00:00:00Z",
                "url": rest.SOURCE+"/actions/artifacts/"+str(identity),
                "archive_download_url": rest.SOURCE+"/actions/artifacts/"+str(identity)+"/zip",
                "workflow_run": {
                    "id": self.request["run_id"],
                    "repository_id": self.policy["source_repository_id"],
                    "head_repository_id": self.policy["source_repository_id"],
                    "head_branch": "main", "head_sha": self.policy["source_sha"],
                },
            })

    def source_api(self, method, path, body=None):
        if path == ARTIFACTS:
            assert method == "GET" and body is None
            self.artifact_reads += 1
            response = {"total_count": len(self.artifacts) if self.artifact_count is None
                        else self.artifact_count, "artifacts": copy.deepcopy(self.artifacts)}
            if self.artifact_reads == self.mutate_on_read and self.mutate_after_read:
                self.mutate_after_read(self)
            return self.artifact_status, response
        return super().source_api(method, path, body)


class ArtifactTests(unittest.TestCase):
    def reader(self):
        try:
            from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
        except ModuleNotFoundError as exc:
            if exc.name != "validate_chatgpt_exec_canary_artifacts":
                raise
            self.fail("Artifact provenance reader is not implemented")
        return read_artifact_binding

    def read(self, m):
        return self.reader()(m.policy, m.request, m.context, m.expected, m.source_api,
                             now=NOW)

    def test_exact_predecessor_artifacts_in_each_consumer_phase(self):
        for phase, count in (("execute", 2), ("prepare_publication", 3), ("finalize", 4)):
            with self.subTest(phase=phase):
                m = MockArtifacts(phase)
                # A listing has no prescribed ordering.
                m.artifacts.reverse()
                result = self.read(m)
                self.assertEqual(result["schema"], "dcoir.chatgpt_exec_canary_artifacts.v1")
                self.assertEqual(result["job_binding"]["phase"], phase)
                self.assertEqual(result["job_binding"]["run_attempt"], 1)
                self.assertEqual(set(result["artifacts"]), set(NAMES[:count]))
                for i, name in enumerate(NAMES[:count]):
                    row = result["artifacts"][name]
                    self.assertEqual(row["id"], 7000+i)
                    self.assertEqual(row["digest"], "sha256:"+str(i+1)*64)
                    self.assertEqual(row["size_in_bytes"], 100+i)
                    self.assertEqual(row["producer_job"], PRODUCERS[i])
                    self.assertEqual(row["producer_job_id"], (8001, 8001, 8002, 8003)[i])
                self.assertEqual(m.artifact_reads, 2)

    def test_incomplete_duplicate_or_extra_artifact_listing_is_rejected(self):
        for variant in (
            lambda m: m.artifacts.pop(),
            lambda m: m.artifacts.append(copy.deepcopy(m.artifacts[0])),
            lambda m: m.artifacts[1].update(id=7000),
            lambda m: m.artifacts[1].update(name=NAMES[0]),
            lambda m: m.artifacts[2].update(name="other"),
            lambda m: setattr(m, "artifact_count", 101),
            lambda m: setattr(m, "artifact_count", True),
            lambda m: setattr(m, "artifact_status", 403),
        ):
            with self.subTest(variant=variant):
                m = MockArtifacts()
                variant(m)
                with self.assertRaises(ContractError):
                    self.read(m)

    def test_exact_ids_digests_and_bounded_sizes(self):
        for key, value in (("id", True), ("id", 999), ("digest", "sha256:"+"0"*64),
                           ("digest", "1"*64), ("digest", None), ("size_in_bytes", 0),
                           ("size_in_bytes", True), ("size_in_bytes", 16*1024*1024+1)):
            with self.subTest(key=key, value=value):
                m = MockArtifacts()
                m.artifacts[0][key] = value
                with self.assertRaises(ContractError):
                    self.read(m)

    def test_rejects_wrong_expected_output_set_before_artifact_access(self):
        for variant in (
            lambda m: m.expected.pop(NAMES[0]),
            lambda m: m.expected.update({NAMES[3]: {"id": 7003, "digest": "4"*64}}),
            lambda m: m.expected[NAMES[0]].update(id=True),
            lambda m: m.expected[NAMES[0]].update(digest="sha256:"+"1"*64),
            lambda m: m.expected[NAMES[0]].update(extra="untrusted"),
        ):
            with self.subTest(variant=variant):
                m = MockArtifacts()
                variant(m)
                with self.assertRaises(ContractError):
                    self.read(m)
                self.assertEqual(m.artifact_reads, 0)

    def test_wrong_run_repository_branch_or_source_sha_is_rejected(self):
        for key, value in (("id", 999), ("repository_id", 9),
                           ("head_repository_id", 9), ("head_branch", "feature"),
                           ("head_sha", "0"*40)):
            with self.subTest(key=key):
                m = MockArtifacts()
                m.artifacts[0]["workflow_run"][key] = value
                with self.assertRaises(ContractError):
                    self.read(m)

    def test_expired_or_outside_producer_job_chronology_is_rejected(self):
        for key, value in (("expired", True), ("expired", 0),
                           ("created_at", timestamp(9)), ("created_at", timestamp(16)),
                           ("updated_at", timestamp(11)),
                           ("updated_at", "2026-01-02T00:00:00Z"),
                           ("expires_at", "2026-01-01T00:59:59Z"),
                           ("created_at", "invalid")):
            with self.subTest(key=key):
                m = MockArtifacts()
                m.artifacts[0][key] = value
                with self.assertRaises(ContractError):
                    self.read(m)

    def test_reruns_failed_predecessors_and_overlapping_jobs_are_rejected(self):
        for change in (
            lambda m: m.context.update(run_attempt=2),
            lambda m: m.jobs[1].update(conclusion="failure"),
            lambda m: m.jobs[1].update(run_attempt=2),
            lambda m: m.jobs[1].update(completed_at=timestamp(21)),
        ):
            m = MockArtifacts()
            change(m)
            with self.assertRaises(ContractError):
                self.read(m)

    def test_artifact_or_completed_job_drift_denies_binding(self):
        for change in (
            lambda m: m.artifacts[0].update(size_in_bytes=999),
            lambda m: m.artifacts[0].update(expired=True),
            lambda m: m.jobs[1].update(completed_at=timestamp(14)),
            lambda m: m.jobs[1].update(id=9876),
        ):
            m = MockArtifacts()
            m.mutate_after_read = change
            with self.assertRaises(ContractError):
                self.read(m)

    def test_job_identity_changed_after_second_artifact_listing_is_rejected(self):
        m = MockArtifacts()
        m.mutate_on_read = 2
        m.mutate_after_read = lambda state: state.jobs[1].update(runner_id=9999)
        with self.assertRaises(ContractError):
            self.read(m)

    def test_future_active_job_and_completed_job_cannot_authorize_artifacts(self):
        for completed in (False, True):
            m = MockArtifacts()
            m.jobs[3]["started_at"] = "2026-01-02T00:00:00Z"
            if completed:
                m.jobs[2]["completed_at"] = "2026-01-01T23:59:59Z"
            with self.subTest(completed=completed), self.assertRaises(ContractError):
                self.read(m)

    def test_only_exact_source_run_artifact_listing_route_is_allowed(self):
        t = rest.RestTests()
        try:
            value = t.call("source", "GET", ARTIFACTS)
        except ContractError:
            self.fail("Exact run-scoped artifact read route is not implemented")
        self.assertEqual(value, (200, {"ok": True}))
        for path in (fixtures.RUN+"/artifacts", ARTIFACTS+"&page=2",
                     fixtures.RUN+"/attempts/1/artifacts?per_page=100",
                     fixtures.RUN+"/artifacts?per_page=1",
                     rest.SOURCE+"/actions/artifacts/7000/zip"):
            with self.subTest(path=path):
                t.reject("source", "GET", path)
        t.reject("claim", "GET", ARTIFACTS)
        t.reject("source", "POST", ARTIFACTS, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
