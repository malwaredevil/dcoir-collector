"""Offline-only production single-consumption claim transition.

The store is an in-process atomic simulation, not a GitHub client, a
persistent ledger, an execution authority, or a job-admission mechanism.
Only fixture observations and independently pinned policy/dispatch are
accepted by the existing immutable proposal/approval validator.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from threading import Lock

from prepare_chatgpt_exec_canary import DATA_REPOSITORY as CANARY_DATA_REPOSITORY
from validate_chatgpt_exec_github_claim import (
    CLAIM_PREFIX, ContractError, REPOSITORY_NAME, SOURCE_REPOSITORY,
    SOURCE_REPOSITORY_ID, canonical, git_oid, positive_id,
)
from validate_chatgpt_exec_production_authority import (
    digest, snapshot, validate_dispatch, validate_policy, verify_approval_evidence,
)
from validate_chatgpt_report_transition import require

RECORD_SCHEMA = "dcoir.chatgpt_exec_production_claim_record.v1"
RECEIPT_SCHEMA = "dcoir.chatgpt_exec_production_claim_simulation.v1"


class ClaimConflict(ContractError):
    """The simulated store already consumed or quarantined the claim key."""


@dataclass(frozen=True)
class ClaimObject:
    repository: str
    repository_id: int
    ref: str
    record: bytes
    blob_sha: str
    tree_sha: str
    commit_sha: str

    def acknowledgement(self) -> tuple:
        return ("created_offline", self.repository, self.repository_id,
                self.ref, self.commit_sha)


def object_for_binding(policy: dict, binding: dict) -> ClaimObject:
    """Derive data-only root object identities, without writing Git objects."""
    record = canonical({
        "schema": RECORD_SCHEMA,
        "evidence_class": "offline_atomic_store_simulation",
        "data_repository": policy["data_repository"],
        "approval": binding,
        "execution_authorized": False,
    })
    blob = git_oid("blob", record)
    tree = git_oid("tree", b"100644 claim.json\0" + bytes.fromhex(blob))
    # Fixed synthetic metadata, not a claimed approval/creation timestamp.
    commit = ("tree " + tree + "\n"
              "author Offline Fixture <fixture@example.invalid> 0 +0000\n"
              "committer Offline Fixture <fixture@example.invalid> 0 +0000\n"
              "\nOffline production Exec claim\n").encode("ascii")
    return ClaimObject(policy["data_repository"], policy["data_repository_id"],
                       binding["claim_ref"], record, blob, tree,
                       git_oid("commit", commit))


def exact_tuple(actual: object, expected: tuple) -> bool:
    return (type(actual) is tuple and len(actual) == len(expected)
            and all(type(a) is type(b) and a == b
                    for a, b in zip(actual, expected)))


def claim_fields(obj: ClaimObject) -> tuple:
    return (obj.repository, obj.repository_id, obj.ref, obj.record,
            obj.blob_sha, obj.tree_sha, obj.commit_sha)


def exact_object(actual: object, expected: ClaimObject) -> bool:
    return (type(actual) is ClaimObject
            and exact_tuple(claim_fields(actual), claim_fields(expected)))


class SimulatedClaimStore:
    """Thread-safe, fixed-route, in-memory fixture store.

    No persistence, network transport, credential or reset/delete method.
    The lock represents a single atomic server-side create-if-absent
    operation only for this simulation instance.
    """

    def __init__(self, repository: str, repository_id: int):
        require(type(repository) is str and REPOSITORY_NAME.fullmatch(repository)
                and repository not in (SOURCE_REPOSITORY, CANARY_DATA_REPOSITORY)
                and positive_id(repository_id) and repository_id != SOURCE_REPOSITORY_ID,
                "Invalid independently pinned simulated claim store")
        self._route = (repository, repository_id)
        self._records: dict[str, tuple] = {}
        self._uncertain: set[str] = set()
        self._qualified: set[str] = set()
        self._admitted: dict[str, str] = {}
        self._qualified_admissions: set[str] = set()
        self._lock = Lock()

    @property
    def route(self) -> tuple:
        return self._route

    @staticmethod
    def _check_ref(ref: str) -> None:
        require(type(ref) is str
                and re.fullmatch(re.escape(CLAIM_PREFIX) + r"[0-9a-f]{64}", ref),
                "Malformed simulated claim reference")

    def read(self, ref: str) -> ClaimObject | None:
        """Separate readback of immutable fixture object; not authorization."""
        self._check_ref(ref)
        with self._lock:
            if ref in self._records:
                return ClaimObject(*self._records[ref])
            if ref in self._uncertain:
                raise ClaimConflict("Unknown prior claim outcome; reconcile")
            return None

    def _create(self, obj: ClaimObject) -> tuple:
        self._check_ref(obj.ref)
        with self._lock:
            require(type(obj) is ClaimObject
                    and exact_tuple((obj.repository, obj.repository_id), self.route),
                    "Simulated store route mismatch")
            if obj.ref in self._records or obj.ref in self._uncertain:
                raise ClaimConflict("Claim already consumed or outcome unknown")
            self._records[obj.ref] = claim_fields(obj)
            return obj.acknowledgement()

    def _mark_qualified(self, obj: ClaimObject) -> None:
        """Record successful claim qualification only after separate readback."""
        with self._lock:
            require(obj.ref not in self._uncertain
                    and obj.ref not in self._qualified
                    and exact_tuple(self._records.get(obj.ref), claim_fields(obj)),
                    "Simulated claim qualification state mismatch")
            self._qualified.add(obj.ref)

    def _consume_admission(self, obj: ClaimObject, job_digest: str) -> tuple:
        """Consume one admission against a qualified, non-quarantined claim."""
        with self._lock:
            if (obj.ref in self._uncertain or obj.ref not in self._qualified
                    or obj.ref in self._admitted):
                raise ClaimConflict("Claim not eligible for a fresh offline admission")
            require(exact_tuple((obj.repository, obj.repository_id), self.route)
                    and exact_tuple(self._records.get(obj.ref), claim_fields(obj)),
                    "Admission claim state mismatch")
            self._admitted[obj.ref] = job_digest
            return ("admitted_offline", obj.ref, obj.commit_sha, job_digest)

    def _read_admission(self, obj: ClaimObject) -> tuple | None:
        """Separate fixture readback, requiring the exact qualified record."""
        with self._lock:
            if (obj.ref in self._uncertain or obj.ref not in self._qualified
                    or obj.ref not in self._admitted):
                return None
            require(exact_tuple((obj.repository, obj.repository_id), self.route)
                    and exact_tuple(self._records.get(obj.ref), claim_fields(obj)),
                    "Admission readback claim mismatch")
            return ("admitted_offline", obj.ref, obj.commit_sha, self._admitted[obj.ref])

    def _mark_admission_qualified(self, obj: ClaimObject, job_digest: str) -> None:
        """Only a completed admission acknowledgement/readback releases report fixtures."""
        with self._lock:
            require(obj.ref not in self._uncertain and obj.ref in self._qualified
                    and obj.ref not in self._qualified_admissions
                    and self._admitted.get(obj.ref) == job_digest
                    and exact_tuple(self._records.get(obj.ref), claim_fields(obj)),
                    "Simulated admission qualification state mismatch")
            self._qualified_admissions.add(obj.ref)

    def read_qualified_admission(self, obj: ClaimObject) -> tuple | None:
        """Report-side readback excludes visible but unqualified admissions."""
        with self._lock:
            if obj.ref in self._uncertain or obj.ref not in self._qualified_admissions:
                return None
            require(obj.ref in self._qualified
                    and exact_tuple((obj.repository, obj.repository_id), self.route)
                    and exact_tuple(self._records.get(obj.ref), claim_fields(obj)),
                    "Qualified admission claim mismatch")
            return ("admitted_offline", obj.ref, obj.commit_sha, self._admitted[obj.ref])

    def _quarantine(self, ref: str) -> None:
        self._check_ref(ref)
        with self._lock:
            self._uncertain.add(ref)


def simulate_claim_once(source_repo: Path, data_repo: Path, *,
                        policy: dict, dispatch: dict, expected_proposal_sha256: str,
                        observe, store: SimulatedClaimStore) -> dict:
    """Qualify one atomic claim transition against explicitly offline evidence.

    Each observe() call supplies a fresh fixture pair. Recompute immutable
    proposal and protected approval binding before absence, immediately
    before create, and after independent readback. The caller must supply
    independently trusted pins and observations; repeated fixture reads
    are not proof of actual freshness or absence of intervening changes.
    """
    policy, dispatch = snapshot(policy), snapshot(dispatch)
    validate_policy(policy)
    validate_dispatch(policy, dispatch)
    route = (policy["data_repository"], policy["data_repository_id"])
    require(type(store) is SimulatedClaimStore and exact_tuple(store.route, route),
            "Only the independently pinned simulated claim store is supported")

    def fresh_binding():
        try:
            pair = observe()
            require(type(pair) is tuple and len(pair) == 2,
                    "Expected independent before/after fixture observations")
            return verify_approval_evidence(
                source_repo, data_repo, policy=policy, dispatch=dispatch,
                expected_proposal_sha256=expected_proposal_sha256,
                before=pair[0], after=pair[1])
        except Exception:
            raise ContractError("Offline approval evidence unavailable or changed") from None

    binding = fresh_binding()
    obj = object_for_binding(policy, binding)
    require(store.read(obj.ref) is None, "Claim already exists; no re-admission")
    require(canonical(fresh_binding()) == canonical(binding)
            and exact_tuple(store.route, route), "Claim evidence changed before create")
    try:
        # Exactly one attempted create. Never interpret an existing identical
        # object or an ambiguous acknowledgement as a fresh successful create.
        acknowledgement = store._create(ClaimObject(*claim_fields(obj)))
    except ClaimConflict:
        raise
    except Exception:
        store._quarantine(obj.ref)
        raise ContractError("Unknown simulated claim outcome; reconcile without retry") from None

    try:
        require(exact_tuple(acknowledgement, obj.acknowledgement()),
                "Missing or mismatched fresh-create acknowledgement")
        require(exact_object(store.read(obj.ref), obj),
                "Simulated claim readback mismatch")
        require(canonical(fresh_binding()) == canonical(binding)
                and exact_tuple(store.route, route), "Claim evidence changed after create")
        store._mark_qualified(ClaimObject(*claim_fields(obj)))
    except Exception:
        # Preserve a possibly consumed claim. Quarantine also prevents retry
        # in this fixture store if an attempted create left no visible record.
        store._quarantine(obj.ref)
        raise ContractError("Unqualified simulated claim outcome; reconcile without retry") from None

    return claim_receipt(binding, obj)


def claim_receipt(binding: dict, obj: ClaimObject) -> dict:
    """Canonical offline receipt; reconstruction alone is not qualification."""
    return {
        "schema": RECEIPT_SCHEMA,
        "result": "claimed_offline_simulation",
        "execution_authorized": False,
        "data_repository": obj.repository,
        "data_repository_id": obj.repository_id,
        "claim_ref": obj.ref,
        "claim_blob": obj.blob_sha,
        "claim_tree": obj.tree_sha,
        "claim_commit": obj.commit_sha,
        "claim_record_sha256": hashlib.sha256(obj.record).hexdigest(),
        "proposal_sha256": binding["proposal_sha256"],
        "approval_binding_sha256": digest(binding),
    }
