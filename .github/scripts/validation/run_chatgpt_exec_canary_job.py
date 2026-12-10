#!/usr/bin/env python3
"""Trusted runner adapter for the manual, fixed five-job canary workflow.

Only the reviewed workflow may supply CANARY_NEEDS from toJSON(needs).
Use actual runner identity and actual checkout, never an identity derived
from prior job outputs. The protected jobs alone receive a scoped data token.
No arbitrary script, input filename, artifact extraction or shell evaluation.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from bind_chatgpt_exec_canary_jobs import claim_for_job, read_job_binding, require_context
from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV, OS_ENV, guard_inherited_git_context
from chatgpt_exec_canary_rest import CanaryRest
from chatgpt_exec_canary_diagnostics import begin, checkpoint, end, failure_line, note_phase
from chatgpt_exec_canary_runner_context import (
    WRITERS, actual_context, check_credentials, compact, emit_outputs,
    json_object, numeric, read_needs, uploads_for,
)
from download_chatgpt_exec_canary_archive import download_verified_archive
from execute_chatgpt_exec_canary_sentinel import execute_fixed_sentinel
from finalize_chatgpt_exec_canary_publication import finalize_publication
from prepare_chatgpt_exec_canary import prepare_canary_preview
from prepare_chatgpt_exec_canary_publication import prepare_publication
from publish_chatgpt_exec_progress_seed import publish_progress_seed
from resolve_chatgpt_exec_canary_policy import require_destination_protection, resolve_canary_policy
from validate_chatgpt_exec_canary_artifacts import read_artifact_binding
from validate_chatgpt_exec_canary_publication_approval import read_publication_approval
from validate_chatgpt_exec_canary_contents import HANDOFF, exact, object_bytes
from validate_chatgpt_exec_github_claim import (
    ContractError, approval_digest, canonical, positive_id, read_approval,
)
from validate_chatgpt_report_transition import require

def run_phase(*, context, env, root, scratch, source_api, source_token,
              data_api=None, transport=None, now=None):
    """Run the exact active job and return bounded step outputs and summary."""
    phase = context["job"]
    note_phase(phase)
    checkpoint("predecessors")
    check_credentials(phase, env, source_token)
    require((phase in WRITERS and data_api is not None and transport is not None)
            or (phase not in WRITERS and data_api is None and transport is None),
            "Wrong data capability for runner phase")
    needs = read_needs(phase, env.get("CANARY_NEEDS", "{}"))
    scratch = Path(scratch)
    require(scratch.is_dir() and not scratch.is_symlink() and not any(scratch.iterdir()),
            "Expected fresh trusted runner scratch directory")
    if phase == "prepare":
        checkpoint("prepare")
        policy, report_env = resolve_canary_policy(
            context, numeric(env.get("CANARY_DATA_REPOSITORY_ID")), source_api)
        preview = prepare_canary_preview(
            policy, env.get("CANARY_REQUEST_ID"), env.get("CANARY_REQUEST_COMMIT"),
            context["run_id"], context["run_attempt"], context["checkout_sha"], source_api)
        request = preview["request"]
        read_job_binding(policy, request, context, phase, source_api)
        actual, report = resolve_canary_policy(context, policy["data_repository_id"], source_api)
        exact((actual, report), (policy, report_env), "Preparation policy changed")
        digest = preview["approval_sha256"]
        return {"preparation": compact({"policy": policy, "request": request,
                    "report_environment_id": report_env, "claim_sha256": digest})}, (
                    "Claim approval requires independent operator ruleset readback. "
                    "Run locally with the authorized ruleset administrator account:\n\n"
                    f"python .github/scripts/validation/verify_canary_destination_protection.py "
                    f"--data-repository-id {policy['data_repository_id']}\n\n"
                    "approve-chatgpt-exec sha256:"+digest+
                    " protection sha256:REPLACE_WITH_VERIFIED_DIGEST\n")

    prepared = json_object(needs["prepare"]["preparation"])
    require(set(prepared) == {"policy","request","report_environment_id","claim_sha256"},
            "Unexpected trusted preparation record")
    policy, request = prepared["policy"], prepared["request"]
    report_env = prepared["report_environment_id"]
    require_context(policy, request, phase, context, "Wrong actual runner context")
    require(prepared["claim_sha256"] == approval_digest(policy, request)
            and positive_id(report_env) and report_env != policy["environment_id"],
            "Preparation digest or environment identity mismatch")

    def read_protection():
        checkpoint("approval")
        if phase == "claim":
            return read_approval(policy, request, source_api)["protection_sha256"]
        return read_publication_approval(
            policy=policy, request=request, context=context,
            report_environment_id=report_env,
            publication_sha256=needs["prepare_publication"]["publication_sha256"],
            source_api=source_api, now=now)["publication_approval"]["protection_sha256"]

    protection = read_protection() if phase in WRITERS else None

    def refresh_policy():
        checkpoint("policy")
        actual, report = resolve_canary_policy(
            context, policy["data_repository_id"], source_api, phase=phase)
        exact((actual, report), (policy, report_env), "Prepared canary policy changed")
        if phase in WRITERS:
            require(read_protection() == protection, "Operator protection approval changed")
            checkpoint("protection")
            require_destination_protection(policy["data_repository_id"], data_api, protection)

    refresh_policy()
    if phase == "claim":
        checkpoint("claim")
        handoff = claim_for_job(policy, request, context, source_api, data_api)
        seed_dir, handoff_path = scratch/"seed", scratch/"claim-handoff.json"
        checkpoint("seed")
        receipt = publish_progress_seed(
            policy=policy, request=request, context=context, handoff=handoff,
            source_api=source_api, data_api=data_api, transport=transport,
            repo_root=Path(root), seed_dir=seed_dir, handoff_output=handoff_path)
        refresh_policy()
        checkpoint("handoff")
        digest = hashlib.sha256(canonical(handoff)).hexdigest()
        require(receipt["claim_handoff_sha256"] == digest
                and handoff_path.read_bytes() == canonical(handoff)+b"\n",
                "Claim handoff output readback mismatch")
        return {"seed_dir":str(seed_dir), "handoff_file":str(handoff_path),
                "seed_receipt":compact(receipt),
                "seed_receipt_sha256":hashlib.sha256(canonical(receipt)).hexdigest(),
                "handoff_sha256":digest}, "Initial report phases verified.\n"

    checkpoint("predecessors")
    out = needs["claim"]
    seed_receipt = json_object(out["seed_receipt"])
    handoff_digest = out["handoff_sha256"]
    uploads = uploads_for(phase, needs)
    if phase == "execute":
        checkpoint("handoff")
        def evidence():
            return read_artifact_binding(policy, request, context, uploads, source_api, now=now)
        bound = evidence()
        members = download_verified_archive(bound["artifacts"][HANDOFF],
                                            request["request_id"], source_token)
        handoff = object_bytes(members["claim-handoff.json"], compact=True)
        require(hashlib.sha256(canonical(handoff)).hexdigest() == handoff_digest,
                "Claim handoff differs from protected output digest")
        exact(evidence(), bound, "Artifact evidence changed during handoff acquisition")
        refresh_policy()
        result_dir = scratch/"execution"
        checkpoint("execution")
        result = execute_fixed_sentinel(policy=policy, request=request, context=context,
                    handoff=handoff, expected_handoff_sha256=handoff_digest,
                    source_api=source_api, output_dir=result_dir)
        exact(evidence(), bound, "Artifact evidence changed during sentinel execution")
        refresh_policy()
        return {"result_dir":str(result_dir)}, "Fixed sentinel recorded: "+result["result"]+".\n"

    kwargs = dict(policy=policy, request=request, context=context,
                  report_environment_id=report_env, expected_uploads=uploads,
                  seed_receipt=seed_receipt,
                  expected_seed_receipt_sha256=out["seed_receipt_sha256"],
                  expected_handoff_sha256=handoff_digest, source_api=source_api,
                  source_token=source_token, now=now)
    if phase == "prepare_publication":
        checkpoint("publication_prepare")
        bundle_dir = scratch/"publication"
        value = prepare_publication(**kwargs, output_dir=bundle_dir)
        return {"bundle_dir":str(bundle_dir), "publication_sha256":value["publication_sha256"]}, (
                "Publication approval required after repeating the independent ruleset readback. "
                "Run locally with the authorized ruleset administrator account:\n\n"
                f"python .github/scripts/validation/verify_canary_destination_protection.py "
                f"--data-repository-id {policy['data_repository_id']}\n\n"
                "Approve only if the independently verified protection digest is unchanged:\n\n"
                +value["approval_comment"]+"\n")

    checkpoint("publication_finalize")
    value = finalize_publication(**kwargs, data_api=data_api, transport=transport,
                publication_sha256=needs["prepare_publication"]["publication_sha256"])
    refresh_policy()
    return {"publication_status":value["publication_status"],
            "sentinel_result":value["execution_result"]["result"],
            "remote_head_sha":value["remote_head_sha"]}, (
            "Terminal report publication verified; sentinel result: "
            +value["execution_result"]["result"]+".\n")


def main():
    trace = begin()
    try:
        env = os.environ
        note_phase(env.get("GITHUB_JOB"))
        require(env.get("RUNNER_ENVIRONMENT") == "github-hosted" and env.get("RUNNER_OS") == "Linux",
                "Expected GitHub-hosted Linux runner")
        root = Path(__file__).resolve().parents[3]
        require(Path(env["GITHUB_WORKSPACE"]).resolve() == root,
                "Unexpected checked-out source workspace")
        guard_inherited_git_context()
        git_env = {key:value for key,value in env.items() if key.upper() in OS_ENV}
        git_env.update(LOCAL_CONFIG_ENV)
        sha = subprocess.run(["git","--no-replace-objects","-C",str(root),"rev-parse","--verify","HEAD"],
                    env=git_env, capture_output=True, check=True, timeout=15).stdout.decode("ascii").strip()
        context = actual_context(env, sha)
        phase = context["job"]
        note_phase(phase)
        checkpoint("credentials")
        token = env.get("GITHUB_TOKEN", "")
        check_credentials(phase, env, token)
        os.environ.update(LOCAL_CONFIG_ENV)
        source = CanaryRest("source", token)
        scratch = Path(tempfile.mkdtemp(prefix="chatgpt-canary-", dir=env["RUNNER_TEMP"]))
        kwargs = dict(context=context,env=env,root=root,scratch=scratch,
                      source_api=source,source_token=token)
        if phase in WRITERS:
            checkpoint("predecessors")
            prepared = json_object(read_needs(phase,env["CANARY_NEEDS"])["prepare"]["preparation"])
            data = env["CANARY_DATA_TOKEN"]
            checkpoint("transport_setup")
            with CanaryReportGit(prepared["policy"]["data_repository_id"],data) as transport:
                outputs, summary = run_phase(**kwargs,transport=transport,
                    data_api=CanaryRest("claim" if phase=="claim" else "data_read",data))
        else:
            outputs,summary = run_phase(**kwargs)
        checkpoint("outputs")
        summary_path = Path(env["GITHUB_STEP_SUMMARY"])
        require(summary_path.is_file() and not summary_path.is_symlink(), "Invalid runner summary file")
        with summary_path.open("ab") as stream:
            stream.write(summary.encode("ascii"))
        emit_outputs(env["GITHUB_OUTPUT"],outputs)
        # A reportable sentinel failure must still be visible as a failed
        # canary run after the terminal report was independently verified.
        return 1 if outputs.get("sentinel_result") == "failure" else 0
    except (ContractError, KeyError, TypeError, ValueError, OSError, RecursionError,
            subprocess.SubprocessError) as error:
        print(failure_line(error), file=sys.stderr)
        print("Canary job rejected; reconcile any durable claim/report without re-executing.",
              file=sys.stderr)
        return 1
    finally:
        end(trace)


if __name__ == "__main__":
    raise SystemExit(main())
