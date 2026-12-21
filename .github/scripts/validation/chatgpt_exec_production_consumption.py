"""Offline exact-request cleanup contract; no Git mutations, network or live authority."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from chatgpt_exec_production_compatibility import verify_wire_compatibility
from validate_chatgpt_exec_production_authority import digest, prepare_proposal, snapshot
from validate_chatgpt_report_transition import require


@dataclass(frozen=True)
class RequestLeaf:
    path: str
    blob: str
    sha256: str


@dataclass(frozen=True)
class RequestObservation:
    repository: str
    repository_id: int
    ref: str
    tip: str
    leaves: tuple[RequestLeaf, ...]


class SimulatedRequestStore:
    """Fixed in-memory fixture, with atomic removal and retained replay evidence.

    No adapter, callback, Git command, filesystem or remote mutation capability.
    A lost acknowledgement is terminal for this store, even if removal occurred.
    """

    def __init__(self, observed: RequestObservation, *, lose_ack=False):
        require(type(observed) is RequestObservation and type(observed.leaves) is tuple
                and all(type(leaf) is RequestLeaf and type(leaf.path) is str
                        and type(leaf.blob) is str and type(leaf.sha256) is str
                        for leaf in observed.leaves)
                and len({leaf.path for leaf in observed.leaves}) == len(observed.leaves)
                and type(lose_ack) is bool, "Malformed request fixture")
        self._lock = Lock()
        self._state = observed, ()
        self._lose_ack = lose_ack

    def read(self):
        with self._lock:
            return self._state

    def _consume(self, before, leaf, proof):
        with self._lock:
            require(self._state == before and not before[1],
                    "Request observation changed or already consumed")
            observed = before[0]
            remaining = tuple(item for item in observed.leaves if item != leaf)
            require(len(remaining) == len(observed.leaves) - 1, "Exact request absent")
            # This is a synthetic generation, not a Git commit or a remote ref.
            after = RequestObservation(
                observed.repository, observed.repository_id, observed.ref,
                digest([observed.tip, proof]), remaining)
            journal = (proof, "ack_unknown" if self._lose_ack else "consumed_offline")
            self._state = after, journal
            return None if self._lose_ack else self._state


def simulate_exact_cleanup(source_repo: Path, data_repo: Path, legacy_repo: Path, *,
                           request_store, **wire_inputs) -> dict:
    """Requalify the complete wire evidence before considering exact removal."""
    require(type(request_store) is SimulatedRequestStore, "Expected fixed offline request store")
    # Freeze all mutable authority inputs before using them twice.
    for key in ("policy", "dispatch", "approval_before", "approval_after", "job_pin",
                "admission", "expected_phase_receipt"):
        wire_inputs[key] = snapshot(wire_inputs[key])
    policy, dispatch = wire_inputs["policy"], wire_inputs["dispatch"]
    before = request_store.read()
    observed, journal = before
    require(not journal, "Already consumed or acknowledgement unknown; no retry")
    wire = verify_wire_compatibility(source_repo, data_repo, legacy_repo, **wire_inputs)
    proposal = prepare_proposal(source_repo, data_repo, policy=policy, dispatch=dispatch)
    require(proposal["proposal_sha256"] == wire_inputs["expected_proposal_sha256"],
            "Approved request identity changed")
    request = proposal["request"]
    leaf = RequestLeaf(request["path"], request["blob"], request["sha256"])
    require(type(observed.repository) is str and type(observed.repository_id) is int
            and type(observed.ref) is str and type(observed.tip) is str
            and (observed.repository, observed.repository_id, observed.ref, observed.tip) ==
            (policy["data_repository"], policy["data_repository_id"], policy["request_ref"],
             dispatch["request_commit"]), "Wrong or stale request route/tip")
    require(tuple(item for item in observed.leaves
                  if item.path.casefold() == leaf.path.casefold()) == (leaf,),
            "Missing, substituted or aliased exact request")
    require(request_store.read() == before, "Request observation changed during verification")
    result = {"schema": "dcoir.chatgpt_exec_offline_request_cleanup.v1",
              "request_id": dispatch["request_id"], "request_commit": dispatch["request_commit"],
              "request_path": leaf.path, "request_blob": leaf.blob,
              "claim_ref": proposal["claim_ref"], "wire_sha256": digest(wire),
              "execution_authorized": False, "live_publication_verified": False,
              "request_cleanup_authorized": False}
    if not wire["workflow_success_offline"]:
        return {**result, "cleanup_status": "retained_failure"}
    if not proposal["payload"]["options"]["cleanup_request_after_run"]:
        return {**result, "cleanup_status": "retained_disabled"}
    proof = digest([result, proposal["proposal_sha256"], observed.tip])
    receipt = request_store._consume(before, leaf, proof)
    if receipt is None:
        return {**result, "cleanup_status": "ack_unknown_no_retry"}
    after, recorded = receipt
    require(recorded == (proof, "consumed_offline")
            and request_store.read() == receipt
            and after.leaves == tuple(item for item in observed.leaves if item != leaf)
            and after.tip == digest([observed.tip, proof])
            and (after.repository, after.repository_id, after.ref) ==
            (observed.repository, observed.repository_id, observed.ref),
            "Exact cleanup readback failed; do not retry")
    return {**result, "cleanup_status": "consumed_offline", "consumption_sha256": proof}
