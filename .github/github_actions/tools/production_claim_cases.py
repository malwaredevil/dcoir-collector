"""Offline production claim transition regression mixin."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from threading import Barrier, local
from unittest.mock import patch

from validate_chatgpt_exec_github_claim import ContractError, canonical


class ProductionClaimCases:
    def claim_fixture(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        policy, dispatch = self.production_fixture()
        proposal = self.production_proposal(policy, dispatch)
        digest = proposal["proposal_sha256"]
        observation = self.production_observation(policy, dispatch, digest)
        store = SimulatedClaimStore(policy["data_repository"], policy["data_repository_id"])
        return policy, dispatch, proposal, observation, store

    def claim_attempt(self, f, *, observe=None, policy=None, dispatch=None,
                      expected=None, store=None):
        from chatgpt_exec_production_claim import simulate_claim_once
        p, d, proposal, observation, ledger = f
        return simulate_claim_once(self.repo, self.repo,
            policy=p if policy is None else policy,
            dispatch=d if dispatch is None else dispatch,
            expected_proposal_sha256=proposal["proposal_sha256"] if expected is None else expected,
            observe=(lambda: (deepcopy(observation), deepcopy(observation))) if observe is None else observe,
            store=ledger if store is None else store)

    def test_production_claim_exact_canonical_object_and_consumption(self):
        f = self.claim_fixture()
        policy, dispatch, proposal, observation, store = f
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        index = self.git("write-tree")
        receipt = self.claim_attempt(f)
        self.assertEqual(receipt["result"], "claimed_offline_simulation")
        self.assertIs(receipt["execution_authorized"], False)
        self.assertEqual(receipt["claim_ref"], proposal["claim_ref"])
        self.assertEqual(receipt["proposal_sha256"], proposal["proposal_sha256"])
        obj = store.read(proposal["claim_ref"])
        record = json.loads(obj.record)
        self.assertEqual(obj.record, canonical(record))
        self.assertIs(record["execution_authorized"], False)
        self.assertEqual(record["approval"], self.production_approved(
            policy, dispatch, proposal["proposal_sha256"], observation))
        self.assertEqual(obj.blob_sha, self.git("hash-object", "-t", "blob", "--stdin", data=obj.record))
        tree = b"100644 claim.json\0" + bytes.fromhex(obj.blob_sha)
        self.assertEqual(obj.tree_sha, self.git("hash-object", "-t", "tree", "--stdin", data=tree))
        commit = ("tree " + obj.tree_sha + "\n"
                  "author Offline Fixture <fixture@example.invalid> 0 +0000\n"
                  "committer Offline Fixture <fixture@example.invalid> 0 +0000\n"
                  "\nOffline production Exec claim\n").encode("ascii")
        self.assertEqual(obj.commit_sha, self.git("hash-object", "-t", "commit", "--stdin", data=commit))
        self.assertEqual(receipt["claim_commit"], obj.commit_sha)
        self.assertEqual(receipt["claim_record_sha256"], hashlib.sha256(obj.record).hexdigest())
        with self.assertRaises(ContractError):
            self.claim_attempt(f)
        self.assertEqual(store.read(proposal["claim_ref"]), obj)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"), refs)
        self.assertEqual(self.git("write-tree"), index)
        self.assertFalse(self.ledger.exists())

    def test_production_claim_new_run_and_attempt_cannot_reconsume(self):
        f = self.claim_fixture()
        p, d, proposal, _, store = f
        self.claim_attempt(f)
        obj = store.read(proposal["claim_ref"])
        d2 = {**d, "run_id": d["run_id"] + 1}
        new = self.production_proposal(p, d2)
        self.assertEqual(new["claim_ref"], proposal["claim_ref"])
        self.assertNotEqual(new["proposal_sha256"], proposal["proposal_sha256"])
        o2 = self.production_observation(p, d2, new["proposal_sha256"])
        with self.assertRaises(ContractError):
            self.claim_attempt((p, d2, new, o2, store))
        with self.assertRaises(ContractError):
            self.claim_attempt(f, dispatch={**d, "run_attempt": 2})
        self.assertEqual(store.read(proposal["claim_ref"]), obj)

    def test_production_claim_rejects_route_and_untrusted_inputs_without_mutation(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        f = self.claim_fixture()
        p, d, proposal, observation, store = f
        wrong = SimulatedClaimStore("example/other-fixture", p["data_repository_id"] + 1)
        for kwargs in ({"store": wrong}, {"store": object()}, {"expected": "0"*64},
                       {"dispatch": {**d, "request_commit": self.source}},
                       {"observe": lambda: (observation, {"run": {}})}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError):
                self.claim_attempt(f, **kwargs)
        self.assertIsNone(store.read(proposal["claim_ref"]))
        self.assertIsNone(wrong.read(proposal["claim_ref"]))
        self.claim_attempt(f)

    def test_production_claim_race_has_one_winner_and_keeps_record(self):
        f = self.claim_fixture()
        _, _, proposal, observation, store = f
        gate = Barrier(4, timeout=30)
        state = local()
        def observe():
            state.calls = getattr(state, "calls", 0) + 1
            if state.calls == 2:
                gate.wait()
            return deepcopy(observation), deepcopy(observation)
        def attempt(_):
            try:
                return self.claim_attempt(f, observe=observe)
            except ContractError:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(attempt, range(4)))
        wins = [r for r in receipts if r is not None]
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["claim_commit"], store.read(proposal["claim_ref"]).commit_sha)
        with self.assertRaises(ContractError):
            self.claim_attempt(f)

    def test_production_claim_unknown_ack_blocks_retry_with_or_without_record(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        p, d, proposal, observation, _ = self.claim_fixture()
        ref = proposal["claim_ref"]
        original = SimulatedClaimStore._create
        for mode in ("before", "after", "malformed", "wrong_repo", "wrong_commit", "wrong_type"):
            with self.subTest(mode=mode):
                store = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
                f = p, d, proposal, observation, store
                def create(this, obj):
                    if mode == "before":
                        raise TimeoutError("fixture sensitive diagnostic")
                    ack = original(this, obj)
                    if mode == "after":
                        raise TimeoutError("fixture sensitive diagnostic")
                    if mode == "malformed":
                        return None
                    if mode == "wrong_repo":
                        return (ack[0], "example/wrong", *ack[2:])
                    if mode == "wrong_type":
                        return list(ack)
                    return (*ack[:-1], "0"*40)
                with patch.object(SimulatedClaimStore, "_create", autospec=True, side_effect=create) as write:
                    with self.assertRaises(ContractError) as caught:
                        self.claim_attempt(f)
                    self.assertNotIn("sensitive diagnostic", str(caught.exception))
                    with self.assertRaises(ContractError):
                        self.claim_attempt(f)
                    self.assertEqual(write.call_count, 1)
                if mode == "before":
                    with self.assertRaises(ContractError):
                        store.read(ref)
                else:
                    self.assertIsNotNone(store.read(ref))

    def test_production_claim_readback_mismatch_preserves_consumption(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        p, d, proposal, observation, _ = self.claim_fixture()
        original = SimulatedClaimStore.read
        for mode in ("missing", "corrupt", "substituted"):
            with self.subTest(mode=mode):
                store = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
                f = p, d, proposal, observation, store
                def read(this, ref):
                    obj = original(this, ref)
                    if obj is None or mode == "missing":
                        return None
                    if mode == "corrupt":
                        return replace(obj, record=obj.record + b" ")
                    return replace(obj, commit_sha="0"*40)
                with patch.object(SimulatedClaimStore, "read", autospec=True, side_effect=read):
                    with self.assertRaises(ContractError):
                        self.claim_attempt(f)
                obj = store.read(proposal["claim_ref"])
                self.assertIsNotNone(obj)
                with self.assertRaises(ContractError):
                    self.claim_attempt(f)
                self.assertEqual(store.read(proposal["claim_ref"]), obj)

    def test_production_claim_pre_and_post_create_evidence_drift(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        p, d, proposal, observation, _ = self.claim_fixture()
        for boundary in (1, 2, 3):
            with self.subTest(boundary=boundary):
                store = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
                f = p, d, proposal, observation, store
                calls = []
                def observe():
                    calls.append(1)
                    value = deepcopy(observation)
                    if len(calls) == boundary:
                        value["run"]["status"] = "completed"
                        value["run"]["conclusion"] = "cancelled"
                    return value, deepcopy(value)
                with self.assertRaises(ContractError):
                    self.claim_attempt(f, observe=observe)
                self.assertEqual(len(calls), boundary)
                if boundary < 3:
                    self.assertIsNone(store.read(proposal["claim_ref"]))
                    self.claim_attempt(f)
                else:
                    obj = store.read(proposal["claim_ref"])
                    self.assertIsNotNone(obj)
                    with self.assertRaises(ContractError):
                        self.claim_attempt(f)
                    self.assertEqual(store.read(proposal["claim_ref"]), obj)

    def test_production_claim_readback_must_not_alias_expected_or_stored_object(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        f = self.claim_fixture()
        _, _, proposal, _, store = f
        original = SimulatedClaimStore.read
        def corrupt(this, ref):
            obj = original(this, ref)
            if obj is not None:
                # Model corruption in the readback adapter, not a trusted write.
                object.__setattr__(obj, "record", obj.record + b" ")
            return obj
        with patch.object(SimulatedClaimStore, "read", autospec=True, side_effect=corrupt):
            with self.assertRaises(ContractError):
                self.claim_attempt(f)
        obj = store.read(proposal["claim_ref"])
        self.assertIsNotNone(obj)
        self.assertEqual(obj.record, canonical(json.loads(obj.record)))
        other = store.read(proposal["claim_ref"])
        self.assertIsNot(obj, other)
        object.__setattr__(other, "commit_sha", "0"*40)
        self.assertEqual(store.read(proposal["claim_ref"]), obj)
        with self.assertRaises(ContractError):
            self.claim_attempt(f)

    def test_production_claim_detaches_pins_and_rejects_valid_but_changed_evidence(self):
        from chatgpt_exec_production_claim import SimulatedClaimStore
        p, d, proposal, observation, store = self.claim_fixture()
        pinned = deepcopy(p)
        calls = []
        def observe():
            calls.append(1)
            p["data_repository"] = "example/redirect"
            d["run_id"] = 99999
            return deepcopy(observation), deepcopy(observation)
        receipt = self.claim_attempt((p, d, proposal, observation, store), observe=observe)
        self.assertEqual(len(calls), 3)
        self.assertEqual(receipt["data_repository"], pinned["data_repository"])
        p, d, proposal, observation, _ = self.claim_fixture()
        for boundary in (2, 3):
            store = SimulatedClaimStore(p["data_repository"], p["data_repository_id"])
            calls = []
            def changed():
                calls.append(1)
                value = deepcopy(observation)
                if len(calls) == boundary:
                    value["run"]["path"] += "@refs/heads/main"
                return value, deepcopy(value)
            with self.assertRaises(ContractError):
                self.claim_attempt((p, d, proposal, observation, store), observe=changed)
            self.assertEqual(len(calls), boundary)
            if boundary == 2:
                self.assertIsNone(store.read(proposal["claim_ref"]))
            else:
                self.assertIsNotNone(store.read(proposal["claim_ref"]))
