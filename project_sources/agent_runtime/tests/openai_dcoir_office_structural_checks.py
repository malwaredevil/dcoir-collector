"""Mandatory standard-library Office regressions over qualified synthetic assets.

These are package/content/preservation checks, not authoring, rendering,
recalculation, hosted capability or arbitrary-upload security claims.
"""
import hashlib
import importlib
import json
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


FIXTURE_ROOT = (Path(__file__).resolve().parents[2] /
                'validation/fixtures/agent_runtime/openai_dcoir_office')
NS = {
    's': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def expanded(name):
    if ':' in name:
        prefix, local = name.split(':', 1)
        return '{' + NS[prefix] + '}' + local
    return name


def verify_manifest(parts, fixture, edited=False):
    if len(parts) != fixture['part_count']:
        raise ValueError(f"fixture part count: expected {fixture['part_count']}, actual {len(parts)}")
    for assertion in fixture['assertions']:
        part, path = assertion['part'], assertion['path']
        if part not in parts:
            raise ValueError(f'missing fixture part {part}')
        root = ET.fromstring(parts[part])
        nodes = root.findall(path, NS)
        actual = [node.get(expanded(assertion['attr'])) if 'attr' in assertion else node.text
                  for node in nodes]
        expected = assertion.get('edited_values', assertion['values']) if edited else assertion['values']
        if actual != expected:
            raise ValueError(f'{part} {path}: expected {expected!r}, actual {actual!r}')


def write_copy(target, parts):
    with zipfile.ZipFile(target, 'x') as out:
        for name, raw in parts.items():
            out.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), raw)


def changed(parts, part, old, new):
    result = dict(parts)
    if result[part].count(old) != 1:
        raise AssertionError(f'expected unique mutation target in {part}')
    result[part] = result[part].replace(old, new, 1)
    return result


class OpenAIDCOIROfficeStructuralChecks:
    def office_fixture(self, fmt):
        module = importlib.import_module(f'openai_dcoir_{fmt}_roundtrip')
        self.assertTrue(callable(getattr(module, 'verify_structural_edit', None)),
                        f'missing reusable dependency-free {fmt} edit verifier')
        manifest = json.loads((FIXTURE_ROOT / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['intended_targets'], ['openai_dcoir_analyst'])
        fixture = manifest['fixtures'][fmt]
        source = FIXTURE_ROOT / fixture['file']
        self.assertEqual(digest(source.read_bytes()), fixture['sha256'])
        return module, fixture, source

    def office_pair(self, fmt, root):
        module, fixture, baseline = self.office_fixture(fmt)
        original = root / ('original.' + fmt)
        edited = root / ('edited.' + fmt)
        shutil.copyfile(baseline, original)
        data, parts = module.snapshot(original)
        self.assertEqual(digest(data), fixture['sha256'])
        verify_manifest(parts, fixture)
        e = fixture['edit']
        modified = changed(parts, e['part'], e['old'].encode(), e['new'].encode())
        write_copy(edited, modified)
        _, actual = module.snapshot(edited)
        verify_manifest(actual, fixture, edited=True)
        result = module.verify_structural_edit(original, edited, fixture['sha256'])
        self.assertEqual(result['changed_parts'], [e['part']])
        self.assertEqual(result['edited_sha256'], digest(edited.read_bytes()))
        self.assertEqual(digest(original.read_bytes()), fixture['sha256'])
        return module, fixture, original, edited, actual

    def test_xlsx_portable_saved_content_and_copy_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            self.office_pair('xlsx', Path(directory))

    def test_xlsx_actual_diagnostic_export_inventory(self):
        # The calculated export and native fixture have different chart paths.
        # Test the actual saved export against the comparator's exact inventory.
        from openai_dcoir_xlsx_visual import DIAGNOSTIC_PARTS
        _, fixture, native = self.office_fixture('xlsx')
        spec = fixture['diagnostic_baseline']
        diagnostic = FIXTURE_ROOT / spec['file']
        raw = diagnostic.read_bytes()
        self.assertEqual(digest(raw), spec['sha256'])
        with zipfile.ZipFile(diagnostic) as saved, zipfile.ZipFile(native) as source:
            names = saved.namelist()
            self.assertEqual(len(names), spec['part_count'])
            self.assertEqual(len(names), len(set(names)))
            self.assertIn(spec['chart_part'], names)
            self.assertNotIn(spec['native_chart_part'], names)
            self.assertIn(spec['native_chart_part'], source.namelist())
            rels = ET.fromstring(saved.read('xl/drawings/_rels/drawing1.xml.rels'))
            self.assertEqual([r.get('Target') for r in rels], ['/' + spec['chart_part']])
            self.assertEqual(set(names), DIAGNOSTIC_PARTS)
        self.assertEqual(digest(diagnostic.read_bytes()), spec['sha256'])

    def test_pptx_portable_saved_content_and_copy_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            self.office_pair('pptx', Path(directory))

    def test_xlsx_portable_formula_regression_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, fixture, original, _, parts = self.office_pair('xlsx', root)
            bad = root / 'bad.xlsx'
            mutation = changed(parts, 'xl/worksheets/sheet1.xml', b'<f>B2*B3</f>', b'<f>B2+B3</f>')
            write_copy(bad, mutation)
            with self.assertRaisesRegex(ValueError, 'expected.*actual'):
                verify_manifest(module.snapshot(bad)[1], fixture, edited=True)
            with self.assertRaisesRegex(ValueError, 'unapproved worksheet change'):
                module.verify_structural_edit(original, bad, fixture['sha256'])
            self.assertEqual(digest(original.read_bytes()), fixture['sha256'])

    def test_pptx_portable_rejects_malformed_package_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, fixture, original, _, parts = self.office_pair('pptx', root)
            rel = 'ppt/slides/_rels/slide1.xml.rels'
            types = '[Content_Types].xml'
            cases = []
            for name, value in (
                    ('empty', ''), ('url', 'https://example.invalid/x'),
                    ('network', '//example.invalid/x'), ('whitespace', ' '),
                    ('backslash', '..\\slideLayouts\\slideLayout6.xml'),
                    ('dangling', '../slideLayouts/missing.xml'),
                    ('spaced-network', ' //example.invalid/x')):
                tree = ET.fromstring(parts[rel])
                tree[0].set('Target', value)
                cases.append((name, rel, ET.tostring(tree, encoding='utf-8')))
            tree = ET.fromstring(parts[types])
            main = next(n for n in tree if n.get('PartName') == '/ppt/presentation.xml')
            main.set('ContentType', 'application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml')
            cases.append(('active-type', types, ET.tostring(tree, encoding='utf-8')))
            tree = ET.fromstring(parts[types])
            main = next(n for n in tree if n.get('PartName') == '/ppt/presentation.xml')
            tree.remove(main)
            cases.append(('missing-main-type', types, ET.tostring(tree, encoding='utf-8')))
            for name, part, raw in cases:
                with self.subTest(case=name):
                    bad = root / (name + '.pptx')
                    write_copy(bad, dict(parts, **{part: raw}))
                    with self.assertRaisesRegex(ValueError, 'PPTX qualification'):
                        module.snapshot(bad)
            self.assertEqual(digest(original.read_bytes()), fixture['sha256'])

    def test_pptx_portable_lost_object_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, fixture, original, _, parts = self.office_pair('pptx', root)
            part = 'ppt/slides/slide2.xml'
            tree = ET.fromstring(parts[part])
            shapes = tree.find('.//p:spTree', NS)
            table = [node for node in shapes if node.find('.//a:tbl', NS) is not None]
            self.assertEqual(len(table), 1)
            shapes.remove(table[0])
            mutation = dict(parts, **{part: ET.tostring(tree, encoding='utf-8')})
            bad = root / 'bad.pptx'
            write_copy(bad, mutation)
            with self.assertRaisesRegex(ValueError, 'expected.*actual'):
                verify_manifest(module.snapshot(bad)[1], fixture, edited=True)
            with self.assertRaisesRegex(ValueError, 'unapproved package part'):
                module.verify_structural_edit(original, bad, fixture['sha256'])
            self.assertEqual(digest(original.read_bytes()), fixture['sha256'])

    def test_office_portable_refuses_invalid_or_tampered_copy(self):
        for fmt in ('xlsx', 'pptx'):
            with self.subTest(format=fmt), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                module, fixture, original, edited, parts = self.office_pair(fmt, root)
                with self.assertRaisesRegex(ValueError, 'alias'):
                    module.verify_structural_edit(original, original, fixture['sha256'])
                broken = root / ('corrupt.' + fmt)
                broken.write_bytes(b'not an Office archive')
                with self.assertRaises(ValueError):
                    module.verify_structural_edit(original, broken, fixture['sha256'])
                active = root / ('active.' + fmt)
                active_parts = dict(parts, **{('xl/' if fmt == 'xlsx' else 'ppt/') + 'vbaProject.bin': b'synthetic'})
                write_copy(active, active_parts)
                with self.assertRaises(ValueError):
                    module.verify_structural_edit(original, active, fixture['sha256'])
                self.assertEqual(digest(original.read_bytes()), fixture['sha256'])
                original.write_bytes(edited.read_bytes())
                with self.assertRaisesRegex(ValueError, 'original'):
                    module.verify_structural_edit(original, edited, fixture['sha256'])


if __name__ == '__main__':
    class StandaloneOfficeTests(OpenAIDCOIROfficeStructuralChecks, unittest.TestCase):
        pass

    unittest.main(verbosity=2)
