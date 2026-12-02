"""Optional regression tests against an actual synthetic renderer capture.

Usage: python openai_dcoir_xlsx_visual_selftest.py CAPTURE_DIRECTORY
The capture must contain genuine paired sheet images and diagnostic workbooks.
"""
import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


CAPTURE = None
MANIFEST = None


class XlsxVisualTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('openai_dcoir_xlsx_visual'),
                             'Missing reusable XLSX visual comparison harness')
        import openai_dcoir_xlsx_visual as visual
        self.visual = visual
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in visual.CAPTURE_FILES:
            shutil.copyfile(CAPTURE / name, self.root / name)
        self.original = self.root / 'original.xlsx'
        self.edited = self.root / 'edited.xlsx'
        self.before = (self.original.read_bytes(), self.edited.read_bytes())

    def qualify(self):
        result = self.visual.qualify_capture(self.root, MANIFEST)
        self.assertEqual(self.original.read_bytes(), self.before[0])
        self.assertEqual(self.edited.read_bytes(), self.before[1])
        self.assertIsNone(result['validated_download_link'])
        return result

    def failure(self, message):
        result = self.qualify()
        self.assertEqual(result['status'], 'failed', result)
        self.assertFalse(result['visual_checked'])
        self.assertRegex(result['diagnostic']['reason'], message)
        self.assertEqual(result['format'], 'XLSX')
        self.assertEqual(result['fixture'], 'openai_dcoir_office')

    def reseal_capture(self, name):
        # Mutation controls change declared bytes as well, so they cannot pass
        # merely because the capture receipt still has a previous hash.
        receipt = self.root / 'capture.json'
        data = json.loads(receipt.read_text(encoding='utf-8'))
        data['files'][name] = hashlib.sha256((self.root / name).read_bytes()).hexdigest()
        receipt.write_text(json.dumps(data), encoding='utf-8')

    def test_real_capture_checks_all_sheets_and_caches(self):
        result = self.qualify()
        self.assertEqual(result['status'], 'passed', result)
        self.assertTrue(result['source_preserved'])
        self.assertTrue(result['native_verified'])
        self.assertTrue(result['diagnostic_cache_verified'])
        self.assertTrue(result['visual_checked'])
        self.assertEqual(result['changed_pixels'], {'Evidence': 15746, 'Summary': 94, 'Controls': 0})
        self.assertEqual(result['outside_region_pixels'], 0)
        self.assertEqual(result['cached_values'], {'original': [10, 7, 10], 'edited': [20, 9, 20]})

    def test_rejects_loss_inside_allowed_chart_region(self):
        from PIL import Image, ImageDraw
        path = self.root / 'edited-Evidence.png'
        with Image.open(path) as image:
            image = image.convert('RGB')
        ImageDraw.Draw(image).rectangle((730, 190, 900, 410), fill='white')
        image.save(path)
        self.reseal_capture(path.name)
        self.failure('reviewed raster mismatch')

    def test_rejects_unrelated_sheet_change(self):
        from PIL import Image
        path = self.root / 'edited-Controls.png'
        with Image.open(path) as image:
            image = image.convert('RGB')
        image.putpixel((0, 0), (1, 2, 3))
        image.save(path)
        self.reseal_capture(path.name)
        self.failure('outside authorized regions')

    def test_rejects_missing_renderer_evidence(self):
        (self.root / 'edited-Summary.png').unlink()
        self.failure('missing|regular')

    def test_rejects_stale_capture_and_fake_unchanged_edit(self):
        path = self.root / 'edited-Evidence.png'
        shutil.copyfile(self.root / 'original-Evidence.png', path)
        self.failure('capture hash mismatch')
        self.reseal_capture(path.name)
        self.failure('reviewed raster mismatch|no authorized visual change')

    def test_rejects_incorrect_diagnostic_formula_cache(self):
        path = self.root / 'edited-calculated-copy.xlsx'
        new = self.root / 'bad-cache.tmp'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(new, 'x') as out:
            for name in source.namelist():
                raw = source.read(name)
                if name == 'xl/worksheets/sheet1.xml':
                    # Change the B4 cached result without removing its formula.
                    import xml.etree.ElementTree as ET
                    tree = ET.fromstring(raw)
                    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
                    cell = tree.find(f'.//{ns}c[@r="B4"]/{ns}v')
                    self.assertEqual(cell.text, '20')
                    cell.text = '10'
                    raw = ET.tostring(tree, encoding='utf-8')
                out.writestr(name, raw)
        new.replace(path)
        self.reseal_capture(path.name)
        self.failure('cached calculation mismatch')

    def test_rejects_invalid_renderer_geometry_and_oversized_png(self):
        import struct
        import zlib
        from PIL import Image
        path = self.root / 'edited-Evidence.png'
        Image.new('RGB', (20, 20), 'white').save(path)
        self.reseal_capture(path.name)
        self.failure('geometry')
        raw = (CAPTURE / path.name).read_bytes()
        self.assertEqual(raw[12:16], b'IHDR')
        header = raw[12:16] + struct.pack('>II', 100000, 100000) + raw[24:29]
        path.write_bytes(raw[:12] + header + struct.pack('>I', zlib.crc32(header)) + raw[33:])
        self.reseal_capture(path.name)
        self.failure('render size limit')

    def test_rejects_unexpected_capture_paths_or_profile(self):
        path = self.root / 'capture.json'
        original = json.loads(path.read_text(encoding='utf-8'))
        bad = dict(original, profile='unreviewed-profile')
        path.write_text(json.dumps(bad), encoding='utf-8')
        self.failure('profile')
        bad = dict(original, files=dict(original['files'], **{'../other.png': '0' * 64}))
        path.write_text(json.dumps(bad), encoding='utf-8')
        self.failure('inventory')

    def test_rejects_duplicate_diagnostic_cell_even_with_matching_cache(self):
        import copy
        import xml.etree.ElementTree as ET
        ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        path = self.root / 'edited-calculated-copy.xlsx'
        new = self.root / 'duplicate.tmp'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(new, 'x') as out:
            for name in source.namelist():
                raw = source.read(name)
                if name == 'xl/worksheets/sheet1.xml':
                    tree = ET.fromstring(raw)
                    row = tree.find(f'.//{ns}row[@r="4"]')
                    cell = row.find(f'{ns}c[@r="B4"]')
                    self.assertIsNotNone(cell)
                    row.append(copy.deepcopy(cell))
                    raw = ET.tostring(tree, encoding='utf-8')
                out.writestr(name, raw)
        new.replace(path)
        self.reseal_capture(path.name)
        self.failure('duplicate diagnostic cell')

    def test_rejects_wrong_diagnostic_weight_and_additional_formula(self):
        import xml.etree.ElementTree as ET
        ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        path = self.root / 'edited-calculated-copy.xlsx'
        for variant in ('wrong-weight', 'extra-formula'):
            with self.subTest(variant=variant):
                new = self.root / 'bad-diagnostic.tmp'
                with zipfile.ZipFile(CAPTURE / path.name) as source, zipfile.ZipFile(new, 'x') as out:
                    for name in source.namelist():
                        raw = source.read(name)
                        if name == 'xl/worksheets/sheet1.xml':
                            root = ET.fromstring(raw)
                            if variant == 'wrong-weight':
                                node = root.find(f'.//{ns}c[@r="B3"]/{ns}v')
                                self.assertEqual(node.text, '5')
                                node.text = '6'
                            else:
                                row = root.find(f'.//{ns}row[@r="3"]')
                                cell = ET.SubElement(row, ns + 'c', {'r': 'C3'})
                                ET.SubElement(cell, ns + 'f').text = '1+1'
                                ET.SubElement(cell, ns + 'v').text = '2'
                            raw = ET.tostring(root, encoding='utf-8')
                        out.writestr(name, raw)
                new.replace(path)
                self.reseal_capture(path.name)
                self.failure('diagnostic (input|formula inventory) mismatch')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('usage: python openai_dcoir_xlsx_visual_selftest.py CAPTURE_DIRECTORY MANIFEST')
    CAPTURE, MANIFEST = map(Path, sys.argv[1:])
    unittest.main(argv=[sys.argv[0]], verbosity=2)
