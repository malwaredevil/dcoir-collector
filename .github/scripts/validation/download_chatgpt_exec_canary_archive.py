#!/usr/bin/env python3
"""Read one previously bound canary artifact without forwarding credentials.

The caller supplies a trusted source read token and artifact metadata already
validated by read_artifact_binding. Only the exact source-repository artifact
ID is requested. No filesystem extraction, proxy, general URL fetching, retry,
or data-repository credentials are needed. The later workflow must bind the
metadata to the independently trusted run/job outputs before calling this.
"""
from __future__ import annotations

import http.client
import re
import ssl
from urllib.parse import parse_qsl, unquote, urlsplit

from validate_chatgpt_exec_canary_archive import member_limits, read_verified_archive
from validate_chatgpt_exec_canary_artifacts import MAX_ARCHIVE_BYTES
from validate_chatgpt_exec_github_claim import (
    ContractError, DIGEST, SOURCE_REPOSITORY, full_hash, positive_id,
)
from validate_chatgpt_report_transition import require

# GitHub documents blob.core.windows.net for artifact downloads; restrict this
# canary further to the observed hosted Actions results storage layout.
# https://docs.github.com/en/actions/reference/runners/github-hosted-runners
# https://docs.github.com/en/rest/actions/artifacts#download-an-artifact
STORAGE = re.compile(r"productionresultssa[0-9]{1,4}\.blob\.core\.windows\.net\Z")
STORAGE_PATH = re.compile(r"/actions-results/(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_-]+\.zip\Z")
TOKEN_PATTERN = re.compile(r"[!-~]{1,4096}\Z")
MAX_LOCATION = 8192
SOCKET_TIMEOUT = 15


def _headers(response):
    require(isinstance(response, http.client.HTTPResponse)
            and not response.headers.defects,
            "Malformed HTTP response headers")
    result = {}
    for key, value in response.getheaders():
        result.setdefault(key.lower(), []).append(value)
    return result


def _storage_target(response, token):
    require(response.status == 302, "Artifact API did not return the expected redirect")
    locations = _headers(response).get("location", [])
    require(len(locations) == 1, "Missing or ambiguous artifact download redirect")
    location = locations[0]
    require(isinstance(location, str) and 0 < len(location) <= MAX_LOCATION
            and all(33 <= ord(ch) <= 126 for ch in location)
            and "\\" not in location and "#" not in location
            and not re.search(r"%(?![0-9a-fA-F]{2})", location)
            and token not in location and token not in unquote(location),
            "Unsafe artifact download redirect")
    parts = urlsplit(location)
    require(parts.scheme == "https" and bool(STORAGE.fullmatch(parts.netloc))
            and bool(STORAGE_PATH.fullmatch(parts.path)) and bool(parts.query),
            "Artifact redirect outside hosted results storage")
    # Require exactly one signature parameter without decoding or rebuilding
    # the signed request target. The signed URL is used only for this GET.
    params = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=64,
                       strict_parsing=True)
    keys = [key for key, _ in params]
    require(len(keys) == len(set(keys)) and all(re.fullmatch(r"[a-z][a-z0-9]*", key) for key in keys),
            "Ambiguous or malformed storage query parameters")
    signatures = [value for key, value in params if key == "sig"]
    require(len(signatures) == 1 and bool(signatures[0]),
            "Missing or ambiguous storage signature")
    return parts.netloc, parts.path + "?" + parts.query


def _archive_response(response, size):
    require(response.status == 200, "Storage did not return a complete archive")
    headers = _headers(response)
    require(all(len(headers.get(key, [])) <= 1 for key in
                ("content-type", "content-length", "content-encoding", "transfer-encoding"))
            and "transfer-encoding" not in headers and "content-range" not in headers,
            "Ambiguous or partial archive response framing")
    require(headers.get("content-encoding", ["identity"])[0].strip().lower() == "identity"
            and headers.get("content-type", [""])[0].split(";", 1)[0].strip().lower()
                in ("application/zip", "application/octet-stream"),
            "Unexpected archive representation")
    length = headers.get("content-length", [""])[0].strip()
    require(bool(re.fullmatch(r"[0-9]{1,10}", length)) and int(length) == size,
            "Archive response length differs from verified metadata")
    raw = response.read(size + 1)
    require(type(raw) is bytes and len(raw) == size, "Incomplete archive response")
    return raw


def _get(host, path, headers, consume):
    # No urllib redirect handler, environment proxy, cookie jar, credential
    # reuse or connection sharing. Only the first connection receives auth.
    connection = http.client.HTTPSConnection(
        host, timeout=SOCKET_TIMEOUT, context=ssl.create_default_context())
    try:
        connection.set_debuglevel(0)
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        try:
            return consume(response)
        finally:
            response.close()
    finally:
        connection.close()


def download_verified_archive(artifact: dict, request_id: str, source_token: str) -> dict[str, bytes]:
    """Fetch exact ZIP bytes by ID, then return only verified member contents."""
    require(isinstance(artifact, dict), "Missing trusted artifact metadata")
    # Keep the simple fields this boundary consumes stable across both requests.
    artifact = {key: artifact.get(key) for key in
                ("id", "name", "expired", "size_in_bytes", "digest")}
    member_limits(artifact["name"], request_id)
    size = artifact["size_in_bytes"]
    digest = artifact["digest"]
    require(positive_id(artifact["id"]) and artifact["expired"] is False
            and type(size) is int and 0 < size <= MAX_ARCHIVE_BYTES
            and isinstance(digest, str) and digest.startswith("sha256:")
            and full_hash(digest[7:], DIGEST),
            "Invalid bound artifact metadata")
    require(isinstance(source_token, str) and bool(TOKEN_PATTERN.fullmatch(source_token)),
            "Missing or malformed source credential")
    headers = {"Accept-Encoding": "identity", "Connection": "close",
               "User-Agent": "DCOIR-Exec-Claim-Canary"}
    try:
        host, target = _get(
            "api.github.com",
            f"/repos/{SOURCE_REPOSITORY}/actions/artifacts/{artifact['id']}/zip",
            {**headers, "Authorization": "Bearer " + source_token,
             "Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28"},
            lambda response: _storage_target(response, source_token))
        raw = _get(host, target, {**headers, "Accept": "application/zip, application/octet-stream"},
                   lambda response: _archive_response(response, size))
        return read_verified_archive(artifact, request_id, raw)
    except Exception:
        # Never disclose signed locations, raw HTTP exceptions, response
        # bodies or tokens, even when a transport or parser fails.
        raise ContractError("Exact canary artifact acquisition failed; no retry") from None
