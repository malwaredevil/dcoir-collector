# Generated DCOIR Knowledge Projection

> Generated, non-canonical output. Edit the atomic files under knowledge/, then rebuild all affected targets.

- Target: openai_dcoir_analyst
- Projection group: dcoir_elastic_ops
- Purpose: Elastic quick-start operations.
- Source count: 1

<!-- DCOIR_SOURCE_BEGIN {"bytes":6744,"git_blob_sha":"cf438d6a311617f0cfadb46e686883964873194e","id":"knowledge.core.elastic_quick_start","path":"knowledge/Knowledge - Core - Elastic Quick Start.md","sha256":"e57454eb32c912cb641434511164d332daea468aa47440b47d7b17882720a70a"} -->
# Knowledge - Core - Elastic Quick Start

_Endpoint response-console execution versus local workstation execution_

**Summary:** Use this page when running DCOIR through Elastic response actions. It separates endpoint syntax from local PowerShell syntax and keeps collection, enrichment, retrieval, and cleanup actions bounded.

---

## Command-lane rule

| Lane | Use for | Syntax |
| --- | --- | --- |
| Elastic response console | Endpoint-side collector execution | `execute --command "powershell.exe ..." --comment "..."` |
| Local workstation | Repo testing, harness runs, packaging checks | Direct PowerShell command |
| GitHub Actions | Build, validation, and release workflows | Workflow inputs |

Do not paste local commands into the response console without the response-action wrapper. Do not add the response-action wrapper to local workstation commands.

---

## Endpoint command pattern

Use this documented shape only for a confirmed, authorized staged collector:

```text
execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" <collector args>" --comment "<operator intent>"
```

Keep prose in `--comment`, not inside the PowerShell command body.

For a confirmed Windows PowerShell endpoint shell action, default to the complete native
Elastic `execute --command "..."` wrapper with a readable PowerShell launcher and
`-EncodedCommand` when an authorized local encoder can verify the exact reviewed
script body. UTF-16LE (no BOM), then Base64, is the transport encoding for the
script body only. Do not encode the launcher, switches or response-console wrapper.
Require a byte-for-byte local round-trip, syntax review, and known supported
endpoint/version, privilege, path and command length before claiming paste-readiness.
Do not invent a payload, use public encoding services, or execute a script to check
its encoding. A placeholder is explanatory only, never a paste-ready action.
Keep decoded script text available for review outside the single actionable command.
If encoding or syntax verification is unavailable or the action is oversized, state
the prerequisite or offer a documented approved staging/transfer procedure; do not
execute or truncate a payload. The simple staged collector `-File` examples below
apply only when the exact script, staging lane and existing authorization are
confirmed. They do not authorize bypass, staging, collection or cleanup by themselves.
Existing confirmed staged collector procedure (only with applicable authorization):
For complete collector procedure request, ordered deployment: `upload --file "DCOIR_Collector.ps1"`, `upload --file "DCOIR_Collector.zip"` in same directory, then `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -Quick collect-t1"`; separate local PowerShell; retrieve/interpret/clean up; no unreturned execution claims.

Native actions such as `processes` and `get-file` stay native. KQL, ES|QL, OSQuery and
local workstation commands stay in their own lanes.

For uncertain investigative ES|QL, inspect the actual proposed command: start with
`FROM "logs-*"`, keep reliable case predicates and bounded time, and reject guessed
dataset filters or narrow sources derived only from alert labels. Narrow only with
returned source evidence, explicit operator scope or a genuinely source-specific
objective. For zero hits from an unverified narrow log source, or unexpectedly empty
results with uncertain source coverage, broaden the actual query to logs-* while
preserving the evidence objective, reliable predicates and time.
Keep justified metrics/non-log or explicitly scoped queries in their own source;
never infer absence from a miss. If heterogeneous mappings or unknown fields prevent
a valid broad query, ask for the smallest missing field/time prerequisite or propose
supported field discovery, not guessed mappings. KQL data-view changes are separate
from the KQL expression.

---

## Common endpoint actions

| Intent | Example |
| --- | --- |
| Version preflight | `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -ShowVersion" --comment "Get DCOIR collector version"` |
| Help | `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -ShowHelp" --comment "Show DCOIR collector help"` |
| Tier 1 collect | `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -Mode Collect -Tier T1 -Hours 24" --comment "Run DCOIR Tier 1 collect"` |
| TCP enrichment | `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -Quick enrich-start-tcp" --comment "Run DCOIR TCP enrichment"` |
| Cleanup | `execute --command "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "".\DCOIR_Collector.ps1"" -Quick cleanup" --comment "Run DCOIR cleanup"` |

---

## Before running on an endpoint

Confirm:

- the collector package is staged on the endpoint;
- the runtime filename matches the command (`DCOIR_Collector.ps1` unless an EXE lane is explicitly being used);
- the action answers a defined investigative question;
- artifacts from a previous run have been retrieved or intentionally left in place;
- cleanup will not remove evidence still needed for review.

---

## EXE note

The optional EXE lane is documented in Knowledge - Collector - EXE Usage and Runtime Behavior. Do not substitute EXE commands into endpoint guidance unless the EXE artifact is the intended staged runtime and the operator has selected that execution form.

---

## Targeted collection boundary

Targeted mode narrows intent and output emphasis. It should not be described as exact filtering unless the specific lane being used has validated exact filtering behavior.

Use targeted collection when:

- the investigative question is narrow;
- a time window or indicator is known;
- the operator needs focused follow-up rather than another broad baseline.

---

## After execution

1. Capture emitted `STATUS`, `RUN_ID`, and artifact paths.
2. Retrieve or review the highest-signal artifact first.
3. Prefer retrieval/review over rerunning collection when the needed artifact already exists.
4. Use one enrichment action at a time.
5. Cleanup only after evidence is safe.

---

## Common mistakes

- mixing endpoint and local command syntax;
- rerunning collection because output was not reviewed;
- treating cleanup as harmless before retrieval;
- interpreting staging or quoting errors as collector logic failures;
- using broad collection when telemetry or a targeted action would answer the question.

---

> Supporting human-readable Knowledge doc. Not part of the DCOIR control plane.

<!-- DCOIR_SOURCE_END {"id":"knowledge.core.elastic_quick_start","sha256":"e57454eb32c912cb641434511164d332daea468aa47440b47d7b17882720a70a"} -->

