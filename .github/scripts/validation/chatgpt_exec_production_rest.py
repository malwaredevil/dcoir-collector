"""Bounded read-only production GitHub HTTPS transport.

Only separately trusted pins and scoped caller credentials define routing.
No live permission attestation, token acquisition, redirects, proxy selection,
retries, write methods or execution authority. No network calls at construction.
"""
from __future__ import annotations

import http.client
import re
import ssl

from chatgpt_exec_canary_rest import strict_json
from chatgpt_exec_production_protection import MAX_RESPONSE_BYTES, ReadResponse
from resolve_chatgpt_exec_production_policy import freeze_pins
from validate_chatgpt_exec_github_claim import ContractError, positive_id
from validate_chatgpt_exec_production_authority import snapshot
from validate_chatgpt_report_transition import require

TIMEOUT_SECONDS = 15
MAX_CHUNKS = 4096


class _HeaderLines:
    def __init__(self, stream):
        self.stream = stream

    def readline(self, limit):
        line = self.stream.readline(limit)
        require(line.endswith(b"\r\n") and b"\r" not in line[:-2],
                "Malformed HTTPS response line framing")
        return line

    def close(self):
        self.stream.close()


class _FramedHTTPResponse(http.client.HTTPResponse):
    def begin(self):
        if self.headers is not None:
            return
        stream = self.fp
        self.fp = _HeaderLines(stream)
        try:
            super().begin()
        finally:
            if self.fp is not None:
                self.fp = stream


def endpoint_sets(pins: dict, ruleset_ids: tuple[int, int]) -> tuple[frozenset, ...]:
    """Freeze exact role-specific paths, including independently pinned rule IDs."""
    pins, policy, dispatch = freeze_pins(pins)
    require(type(ruleset_ids) is tuple and len(ruleset_ids) == 2
            and all(positive_id(i) for i in ruleset_ids)
            and ruleset_ids[0] != ruleset_ids[1], "Invalid pinned ruleset identities")
    source = "/repos/" + policy["source_repository"]
    data = "/repos/" + policy["data_repository"]
    workflow = policy["workflow_path"]
    run = source + "/actions/runs/" + str(dispatch["run_id"])
    paths = (
        frozenset((run, run + "/approvals",
                   source + "/actions/workflows/" + workflow.rsplit("/", 1)[1],
                   source + "/contents/" + workflow + "?ref=" + policy["source_sha"],
                   source + "/branches/main",
                   source + "/environments/" + pins["claim_environment"],
                   source + "/environments/" + pins["report_environment"])),
        frozenset((data, data + "/git/ref/heads/chatgpt-requests")),
        frozenset((data, data + "/branches/chatgpt-reports",
                   data + "/rulesets?includes_parents=true&per_page=100",
                   *(data + "/rulesets/" + str(i) for i in ruleset_ids))),
    )
    require(all(re.fullmatch(r"/repos/[a-zA-Z0-9_./?=&-]{1,505}", p)
                and "//" not in p and not any(part in (".", "..") for part in p.split("/"))
                for role in paths for p in role), "Noncanonical pinned endpoint")
    return paths


def read_chunks(response: http.client.HTTPResponse) -> bytes:
    require(response.chunked is True and response.fp is not None,
            "Missing chunked response stream")
    stream = response.fp
    raw = bytearray()
    for _ in range(MAX_CHUNKS + 1):
        line = stream.readline(11)
        require(bool(re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line)),
                "Malformed chunk size or unsupported extension")
        size = int(line[:-2], 16)
        if not size:
            require(stream.read(2) == b"\r\n", "Incomplete or unsupported chunk trailer")
            return bytes(raw)
        require(len(raw) + size <= MAX_RESPONSE_BYTES, "Response exceeds byte bound")
        chunk = stream.read(size)
        require(len(chunk) == size and stream.read(2) == b"\r\n",
                "Incomplete or malformed response chunk")
        raw.extend(chunk)
    raise ContractError("Too many response chunks")


def read_complete(response: http.client.HTTPResponse) -> ReadResponse:
    """Return original bounded JSON bytes only after complete response checks."""
    require(type(response) is _FramedHTTPResponse
            and response.version == 11 and type(response.status) is int
            and response.status == 200 and not response.msg.defects,
            "Unexpected HTTPS response or status")
    headers = {}
    total = 0
    for name, value in response.getheaders():
        require(bool(re.fullmatch(r"[A-Za-z0-9-]+", name))
                and bool(re.fullmatch(r"[\x20-\x7e\t]*", value)),
                "Malformed HTTPS response header")
        total += len(name) + len(value)
        require(total <= 32768, "Response headers exceed aggregate bound")
        headers.setdefault(name.lower(), []).append(value.strip())
    for name in ("content-type", "content-length", "transfer-encoding", "content-encoding"):
        require(len(headers.get(name, [])) <= 1, "Ambiguous HTTPS response framing")
    require(not any(k in headers for k in ("link", "location", "content-range", "trailer")),
            "Pagination, redirect, partial range or trailers unsupported")
    require(headers.get("content-encoding", ["identity"])[0].lower() == "identity",
            "Unsupported response content encoding")
    media = headers.get("content-type", [""])[0].lower()
    require(bool(re.fullmatch(r"application/(?:json|vnd\.github\+json)(?:;\s*charset=utf-8)?", media)),
            "Unexpected response media type")
    length = headers.get("content-length")
    transfer = headers.get("transfer-encoding")
    require((length is None) != (transfer is None), "Missing or ambiguous response framing")
    if length is not None:
        require(bool(re.fullmatch(r"[1-9][0-9]{0,5}", length[0])),
                "Invalid response length")
        expected = int(length[0])
        require(0 < expected <= MAX_RESPONSE_BYTES and response.length == expected
                and response.chunked is False, "Unqualified response length")
        raw = response.read(expected)
        require(type(raw) is bytes and len(raw) == expected, "Incomplete response body")
    else:
        require(transfer[0].lower() == "chunked", "Unsupported response transfer encoding")
        raw = read_chunks(response)
    require(type(raw) is bytes and 0 < len(raw) <= MAX_RESPONSE_BYTES,
            "Empty or oversized response body")
    value = snapshot(strict_json(raw))
    if type(value) is dict:
        require(all(flag not in value or value[flag] is False
                    for flag in ("truncated", "incomplete_results")),
                "Truncated response evidence")
    return ReadResponse(200, raw, True)


def _reader(allowed: frozenset, token: str):
    def get(method: str, path: str, body=None) -> ReadResponse:
        require(type(method) is str and method == "GET" and body is None
                and type(path) is str and path in allowed,
                "HTTPS endpoint or method outside pinned read role")
        try:
            # SSLContext avoids the SSLKEYLOGFILE opt-in of create_default_context.
            # Trust roots come from the runtime's default certificate store.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_default_certs(ssl.Purpose.SERVER_AUTH)
            require(context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
                    and context.keylog_filename is None, "Unqualified TLS context")
            connection = http.client.HTTPSConnection(
                "api.github.com", timeout=TIMEOUT_SECONDS, context=context)
            try:
                connection.response_class = _FramedHTTPResponse
                connection.set_debuglevel(0)
                connection.request("GET", path, body=None, headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/vnd.github+json",
                    "Accept-Encoding": "identity",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "DCOIR-Exec-Production-Read",
                    "Connection": "close",
                })
                response = connection.getresponse()
                try:
                    return read_complete(response)
                finally:
                    response.close()
            finally:
                connection.close()
        except Exception:
            # Drop raw parser, socket and HTTP diagnostics, which may contain
            # credentials or sensitive response content. Never retry.
            pass
        raise ContractError("Read-only HTTPS evidence unavailable or incomplete")
    return get


def create_production_readers(pins: dict, *, ruleset_ids: tuple[int, int],
                              source_token: str, data_token: str, admin_token: str):
    """Return three fixed-origin GET callables; make no request at construction.

    Caller must independently provision the pins, ruleset IDs and scoped tokens.
    Distinct token values and local allowlists do not prove server-side permission
    separation. The socket timeout is per operation, not a total wall-clock bound.
    """
    allowed = endpoint_sets(pins, ruleset_ids)
    tokens = (source_token, data_token, admin_token)
    require(all(type(token) is str and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token))
                for token in tokens) and len(set(tokens)) == 3,
            "Missing, malformed or reused read-role credential")
    return tuple(_reader(paths, token) for paths, token in zip(allowed, tokens))
