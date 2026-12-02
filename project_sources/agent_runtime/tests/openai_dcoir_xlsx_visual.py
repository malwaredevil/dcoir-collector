"""Optional XLSX visual QA of a trusted synthetic renderer capture.

This test-only comparator consumes actual same-renderer PNGs and separate
calculated diagnostic copies. It does not invoke a renderer, authenticate a
capture, implement Office authoring, validate arbitrary uploads, or provide
any download link. The checked-in manifest pins the reviewed raster profile.
"""
import hashlib
import io
import json
import re
import stat
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


SHEETS = ('Evidence', 'Summary', 'Controls')
PHASES = ('original', 'edited')
PAYLOADS = tuple(f'{p}.xlsx' for p in PHASES) + tuple(
    f'{p}-calculated-copy.xlsx' for p in PHASES) + tuple(
    f'{p}-{s}.png' for p in PHASES for s in SHEETS)
CAPTURE_FILES = ('capture.json',) + PAYLOADS
LIMIT = 1024 * 1024
DIAGNOSTIC_PARTS = frozenset((
    '[Content_Types].xml', '_rels/.rels', 'xl/workbook.xml', 'xl/styles.xml',
    'xl/theme/theme1.xml', 'xl/sharedStrings.xml', 'xl/worksheets/sheet1.xml',
    'xl/worksheets/sheet2.xml', 'xl/worksheets/sheet3.xml',
    'xl/drawings/drawing1.xml', 'xl/drawings/charts/chart1.xml',
    'xl/drawings/_rels/drawing1.xml.rels', 'xl/_rels/workbook.xml.rels',
    'xl/worksheets/_rels/sheet1.xml.rels',
))
REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
DEFAULT_MANIFEST = (Path(__file__).resolve().parents[2] /
                    'validation/fixtures/agent_runtime/openai_dcoir_office/manifest.json')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError as error:
        raise ValueError(f'{path.name}: missing capture file') from error
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            not getattr(info, 'st_file_attributes', 0) & 0x400,
            f'{path.name}: expected a regular non-aliased capture file')
    require(0 < info.st_size <= LIMIT, f'{path.name}: capture size limit')
    with path.open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    require(len(raw) == info.st_size, f'{path.name}: incomplete capture read')
    return raw


def unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f'duplicate JSON key {key}')
        out[key] = value
    return out


def read_json(path):
    return json.loads(read_file(path), object_pairs_hook=unique_pairs)


def diagnostic_values(raw, count, formula_cells, expected):
    """Check saved caches and formulas, not diagnostic template fidelity."""
    from openpyxl import load_workbook
    from openai_dcoir_xlsx_roundtrip import EXPECTED_FORMULAS

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        require(len(entries) == len(DIAGNOSTIC_PARTS) and
                set(e.filename for e in entries) == DIAGNOSTIC_PARTS,
                'unsupported diagnostic copy package')
        require(sum(e.file_size for e in entries) <= 4 * LIMIT,
                'expanded diagnostic package limit')
        for entry in entries:
            require(not entry.is_dir() and not entry.flag_bits & 1 and
                    entry.file_size <= LIMIT, 'invalid diagnostic package part')
            xml = archive.read(entry).decode('utf-8-sig', errors='strict')
            require('\0' not in xml and '<!DOCTYPE' not in xml.upper() and
                    '<!ENTITY' not in xml.upper(), 'unsupported diagnostic XML')
            root = ET.fromstring(xml)
            if entry.filename.startswith('xl/worksheets/sheet') and entry.filename.endswith('.xml'):
                # Native parsers may collapse duplicate coordinates or formula nodes.
                # Check raw saved cells before trusting the projected formula inventory.
                ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
                rows, cells = set(), set()
                for row in root.findall(f'{ns}sheetData/{ns}row'):
                    number = row.get('r', '')
                    require(re.fullmatch(r'(?:[1-9]|1[0-6])', number) and number not in rows,
                            'invalid or duplicate diagnostic row')
                    rows.add(number)
                    for cell in row.findall(ns + 'c'):
                        address = cell.get('r', '')
                        require(re.fullmatch(r'[A-L]' + number, address), 'invalid diagnostic cell coordinate')
                        require(address not in cells, 'duplicate diagnostic cell')
                        cells.add(address)
                        require(len(cell.findall(ns + 'f')) <= 1 and len(cell.findall(ns + 'v')) <= 1,
                                'ambiguous diagnostic formula or cached value')
                require(len(cells) == len(list(root.iter(ns + 'c'))), 'unexpected diagnostic cell placement')
            if entry.filename.endswith('.rels'):
                require(root.tag == REL + 'Relationships' and all(
                    e.tag == REL + 'Relationship' and not e.get('TargetMode') and
                    ':' not in e.get('Target', '') and '\\' not in e.get('Target', '')
                    for e in root), 'external diagnostic relationship')
    for cache_only in (False, True):
        book = load_workbook(io.BytesIO(raw), data_only=cache_only, keep_links=False)
        try:
            require(book.sheetnames == list(SHEETS), 'diagnostic sheet list mismatch')
            for address, expected_input in (('B2', count), ('B3', 5)):
                value = book['Evidence'][address].value
                require(type(value) is int and value == expected_input,
                        f'diagnostic input mismatch {address}: expected {expected_input}, actual {value!r}')
            found_formulas = {}
            for sheet in book:
                require(sheet.max_row <= 16 and sheet.max_column <= 12,
                        'diagnostic sheet dimensions')
                for row in sheet.iter_rows():
                    for cell in row:
                        require(cell.data_type != 'e', 'diagnostic contains calculation error')
                        if cell.data_type == 'f':
                            found_formulas[f'{sheet.title}!{cell.coordinate}'] = cell.value
            if not cache_only:
                require(found_formulas == EXPECTED_FORMULAS,
                        f'diagnostic formula inventory mismatch: expected {EXPECTED_FORMULAS!r}, '
                        f'actual {found_formulas!r}')
            actual = [book[s][c].value for s, c in (key.split('!') for key in formula_cells)]
            wanted = expected if cache_only else [EXPECTED_FORMULAS[k] for k in formula_cells]
            require(actual == wanted and (not cache_only or all(
                type(v) in (int, float) for v in actual)),
                f'{"cached calculation" if cache_only else "diagnostic formula"} mismatch: '
                f'expected {wanted!r}, actual {actual!r}')
        finally:
            book.close()
    return actual


def count_pixels(image):
    from PIL import ImageChops

    red, green, blue = image.split()
    return sum(ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram()[1:])


def compare_sheet(before, after, spec, sheet):
    from PIL import Image, ImageChops, ImageDraw

    images = []
    for raw in (before, after):
        try:
            with Image.open(io.BytesIO(raw), formats=('PNG',)) as image:
                require(list(image.size) == spec['size'] and image.mode in ('RGB', 'RGBA') and
                        getattr(image, 'n_frames', 1) == 1,
                        f'{sheet}: render geometry or mode mismatch')
                image.load()
                if image.mode == 'RGBA':
                    require(image.getchannel('A').getextrema() == (255, 255),
                            f'{sheet}: non-opaque render')
                images.append(image.convert('RGB'))
        except Image.DecompressionBombError as error:
            raise ValueError(f'{sheet}: render size limit') from error
    delta = ImageChops.difference(*images)
    changed = count_pixels(delta)
    width, height = images[0].size
    for region in spec['allowed_regions']:
        x0, y0, x1, y1 = region
        require(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height,
                f'{sheet}: invalid reviewed region')
        ImageDraw.Draw(delta).rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
    outside = count_pixels(delta)
    require(outside == 0, f'{sheet}: {outside} changed pixels outside authorized regions')
    for phase, image in zip(PHASES, images):
        actual = digest(image.tobytes())
        expected = spec[f'{phase}_rgb_sha256']
        require(actual == expected, f'{sheet} {phase}: reviewed raster mismatch: '
                f'expected {expected}, actual {actual}')
    require(changed == spec['changed_pixels'], f'{sheet}: changed pixels expected '
            f'{spec["changed_pixels"]}, actual {changed}')
    return changed, outside


def qualify_capture(root, manifest=DEFAULT_MANIFEST):
    """Fail closed; even a passed local comparison cannot provide a link.

    Capture receipts bind supplied bytes only; they are not authentication or
    proof of a fresh renderer run. Renderer invocation/inspection is separate.
    """
    root = Path(root)
    result = dict(format='XLSX', fixture='openai_dcoir_office', status='failed',
                  source_preserved=False, native_verified=False,
                  diagnostic_cache_verified=False, visual_checked=False,
                  validated_download_link=None, diagnostic={})
    originals = {}
    stage = 'capture preflight'
    try:
        require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir(),
                'expected private canonical capture directory')
        from openai_dcoir_xlsx_roundtrip import verify_edit
        fixture = read_json(Path(manifest))['fixtures']['xlsx']
        profile = fixture['visual_baseline']
        result['renderer_profile'] = profile['profile']
        from importlib.metadata import version
        result['parser_versions'] = {name: version(name) for name in ('openpyxl', 'Pillow')}
        for phase in PHASES:
            name = f'{phase}.xlsx'
            originals[name] = digest(read_file(root / name))
        receipt = read_json(root / 'capture.json')
        require(receipt['profile'] == profile['profile'] and
                receipt['capture_kind'] == 'local synthetic same-renderer comparison',
                'unqualified renderer capture profile')
        require(set(receipt['files']) == set(PAYLOADS), 'capture file inventory mismatch')
        data = {name: read_file(root / name) for name in PAYLOADS}
        for name, raw in data.items():
            require(digest(raw) == receipt['files'][name], f'{name}: capture hash mismatch')
        stage = 'native template preservation'
        require(originals['original.xlsx'] == fixture['sha256'], 'registered original hash mismatch')
        verified = verify_edit(root / 'original.xlsx', root / 'edited.xlsx', fixture['sha256'])
        require(verified['original_sha256'] == digest(data['original.xlsx']) and
                verified['edited_sha256'] == digest(data['edited.xlsx']),
                'native verification differs from captured bytes')
        result['native_verified'] = True
        stage = 'diagnostic formula/cache readback'
        calculation = fixture['expected_calculation']
        result['cached_values'] = {phase: diagnostic_values(data[f'{phase}-calculated-copy.xlsx'],
            count, calculation['formula_cells'], calculation[phase])
            for phase, count in zip(PHASES, (2, 4))}
        result['diagnostic_cache_verified'] = True
        stage = 'visual comparison'
        changed, outside = {}, 0
        for sheet in SHEETS:
            changed[sheet], count = compare_sheet(data[f'original-{sheet}.png'],
                data[f'edited-{sheet}.png'], profile['sheets'][sheet], sheet)
            outside += count
        result['changed_pixels'], result['outside_region_pixels'] = changed, outside
        stage = 'capture readback'
        require(all(digest(read_file(root / name)) == digest(raw) for name, raw in data.items()),
                'capture bytes changed during validation')
        result.update(status='passed', visual_checked=True)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            ImportError, RuntimeError, OverflowError, ET.ParseError, zipfile.BadZipFile) as error:
        result['diagnostic'] = {'stage': stage, 'reason': f'{type(error).__name__}: {error}'}
    try:
        result['source_preserved'] = len(originals) == 2 and all(
            digest(read_file(root / name)) == sha for name, sha in originals.items())
    except (OSError, ValueError):
        result['source_preserved'] = False
    if not result['source_preserved']:
        result.update(status='failed', visual_checked=False)
        result['diagnostic'].setdefault('reason', 'original or edited source preservation unverified')
    return result


if __name__ == '__main__':
    if len(sys.argv) not in (2, 3):
        raise SystemExit('usage: python openai_dcoir_xlsx_visual.py CAPTURE_DIRECTORY [MANIFEST]')
    result = qualify_capture(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) == 3 else DEFAULT_MANIFEST)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['status'] == 'passed' else 1)
