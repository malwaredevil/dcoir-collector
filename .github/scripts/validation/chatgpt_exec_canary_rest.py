#!/usr/bin/env python3
"""Narrow GitHub API transport for the isolated #642 claim canary.

No credential acquisition, redirects, proxy selection, automatic retries, or
ref update/delete. Caller supplies a trusted, correctly scoped token. The
server-side App installation and protected rulesets remain separate gates.
"""
from __future__ import annotations

import base64
import http.client
import json
import math
import re
import ssl

from prepare_chatgpt_exec_canary import DATA_REPOSITORY
from validate_chatgpt_exec_github_claim import (
    CANARY_CLAIM_SCHEMA, CLAIM_PREFIX, DIGEST, SOURCE_REPOSITORY, SOURCE_REPOSITORY_ID, ContractError,
    canonical, full_hash, positive_id, same_id, segment_ok,
)
from validate_chatgpt_report_transition import require
from chatgpt_exec_canary_diagnostics import note_rest, note_status

SOURCE = "/repos/" + SOURCE_REPOSITORY
DATA = "/repos/" + DATA_REPOSITORY
MAX_RESPONSE = 2 * 1024 * 1024
MAX_REQUEST = 8192
CLAIM_RECORD_KEYS = {
    "schema", "approval_sha256", "protection_sha256", "source_repository_id", "data_repository_id",
    "request_id", "run_id", "run_attempt", "reviewer_id", "environment_id",
}
SOURCE_READ = re.compile(re.escape(SOURCE) +
    r"(?:/actions/runs/[1-9][0-9]{0,19}(?:/approvals|/attempts/1/jobs\?per_page=100|/artifacts\?per_page=100)?"
    r"|/environments/(?:chatgpt-claim-canary|chatgpt-report-canary)"
    r"|/branches/main"
    r"|/contents/\.github/workflows/manual-chatgpt-exec-claim-canary\.yml\?ref=[0-9a-f]{40}"
    r"|/actions/workflows/manual-chatgpt-exec-claim-canary\.yml)\Z")
DATA_READ = re.compile(re.escape(DATA) +
    r"(?:/branches/chatgpt-reports"
    r"|/rulesets(?:\?includes_parents=true&per_page=100|/[1-9][0-9]{0,19})"
    r"|/git/(?:ref/heads/chatgpt-requests|ref/tags/chatgpt-exec-claims/[0-9a-f]{64}"
    r"|(?:commits|blobs)/[0-9a-f]{40}|trees/[0-9a-f]{40}(?:\?recursive=1)?))?\Z")


def _read_endpoint_class(path: str) -> str:
    """Diagnostic labels only; caller has already enforced the read allowlist."""
    if path.startswith(SOURCE + "/actions/runs/"):
        if path.endswith("/approvals"):
            return "source_approvals"
        if path.endswith("/attempts/1/jobs?per_page=100"):
            return "source_jobs"
        if path.endswith("/artifacts?per_page=100"):
            return "source_artifacts"
        return "source_run"
    if path.startswith(SOURCE + "/environments/"):
        return "source_environment"
    if path == SOURCE + "/branches/main":
        return "source_main"
    if path.startswith(SOURCE + "/actions/workflows/"):
        return "source_workflow"
    if path.startswith(SOURCE + "/contents/"):
        return "source_workflow_content"
    if path == DATA:
        return "data_repository"
    if path == DATA + "/branches/chatgpt-reports":
        return "data_report_branch"
    if path == DATA + "/rulesets?includes_parents=true&per_page=100":
        return "data_rulesets"
    if path.startswith(DATA + "/rulesets/"):
        return "data_ruleset"
    if path == DATA + "/git/ref/heads/chatgpt-requests":
        return "data_request_ref"
    if path.startswith(DATA + "/git/ref/tags/chatgpt-exec-claims/"):
        return "data_claim_ref"
    for component, label in (("blobs", "data_blob"), ("trees", "data_tree"),
                             ("commits", "data_commit")):
        if path.startswith(DATA + "/git/" + component + "/"):
            return label
    return "unknown"


_CREATE_ENDPOINTS = {
    DATA + "/git/blobs": "data_create_blob",
    DATA + "/git/trees": "data_create_tree",
    DATA + "/git/commits": "data_create_commit",
    DATA + "/git/refs": "data_create_ref",
}


def strict_json(raw: bytes) -> object:
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate REST JSON key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ContractError("Invalid REST JSON constant")

    def finite_float(text):
        value = float(text)
        require(math.isfinite(value), "Nonfinite REST JSON number")
        return value

    value = json.loads(raw.decode("utf-8", errors="strict"),
                       object_pairs_hook=pairs, parse_constant=invalid_constant,
                       parse_float=finite_float)
    require(isinstance(value, (dict, list)), "REST JSON must be an object or array")
    return value


def claim_blob(body: dict) -> None:
    require(set(body) == {"content", "encoding"} and body["encoding"] == "base64"
            and isinstance(body["content"], str) and len(body["content"]) <= MAX_REQUEST,
            "Invalid claim blob request")
    try:
        raw = base64.b64decode(body["content"], validate=True)
        value = strict_json(raw)
        require(isinstance(value, dict) and set(value) == CLAIM_RECORD_KEYS
                and value["schema"] == CANARY_CLAIM_SCHEMA
                and full_hash(value["approval_sha256"], DIGEST)
                and full_hash(value["protection_sha256"], DIGEST)
                and same_id(value["source_repository_id"], SOURCE_REPOSITORY_ID)
                and same_id(value["run_attempt"], 1)
                and isinstance(value["request_id"], str) and segment_ok(value["request_id"])
                and all(positive_id(value[k]) for k in (
                    "data_repository_id", "run_id", "reviewer_id", "environment_id"))
                and value["data_repository_id"] != SOURCE_REPOSITORY_ID
                and canonical(value) == raw
                and base64.b64encode(raw).decode("ascii") == body["content"],
                "Claim blob must be the canonical receipt")
    except Exception:
        raise ContractError("Invalid canonical claim blob") from None


def validate_post(path: str, body: object) -> None:
    require(isinstance(body, dict), "Missing claim mutation body")
    if path == DATA + "/git/blobs":
        claim_blob(body)
    elif path == DATA + "/git/trees":
        require(set(body) == {"tree"} and isinstance(body["tree"], list)
                and len(body["tree"]) == 1, "Invalid claim tree request")
        entry = body["tree"][0]
        require(isinstance(entry, dict) and set(entry) == {"path", "mode", "type", "sha"}
                and entry["path"] == "claim.json" and entry["mode"] == "100644"
                and entry["type"] == "blob" and full_hash(entry["sha"]),
                "Claim tree must contain only the canonical receipt")
    elif path == DATA + "/git/commits":
        require(set(body) == {"message", "tree", "parents"}
                and body["message"] == "ChatGPT Exec claim" and body["parents"] == []
                and full_hash(body["tree"]), "Invalid root claim commit request")
    elif path == DATA + "/git/refs":
        ref = body.get("ref")
        require(set(body) == {"ref", "sha"} and isinstance(ref, str)
                and ref.startswith(CLAIM_PREFIX)
                and full_hash(ref[len(CLAIM_PREFIX):], DIGEST)
                and full_hash(body["sha"]), "Claim creation outside the fixed namespace")
    else:
        raise ContractError("REST mutation endpoint outside canary scope")


def read_chunked(response) -> bytes:
    # CPython HTTPResponse.read accepts malformed chunk separators and EOF in
    # trailers. Check the original buffered stream after validated headers.
    # This canary deliberately does not support chunk extensions or trailers.
    require(isinstance(response, http.client.HTTPResponse)
            and response.chunked is True and response.fp is not None,
            "Missing chunked response stream")
    stream = response.fp
    result = bytearray()
    for _ in range(4097):
        line = stream.readline(11)
        require(bool(re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line)),
                "Malformed chunk size or unsupported extension")
        size = int(line[:-2], 16)
        if size == 0:
            require(stream.read(2) == b"\r\n", "Incomplete or unsupported chunk trailer")
            return bytes(result)
        require(len(result) + size <= MAX_RESPONSE, "Chunked response exceeds size limit")
        chunk = stream.read(size)
        require(len(chunk) == size and stream.read(2) == b"\r\n",
                "Incomplete or malformed response chunk")
        result.extend(chunk)
    raise ContractError("Too many response chunks")


def read_response(response, method: str) -> tuple[int, object]:
    status = response.status
    note_status(status)
    require(type(status) is int and
            (status == (200 if method == "GET" else 201) or 400 <= status <= 599),
            "Unexpected REST status; redirect or mutation outcome unverified")
    headers = {}
    for key, value in response.getheaders():
        headers.setdefault(key.lower(), []).append(value.strip())
    for key in ("content-type", "content-length", "transfer-encoding", "content-encoding"):
        require(len(headers.get(key, [])) <= 1, "Ambiguous REST response framing")
    require("link" not in headers, "REST response may be paginated")
    require(headers.get("content-encoding", ["identity"])[0].lower() == "identity",
            "Unsupported REST response encoding")
    media_type = headers.get("content-type", [""])[0].split(";", 1)[0].lower()
    require(media_type in ("application/json", "application/vnd.github+json"),
            "Unexpected REST content type")
    length = headers.get("content-length")
    transfer = headers.get("transfer-encoding")
    require((length is None) != (transfer is None), "Missing or ambiguous response framing")
    expected = None
    if length is not None:
        require(bool(re.fullmatch(r"[0-9]{1,10}", length[0])), "Invalid response length")
        expected = int(length[0])
        require(0 < expected <= MAX_RESPONSE, "REST response too large or empty")
    else:
        require(transfer[0].lower() == "chunked", "Unsupported REST transfer encoding")
    raw = read_chunked(response) if transfer is not None else response.read(MAX_RESPONSE + 1)
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_RESPONSE
            and (expected is None or len(raw) == expected), "Incomplete or oversized REST response")
    value = strict_json(raw)
    # Error bodies are not evidence of success and may contain sensitive text.
    return status, value if status < 400 else {}


class CanaryRest:
    """Role-restricted callable with a fresh verified HTTPS connection per call."""

    def __init__(self, role: str, token: str):
        require(role in ("source", "data_read", "claim"), "Unknown canary REST role")
        require(isinstance(token, str) and bool(re.fullmatch(r"[!-~]{1,4096}", token)),
                "Missing or malformed scoped credential")
        self._role = role
        self._token = token

    def __call__(self, method: str, path: str, body=None) -> tuple[int, object]:
        note_rest(self._role, method)
        require(isinstance(path, str) and len(path) <= 512, "Invalid REST endpoint")
        if method == "GET":
            allowed = SOURCE_READ if self._role == "source" else DATA_READ
            require(body is None and bool(allowed.fullmatch(path)),
                    "REST read endpoint outside canary role")
            note_rest(self._role, method, _read_endpoint_class(path))
            raw = None
        else:
            require(method == "POST" and self._role == "claim",
                    "REST method outside canary role")
            note_rest(self._role, method, _CREATE_ENDPOINTS.get(path, "unknown"))
            validate_post(path, body)
            raw = canonical(body)
            require(len(raw) <= MAX_REQUEST, "Claim mutation exceeds size limit")
        try:
            # Direct HTTPS only; certificate/hostname verified. No redirects,
            # credential-bearing proxy selection, connection reuse, or retries.
            connection = http.client.HTTPSConnection(
                "api.github.com", timeout=15, context=ssl.create_default_context())
            try:
                connection.set_debuglevel(0)
                connection.request(method, path, body=raw, headers={
                    "Authorization": "Bearer " + self._token,
                    "Accept": "application/vnd.github+json",
                    "Accept-Encoding": "identity",
                    "Content-Type": "application/json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "DCOIR-Exec-Claim-Canary",
                    "Connection": "close",
                })
                response = connection.getresponse()
                try:
                    return read_response(response, method)
                finally:
                    response.close()
            finally:
                connection.close()
        except Exception:
            # Never chain a socket, parser or HTTP exception that could
            # disclose headers, bodies, credentials or sensitive diagnostics.
            raise ContractError("Canary REST outcome unavailable; reconcile without execution") from None
