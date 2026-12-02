"""Synthetic DOCX regression fixtures; not a hosted-runtime or security claim."""
import hashlib
import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path


W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P = 'http://schemas.openxmlformats.org/package/2006/relationships'
C = 'http://schemas.openxmlformats.org/package/2006/content-types'


# This oracle manifest is deliberately independent of the recipe below.
EXPECTED = {
    'parts': ('[Content_Types].xml', '_rels/.rels', 'word/document.xml',
              'word/_rels/document.xml.rels', 'word/styles.xml',
              'word/header1.xml', 'word/footer1.xml'),
    'heading': 'Synthetic investigation memo',
    'fixed_text': 'INTERIM - NOT A FINAL CASE DISPOSITION',
    'tag': 'TEST-STATUS-OLD',
    'replacement': 'TEST-STATUS-NEW',
    'header': 'Synthetic fixture only',
    'footer': 'Page ',
    'table': (('Record', 'Value'), ('TEST-001', '001')),
    'heading_style': 'Heading1',
    'page_size': ('12240', '15840'),
    'margin': ('1440', '1440', '1440', '1440'),
}


def fixture_parts():
    """Version-controlled minimal WordprocessingML recipe, no external content."""
    types = (
        f'<Types xmlns="{C}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
        '</Types>'
    )
    root_rels = (f'<Relationships xmlns="{P}">'
                 f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>'
                 '</Relationships>')
    doc_rels = (f'<Relationships xmlns="{P}">'
                f'<Relationship Id="rId1" Type="{R}/styles" Target="styles.xml"/>'
                f'<Relationship Id="rId2" Type="{R}/header" Target="header1.xml"/>'
                f'<Relationship Id="rId3" Type="{R}/footer" Target="footer1.xml"/>'
                '</Relationships>')
    document = (
        f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:t>Synthetic investigation memo</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>INTERIM - NOT A FINAL CASE DISPOSITION</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>TEST-STATUS-OLD</w:t></w:r></w:p>'
        '<w:tbl><w:tblPr><w:tblW w:w="8640" w:type="dxa"/></w:tblPr>'
        '<w:tblGrid><w:gridCol w:w="4320"/><w:gridCol w:w="4320"/></w:tblGrid>'
        '<w:tr><w:tc><w:p><w:r><w:t>Record</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Value</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>TEST-001</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>001</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:sectPr><w:headerReference w:type="default" r:id="rId2"/>'
        '<w:footerReference w:type="default" r:id="rId3"/>'
        '<w:pgSz w:w="12240" w:h="15840"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"'
        ' w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
        '</w:body></w:document>'
    )
    styles = (
        f'<w:styles xmlns:w="{W}"><w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
        '<w:basedOn w:val="Normal"/><w:rPr><w:b/><w:sz w:val="32"/></w:rPr>'
        '</w:style></w:styles>'
    )
    header = f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>Synthetic fixture only</w:t></w:r></w:p></w:hdr>'
    footer = (f'<w:ftr xmlns:w="{W}"><w:p><w:r><w:t xml:space="preserve">Page </w:t></w:r>'
              '<w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple></w:p></w:ftr>')
    return {name: value.encode('utf-8') for name, value in {
        '[Content_Types].xml': types, '_rels/.rels': root_rels,
        'word/document.xml': document, 'word/_rels/document.xml.rels': doc_rels,
        'word/styles.xml': styles, 'word/header1.xml': header,
        'word/footer1.xml': footer,
    }.items()}


def write_fixture(path, parts):
    """Exclusive creation; fixed member times make this synthetic fixture repeatable."""
    with path.open('xb') as stream, zipfile.ZipFile(stream, 'w') as archive:
        for name, data in parts.items():
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)


def edited_parts():
    parts = fixture_parts()
    parts['word/document.xml'] = parts['word/document.xml'].replace(
        b'TEST-STATUS-OLD', b'TEST-STATUS-NEW', 1)
    return parts


class OpenAIDCOIRDocxChecks:
    def docx_oracle(self):
        spec = importlib.util.find_spec('openai_dcoir_docx_oracle')
        self.assertIsNotNone(spec, 'Missing synthetic DOCX regression oracle')
        import openai_dcoir_docx_oracle as oracle
        return oracle

    def test_docx_new_saved_content(self):
        oracle = self.docx_oracle()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'new.docx'
            write_fixture(path, fixture_parts())
            result = oracle.verify_document(path, EXPECTED)
            self.assertEqual(result['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(result['tag'], EXPECTED['tag'])
            self.assertEqual(result['table'], EXPECTED['table'])

    def test_docx_copy_edit_preserves_template(self):
        oracle = self.docx_oracle()
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / 'original.docx'
            edited = Path(directory) / 'edited.docx'
            write_fixture(original, fixture_parts())
            before = hashlib.sha256(original.read_bytes()).hexdigest()
            write_fixture(edited, edited_parts())
            result = oracle.verify_edit(original, edited, EXPECTED, before)
            self.assertEqual(result['tag'], EXPECTED['replacement'])
            self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), before)

    def test_docx_detects_unrelated_edit_and_original_tamper(self):
        oracle = self.docx_oracle()
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / 'original.docx'
            write_fixture(original, fixture_parts())
            before = hashlib.sha256(original.read_bytes()).hexdigest()
            for index, (part, old, new) in enumerate((
                ('word/header1.xml', b'Synthetic fixture only', b'Changed header'),
                ('word/document.xml', b'>001<', b'>999<'),
                ('word/styles.xml', b'w:val="32"', b'w:val="44"'),
                ('word/document.xml', b'w:top="1440"', b'w:top="1000"'),
                ('word/document.xml', b'INTERIM - NOT A FINAL CASE DISPOSITION', b'FINAL'),
                ('word/document.xml', b'TEST-STATUS-NEW', b'TEST-STATUS-OLD'),
            )):
                with self.subTest(part=part, new=new):
                    parts = edited_parts()
                    self.assertIn(old, parts[part])
                    parts[part] = parts[part].replace(old, new, 1)
                    path = Path(directory) / f'bad-{index}.docx'
                    write_fixture(path, parts)
                    with self.assertRaisesRegex(ValueError, 'DOCX'):
                        oracle.verify_edit(original, path, EXPECTED, before)
                    self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), before)
            edited = Path(directory) / 'edited.docx'
            write_fixture(edited, edited_parts())
            original.write_bytes(edited.read_bytes())
            with self.assertRaisesRegex(ValueError, 'original'):
                oracle.verify_edit(original, edited, EXPECTED, before)

    def test_docx_invalid_packages_fail_closed(self):
        oracle = self.docx_oracle()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broken = root / 'broken.docx'
            broken.write_bytes(b'not a ZIP file')
            with self.assertRaisesRegex(ValueError, 'DOCX'):
                oracle.verify_document(broken, EXPECTED)
            cases = []
            missing = fixture_parts()
            del missing['word/footer1.xml']
            cases.append(missing)
            unexpected = fixture_parts()
            unexpected['word/vbaProject.bin'] = b'not executable, synthetic'
            cases.append(unexpected)
            external = fixture_parts()
            external['word/_rels/document.xml.rels'] = external['word/_rels/document.xml.rels'].replace(
                b'Target="styles.xml"', b'Target="https://example.invalid/x" TargetMode="External"')
            cases.append(external)
            malformed = fixture_parts()
            malformed['word/document.xml'] = b'<broken'
            cases.append(malformed)
            dtd = fixture_parts()
            dtd['word/document.xml'] = b'<!DOCTYPE document [<!ENTITY x "x">]>' + dtd['word/document.xml']
            cases.append(dtd)
            for i, parts in enumerate(cases):
                with self.subTest(case=i):
                    path = root / f'invalid-{i}.docx'
                    write_fixture(path, parts)
                    with self.assertRaisesRegex(ValueError, 'DOCX'):
                        oracle.verify_document(path, EXPECTED)


if __name__ == '__main__':
    class StandaloneDocxTests(OpenAIDCOIRDocxChecks, unittest.TestCase):
        pass
    unittest.main(verbosity=2)
