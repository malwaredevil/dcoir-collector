#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_runtime_path_safety import UnsafePathError, validate_relative_path_syntax
from openai_builder_knowledge_projection import validate_knowledge_projections
from openai_builder_validation_kernel import validate_projection_manifest_binding
from agent_runtime_source_commit import resolve_source_commit
from openai_release_target_contract import bind_release_targets
from openai_webui_contract import (
    CAPABILITY_LABELS,
    CAPABILITY_KEYS,
    DESCRIPTION_CHARACTER_CEILING,
    INSTRUCTION_CHARACTER_CEILING,
    contains_lone_surrogate as _contains_lone_surrogate,
    valid_conversation_starters_shape as _valid_conversation_starters_shape,
    webui_character_count as _webui_character_count,
    webui_paste_safe_character_count as _webui_paste_safe_character_count,
)

SCHEMA = "dcoir.agent_runtime.openai_gpt_deployment_release.v1"
REPORT_SCHEMA = "dcoir.agent_runtime.openai_gpt_deployment_release_report.v1"
DELIVERY_ROOT_NAME = "OpenAI_GPT_Deployment_Packages"
PARITY_JSON = "agent_release_parity_report.json"
PARITY_MD = "agent_release_parity_report.md"
GUIDE = Path("project_sources/agent_runtime/docs/Release_Parity_Deployment_Readback.md")
HUMAN_WEBUI_FILENAME = "GPT_WebUI_Configuration.md"
SOURCE_MANIFEST = Path("project_sources/agent_runtime/Shared_Agent_Source_Manifest.json")
KNOWLEDGE_MANIFEST = Path("project_sources/agent_runtime/Knowledge_Projection_Manifest.json")
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TARGETS = (
    {
        "target_id": "openai_dcoir_analyst",
        "webui_name": "AFRICOM DCOIR Analyst",
        "delivery_dir": "AFRICOM_DCOIR_Analyst",
        "package_root": Path("project_sources/agent_runtime/generated/packages/openai_dcoir_analyst"),
        "knowledge_root": Path("project_sources/agent_runtime/generated/knowledge/openai_dcoir_analyst"),
    },
    {
        "target_id": "openai_usb_reporting",
        "webui_name": "AFRICOM USB Reporting",
        "delivery_dir": "AFRICOM_USB_Reporting",
        "package_root": Path("project_sources/agent_runtime/generated/packages/openai_usb_reporting"),
        "knowledge_root": Path("project_sources/agent_runtime/generated/knowledge/openai_usb_reporting"),
    },
)


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _load_json(path: Path, errors: list[str], label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"Missing {label}: {path.as_posix()}")
        return {}
    except json.JSONDecodeError as exc:
        errors.append(f"Invalid JSON in {label} {path.as_posix()}: {exc}")
        return {}
    except (OSError, UnicodeError) as exc:
        errors.append(f"Unreadable or invalid UTF-8 in {label} {path.as_posix()}: {exc}")
        return {}
    if not isinstance(value, dict):
        errors.append(f"{label} must be a JSON object: {path.as_posix()}")
        return {}
    return value


def _resolve_inside(root: Path, relative: str | Path, errors: list[str], label: str) -> Path | None:
    """Resolve a release input under root, refusing any symlink on the path.

    Path syntax (types, traversal, absolute and Windows forms, control
    characters) comes from the shared agent_runtime_path_safety owner; the
    release adds the stricter no-symlink rule because it copies files into a
    shipped deployment ZIP.
    """
    try:
        value = validate_relative_path_syntax(
            relative.as_posix() if isinstance(relative, Path) else relative,
            label,
            'repository-relative path',
        )
    except UnsafePathError as exc:
        errors.append(str(exc))
        return None
    try:
        resolved_root = root.resolve()
        lexical_candidate = resolved_root
        for part in value.parts:
            lexical_candidate = lexical_candidate / part
            if lexical_candidate.is_symlink():
                errors.append(f"{label} must not traverse a symlink: {relative}")
                return None
        candidate = lexical_candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        errors.append(f"{label} could not be resolved: {type(exc).__name__}: {exc}")
        return None
    if not candidate.is_relative_to(resolved_root):
        errors.append(f"{label} escapes its allowed root: {relative}")
        return None
    return candidate


def _validate_output_path(
    root: Path,
    destination: Path,
    errors: list[str],
    label: str,
) -> Path | None:
    try:
        resolved_root = root.resolve()
        resolved_parent = destination.parent.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        errors.append(f"{label} could not be resolved safely: {type(exc).__name__}: {exc}")
        return None
    if not resolved_parent.is_relative_to(resolved_root):
        errors.append(f"{label} escapes its allowed output root: {destination.as_posix()}")
        return None
    if destination.is_symlink():
        errors.append(f"{label} must not be a symlink: {destination.as_posix()}")
        return None
    if destination.exists() and not destination.is_file():
        errors.append(f"{label} must be a regular file or absent: {destination.as_posix()}")
        return None
    return destination


def _write_output_bytes(
    root: Path,
    destination: Path,
    data: bytes,
    errors: list[str],
    label: str,
) -> bool:
    safe_destination = _validate_output_path(root, destination, errors, label)
    if safe_destination is None:
        return False
    safe_destination.parent.mkdir(parents=True, exist_ok=True)
    safe_destination.write_bytes(data)
    return True


def _source_commit(repo_root: Path, explicit: str | None) -> str:
    """Backwards-compatible string wrapper around the governed resolver."""
    return resolve_source_commit(repo_root, explicit)[0]


def _copy_record(
    source: Path,
    destination: Path,
    delivery_root: Path,
    repo_root: Path,
    errors: list[str],
) -> dict[str, Any] | None:
    if source.is_symlink() or not source.is_file():
        errors.append(f"Missing or unsafe source file: {source.as_posix()}")
        return None
    data = source.read_bytes()
    if not _write_output_bytes(
        delivery_root,
        destination,
        data,
        errors,
        "delivery file",
    ):
        return None
    return {
        "delivery_path": destination.relative_to(delivery_root).as_posix(),
        "source_path": source.relative_to(repo_root).as_posix(),
        "sha256": _sha256_bytes(data),
        "bytes": len(data),
    }


def _markdown_fence(value: str) -> str:
    longest = 0
    current = 0
    for char in value:
        if char == "`":
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return "`" * max(4, longest + 1)


def _fenced_text(value: str) -> str:
    fence = _markdown_fence(value)
    suffix = "" if value.endswith("\n") else "\n"
    return f"{fence}text\n{value}{suffix}{fence}"


def _validate_webui_limits(
    config: dict[str, Any],
    instructions: bytes,
    package_manifest: dict[str, Any],
    target_id: str,
    errors: list[str],
) -> str:
    try:
        instructions_text = instructions.decode("utf-8")
    except UnicodeDecodeError:
        errors.append(f"{target_id} Instructions must be UTF-8")
        instructions_text = ""

    description = config.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append(f"{target_id} Description must be a non-empty string")
        description = ""
    if _contains_lone_surrogate(description):
        errors.append(f"{target_id} Description must not contain lone UTF-16 surrogate code points")

    instruction_character_count = _webui_character_count(instructions_text)
    instruction_paste_safe_character_count = _webui_paste_safe_character_count(instructions_text)
    description_character_count = _webui_character_count(description)
    if instruction_character_count > INSTRUCTION_CHARACTER_CEILING:
        errors.append(
            f"{target_id} Instructions exceed {INSTRUCTION_CHARACTER_CEILING} characters: "
            f"{instruction_character_count}"
        )
    if instruction_paste_safe_character_count > INSTRUCTION_CHARACTER_CEILING:
        errors.append(
            f"{target_id} Instructions exceed {INSTRUCTION_CHARACTER_CEILING} paste-safe characters "
            f"after CRLF expansion: {instruction_paste_safe_character_count}"
        )
    if description_character_count > DESCRIPTION_CHARACTER_CEILING:
        errors.append(
            f"{target_id} Description exceeds {DESCRIPTION_CHARACTER_CEILING} characters: "
            f"{description_character_count}"
        )

    manifest_instruction_count = package_manifest.get("instruction_character_count")
    if type(manifest_instruction_count) is not int or manifest_instruction_count != instruction_character_count:
        errors.append(f"{target_id} package manifest instruction character count drift")
    manifest_instruction_ceiling = package_manifest.get("instruction_character_ceiling")
    if (
        type(manifest_instruction_ceiling) is not int
        or manifest_instruction_ceiling != INSTRUCTION_CHARACTER_CEILING
    ):
        errors.append(f"{target_id} package manifest instruction ceiling drift")
    manifest_description_count = package_manifest.get("description_character_count")
    if type(manifest_description_count) is not int or manifest_description_count != description_character_count:
        errors.append(f"{target_id} package manifest description character count drift")
    manifest_description_ceiling = package_manifest.get("description_character_ceiling")
    if (
        type(manifest_description_ceiling) is not int
        or manifest_description_ceiling != DESCRIPTION_CHARACTER_CEILING
    ):
        errors.append(f"{target_id} package manifest description ceiling drift")

    starters = config.get("conversation_starters")
    if not _valid_conversation_starters_shape(starters):
        errors.append(f"{target_id} must define exactly four non-empty conversation starters")
    elif any(_contains_lone_surrogate(value) for value in starters):
        errors.append(f"{target_id} conversation starters must not contain lone UTF-16 surrogate code points")
    elif len(set(starters)) != len(starters):
        errors.append(f"{target_id} conversation starters must be unique")

    return instructions_text


def _webui_configuration_markdown(
    config: dict[str, Any],
    instructions_text: str,
    knowledge_names: list[str],
    *,
    runtime_dependent_capabilities: tuple[str, ...] = (),
) -> bytes:
    name = config.get("name") if isinstance(config.get("name"), str) else ""
    description = config.get("description") if isinstance(config.get("description"), str) else ""
    starters = config.get("conversation_starters")
    if not isinstance(starters, list):
        starters = []
    capabilities = config.get("capabilities")
    if not isinstance(capabilities, dict):
        capabilities = {}

    lines = [
        f"# {name} - GPT WebUI Configuration",
        "",
        "> Generated operator handoff. Copy these values into the existing GPT editor.",
        "> Do not upload this setup sheet as Knowledge and do not edit it as canonical source.",
        "",
        "## Name",
        "",
        _fenced_text(name),
        "",
        "## Description",
        "",
        f"Character count: **{_webui_character_count(description)} / {DESCRIPTION_CHARACTER_CEILING}**",
        "",
        _fenced_text(description),
        "",
        "## Conversation starters",
        "",
    ]
    for index, starter in enumerate(starters, start=1):
        lines.append(f"{index}. {starter}")
    lines.extend(
        [
            "",
            "## Model / runtime",
            "",
            f"`{config.get('runtime_model', '')}`",
            "",
            "## Capabilities",
            "",
        ]
    )
    for key, value in capabilities.items():
        label = CAPABILITY_LABELS.get(key, key.replace("_", " ").title())
        state = "ON" if value is True else "OFF" if value is False else "UNSPECIFIED"
        if key in runtime_dependent_capabilities:
            lines.append(
                f"- {label}: **Runtime-dependent** (repository flag remains {state}; "
                "not evidence of a live editor setting). Preserve the existing authorized editor setting; "
                "do not enable or disable it from this flag. Use authoring tools only when actually "
                "available and permitted."
            )
        else:
            lines.append(f"- {label}: **{state}**")
    lines.extend(
        [
            "",
            "## Instructions",
            "",
            (
                "Paste-safe character count (Windows CRLF): "
                f"**{_webui_paste_safe_character_count(instructions_text)} / {INSTRUCTION_CHARACTER_CEILING}**"
            ),
            f"Source character count (LF): **{_webui_character_count(instructions_text)}**",
            "",
            (
                "Copy only the text inside the fenced block below into the GPT Instructions field. "
                "The paste-safe count includes Markdown markers, spaces, and CRLF line endings; "
                "it excludes the fence itself."
            ),
            "",
            _fenced_text(instructions_text),
            "",
            "## Knowledge files",
            "",
            f"Upload exactly **{len(knowledge_names)}** files from the adjacent `Knowledge/` folder, in this order:",
            "",
        ]
    )
    for index, name_value in enumerate(knowledge_names, start=1):
        lines.append(f"{index}. `{name_value}`")
    lines.extend(
        [
            "",
            "## Final WebUI checklist",
            "",
            "- [ ] Name and Description match this sheet.",
            "- [ ] All four conversation starters match this sheet.",
            "- [ ] Model/runtime and capability toggles match this sheet.",
            "- [ ] Instructions were copied in full without hand edits.",
            f"- [ ] Exactly {len(knowledge_names)} Knowledge files were uploaded with the listed filenames.",
            "- [ ] Save/update the GPT, then perform the governed live readback/smoke checks.",
            "",
        ]
    )
    return "\n".join(lines).encode("utf-8")


def _validate_and_copy_target(
    repo_root: Path,
    delivery_root: Path,
    target: dict[str, Any],
    errors: list[str],
) -> dict[str, Any]:
    package_root = _resolve_inside(repo_root, target["package_root"], errors, "package root")
    knowledge_root = _resolve_inside(repo_root, target["knowledge_root"], errors, "knowledge root")
    if package_root is None or knowledge_root is None:
        return {"target_id": target["target_id"], "success": False}

    config_path = package_root / "GPT_Configuration.json"
    instructions_path = package_root / "Instructions.md"
    manifest_path = package_root / "manifest.json"
    config = _load_json(config_path, errors, f"{target['target_id']} configuration")
    package_manifest = _load_json(manifest_path, errors, f"{target['target_id']} package manifest")
    if instructions_path.is_symlink() or not instructions_path.is_file():
        errors.append(f"Missing or unsafe {target['target_id']} Instructions: {instructions_path.as_posix()}")
        instructions = b""
    else:
        instructions = instructions_path.read_bytes()
    instructions_text = _validate_webui_limits(
        config, instructions, package_manifest, target["target_id"], errors
    )

    if config.get("target_id") != target["target_id"]:
        errors.append(f"{target['target_id']} configuration target_id drift")
    if package_manifest.get("target_id") != target["target_id"]:
        errors.append(f"{target['target_id']} package manifest target_id drift")
    if config.get("name") != target["webui_name"]:
        errors.append(f"{target['target_id']} WebUI name drift")
    if config.get("runtime_model") != target["runtime_model"]:
        errors.append(f"{target['target_id']} runtime model drift")

    expected_instructions = (target["package_root"] / "Instructions.md").as_posix()
    if config.get("instructions_file") != expected_instructions:
        errors.append(f"{target['target_id']} instructions_file drift")

    knowledge = config.get("knowledge_files")
    if not isinstance(knowledge, list):
        errors.append(f"{target['target_id']} knowledge_files must be an array")
        knowledge = []
    if len(knowledge) != target["knowledge_count"]:
        errors.append(
            f"{target['target_id']} expected {target['knowledge_count']} Knowledge files, got {len(knowledge)}"
        )
    orders = [item.get("order") for item in knowledge if isinstance(item, dict)]
    if orders != list(range(len(knowledge))):
        errors.append(f"{target['target_id']} Knowledge order must be contiguous from zero")

    destination_root = delivery_root / target["delivery_dir"]
    file_records: list[dict[str, Any]] = []
    for source, name in (
        (config_path, "GPT_Configuration.json"),
        (manifest_path, "manifest.json"),
    ):
        if not source.is_file() or source.is_symlink():
            errors.append(f"Missing or unsafe {target['target_id']} package file: {source.as_posix()}")
            continue
        record = _copy_record(
            source,
            destination_root / name,
            delivery_root,
            repo_root,
            errors,
        )
        if record is not None:
            file_records.append(record)

    knowledge_names = [
        Path(item.get("path")).name
        for item in knowledge
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item.get("path")
    ]
    handoff_path = destination_root / HUMAN_WEBUI_FILENAME
    handoff_record: dict[str, Any] | None = None
    try:
        handoff_bytes = _webui_configuration_markdown(
            config, instructions_text, knowledge_names,
            runtime_dependent_capabilities=target["runtime_dependent_capabilities"],
        )
    except UnicodeEncodeError as exc:
        errors.append(
            f"{target['target_id']} WebUI configuration is not valid UTF-8: {exc}"
        )
        handoff_bytes = None
    if handoff_bytes is not None and _write_output_bytes(
        delivery_root, handoff_path, handoff_bytes, errors, "human WebUI configuration"
    ):
        handoff_record = {
            "delivery_path": handoff_path.relative_to(delivery_root).as_posix(),
            "sha256": _sha256_bytes(handoff_bytes),
            "bytes": len(handoff_bytes),
            "derived_from": [
                config_path.relative_to(repo_root).as_posix(),
                instructions_path.relative_to(repo_root).as_posix(),
            ],
        }

    knowledge_records: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in knowledge:
        if not isinstance(item, dict):
            errors.append(f"{target['target_id']} contains a non-object Knowledge entry")
            continue
        declared_path = item.get("path")
        if not isinstance(declared_path, str) or not declared_path:
            errors.append(f"{target['target_id']} Knowledge entry lacks path")
            continue
        source = _resolve_inside(repo_root, declared_path, errors, "Knowledge file")
        if source is None:
            continue
        try:
            source.relative_to(knowledge_root)
        except ValueError:
            errors.append(f"{target['target_id']} Knowledge file escapes target root: {declared_path}")
            continue
        if not source.is_file() or source.is_symlink():
            errors.append(f"Missing or unsafe Knowledge file: {declared_path}")
            continue
        if source.name in seen_names:
            errors.append(f"Duplicate Knowledge filename for {target['target_id']}: {source.name}")
            continue
        seen_names.add(source.name)
        data = source.read_bytes()
        actual_sha = _sha256_bytes(data)
        if item.get("sha256") != actual_sha or item.get("bytes") != len(data):
            errors.append(f"Knowledge hash/size drift for {declared_path}")
        record = _copy_record(
            source,
            destination_root / "Knowledge" / source.name,
            delivery_root,
            repo_root,
            errors,
        )
        if record is not None:
            record.update({"id": item.get("id"), "order": item.get("order")})
            knowledge_records.append(record)

    return {
        "target_id": target["target_id"],
        "webui_name": target["webui_name"],
        "runtime_model": config.get("runtime_model"),
        "delivery_directory": target["delivery_dir"],
        "package_files": file_records,
        "operator_handoff_file": handoff_record,
        "knowledge_file_count": len(knowledge_records),
        "knowledge_files": knowledge_records,
    }


def _delivery_markdown(manifest: dict[str, Any]) -> str:
    lines = [
        "# OpenAI GPT deployment package manifest",
        "",
        f"- source_commit: `{manifest['source_commit']}`",
        f"- bundle_version: `{manifest.get('bundle_version') or 'default'}`",
        f"- static_parity_status: **{manifest['static_parity_status']}**",
        f"- live_parity_status: **{manifest['live_parity_status']}**",
        "- live_model_parity_claimed: `false`",
        "- manual_webui_deployment_required: `true`",
        "",
        "## Targets",
        "",
    ]
    for target in manifest["targets"]:
        lines.extend(
            [
                f"### {target['webui_name']}",
                "",
                f"- target_id: `{target['target_id']}`",
                f"- runtime_model: `{target['runtime_model']}`",
                f"- Knowledge files: {target['knowledge_file_count']}",
                f"- delivery_directory: `{target['delivery_directory']}`",
                "",
            ]
        )
    lines.extend(
        [
            "The files in this package are generated deployment surfaces, not canonical editable source.",
            "OpenAI WebUI deployment and live behavior remain manual evidence steps.",
            "",
        ]
    )
    return "\n".join(lines)


def _write_deterministic_zip(
    delivery_root: Path,
    zip_path: Path,
    errors: list[str],
) -> bool:
    files: list[Path] = []
    for path in sorted(delivery_root.rglob("*")):
        if path.is_symlink():
            errors.append(
                f"Unsafe symlink in delivery tree: {path.relative_to(delivery_root).as_posix()}"
            )
            return False
        if path.is_file():
            files.append(path)

    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for path in files:
                if path.is_symlink() or not path.is_file():
                    raise OSError(f"unsafe delivery file changed during ZIP assembly: {path.as_posix()}")
                archive_name = (Path(delivery_root.name) / path.relative_to(delivery_root)).as_posix()
                info = zipfile.ZipInfo(archive_name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                zf.writestr(info, path.read_bytes())
    except OSError as exc:
        if zip_path.exists():
            zip_path.unlink()
        errors.append(f"Delivery ZIP assembly failed: {exc}")
        return False
    return True


def _validate_release_knowledge_bindings(
    repo_root: Path,
    projection: dict[str, Any],
    targets: tuple[dict[str, Any], ...],
    errors: list[str],
) -> None:
    """Require the exact governed projection and disabled WebUI capability set."""
    projection_targets = projection['targets']
    for target in targets:
        target_id = target['target_id']
        projection_target = projection_targets[target_id]
        expected_manifest = (target['knowledge_root'] / 'manifest.json').as_posix()
        if projection_target.get('target_manifest_path') != expected_manifest:
            errors.append(f'{target_id} governed Knowledge target manifest path drift')
            continue
        manifest_path = _resolve_inside(
            repo_root, expected_manifest, errors, f'{target_id} Knowledge target manifest'
        )
        config_path = _resolve_inside(
            repo_root, target['package_root'] / 'GPT_Configuration.json',
            errors, f'{target_id} configuration',
        )
        if manifest_path is None or config_path is None:
            continue
        target_manifest = _load_json(
            manifest_path, errors, f'{target_id} Knowledge target manifest'
        )
        config = _load_json(config_path, errors, f'{target_id} configuration')
        if target_manifest.get('strict_file_count_ceiling') != target['knowledge_file_ceiling']:
            errors.append(f'{target_id} Knowledge target ceiling drift')
        if target_manifest.get('projection_file_count') != target['knowledge_count']:
            errors.append(f'{target_id} Knowledge target projection file count drift')
        validate_projection_manifest_binding(
            projection, {'knowledge_target_manifest': expected_manifest},
            target_id, target['knowledge_count'], errors, target_id, target_manifest,
        )
        records = validate_knowledge_projections(
            repo_root, target_manifest, errors, target_id=target_id,
            schema='dcoir.agent_runtime.knowledge_projection.target.v1',
            expected_count=target['knowledge_count'], label=target_id,
        )
        if len(records) != target['knowledge_count']:
            errors.append(f'{target_id} Knowledge projection file count drift')
        capabilities = config.get('capabilities')
        if not isinstance(capabilities, dict) or set(capabilities) != set(CAPABILITY_KEYS):
            errors.append(f'{target_id} WebUI capabilities must contain exactly the governed keys')
        else:
            for capability in CAPABILITY_KEYS:
                if capabilities[capability] is not False:
                    errors.append(f'{target_id} WebUI unsupported capability must be false: {capability}')
        package_knowledge = config.get('knowledge_files')
        if not isinstance(package_knowledge, list) or len(package_knowledge) != target['knowledge_count']:
            errors.append(f'{target_id} WebUI Knowledge entries must match governed count')
            continue
        fields = ('id', 'order', 'path', 'sha256', 'bytes')
        for index, (actual, expected) in enumerate(zip(package_knowledge, records)):
            if (not isinstance(actual, dict)
                or type(actual.get('order')) is not int
                or type(actual.get('bytes')) is not int
                or any(actual.get(field) != expected[field] for field in fields)):
                errors.append(f'{target_id} WebUI Knowledge entry {index} disagrees with governed projection')



def _load_release_target_specs(repo_root: Path, errors: list[str]) -> tuple[dict[str, Any], ...]:
    """Bind existing delivery targets to the two governed manifest owners."""
    manifests = []
    for name, relative in (
        ("source contract", SOURCE_MANIFEST),
        ("Knowledge projection", KNOWLEDGE_MANIFEST),
    ):
        path = _resolve_inside(repo_root, relative, errors, f"{name} manifest")
        if path is None:
            return ()
        manifests.append(_load_json(path, errors, f"{name} manifest"))
    if errors:
        return ()
    targets = bind_release_targets(manifests[0], manifests[1], TARGETS, errors)
    if not errors:
        _validate_release_knowledge_bindings(repo_root, manifests[1], targets, errors)
    return targets if not errors else ()


def _validate_package_source_provenance(
    repo_root: Path,
    targets: tuple[dict[str, Any], ...],
    errors: list[str],
) -> None:
    source_path = _resolve_inside(repo_root, SOURCE_MANIFEST, errors, "source contract manifest")
    if source_path is None:
        return
    try:
        source_sha256 = _sha256_file(source_path)
    except OSError as exc:
        errors.append(f"Unable to hash current source contract manifest: {exc}")
        return

    for target in targets:
        manifest_path = _resolve_inside(
            repo_root,
            target["package_root"] / "manifest.json",
            errors,
            f"{target['target_id']} package manifest",
        )
        if manifest_path is None:
            continue
        manifest = _load_json(
            manifest_path, errors, f"{target['target_id']} package manifest"
        )
        if manifest.get("manual_deployment_required") is not True:
            errors.append(
                f"{target['target_id']} package manifest must declare "
                "manual_deployment_required=true"
            )
        package_sha256 = manifest.get("source_contract_sha256")
        if not isinstance(package_sha256, str) or not package_sha256:
            errors.append(
                f"{target['target_id']} package manifest is missing source_contract_sha256"
            )
        elif package_sha256 != source_sha256:
            errors.append(
                f"{target['target_id']} package source_contract_sha256 does not match "
                "the current source contract manifest"
            )

        source_contracts = manifest.get("source_contracts")
        nested_required = target["target_id"] == "openai_dcoir_analyst"
        nested_present = (
            isinstance(source_contracts, dict)
            and "source_contract" in source_contracts
        )
        if nested_required and not nested_present:
            errors.append(
                f"{target['target_id']} package manifest is missing its nested source contract"
            )
        if nested_present:
            source_contract = source_contracts["source_contract"]
            nested_sha256 = (
                source_contract.get("sha256")
                if isinstance(source_contract, dict)
                else None
            )
            nested_path = (
                source_contract.get("path")
                if isinstance(source_contract, dict)
                else None
            )
            if nested_path != SOURCE_MANIFEST.as_posix():
                errors.append(
                    f"{target['target_id']} nested package source contract path "
                    "does not match the current source contract manifest"
                )
            if not isinstance(nested_sha256, str) or not nested_sha256:
                errors.append(
                    f"{target['target_id']} nested package source contract is missing sha256"
                )
            elif nested_sha256 != source_sha256:
                errors.append(
                    f"{target['target_id']} nested package source contract sha256 does not "
                    "match the current source contract manifest"
                )


def build_release(
    repo_root: Path,
    output_dir: Path,
    parity_root: Path,
    *,
    source_commit: str | None = None,
    version: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    repo_root = repo_root.resolve()
    output_dir = output_dir.resolve()
    parity_root = parity_root.resolve()
    if not output_dir.is_relative_to(repo_root) or output_dir == repo_root:
        errors.append("output_dir must be a non-root path inside the repository")
    if not parity_root.is_relative_to(repo_root):
        errors.append("parity_root must be inside the repository")
    commit, commit_basis = resolve_source_commit(repo_root, source_commit)
    bundle_version = None
    if version is not None and str(version).strip():
        candidate_version = str(version).strip()
        if not VERSION_PATTERN.fullmatch(candidate_version):
            errors.append(
                "bundle version override must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
            )
        else:
            bundle_version = candidate_version
    bound_targets = _load_release_target_specs(repo_root, errors) if not errors else ()
    if not errors:
        _validate_package_source_provenance(repo_root, bound_targets, errors)
    if errors:
        return errors, {
            "schema": REPORT_SCHEMA,
            "success": False,
            "build_timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "source_commit": commit,
            "source_commit_basis": commit_basis,
            "bundle_version": bundle_version,
            "delivery_root": None,
            "zip_path": None,
            "zip_sha256": None,
            "target_count": 0,
            "targets": [],
            "static_parity_status": None,
            "live_parity_status": None,
            "errors": errors,
        }
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "build_openai_gpt_deployment_release_report.json"
    zip_identity = bundle_version or (commit[:12] if commit != "unknown" else "unknown")
    zip_name = f"DCOIR_OpenAI_GPT_Deployment_Packages_{zip_identity}.zip"
    zip_path = output_dir / zip_name
    _validate_output_path(output_dir, report_path, errors, "build report")
    _validate_output_path(output_dir, zip_path, errors, "delivery ZIP")
    if errors:
        return errors, {
            "schema": REPORT_SCHEMA,
            "success": False,
            "build_timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "source_commit": commit,
            "source_commit_basis": commit_basis,
            "bundle_version": bundle_version,
            "delivery_root": None,
            "zip_path": None,
            "zip_sha256": None,
            "target_count": 0,
            "targets": [],
            "static_parity_status": None,
            "live_parity_status": None,
            "errors": errors,
        }

    parity_json_path = parity_root / PARITY_JSON
    parity_md_path = parity_root / PARITY_MD
    parity = _load_json(parity_json_path, errors, "release parity report")
    if parity.get("static_parity_status") != "pass":
        errors.append("Unified release parity report is not statically clean")
    if parity.get("blocking_parity_gaps") not in ([], None):
        errors.append("Unified release parity report contains blocking gaps")
    if commit != "unknown" and parity.get("source_commit") != commit:
        errors.append(
            f"Release parity report source commit mismatch: {parity.get('source_commit')!r} != {commit!r}"
        )
    if not parity_md_path.is_file():
        errors.append(f"Missing release parity Markdown: {parity_md_path.as_posix()}")

    guide_path = _resolve_inside(repo_root, GUIDE, errors, "deployment/readback guide")
    if guide_path is None or not guide_path.is_file():
        errors.append("Deployment/readback guide is unavailable")

    delivery_root = output_dir / DELIVERY_ROOT_NAME
    if delivery_root.exists() or delivery_root.is_symlink():
        if delivery_root.is_symlink() or not delivery_root.is_dir():
            errors.append(f"Unsafe existing delivery root: {delivery_root.as_posix()}")
            return errors, {
                "schema": REPORT_SCHEMA,
                "success": False,
                "build_timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "source_commit": commit,
                "source_commit_basis": commit_basis,
                "bundle_version": bundle_version,
                "delivery_root": delivery_root.relative_to(repo_root).as_posix(),
                "zip_path": None,
                "zip_sha256": None,
                "target_count": 0,
                "targets": [],
                "static_parity_status": parity.get("static_parity_status"),
                "live_parity_status": parity.get("live_parity_status"),
                "errors": errors,
            }
        shutil.rmtree(delivery_root)
    delivery_root.mkdir(parents=True, exist_ok=True)

    target_reports = [
        _validate_and_copy_target(repo_root, delivery_root, target, errors)
        for target in bound_targets
    ]
    if guide_path is not None and guide_path.is_file():
        _copy_record(guide_path, delivery_root / GUIDE.name, delivery_root, repo_root, errors)
    if parity_json_path.is_file():
        _copy_record(parity_json_path, delivery_root / PARITY_JSON, delivery_root, repo_root, errors)
    if parity_md_path.is_file():
        _copy_record(parity_md_path, delivery_root / PARITY_MD, delivery_root, repo_root, errors)

    manifest = {
        "schema": SCHEMA,
        "source_commit": commit,
        "bundle_version": bundle_version,
        "static_parity_status": parity.get("static_parity_status"),
        "live_parity_status": parity.get("live_parity_status"),
        "live_model_parity_claimed": False,
        "manual_webui_deployment_required": True,
        "generated_outputs_are_canonical": False,
        "targets": target_reports,
    }
    _write_output_bytes(
        delivery_root,
        delivery_root / "delivery_manifest.json",
        _json_bytes(manifest),
        errors,
        "delivery manifest JSON",
    )
    _write_output_bytes(
        delivery_root,
        delivery_root / "delivery_manifest.md",
        _delivery_markdown(manifest).encode("utf-8"),
        errors,
        "delivery manifest Markdown",
    )

    if zip_path.exists():
        zip_path.unlink()
    if not errors:
        _write_deterministic_zip(delivery_root, zip_path, errors)

    report = {
        "schema": REPORT_SCHEMA,
        "success": not errors,
        "build_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "source_commit": commit,
        "source_commit_basis": commit_basis,
        "bundle_version": bundle_version,
        "delivery_root": delivery_root.relative_to(repo_root).as_posix(),
        "zip_path": zip_path.relative_to(repo_root).as_posix() if zip_path.exists() else None,
        "zip_sha256": _sha256_file(zip_path) if zip_path.exists() else None,
        "target_count": len(target_reports),
        "targets": target_reports,
        "static_parity_status": parity.get("static_parity_status"),
        "live_parity_status": parity.get("live_parity_status"),
        "errors": errors,
    }
    if not _write_output_bytes(
        output_dir,
        report_path,
        _json_bytes(report),
        errors,
        "build report",
    ):
        report["success"] = False
        report["errors"] = errors
    return errors, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build one deterministic manual-deployment ZIP containing both governed OpenAI GPT packages."
    )
    default_repo = Path(__file__).resolve().parents[3]
    parser.add_argument("--repo-root", type=Path, default=default_repo)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("project_sources/validation/out_openai_gpt_deployment"),
    )
    parser.add_argument(
        "--parity-root",
        type=Path,
        default=Path("project_sources/validation/out_openai_gpt_deployment/parity"),
    )
    parser.add_argument("--source-commit")
    parser.add_argument(
        "--version",
        help="Optional bundle version override used in the delivery ZIP identity",
    )
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    output_dir = args.output_dir if args.output_dir.is_absolute() else repo_root / args.output_dir
    parity_root = args.parity_root if args.parity_root.is_absolute() else repo_root / args.parity_root
    errors, report = build_release(
        repo_root,
        output_dir,
        parity_root,
        source_commit=args.source_commit,
        version=args.version,
    )
    print(json.dumps(report, indent=2), file=sys.stderr if errors else sys.stdout)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
