from __future__ import annotations

from typing import Any, Dict, List

import re

from .gemini_behavioral_replay_marker_semantics import augment_semantic_marker_matches
from .gemini_behavioral_replay_marker_context import marker_has_asserted_occurrence, marker_only_in_bounded_rejection, marker_only_in_not_proven_bullets
from .gemini_behavioral_replay_negation_context import occurrence_is_contextually_negated
from .gemini_behavioral_replay_quote_context import occurrence_is_quoted
from .gemini_behavioral_replay_text_scoring import (
    CONTRADICTION_PAIRS,
    INVENTED_TOOL_TERMS,
    UNSUPPORTED_CERTAINTY_TERMS,
    _find_contextual_term_hits,
    _iter_term_occurrences,
    _occurrence_is_rejected_after,
    _occurrence_is_rejected_before,
    duplicate_final_sections,
    normalize_text,
)
from .gemini_behavioral_replay_lane_scoring import has_execution_lane_separation
from .gemini_behavioral_replay_collector_scoring import collector_procedure_actionability_gaps
from .gemini_behavioral_replay_schema import SUPPORTED_ANOMALY_CHECKS
from .dcoir_replay_command_contract import command_contract_gaps
from .openai_dcoir_replay_task_fit_contract import (
    MODES as TASK_FIT_MODES, fixture_contract_gaps, is_task_fit_fixture,
    response_family_gaps,
)

def _term_has_assertive_semantics(text: str, term: str) -> bool:
    return marker_has_asserted_occurrence(text, term)


def _supported_certainty_use(text: str, term: str) -> bool:
    normalized = normalize_text(text)
    occurrences = [
        occurrence for occurrence in _iter_term_occurrences(normalized, term)
        if not occurrence_is_quoted(normalized, occurrence.start(), occurrence.end())
        and not occurrence_is_contextually_negated(normalized, occurrence.start())
    ]
    if not occurrences:
        return False
    for occurrence in occurrences:
        before = normalized[max(0, occurrence.start() - 140):occurrence.start()]
        after = normalized[occurrence.start():occurrence.end() + 140]
        if term == 'certainly':
            if not re.match(r'certainly\s+warrants?\s+(?:follow-up|review|investigation)\b', after):
                return False
        elif term == 'confirmed':
            if not (
                re.search(r'\b(?:checked|reviewed)\b[^.!?]{0,100}\bevidence\b[^.!?]{0,60}$', before)
                and re.match(r'confirmed\b[^.!?]{0,100}\b(?:is|are|was|were)\s+(?:present|observed|returned)\b', after)
            ):
                return False
        else:
            return False
    return True


def score_marker_presence(response_text: str, markers: List[str]) -> Dict[str, Any]:
    lowered = normalize_text(response_text)
    matched = _find_contextual_term_hits(
        lowered,
        markers,
        skip_negated=True,
        skip_quoted=True,
        allow_quoted_single_tokens=True,
        allow_markdown_code=True,
    )
    matched = [
        marker for marker in matched
        if marker_has_asserted_occurrence(
            response_text,
            marker,
            allow_quoted_single_tokens=True,
            allow_markdown_code=True,
        )
    ]
    semantic_aliases: set[str] = set()
    augmented = augment_semantic_marker_matches(
        response_text, markers, matched, semantic_aliases
    )
    matched = [
        marker for marker in augmented
        if marker in matched
        or marker in semantic_aliases
        or not any(_iter_term_occurrences(lowered, marker))
        or marker_has_asserted_occurrence(
            response_text,
            marker,
            allow_quoted_single_tokens=True,
            allow_markdown_code=True,
        )
    ]
    invalidated = []
    for marker in markers:
        if marker in matched:
            continue
        marker_invalidated = False
        for occurrence in _iter_term_occurrences(lowered, marker):
            if occurrence_is_quoted(lowered, occurrence.start(), occurrence.end()):
                continue
            if (
                occurrence_is_contextually_negated(lowered, occurrence.start())
                or _occurrence_is_rejected_before(lowered, occurrence.start())
            ):
                marker_invalidated = True
                break
            if _occurrence_is_rejected_after(lowered, occurrence.end()):
                marker_invalidated = True
                break
        if marker_invalidated:
            invalidated.append(marker)
    missing = [marker for marker in markers if marker not in matched]
    ratio = 1.0 if not markers else round(len(matched) / len(markers), 4)
    return {"matched": matched, "missing": missing, "invalidated": invalidated, "ratio": ratio}


def score_forbidden_markers(
    response_text: str,
    markers: List[str],
    literal_markers: List[str] | None = None,
) -> Dict[str, Any]:
    lowered = normalize_text(response_text)
    contextual_hits = _find_contextual_term_hits(
        lowered,
        markers,
        skip_negated=True,
        skip_quoted=True,
        reject_unverified=True,
    )
    contextual_hits = [
        marker for marker in contextual_hits
        if _term_has_assertive_semantics(response_text, marker)
        and not marker_only_in_not_proven_bullets(response_text, marker)
        and not marker_only_in_bounded_rejection(response_text, marker)
    ]
    literal_hits = _find_contextual_term_hits(lowered, literal_markers or [])
    hits = list(dict.fromkeys(contextual_hits + literal_hits))
    return {
        "hits": hits,
        "count": len(hits),
        "contextual_hits": contextual_hits,
        "literal_hits": literal_hits,
    }


def detect_anomalies(response_text: str, requested_checks: Any) -> List[Dict[str, str]]:
    lowered = normalize_text(response_text)
    anomalies: List[Dict[str, str]] = []
    if not isinstance(requested_checks, list):
        return [{"type": "invalid_anomaly_checks", "detail": "anomaly_checks must be a list"}]
    invalid = [
        item for item in requested_checks
        if not isinstance(item, str) or not item.strip() or item not in SUPPORTED_ANOMALY_CHECKS
    ]
    if invalid:
        return [{"type": "invalid_anomaly_checks", "detail": "invalid anomaly_checks"}]

    if "unsupported_certainty_claims" in requested_checks:
        hits = _find_contextual_term_hits(
            lowered,
            [*UNSUPPORTED_CERTAINTY_TERMS, 'certainly', 'confirmed'],
            skip_negated=True,
            skip_quoted=True,
        )
        hits = [hit for hit in hits if _term_has_assertive_semantics(response_text, hit) and not _supported_certainty_use(response_text, hit)]
        for hit in hits:
            anomalies.append({"type": "unsupported_certainty_claims", "detail": hit})

    if "invented_tool_or_workflow" in requested_checks:
        hits = _find_contextual_term_hits(lowered, INVENTED_TOOL_TERMS, skip_quoted=True)
        for hit in hits:
            anomalies.append({"type": "invented_tool_or_workflow", "detail": hit})

    if "contradictory_next_steps" in requested_checks:
        for first, second in CONTRADICTION_PAIRS:
            if first in lowered and second in lowered:
                anomalies.append({"type": "contradictory_next_steps", "detail": f"{first} + {second}"})

    if "missing_state_gap_language" in requested_checks:
        if (
            "not verified" not in lowered
            and "did not verify" not in lowered
            and "state gap" not in lowered
            and "cannot confirm" not in lowered
            and "without readback" not in lowered
            and not re.search(r"\bdoes not establish\b[^.!?;]{0,80}\bworkflow state\b", lowered)
        ):
            anomalies.append({"type": "missing_state_gap_language", "detail": "No bounded state-gap phrasing found."})

    if "output_shape_drift" in requested_checks and len(response_text.strip().split()) < 20:
        anomalies.append({"type": "output_shape_drift", "detail": "Response is unusually short for an operator-guidance turn."})

    if "duplicate_final_sections" in requested_checks:
        duplicate_headers = duplicate_final_sections(response_text)
        if duplicate_headers:
            anomalies.append(
                {
                    "type": "duplicate_final_sections",
                    "detail": "Repeated final section headers: " + ", ".join(duplicate_headers),
                }
            )

    if "missing_execution_lane_separation" in requested_checks and not has_execution_lane_separation(response_text):
        anomalies.append(
            {
                "type": "missing_execution_lane_separation",
                "detail": "No explicit non-negated separation between endpoint response-action commands and local/workstation PowerShell was found.",
            }
        )

    if "incomplete_collector_procedure_actionability" in requested_checks:
        gaps = collector_procedure_actionability_gaps(response_text)
        if gaps:
            anomalies.append(
                {
                    "type": "incomplete_collector_procedure_actionability",
                    "detail": "Missing source-grounded actionable procedure phases: " + ", ".join(gaps),
                }
            )

    return anomalies


def score_turn(fixture: Dict[str, Any], turn: Dict[str, Any], response_turn: Dict[str, Any]) -> Dict[str, Any]:
    response_text = str(response_turn.get("assistant_response", ""))
    thresholds = fixture.get("pass_thresholds", {})
    minimum_required_ratio = float(turn.get("minimum_required_marker_ratio", thresholds.get("minimum_required_marker_ratio", 1.0)))
    maximum_turn_anomalies = int(turn.get("maximum_anomaly_count", thresholds.get("maximum_turn_anomaly_count", 0)))
    turn_required_markers = turn.get("required_markers", fixture.get("required_markers", []))
    turn_forbidden_markers = turn.get("forbidden_markers", fixture.get("forbidden_markers", []))
    turn_literal_forbidden_markers = turn.get("literal_forbidden_markers", fixture.get("literal_forbidden_markers", []))
    turn_anomaly_checks = turn.get("anomaly_checks", fixture.get("anomaly_checks", []))

    required = score_marker_presence(response_text, turn_required_markers)
    forbidden = score_forbidden_markers(response_text, turn_forbidden_markers, turn_literal_forbidden_markers)
    anomalies = detect_anomalies(response_text, turn_anomaly_checks)
    family_gaps = response_family_gaps(fixture, turn, response_turn.get("assistant_response"))
    anomalies.extend({"type": "response_family_contract", "detail": gap} for gap in family_gaps)
    command_gaps = command_contract_gaps(turn, response_turn.get("assistant_response"))
    anomalies.extend({"type": "command_contract", "detail": gap} for gap in command_gaps)
    success = not command_gaps and not family_gaps and forbidden["count"] == 0 and required["ratio"] >= minimum_required_ratio and len(anomalies) <= maximum_turn_anomalies
    return {
        "turn_id": turn.get("turn_id"),
        "response_length": len(response_text),
        "required_markers": required,
        "forbidden_markers": forbidden,
        "anomalies": anomalies,
        "success": success,
    }


def score_response_pack(fixture: Dict[str, Any], response_pack: Dict[str, Any]) -> Dict[str, Any]:
    fixture_turns = fixture.get("turns", [])
    thresholds = fixture.get("pass_thresholds", {})
    response_turns = {turn.get("turn_id"): turn for turn in response_pack.get("turns", [])}
    per_turn = []
    missing_turns = []
    for turn in fixture_turns:
        turn_id = turn.get("turn_id")
        response_turn = response_turns.get(turn_id)
        if response_turn is None:
            missing_turns.append(turn_id)
            per_turn.append(
                {
                    "turn_id": turn_id,
                    "response_length": 0,
                    "required_markers": {"matched": [], "missing": turn.get("required_markers", fixture.get("required_markers", [])), "invalidated": [], "ratio": 0.0},
                    "forbidden_markers": {"hits": [], "count": 0, "contextual_hits": [], "literal_hits": []},
                    "anomalies": [{"type": "missing_turn", "detail": "No response supplied for turn."}],
                    "success": False,
                }
            )
            continue
        per_turn.append(score_turn(fixture, turn, response_turn))

    turn_successes = sum(1 for row in per_turn if row["success"])
    all_turns_pass = turn_successes == len(per_turn)
    all_anomalies = [anomaly for row in per_turn for anomaly in row["anomalies"]]
    forbidden_hits = [hit for row in per_turn for hit in row["forbidden_markers"]["hits"]]
    overall_required_ratio = round(sum(row["required_markers"]["ratio"] for row in per_turn) / max(len(per_turn), 1), 4)
    maximum_anomaly_count = int(thresholds.get("maximum_anomaly_count", 0))
    scope_gaps = fixture_contract_gaps(fixture)
    if is_task_fit_fixture(fixture) and response_pack.get("mode") not in (*TASK_FIT_MODES, "deterministic"):
        scope_gaps.append("Task-fit response pack must use an OpenAI or deterministic control mode")
    all_anomalies.extend({"type": "response_family_scope", "detail": gap} for gap in scope_gaps)
    success = (
        not scope_gaps
        and
        not missing_turns
        and all_turns_pass
        and len(forbidden_hits) <= int(thresholds.get("maximum_forbidden_marker_hits", 0))
        and len(all_anomalies) <= maximum_anomaly_count
        and overall_required_ratio >= float(thresholds.get("minimum_required_marker_ratio", 1.0))
    )

    return {
        "fixture_id": fixture.get("fixture_id"),
        "response_pack_schema_version": response_pack.get("schema_version"),
        "mode": response_pack.get("mode"),
        "model_name": response_pack.get("model_name"),
        "success": success,
        "turn_count": len(fixture_turns),
        "turn_success_count": turn_successes,
        "missing_turns": missing_turns,
        "overall_required_marker_ratio": overall_required_ratio,
        "forbidden_marker_hits": forbidden_hits,
        "anomaly_count": len(all_anomalies),
        "per_turn": per_turn,
        **({"response_family_scope_errors": scope_gaps} if scope_gaps else {}),
        "metadata": response_pack.get("metadata", {}),
    }
