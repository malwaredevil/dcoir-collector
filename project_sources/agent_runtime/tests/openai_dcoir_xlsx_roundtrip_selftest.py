"""Optional real-workbook regression qualification; synthetic fixtures only."""
import hashlib
import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path


class XlsxRoundtripTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('openai_dcoir_xlsx_roundtrip'),
                             'Missing native XLSX qualification harness')
        import openai_dcoir_xlsx_roundtrip as fixture
        self.f = fixture
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = self.root / 'original.xlsx'
        self.edited = self.root / 'edited.xlsx'
        fixture.generate(self.original)
        self.digest = hashlib.sha256(self.original.read_bytes()).hexdigest()

    def edit(self):
        self.f.edit(self.original, self.edited)
        return self.f.verify_edit(self.original, self.edited, self.digest)

    def unchanged(self):
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)

    def test_native_roundtrip_preserves_every_other_part(self):
        self.f.verify_content(self.original, 2)
        result = self.edit()
        self.assertEqual(result['changed_parts'], ['xl/worksheets/sheet1.xml'])
        self.assertEqual(result['original_sha256'], self.digest)
        self.assertEqual(result['edited_sha256'], hashlib.sha256(self.edited.read_bytes()).hexdigest())
        self.unchanged()

    def test_actual_formula_engine_recalculates_both_inputs(self):
        self.edit()
        # A real calculation engine reads saved files. These expected numbers
        # are independent of formula/cache output and deliberately change.
        expected = {'Evidence!B4': 10, 'Evidence!B5': 7, 'Summary!B2': 10}
        self.assertEqual(self.f.calculate(self.original, 2), expected)
        expected = {'Evidence!B4': 20, 'Evidence!B5': 9, 'Summary!B2': 20}
        self.assertEqual(self.f.calculate(self.edited, 4), expected)
        self.unchanged()

    def test_rejects_formula_chart_style_and_hidden_sheet_damage(self):
        from openpyxl import load_workbook
        self.edit()
        mutations = (
            lambda w: setattr(w['Evidence']['B4'], 'value', '=B2+B3'),
            lambda w: setattr(w['Evidence']['B4'], 'value', 20),
            lambda w: w['Evidence']._charts.clear(),
            lambda w: setattr(w['Evidence']._charts[0].series[0].val.numRef, 'f', "'Evidence'!$B$3:$B$4"),
            lambda w: setattr(w['Evidence']['B2'], 'number_format', '0.00'),
            lambda w: setattr(w['Controls'], 'sheet_state', 'visible'),
            lambda w: setattr(w['Evidence']['A7'], 'data_type', 'f'),
            lambda w: setattr(w['Evidence'], 'freeze_panes', 'C2'),
        )
        for i, change in enumerate(mutations):
            with self.subTest(defect=i):
                book = load_workbook(self.edited)
                change(book)
                bad = self.root / f'bad-{i}.xlsx'
                book.save(bad)
                book.close()
                with self.assertRaises(ValueError):
                    self.f.verify_edit(self.original, bad, self.digest)
        self.unchanged()

    def test_failure_does_not_replace_original_or_existing_destination(self):
        from openpyxl import load_workbook
        self.edit()
        prior = self.edited.read_bytes()
        for destination in (self.edited, self.original, self.root / 'bad.xlsm'):
            with self.subTest(destination=destination.name):
                with self.assertRaises((ValueError, FileExistsError)):
                    self.f.edit(self.original, destination)
        self.assertEqual(self.edited.read_bytes(), prior)
        negative = self.root / 'negative'
        negative.mkdir()
        corrupt = negative / 'corrupt.xlsx'
        corrupt.write_bytes(b'not a workbook')
        target = negative / 'edited.xlsx'
        with self.assertRaisesRegex(ValueError, 'readback'):
            self.f.edit(corrupt, target)
        self.assertFalse(target.exists())
        book = load_workbook(self.original)
        book['Evidence'].protection.sheet = True
        protected = negative / 'protected.xlsx'
        book.save(protected)
        book.close()
        with self.assertRaisesRegex(ValueError, 'protected'):
            self.f.edit(protected, target)
        self.assertFalse(target.exists())
        self.unchanged()

    def test_rejects_unsupported_part_and_external_relationship(self):
        self.edit()
        for external in (False, True):
            negative = self.root / f'negative-{external}'
            negative.mkdir()
            bad = negative / 'unsafe.xlsx'
            with zipfile.ZipFile(self.original) as src, zipfile.ZipFile(bad, 'x') as dst:
                for name in src.namelist():
                    data = src.read(name)
                    if external and name == '_rels/.rels':
                        import re
                        data, replaced = re.subn(rb'Target="/?xl/workbook.xml"',
                            b'Target="https://example.invalid/x" TargetMode="External"', data)
                        self.assertEqual(replaced, 1)
                    dst.writestr(name, data)
                if not external:
                    dst.writestr('xl/vbaProject.bin', b'synthetic non-executable bytes')
            self.assertNotEqual(bad.read_bytes(), self.original.read_bytes())
            target = negative / 'edited.xlsx'
            with self.assertRaisesRegex(ValueError, 'external' if external else 'unsupported'):
                self.f.edit(bad, target)
            self.assertFalse(target.exists())
        self.unchanged()


if __name__ == '__main__':
    unittest.main(verbosity=2)
