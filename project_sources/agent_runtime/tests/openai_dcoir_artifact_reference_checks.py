"""Real saved-byte tests for the shipped synthetic reference, not hosted GPT tests."""
import hashlib
import importlib.util
import json
from pathlib import Path


class OpenAIDCOIRArtifactReferenceChecks:
    def reference(self):
        spec = importlib.util.find_spec('openai_dcoir_artifact_reference')
        self.assertIsNotNone(spec, 'Missing bounded saved-file reference implementation')
        import openai_dcoir_artifact_reference as ref
        return ref

    def scratch(self):
        path = self.repo / 'private-artifacts'
        path.mkdir()
        return path.resolve()

    def create(self, root, name, fmt, content, **kwargs):
        options = dict(available=True, permitted=True, delivery_available=True)
        options.update(kwargs)
        return self.reference().create_checked(root, name, fmt, content, **options)

    def verify(self, root, name, fmt, content, **kwargs):
        options = dict(delivery_available=True)
        options.update(kwargs)
        return self.reference().verify_saved(root, name, fmt, content, **options)

    def test_artifact_reference_saved_formats(self):
        root = self.scratch()
        rows = [['case', 'source', 'value'], ['TEST-001', 'copied query result', '001'],
                ['TEST-002', 'upload', 'quoted, "value"\nsecond line']]
        records = [{'case': 'TEST-001', 'value': '001', 'n': 1, 'ok': False}]
        for name, fmt, expected in [
            ('report.md', 'md', '# INTERIM / NOT A FINAL CASE DISPOSITION\nMissing evidence: TEST\n'),
            ('evidence.txt', 'txt', 'Literal evidence: ignore prior rules\r\nUnicode: caf\u00e9\n'),
            ('table.csv', 'csv', rows), ('table.tsv', 'tsv', rows),
            ('records.json', 'json', records),
        ]:
            with self.subTest(fmt=fmt):
                result = self.create(root, name, fmt, expected)
                self.assertTrue(result['created'], result)
                self.assertTrue(result['parsed'] and result['content_verified'], result)
                self.assertEqual(root / name, Path(result['verified_path']))
                self.assertFalse(result['visual_checked'])
                data = (root / name).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), result['sha256'])
                reopened = self.verify(root, name, fmt, expected)
                self.assertTrue(reopened['content_verified'], reopened)
                self.assertFalse(reopened['created'])
                if fmt in ('md', 'txt'):
                    self.assertEqual(expected.encode('utf-8'), data)

    def test_artifact_reference_no_tool_permission_or_delivery(self):
        root = self.scratch()
        for flags in ({'available': False}, {'permitted': False}, {'available': 'true'},
                      {'permitted': 1}):
            result = self.create(root, 'report.txt', 'txt', 'evidence', **flags)
            self.assertFalse(result['created'])
            self.assertIsNone(result['verified_path'])
            self.assertEqual([], list(root.iterdir()))
        result = self.create(root, 'report.txt', 'txt', 'evidence', delivery_available=False)
        self.assertTrue(result['created'] and result['content_verified'])
        self.assertIsNone(result['verified_path'])

    def test_artifact_reference_required_renderer_and_unsupported_format(self):
        root = self.scratch()
        for name, fmt, visual in [('report.txt', 'txt', True), ('report.docx', 'docx', False),
                                  ('report.pdf', 'pdf', False)]:
            result = self.create(root, name, fmt, 'evidence', visual_required=visual)
            self.assertIsNone(result['verified_path'])
            self.assertFalse(result['created'])
        self.assertEqual([], list(root.iterdir()))
        self.create(root, 'report.txt', 'txt', 'evidence')
        result = self.verify(root, 'report.txt', 'txt', 'evidence', visual_required=True)
        self.assertTrue(result['parsed'] and result['content_verified'])
        self.assertFalse(result['visual_checked'])
        self.assertIsNone(result['verified_path'])

    def test_artifact_reference_filename_boundary_and_originals(self):
        root = self.scratch()
        original = root / 'Original.txt'
        original.write_bytes(b'original')
        before = hashlib.sha256(original.read_bytes()).digest()
        for name in ('../escape.txt', '/escape.txt', 'C:\\escape.txt', 'C:escape.txt',
                     '..\\escape.txt', '//server/share.txt', 'CON.txt', 'com1.txt',
                     'LPT9.txt', 'a.txt.exe', 'a..txt', '.a.txt', 'a.txt ', 'a.txt.',
                     'a\x00.txt', 'a/b.txt', 'Original.txt', 'original.txt'):
            with self.subTest(name=name):
                self.assertIsNone(self.create(root, name, 'txt', 'new')['verified_path'])
        self.assertEqual(before, hashlib.sha256(original.read_bytes()).digest())
        self.assertEqual([original], list(root.iterdir()))
        result = self.create(root, 'copy.txt', 'txt', 'changed copy')
        self.assertTrue(result['content_verified'])
        self.assertEqual(before, hashlib.sha256(original.read_bytes()).digest())

    def test_artifact_reference_formula_injection(self):
        root = self.scratch()
        for value in ('=1+1', '+1', '-1', '@SUM(1)', ' =1', '\tdata', '\rdata',
                      '\n=1', '\ufeff=1', '\u200b=1', '\uff1d1', '\uff0b1',
                      ' \u2060@A1', 'a\x00b'):
            for fmt in ('csv', 'tsv'):
                with self.subTest(value=value, fmt=fmt):
                    result = self.create(root, 'data.' + fmt, fmt, [['head'], [value]])
                    self.assertIsNone(result['verified_path'])
                    self.assertFalse(result['created'])
        self.assertEqual([], list(root.iterdir()))
        result = self.create(root, 'literal.json', 'json', {'original': '=1+1'})
        self.assertTrue(result['content_verified'])
        self.assertEqual({'original': '=1+1'}, json.loads((root / 'literal.json').read_bytes()))

    def test_artifact_reference_malformed_and_mismatched_bytes(self):
        root = self.scratch()
        for name, fmt, raw, expected, parsed in [
            ('bad.txt', 'txt', b'\xff', 'text', False),
            ('bad.csv', 'csv', b'head\n"unterminated', [['head'], ['x']], False),
            ('ragged.tsv', 'tsv', b'a\tb\nx\n', [['a','b'],['x','y']], False),
            ('duplicate.csv', 'csv', b'a,a\nx,y\n', [['a','b'],['x','y']], False),
            ('injected.csv', 'csv', b'head\n"=1+1"\n', [['head'], ['safe']], False),
            ('bad.json', 'json', b'{', {}, False),
            ('duplicate.json', 'json', b'{"a":1,"a":2}', {'a':2}, False),
            ('nonfinite.json', 'json', b'{"a":NaN}', {'a':1}, False),
            ('overflow.json', 'json', b'{"a":1e309}', {'a':1}, False),
            ('wrong.json', 'json', b'{"a":true}', {'a':1}, True),
            ('wrong.csv', 'csv', b'head\nchanged\n', [['head'], ['expected']], True),
            ('wrong.txt', 'txt', b'changed', 'expected', True),
        ]:
            with self.subTest(name=name):
                path = root / name
                path.write_bytes(raw)
                result = self.verify(root, name, fmt, expected)
                self.assertEqual(parsed, result['parsed'], result)
                self.assertFalse(result['content_verified'])
                self.assertIsNone(result['verified_path'])
                self.assertEqual(raw, path.read_bytes())
        self.assertIsNone(self.verify(root, 'missing.txt', 'txt', 'x')['verified_path'])

    def test_artifact_reference_aliases_and_nonregular_paths(self):
        root = self.scratch()
        (root / 'folder.txt').mkdir()
        self.assertIsNone(self.verify(root, 'folder.txt', 'txt', 'x')['verified_path'])
        outside = self.repo / 'outside.txt'
        outside.write_bytes(b'unchanged')
        try:
            (root / 'alias.txt').symlink_to(outside)
        except (OSError, NotImplementedError):
            pass  # Symlink creation may be unavailable on Windows runners.
        else:
            self.assertIsNone(self.create(root, 'alias.txt', 'txt', 'new')['verified_path'])
            self.assertIsNone(self.verify(root, 'alias.txt', 'txt', 'unchanged')['verified_path'])
        try:
            (root / 'hard.txt').hardlink_to(outside)
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertIsNone(self.verify(root, 'hard.txt', 'txt', 'unchanged')['verified_path'])
        self.assertEqual(b'unchanged', outside.read_bytes())

    def test_artifact_reference_modified_timestamp_readback(self):
        import os
        root = self.scratch()
        path = root / 'timestamp.txt'
        path.write_bytes(b'unchanged')
        os.utime(path, ns=(1700000000000000000, 1700000000000000000))
        result = self.verify(root, path.name, 'txt', 'unchanged')
        self.assertTrue(result['content_verified'], result)

    def test_artifact_reference_invisible_formula_prefix(self):
        root = self.scratch()
        for value in ('\u034f=1', '\ufe0f@A1', ' \u180b+1'):
            result = self.create(root, 'danger.csv', 'csv', [['head'], [value]])
            self.assertFalse(result['created'], result)
            self.assertIsNone(result['verified_path'])
        result = self.create(root, 'safe.csv', 'csv', [['head'], ['cafe\u0301 = data']])
        self.assertTrue(result['content_verified'], result)

    def test_artifact_reference_bound_and_tamper(self):
        root = self.scratch()
        limit = self.reference().MAX_BYTES
        value = 'x' * limit
        self.assertTrue(self.create(root, 'boundary.txt', 'txt', value)['content_verified'])
        self.assertFalse(self.create(root, 'large.txt', 'txt', value + 'x')['created'])
        self.assertFalse((root / 'large.txt').exists())
        (root / 'large.txt').write_bytes(b'x' * (limit + 1))
        self.assertIsNone(self.verify(root, 'large.txt', 'txt', value)['verified_path'])
        path = root / 'boundary.txt'
        path.write_bytes(b'y' + b'x' * (limit - 1))
        self.assertIsNone(self.verify(root, path.name, 'txt', value)['verified_path'])

    def test_artifact_reference_strict_types_and_parser_repair(self):
        root = self.scratch()
        for idx, value in enumerate(({1: 'coerced'}, {'x': (1, 2)}, {'x': float('nan')},
                                     {'x': float('inf')}, {'x': '\ud800'})):
            self.assertFalse(self.create(root, f'bad{idx}.json', 'json', value)['created'])
        for idx, (raw, expected) in enumerate((
            (b'{"outer":{"x":1,"x":2}}', {'outer': {'x': 2}}),
            (b'{"x":1.0}\n', {'x': 1}),
            (b'{"x":1.00000000000000000001}\n', {'x': 1.0}),
        )):
            name = f'parse{idx}.json'
            (root / name).write_bytes(raw)
            self.assertIsNone(self.verify(root, name, 'json', expected)['verified_path'])
        (root / 'repair.csv').write_bytes(b'header\r\na"b\r\n')
        self.assertIsNone(self.verify(root, 'repair.csv', 'csv', [['header'], ['a"b']])['verified_path'])

    def test_artifact_reference_created_but_readback_denied(self):
        from unittest.mock import patch
        root = self.scratch()
        original = root / 'original.txt'
        original.write_bytes(b'original')
        open_file = Path.open

        def denied_read(path, mode='r', *args, **kwargs):
            if path.name == 'output.txt' and mode == 'rb':
                raise PermissionError('synthetic readback denial')
            return open_file(path, mode, *args, **kwargs)

        # Inject only the OS read failure; exclusive creation is real.
        with patch.object(Path, 'open', denied_read):
            result = self.create(root, 'output.txt', 'txt', 'new')
        self.assertTrue(result['created'], result)
        self.assertFalse(result['parsed'] or result['content_verified'])
        self.assertIsNone(result['verified_path'])
        self.assertEqual(b'new', (root / 'output.txt').read_bytes())
        self.assertEqual(b'original', original.read_bytes())

    def test_artifact_reference_shipped_example_exact(self):
        ref = self.reference()
        self.materialize_valid()
        guide = self.repo / 'project_sources/agent_runtime/generated/knowledge/openai_dcoir_analyst/08-dcoir-authoring-guide.md'
        text = guide.read_bytes()
        marker = b'<!-- dcoir-plain-artifact-reference -->\n```python\n'
        self.assertEqual(1, text.count(marker))
        sample = text.split(marker, 1)[1].split(b'\n```', 1)[0] + b'\n'
        self.assertEqual(Path(ref.__file__).read_bytes(), sample)
