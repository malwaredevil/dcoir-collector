"""Offline four-phase publication contract regression mixin."""
from __future__ import annotations

from copy import deepcopy
from unittest.mock import patch

from validate_chatgpt_exec_github_claim import ContractError
from validate_chatgpt_report_transition import PHASES


class ProductionPublicationCases:
    def publication_fixture(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        a = self.admission_fixture()
        p = a[0][0]
        receipt = self.admission_attempt(a)
        return a, receipt, SimulatedReportStore(p["data_repository"], p["data_repository_id"])

    def report_args(self, fixture):
        a, admission, report_store = fixture
        f, _, pins, _ = a
        p, d, proposal, observation, claim_store = f
        return dict(policy=p, dispatch=d, expected_proposal_sha256=proposal["proposal_sha256"],
                    approval_before=deepcopy(observation), approval_after=deepcopy(observation),
                    job_pin=pins, admission=admission, claim_store=claim_store,
                    report_store=report_store)

    def publication_attempt(self, fixture, phase, code=None, artifact=None, **changes):
        from chatgpt_exec_production_publication import publish_phase
        args = self.report_args(fixture)
        args.update(changes)
        return publish_phase(self.repo, self.repo, phase=phase, exit_code=code,
                             artifact_sha256=artifact, **args)

    def verify_publication(self, fixture, receipt):
        from chatgpt_exec_production_publication import verify_final
        return verify_final(self.repo, self.repo, expected_receipt=receipt,
                            **self.report_args(fixture))

    def test_production_publication_four_phases_and_separate_finality(self):
        f = self.publication_fixture()
        receipts = []
        for i, phase in enumerate(PHASES):
            receipt = self.publication_attempt(f, phase, None if i < 2 else 0,
                                               None if i < 2 else "a"*64)
            receipts.append(receipt)
            self.assertEqual(receipt["phase"], phase)
            self.assertIs(receipt["execution_authorized"], False)
            self.assertIs(receipt["live_publication_verified"], False)
            self.assertIs(receipt["request_cleanup_authorized"], False)
            self.assertEqual(receipt["publication_status"], "phase_verified_offline")
            if i < 3:
                with self.assertRaises(ContractError):
                    self.verify_publication(f, receipt)
        verified = self.verify_publication(f, receipts[-1])
        self.assertEqual(verified, {**receipts[-1], "publication_status": "final_verified_offline"})
        with self.assertRaises(ContractError):
            self.verify_publication(f, verified)
        self.assertEqual(len({r["history_sha256"] for r in receipts}), 4)
        self.assertEqual(len({r["commit_sha256"] for r in receipts}), 4)
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[-1], 0, "a"*64)

    def test_production_publication_order_failure_outcome_and_input_rules(self):
        f = self.publication_fixture()
        for phase, code, artifact in ((PHASES[1], None, None), (PHASES[0], 0, None),
                                      (PHASES[0], None, "a"*64), ("unknown", None, None)):
            with self.subTest(phase=phase, code=code), self.assertRaises(ContractError):
                self.publication_attempt(f, phase, code, artifact)
        self.publication_attempt(f, PHASES[0])
        self.publication_attempt(f, PHASES[1])
        for code, artifact in ((True, "a"*64), (2**31, "a"*64), (1, "wrong")):
            with self.subTest(code=code), self.assertRaises(ContractError):
                self.publication_attempt(f, PHASES[2], code, artifact)
        intermediate = self.publication_attempt(f, PHASES[2], -1, "b"*64)
        self.assertEqual(intermediate["result"], "failure")
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[3], 0, "b"*64)
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[3], -1, "c"*64)
        final = self.publication_attempt(f, PHASES[3], -1, "b"*64)
        self.assertEqual(self.verify_publication(f, final)["result"], "failure")

    def test_production_publication_rejects_forged_receipt_and_route(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        f = self.publication_fixture()
        a, admission, store = f
        for changes in ({"admission": {**admission, "execution_authorized": True}},
                        {"admission": {**admission, "job_id": 999}},
                        {"job_pin": {"job_id": 999, "runner_id": 202}},
                        {"report_store": SimulatedReportStore("example/other", store.route[1]+1)}):
            with self.subTest(changes=list(changes)), self.assertRaises(ContractError):
                self.publication_attempt(f, PHASES[0], **changes)
        # Reconstructing the receipt without a qualified admission is insufficient.
        a2 = self.admission_fixture()
        with self.assertRaises(ContractError):
            self.publication_attempt((a2, admission, store), PHASES[0])
        self.assertEqual(self.publication_attempt(f, PHASES[0])["phase"], PHASES[0])

    def test_production_publication_unknown_ack_and_readback_quarantine(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        original = SimulatedReportStore._append
        for write_first in (True, False):
            with self.subTest(write_first=write_first):
                f = self.publication_fixture()
                def lost_ack(store, *args):
                    if write_first:
                        original(store, *args)
                    return None
                with patch.object(SimulatedReportStore, "_append", autospec=True,
                                  side_effect=lost_ack) as append:
                    with self.assertRaises(ContractError):
                        self.publication_attempt(f, PHASES[0])
                    self.assertEqual(append.call_count, 1)
                with self.assertRaises(ContractError):
                    self.publication_attempt(f, PHASES[0])

    def test_production_publication_accepts_unrelated_advance_not_same_scope(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        f = self.publication_fixture()
        original = SimulatedReportStore._append
        def advance(store, *args):
            store.advance_unrelated_fixture("b"*64)
            return original(store, *args)
        with patch.object(SimulatedReportStore, "_append", autospec=True, side_effect=advance):
            self.publication_attempt(f, PHASES[0])
        # A concurrent same-request append consumes the observed scope.
        def competing(store, *args):
            original(store, *args)
            return original(store, *args)
        with patch.object(SimulatedReportStore, "_append", autospec=True, side_effect=competing):
            with self.assertRaises(ContractError):
                self.publication_attempt(f, PHASES[1])
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[1])

    def test_production_publication_rejects_disconnected_readback(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        f = self.publication_fixture()
        original = SimulatedReportStore.read
        def spoof_tip(store, scope):
            tip, entries, count = original(store, scope)
            return ("f"*64 if entries else tip, entries, count)
        with patch.object(SimulatedReportStore, "read", autospec=True, side_effect=spoof_tip):
            with self.assertRaises(ContractError):
                self.publication_attempt(f, PHASES[0])
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[0])

    def test_production_publication_ancestry_128_unrelated_advances(self):
        from chatgpt_exec_production_publication import MAX_ADVANCES, SimulatedReportStore
        f = self.publication_fixture()
        for phase in PHASES[:2]:
            self.publication_attempt(f, phase)
        self.publication_attempt(f, PHASES[2], 0)
        original = SimulatedReportStore._append
        def advance(store, *args):
            for _ in range(MAX_ADVANCES):
                store.advance_unrelated_fixture("b"*64)
            return original(store, *args)
        with patch.object(SimulatedReportStore, "_append", autospec=True, side_effect=advance):
            final = self.publication_attempt(f, PHASES[3], 0)
        self.assertEqual(self.verify_publication(f, final)["publication_status"],
                         "final_verified_offline")
        for _ in range(MAX_ADVANCES):
            f[-1].advance_unrelated_fixture("c"*64)
        self.assertEqual(self.verify_publication(f, final)["publication_status"],
                         "final_verified_offline")
        f[-1].advance_unrelated_fixture("c"*64)
        with self.assertRaises(ContractError):
            self.verify_publication(f, final)

    def test_production_publication_ancestry_before_append_and_tampering(self):
        from chatgpt_exec_production_publication import MAX_ADVANCES, SimulatedReportStore
        f = self.publication_fixture()
        self.publication_attempt(f, PHASES[0])
        for _ in range(MAX_ADVANCES):
            f[-1].advance_unrelated_fixture("b"*64)
        original = SimulatedReportStore.read_ancestry
        def disconnected(store, scope):
            chain = original(store, scope)
            return (chain[0], *chain[2:])
        with patch.object(SimulatedReportStore, "read_ancestry", autospec=True,
                          side_effect=disconnected):
            with self.assertRaises(ContractError):
                self.publication_attempt(f, PHASES[1])
        self.publication_attempt(f, PHASES[1])
        for _ in range(MAX_ADVANCES):
            f[-1].advance_unrelated_fixture("c"*64)
        self.publication_attempt(f, PHASES[2], 0)
        for _ in range(MAX_ADVANCES+1):
            f[-1].advance_unrelated_fixture("d"*64)
        with self.assertRaises(ContractError):
            self.publication_attempt(f, PHASES[3], 0)

    def test_production_publication_rejects_final_receipt_or_bundle_substitution(self):
        from chatgpt_exec_production_publication import SimulatedReportStore
        f = self.publication_fixture()
        for phase in PHASES[:2]:
            self.publication_attempt(f, phase)
        self.publication_attempt(f, PHASES[2], 0)
        final = self.publication_attempt(f, PHASES[3], 0)
        f[-1].advance_unrelated_fixture("c"*64)
        self.assertEqual(self.verify_publication(f, final),
                         {**final, "publication_status": "final_verified_offline"})
        for key, value in (("commit_sha256", "0"*64), ("exit_code", True),
                           ("request_cleanup_authorized", True), ("bundle_sha256", "0"*64)):
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.verify_publication(f, {**final, key: value})
        original = SimulatedReportStore.read
        def tamper(store, scope):
            tip, entries, count = original(store, scope)
            last = entries[-1]
            return tip, (*entries[:-1], (*last[:-1], last[-1] + b"\n")), count
        with patch.object(SimulatedReportStore, "read", autospec=True, side_effect=tamper):
            with self.assertRaises(ContractError):
                self.verify_publication(f, final)
