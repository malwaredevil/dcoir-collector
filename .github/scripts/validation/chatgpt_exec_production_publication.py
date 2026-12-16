"""Fixture-only report simulation; no network, credentials, execution, Git writes or cleanup."""
from __future__ import annotations

import hashlib
from pathlib import Path
from threading import Lock

from chatgpt_exec_production_admission import RECEIPT_SCHEMA, expected_job
from chatgpt_exec_production_claim import (
    ClaimObject, SimulatedClaimStore, claim_fields, exact_tuple, object_for_binding,
)
from validate_chatgpt_exec_github_claim import ContractError, DIGEST, canonical, positive_id
from validate_chatgpt_exec_production_authority import (
    digest, exact, snapshot, verify_approval_evidence,
)
from validate_chatgpt_report_candidate import TARGET_REF
from validate_chatgpt_report_transition import (
    FINAL, HISTORY, MARKER, PHASES, REPORT, json_object, require,
)

ZERO = "0"*64
MAX_ADVANCES = 128
SCHEMA = "dcoir.chatgpt_exec_production_report_simulation.v1"


class PublicationConflict(ContractError):
    """Known refusal before mutation; never a successful publication."""


def hash_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def is_digest(value) -> bool:
    return type(value) is str and DIGEST.fullmatch(value) is not None


def bundle_for(records: tuple) -> bytes:
    """Canonical direct-leaf fixture bundle; no caller-provided report text."""
    row = json_object(records[-1])
    history = b"\n".join(records) + b"\n"
    report = ("## Result\n"
              + "\n".join(f"- {key}: {row[key]}" for key in ("phase", "result", "exit_code"))
              + "\n## Report routing\n"
              + "- binding_sha256: " + digest(row["binding"]) + "\n")
    files = {HISTORY: history.decode("ascii"), MARKER: canonical(row).decode("ascii"),
             REPORT: report}
    if row["phase"] == PHASES[-1]:
        files[FINAL] = canonical(row).decode("ascii")
    return canonical(files)


def row_for(binding: dict, phase: str, code, artifact) -> dict:
    require(type(phase) is str and phase in PHASES, "Unknown report phase")
    if phase in PHASES[:2]:
        require(code is None and artifact is None, "Early phase cannot carry terminal outcome")
        result = "running"
    else:
        require(type(code) is int and -2**31 <= code < 2**31,
                "Terminal phase requires a bounded integer exit code")
        require(artifact is None or is_digest(artifact), "Invalid artifact digest")
        result = "success" if code == 0 else "failure"
    return {"schema": SCHEMA, "binding": binding, "phase": phase,
            "result": result, "exit_code": code, "artifact_sha256": artifact}


def commit_for(parent: str, scope: str, bundle: bytes) -> str:
    """A synthetic ref-chain identity, emphatically not a Git commit SHA."""
    return digest([parent, scope, hash_bytes(bundle)])


def receipt_for(entry: tuple, rows: tuple) -> dict:
    parent, commit, record, bundle = entry
    row = json_object(record)
    return {
        "schema": SCHEMA, "phase": row["phase"], "result": row["result"],
        "exit_code": row["exit_code"], "artifact_sha256": row["artifact_sha256"],
        "binding_sha256": digest(row["binding"]), "parent_sha256": parent,
        "commit_sha256": commit, "bundle_sha256": hash_bytes(bundle),
        "history_sha256": hash_bytes(b"\n".join(rows) + b"\n"),
        "publication_status": "phase_verified_offline",
        "execution_authorized": False, "live_publication_verified": False,
        "request_cleanup_authorized": False,
    }


class SimulatedReportStore:
    """Fixed-route append-only fixture; unrelated advances use a distinct namespace."""

    def __init__(self, repository: str, repository_id: int):
        self._route = (*SimulatedClaimStore(repository, repository_id).route, TARGET_REF)
        self._tips = [ZERO]
        self._entries: dict[str, tuple] = {}
        self._qualified: dict[str, int] = {}
        self._uncertain: set[str] = set()
        self._lock = Lock()

    @property
    def route(self) -> tuple:
        return self._route

    def advance_unrelated_fixture(self, content_sha256: str) -> str:
        """Model unrelated fixture ref advancement."""
        require(is_digest(content_sha256), "Invalid unrelated fixture digest")
        with self._lock:
            tip = digest([self._tips[-1], "unrelated-fixture", content_sha256])
            self._tips.append(tip)
            return tip

    def read(self, scope: str) -> tuple:
        """Independent immutable observation of tip, complete scope and qualification."""
        SimulatedClaimStore._check_ref(scope)
        with self._lock:
            if scope in self._uncertain:
                raise PublicationConflict("Unknown report outcome; reconcile without retry")
            return self._tips[-1], self._entries.get(scope, ()), self._qualified.get(scope, 0)

    def read_ancestry(self, scope: str) -> tuple:
        """Independent bounded observation of the append-only simulated ref."""
        with self._lock:
            entries = self._entries.get(scope, ())
            if not entries:
                return tuple(self._tips[-MAX_ADVANCES-1:])
            try:
                start = self._tips.index(entries[0][0])
            except ValueError:
                return ()
            if len(self._tips) - start > (MAX_ADVANCES+1)*(len(PHASES)+1):
                return ()
            return tuple(self._tips[start:])

    def _append(self, scope: str, observed_tip: str, prior: tuple, record: bytes,
                bundle: bytes) -> tuple:
        with self._lock:
            current = self._entries.get(scope, ())
            if (scope in self._uncertain or current != prior
                    or self._qualified.get(scope, 0) != len(current)
                    or observed_tip not in self._tips[-MAX_ADVANCES-1:]):
                raise PublicationConflict("Report scope changed or ref ancestry not qualified")
            parent = self._tips[-1]
            commit = commit_for(parent, scope, bundle)
            entry = (parent, commit, record, bundle)
            self._entries[scope] = (*current, entry)
            self._tips.append(commit)
            return ("appended_offline", scope, parent, commit)

    def _mark_qualified(self, scope: str, entries: tuple) -> None:
        with self._lock:
            require(scope not in self._uncertain and self._entries.get(scope) == entries
                    and self._qualified.get(scope, 0) == len(entries)-1,
                    "Publication qualification state mismatch")
            self._qualified[scope] = len(entries)

    def _quarantine(self, scope: str) -> None:
        with self._lock:
            self._uncertain.add(scope)


def qualify_binding(source_repo: Path, data_repo: Path, *, policy, dispatch,
                    expected_proposal_sha256, approval_before, approval_after,
                    job_pin, admission, claim_store, report_store) -> tuple:
    """Reconstruct approved immutable inputs and match actual qualified admission."""
    policy, dispatch, job_pin, admission = map(snapshot, (policy, dispatch, job_pin, admission))
    approval_before, approval_after = map(snapshot, (approval_before, approval_after))
    binding = verify_approval_evidence(
        source_repo, data_repo, policy=policy, dispatch=dispatch,
        expected_proposal_sha256=expected_proposal_sha256,
        before=approval_before, after=approval_after)
    exact(job_pin, {"job_id", "runner_id"}, "Malformed independently pinned job")
    require(all(positive_id(job_pin[key]) for key in job_pin), "Invalid fixture job identity")
    obj = object_for_binding(policy, binding)
    job = expected_job(policy, dispatch, binding, obj, job_pin)
    job_digest = digest(job)
    expected = {"schema": RECEIPT_SCHEMA, "result": "admitted_offline_simulation",
                "execution_authorized": False, **job_pin, "job_observation_sha256": job_digest,
                "claim_ref": obj.ref, "claim_commit": obj.commit_sha,
                "proposal_sha256": binding["proposal_sha256"]}
    require(canonical(admission) == canonical(expected), "Admission receipt binding mismatch")
    route = (policy["data_repository"], policy["data_repository_id"])
    require(type(claim_store) is SimulatedClaimStore and exact_tuple(claim_store.route, route)
            and type(report_store) is SimulatedReportStore
            and exact_tuple(report_store.route, (*route, policy["report_ref"])),
            "Wrong independently pinned report or claim route")
    require(exact_tuple(claim_store.read_qualified_admission(ClaimObject(*claim_fields(obj))),
                        ("admitted_offline", obj.ref, obj.commit_sha, job_digest)),
            "Missing exact qualified simulated admission")
    report_binding = {"request_id": dispatch["request_id"], "request_commit": dispatch["request_commit"],
                      "source_sha": policy["source_sha"], "source_repository_id": policy["source_repository_id"],
                      "run_id": dispatch["run_id"], "run_attempt": dispatch["run_attempt"],
                      "workflow_id": policy["workflow_id"], "workflow_blob": policy["workflow_blob"],
                      "data_repository": route[0], "data_repository_id": route[1], "report_ref": policy["report_ref"],
                      "approval_binding_sha256": digest(binding), "admission_sha256": digest(expected),
                      "claim_ref": obj.ref, "claim_commit": obj.commit_sha}
    return report_binding, obj.ref


def validate_readback(observation, binding: dict, scope: str) -> tuple:
    """Recompute every immutable scope entry."""
    require(type(observation) is tuple and len(observation) == 3, "Malformed report readback")
    tip, entries, qualified = observation
    require(is_digest(tip) and type(entries) is tuple and len(entries) <= len(PHASES)
            and type(qualified) is int and 0 <= qualified <= len(entries),
            "Malformed report snapshot")
    records = ()
    previous = None
    for i, entry in enumerate(entries):
        require(type(entry) is tuple and len(entry) == 4, "Malformed report entry")
        parent, commit, record, bundle = entry
        require(is_digest(parent) and is_digest(commit) and type(record) is bytes
                and len(record) <= 8192 and type(bundle) is bytes and len(bundle) <= 65536,
                "Malformed immutable report bytes or identity")
        row = json_object(record)
        expected = row_for(binding, PHASES[i], row.get("exit_code"), row.get("artifact_sha256"))
        require(record == canonical(expected), "Report binding, order, or canonical bytes mismatch")
        if i == 3:
            require(all(row[key] == previous[key] for key in ("result", "exit_code", "artifact_sha256")),
                    "Final outcome differs from finished harness")
        records += (record,)
        require(bundle == bundle_for(records) and commit == commit_for(parent, scope, bundle),
                "Report bundle or synthetic commit digest mismatch")
        previous = row
    return tip, entries, qualified, records


def check_lineage(store: SimulatedReportStore, scope: str, tip: str, entries: tuple) -> None:
    chain = store.read_ancestry(scope)
    require(type(chain) is tuple and 0 < len(chain) <= (MAX_ADVANCES+1)*(len(entries)+1)
            and all(is_digest(item) for item in chain)
            and len(set(chain)) == len(chain) and chain[-1] == tip,
            "Missing or inconsistent simulated ref ancestry")
    last = -1
    for parent, commit, _, _ in entries:
        require(parent in chain, "Scope parent outside observed ancestry")
        index = chain.index(parent)
        require(index > last and index-last-1 <= MAX_ADVANCES
                and index+1 < len(chain) and chain[index+1] == commit,
                "Report entry absent from ordered ref ancestry")
        last = index
    require(len(chain)-1-(last+1 if entries else 0) <= MAX_ADVANCES,
            "Report tip outside bounded ref ancestry")


def publish_phase(source_repo: Path, data_repo: Path, *, phase, exit_code, artifact_sha256,
                  **inputs) -> dict:
    """Publish exactly one fixture phase; uncertain acknowledgement is terminal."""
    binding, scope = qualify_binding(source_repo, data_repo, **inputs)
    store = inputs["report_store"]
    observed, entries, qualified, records = validate_readback(store.read(scope), binding, scope)
    check_lineage(store, scope, observed, entries)
    require(type(phase) is str and qualified == len(entries) and qualified < len(PHASES)
            and phase == PHASES[qualified],
            "Required previous phase is absent, unqualified or already consumed")
    row = row_for(binding, phase, exit_code, artifact_sha256)
    if qualified == 3:
        previous = json_object(records[-1])
        require(all(row[key] == previous[key] for key in ("result", "exit_code", "artifact_sha256")),
                "Final outcome differs from finished harness")
    record = canonical(row)
    bundle = bundle_for((*records, record))
    try:
        ack = store._append(scope, observed, entries, record, bundle)
    except PublicationConflict:
        raise
    except Exception:
        store._quarantine(scope)
        raise ContractError("Unknown offline publication outcome; reconcile without retry") from None
    try:
        tip, current, count, actual_records = validate_readback(store.read(scope), binding, scope)
        check_lineage(store, scope, tip, current)
        require(count == qualified and current[:-1] == entries and len(current) == qualified+1
                and exact_tuple(current[-1][2:], (record, bundle))
                and exact_tuple(ack, ("appended_offline", scope, *current[-1][:2])),
                "Missing or mismatched publication acknowledgement/readback")
        require(exact_tuple(store.route, (binding["data_repository"], binding["data_repository_id"],
                                           binding["report_ref"])), "Report route changed")
        store._mark_qualified(scope, current)
    except Exception:
        store._quarantine(scope)
        raise ContractError("Unqualified offline publication outcome; reconcile without retry") from None
    return receipt_for(current[-1], actual_records)


def verify_final(source_repo: Path, data_repo: Path, *, expected_receipt, **inputs) -> dict:
    """Separate consumer readback, not harness completion."""
    expected_receipt = snapshot(expected_receipt)
    binding, scope = qualify_binding(source_repo, data_repo, **inputs)
    store = inputs["report_store"]
    tip, entries, qualified, records = validate_readback(store.read(scope), binding, scope)
    check_lineage(store, scope, tip, entries)
    require(qualified == len(entries) == len(PHASES), "Final report not qualified")
    receipt = receipt_for(entries[-1], records)
    require(canonical(receipt) == canonical(expected_receipt), "Final receipt mismatch")
    return {**receipt, "publication_status": "final_verified_offline"}
