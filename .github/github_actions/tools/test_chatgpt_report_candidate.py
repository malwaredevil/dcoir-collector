#!/usr/bin/env python3
"""Real-Git regression tests for the first #642 report-only boundary."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = ROOT / ".github/scripts/validation/validate_chatgpt_report_candidate.py"
REF = "refs/heads/chatgpt-reports"
REQUEST = "issue642-test-request"
PREFIX = f".github/chatgpt_staging/status_reports/chatgpt-exec/{REQUEST}/"


class ReportCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="report-candidate-")
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.git("init", "--quiet", "--object-format=sha1")
        self.git("config", "user.name", "Contract Test")
        self.git("config", "user.email", "contract@example.invalid")
        self.git("config", "core.ignorecase", "false")
        self.git("read-tree", "--empty")
        self.base = self.git("commit-tree", self.git("write-tree"), "-m", "base")

    def git(self, *args, data=None):
        result = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            input=data, capture_output=True, check=True,
        )
        return result.stdout.decode("ascii").strip()

    def commit(self, changes, parent=None, extra_parent=None):
        parent = self.base if parent is None else parent
        self.git("read-tree", parent)
        for path, entry in changes.items():
            if entry is None:
                self.git("update-index", "--force-remove", "--", path)
            else:
                mode, payload = entry
                blob = self.git("hash-object", "-w", "--stdin", data=payload)
                self.git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
        args = ["commit-tree", self.git("write-tree"), "-p", parent]
        if extra_parent is not None:
            args += ["-p", extra_parent]
        return self.git(*args, "-m", "candidate")

    def run_validator(self, candidate, base=None, ref=REF, request=REQUEST):
        return subprocess.run(
            [sys.executable, str(VALIDATOR),
             "--repo-root", str(self.repo), "--base", base or self.base,
             "--candidate", candidate, "--target-ref", ref, "--request-id", request],
            capture_output=True, text=True,
        )

    def raw_commit(self, files, parent):
        # Build hostile names as Git objects, without Windows index path checks.
        root = {}
        for path, payload in files.items():
            directory = root
            *parts, leaf = path.split("/")
            for part in parts:
                directory = directory.setdefault(part, {})
            directory[leaf] = payload

        def write_tree(directory):
            records = []
            for name, entry in directory.items():
                if isinstance(entry, dict):
                    mode, kind, oid = "040000", "tree", write_tree(entry)
                else:
                    mode, kind = "100644", "blob"
                    oid = self.git("hash-object", "-w", "--stdin", data=entry)
                records.append(f"{mode} {kind} {oid}\t{name}\0".encode("ascii"))
            return self.git("mktree", "-z", data=b"".join(records))

        return self.git("commit-tree", write_tree(root), "-p", parent, "-m", "raw paths")

    def assert_rejected(self, candidate, **kwargs):
        result = self.run_validator(candidate, **kwargs)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertNotIn('"result": "pass"', result.stdout)

    def test_accepts_single_request_report_only(self):
        files = {
            PREFIX + "workflow_report.md": ("100644", b"report\n"),
            PREFIX + "progress_history.jsonl": ("100644", b"{}\n"),
            PREFIX + "latest_progress_marker.json": ("100644", b"{}\n"),
            PREFIX + "summary.txt": ("100644", b"summary\n"),
        }
        candidate = self.commit(files)
        result = self.run_validator(candidate)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["result"], "pass")
        self.assertEqual(receipt["base_sha"], self.base)
        self.assertEqual(receipt["candidate_sha"], candidate)
        self.assertEqual(receipt["target_ref"], REF)
        self.assertEqual(receipt["request_id"], REQUEST)
        self.assertEqual(receipt["changed_paths"], sorted(files))
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)"), "")

    def test_accepts_existing_regular_report_update(self):
        parent = self.commit({PREFIX + "workflow_report.md": ("100644", b"old\n")})
        candidate = self.commit({PREFIX + "workflow_report.md": ("100644", b"new\n")}, parent=parent)
        self.assertEqual(self.run_validator(candidate, base=parent).returncode, 0)

    def test_rejects_noncanonical_destination_and_request(self):
        candidate = self.commit({PREFIX + "workflow_report.md": ("100644", b"ok")})
        for ref in ("refs/heads/main", "chatgpt-reports", REF + "/other", REF.upper()):
            with self.subTest(ref=ref):
                self.assert_rejected(candidate, ref=ref)
        for request in ("other", "../test", "con", "test.", "a/b", "a\\b", ".git"):
            with self.subTest(request=request):
                self.assert_rejected(candidate, request=request)

    def test_rejects_mixed_source_and_other_scope(self):
        for path in (
            "project_sources/collector/source/main.ps1",
            ".github/workflows/validate-on-pr.yml",
            ".github/chatgpt_staging/exec_requests/request.json",
            PREFIX.replace(REQUEST, REQUEST + "-other") + "workflow_report.md",
            PREFIX.replace("chatgpt-exec", "chatgpt-apply-in") + "workflow_report.md",
            PREFIX.upper() + "workflow_report.md",
        ):
            with self.subTest(path=path):
                candidate = self.commit({
                    PREFIX + "workflow_report.md": ("100644", b"ok"),
                    path: ("100644", b"forbidden"),
                })
                self.assert_rejected(candidate)

    def test_rejects_non_data_file_or_nested_path(self):
        for suffix in ("summary.ps1", "summary.sh", "nested/summary.md", "summary.JSON", ".hidden.md"):
            with self.subTest(suffix=suffix):
                self.assert_rejected(self.commit({PREFIX + suffix: ("100644", b"data")}))

    def test_rejects_executable_symlink_and_gitlink(self):
        for mode in ("100755", "120000"):
            with self.subTest(mode=mode):
                self.assert_rejected(self.commit({PREFIX + "summary.md": (mode, b"target")}))
        self.git("read-tree", self.base)
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},{PREFIX}summary.md")
        candidate = self.git("commit-tree", self.git("write-tree"), "-p", self.base, "-m", "gitlink")
        self.assert_rejected(candidate)

    def test_rejects_removal_and_symlink_replacement(self):
        parent = self.commit({PREFIX + "workflow_report.md": ("100644", b"old")})
        self.assert_rejected(self.commit({PREFIX + "workflow_report.md": None}, parent=parent), base=parent)
        parent = self.commit({PREFIX + "summary.md": ("120000", b"target")})
        self.assert_rejected(
            self.commit({PREFIX + "summary.md": ("100644", b"replacement")}, parent=parent),
            base=parent,
        )

    def test_rejects_empty_merge_wrong_parent_and_symbolic_identity(self):
        self.assert_rejected(self.commit({}))
        first = self.commit({PREFIX + "workflow_report.md": ("100644", b"one")})
        other = self.commit({PREFIX + "summary.md": ("100644", b"other")})
        self.assert_rejected(
            self.commit({PREFIX + "workflow_report.md": ("100644", b"two")}, parent=first)
        )
        self.assert_rejected(
            self.commit({PREFIX + "workflow_report.md": ("100644", b"merge")}, extra_parent=other)
        )
        self.assert_rejected(first, base="HEAD")
        self.assert_rejected(first[:12])

    def test_rejects_unrelated_empty_tree_hidden_from_leaf_diff(self):
        good = self.commit({PREFIX + "workflow_report.md": ("100644", b"report")})
        tree = self.git("rev-parse", good + "^{tree}")
        records = subprocess.check_output(
            ["git", "-C", str(self.repo), "ls-tree", "-z", tree]
        )
        empty = self.git("mktree", data=b"")
        extra = b"040000 tree " + empty.encode("ascii") + b"\thidden-source-directory\0"
        candidate_tree = self.git("mktree", "-z", data=records + extra)
        candidate = self.git("commit-tree", candidate_tree, "-p", self.base, "-m", "hostile")
        self.assert_rejected(candidate)

    def test_rejects_case_alias_against_unchanged_tree(self):
        parent = self.commit({PREFIX + "Summary.md": ("100644", b"first")})
        candidate = self.commit({PREFIX + "summary.md": ("100644", b"second")}, parent=parent)
        self.assert_rejected(candidate, base=parent)

    def test_rejects_backslash_alias_against_unchanged_tree(self):
        path = PREFIX + "summary.md"
        for alias in (path.replace("/", "\\"), path.replace(REQUEST + "/", REQUEST + "\\"),
                      path.replace(REQUEST + "/", REQUEST.upper() + ". \\")):
            with self.subTest(alias=alias):
                files = {alias: b"first"}
                parent = self.raw_commit(files, self.base)
                candidate = self.raw_commit({**files, path: b"second"}, parent)
                self.assert_rejected(candidate, base=parent)

    def test_accepts_unrelated_unchanged_backslash_path(self):
        files = {"other\\summary.md": b"unrelated"}
        parent = self.raw_commit(files, self.base)
        candidate = self.raw_commit({**files, PREFIX + "summary.md": b"report"}, parent)
        self.assertEqual(self.run_validator(candidate, base=parent).returncode, 0)


if __name__ == "__main__":
    unittest.main()
