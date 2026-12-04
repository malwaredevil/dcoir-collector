"""Structural execution and delivery guards for the shared validation lanes."""
from __future__ import annotations

import copy
from pathlib import Path

from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from .workflow_uses import (
    _load_yaml_document, _bounded_graph, _contract_mapping_fields,
    STRING_TAG, SEQUENCE_TAG,
)
from .workflow_consistency_runtime_contract import (
    AGENT_RUNTIME_VALIDATION_STEPS, AGENT_RUNTIME_PARITY_REPORT_STEP,
    AGENT_RUNTIME_RECEIPT_STEP, AGENT_RUNTIME_UPLOAD_STEP, AGENT_RUNTIME_REPORT_STEP,
    expected_agent_runtime_step_lines, active_step_lines,
)

WORKFLOWS = Path(".github/workflows")
DEPLOYMENT = "manual-openai-gpt-deployment-package-build"
DEPLOY_JOB = "build_openai_gpt_deployment_packages"
PR_IF = "${{ !cancelled() && (inputs.caller_event_name == 'workflow_dispatch' || github.event.pull_request.draft == false) }}"
READ = {"contents": "read"}
DELIVERY_NAMES = (
    "Surface OpenAI GPT delivery ZIP",
    "Set OpenAI delivery artifact name",
    "Upload OpenAI GPT delivery artifact",
)
DEPLOYMENT_TAIL = (
    AGENT_RUNTIME_RECEIPT_STEP,
    "Build unified static release and parity report",
    "Build combined OpenAI GPT deployment release",
    *DELIVERY_NAMES,
    "Upload OpenAI GPT build evidence",
    AGENT_RUNTIME_REPORT_STEP,
    "Upload ChatGPT workflow report section",
)
RUNTIME_TAIL = (
    AGENT_RUNTIME_RECEIPT_STEP, AGENT_RUNTIME_PARITY_REPORT_STEP,
    AGENT_RUNTIME_UPLOAD_STEP, AGENT_RUNTIME_REPORT_STEP,
    "Upload ChatGPT workflow report section",
)


def load_mapping(path: Path) -> dict:
    """Reuse the pinned, bounded YAML audit loader without resolving aliases or tags."""
    root, aliases = _load_yaml_document(path)
    _bounded_graph(path, root)
    if aliases:
        raise ValueError(f"{path}: YAML aliases are not allowed in governed execution lanes")

    def convert(node):
        if isinstance(node, MappingNode):
            return {
                key: convert(value)
                for key, value in _contract_mapping_fields(path, node, "execution contract", aliases).items()
            }
        if isinstance(node, SequenceNode) and node.tag == SEQUENCE_TAG:
            return [convert(value) for value in node.value]
        if isinstance(node, ScalarNode) and node.tag == STRING_TAG:
            return node.value
        raise ValueError(f"{path}: unsupported YAML node in governed execution lane")

    document = convert(root)
    if not isinstance(document, dict):
        raise ValueError(f"{path}: workflow root must be a mapping")
    return document


def entry_expected(lane: str) -> dict:
    if lane == DEPLOYMENT:
        return {DEPLOY_JOB: {
            "uses": "./.github/workflows/reusable-openai-gpt-deployment-package-build.yml",
            "permissions": READ,
            "with": {"bundle_version_override": "${{ inputs.bundle_version_override || '' }}"},
        }}
    return {"validate": {
        "uses": f"./.github/workflows/reusable-validate-on-{lane}.yml",
        "permissions": READ,
        "with": {"caller_event_name": "${{ github.event_name }}"},
    }}


def job_expected(lane: str) -> dict:
    normal = {"runs-on": "windows-latest", "permissions": READ}
    if lane == DEPLOYMENT:
        return {DEPLOY_JOB: {**normal, "env": {
            "OPENAI_GPT_BUNDLE_VERSION_OVERRIDE": "${{ inputs.bundle_version_override }}",
        }}}
    if lane == "pr":
        return {
            "draft_fail_fast": {"name": "draft_fail_fast", "runs-on": "ubuntu-24.04", "permissions": READ},
            "validate": {"needs": "draft_fail_fast", "if": PR_IF, **normal},
        }
    return {"validate": normal}


def delivery_expected() -> dict:
    surface = [
        "python .github/github_actions/tools/surface_delivery_zip.py " + chr(96),
        "--build-report project_sources/validation/out_openai_gpt_deployment/build_openai_gpt_deployment_release_report.json " + chr(96),
        "--output-dir project_sources/validation/delivery_artifact/openai-gpt-deployment " + chr(96),
        "--manifest-dir project_sources/validation/out_openai_gpt_deployment/delivery_surface_manifest " + chr(96),
        "--extract-for-artifact " + chr(96),
        "--artifact-label dcoir-openai-gpt-deployment-packages " + chr(96),
        "--workflow-name manual-openai-gpt-deployment-package-build",
        "if ($LASTEXITCODE -ne 0) {",
        "throw 'OpenAI GPT delivery ZIP surfacing failed.'", "}",
    ]
    name = [
        "$manifest = Get-Content -Raw -Path project_sources/validation/out_openai_gpt_deployment/delivery_surface_manifest/delivery_manifest.json | ConvertFrom-Json",
        "$artifactName = [System.IO.Path]::GetFileNameWithoutExtension([string]$manifest.delivery_zip_name)",
        "if ([string]::IsNullOrWhiteSpace($artifactName)) {",
        "throw 'OpenAI GPT delivery artifact name could not be derived from delivery manifest.'",
        "}",
        '"OPENAI_GPT_DELIVERY_ARTIFACT_NAME=$artifactName" | Add-Content -Path $env:GITHUB_ENV',
    ]
    return {
        DELIVERY_NAMES[0]: {"shell": "pwsh", "run": surface},
        DELIVERY_NAMES[1]: {"shell": "pwsh", "run": name},
        DELIVERY_NAMES[2]: {"uses": "./.github/actions/upload-chatgpt-artifact", "with": {
            "name": "${{ env.OPENAI_GPT_DELIVERY_ARTIFACT_NAME || 'dcoir-openai-gpt-deployment-packages' }}",
            "path": "project_sources/validation/delivery_artifact/openai-gpt-deployment/**",
            "if-no-files-found": "error", "retention-days": "21",
        }},
        "Upload OpenAI GPT build evidence": {
            "if": "always()", "uses": "./.github/actions/upload-chatgpt-artifact", "with": {
                "name": DEPLOYMENT,
                "path": "project_sources/validation/out_openai_gpt_deployment/**\n",
                "if-no-files-found": "warn", "retention-days": "21",
            }
        },
        "Upload ChatGPT workflow report section": {
            "if": "always()", "uses": "./.github/actions/upload-chatgpt-artifact", "with": {
                "name": "${{ inputs.report_artifact_name }}",
                "path": "chatgpt_workflow_report_section/chatgpt_workflow_report_section.md",
                "if-no-files-found": "error", "retention-days": "14",
            }
        },
    }


def step_fields(step: dict) -> dict:
    fields = {key: value for key, value in step.items() if key != "name"}
    if isinstance(fields.get("run"), str):
        fields["run"] = active_step_lines(fields["run"])
    return fields


def execution_findings(lane: str, entry: dict, module: dict) -> list[str]:
    findings = []
    # Workflow-level defaults/env can also change the governed execution context.
    if any(key in doc for doc in (entry, module) for key in ("env", "defaults")):
        findings.append("unexpected workflow-level execution override")
    if entry.get("jobs") != entry_expected(lane):
        findings.append("entry workflow call envelope drifted")
    jobs = module.get("jobs")
    expected = job_expected(lane)
    if not isinstance(jobs, dict) or set(jobs) != set(expected):
        return findings + ["reusable workflow job inventory drifted"]
    for job_id, fields in expected.items():
        job = jobs[job_id]
        if not isinstance(job, dict) or {k: v for k, v in job.items() if k != "steps"} != fields:
            findings.append(f"job {job_id} execution envelope drifted")
    job_id = DEPLOY_JOB if lane == DEPLOYMENT else "validate"
    steps = jobs[job_id].get("steps") if isinstance(jobs[job_id], dict) else None
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return findings + ["governed validation steps are not a sequence of mappings"]
    names = [name for name, _, _ in AGENT_RUNTIME_VALIDATION_STEPS]
    required = names + list(DEPLOYMENT_TAIL if lane == DEPLOYMENT else RUNTIME_TAIL)
    actual = [step.get("name") for step in steps]
    if [name for name in actual if name in required] != required:
        findings.append("required execution steps missing, duplicated, reordered or outside their job")
    # Check the actual YAML nodes, not strings that might appear in another step.
    by_name = {step.get("name"): step for step in steps if isinstance(step.get("name"), str)}
    for name, command, failure in AGENT_RUNTIME_VALIDATION_STEPS:
        expected_run = expected_agent_runtime_step_lines(command, failure)[2:]
        if step_fields(by_name.get(name, {})) != {"shell": "pwsh", "run": expected_run}:
            findings.append(f"executable validation step drifted: {name}")
    if lane == DEPLOYMENT:
        for name, fields in delivery_expected().items():
            if step_fields(by_name.get(name, {})) != fields:
                findings.append(f"deployment delivery step drifted: {name}")
    if lane == "pr":
        guard = "Fail closed if Draft fail-fast did not succeed"
        expected_guard = {
            "if": "${{ !cancelled() && needs.draft_fail_fast.result != 'success' }}",
            "shell": "pwsh",
            "run": ["throw 'Draft fail-fast gate failed or was skipped; full validation must fail, not become an accepted skipped check.'"],
        }
        if not actual or actual[0] != guard or actual.count(guard) != 1 or step_fields(by_name.get(guard, {})) != expected_guard:
            findings.append("Ready-stage Draft fail-fast failure guard drifted")
    return findings


def execution_selftests(lane: str, entry: dict, module: dict) -> list[str]:
    findings = []
    job_id = DEPLOY_JOB if lane == DEPLOYMENT else "validate"

    def check(label, edit):
        e, m = copy.deepcopy(entry), copy.deepcopy(module)
        edit(e, m)
        if (e, m) == (entry, module) or not execution_findings(lane, e, m):
            findings.append(f"{lane}: execution contract selftest missed {label}")

    for key, value in (("continue-on-error", "true"), ("if", "false"), ("needs", "skipped")):
        check(f"entry {key}", lambda e, m, k=key, v=value: e["jobs"][job_id].__setitem__(k, v))
        check(f"module {key}", lambda e, m, k=key, v=value: m["jobs"][job_id].__setitem__(k, v))
    check("workflow defaults", lambda e, m: m.__setitem__("defaults", {"run": {"shell": "cmd"}}))
    check("validation step omitted", lambda e, m: m["jobs"][job_id]["steps"].pop(
        next(i for i, step in enumerate(m["jobs"][job_id]["steps"]) if step.get("name") == AGENT_RUNTIME_VALIDATION_STEPS[0][0])
    ))
    if lane == DEPLOYMENT:
        for step_name in DELIVERY_NAMES:
            def edit_step(e, m, name=step_name):
                step = next(s for s in m["jobs"][job_id]["steps"] if s.get("name") == name)
                step["if"] = "false"
            check(f"disabled {step_name}", edit_step)
        def suppress_upload(e, m):
            step = next(s for s in m["jobs"][job_id]["steps"] if s.get("name") == DELIVERY_NAMES[2])
            step["with"]["if-no-files-found"] = "warn"
        check("weakened delivery upload", suppress_upload)
        def skip_surface(e, m):
            step = next(s for s in m["jobs"][job_id]["steps"] if s.get("name") == DELIVERY_NAMES[0])
            step["run"] = "Write-Host skipped"
        check("no-op delivery surfacing", skip_surface)
    if lane == "pr":
        def move_validation_to_draft(e, m):
            steps = m["jobs"][job_id]["steps"]
            index = next(i for i, step in enumerate(steps) if step.get("name") == AGENT_RUNTIME_VALIDATION_STEPS[0][0])
            m["jobs"]["draft_fail_fast"]["steps"].append(steps.pop(index))
        check("validation step moved to Draft-only job", move_validation_to_draft)
        check("Draft job failure suppressed", lambda e, m: m["jobs"]["draft_fail_fast"].__setitem__("continue-on-error", "true"))
        check("Ready failure guard removed", lambda e, m: m["jobs"][job_id]["steps"].pop(0))
    return findings


def audit_execution_contract() -> list[str]:
    findings = []
    for lane, filename in ((DEPLOYMENT, DEPLOYMENT), ("pr", "validate-on-pr"), ("push", "validate-on-push")):
        reusable = "reusable-openai-gpt-deployment-package-build" if lane == DEPLOYMENT else f"reusable-{filename}"
        try:
            entry = load_mapping(WORKFLOWS / f"{filename}.yml")
            module = load_mapping(WORKFLOWS / f"{reusable}.yml")
        except (OSError, ValueError, RecursionError) as exc:
            findings.append(f"{lane}: {exc}")
            continue
        result = execution_findings(lane, entry, module)
        findings.extend(f"{lane}: {message}" for message in result)
        if not result:
            findings.extend(execution_selftests(lane, entry, module))
    return findings
