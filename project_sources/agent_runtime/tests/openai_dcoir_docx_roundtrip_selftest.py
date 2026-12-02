"""Optional real-library qualification; synthetic data only, not hosted GPT/CI proof."""
import hashlib
import tempfile
import unittest
from pathlib import Path


class DocxRoundtripTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('openai_dcoir_docx_roundtrip'),
                             'Missing real-library DOCX qualification harness')
        import openai_dcoir_docx_roundtrip as fixture
        self.fixture = fixture
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = self.root / 'original.docx'
        self.edited = self.root / 'edited.docx'
        fixture.generate(self.original)
        self.digest = hashlib.sha256(self.original.read_bytes()).hexdigest()

    def edit(self):
        self.fixture.edit(self.original, self.edited)
        return self.fixture.verify_edit(self.original, self.edited, self.digest)

    def test_native_generation_and_copy_edit(self):
        f = self.fixture
        f.verify_content(self.original, 'TEST-STATUS-OLD')
        result = self.edit()
        self.assertEqual(result['changed_parts'], ['word/document.xml'])
        self.assertEqual(result['original_sha256'], self.digest)
        self.assertEqual(result['edited_sha256'], hashlib.sha256(self.edited.read_bytes()).hexdigest())

    def test_copy_edit_refuses_overwrite_and_ambiguous_marker(self):
        f = self.fixture
        self.edit()
        before = self.edited.read_bytes()
        with self.assertRaises((ValueError, FileExistsError)):
            f.edit(self.original, self.edited)
        self.assertEqual(self.edited.read_bytes(), before)
        with self.assertRaises((ValueError, FileExistsError)):
            f.edit(self.original, self.original)
        from docx import Document
        d = Document(self.original)
        d.add_paragraph('TEST-STATUS-OLD')
        ambiguous = self.root / 'ambiguous.docx'
        d.save(ambiguous)
        target = self.root / 'refused.docx'
        with self.assertRaisesRegex(ValueError, 'marker'):
            f.edit(ambiguous, target)
        self.assertFalse(target.exists())
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)

    def test_unrelated_header_and_missing_image_regressions(self):
        f = self.fixture
        self.edit()
        from docx import Document
        d = Document(self.edited)
        d.sections[0].header.paragraphs[0].text = 'Changed synthetic header'
        bad = self.root / 'bad.docx'
        d.save(bad)
        with self.assertRaises(ValueError):
            f.verify_edit(self.original, bad, self.digest)
        d = Document(self.edited)
        shape = d.inline_shapes[0]._inline
        shape.getparent().remove(shape)
        lost = self.root / 'lost.docx'
        d.save(lost)
        with self.assertRaises(ValueError):
            f.verify_edit(self.original, lost, self.digest)
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)

    def test_refuses_unsupported_native_templates_before_edit(self):
        import zipfile
        f = self.fixture
        with zipfile.ZipFile(self.original) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        mutations = (
            ('protected', 'word/settings.xml', b'</w:settings>',
             b'<w:documentProtection w:edit="readOnly" w:enforcement="1"/></w:settings>'),
            ('control', 'word/document.xml', b'<w:sectPr',
             b'<w:sdt><w:sdtPr/><w:sdtContent><w:p/></w:sdtContent></w:sdt><w:sectPr'),
            ('external', 'word/_rels/document.xml.rels', b'</Relationships>',
             b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.invalid/fixture" TargetMode="External"/></Relationships>'),
        )
        for variant, name, old, new in mutations:
            with self.subTest(variant=variant):
                self.assertEqual(parts[name].count(old), 1)
                modified = dict(parts)
                modified[name] = modified[name].replace(old, new, 1)
                bad = self.root / (variant + '.docx')
                with zipfile.ZipFile(bad, 'x') as out:
                    for part, raw in modified.items():
                        out.writestr(part, raw)
                before = bad.read_bytes()
                folder = self.root / ('refused-' + variant)
                folder.mkdir()
                target = folder / 'edited.docx'
                reason = 'external or unsupported relationship' if variant == 'external' else 'unsupported protected or control construct'
                with self.assertRaisesRegex(ValueError, reason):
                    f.edit(bad, target)
                self.assertFalse(target.exists())
                self.assertEqual(bad.read_bytes(), before)
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)

    def test_refuses_unexpected_native_package_part(self):
        import zipfile
        f = self.fixture
        bad = self.root / 'unknown.docx'
        with zipfile.ZipFile(self.original) as source, zipfile.ZipFile(bad, 'x') as out:
            for name in source.namelist():
                out.writestr(name, source.read(name))
            out.writestr('word/vbaProject.bin', b'SYNTHETIC-NOT-EXECUTABLE')
        before = bad.read_bytes()
        with self.assertRaisesRegex(ValueError, 'unsupported or missing package part'):
            f.edit(bad, self.edited)
        self.assertFalse(self.edited.exists())
        self.assertEqual(bad.read_bytes(), before)

    def test_refuses_reserved_native_output_name(self):
        target = self.root / 'CON.docx'
        with self.assertRaisesRegex(ValueError, 'output name'):
            self.fixture.edit(self.original, target)
        self.assertFalse(target.exists())
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)

    def test_rendered_pages_and_unapproved_visual_change(self):
        f = self.fixture
        self.edit()
        a = f.render(self.original, self.root / 'baseline')
        b = f.render(self.edited, self.root / 'after')
        result = f.compare_renders(a, b)
        self.assertGreaterEqual(result['pages'], 2)
        self.assertGreater(result['changed_pixels'], 0)
        self.assertEqual(result['outside_region_pixels'], 0)
        # Valid saved-byte mutation: a real renderer must expose the shifted table.
        from docx import Document
        from docx.shared import Inches
        d = Document(self.edited)
        d.sections[0].left_margin = Inches(1.25)
        bad = self.root / 'shifted.docx'
        d.save(bad)
        c = f.render(bad, self.root / 'shifted')
        with self.assertRaisesRegex(ValueError, 'visual'):
            f.compare_renders(a, c)
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), self.digest)


if __name__ == '__main__':
    unittest.main(verbosity=2)
