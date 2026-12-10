#!/usr/bin/env python3
"""Guard the full PR/push report-contract test step without running it in Draft."""
from __future__ import annotations

from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
SCRIPTS = (
    "test_chatgpt_report_candidate.py",
    "test_chatgpt_report_transition.py",
    "test_chatgpt_report_publication.py",
    "test_chatgpt_exec_authority.py",
    "test_chatgpt_exec_github_claim.py",
    "test_chatgpt_exec_canary_preparation.py",
    "test_chatgpt_exec_canary_policy.py",
    "test_chatgpt_exec_canary_rest.py",
    "test_chatgpt_exec_canary_jobs.py",
    "test_canary_destination_protection.py",
    "test_canary_destination_protection_publication.py",
    "test_canary_report_git_transport.py",
    "test_chatgpt_report_network.py",
    "test_chatgpt_exec_canary_report.py",
    "test_chatgpt_exec_canary_sentinel.py",
    "test_chatgpt_exec_canary_artifacts.py",
    "test_chatgpt_exec_canary_archive.py",
    "test_chatgpt_exec_canary_download.py",
    "test_chatgpt_exec_canary_contents.py",
    "test_chatgpt_exec_canary_publication.py",
    "test_chatgpt_exec_canary_prepare_publication.py",
    "test_chatgpt_exec_canary_publication_approval.py",
    "test_chatgpt_exec_canary_initial_publication.py",
    "test_chatgpt_exec_canary_finalize_authority.py",
    "test_chatgpt_exec_canary_finalize.py",
    "test_chatgpt_exec_canary_runner.py",
    "test_chatgpt_exec_canary_diagnostics.py",
    "test_chatgpt_exec_canary_workflow.py",
)
NAME = "Run ChatGPT report transport contract tests"
INSTALL = (
    "python -m pip install --disable-pip-version-check --no-cache-dir "
    "--only-binary=:all: -r .github/github_actions/tools/requirements-workflow-audit.txt"
)
STEP = (
    f"      - name: {NAME}\n"
    "        shell: bash\n"
    "        run: |\n"
    f"          {INSTALL}\n"
    + "".join(f"          python .github/github_actions/tools/{script}\n"
              for script in SCRIPTS)
)


class UniqueLoader(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key == "<<" or key in result:
                raise yaml.YAMLError("Duplicate, merged or malformed YAML key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def wiring_errors(text: str) -> list[str]:
    try:
        # Use the same pinned YAML dependency as the existing Actions audit.
        data = yaml.load(text, Loader=UniqueLoader)
        jobs = data["jobs"]
        full = jobs["validate"]
        steps = full["steps"]
        if "defaults" in data or "defaults" in full or "continue-on-error" in full:
            return ["Full workflow defaults or failure suppression changed"]
        expected = {"name": NAME, "shell": "bash", "run": INSTALL + "\n" + "".join(
            f"python .github/github_actions/tools/{script}\n" for script in SCRIPTS
        )}
        matching = [(job, i, step) for job, spec in jobs.items()
                    for i, step in enumerate(spec.get("steps", []))
                    if step.get("name") == NAME]
        if len(matching) != 1 or matching[0][0] != "validate" or matching[0][2] != expected:
            return ["Missing or altered full report contract test step"]
        index = matching[0][1]
        if not any(step.get("name") == "Set up workflow runtime" for step in steps[:index]):
            return ["Contract suite must follow runtime setup"]
        for script in SCRIPTS:
            uses = sum(str(step.get("run", "")).count(script)
                       for spec in jobs.values() for step in spec.get("steps", []))
            if uses != 1:
                return ["Report suite must execute exactly once in full validation"]
        return []
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, RecursionError):
        return ["Malformed workflow or missing full validation job"]


class ReportCiWiringTests(unittest.TestCase):
    def test_full_workflows_execute_all_suites(self):
        for name in ("reusable-validate-on-pr.yml", "reusable-validate-on-push.yml"):
            with self.subTest(workflow=name):
                self.assertEqual(wiring_errors((WORKFLOWS / name).read_text(encoding="utf-8")), [])
        for script in SCRIPTS:
            self.assertTrue((Path(__file__).parent / script).is_file(), script)

    def test_pinned_dependency_install_is_required_before_any_full_suite(self):
        for name in ("reusable-validate-on-pr.yml", "reusable-validate-on-push.yml"):
            good = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertEqual(wiring_errors(good), [])
            line = "          " + INSTALL + "\n"
            for bad in (
                good.replace(line, ""),
                good.replace(line, "          pip install PyYAML\n"),
                good.replace(line, line.rstrip() + " || true\n"),
                good.replace(STEP, STEP.replace(line, "") + line),
            ):
                with self.subTest(workflow=name, changed=bad != good):
                    self.assertNotEqual(bad, good)
                    self.assertTrue(wiring_errors(bad))

    def test_all_canary_suites_are_in_the_full_step(self):
        actual = {p.name for pattern in ("test_chatgpt_exec_canary_*.py", "test_canary_*.py")
                  for p in Path(__file__).parent.glob(pattern)}
        self.assertTrue(actual <= set(SCRIPTS), sorted(actual-set(SCRIPTS)))
        self.assertIn("test_canary_report_git_transport.py", SCRIPTS)
        self.assertIn("test_chatgpt_report_network.py", SCRIPTS)
        self.assertEqual(len(SCRIPTS),len(set(SCRIPTS)))

    def test_each_suite_is_required_in_exact_order(self):
        good = "jobs:\n  validate:\n    steps:\n      - name: Set up workflow runtime\n        uses: setup\n" + STEP
        self.assertEqual(wiring_errors(good), [])
        for script in SCRIPTS:
            line=f"          python .github/github_actions/tools/{script}\n"
            with self.subTest(script=script):
                self.assertTrue(wiring_errors(good.replace(line,"")))
                self.assertTrue(wiring_errors(good.replace(line,line+line)))
                self.assertTrue(wiring_errors(good.replace(line,line.rstrip()+" || true\n")))
        lines=STEP.splitlines(keepends=True)
        changed="".join(lines[:3]+[lines[4],lines[3]]+lines[5:])
        self.assertTrue(wiring_errors(good.replace(STEP,changed)))

    def test_rejects_yaml_aliases_and_quoted_failure_suppression(self):
        good = "jobs:\n  validate:\n    steps:\n      - name: Set up workflow runtime\n        uses: setup\n" + STEP + "\n      - name: Next\n        run: echo ok\n"
        for bad in (
            good.replace("    steps:\n", '    "continue-on-error": true\n    steps:\n'),
            good.replace("    steps:\n", "    defaults: {run: {working-directory: other}}\n    steps:\n"),
            good.replace("    steps:\n", "    steps: []\n    steps:\n"),
        ):
            with self.subTest(bad=bad):
                self.assertTrue(wiring_errors(bad))

    def test_rejects_disabled_or_failure_suppressed_steps(self):
        good = "jobs:\n  validate:\n    steps:\n      - name: Set up workflow runtime\n        uses: setup\n" + STEP + "\n      - name: Next\n        run: echo ok\n"
        self.assertEqual(wiring_errors(good), [])
        for bad in (
            good.replace(STEP, ""),
            good.replace("        shell: bash\n", "        if: false\n        shell: bash\n"),
            good.replace("        shell: bash\n", "        continue-on-error: true\n        shell: bash\n"),
            good.replace("    steps:\n", "    continue-on-error: true\n    steps:\n"),
            good.replace("  validate:\n", "  draft_fail_fast:\n"),
            good.replace(SCRIPTS[0], "missing.py"),
            good.replace(SCRIPTS[0] + "\n", SCRIPTS[0] + " || true\n"),
            good.replace(STEP, STEP + "        timeout-minutes: 0\n"),
            good.replace(STEP, STEP + STEP),
        ):
            with self.subTest(bad=bad):
                self.assertTrue(wiring_errors(bad))


if __name__ == "__main__":
    unittest.main()
