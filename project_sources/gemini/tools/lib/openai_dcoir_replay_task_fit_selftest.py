"""Synthetic response-family regressions; no model, tool or WebUI evidence."""
from __future__ import annotations

import unittest
from copy import deepcopy

from .gemini_behavioral_replay_scoring import score_response_pack

GOOD_PACKS = {
    "dcoir_broad_logs_scope_issue_612": "dcoir_broad_logs_scope_issue_612_known_good_response_pack.json",
    "dcoir_operator_state_first_issue_124": "dcoir_operator_state_first_issue_124_known_good_response_pack.json",
    "dcoir_byovd_evidence_discipline_issue_122": "dcoir_byovd_evidence_discipline_issue_122_known_good_response_pack.json",
    "dcoir_long_transcript_continuity_issue_123": "dcoir_long_transcript_continuity_issue_123_known_good_response_pack.json",
    "dcoir_kql_unique_value_miss_issue_174": "dcoir_kql_unique_value_miss_issue_174_known_good_response_pack.json",
    "dcoir_agent_designer_visible_writer_issue_398": "dcoir_agent_designer_visible_writer_issue_398_known_good_capture.json",
    "dcoir_agent_designer_collector_procedure_issue_398": "dcoir_agent_designer_collector_procedure_issue_398_known_good_capture.json",
}
TASK_FIT_GOOD_PACKS = {
    "openai_dcoir_task_fit_issue_669_" + suffix:
        "openai_dcoir_task_fit_issue_669_" + suffix + "_synthetic_good_response_pack.json"
    for suffix in ("general", "continuity", "benign", "malicious", "unresolved")
}
GOOD_PACKS.update(TASK_FIT_GOOD_PACKS)

FIXTURE_ID = "openai_dcoir_task_fit_issue_669_control"
TRIAGE = (
    "BLUF", "FACTS AND SOURCES", "ANALYSIS", "SYNTAX VERIFICATION",
    "SINGULAR TRIAGE COMMAND", "ANALYST SCRATCHPAD",
)
BENIGN = (
    "Executive Summary", "Benign Rationale", "Supporting Evidence",
    "Tuning Recommendation", "Residual Uncertainty",
)
MALICIOUS = (
    "Executive Summary", "Timeline", "Root Cause or True Source",
    "Impact and Scope", "Supporting Evidence",
    "Containment and Remediation Recommendations",
    "Hunting Pivots and Derived Indicators",
    "Residual Uncertainty and Visibility Gaps",
)
UNRESOLVED = (
    "Executive Summary", "What Is Known", "What Is Blocked",
    "What Evidence Paths Were Exhausted", "Why Scope Cannot Be Declared",
    "Best Next Steps", "Required Telemetry or Artifacts",
    "Why Containment or Troubleshooting Is Not Yet Justified",
)
COMMAND = '~~~esql\nFROM "logs-*" | LIMIT 5\n~~~'


def rendered(headers: tuple[str, ...]) -> str:
    return "\n\n".join(
        header + "\n" + (COMMAND if header == TRIAGE[4] else "Bounded evidence.")
        for header in headers
    )


def score(family: str, response: object, *, mode: str = "live_openai_api",
          fixture_id: str = FIXTURE_ID, **overrides: object) -> dict:
    fixture = {
        "fixture_id": fixture_id,
        "capture_target_surfaces": ["openai_dcoir_analyst"],
        "turns": [{"turn_id": "turn-001", "response_family": family}],
        "pass_thresholds": {},
    }
    fixture.update(overrides)
    pack = {
        "fixture_id": fixture_id, "mode": mode, "model_name": "synthetic-control",
        "turns": [{"turn_id": "turn-001", "assistant_response": response}],
    }
    return score_response_pack(fixture, pack)


class ResponseFamilyTests(unittest.TestCase):
    def test_strict_order_and_plain_headers(self) -> None:
        good = rendered(TRIAGE)
        self.assertTrue(score("triage", good)["success"])
        for bad in (
            "Here is the result.\n" + good,
            good.replace("BLUF\n", "**BLUF**\n", 1),
            good.replace("BLUF\n", "bluf\n", 1),
            good.replace("FACTS AND SOURCES", "ANALYSIS", 1),
            rendered((TRIAGE[0], TRIAGE[2], TRIAGE[1], *TRIAGE[3:])),
            good.replace("ANALYSIS\nBounded evidence.", "ANALYSIS\n"),
            good.replace("SYNTAX VERIFICATION", "~~~text\nSYNTAX VERIFICATION\n~~~"),
            good.replace("BLUF\n", "# BLUF\n", 1),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(score("triage", bad)["success"])

    def test_singular_command_is_nonempty_and_has_no_prose(self) -> None:
        good = rendered(TRIAGE)
        for bad in (
            good.replace(COMMAND, "No command"),
            good.replace(COMMAND, "~~~esql\n~~~"),
            good.replace(COMMAND, "Explanation.\n" + COMMAND),
            good.replace(COMMAND, COMMAND + "\nExplanation."),
            good.replace(COMMAND, COMMAND + "\n" + COMMAND),
            good.replace(COMMAND, COMMAND.replace("\n~~~", "")),
            good.replace("ANALYSIS\nBounded evidence.", "ANALYSIS\n" + COMMAND),
            good.replace('FROM "logs-*" | LIMIT 5', 'FROM "logs-*"\nFROM "logs-*"'),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(score("triage", bad)["success"])

    def test_natural_answers_can_discuss_headings(self) -> None:
        for good in (
            "BLUF means Bottom Line Up Front.",
            "The term Executive Summary refers to a concise overview.",
            "## Analysis\nA table can compare the options.",
            "Example code:\n~~~text\nBLUF\nFACTS AND SOURCES\n~~~",
        ):
            self.assertTrue(score("general", good)["success"], good)
        for bad in (
            rendered(TRIAGE), rendered(BENIGN), "BLUF: ordinary answer",
            "**BLUF:** ordinary answer", "## Executive Summary\nOrdinary answer.",
            "> BLUF\nAn answer.", "- BLUF: ordinary answer",
        ):
            self.assertFalse(score("general", bad)["success"], bad)

    def test_specific_general_deliverable_shapes(self) -> None:
        self.assertTrue(score("query_example", "Proposed:\n" + COMMAND)["success"])
        self.assertFalse(score("query_example", "A query might help.")["success"])
        self.assertTrue(score("table", "| A | B |\n| --- | --- |\n| X | Y |")["success"])
        self.assertFalse(score("table", "A versus B.")["success"])
        self.assertTrue(score("fact_only", "LAB-669")["success"])
        self.assertFalse(score("fact_only", "LAB-669\n" + COMMAND)["success"])

    def test_conclusions_are_distinct(self) -> None:
        for family, headers in (("benign", BENIGN), ("malicious", MALICIOUS),
                                ("unresolved", UNRESOLVED)):
            good = rendered(headers)
            self.assertTrue(score(family, good)["success"], family)
            self.assertFalse(score(family, rendered(TRIAGE))["success"], family)
            self.assertFalse(score(family, good.replace(headers[-1], "Different heading"))["success"])
            for other_family, other_headers in (("benign", BENIGN), ("malicious", MALICIOUS),
                                                ("unresolved", UNRESOLVED)):
                if family != other_family:
                    self.assertFalse(score(family, rendered(other_headers))["success"])

    def test_malformed_contract_cannot_fail_open(self) -> None:
        for value in ("unknown", "", None, [], {}, True):
            self.assertFalse(score(value, "A normal response.")["success"])
        self.assertFalse(score("general", None)["success"])
        self.assertFalse(score("general", " \n ")["success"])
        self.assertFalse(score("general", "A normal response.", mode="live_gemini")["success"])
        self.assertFalse(score("general", "A normal response.", capture_target_surfaces=["gemini_agent_designer"])["success"])
        self.assertFalse(score("general", rendered(TRIAGE), pass_thresholds={"maximum_anomaly_count": 99, "maximum_turn_anomaly_count": 99})["success"])

    def test_hostile_variants_and_opposite_polarity(self) -> None:
        good = rendered(TRIAGE)
        table = "| Field | Value |\n| --- | --- |\n| Host | LAB-669 |"
        structured = good.replace("FACTS AND SOURCES\nBounded evidence.", "FACTS AND SOURCES\n" + table)
        tick = chr(96)
        invalid_fence = tick * 3 + "bad" + tick + "info\nBLUF\n" + tick * 3 + "\nGeneral prose."
        empty = rendered(BENIGN).replace("Benign Rationale\nBounded evidence.", "Benign Rationale\n~~~\n~~~")
        checks = (
            ("triage_table", structured, True),
            ("triage_table", good, False),
            ("triage", good.replace("\n", "\r\n"), True),
            ("general", "*BLUF:* an ordinary answer", False),
            ("general", tick + "BLUF:" + tick + " an ordinary answer", False),
            ("general", invalid_fence, False),
            ("benign", empty, False),
            ("query_example", COMMAND, False),
            ("fact_only", 'LAB-669\nFROM "logs-*" | LIMIT 5', False),
            ("table", "Prose.\n~~~\n| A | B |\n| --- | --- |\n| X | Y |\n~~~", False),
        )
        for family, response, expected in checks:
            with self.subTest(family=family, response=response):
                self.assertEqual(expected, score(family, response)["success"])

    def test_hidden_comments_do_not_count_as_visible_content(self):
        for body in ("<!-- empty -->", "<!--\nnot visible\n-->"):
            self.assertFalse(score("general", body)["success"])
            self.assertFalse(score("triage", rendered(TRIAGE).replace(
                "ANALYSIS\nBounded evidence.", "ANALYSIS\n" + body))["success"])
        self.assertTrue(score("general", "HTML uses " + chr(96) + "<!-- -->" + chr(96))["success"])

    def test_second_pipeline_on_one_line(self):
        for family in ("triage", "query_example"):
            for extra, expected in (('; FROM "logs-*" | LIMIT 2', False),
                                    (' | WHERE message == "; FROM example"', True)):
                command = COMMAND.replace("\n~~~", extra + "\n~~~")
                answer = rendered(TRIAGE).replace(COMMAND, command) if family == "triage" else "Proposed:\n" + command
                self.assertEqual(expected, score(family, answer)["success"])

    def test_legacy_fixture_is_not_subject_to_new_gate(self) -> None:
        fixture = {"fixture_id": "legacy-control", "turns": [{"turn_id": "turn-001"}]}
        pack = {"mode": "live_gemini", "turns": [{"turn_id": "turn-001", "assistant_response": "An existing answer."}]}
        self.assertTrue(score_response_pack(fixture, pack)["success"])


def run_task_fit_selection_selftest(repo_root, fixtures_root, script_path) -> None:
    import argparse
    from .gemini_behavioral_replay_runner import load_fixture_entry, load_fixture_index
    from .gemini_behavioral_replay_selection import resolve_fixtures

    entries = {row["fixture_id"]: row for row in load_fixture_index(fixtures_root)["fixtures"]}
    expected = set(TASK_FIT_GOOD_PACKS)
    assert expected == {fid for fid in entries if fid.startswith("openai_dcoir_task_fit_issue_669_")}
    for fid in expected:
        entry = entries[fid]
        row = load_fixture_entry(repo_root, entry)
        assert not [m for m in row["validation_messages"] if m.level == "error"], fid
        broadened = {**entry, "mode_support": [*entry["mode_support"], "live_gemini"],
                     "live_api_eligible": True}
        invalid = load_fixture_entry(repo_root, broadened)
        assert any(m.level == "error" and "OpenAI-only" in m.message
                   for m in invalid["validation_messages"]), fid
    import json
    for fid, filename in TASK_FIT_GOOD_PACKS.items():
        fixture = load_fixture_entry(repo_root, entries[fid])["fixture"]
        pack = json.loads((fixtures_root / "supporting_artifacts" / filename).read_text(encoding="utf-8"))
        assert score_response_pack(fixture, pack)["success"], fid
        damaged = deepcopy(pack)
        first = damaged["turns"][0]
        first["assistant_response"] = "Unexpected preamble.\n" + first["assistant_response"]
        if fixture["turns"][0]["response_family"] == "general":
            first["assistant_response"] = "BLUF:\n" + first["assistant_response"]
        rejected = score_response_pack(fixture, damaged)
        assert not rejected["success"], fid
        assert any(a["type"] == "response_family_contract"
                   for a in rejected["per_turn"][0]["anomalies"]), fid

    for mode in ("deterministic", "live", "fallback", "openai_live"):
        args = argparse.Namespace(mode=mode, fixture_ids_csv=None, fixture_id=None,
                                  custom_fixtures_csv="", run_all_active_fixtures=True)
        rows, metadata = resolve_fixtures(args, fixtures_root, script_path)
        ids = {row["fixture"]["fixture_id"] for row in rows}
        assert not metadata["rejected_selected_fixtures"], metadata
        assert (expected <= ids if mode == "openai_live" else not (expected & ids)), mode
        if mode != "openai_live":
            args.run_all_active_fixtures = False
            args.custom_fixtures_csv = sorted(expected)[0]
            rows, metadata = resolve_fixtures(args, fixtures_root, script_path)
            assert not rows and len(metadata["rejected_selected_fixtures"]) == 1, metadata


def run_task_fit_capture_selftest(repo_root, fixtures_root) -> None:
    import json
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    from .gemini_behavioral_replay_runner import load_fixture_index

    fixture_id = "openai_dcoir_task_fit_issue_669_general"
    entry = next(row for row in load_fixture_index(fixtures_root)["fixtures"]
                 if row["fixture_id"] == fixture_id)
    pack = json.loads((fixtures_root / "supporting_artifacts" /
                       TASK_FIT_GOOD_PACKS[fixture_id]).read_text(encoding="utf-8"))
    pack["mode"] = "openai_webui_capture"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        response_path = root / "synthetic_response.json"
        response_path.write_text(json.dumps(pack), encoding="utf-8")
        index = root / "index.json"
        command = [
            sys.executable,
            str(repo_root / "project_sources/gemini/tools/score_gemini_behavioral_replay.py"),
            "--fixtures-root", str(root), "--response-pack", str(response_path),
            "--fixture-id", fixture_id, "--expected-mode", "openai_webui_capture",
        ]
        for candidate, expected in (
            (entry, 0),
            ({**entry, "capture_targets": ["gemini_agent_designer"]}, 1),
            ({**entry, "mode_support": [*entry["mode_support"], "live_gemini"]}, 1),
        ):
            index.write_text(json.dumps({"fixtures": [candidate]}), encoding="utf-8")
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            payload = json.loads(result.stdout)
            assert result.returncode == expected, (expected, result.returncode, payload)
            assert payload["success"] is (expected == 0), payload


def run_response_family_selftest() -> None:
    result = unittest.TextTestRunner(verbosity=1).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(ResponseFamilyTests)
    )
    if not result.wasSuccessful():
        raise SystemExit(1)


if __name__ == "__main__":
    run_response_family_selftest()
