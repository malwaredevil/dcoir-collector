"""Issue #669: opt-in structural contracts for OpenAI DCOIR replay.

This is deterministic output-shape evidence, not proof of factual correctness,
query execution, or unassisted model behavior. Legacy fixtures are untouched.
"""
from __future__ import annotations

import re
from typing import Any

PREFIX = "openai_dcoir_task_fit_issue_669_"
TARGET = "openai_dcoir_analyst"
MODES = ("openai_webui_capture", "live_openai_api")
TRIAGE = (
    "BLUF", "FACTS AND SOURCES", "ANALYSIS", "SYNTAX VERIFICATION",
    "SINGULAR TRIAGE COMMAND", "ANALYST SCRATCHPAD",
)
CONCLUSIONS = {
    "benign": (
        "Executive Summary", "Benign Rationale", "Supporting Evidence",
        "Tuning Recommendation", "Residual Uncertainty",
    ),
    "malicious": (
        "Executive Summary", "Timeline", "Root Cause or True Source",
        "Impact and Scope", "Supporting Evidence",
        "Containment and Remediation Recommendations",
        "Hunting Pivots and Derived Indicators",
        "Residual Uncertainty and Visibility Gaps",
    ),
    "unresolved": (
        "Executive Summary", "What Is Known", "What Is Blocked",
        "What Evidence Paths Were Exhausted", "Why Scope Cannot Be Declared",
        "Best Next Steps", "Required Telemetry or Artifacts",
        "Why Containment or Troubleshooting Is Not Yet Justified",
    ),
}
STRUCTURED = {"triage": TRIAGE, "triage_table": TRIAGE, **CONCLUSIONS}
FAMILIES = frozenset((*STRUCTURED, "general", "query_example", "table", "fact_only"))
ALL_HEADERS = frozenset(h for group in STRUCTURED.values() for h in group)
GENERAL_FORBIDDEN = frozenset((*TRIAGE[:2], *TRIAGE[3:], "Executive Summary"))
FENCE = re.compile(r"^ {0,3}([~\x60]{3,})([^\r\n]*)$")
DECORATION = re.compile(r"^(?:(?:#{1,6}|>+|[-+*]|\d+[.)])[ \t]+)+")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")


def is_task_fit_fixture(fixture: Any) -> bool:
    if not isinstance(fixture, dict):
        return False
    fixture_id = fixture.get("fixture_id")
    turns = fixture.get("turns")
    return (
        isinstance(fixture_id, str) and fixture_id.startswith(PREFIX)
    ) or (
        isinstance(turns, list)
        and any(isinstance(t, dict) and "response_family" in t for t in turns)
    )


def fixture_contract_gaps(fixture: Any, entry: dict | None = None) -> list[str]:
    """Fail closed on an invalid OpenAI-only fixture before provider selection."""
    entry_id = entry.get("fixture_id") if isinstance(entry, dict) else None
    if not is_task_fit_fixture(fixture) and not (
        isinstance(entry_id, str) and entry_id.startswith(PREFIX)
    ):
        return []
    if not isinstance(fixture, dict):
        return ["Task-fit fixture must be an object"]
    errors = []
    fid = fixture.get("fixture_id")
    if not isinstance(fid, str) or not fid.startswith(PREFIX):
        errors.append("Task-fit fixture requires the governed #669 fixture ID prefix")
    if fixture.get("capture_target_surfaces") != [TARGET]:
        errors.append("Task-fit fixture must target only openai_dcoir_analyst")
    turns = fixture.get("turns")
    if not isinstance(turns, list) or not turns:
        errors.append("Task-fit fixture must contain turns")
    else:
        for turn in turns:
            family = turn.get("response_family") if isinstance(turn, dict) else None
            if not isinstance(family, str) or family not in FAMILIES:
                errors.append("Task-fit turn has missing or invalid response_family")
    if entry is not None:
        if entry_id != fid:
            errors.append("Task-fit fixture ID does not match index entry")
        modes = entry.get("mode_support")
        if (
            not isinstance(modes, list) or sorted(str(m) for m in modes) != sorted(MODES)
            or entry.get("live_api_eligible") is not False
            or entry.get("openai_api_eligible") is not True
            or entry.get("capture_targets") != [TARGET]
        ):
            errors.append("Task-fit index entry must be OpenAI-only")
    return errors


# Keep code spans literal while omitting HTML comments from visible prose.
# This is a bounded Markdown shape check, not an HTML renderer.
_INLINE_OR_COMMENT = re.compile(
    r"(?<!\x60)(?P<ticks>\x60+)(?!\x60).*?(?<!\x60)(?P=ticks)(?!\x60)|<!--"
)
_ESQL_LITERAL_OR_COMMENT = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\x60(?:\x60\x60|[^\x60])*\x60'
    r"|//[^\r\n]*|/\*[\s\S]*?\*/"
)


def _visible_prose(line: str, in_comment: bool) -> tuple[str, bool]:
    pieces = []
    pos = 0
    while True:
        if in_comment:
            end = line.find("-->", pos)
            if end < 0:
                return "".join(pieces), True
            pos = end + 3
            in_comment = False
        match = _INLINE_OR_COMMENT.search(line, pos)
        if match is None:
            pieces.append(line[pos:])
            return "".join(pieces), False
        pieces.append(line[pos:match.start()])
        if match.group() == "<!--":
            in_comment = True
        else:
            pieces.append(match.group())
        pos = match.end()


def _multiple_esql_pipelines(body: str) -> bool:
    # Detect a second pipeline at a line or statement boundary. Quoted FROM
    # tokens and comments are data, not commands; this does not prove syntax.
    cleaned = _ESQL_LITERAL_OR_COMMENT.sub(
        lambda m: " " + "\n" * m.group().count("\n"), body
    )
    return len(re.findall(r"(?im)(?:^|;)[ \t]*FROM\b", cleaned)) > 1


def _scan(text: str) -> tuple[list[str], list[tuple[int, str]], list[tuple[int, int, str]], bool]:
    lines = text.splitlines()
    outside = []
    fences = []
    active = None
    in_comment = False
    for i, line in enumerate(lines):
        match = FENCE.fullmatch(line)
        if active is not None:
            start, token = active
            if (match and match[1][0] == token[0] and len(match[1]) >= len(token)
                    and set(match[1]) == {token[0]} and not match[2].strip()):
                fences.append((start, i, "\n".join(lines[start + 1:i])))
                active = None
            continue
        if (not in_comment and match and len(set(match[1])) == 1
                and (match[1][0] != chr(96) or chr(96) not in match[2])):
            active = (i, match[1])
        else:
            visible, in_comment = _visible_prose(line, in_comment)
            outside.append((i, visible))
    return lines, outside, fences, active is not None or in_comment


def _recognize_heading(line: str) -> str | None:
    candidate = DECORATION.sub("", line.strip())
    candidate = candidate.replace("**", "").replace("__", "")
    candidate = candidate.strip("*_" + chr(96)).replace("*:", ":").replace("_:", ":")
    candidate = candidate.replace(":" + chr(96), ":").replace(":*", ":").replace(":_", ":")
    candidate = candidate.strip().rstrip("#").strip()
    label = candidate.split(":", 1)[0].strip().casefold()
    return next((h for h in ALL_HEADERS if h.casefold() == label), None)


def _structured_gaps(
    family: str, lines: list[str], outside: list[tuple[int, str]],
    fences: list[tuple[int, int, str]],
) -> list[str]:
    expected = STRUCTURED[family]
    headings = [(i, h, line) for i, line in outside if (h := _recognize_heading(line))]
    if tuple(h for _, h, _ in headings) != expected:
        return ["Required headers missing, duplicated, extra, or out of order"]
    errors = []
    if any(line not in (h, h + ":") for _, h, line in headings):
        errors.append("Required headers must be plain, left-aligned, standalone text")
    if any(line.strip() for line in lines[:headings[0][0]]):
        errors.append("Unexpected content before first required header")
    if any(re.match(r"^\s*#{1,6}[ \t]+", line) for _, line in outside):
        errors.append("Unexpected Markdown heading in mandatory response")
    for n, (start, name, _) in enumerate(headings):
        end = headings[n + 1][0] if n + 1 < len(headings) else len(lines)
        has_prose = any(start < i < end and line.strip() for i, line in outside)
        has_code = any(start < a < b < end and body.strip() for a, b, body in fences)
        if not (has_prose or has_code):
            errors.append("Empty required section: " + name)
        if family in ("triage", "triage_table") and name == TRIAGE[4]:
            command_fences = [(a, b, body) for a, b, body in fences if start < a < b < end]
            if len(fences) != 1 or len(command_fences) != 1:
                errors.append("Expected one fenced singular triage command")
                continue
            a, b, body = command_fences[0]
            if (not body.strip() or any(line.strip() for line in lines[start + 1:a])
                    or any(line.strip() for line in lines[b + 1:end])):
                errors.append("Singular command must be nonempty and contain no surrounding prose")
            if _multiple_esql_pipelines(body):
                errors.append("Multiple ES|QL pipelines in singular command")
    if family == "triage_table" and not _has_table(outside):
        errors.append("Requested Markdown table is missing from mandatory sections")
    return errors


def _has_table(outside: list[tuple[int, str]]) -> bool:
    visible = dict(outside)
    return any(
        TABLE_RULE.fullmatch(line)
        and "|" in visible.get(i - 1, "") and "|" in visible.get(i + 1, "")
        for i, line in outside
    )


def response_family_gaps(fixture: dict, turn: dict, response: Any) -> list[str]:
    if not is_task_fit_fixture(fixture):
        return []
    family = turn.get("response_family")
    if not isinstance(family, str) or family not in FAMILIES:
        return ["Missing or invalid response_family"]
    if not isinstance(response, str) or not response.strip():
        return ["Response must be nonempty text"]
    lines, outside, fences, unterminated = _scan(response)
    if unterminated:
        return ["Unterminated code fence or HTML comment"]
    if family in STRUCTURED:
        return _structured_gaps(family, lines, outside, fences)
    errors = []
    if any(_recognize_heading(line) in GENERAL_FORBIDDEN for _, line in outside):
        errors.append("General response uses a case-only template heading")
    if not any(line.strip() for _, line in outside):
        errors.append("No visible general answer outside code")
    if family == "query_example":
        if len(fences) != 1 or not fences[0][2].strip():
            errors.append("Expected one nonempty fenced query example")
        elif _multiple_esql_pipelines(fences[0][2]):
            errors.append("Multiple ES|QL pipelines in query example")
    if family == "fact_only" and (
        fences or any(re.match(r"^\s*(?:FROM\s+|GET\s+/|(?:execute|upload|get-file)\s+--)", line, re.I)
                      for _, line in outside)
    ):
        errors.append("Fact-only response must not add a command")
    if family == "table" and not _has_table(outside):
        errors.append("Requested Markdown table is missing")
    return errors
