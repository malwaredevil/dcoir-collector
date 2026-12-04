"""Regression guards for the retired reviewer and surviving validation."""
import re
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
VALIDATION = ".github/scripts/validation"
SHARED_TOOLS = (
    "validate-codex-local.sh",
    "validate-codeql-security-workflow.py",
    "read-pr-validation-state.py",
    "read_pr_validation_state_selftest.py",
    "validate-windows-powershell-51.ps1",
    "test-collector-fullregression-mission-readiness.ps1",
    "audit_generated_evidence.py",
    "test_audit_generated_evidence.py",
)


def source(path):
    return (ROOT / path).read_text(encoding="utf-8").replace(chr(92), "/")


class RetiredReviewerCleanupTests(unittest.TestCase):
    def test_shared_validation_tools_and_callers_survive(self):
        for name in SHARED_TOOLS:
            with self.subTest(tool=name):
                self.assertTrue((ROOT / VALIDATION / name).is_file())
        callers = {
            "reusable-windows-powershell-51.yml": ("validate-windows-powershell-51.ps1",),
            "windows-powershell-51.yml": ("validate-windows-powershell-51.ps1", "validate-codex-local.sh"),
            "reusable-collector-validation.yml": ("test-collector-fullregression-mission-readiness.ps1",),
            "reusable-validate-on-pr.yml": ("read_pr_validation_state_selftest.py",),
            "reusable-validate-on-push.yml": ("read_pr_validation_state_selftest.py",),
        }
        for workflow, tools in callers.items():
            body = source(".github/workflows/" + workflow)
            for name in tools:
                with self.subTest(workflow=workflow, tool=name):
                    self.assertTrue(VALIDATION + "/" + name in body, f"Missing relocated caller: {workflow}: {name}")

    def test_retired_reviewer_has_no_workflow_or_runtime_entry(self):
        self.assertFalse((ROOT / ".github/dcoir_review").exists())
        for workflow in (ROOT / ".github/workflows").iterdir():
            if not workflow.is_file() or workflow.suffix.lower() not in {".yml", ".yaml"}:
                continue
            with self.subTest(workflow=workflow.name):
                self.assertNotRegex(workflow.name, r"(?i)(openrouter-pr-review|dcoir-review-model-benchmark)")
                self.assertIsNone(re.search(r"(?i)OPENROUTER_(?:API|MANAGEMENT)_KEY|[.]github/dcoir_review/", source(workflow.relative_to(ROOT))), f"Retired credential or path in {workflow.name}")

    def test_dependabot_guard_targets_canonical_repository(self):
        body = source(".github/workflows/reusable-dependabot-auto-merge.yml")
        guard = re.search(r"(?m)^    if: >-\n((?:      .+\n)+)", body)
        self.assertIsNotNone(guard)
        clauses = [line.strip() for line in guard.group(1).splitlines()]
        self.assertEqual(clauses, [
            "github.event.pull_request.user.login == 'dependabot[bot]' &&",
            "github.repository == 'malwaredevil/dcoir-collector' &&",
            "github.event.pull_request.draft == false",
        ])
        self.assertIn("steps.metadata.outputs.package-ecosystem == 'github_actions'", body)

    def test_retirement_guard_rejects_alternative_yaml_and_retired_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github/workflows"
            workflows.mkdir(parents=True)
            with patch(__name__ + ".ROOT", root):
                safe = workflows / "safe.yml"
                safe.write_text("name: safe\n", encoding="utf-8")
                self.test_retired_reviewer_has_no_workflow_or_runtime_entry()
                for name, body in (
                    ("openrouter-pr-review.yaml", "name: retired\n"),
                    ("other.yaml", "env: OPENROUTER_API_KEY\n"),
                    ("other.YML", "run: .github/dcoir_review/script.py\n"),
                ):
                    with self.subTest(variant=name):
                        bad = workflows / name
                        bad.write_text(body, encoding="utf-8")
                        try:
                            # subTest records failures on a TestResult; a standalone
                            # case lets this test inspect that result directly.
                            result = unittest.TestResult()
                            type(self)("test_retired_reviewer_has_no_workflow_or_runtime_entry").run(result)
                            self.assertFalse(result.wasSuccessful())
                        finally:
                            bad.unlink()

    def test_dependabot_guard_rejects_missing_or_weakened_clauses(self):
        path = ".github/workflows/reusable-dependabot-auto-merge.yml"
        original = source(path)
        variants = (
            ("dependabot[bot]", "other[bot]"),
            ("malwaredevil/dcoir-collector", "another/repository"),
            ("draft == false", "draft == true"),
            ("'dependabot[bot]' &&", "'dependabot[bot]'"),
            ("'dependabot[bot]' &&", "'dependabot[bot]' ||"),
            ("package-ecosystem == 'github_actions'", "package-ecosystem == 'pip'"),
        )
        with patch(__name__ + ".source", return_value=original):
            self.test_dependabot_guard_targets_canonical_repository()
        for old, new in variants:
            with self.subTest(old=old, new=new):
                self.assertIn(old, original)
                with patch(__name__ + ".source", return_value=original.replace(old, new)):
                    with self.assertRaises(AssertionError):
                        self.test_dependabot_guard_targets_canonical_repository()


if __name__ == "__main__":
    unittest.main()
