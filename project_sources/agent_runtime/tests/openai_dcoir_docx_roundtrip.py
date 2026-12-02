"""Optional DOCX fixture qualification using python-docx, LibreOffice and PyMuPDF.

Only locally generated synthetic fixtures in private scratch space. This is
not a general upload validator, document service, or hosted GPT capability.
No runtime dependency or mandatory CI change is implied. Missing tools fail
this explicitly invoked qualification rather than silently passing.
"""
import hashlib
import io
import posixpath
import stat
import xml.etree.ElementTree as ET
import shutil
import subprocess
import zipfile
from pathlib import Path


OLD = 'TEST-STATUS-OLD'
NEW = 'TEST-STATUS-NEW'
TITLE = 'Synthetic investigation memo'
FIXED = 'INTERIM - NOT A FINAL CASE DISPOSITION'
HEADER = 'Synthetic fixture only'
ROW_COUNT = 44
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
MAX_BYTES = 4 * 1024 * 1024
REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
PARTS = frozenset((
    '[Content_Types].xml', '_rels/.rels', 'docProps/core.xml', 'docProps/app.xml',
    'word/document.xml', 'word/_rels/document.xml.rels', 'word/styles.xml',
    'word/stylesWithEffects.xml', 'word/settings.xml', 'word/webSettings.xml',
    'word/fontTable.xml', 'word/theme/theme1.xml', 'customXml/item1.xml',
    'customXml/_rels/item1.xml.rels', 'customXml/itemProps1.xml', 'word/numbering.xml',
    'word/header1.xml', 'word/footer1.xml', 'word/media/image1.png', 'docProps/thumbnail.jpeg',
))


def require(condition, reason):
    if not condition:
        raise ValueError(f'DOCX qualification: {reason}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path):
    path = Path(path)
    try:
        require(path.suffix.lower() == '.docx' and stat.S_ISREG(path.lstat().st_mode),
                'expected a regular synthetic DOCX')
        with path.open('rb') as stream:
            data = stream.read(MAX_BYTES + 1)
        require(len(data) <= MAX_BYTES, 'fixture exceeds package limit')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            require(sum(e.file_size for e in entries) <= 8 * MAX_BYTES,
                    'fixture exceeds expanded package limit')
            names = [e.filename for e in entries]
            require(len(names) == len(set(n.casefold() for n in names)), 'duplicate member')
            require(set(names) == PARTS, 'unsupported or missing package part')
            parts = {}
            for entry in entries:
                name = entry.filename
                require(not entry.is_dir() and not entry.flag_bits & 1 and
                        entry.file_size <= MAX_BYTES, 'invalid fixture member')
                raw = archive.read(entry)
                if name.endswith(('.xml', '.rels')):
                    xml = raw.decode('utf-8-sig', errors='strict')
                    require('\0' not in xml and '<!DOCTYPE' not in xml.upper() and
                            '<!ENTITY' not in xml.upper(), 'unsupported XML')
                    root = ET.fromstring(xml)
                    if name.endswith('.rels'):
                        # Relationships belong to the directory of their owning part.
                        base = posixpath.dirname(posixpath.dirname(name))
                        require(root.tag == REL + 'Relationships' and all(
                            node.tag == REL + 'Relationship' and
                            node.get('TargetMode', 'Internal') == 'Internal' and
                            bool(node.get('Target')) and ':' not in node.get('Target', '') and
                            '\\' not in node.get('Target', '') and
                            posixpath.normpath(posixpath.join(base, node.get('Target', ''))) in PARTS
                            for node in root), 'external or unsupported relationship')
                    unsupported = {W + x for x in ('documentProtection', 'writeProtection',
                        'sdt', 'object', 'altChunk', 'control', 'attachedTemplate', 'instrText')}
                    require(not any(node.tag in unsupported for node in root.iter()),
                            'unsupported protected or control construct')
                    require(all(node.get(W + 'instr') == 'PAGE' for node in root.iter(W + 'fldSimple')),
                            'unsupported field instruction')
                    if name == '[Content_Types].xml':
                        require(not any(x in node.get('ContentType', '').casefold()
                            for node in root for x in ('macroenabled', 'vba', 'activex',
                                                       'signature', 'oleobject')),
                            'unsupported active content type')
                parts[name] = raw
        return data, parts
    except (OSError, UnicodeError, ET.ParseError, zipfile.BadZipFile, RuntimeError,
            NotImplementedError) as error:
        raise ValueError(f'DOCX qualification: invalid package: {error}') from error


def save_new(document, path):
    path = Path(path)
    require(path.name in ('original.docx', 'edited.docx'), 'unsupported fixture output name')
    with path.open('xb') as stream:
        document.save(stream)


def generate(path):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt
    from PIL import Image, ImageDraw

    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    for attr in ('top_margin', 'bottom_margin', 'left_margin', 'right_margin'):
        setattr(section, attr, Inches(1))
    for name in ('Normal', 'Heading 1'):
        style = doc.styles[name]
        style.font.name = 'Liberation Sans'
        style.font.size = Pt(11 if name == 'Normal' else 17)
    doc.styles['Normal'].paragraph_format.space_after = Pt(4)
    section.header.paragraphs[0].add_run('Synthetic fixture only')
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run('Page ')
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'PAGE')
    footer._p.append(field)
    doc.add_heading('Synthetic investigation memo', level=1)
    doc.add_paragraph('INTERIM - NOT A FINAL CASE DISPOSITION')
    status = doc.add_paragraph()
    status.add_run('TEST-STATUS-OLD').bold = True
    image = Image.new('RGB', (160, 64), 'white')
    pen = ImageDraw.Draw(image)
    pen.rectangle((3, 3, 156, 60), outline='#26364a', width=3)
    pen.rectangle((12, 12, 46, 51), fill='#26364a')
    pen.line((58, 24, 145, 24), fill='#26364a', width=3)
    pen.line((58, 40, 130, 40), fill='#26364a', width=3)
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    buffer.seek(0)
    doc.add_picture(buffer, width=Inches(1.25))
    table = doc.add_table(rows=1, cols=2)
    table.style = 'Table Grid'
    table.rows[0].cells[0].text = 'Record'
    table.rows[0].cells[1].text = 'Value'
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement('w:tblHeader'))
    for index in range(1, 45):
        cells = table.add_row().cells
        cells[0].text = f'TEST-ROW-{index:03d}'
        cells[1].text = f'VALUE-{index:03d}'
    save_new(doc, path)


def markers(doc, value):
    return [node for node in doc.element.iter(W + 't') if node.text == value]


def check_content(data, tag):
    from docx import Document
    from docx.shared import Inches

    doc = Document(io.BytesIO(data))
    require(len(markers(doc, tag)) == 1, 'ambiguous or missing marker')
    require([p.text for p in doc.paragraphs if p.text] == [TITLE, FIXED, tag],
            'paragraph content mismatch')
    require(doc.paragraphs[0].style.name == 'Heading 1', 'heading style mismatch')
    require(len(doc.sections) == 1, 'section count mismatch')
    section = doc.sections[0]
    require(section.page_width == Inches(8.5) and section.page_height == Inches(11)
            and all(getattr(section, name) == Inches(1) for name in
                    ('top_margin', 'bottom_margin', 'left_margin', 'right_margin')),
            'page geometry mismatch')
    require(section.header.paragraphs[0].text == HEADER, 'header mismatch')
    footer = section.footer.paragraphs[0]
    fields = list(footer._p.iter(W + 'fldSimple'))
    require(footer.text == 'Page ' and len(fields) == 1 and
            fields[0].get(W + 'instr') == 'PAGE', 'footer field mismatch')
    require(len(doc.inline_shapes) == 1, 'image missing or extra')
    require(len(doc.tables) == 1, 'native table missing or extra')
    table = doc.tables[0]
    expected = [('Record', 'Value')] + [(f'TEST-ROW-{i:03d}', f'VALUE-{i:03d}')
                                         for i in range(1, ROW_COUNT + 1)]
    require([tuple(c.text for c in r.cells) for r in table.rows] == expected,
            'table content mismatch')
    require(table.style.name == 'Table Grid' and
            len(list(table.rows[0]._tr.iter(W + 'tblHeader'))) == 1,
            'table style or repeated header missing')
    return doc


def verify_content(path, tag):
    data, _ = snapshot(path)
    check_content(data, tag)
    return digest(data)


def edit(original, target):
    # Only for the generated fixture. Reopen exact original bytes, not a draft.
    data, _ = snapshot(original)
    doc = check_content(data, OLD)
    markers(doc, OLD)[0].text = NEW
    save_new(doc, target)


def verify_edit(original, target, original_sha256):
    require(not Path(original).samefile(target), 'original and edited file alias')
    old_data, a = snapshot(original)
    new_data, b = snapshot(target)
    require(digest(old_data) == original_sha256, 'original bytes changed')
    check_content(old_data, OLD)
    check_content(new_data, NEW)
    require(set(a) == set(b), 'package part inventory changed')
    part = 'word/document.xml'
    require(a[part].count(OLD.encode()) == 1, 'ambiguous serialized marker')
    expected = dict(a)
    expected[part] = a[part].replace(OLD.encode(), NEW.encode(), 1)
    changed = sorted(name for name in a if a[name] != b[name])
    require(b == expected, 'unapproved package part change')
    require(digest(snapshot(original)[0]) == original_sha256, 'original changed during readback')
    return {'original_sha256': original_sha256, 'edited_sha256': digest(new_data),
            'changed_parts': changed}


def render(path, output_dir):
    """Render only generated synthetic fixture documents; no arbitrary inputs."""
    data, _ = snapshot(path)
    exe = shutil.which('libreoffice') or shutil.which('soffice')
    if exe is None:
        raise RuntimeError('DOCX render qualification unavailable: LibreOffice missing')
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir()
    profile = (output_dir / 'profile').as_uri()
    path = Path(path).resolve()
    result = subprocess.run([exe, '-env:UserInstallation=' + profile, '--headless',
                             '--convert-to', 'pdf:writer_pdf_Export', '--outdir',
                             str(output_dir), str(path)], capture_output=True, text=True,
                            timeout=45, check=False)
    pdf = output_dir / (path.stem + '.pdf')
    require(result.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0,
            'render failed: ' + (result.stderr + result.stdout)[-500:])
    require(digest(snapshot(path)[0]) == digest(data), 'render changed source bytes')
    return pdf


def visible_content(pdf, tag):
    require(2 <= len(pdf) <= 5, 'visual fixture did not produce bounded multi-page output')
    pages = [page.get_text() for page in pdf]
    full = '\n'.join(pages)
    for i, text in enumerate(pages, 1):
        require(HEADER in text and f'Page {i}' in text, 'visual header or page field missing')
    for text in [TITLE, FIXED, tag] + [f'TEST-ROW-{i:03d}' for i in range(1, ROW_COUNT+1)] + [
            f'VALUE-{i:03d}' for i in range(1, ROW_COUNT+1)]:
        require(full.count(text) == 1, f'visual missing/duplicate text: {text}')
    require(any(page.get_images() for page in pdf), 'visual image missing')
    locations = [(i, box) for i, page in enumerate(pdf) for box in page.search_for(tag)]
    require(len(locations) == 1, 'visual marker ambiguous')
    return locations[0]


def pixel_count(image):
    from PIL import ImageChops
    r, g, b = image.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return sum(mask.histogram()[1:])


def compare_renders(before, after):
    """Same-engine exact pixel equality outside a pre-edit marker-line region."""
    import pymupdf
    from PIL import Image, ImageChops, ImageDraw

    scale = 2
    changed = outside = 0
    with pymupdf.open(before) as a, pymupdf.open(after) as b:
        page, old_box = visible_content(a, OLD)
        new_page, new_box = visible_content(b, NEW)
        require(len(a) == len(b) and page == new_page, 'visual pagination changed')
        # Bounded by original line placement only, never by observed changed pixels.
        region = pymupdf.Rect(old_box.x0 - 4, old_box.y0 - 4,
                              old_box.x0 + 145, old_box.y1 + 4)
        require(region.contains(new_box), 'visual marker escaped allowed edit region')
        for i in range(len(a)):
            require(a[i].rect == b[i].rect, 'visual page geometry changed')
            pix = [p.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False,
                                colorspace=pymupdf.csRGB) for p in (a[i], b[i])]
            images = [Image.frombytes('RGB', (p.width, p.height), p.samples) for p in pix]
            delta = ImageChops.difference(*images)
            changed += pixel_count(delta)
            if i == page:
                rect = tuple(round(v * scale) for v in region)
                ImageDraw.Draw(delta).rectangle(rect, fill=(0, 0, 0))
            outside += pixel_count(delta)
        require(changed > 0 and outside == 0,
                f'visual regression: changed={changed}, outside allowed region={outside}')
        return {'pages': len(a), 'changed_pixels': changed, 'outside_region_pixels': outside,
                'allowed_region_pt': list(region), 'dpi': scale * 72}
