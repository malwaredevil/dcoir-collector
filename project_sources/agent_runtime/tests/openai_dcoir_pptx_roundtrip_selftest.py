"""Optional native slide regression; generated synthetic fixtures only."""
import hashlib
import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path


class PptxRoundtripTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('openai_dcoir_pptx_roundtrip'),
                             'Missing real-library PPTX qualification harness')
        import openai_dcoir_pptx_roundtrip as fixture
        self.f = fixture
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = self.root / 'original.pptx'
        self.edited = self.root / 'edited.pptx'
        fixture.generate(self.original)
        self.original_hash = hashlib.sha256(self.original.read_bytes()).hexdigest()

    def edit(self):
        self.f.edit(self.original, self.edited)
        return self.f.verify_edit(self.original, self.edited, self.original_hash)

    def unchanged(self):
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(),
                         self.original_hash)

    def mutate(self, name, part, transform):
        target = self.root / (name + '.pptx')
        with zipfile.ZipFile(self.edited) as source, zipfile.ZipFile(target, 'x') as out:
            self.assertIn(part, source.namelist())
            for entry in source.infolist():
                raw = source.read(entry)
                if entry.filename == part:
                    changed = transform(raw)
                    self.assertNotEqual(raw, changed)
                    raw = changed
                out.writestr(entry, raw)
        return target

    def test_native_generation_and_copy_edit(self):
        self.assertEqual(self.f.verify_content(self.original, 'TEST-STATUS-OLD'),
                         self.original_hash)
        result = self.edit()
        self.assertEqual(result['changed_parts'], ['ppt/slides/slide1.xml'])
        self.assertEqual(result['edited_sha256'], hashlib.sha256(self.edited.read_bytes()).hexdigest())
        self.unchanged()

    def test_refuses_alias_overwrite_and_ambiguous_marker(self):
        self.edit()
        before = self.edited.read_bytes()
        for target in (self.edited, self.original):
            with self.assertRaises((ValueError, FileExistsError)):
                self.f.edit(self.original, target)
        self.assertEqual(self.edited.read_bytes(), before)
        from pptx import Presentation
        from pptx.util import Inches
        p = Presentation(self.original)
        p.slides[2].shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text = 'TEST-STATUS-OLD'
        bad = self.root / 'ambiguous.pptx'
        p.save(bad)
        target = self.root / 'refused.pptx'
        with self.assertRaisesRegex(ValueError, 'marker'):
            self.f.edit(bad, target)
        self.assertFalse(target.exists())
        self.unchanged()

    def test_detects_lost_objects_and_changed_notes(self):
        self.edit()
        from pptx import Presentation
        for name, slide, predicate in (('chart', 1, lambda s: s.has_chart),
                                        ('table', 1, lambda s: s.has_table),
                                        ('picture', 2, lambda s: s.name == 'Evidence image')):
            with self.subTest(object=name):
                p = Presentation(self.edited)
                shape = next(s for s in p.slides[slide].shapes if predicate(s))
                shape.element.getparent().remove(shape.element)
                target = self.root / (name + '.pptx')
                p.save(target)
                with self.assertRaisesRegex(ValueError, 'PPTX qualification'):
                    self.f.verify_edit(self.original, target, self.original_hash)
        p = Presentation(self.edited)
        p.slides[2].notes_slide.notes_text_frame.text = 'Changed synthetic notes'
        target = self.root / 'notes.pptx'
        p.save(target)
        with self.assertRaisesRegex(ValueError, 'notes'):
            self.f.verify_edit(self.original, target, self.original_hash)
        self.unchanged()

    def test_detects_chart_data_and_master_drift(self):
        self.edit()
        bad = self.mutate('master', 'ppt/slideMasters/slideMaster1.xml',
                          lambda x: x.replace(b'name="Office Theme"', b'name="Altered Theme"', 1)
                          if b'name="Office Theme"' in x else x + b'\n')
        with self.assertRaisesRegex(ValueError, 'unapproved package part'):
            self.f.verify_edit(self.original, bad, self.original_hash)
        bad = self.mutate('data', 'ppt/charts/chart1.xml',
                          lambda x: x.replace(b'<c:v>7</c:v>', b'<c:v>8</c:v>', 1))
        with self.assertRaisesRegex(ValueError, 'chart'):
            self.f.verify_edit(self.original, bad, self.original_hash)
        self.unchanged()

    def test_invalid_packages_refuse_before_output(self):
        self.edit()
        corrupt = self.root / 'corrupt.pptx'
        corrupt.write_bytes(b'Not a presentation')
        extra = self.root / 'active.pptx'
        extra.write_bytes(self.original.read_bytes())
        with zipfile.ZipFile(extra, 'a') as z:
            z.writestr('ppt/vbaProject.bin', b'synthetic nonexecutable marker')
        external = self.mutate('external', 'ppt/slides/_rels/slide1.xml.rels',
                               lambda x: x.replace(b'</Relationships>',
                                   b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.invalid/fixture" TargetMode="External"/></Relationships>'))
        invalid_targets = []
        for name, target_value in (('empty-target', ''), ('url-target', 'https://example.invalid/x'),
                                   ('network-target', '//example.invalid/x'),
                                   ('space-target', ' '), ('tab-target', '\t'),
                                   ('backslash-target', r'..\slideLayouts\slideLayout1.xml')):
            relationship = (
                '<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                f'Target="{target_value}"/></Relationships>'
            ).encode()
            invalid_targets.append((name, self.mutate(
                name, 'ppt/slides/_rels/slide1.xml.rels',
                lambda x, relationship=relationship: x.replace(b'</Relationships>', relationship))))
        for name, path in (('corrupt', corrupt), ('active', extra), ('external', external),
                           *invalid_targets):
            with self.subTest(case=name):
                target = self.root / (name + '-refused.pptx')
                with self.assertRaisesRegex(ValueError, 'PPTX qualification'):
                    self.f.edit(path, target)
                self.assertFalse(target.exists())
        self.unchanged()

    def test_refuses_reserved_native_output_name(self):
        target = self.root / 'CON.pptx'
        with self.assertRaisesRegex(ValueError, 'output name'):
            self.f.edit(self.original, target)
        self.assertFalse(target.exists())
        self.unchanged()

    def test_rendered_slides_and_unapproved_visual_change(self):
        self.edit()
        f = self.f
        a = f.render(self.original, self.root / 'baseline')
        b = f.render(self.edited, self.root / 'after')
        result = f.compare_renders(a, b)
        self.assertEqual(result['slides'], 3)
        self.assertGreater(result['changed_pixels'], 0)
        self.assertEqual(result['outside_region_pixels'], 0)
        from pptx import Presentation
        from pptx.util import Inches
        p = Presentation(self.edited)
        p.slides[2].shapes[1].left += Inches(.25)
        target = self.root / 'shifted.pptx'
        p.save(target)
        shifted = f.render(target, self.root / 'shifted')
        with self.assertRaisesRegex(ValueError, 'visual'):
            f.compare_renders(a, shifted)
        self.unchanged()


if __name__ == '__main__':
    unittest.main(verbosity=2)
