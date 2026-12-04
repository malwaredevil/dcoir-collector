#!/usr/bin/env python3
"""Isolated GitHub HTTPS transport for the private #642 canary report ref.

The caller supplies a trusted, repository-scoped short-lived credential and
verified data repository ID. This is not a token issuer or server ruleset
validator. Only a trusted publisher job may instantiate this transport.
No network call happens during construction or local repository initialization.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import re
import subprocess
import tempfile

from chatgpt_exec_canary_rest import CanaryRest
from prepare_chatgpt_exec_canary import DATA_REPOSITORY
from validate_chatgpt_exec_github_claim import (
    SOURCE_REPOSITORY_ID, check_repository, get, positive_id,
)
from validate_chatgpt_report_candidate import ContractError, SHA, TARGET_REF
from validate_chatgpt_report_transition import require

URL = "https://github.com/" + DATA_REPOSITORY + ".git"
PREFIX = "/repos/" + DATA_REPOSITORY
LOCAL_CONFIG_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}
OS_ENV = {
    "PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
}


def guard_inherited_git_context(*, require_isolated_config=False) -> None:
    for key, value in os.environ.items():
        name = key.upper()
        if name.startswith("GIT_"):
            require(LOCAL_CONFIG_ENV.get(name) == value,
                    "Unexpected inherited Git environment")
    if require_isolated_config:
        require(all(os.environ.get(k) == v for k, v in LOCAL_CONFIG_ENV.items()),
                "Publisher must run with isolated Git configuration")


class CanaryReportGit:
    """Fresh, temporary bare object store and fixed, authenticated destination.

    Local qualification helpers inherit the publisher's process environment.
    The live caller must establish LOCAL_CONFIG_ENV before calling the
    publication coordinator; no other inherited Git overrides are accepted.
    All network subprocesses receive a separate minimal environment.
    """

    def __init__(self, data_repository_id: int, token: str, *, root: Path | None = None):
        require(positive_id(data_repository_id)
                and data_repository_id != SOURCE_REPOSITORY_ID,
                "Invalid isolated report repository identity")
        self._api = CanaryRest("data_read", token)
        self.data_repository_id = data_repository_id
        self._authorization = "Authorization: Basic " + base64.b64encode(
            ("x-access-token:" + token).encode("ascii")).decode("ascii")
        self._root = root
        self._temp = None

    def __enter__(self):
        guard_inherited_git_context()
        require(self._temp is None, "Transport context is already open")
        self._temp = tempfile.TemporaryDirectory(prefix="canary-report-", dir=self._root)
        self.repo = Path(self._temp.name) / "report.git"
        try:
            self.repo.mkdir()
            self._git("init", "--quiet", "--bare", "--template=", "--object-format=sha1")
            self._git("config", "--local", "user.name", "DCOIR Canary Publisher")
            self._git("config", "--local", "user.email", "canary@example.invalid")
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None

    def check_validation_context(self) -> None:
        require(self._temp is not None, "Transport context is closed")
        guard_inherited_git_context(require_isolated_config=True)
        require(self._git("rev-parse", "--is-bare-repository").strip() == b"true",
                "Expected a bare isolated object store")

    def _environment(self, network: bool) -> dict:
        env = {k: v for k, v in os.environ.items() if k.upper() in OS_ENV}
        env.update(LOCAL_CONFIG_ENV, GIT_TERMINAL_PROMPT="0",
                   GIT_ALLOW_PROTOCOL="https" if network else "")
        options = {
            "protocol.allow": "never",
            "protocol.https.allow": "always" if network else "never",
            "http.followRedirects": "false",
            "http.sslVerify": "true",
            "http.proxy": "",
            "credential.helper": "",
            "fetch.fsckObjects": "true",
            "transfer.fsckObjects": "true",
            "fetch.recurseSubmodules": "false",
            "push.followTags": "false",
            "push.default": "nothing",
            "gc.auto": "0",
            "maintenance.auto": "false",
        }
        if network:
            options[f"http.{URL}.extraHeader"] = self._authorization
        env["GIT_CONFIG_COUNT"] = str(len(options))
        for index, (key, value) in enumerate(options.items()):
            env[f"GIT_CONFIG_KEY_{index}"] = key
            env[f"GIT_CONFIG_VALUE_{index}"] = value
        return env

    def _git(self, *args: str, network=False) -> bytes:
        require(self._temp is not None, "Transport context is closed")
        guard_inherited_git_context()
        try:
            return subprocess.run(
                ["git", "--no-replace-objects", "-C", str(self.repo), *args],
                env=self._environment(network), capture_output=True,
                check=True, timeout=60,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise ContractError("Canary Git outcome unavailable; reconcile destination") from None

    def _verify_destination(self) -> None:
        repo = check_repository(get(self._api, PREFIX), DATA_REPOSITORY,
                                self.data_repository_id)
        require(repo.get("private") is True and repo.get("visibility") == "private"
                and repo.get("fork") is False and repo.get("archived") is False,
                "Expected the active private nonfork canary repository")

    def tip(self) -> str:
        self._verify_destination()
        raw = self._git("ls-remote", "--exit-code", "--refs", URL, TARGET_REF, network=True)
        match = re.fullmatch(rb"([0-9a-f]{40})\trefs/heads/chatgpt-reports\r?\n", raw)
        require(match is not None, "Missing or ambiguous report ref")
        self._verify_destination()
        return match.group(1).decode("ascii")

    def fetch_tip(self) -> str:
        tip = self.tip()
        self._git("fetch", "--no-tags", "--no-recurse-submodules", "--no-prune",
                  "--no-prune-tags", "--no-write-fetch-head", "--refmap=", URL, tip,
                  network=True)
        require(self._git("cat-file", "-t", tip).strip() == b"commit",
                "Fetched report ref is not a commit")
        require(self.tip() == tip, "Report ref advanced during fetch; reconcile")
        return tip

    def push(self, candidate: str, base: str) -> None:
        require(isinstance(candidate, str) and bool(SHA.fullmatch(candidate))
                and isinstance(base, str) and bool(SHA.fullmatch(base)),
                "Expected immutable report commit identities")
        require(self._git("cat-file", "-t", candidate).strip() == b"commit",
                "Candidate is not a commit")
        data = self._git("cat-file", "commit", candidate)
        headers, separator, _ = data.partition(b"\n\n")
        require(bool(separator) and [line[7:] for line in headers.splitlines()
                                    if line.startswith(b"parent ")] == [base.encode("ascii")],
                "Candidate must be the exact single-parent child of the observed tip")
        require(self.tip() == base, "Report ref advanced before push")
        # No force, tags, hooks, implicit refspec, submodule push or ref deletion.
        # The separately verified server rulesets must deny branch creation,
        # deletion and non-fast-forward races. A normal push alone is not a
        # substitute for that enforcement.
        self._git("push", "--porcelain", "--no-verify", "--no-follow-tags",
                  "--recurse-submodules=no", URL, f"{candidate}:{TARGET_REF}",
                  network=True)
