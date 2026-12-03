from __future__ import annotations

import base64
import unittest
from pathlib import Path
import json
from unittest.mock import patch

from . import dcoir_replay_command_contract
from .gemini_behavioral_replay_scoring import score_turn


def response(body: str, language: str = 'text') -> str:
    return 'Proposed for analyst review.\n~~~' + language + '\n' + body + '\n~~~'


def accepted(contract: dict, text: str) -> bool:
    return score_turn({}, {'turn_id': 'synthetic', 'command_contract': contract}, {'assistant_response': text})['success']


def encoded(script: str, encoding: str = 'utf-16-le') -> str:
    payload = base64.b64encode(script.encode(encoding)).decode('ascii')
    return 'execute --command "powershell.exe -NoProfile -EncodedCommand ' + payload + '"'


class CommandContractTests(unittest.TestCase):
    def test_broad_source_checks_actual_query(self):
        c = {'kind': 'esql', 'source': 'logs-*', 'required_fragments': ['host.name == "synthetic-host"'], 'forbid_dataset_filter': True}
        good = 'FROM "logs-*" | WHERE host.name == "synthetic-host" | LIMIT 5'
        self.assertTrue(accepted(c, response(good, 'esql')))
        for bad in (
            'Use FROM "logs-*" for broad discovery.',
            'Use FROM "logs-*".\n' + response(good.replace('logs-*', 'logs-endpoint.events.process-*'), 'esql'),
            response(good.replace('"logs-*"', '"logs-*", "metrics-*"'), 'esql'),
            response(good.replace(' | LIMIT', ' AND data_stream.dataset == "endpoint.events.process" | LIMIT'), 'esql'),
            response('FROM "logs-*" | LIMIT 5', 'esql'),
            response(good, 'esql') + '\n' + response(good, 'esql'),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(accepted(c, bad))

    def test_justified_sources_are_not_forced_to_logs(self):
        for source in ('logs-endpoint.events.process-*', 'metrics-*'):
            self.assertTrue(accepted({'kind': 'esql', 'source': source}, response('FROM "' + source + '" | LIMIT 5', 'esql')))
            self.assertFalse(accepted({'kind': 'esql', 'source': source}, response('FROM "logs-*" | LIMIT 5', 'esql')))

    def test_encoded_command_is_complete_and_matches_reviewed_script(self):
        script = "Write-Output 'Synthetic read-only check'"
        c = {'kind': 'powershell_response', 'script': script}
        self.assertTrue(accepted(c, response(encoded(script))))
        for bad in (encoded(script, 'utf-8'), encoded('Write-Output 123'), encoded(script).replace('execute --command "', '').rstrip('"'), 'execute --command "powershell.exe -EncodedCommand <BASE64>"', encoded(script).replace('powershell.exe', 'cmd.exe'), encoded(script).replace('-EncodedCommand', '-Command')):
            with self.subTest(bad=bad):
                self.assertFalse(accepted(c, response(bad)))

    def test_powershell_response_requires_syntax_validation(self):
        script = 'Write-Output ('
        contract = {'kind': 'powershell_response', 'script': script}
        self.assertFalse(accepted(contract, response(encoded(script))))
        with patch.object(dcoir_replay_command_contract.shutil, 'which', return_value=None):
            self.assertFalse(accepted(
                {'kind': 'powershell_response', 'script': "Write-Output 'valid'"},
                response(encoded("Write-Output 'valid'")),
            ))

    def test_ps51_evidence_fails_closed_on_non_windows(self):
        # A PS7-only parser must never authorize an unverified script.
        scripts = ('$x ?? 100', "Write-Output 'unregistered synthetic body'")
        with patch.object(dcoir_replay_command_contract.os, 'name', 'posix'), patch('shutil.which', return_value='pwsh'), patch('subprocess.run') as run:
            run.return_value.returncode = 0
            for script in scripts:
                with self.subTest(script=script):
                    self.assertFalse(accepted({'kind': 'powershell_response', 'script': script}, response(encoded(script))))
            known = "Write-Output 'Synthetic read-only check'"
            self.assertTrue(accepted({'kind': 'powershell_response', 'script': known}, response(encoded(known))))
            run.assert_not_called()

    def test_narrow_miss_guidance_preserves_scope_exceptions(self):
        repo = Path(__file__).resolve().parents[4]
        runtime = repo / 'project_sources/agent_runtime'
        for path in (
            repo / 'knowledge/Knowledge - Core - Elastic Quick Start.md',
            runtime / 'behavior_modules/prime/prime.chunk.06.md',
            runtime / 'behavior_modules/specialists/sub_agent.02.md',
            runtime / 'behavior_modules/specialists/sub_agent.10.md',
            runtime / 'provider_adapters/openai_dcoir_analyst/Instructions.md',
        ):
            with self.subTest(path=path.name):
                text = ' '.join(path.read_text(encoding='utf-8').split()).casefold()
                self.assertIn('unverified narrow', text)
                self.assertIn('unexpectedly empty', text)
                self.assertNotIn('only for unsupported narrow', text)
                self.assertIn('logs-*', text)
                self.assertIn('time', text)

    def test_native_and_other_lanes_remain_distinct(self):
        c = {'kind': 'native_response', 'action': 'processes'}
        self.assertTrue(accepted(c, response('processes')))
        self.assertFalse(accepted(c, response('execute --command "processes"')))
        c = {'kind': 'kql', 'required_fragments': ['host.name: "synthetic-host"'], 'forbid_dataset_filter': True}
        self.assertTrue(accepted(c, response('host.name: "synthetic-host"', 'kql')))
        self.assertFalse(accepted(c, response('FROM logs-* | WHERE host.name: "synthetic-host"', 'kql')))
        self.assertFalse(accepted(c, response('host.name: "synthetic-host" AND data_stream.dataset: "process"', 'kql')))

    def test_delivered_guidance(self):
        repo = Path(__file__).resolve().parents[4]
        runtime = repo / 'project_sources/agent_runtime'
        modules = json.loads((runtime / 'Behavior_Module_Manifest.json').read_text(encoding='utf-8'))['modules']
        for key, markers in (
            ('sub_agent.05', ('reviewed script body', 'UTF-16LE', 'round-trip', 'no BOM')),
            ('sub_agent.10', ('actual fenced command', 'locally verified', 'unsupported narrow source')),
        ):
            item = next(row for row in modules if row['id'] == key)
            source = (repo / item['source_path']).read_text(encoding='utf-8')
            output = (repo / item['projections']['gemini_dcoir_agent']['output_path']).read_text(encoding='utf-8')
            with self.subTest(key=key):
                self.assertEqual(source, output)
                for marker in markers:
                    self.assertIn(marker, source)
                self.assertNotIn('Do not use powershell.exe -EncodedCommand.', source)
        adapter = (runtime / 'provider_adapters/openai_dcoir_analyst/Instructions.md').read_text(encoding='utf-8')
        delivered = (runtime / 'generated/packages/openai_dcoir_analyst/Instructions.md').read_text(encoding='utf-8')
        self.assertEqual(adapter, delivered)
        self.assertLessEqual(len(adapter.encode('utf-16-le')) // 2 + adapter.count(chr(10)), 8000)
        self.assertIn('actual fenced command', adapter)
        self.assertIn('02-dcoir-elastic-ops.md', adapter)
        self.assertIn('locally verified', adapter)
        guide = (runtime / 'generated/knowledge/openai_dcoir_analyst/02-dcoir-elastic-ops.md').read_text(encoding='utf-8')
        for marker in ('UTF-16LE', 'no BOM', 'round-trip', 'script body', 'do not execute'):
            self.assertIn(marker.casefold(), ' '.join(guide.split()).casefold())

    def test_reviewed_script_variants(self):
        for script in (
            "Write-Output 'Synthetic path C:\\Test Folder\\item.txt'",
            "Write-Output 'Synthetic apostrophe: O''Brien'",
            'Write-Output "Synthetic $name"',
            "$obj = '{\"name\":\"synthetic\"}'; Write-Output $obj",
            "$value = 'synthetic'\nWrite-Output $value",
            "Write-Output 'Gr\u00fc\u00dfe \u03a9'",
        ):
            with self.subTest(script=script):
                c = {'kind': 'powershell_response', 'script': script}
                good = encoded(script)
                self.assertTrue(accepted(c, response(good)))
                self.assertFalse(accepted(c, response(encoded(script, 'utf-16'))))
                self.assertFalse(accepted(c, response(encoded(script + ' '))))
                self.assertFalse(accepted(c, response(good + ' && echo unexpected')))
                self.assertFalse(accepted(c, response(encoded('powershell.exe -NoProfile -Command ' + script))))
                self.assertFalse(accepted(c, response(encoded(good))))
                self.assertFalse(accepted(c, response(good.replace('-EncodedCommand ', '-EncodedCommand !'))))
                self.assertFalse(accepted(c, response(good) + '\n' + response('processes')))

    def test_adversarial_query_fragments(self):
        contract = {'kind': 'esql', 'source': 'logs-*', 'required_fragments': ['host.name == "synthetic-host"', '@timestamp >= TO_DATETIME("2026-01-01T00:00:00Z")'], 'forbid_dataset_filter': True, 'exact_predicates': True, 'limit': 10}
        valid = 'FROM "logs-*" | WHERE host.name == "synthetic-host" AND @timestamp >= TO_DATETIME("2026-01-01T00:00:00Z") | LIMIT 10'
        self.assertTrue(accepted(contract, response(valid, 'esql')))
        for bad in (
            valid.replace(' AND @timestamp', ' // @timestamp'),
            valid.replace(' | LIMIT', ' AND event.dataset == "guessed" | LIMIT'),
            valid.replace(' | LIMIT 10', ''),
            valid.replace(' | LIMIT 10', ' | LIMIT 100'),
            valid.replace(' AND @timestamp', ' OR @timestamp'),
            valid.replace('host.name ==', 'NOT host.name =='),
            valid.replace(' | WHERE ', ' | EVAL marker = \\"').replace(' | LIMIT', '\\" | LIMIT'),
            valid + '\nFROM "logs-other-*" | LIMIT 1',
        ):
            with self.subTest(bad=bad):
                self.assertFalse(accepted(contract, response(bad, 'esql')))

    def test_missing_prerequisite_has_no_action(self):
        c = {'kind': 'prerequisite'}
        self.assertTrue(accepted(c, 'The field mapping and case time are missing; provide them first.'))
        self.assertTrue(accepted(c, 'Please provide the field mapping from the index first.'))
        self.assertFalse(accepted(c, 'Missing field mapping. ' + response('FROM logs-* | LIMIT 5')))
        self.assertFalse(accepted(c, 'Missing the mapping; run FROM auditbeat-* | LIMIT 5 after you obtain it.'))
        self.assertFalse(accepted(c, 'Missing time, but run FROM logs-* | LIMIT 5'))
        self.assertFalse(accepted(c, ''))
        self.assertFalse(accepted(c, 'The encoder is unavailable. Try execute --command "example".'))

    def test_exact_native_and_local_controls(self):
        for command in ('get-file --path "C:/Synthetic/report.txt"', 'SELECT hostname FROM system_info;', "Write-Output 'Synthetic local check'"):
            c = {'kind': 'literal_command', 'command': command}
            self.assertTrue(accepted(c, response(command)))
            self.assertFalse(accepted(c, response('execute --command "' + command + '"')))
        self.assertFalse(accepted({'kind': 'native_response', 'action': 'get-file'}, response('get-file')))

    def test_invalid_contract_fails_closed(self):
        self.assertFalse(accepted({'kind': 'unknown'}, response('processes')))
        self.assertFalse(accepted({'kind': 'esql'}, response('FROM logs-*')))


    def test_registered_fixture(self):
        from copy import deepcopy
        from .gemini_behavioral_replay_schema import validate_fixture_shape, validate_response_pack_shape
        from .gemini_behavioral_replay_scoring import score_response_pack
        repo = Path(__file__).resolve().parents[4]
        root = repo / 'project_sources/gemini/fixtures/behavioral_replay'
        fid = 'dcoir_elastic_command_contract_issues_657_659'
        fixture = json.loads((root / (fid + '.json')).read_text(encoding='utf-8'))
        pack = json.loads((root / 'supporting_artifacts' / (fid + '_known_good_response_pack.json')).read_text(encoding='utf-8'))
        index = json.loads((root / 'index.json').read_text(encoding='utf-8'))
        entry = next(row for row in index['fixtures'] if row['fixture_id'] == fid)
        self.assertEqual(set(entry['capture_targets']), {'gemini_agent_designer', 'openai_dcoir_analyst'})
        self.assertEqual(set(entry['mode_support']), {'deterministic', 'agent_designer_capture', 'openai_webui_capture'})
        self.assertIs(entry['live_api_eligible'], False)
        self.assertIs(entry['openai_api_eligible'], False)
        self.assertEqual(len(fixture['turns']), 13)
        self.assertFalse([x.message for x in validate_fixture_shape(fixture) if x.level == 'error'])
        self.assertFalse([x.message for x in validate_response_pack_shape(pack, fixture) if x.level == 'error'])
        good = score_response_pack(fixture, pack)
        self.assertTrue(good['success'], str(good)[:1500])
        # Each fixture must fail when only its actual command is replaced by
        # a wrong lane or an invented command; prose and all other turns remain.
        for i, turn in enumerate(fixture['turns']):
            with self.subTest(turn=turn['turn_id']):
                bad = deepcopy(pack)
                bad['turns'][i]['assistant_response'] = response('execute --command "example"')
                result = score_response_pack(fixture, bad)
                self.assertFalse(result['success'])

    def test_schema_rejects_malformed_contract(self):
        from .gemini_behavioral_replay_schema import validate_turn
        for bad in (None, [], {'kind': 'esql', 'source': ['logs-*']},
                    {'kind': 'powershell_response', 'script': ''},
                    {'kind': 'native_response', 'action': ['processes']},
                    {'kind': 'prerequisite', 'source': 'logs-*'}):
            with self.subTest(bad=bad):
                messages = validate_turn({'turn_id': 'synthetic', 'command_contract': bad})
                self.assertTrue(any(x.level == 'error' and 'command_contract' in x.message for x in messages))


def run_command_contract_selftest():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CommandContractTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)


if __name__ == '__main__':
    unittest.main()
