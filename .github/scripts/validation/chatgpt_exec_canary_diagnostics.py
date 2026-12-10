#!/usr/bin/env python3
"""Bounded, credential-free failure evidence for the fixed canary runner.

Diagnostics are observational only. No raw exception text, traceback formatting,
locals, URLs, response content, paths, credentials, or caller-defined labels
are emitted. Site codes refer to lines in the exact checked-out source.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path

PHASES = frozenset(("prepare", "claim", "execute", "prepare_publication", "finalize"))
STAGES = frozenset((
    "runner_setup", "credentials", "transport_setup", "predecessors",
    "prepare", "approval", "policy", "protection", "claim", "seed",
    "handoff", "execution", "publication_prepare", "publication_finalize", "outputs",
))
ROLES = frozenset(("source", "claim", "data_read"))
METHODS = frozenset(("GET", "POST"))
ENDPOINTS = frozenset((
    "source_run", "source_approvals", "source_jobs", "source_artifacts",
    "source_environment", "source_main", "source_workflow", "source_workflow_content",
    "data_repository", "data_report_branch", "data_rulesets", "data_ruleset",
    "data_request_ref", "data_claim_ref", "data_blob", "data_tree", "data_commit",
    "data_create_blob", "data_create_tree", "data_create_commit", "data_create_ref",
))
UNKNOWN = "unknown"


def _code(value, allowed):
    return value if type(value) is str and value in allowed else UNKNOWN


@dataclass
class _Trace:
    phase: str = UNKNOWN
    stage: str = "runner_setup"
    role: str = UNKNOWN
    method: str = UNKNOWN
    endpoint: str = UNKNOWN
    status: int | None = None


_TRACE = ContextVar("canary_failure_trace", default=None)


def begin():
    """Scope observation to one runner invocation, including nested calls."""
    return _TRACE.set(_Trace())


def end(token):
    _TRACE.reset(token)


def note_phase(phase):
    trace = _TRACE.get()
    if trace is not None:
        trace.phase = _code(phase, PHASES)


def checkpoint(stage):
    trace = _TRACE.get()
    if trace is not None:
        trace.stage = _code(stage, STAGES)
        trace.role = trace.method = trace.endpoint = UNKNOWN
        trace.status = None


def note_rest(role, method, endpoint=UNKNOWN):
    trace = _TRACE.get()
    if trace is not None:
        trace.role = _code(role, ROLES)
        trace.method = _code(method, METHODS)
        trace.endpoint = _code(endpoint, ENDPOINTS)
        trace.status = None


def note_status(status):
    trace = _TRACE.get()
    if trace is not None:
        trace.status = status if type(status) is int and 100 <= status <= 599 else None


# Exact local source files, not arbitrary traceback paths or function names.
_ROOT = Path(__file__).resolve().parent
_SITES = {
    "run_chatgpt_exec_canary_job": "runner",
    "chatgpt_exec_canary_runner_context": "context",
    "chatgpt_exec_canary_rest": "rest",
    "canary_report_git_transport": "git_transport",
    "resolve_chatgpt_exec_canary_policy": "policy",
    "validate_chatgpt_exec_github_claim": "claim_contract",
    "prepare_chatgpt_exec_canary": "request",
    "bind_chatgpt_exec_canary_jobs": "job_binding",
    "create_chatgpt_exec_canary_claim": "claim_objects",
    "claim_chatgpt_exec_once": "claim_once",
    "publish_chatgpt_exec_progress_seed": "seed",
    "verify_chatgpt_exec_canary_initial_publication": "seed_authority",
    "execute_chatgpt_exec_canary_sentinel": "sentinel",
    "validate_chatgpt_exec_canary_artifacts": "artifacts",
    "validate_chatgpt_exec_canary_archive": "archive",
    "download_chatgpt_exec_canary_archive": "download",
    "validate_chatgpt_exec_canary_contents": "contents",
    "build_chatgpt_exec_canary_publication": "publication_bundle",
    "prepare_chatgpt_exec_canary_publication": "publication_prepare",
    "validate_chatgpt_exec_canary_publication_approval": "publication_approval",
    "verify_chatgpt_exec_canary_finalize_authority": "finalize_authority",
    "finalize_chatgpt_exec_canary_publication": "finalize",
    "publish_chatgpt_report_local": "report_local",
    "publish_chatgpt_report_network": "report_network",
    "validate_chatgpt_exec_authority": "exec_authority",
    "validate_chatgpt_report_candidate": "report_candidate",
    "validate_chatgpt_report_transition": "report_transition",
}
_SITE_PATHS = {os.path.normcase(str(_ROOT / (name + ".py"))): code
               for name, code in _SITES.items()}


def _failure_sites(error):
    """Select bounded trusted code sites even across sanitized exception wrappers."""
    selected = []
    seen = set()
    for _ in range(12):
        if not isinstance(error, BaseException) or id(error) in seen:
            break
        seen.add(id(error))
        tb = error.__traceback__
        current = []
        for _ in range(64):
            if tb is None:
                break
            code = tb.tb_frame.f_code
            site = _SITE_PATHS.get(os.path.normcase(os.path.abspath(code.co_filename)))
            line = tb.tb_lineno
            # The common assertion helper itself is less useful than its caller.
            if (site and not (site == "report_transition" and code.co_name == "require")
                    and type(line) is int and 1 <= line <= 99999):
                current.append(f"{site}:{line}")
            tb = tb.tb_next
        if current:
            selected = current[-2:]
        # Suppressed contexts still contain useful local code locations, but
        # their messages, values and external frames must never be rendered.
        error = error.__cause__ if error.__cause__ is not None else error.__context__
    if not selected:
        return UNKNOWN, UNKNOWN
    return selected[-1], selected[-2] if len(selected) > 1 else UNKNOWN


def failure_line(error):
    """A fixed-schema one-line diagnostic. The last REST call is not a cause."""
    try:
        trace = _TRACE.get() or _Trace()
        site, caller = _failure_sites(error)
        status = trace.status
        http = str(status) if type(status) is int and 100 <= status <= 599 else UNKNOWN
        return (
            "Canary diagnostic: "
            f"phase={_code(trace.phase, PHASES)} stage={_code(trace.stage, STAGES)} "
            f"site={site} caller={caller} "
            f"last_rest_role={_code(trace.role, ROLES)} "
            f"last_rest_method={_code(trace.method, METHODS)} "
            f"last_rest_endpoint={_code(trace.endpoint, ENDPOINTS)} last_http_status={http}"
        )
    except Exception:
        # Observability must not replace the original fail-closed outcome.
        return "Canary diagnostic unavailable."
