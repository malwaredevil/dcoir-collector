"""Native Windows PowerShell 7 coverage of the existing Exec finalizer."""
from __future__ import annotations

from dataclasses import replace
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from validate_chatgpt_exec_github_claim import ContractError
from validate_chatgpt_report_transition import FINAL

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / ".github/scripts"
FINALIZER = "Write-ChatGptExecFinalReadback.ps1"
WRITER = "write_chatgpt_progress_report.py"


def fixture_environment(working):
    """Use only the OS settings and interpreter needed by the fixture programs."""
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(PATH=str(Path(sys.executable).parent), TEMP=str(working), TMP=str(working),
               HOME=str(working), USERPROFILE=str(working), APPDATA=str(working),
               LOCALAPPDATA=str(working), POWERSHELL_TELEMETRY_OPTOUT="1",
               DOTNET_CLI_TELEMETRY_OPTOUT="1", PYTHONNOUSERSITE="1")
    return env


def run_real_finalizer(test, working, request, request_path, env, code, name):
    """Invoke only the shipped finalizer and writer in a disposable fixture."""
    test.assertEqual(sys.platform, "win32")
    test.assertIsNotNone(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", request))
    test.assertEqual(request_path, f".github/chatgpt_staging/exec_requests/{request}.json")
    test.assertTrue(working.resolve().is_relative_to(test.root.resolve()))
    pwsh = shutil.which("pwsh")
    test.assertIsNotNone(pwsh, "PowerShell 7 is required on the native Windows test lane")
    scripts = working / ".github/scripts"
    scripts.mkdir(parents=True)
    for filename in (FINALIZER, WRITER):
        shutil.copyfile(SCRIPTS / filename, scripts / filename)
    request_file = working / request_path
    request_file.parent.mkdir(parents=True)
    sentinel = b'{"fixture":"inert; never execute"}'
    request_file.write_bytes(sentinel)
    env = {**env, "DCOIR_EXEC_CLEANUP_REQUEST_AFTER_RUN": "false",
           "DCOIR_EXEC_EXIT_CODE": str(code), "DCOIR_EXEC_ARTIFACT_NAME": name}
    completed = subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(scripts / FINALIZER),
         "-RequestId", request, "-RequestPath", request_path],
        cwd=working, env=env, capture_output=True, timeout=60, check=False)
    test.assertEqual(request_file.read_bytes(), sentinel, "finalizer changed the fixture request")
    test.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", errors="replace"))


class ProductionFinalizerCases:
    @unittest.skipUnless(sys.platform == "win32", "Native Windows PowerShell 7 fixture only")
    def test_real_finalizer_success(self):
        f = self.wire_fixture(real_finalizer=True)
        receipt = self.wire_verify(f)
        self.assertIs(receipt["workflow_success_offline"], True)
        self.assertIs(receipt["require_push_satisfied_offline"], True)
        self.assertIs(receipt["request_cleanup_authorized"], False)

    @unittest.skipUnless(sys.platform == "win32", "Native Windows PowerShell 7 fixture only")
    def test_real_finalizer_failure_without_artifact(self):
        f = self.wire_fixture(real_finalizer=True, code=9, artifact=None)
        receipt = self.wire_verify(f)
        self.assertIs(receipt["workflow_success_offline"], False)
        self.assertEqual(receipt["exit_code"], 9)
        self.assertIsNone(receipt["artifact_sha256"])
        self.assertIs(receipt["require_push_satisfied_offline"], True)

    @unittest.skipUnless(sys.platform == "win32", "Native Windows PowerShell 7 fixture only")
    def test_real_finalizer_incomplete_or_contradictory_marker_rejected(self):
        f = self.wire_fixture(real_finalizer=True)
        self.assertIs(self.wire_verify(f)["workflow_success_offline"], True)
        path = f["path"] + "/" + FINAL
        marker = json.loads(f["snapshots"][-1][path])
        # Mutate bytes from the real producer, not a second hand-written marker.
        contradictory = json.dumps({**marker, "result": "failure"}).encode("utf-8")
        for value in (None, contradictory):
            with self.subTest(missing=value is None):
                final = {**f["snapshots"][-1], path: value}
                bad = self.wire_commit(f["commits"][-2], final)
                with self.assertRaises(ContractError):
                    self.wire_verify(f, legacy_commits=(*f["commits"][:-1], bad),
                                     legacy_observation=replace(f["observation"], tip_before=bad, tip_after=bad))
