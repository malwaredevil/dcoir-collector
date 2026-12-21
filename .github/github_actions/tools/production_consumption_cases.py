"""Exact request consumption tests; all writes are simulated."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from chatgpt_exec_production_consumption import (
    RequestLeaf, RequestObservation, SimulatedRequestStore, simulate_exact_cleanup,
)
from validate_chatgpt_exec_github_claim import ContractError


class ProductionConsumptionCases:
    def cleanup_observation(self, f):
        a = f["args"]
        p, d = a["policy"], a["dispatch"]
        proposal = self.production_proposal(p, d)
        request = proposal["request"]
        leaf = RequestLeaf(request["path"], request["blob"], request["sha256"])
        other = RequestLeaf(".github/chatgpt_staging/exec_requests/other.json",
                            "1" * 40, "2" * 64)
        return RequestObservation(p["data_repository"], p["data_repository_id"],
                                  p["request_ref"], d["request_commit"], (leaf, other))

    def cleanup_attempt(self, f, store, **changes):
        args = dict(expected_phase_receipt=f["receipt"], legacy_commits=f["commits"],
                    legacy_observation=f["observation"], artifact_name=f["name"],
                    artifact_bytes=f["artifact"], **f["args"])
        args.update(changes)
        return simulate_exact_cleanup(self.repo, self.repo, self.repo,
                                      request_store=store, **args)

    def test_production_cleanup_exact_success_preserves_claim_and_other_request(self):
        f = self.wire_fixture()
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o)
        claim = f["args"]["claim_store"]
        claim_ref = f["args"]["admission"]["claim_ref"]
        prior = claim.read(claim_ref)
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        index = self.git("write-tree")
        r = self.cleanup_attempt(f, store)
        self.assertEqual(r["cleanup_status"], "consumed_offline")
        self.assertIs(r["request_cleanup_authorized"], False)
        self.assertIs(r["execution_authorized"], False)
        self.assertIs(r["live_publication_verified"], False)
        self.assertEqual(store.read()[0].leaves, (o.leaves[1],))
        self.assertEqual(store.read()[1], (r["consumption_sha256"], "consumed_offline"))
        self.assertEqual(claim.read(claim_ref), prior)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"), refs)
        self.assertEqual(self.git("write-tree"), index)
        with self.assertRaises(ContractError):
            self.cleanup_attempt(f, store)

    def test_production_cleanup_failure_and_disabled_retain_exact_request(self):
        f = self.wire_fixture(code=-7, artifact=None)
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o)
        self.assertEqual(self.cleanup_attempt(f, store)["cleanup_status"], "retained_failure")
        self.assertEqual(store.read(), (o, ()))
        original = self.production_fixture
        with patch.object(self, "production_fixture",
                          side_effect=lambda: original(options={"cleanup_request_after_run": False})):
            f = self.wire_fixture()
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o)
        self.assertEqual(self.cleanup_attempt(f, store)["cleanup_status"], "retained_disabled")
        self.assertEqual(store.read(), (o, ()))

    def test_production_cleanup_rejects_stale_substituted_and_alias_request(self):
        f = self.wire_fixture()
        o = self.cleanup_observation(f)
        leaf, other = o.leaves
        for bad in (replace(o, ref="refs/heads/main"),
                    replace(o, repository_id=o.repository_id + 1),
                    replace(o, tip="3" * 40),
                    replace(o, leaves=(replace(leaf, blob="4" * 40), other)),
                    replace(o, leaves=(replace(leaf, sha256="5" * 64), other)),
                    replace(o, leaves=(other,)),
                    replace(o, leaves=(leaf, other, replace(leaf, path=leaf.path.upper())))):
            with self.subTest(observation=bad):
                store = SimulatedRequestStore(bad)
                with self.assertRaises(ContractError):
                    self.cleanup_attempt(f, store)
                self.assertEqual(store.read(), (bad, ()))

    def test_production_cleanup_rejects_unqualified_wire_evidence(self):
        f = self.wire_fixture()
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o)
        for changes in ({"artifact_bytes": b"substitution"},
                        {"expected_phase_receipt": {}},
                        {"legacy_commits": f["commits"][:-1]}):
            with self.subTest(changes=changes):
                with self.assertRaises(ContractError):
                    self.cleanup_attempt(f, store, **changes)
                self.assertEqual(store.read(), (o, ()))

    def test_production_cleanup_lost_acknowledgement_is_terminal(self):
        f = self.wire_fixture()
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o, lose_ack=True)
        self.assertEqual(self.cleanup_attempt(f, store)["cleanup_status"], "ack_unknown_no_retry")
        state = store.read()
        self.assertEqual(state[1][1], "ack_unknown")
        self.assertEqual(state[0].leaves, (o.leaves[1],))
        with self.assertRaises(ContractError):
            self.cleanup_attempt(f, store)
        self.assertEqual(store.read(), state)

    def test_production_cleanup_concurrent_attempt_one_winner(self):
        f = self.wire_fixture()
        o = self.cleanup_observation(f)
        store = SimulatedRequestStore(o)

        def attempt():
            try:
                return self.cleanup_attempt(f, store)["cleanup_status"]
            except ContractError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: attempt(), range(2)))
        self.assertCountEqual(outcomes, ["consumed_offline", "rejected"])
        self.assertEqual(store.read()[0].leaves, (o.leaves[1],))
