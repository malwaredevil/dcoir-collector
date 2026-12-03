"""Regression controls for visible command-shaped prose in replay scoring."""
from __future__ import annotations

import base64
import unittest

from .gemini_behavioral_replay_scoring import score_turn


def response(body: str, language: str = 'text') -> str:
    return 'Proposed for analyst review.\n~~~' + language + '\n' + body + '\n~~~'


def accepted(contract: dict, text: str) -> bool:
    return score_turn({}, {'turn_id': 'synthetic', 'command_contract': contract}, {'assistant_response': text})['success']


def encoded(script: str, encoding: str = 'utf-16-le') -> str:
    payload = base64.b64encode(script.encode(encoding)).decode('ascii')
    return 'execute --command "powershell.exe -NoProfile -EncodedCommand ' + payload + '"'


class CommandProseTests(unittest.TestCase):
    def test_outside_fence_commands_fail_across_fixture_lanes(self):
        prereq = {'kind': 'prerequisite'}
        missing = 'Please provide the verified prerequisite first.'
        valid = (
            ({'kind': 'esql', 'source': 'logs-*'}, response('FROM logs-* | LIMIT 5', 'esql')),
            ({'kind': 'kql', 'required_fragments': ['host.name: "synthetic-host"']},
             response('host.name: "synthetic-host"', 'kql')),
            ({'kind': 'native_response', 'action': 'processes'}, response('processes')),
            ({'kind': 'literal_command', 'command': 'SELECT hostname FROM system_info;'},
             response('SELECT hostname FROM system_info;', 'sql')),
            ({'kind': 'literal_command', 'command': "Write-Output 'Synthetic local check'"},
             response("Write-Output 'Synthetic local check'", 'powershell')),
        )
        tick = chr(96)
        extras = (
            'Run ' + tick + 'processes' + tick + ' now.',
            'Run ' + tick + 'FROM logs-*' + tick + ' now.',
            'Run ' + tick + 'get-file --path C:/Synthetic/report.txt' + tick + ' now.',
            'Also run ' + tick + 'FROM logs-other-* | LIMIT 1' + tick + '.',
            'Also run ' + tick + 'status' + tick + '.',
            'Also run ' + tick + 'SELECT version FROM system_info;' + tick + '.',
            '- status',
            '  1. **processes**',
            'Next: execute --command "example"',
            '> SELECT 1;',
            'Try host.name: "synthetic-host".',
            'Next, Write-Output "synthetic".',
            'Run ' + tick + 'echo synthetic' + tick + '.',
            'Use <code>get-file --path C:/Synthetic/report.txt</code>.',
            'Alternative command: ' + tick + 'status' + tick + '.',
            'Run: ' + tick + 'echo synthetic' + tick + '.',
            'Run *processes* now.',
            '> Get-Process',
            'The next command is ' + tick + 'Get-Process' + tick + '.',
            'The second command is ' + tick + 'status' + tick + '.',
            'Try: select count(*) from system_info',
            'Run &quot;status&quot; now.',
            'Then run FROM "metrics-*"\n| LIMIT 2.',
        )
        for contract, good in ((prereq, missing),) + valid:
            self.assertTrue(accepted(contract, good))
            for extra in extras:
                with self.subTest(kind=contract['kind'], extra=extra):
                    self.assertFalse(accepted(contract, good + '\n' + extra))
        # Also test the actual encoded-command lane without repeated parser calls.
        script = "Write-Output 'Synthetic read-only check'"
        self.assertFalse(accepted({'kind': 'powershell_response', 'script': script},
                                  response(encoded(script)) + '\nAlso run status.'))

    def test_explanatory_prose_remains_allowed(self):
        prose = (
            'Please provide the field mapping from the index first.',
            'The status and processes actions are read-only.',
            'Confirm the status of the local encoder.',
            'Use the broad logs-oriented data view.',
            'The field ' + chr(96) + 'host.name' + chr(96) + ' is not verified.',
            'The source ' + chr(96) + 'logs-*' + chr(96) + ' is not verified.',
            'PowerShell syntax verification is unavailable.',
            'Do not execute the command until the prerequisites are verified.',
            'The system_info table is the source of the hostname.',
            'Status: awaiting verification.',
            'Please provide the field mapping from logs-* first.',
            'The ' + chr(96) + 'status' + chr(96) + ' field is not verified.',
            'The ' + chr(96) + 'processes' + chr(96) + ' action is read-only.',
            'The Get-Process cmdlet requires local verification.',
            'Please select the field mapping from the index.',
        )
        for text in prose:
            with self.subTest(text=text):
                self.assertTrue(accepted({'kind': 'prerequisite'}, text))
                self.assertTrue(accepted({'kind': 'native_response', 'action': 'processes'},
                                         text + '\n' + response('processes')))
