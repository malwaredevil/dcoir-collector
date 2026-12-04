"""Audit manual deployment against the same executable validation inventory."""
from __future__ import annotations

from pathlib import Path

from .workflow_consistency_runtime_contract import (
    AGENT_RUNTIME_VALIDATION_STEPS,
    active_step_lines,
    expected_agent_runtime_receipt_lines,
    expected_agent_runtime_step_lines,
    find_named_step,
)

WORKFLOW = Path(".github/workflows/reusable-openai-gpt-deployment-package-build.yml")
README = Path("project_sources/agent_runtime/README.md")
RECEIPT = "Write agent-runtime validation receipt"
PARITY = "Build unified static release and parity report"
BUILD = "Build combined OpenAI GPT deployment release"
JOB = "build_openai_gpt_deployment_packages"


def deployment_receipt_lines() -> list[str]:
    return [
        line.replace("validate-on-push", "manual-openai-gpt-deployment-package-build")
        .replace("out_validate_on_push_agent_runtime", "out_openai_gpt_deployment")
        for line in expected_agent_runtime_receipt_lines("push")
    ]


def expected_deployment_step_lines(name: str) -> list[str]:
    if name == PARITY:
        return [
            "shell: pwsh",
            "run: |",
            "python project_sources/agent_runtime/tools/report_agent_release_parity.py `",
            "--source-commit $env:GITHUB_SHA `",
            "--output-root project_sources/validation/out_openai_gpt_deployment/parity",
            "if ($LASTEXITCODE -ne 0) {",
            "throw 'Unified agent release/parity report failed.'",
            "}",
        ]
    if name == BUILD:
        return [
            "shell: pwsh",
            "run: |",
            "$buildArgs = @(",
            "'project_sources/agent_runtime/tools/build_openai_gpt_deployment_release.py',",
            "'--source-commit', $env:GITHUB_SHA,",
            "'--output-dir', 'project_sources/validation/out_openai_gpt_deployment',",
            "'--parity-root', 'project_sources/validation/out_openai_gpt_deployment/parity'",
            ")",
            "if (-not [string]::IsNullOrWhiteSpace($env:OPENAI_GPT_BUNDLE_VERSION_OVERRIDE)) {",
            "$buildArgs += @('--version', $env:OPENAI_GPT_BUNDLE_VERSION_OVERRIDE)",
            "}",
            "python @buildArgs",
            "if ($LASTEXITCODE -ne 0) {",
            "throw 'Combined OpenAI GPT deployment release build failed.'",
            "}",
        ]
    raise ValueError(f"Unknown deployment step: {name}")


def find_deployment_job(text: str) -> list[tuple[int, str]]:
    lines = text.splitlines()
    jobs_index = next(
        (index for index, line in enumerate(lines) if line == "jobs:"),
        None,
    )
    if jobs_index is None:
        return []
    matches = []
    for index in range(jobs_index + 1, len(lines)):
        line = lines[index]
        if line.strip() and len(line) == len(line.lstrip()):
            break
        if line != f"  {JOB}:":
            continue
        end = next(
            (
                candidate_index
                for candidate_index in range(index + 1, len(lines))
                if lines[candidate_index].strip()
                and len(lines[candidate_index])
                - len(lines[candidate_index].lstrip())
                <= 2
            ),
            len(lines),
        )
        matches.append((index + 1, "\n".join(lines[index + 1:end])))
    return matches


def deployment_findings(text: str) -> list[str]:
    findings = []
    order = []
    jobs = find_deployment_job(text)
    if len(jobs) != 1:
        return [f"{WORKFLOW}: expected exactly one deployment job {JOB!r}"]
    job_line, job_text = jobs[0]
    # Keep the canonical job envelope fail-closed, rather than trying to
    # enumerate every YAML spelling of a condition or failure override.
    header = [
        "    runs-on: windows-latest",
        "    permissions:",
        "      contents: read",
        "    env:",
        "      OPENAI_GPT_BUNDLE_VERSION_OVERRIDE: ${{ inputs.bundle_version_override }}",
        "    steps:",
    ]
    job_lines = [
        line.rstrip() for line in job_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if job_lines[:len(header)] != header or any(
        not line.startswith("      ") for line in job_lines[len(header):]
    ):
        findings.append(
            f"{WORKFLOW}:{job_line}: deployment job envelope drifted "
            "(no conditional execution, dependencies, or failure suppression)"
        )
    for name, command, failure in AGENT_RUNTIME_VALIDATION_STEPS:
        matches = find_named_step(job_text, name)
        if len(matches) != 1:
            findings.append(f"{WORKFLOW}: expected exactly one deployment step {name!r}")
            continue
        line, body = matches[0]
        line += job_line
        order.append(line)
        if active_step_lines(body) != expected_agent_runtime_step_lines(command, failure):
            findings.append(f"{WORKFLOW}:{line}: deployment step {name!r} drifted")
    for name in (RECEIPT, PARITY, BUILD):
        matches = find_named_step(job_text, name)
        if len(matches) != 1:
            findings.append(f"{WORKFLOW}: expected exactly one deployment step {name!r}")
            continue
        line, body = matches[0]
        line += job_line
        order.append(line)
        if name == RECEIPT and active_step_lines(body) != deployment_receipt_lines():
            findings.append(f"{WORKFLOW}:{line}: deployment receipt contract drifted")
        if name in (PARITY, BUILD) and active_step_lines(body) != expected_deployment_step_lines(name):
            findings.append(f"{WORKFLOW}:{line}: deployment step {name!r} executable body drifted")
    if order != sorted(order):
        findings.append(f"{WORKFLOW}: deployment execution/receipt/build order drifted")
    return findings


def documented_findings(text: str) -> list[str]:
    commands = [command for _, command, _ in AGENT_RUNTIME_VALIDATION_STEPS]
    exact_block = "\n".join(commands)
    if text.count("```bash\n" + exact_block + "\n```") != 1:
        return [f"{README}: documented validation command list drifted"]
    return []


def audit_deployment_contract() -> list[str]:
    if not WORKFLOW.is_file() or not README.is_file():
        return ["Deployment workflow or documented validation contract is missing"]
    text = WORKFLOW.read_text(encoding="utf-8")
    documentation = README.read_text(encoding="utf-8")
    findings = deployment_findings(text) + documented_findings(documentation)
    if findings:
        return findings
    name, command, _ = AGENT_RUNTIME_VALIDATION_STEPS[0]
    last_name, last_command, _ = AGENT_RUNTIME_VALIDATION_STEPS[-1]
    first_start = text.index(f"      - name: {name}\n")
    second_name = AGENT_RUNTIME_VALIDATION_STEPS[1][0]
    second_start = text.index(f"      - name: {second_name}\n")
    third_name = AGENT_RUNTIME_VALIDATION_STEPS[2][0]
    third_start = text.index(f"      - name: {third_name}\n")
    receipt_start = text.index(f"      - name: {RECEIPT}\n")
    parity_start = text.index(f"      - name: {PARITY}\n")
    variants = {
        "disabled deployment job": text.replace(
            f"  {JOB}:\n", f"  {JOB}:\n    if: false\n", 1
        ),
        "job-level failure suppression": text.replace(
            f"  {JOB}:\n", f"  {JOB}:\n    continue-on-error: true\n", 1
        ),
        "quoted job-level failure suppression": text.replace(
            f"  {JOB}:\n", f"  {JOB}:\n    'continue-on-error': true\n", 1
        ),
        "expression job-level failure suppression": text.replace(
            f"  {JOB}:\n", f"  {JOB}:\n    continue-on-error: ${{ true }}\n", 1
        ),
        "trailing job-level failure suppression": text.rstrip() + "\n    continue-on-error: true\n",
        "job dependency that could skip all validation": text.replace(
            f"  {JOB}:\n", f"  {JOB}:\n    needs: prerequisite\n", 1
        ),
        "omitted executable step": text.replace(f"- name: {last_name}", "- name: removed", 1),
        "disabled step": text.replace(f"- name: {name}\n", f"- name: {name}\n        if: false\n", 1),
        "suppressed failure": text.replace(f"- name: {name}\n", f"- name: {name}\n        continue-on-error: true\n", 1),
        "receipt-only command": text.replace(f"          {command}\n", "          Write-Host skipped\n", 1),
        "missing receipt entry": text.replace(f"            '{last_command}'\n", "", 1),
        "reordered executable steps": (
            text[:first_start] + text[second_start:third_start]
            + text[first_start:second_start] + text[third_start:]
        ),
        "premature receipt": (
            text[:first_start] + text[receipt_start:parity_start]
            + text[first_start:receipt_start] + text[parity_start:]
        ),
        "duplicate executable step": (
            text[:first_start] + text[first_start:second_start] + text[first_start:]
        ),
    }
    for step_name, no_op_variant in (
        (
            PARITY,
            text.replace(
                "          python project_sources/agent_runtime/tools/report_agent_release_parity.py `\n"
                "            --source-commit $env:GITHUB_SHA `\n"
                "            --output-root project_sources/validation/out_openai_gpt_deployment/parity\n",
                "          Write-Host 'Skipped parity report'\n",
                1,
            ),
        ),
        (
            BUILD,
            text.replace(
                "          python @buildArgs\n",
                "          Write-Host 'Skipped deployment build'\n",
                1,
            ),
        ),
    ):
        step_marker = f"- name: {step_name}\n"
        variants[f"disabled {step_name}"] = text.replace(
            step_marker, step_marker + "        if: false\n", 1
        )
        variants[f"ignored failure {step_name}"] = text.replace(
            step_marker, step_marker + "        continue-on-error: true\n", 1
        )
        variants[f"no-op {step_name}"] = no_op_variant
    safe_comment = text.replace(
        f"  {JOB}:\n", f"  {JOB}:\n    # continue-on-error: true\n", 1
    )
    if safe_comment == text or deployment_findings(safe_comment):
        findings.append("Deployment contract selftest rejected inert job comment")
    for label, variant in variants.items():
        if variant == text or not deployment_findings(variant):
            findings.append(f"Deployment contract selftest missed {label}")
    if not documented_findings(documentation.replace(command + "\n", "", 1)):
        findings.append("Deployment contract selftest missed documented command omission")
    exact_block = "\n".join(command for _, command, _ in AGENT_RUNTIME_VALIDATION_STEPS)
    if not documented_findings(documentation.replace(
        exact_block, exact_block + "\npython unexpected.py", 1
    )):
        findings.append("Deployment contract selftest missed extra documented command")
    return findings
