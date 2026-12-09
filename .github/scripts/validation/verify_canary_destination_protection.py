#!/usr/bin/env python3
"""Operator-only, read-only ruleset attestation for the isolated canary.

Run locally using the authorized GitHub CLI account with ruleset write
access. Never deliver that credential to Actions. Only the digest is printed.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from chatgpt_exec_canary_rest import MAX_RESPONSE, strict_json
from prepare_chatgpt_exec_canary import DATA_REPOSITORY
from resolve_chatgpt_exec_canary_policy import destination_protection_digest
from validate_chatgpt_exec_github_claim import ContractError, SOURCE_REPOSITORY_ID, positive_id
from validate_chatgpt_report_transition import require

ROOT = "/repos/" + DATA_REPOSITORY
READ = re.compile(re.escape(ROOT) +
                  r"(?:/branches/chatgpt-reports|/rulesets(?:\?includes_parents=true&per_page=100|/[1-9][0-9]{0,19}))?\Z")


def operator_api(method, path, body=None):
    require(method == "GET" and body is None and isinstance(path, str)
            and READ.fullmatch(path), "Operator attestation permits fixed GET routes only")
    require("GITHUB_ACTIONS" not in os.environ and "RUNNER_ENVIRONMENT" not in os.environ,
            "Operator attestation must run outside GitHub Actions")
    env = dict(os.environ, GH_PROMPT_DISABLED="1")
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET",
             "-H", "X-GitHub-Api-Version: 2022-11-28", path],
            env=env, capture_output=True, check=True, timeout=30)
        require(0 < len(result.stdout) <= MAX_RESPONSE, "Invalid operator response size")
        return 200, strict_json(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError, RecursionError):
        raise ContractError("Operator ruleset readback unavailable") from None


def verified_digest(repository_id, api=operator_api):
    require(positive_id(repository_id) and repository_id != SOURCE_REPOSITORY_ID,
            "Expected the distinct private data repository ID")
    first = destination_protection_digest(repository_id, api, admin=True)
    require(destination_protection_digest(repository_id, api, admin=True) == first,
            "Operator ruleset evidence changed during readback")
    return first


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--data-repository-id", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        print(verified_digest(args.data_repository_id))
    except (ContractError, KeyError, TypeError, ValueError, RecursionError):
        print("Operator protection proof rejected; do not approve the canary.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
