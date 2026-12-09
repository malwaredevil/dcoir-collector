#!/usr/bin/env python3
"""Strict runner identity, credential and predecessor-output boundary."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from bind_chatgpt_exec_canary_jobs import PHASES
from chatgpt_exec_canary_rest import strict_json
from download_chatgpt_exec_canary_archive import TOKEN_PATTERN
from validate_chatgpt_exec_canary_artifacts import expected_uploads
from validate_chatgpt_exec_canary_contents import BUNDLE, HANDOFF, RESULT, SEED
from validate_chatgpt_exec_github_claim import (
    ContractError, DIGEST, canonical, full_hash, positive_id,
)
from validate_chatgpt_report_transition import require

WRITERS = ("claim", "finalize")
JOB_OUTPUTS = {
    "prepare": {"preparation"},
    "claim": {"seed_receipt", "seed_receipt_sha256", "handoff_sha256",
              "seed_id", "seed_digest", "handoff_id", "handoff_digest"},
    "execute": {"result_id", "result_digest"},
    "prepare_publication": {"publication_sha256", "bundle_id", "bundle_digest"},
}
UPLOAD_FIELDS = {
    "claim": ((SEED, "seed"), (HANDOFF, "handoff")),
    "execute": ((RESULT, "result"),),
    "prepare_publication": ((BUNDLE, "bundle"),),
}
MAX_OUTPUT = 32768
CONTEXT_FIELDS = ("repository", "repository_id", "event_name", "ref", "sha",
                  "workflow_ref", "workflow_sha", "actor_id", "run_id", "run_attempt", "job")


def numeric(value):
    require(isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,19}", value)),
            "Invalid decimal runner identity")
    result = int(value)
    require(positive_id(result), "Invalid positive runner identity")
    return result


def actual_context(env, checkout_sha):
    context = {key: env.get("GITHUB_" + key.upper()) for key in CONTEXT_FIELDS}
    for key in ("repository_id", "actor_id", "run_id", "run_attempt"):
        context[key] = numeric(context[key])
    context["checkout_sha"] = checkout_sha
    require(all(isinstance(value, str) and 0 < len(value) <= 1024
                for key, value in context.items()
                if key not in ("repository_id", "actor_id", "run_id", "run_attempt")),
            "Missing actual runner context")
    require(context["job"] in PHASES and full_hash(checkout_sha),
            "Invalid actual checkout or job")
    return context


def check_credentials(phase, env, source_token):
    require(phase in PHASES and isinstance(source_token, str)
            and bool(TOKEN_PATTERN.fullmatch(source_token)),
            "Missing or malformed source credential")
    require("DCOIR_CANARY_APP_PRIVATE_KEY" not in env,
            "App private key must never be in the runner adapter environment")
    if phase in WRITERS:
        data = env.get("CANARY_DATA_TOKEN", "")
        require(isinstance(data, str) and bool(TOKEN_PATTERN.fullmatch(data))
                and data != source_token, "Expected separate scoped data credential")
    else:
        require("CANARY_DATA_TOKEN" not in env,
                "Unprotected job must not receive the data credential")


def compact(value):
    raw = canonical(value)
    require(0 < len(raw) <= MAX_OUTPUT, "Canary job output exceeds bound")
    return raw.decode("ascii")


def json_object(value, limit=MAX_OUTPUT):
    require(isinstance(value, str) and 0 < len(value) <= limit,
            "Missing or oversized predecessor output")
    try:
        raw = value.encode("ascii")
        parsed = strict_json(raw)
        require(isinstance(parsed, dict), "Expected predecessor JSON object")
        return parsed
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ContractError("Malformed predecessor output") from None


def read_needs(phase, raw):
    require(phase in PHASES, "Unknown canary phase")
    needs = json_object(raw, 4 * MAX_OUTPUT)
    predecessors = PHASES[:PHASES.index(phase)]
    require(set(needs) == set(predecessors), "Wrong direct predecessor set")
    outputs = {}
    seen = set()
    for name in predecessors:
        job = needs[name]
        require(isinstance(job, dict) and set(job) == {"result", "outputs"}
                and job["result"] == "success", "Unsuccessful or malformed predecessor")
        out = job["outputs"]
        require(isinstance(out, dict) and set(out) == JOB_OUTPUTS[name]
                and all(isinstance(v, str) and 0 < len(v) <= MAX_OUTPUT for v in out.values()),
                "Unexpected predecessor job outputs")
        outputs[name] = out
        for _, prefix in UPLOAD_FIELDS.get(name, ()):
            identity = numeric(out[prefix+"_id"])
            require(identity not in seen and full_hash(out[prefix+"_digest"], DIGEST),
                    "Malformed or duplicate trusted upload identity")
            seen.add(identity)
        if name == "claim":
            receipt = json_object(out["seed_receipt"])
            require(full_hash(out["seed_receipt_sha256"], DIGEST)
                    and hashlib.sha256(canonical(receipt)).hexdigest() == out["seed_receipt_sha256"]
                    and full_hash(out["handoff_sha256"], DIGEST),
                    "Protected claim receipt or handoff digest mismatch")
        if name == "prepare_publication":
            require(full_hash(out["publication_sha256"], DIGEST),
                    "Missing exact publication digest")
    return outputs


def uploads_for(phase, needs):
    values = {}
    for job, fields in UPLOAD_FIELDS.items():
        if job in needs:
            for name, prefix in fields:
                out = needs[job]
                values[name] = {"id": numeric(out[prefix+"_id"]), "digest": out[prefix+"_digest"]}
    return expected_uploads(phase, values)


def emit_outputs(path, outputs):
    require(isinstance(outputs, dict) and bool(outputs), "No trusted step outputs")
    lines = []
    for key, value in outputs.items():
        require(isinstance(key, str) and bool(re.fullmatch(r"[a-z][a-z0-9_]*", key))
                and isinstance(value, str) and 0 < len(value) <= MAX_OUTPUT
                and all(32 <= ord(ch) <= 126 for ch in value),
                "Unsafe or oversized step output")
        lines.append(key+"="+value+"\n")
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "Invalid runner output file")
    with path.open("ab") as stream:
        stream.write("".join(lines).encode("ascii"))
