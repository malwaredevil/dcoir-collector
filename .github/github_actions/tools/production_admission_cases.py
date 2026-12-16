"""Offline job-bound admission regression mixin."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch

from validate_chatgpt_exec_github_claim import ContractError
from validate_chatgpt_exec_production_authority import digest


class ProductionAdmissionCases:
    def admission_fixture(self):
        f = self.claim_fixture()
        p, d, proposal, observation, store = f
        handoff = self.claim_attempt(f)
        pins = {"job_id": 101, "runner_id": 202}
        job = {
            "schema": "dcoir.chatgpt_exec_offline_job_observation.v1",
            **pins, "job_name": "offline_fixture_execution",
            "status": "in_progress", "conclusion": None,
            "source_repository_id": p["source_repository_id"],
            "source_sha": p["source_sha"], "workflow_id": p["workflow_id"],
            "workflow_path": p["workflow_path"], "workflow_blob": p["workflow_blob"],
            "run_id": d["run_id"], "run_attempt": d["run_attempt"],
            "request_id": d["request_id"], "request_commit": d["request_commit"],
            "data_repository": p["data_repository"],
            "data_repository_id": p["data_repository_id"],
            "profile_sha256": digest(p["profile"]),
            "proposal_sha256": proposal["proposal_sha256"],
            "claim_ref": handoff["claim_ref"], "claim_commit": handoff["claim_commit"],
            "approval_binding_sha256": handoff["approval_binding_sha256"],
        }
        return f, handoff, pins, job

    def admission_attempt(self, a, *, observe=None, handoff=None, pins=None, store=None):
        from chatgpt_exec_production_admission import simulate_admission_once
        f, receipt, trusted_job, job = a
        p, d, proposal, observation, ledger = f
        frame = {"approval": observation, "job": job}
        return simulate_admission_once(
            self.repo, self.repo, policy=p, dispatch=d,
            expected_proposal_sha256=proposal["proposal_sha256"],
            handoff=receipt if handoff is None else handoff,
            job_pin=trusted_job if pins is None else pins,
            observe=(lambda: (deepcopy(frame), deepcopy(frame))) if observe is None else observe,
            store=ledger if store is None else store)

    def test_production_admission_exact_job_once_and_preserves_claim(self):
        a = self.admission_fixture()
        f, receipt, pins, job = a
        store = f[-1]
        before = store.read(receipt["claim_ref"])
        result = self.admission_attempt(a)
        self.assertEqual(result["result"], "admitted_offline_simulation")
        self.assertIs(result["execution_authorized"], False)
        self.assertEqual(result["job_id"], pins["job_id"])
        self.assertEqual(result["claim_commit"], receipt["claim_commit"])
        self.assertEqual(result["job_observation_sha256"], digest(job))
        self.assertNotIn("command", result)
        with self.assertRaises(ContractError):
            self.admission_attempt(a)
        self.assertEqual(store.read(receipt["claim_ref"]), before)

    def test_production_admission_rejects_forged_handoff_and_missing_claim(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        a = self.admission_fixture()
        f, receipt, _, _ = a
        p = f[0]
        empty = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
        with self.assertRaises(ContractError):
            self.admission_attempt(a, store=empty)
        for key, value in (("execution_authorized", True), ("claim_commit", "0"*40),
                           ("approval_binding_sha256", "0"*64), ("extra", "forged")):
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.admission_attempt(a, handoff={**receipt, key: value})
        self.assertEqual(self.admission_attempt(a)["result"], "admitted_offline_simulation")

    def test_production_admission_rejects_unqualified_visible_claim(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        a = self.admission_fixture()
        f, receipt, _, _ = a
        p = f[0]
        other = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
        original = SimulatedClaimStore._create
        def uncertain(store, obj):
            original(store, obj)
            raise OSError("synthetic lost acknowledgement")
        with patch.object(SimulatedClaimStore, "_create", autospec=True, side_effect=uncertain):
            with self.assertRaises(ContractError):
                self.claim_attempt(f, store=other)
        self.assertEqual(other.read(receipt["claim_ref"]), f[-1].read(receipt["claim_ref"]))
        with self.assertRaises(ContractError):
            self.admission_attempt(a, store=other)
        self.assertEqual(self.admission_attempt(a)["result"], "admitted_offline_simulation")

    def test_production_admission_rejects_job_substitution_and_invalid_pins(self):
        a = self.admission_fixture()
        f, _, pins, job = a
        for key, value in (("job_id", 999), ("runner_id", 999),
                           ("status", "completed"), ("conclusion", "cancelled"),
                           ("run_attempt", 2), ("run_id", 999),
                           ("source_sha", "0"*40), ("workflow_blob", "0"*40),
                           ("profile_sha256", "0"*64), ("claim_commit", "0"*40),
                           ("extra", "forged")):
            frame = {"approval": f[3], "job": {**job, key: value}}
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.admission_attempt(a, observe=lambda: (frame, frame))
        for bad in ({**pins, "job_id": True}, {**pins, "runner_id": 0}, {}, {**pins, "extra": 1}):
            with self.subTest(pins=bad), self.assertRaises(ContractError):
                self.admission_attempt(a, pins=bad)
        self.assertEqual(self.admission_attempt(a)["result"], "admitted_offline_simulation")

    def test_production_admission_rechecks_after_readback_and_rejects_missing_evidence(self):
        a = self.admission_fixture()
        f, _, _, job = a
        stable = {"approval": f[3], "job": job}
        changed = {"approval": f[3], "job": {**job, "status": "queued"}}
        sequence = iter(((stable, stable), (stable, changed)))
        with self.assertRaises(ContractError):
            self.admission_attempt(a, observe=lambda: next(sequence))
        for bad in (None, (stable,), (stable, None), [stable, stable]):
            with self.subTest(bad=type(bad)), self.assertRaises(ContractError):
                self.admission_attempt(a, observe=lambda: bad)
        self.assertEqual(self.admission_attempt(a)["result"], "admitted_offline_simulation")

    def test_production_admission_concurrent_attempts_have_one_winner(self):
        a = self.admission_fixture()
        f, receipt, _, _ = a
        before = f[-1].read(receipt["claim_ref"])
        def attempt(_):
            try:
                return self.admission_attempt(a)["result"] == "admitted_offline_simulation"
            except ContractError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, range(2))), 1)
        self.assertEqual(f[-1].read(receipt["claim_ref"]), before)

    def test_production_admission_unknown_outcome_is_not_success_or_retryable(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        original = SimulatedClaimStore._consume_admission
        for write_first in (False, True):
            with self.subTest(write_first=write_first):
                a = self.admission_fixture()
                f, receipt, _, _ = a
                record = f[-1].read(receipt["claim_ref"])
                def lost_ack(store, obj, job_digest):
                    if write_first:
                        original(store, obj, job_digest)
                    return None
                with patch.object(SimulatedClaimStore, "_consume_admission", autospec=True,
                                  side_effect=lost_ack) as consume:
                    with self.assertRaises(ContractError):
                        self.admission_attempt(a)
                    self.assertEqual(consume.call_count, 1)
                with self.assertRaises(ContractError):
                    self.admission_attempt(a)
                self.assertEqual(f[-1].read(receipt["claim_ref"]), record)

    def test_production_admission_detaches_pins_and_rejects_changed_approval(self):
        a = self.admission_fixture()
        f, receipt, pins, job = a
        stable = deepcopy({"approval": f[3], "job": job})
        changed = deepcopy(stable)
        changed["approval"]["run"]["path"] += "@refs/heads/main"
        with self.assertRaises(ContractError):
            self.admission_attempt(a, observe=lambda: (changed, deepcopy(changed)))
        def mutate_caller_inputs():
            pins["job_id"] = 999
            receipt["claim_commit"] = "0"*40
            f[0]["data_repository"] = "example/redirect"
            f[1]["run_id"] = 999
            return deepcopy(stable), deepcopy(stable)
        result = self.admission_attempt(a, observe=mutate_caller_inputs)
        self.assertEqual(result["job_id"], stable["job"]["job_id"])
        self.assertEqual(result["claim_commit"], stable["job"]["claim_commit"])

    def test_production_admission_rejects_mismatched_readback_and_keeps_claim(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        a = self.admission_fixture()
        f, receipt, _, _ = a
        original = SimulatedClaimStore._read_admission
        record = f[-1].read(receipt["claim_ref"])
        def wrong_job(store, obj):
            actual = original(store, obj)
            return (*actual[:-1], "0"*64)
        with patch.object(SimulatedClaimStore, "_read_admission", autospec=True,
                          side_effect=wrong_job):
            with self.assertRaises(ContractError):
                self.admission_attempt(a)
        with self.assertRaises(ContractError):
            self.admission_attempt(a)
        self.assertEqual(f[-1].read(receipt["claim_ref"]), record)

    def test_production_admission_readback_cannot_alias_receipt(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        a = self.admission_fixture()
        f, receipt, _, _ = a
        record = f[-1].read(receipt["claim_ref"])
        original = SimulatedClaimStore._read_admission
        def corrupt(store, obj):
            result = original(store, obj)
            object.__setattr__(obj, "commit_sha", "0"*40)
            return result
        with patch.object(SimulatedClaimStore, "_read_admission", autospec=True,
                          side_effect=corrupt):
            result = self.admission_attempt(a)
        self.assertEqual(result["claim_commit"], receipt["claim_commit"])
        self.assertEqual(f[-1].read(receipt["claim_ref"]), record)
