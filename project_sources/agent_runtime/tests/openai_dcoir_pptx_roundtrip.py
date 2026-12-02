"""Optional native PPTX regression, for locally generated synthetic fixtures only.

No production authoring engine, arbitrary-upload safety guarantee, hosted GPT
capability, or mandatory CI dependency. Missing optional tools fail explicit
qualification; they must never be treated as passed rendering or delivery.
"""
import hashlib
import io
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


OLD = 'TEST-STATUS-OLD'
NEW = 'TEST-STATUS-NEW'
TITLES = ('Synthetic investigation briefing', 'Evidence counts', 'Synthetic evidence image')
NOTES = ('Synthetic notes: interim only.', 'Synthetic notes: chart and table.',
         'Synthetic notes: preserve image and layout.')
FIXED = 'INTERIM - NOT A FINAL CASE DISPOSITION'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
P = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
MAX_BYTES = 4 * 1024 * 1024


def require(condition, detail):
    if not condition:
        raise ValueError(f'PPTX qualification: {detail}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_parts(data):
    """Bound the synthetic package and refuse known unsupported constructs."""
    require(len(data) <= MAX_BYTES, 'package exceeds fixture bound')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = [e.filename for e in entries]
            require(len(entries) <= 150 and sum(e.file_size for e in entries) <= 8 * MAX_BYTES,
                    'expanded package exceeds fixture bound')
            require(len(names) == len(set(n.casefold() for n in names)), 'duplicate member')
            parts = {}
            for e in entries:
                name = e.filename
                lower = name.casefold()
                require(not e.is_dir() and not e.flag_bits & 1 and '\\' not in name
                        and ':' not in name and all(x not in ('', '.', '..') for x in name.split('/')),
                        'invalid package member')
                require(not any(x in lower for x in ('vbaproject', 'activex', 'oleobject',
                            'externallinks', '_xmlsignatures', '/controls/')), 'unsupported active part')
                raw = archive.read(e)
                if lower.endswith(('.xml', '.rels')):
                    xml = raw.decode('utf-8-sig', errors='strict')
                    require('\x00' not in xml and '<!DOCTYPE' not in xml.upper()
                            and '<!ENTITY' not in xml.upper(), 'unsupported XML')
                    root = ET.fromstring(xml)
                    if lower.endswith('.rels'):
                        require(root.tag == REL + 'Relationships' and all(
                            node.tag == REL + 'Relationship' and
                            node.get('TargetMode', 'Internal') == 'Internal' and
                            bool(node.get('Target', '').strip()) and ':' not in node.get('Target', '') and
                            '\\' not in node.get('Target', '') and
                            not node.get('Target', '').startswith('//')
                            for node in root), 'external or unsupported relationship')
                    require(not any(node.tag in (P + 'oleObj', P + 'control', P + 'modifyVerifier')
                                    for node in root.iter()), 'unsupported protected or embedded object')
                parts[name] = raw
            return parts
    except (OSError, UnicodeError, ET.ParseError, zipfile.BadZipFile, RuntimeError,
            NotImplementedError) as error:
        raise ValueError(f'PPTX qualification: invalid package: {error}') from error


def snapshot(path):
    path = Path(path)
    try:
        require(path.suffix.lower() == '.pptx' and stat.S_ISREG(path.lstat().st_mode),
                'expected regular synthetic PPTX')
        with path.open('rb') as stream:
            data = stream.read(MAX_BYTES + 1)
    except OSError as error:
        raise ValueError(f'PPTX qualification: file readback: {error}') from error
    parts = read_parts(data)
    require('ppt/presentation.xml' in parts, 'missing presentation')
    embeds = [n for n in parts if n.startswith('ppt/embeddings/')]
    require(len(embeds) == 1 and embeds[0].endswith('.xlsx'), 'unsupported embedded object inventory')
    embedded = read_parts(parts[embeds[0]])
    require('xl/workbook.xml' in embedded, 'missing chart workbook')
    return data, parts


def save_new(presentation, path):
    path = Path(path)
    require(path.name in ('original.pptx', 'edited.pptx'), 'unsupported fixture output name')
    with path.open('xb') as stream:
        presentation.save(stream)


def generate(path):
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(40 / 3), Inches(7.5)

    def set_text(shape, name, text, size, bold=False):
        shape.name = name
        frame = shape.text_frame
        frame.clear()
        frame.margin_left = frame.margin_right = Pt(0)
        frame.margin_top = frame.margin_bottom = Pt(0)
        run = frame.paragraphs[0].add_run()
        run.text = text
        run.font.name, run.font.size, run.font.bold = 'Liberation Sans', Pt(size), bold
        run.font.color.rgb = RGBColor.from_string('26364A')
        return shape

    def box(slide, name, text, x, y, w, h, size=20, bold=False):
        shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        return set_text(shape, name, text, size, bold)

    for index in range(3):
        slide = prs.slides.add_slide(prs.slide_layouts[5 if index == 0 else 6])
        if index == 0:
            title = slide.shapes.title
            title.left, title.top, title.width, title.height = (Inches(.65), Inches(.45),
                                                               Inches(12), Inches(.75))
            set_text(title, 'Slide title', TITLES[index], 30, True)
        else:
            box(slide, 'Slide title', TITLES[index], .65, .45, 12, .75, 30, True)
        slide.notes_slide.notes_text_frame.text = NOTES[index]
        if index == 0:
            box(slide, 'Disposition', FIXED, .65, 1.45, 12, .5, 20)
            box(slide, 'Status marker', OLD, .65, 2.15, 5, .55, 24, True)
            box(slide, 'Fixed context', 'Synthetic training data only.', .65, 3.2, 10, .5, 20)
        elif index == 1:
            table_shape = slide.shapes.add_table(3, 2, Inches(.65), Inches(1.7), Inches(4.5), Inches(2))
            table_shape.name = 'Evidence table'
            for r, row in enumerate((('Category', 'Count'), ('Alpha', '7'), ('Beta', '3'))):
                for c, value in enumerate(row):
                    cell = table_shape.table.cell(r, c)
                    cell.text = value
                    for run in cell.text_frame.paragraphs[0].runs:
                        run.font.name, run.font.size = 'Liberation Sans', Pt(18)
            data = CategoryChartData()
            data.categories = ['Alpha', 'Beta']
            data.add_series('Count', (7, 3))
            chart_shape = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5.8),
                                                 Inches(1.7), Inches(6.7), Inches(4.7), data)
            chart_shape.name = 'Evidence chart'
            chart = chart_shape.chart
            chart.has_title = True
            chart.chart_title.text_frame.text = 'Synthetic counts'
            chart.has_legend = False
            chart.value_axis.minimum_scale = 0
            chart.value_axis.maximum_scale = 10
        else:
            image = Image.new('RGB', (480, 240), 'white')
            pen = ImageDraw.Draw(image)
            pen.rectangle((8, 8, 471, 231), outline='#26364A', width=8)
            pen.rectangle((30, 30, 150, 210), fill='#26364A')
            pen.line((180, 90, 430, 90), fill='#26364A', width=8)
            pen.line((180, 150, 390, 150), fill='#26364A', width=8)
            stream = io.BytesIO()
            image.save(stream, format='PNG')
            stream.seek(0)
            slide.shapes.add_picture(stream, Inches(.65), Inches(1.75), width=Inches(6)).name = 'Evidence image'
            box(slide, 'Image caption', 'Synthetic image; no operational evidence.', .65, 5.1, 12, .6, 20)
    save_new(prs, path)


def markers(prs, tag):
    return [node for slide in prs.slides for node in slide.element.iter(A + 't') if node.text == tag]


def check_content(data, parts, tag):
    from openpyxl import load_workbook
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.util import Inches

    prs = Presentation(io.BytesIO(data))
    require(len(prs.slides) == 3 and prs.slide_width == Inches(40 / 3)
            and prs.slide_height == Inches(7.5), 'slide count or geometry mismatch')
    require(len(markers(prs, tag)) == 1, 'ambiguous or missing marker')
    require(len(prs.slide_masters) == 1 and len(prs.slide_layouts) == 11
            and 'ppt/theme/theme1.xml' in parts, 'theme, master or layout missing')
    expected_names = [('Slide title', 'Disposition', 'Status marker', 'Fixed context'),
                      ('Slide title', 'Evidence table', 'Evidence chart'),
                      ('Slide title', 'Evidence image', 'Image caption')]
    for i, slide in enumerate(prs.slides):
        require(tuple(s.name for s in slide.shapes) == expected_names[i], 'editable object inventory mismatch')
        require(slide.slide_layout.name == ('Title Only' if i == 0 else 'Blank'), 'layout mismatch')
        require(slide.shapes[0].has_text_frame and slide.shapes[0].text == TITLES[i], 'title mismatch')
        require(slide.has_notes_slide and slide.notes_slide.notes_text_frame.text == NOTES[i], 'notes mismatch')
        for shape in slide.shapes:
            require(shape.left >= 0 and shape.top >= 0 and shape.left + shape.width <= prs.slide_width
                    and shape.top + shape.height <= prs.slide_height, 'shape outside slide bounds')
    require(tuple(s.text for s in list(prs.slides[0].shapes)[1:]) ==
            (FIXED, tag, 'Synthetic training data only.'), 'slide text mismatch')
    table = prs.slides[1].shapes[1]
    require(table.has_table and table.table.rows and len(table.table.rows) == 3
            and len(table.table.columns) == 2, 'native table missing')
    require(tuple(tuple(table.table.cell(r, c).text for c in range(2)) for r in range(3)) ==
            (('Category', 'Count'), ('Alpha', '7'), ('Beta', '3')), 'table content mismatch')
    shape = prs.slides[1].shapes[2]
    require(shape.has_chart, 'native chart missing')
    chart = shape.chart
    require(len(chart.series) == 1 and chart.series[0].name == 'Count'
            and tuple(chart.series[0].values) == (7., 3.) and
            tuple(c.label for c in chart.plots[0].categories) == ('Alpha', 'Beta'), 'chart cache mismatch')
    embedded = next(parts[n] for n in parts if n.startswith('ppt/embeddings/'))
    wb = load_workbook(io.BytesIO(embedded), read_only=True, data_only=False, keep_links=False)
    try:
        require(len(wb.sheetnames) == 1 and tuple(wb.active.values) ==
                ((None, 'Count'), ('Alpha', 7), ('Beta', 3)), 'chart workbook values mismatch')
    finally:
        wb.close()
    picture = prs.slides[2].shapes[1]
    require(picture.shape_type == MSO_SHAPE_TYPE.PICTURE and picture.image.ext == 'png', 'native picture missing')
    require(prs.slides[2].shapes[2].text == 'Synthetic image; no operational evidence.', 'image caption mismatch')
    return prs


def verify_content(path, tag):
    data, parts = snapshot(path)
    check_content(data, parts, tag)
    return digest(data)


def edit(original, target):
    data, parts = snapshot(original)
    prs = check_content(data, parts, OLD)
    markers(prs, OLD)[0].text = NEW
    save_new(prs, target)


def verify_structural_edit(original, target, original_sha256):
    """Shared dependency-free preservation check for the exact synthetic fixture."""
    require(not Path(original).samefile(target), 'original and edited file alias')
    old_data, a = snapshot(original)
    new_data, b = snapshot(target)
    require(digest(old_data) == original_sha256, 'original bytes changed')
    require(set(a) == set(b), 'unapproved package part inventory change')
    part = 'ppt/slides/slide1.xml'
    require(a[part].count(OLD.encode()) == 1, 'ambiguous serialized marker')
    expected = dict(a)
    expected[part] = a[part].replace(OLD.encode(), NEW.encode(), 1)
    changed = sorted(name for name in a if a[name] != b[name])
    require(b == expected, 'unapproved package part change')
    require(digest(snapshot(original)[0]) == original_sha256, 'original changed during readback')
    return {'original_sha256': original_sha256, 'edited_sha256': digest(new_data), 'changed_parts': changed}


def verify_edit(original, target, original_sha256):
    # Native checks retain their specific failure diagnostics; the portable
    # preservation check subsequently binds those validated bytes.
    old_data, a = snapshot(original)
    new_data, b = snapshot(target)
    check_content(old_data, a, OLD)
    check_content(new_data, b, NEW)
    result = verify_structural_edit(original, target, original_sha256)
    require(digest(old_data) == result['original_sha256'] and
            digest(new_data) == result['edited_sha256'], 'saved bytes changed between checks')
    return result


from openai_dcoir_pptx_visual import compare_renders, render
