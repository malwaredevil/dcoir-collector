#!/usr/bin/env python3
"""Real disposable Git publication tests for canary protection drift."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".github/scripts/validation"))
from validate_chatgpt_exec_github_claim import ContractError


class DestinationPublicationTests(unittest.TestCase):
    def test_seed_protection_drift_after_first_push_stops_export_and_second_push(self):
        import os
        from canary_report_git_transport import LOCAL_CONFIG_ENV
        from test_chatgpt_exec_canary_report import ReportSeedTests
        f = ReportSeedTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        original = f.transport.base.push

        def drift(candidate, base):
            original(candidate, base)
            f.jobs.protection_api.rulesets[1]["updated_at"] = "2025-01-03T00:00:00Z"

        with patch.dict(os.environ, LOCAL_CONFIG_ENV), patch.object(
                f.transport.base, "push", side_effect=drift):
            with self.assertRaisesRegex(ContractError, "Destination protection differs"):
                f.publish()
        self.assertEqual(len(f.transport.base.pushes), 1)
        self.assertFalse(f.seed_dir.exists())
        self.assertFalse(f.handoff_path.exists())
        self.assertEqual(f.jobs.claim_posts, 1)

    def test_finalizer_protection_drift_during_acquisition_denies_publication(self):
        from test_chatgpt_exec_canary_finalize import FinalizeTests
        f = FinalizeTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        def drift(_name):
            f.m.protection_api.rulesets[2]["updated_at"] = "2025-01-03T00:00:00Z"
        f.after_download = drift
        with self.assertRaisesRegex(ContractError, "Destination protection differs"):
            f.finalize()
        self.assertEqual(f.local.pushes, [])
        self.assertEqual(f.m.claim_posts, 1)

if __name__ == "__main__":
    unittest.main()
