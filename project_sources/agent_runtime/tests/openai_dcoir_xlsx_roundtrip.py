"""Optional synthetic XLSX qualification: native files plus a calculation engine.

Test-only fixture, not an arbitrary upload validator or hosted capability.
Requires openpyxl and formulas locally; neither is a mandatory CI dependency.
All inputs and outputs must remain in the private synthetic test directory.
"""
import hashlib
import io
import math
import numbers
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
P = '{http://schemas.openxmlformats.org/package/2006/relationships}'
D = '{http://purl.org/dc/terms/}'
PARTS = frozenset((
    '[Content_Types].xml', '_rels/.rels', 'docProps/app.xml', 'docProps/core.xml',
    'xl/theme/theme1.xml', 'xl/styles.xml', 'xl/workbook.xml', 'xl/_rels/workbook.xml.rels',
    'xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml', 'xl/worksheets/sheet3.xml',
    'xl/worksheets/_rels/sheet1.xml.rels', 'xl/drawings/drawing1.xml',
    'xl/drawings/_rels/drawing1.xml.rels', 'xl/charts/chart1.xml',
))
LIMIT = 1024 * 1024
LITERAL = '=TEST-LITERAL'
EXPECTED_FORMULAS = {'Evidence!B4': '=B2*B3', 'Evidence!B5': '=SUM(B2:B3)',
                     'Summary!B2': '=Evidence!B4'}


def require(condition, reason):
    if not condition:
        raise ValueError(f'XLSX qualification: {reason}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path):
    """Reopen bounded saved fixture bytes; reject unexpected package features."""
    path = Path(path)
    try:
        require(path.suffix.lower() == '.xlsx' and stat.S_ISREG(path.lstat().st_mode),
                'expected a regular synthetic XLSX')
        with path.open('rb') as stream:
            data = stream.read(LIMIT + 1)
        require(len(data) <= LIMIT, 'package size limit')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = [e.filename for e in members]
            require(len(names) == len(set(n.casefold() for n in names)), 'duplicate member')
            require(set(names) == PARTS, 'unsupported or missing package part')
            require(sum(e.file_size for e in members) <= 4 * LIMIT, 'expanded package limit')
            parts = {}
            for entry in members:
                require(not entry.is_dir() and not entry.flag_bits & 1 and entry.file_size <= LIMIT,
                        f'invalid member {entry.filename}')
                raw = archive.read(entry)
                require(len(raw) == entry.file_size, 'incorrect part length')
                xml = raw.decode('utf-8-sig', errors='strict')
                require('\0' not in xml and '<!DOCTYPE' not in xml.upper() and
                        '<!ENTITY' not in xml.upper(), 'unsupported XML')
                root = ET.fromstring(xml)
                if entry.filename.endswith('.rels'):
                    require(root.tag == P + 'Relationships' and all(
                        e.tag == P + 'Relationship' and not e.get('TargetMode') and
                        ':' not in e.get('Target', '') and '\\' not in e.get('Target', '')
                        for e in root), 'external or unexpected relationship')
                parts[entry.filename] = raw
    except (OSError, UnicodeError, ET.ParseError, zipfile.BadZipFile, RuntimeError) as error:
        raise ValueError(f'XLSX qualification readback: {error}') from error
    return data, parts


def save_new(book, path):
    path = Path(path)
    require(path.suffix.lower() == '.xlsx' and path.name in ('original.xlsx', 'edited.xlsx'),
            'unsupported fixture output name')
    # Write only a fully generated in-memory package to an exclusive destination.
    buffer = io.BytesIO()
    book.save(buffer)
    payload = buffer.getvalue()
    require(len(payload) <= LIMIT, 'output too large')
    with path.open('xb') as stream:
        stream.write(payload)


def generate(path):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.workbook.defined_name import DefinedName

    book = Workbook()
    ws = book.active
    ws.title = 'Evidence'
    for row in [('Synthetic metric', 'Value'), ('Input count', 2), ('Weight', 5),
                ('Weighted count', '=B2*B3'), ('Total inputs', '=SUM(B2:B3)')]:
        ws.append(row)
    ws['A7'] = '=TEST-LITERAL'
    ws['A7'].data_type = 's'
    ws['A8'] = 'SYNTHETIC ONLY'
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='24364B')
    for r in range(2, 6):
        ws[f'B{r}'].number_format = '0'
    ws['B2'].font = Font(color='0000FF')
    ws.column_dimensions['A'].width = 28
    ws.column_dimensions['B'].width = 14
    ws.freeze_panes = 'B2'
    # Explicit selections prevent library-added defaults on a no-op reopen.
    for selection in ws.sheet_view.selection:
        selection.activeCell = 'A1'
        selection.sqref = 'A1'
    ws.sheet_view.showGridLines = False
    ws.print_area = 'A1:J16'
    ws.page_setup.orientation = 'landscape'
    dv = DataValidation(type='whole', operator='between', formula1='0', formula2='10')
    dv.showErrorMessage = True
    ws.add_data_validation(dv)
    dv.add(ws['B2'])
    ws.conditional_formatting.add('B2:B3', CellIsRule(operator='greaterThan', formula=['3'],
        fill=PatternFill('solid', fgColor='E6F3E9')))
    book.defined_names.add(DefinedName('FixtureInput', attr_text="'Evidence'!$B$2"))
    chart = BarChart()
    chart.title = 'Synthetic inputs'
    chart.width, chart.height = 12, 7
    chart.add_data(Reference(ws, min_col=2, min_row=2, max_row=3))
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=3))
    ws.add_chart(chart, 'D2')
    summary = book.create_sheet('Summary')
    summary.append(('Synthetic summary', 'Value'))
    summary.append(('Weighted count', '=Evidence!B4'))
    summary.column_dimensions['A'].width = 26
    summary.column_dimensions['B'].width = 14
    controls = book.create_sheet('Controls')
    controls['A1'] = 'SYNTHETIC CONTROL'
    controls.sheet_state = 'hidden'
    save_new(book, path)
    book.close()


def check_content(data, count):
    from openpyxl import load_workbook
    require(type(count) is int and count in (2, 4), 'unexpected fixture input')
    book = load_workbook(io.BytesIO(data), data_only=False, keep_links=False)
    try:
        require(book.sheetnames == ['Evidence', 'Summary', 'Controls'], 'sheet list')
        ws, summary, controls = [book[name] for name in book.sheetnames]
        require([s.sheet_state for s in book] == ['visible', 'visible', 'hidden'], 'sheet visibility')
        require(not book.security.lockStructure and all(not s.protection.sheet for s in book),
                'protected workbook or sheet')
        require(not book._external_links, 'external workbook links')
        expected = {
            'Evidence': {'A1': 'Synthetic metric', 'B1': 'Value', 'A2': 'Input count', 'B2': count,
                'A3': 'Weight', 'B3': 5, 'A4': 'Weighted count', 'B4': '=B2*B3',
                'A5': 'Total inputs', 'B5': '=SUM(B2:B3)', 'A7': LITERAL, 'A8': 'SYNTHETIC ONLY'},
            'Summary': {'A1': 'Synthetic summary', 'B1': 'Value', 'A2': 'Weighted count',
                        'B2': '=Evidence!B4'},
            'Controls': {'A1': 'SYNTHETIC CONTROL'},
        }
        found_formulas = {}
        for sheet in book:
            # Bound iteration to our small fixture, not an arbitrary file.
            require(sheet.max_row <= 16 and sheet.max_column <= 10, 'fixture dimensions')
            values = {}
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        values[cell.coordinate] = cell.value
                        require(cell.data_type != 'e' and not cell.hyperlink, 'unexpected cell type/link')
                        if cell.data_type == 'f':
                            found_formulas[f'{sheet.title}!{cell.coordinate}'] = cell.value
            require(values == expected[sheet.title], f'{sheet.title} cell content')
        require(found_formulas == EXPECTED_FORMULAS, 'formula content or type')
        require(ws['A7'].data_type == 's', 'untrusted text is not a literal')
        require(type(ws['B2'].value) is int and type(ws['B3'].value) is int, 'numeric cell type')
        require(all(ws[f'B{r}'].number_format == '0' for r in range(2, 6)), 'number formats')
        require(ws['A1'].font.bold and ws['A1'].fill.fgColor.rgb == '0024364B', 'header style')
        require(ws['B2'].font.color.rgb == '000000FF', 'input style')
        require(ws.freeze_panes == 'B2' and ws.sheet_view.showGridLines is False, 'sheet view')
        require(ws.column_dimensions['A'].width == 28 and ws.column_dimensions['B'].width == 14,
                'column widths')
        require(ws.print_area == "'Evidence'!$A$1:$J$16" and ws.page_setup.orientation == 'landscape',
                'print settings')
        validations = list(ws.data_validations.dataValidation)
        require(len(validations) == 1, 'data validation count')
        dv = validations[0]
        require((str(dv.sqref), dv.type, dv.operator, dv.formula1, dv.formula2, dv.showErrorMessage)
                == ('B2', 'whole', 'between', '0', '10', True), 'data validation rule')
        rules = [(str(region.sqref), rule.type, rule.operator, rule.formula)
                 for region in ws.conditional_formatting for rule in ws.conditional_formatting[region]]
        require(rules == [('B2:B3', 'cellIs', 'greaterThan', ['3'])], 'conditional formatting')
        require(set(book.defined_names) == {'FixtureInput'} and
                book.defined_names['FixtureInput'].attr_text == "'Evidence'!$B$2", 'named range')
        require(len(ws._charts) == 1 and not summary._charts and not controls._charts, 'chart count')
        chart = ws._charts[0]
        require(len(chart.series) == 1 and chart.series[0].val.numRef.f == "'Evidence'!$B$2:$B$3"
                and chart.series[0].cat.numRef.f == "'Evidence'!$A$2:$A$3", 'chart references')
        require(chart.anchor._from.col == 3 and chart.anchor._from.row == 1, 'chart anchor')
    finally:
        book.close()


def verify_content(path, count):
    data, _ = snapshot(path)
    check_content(data, count)
    return digest(data)


def normalized_core(raw):
    root = ET.fromstring(raw)
    field = root.find(D + 'modified')
    require(field is not None, 'missing core modification timestamp')
    field.text = 'ALLOWED-MODIFIED-TIMESTAMP'
    return ET.tostring(root)


def verify_structural_edit(original, edited, original_sha256):
    """Shared dependency-free preservation check for the exact synthetic fixture."""
    original, edited = Path(original), Path(edited)
    require(not original.samefile(edited), 'original and edited file alias')
    a, before = snapshot(original)
    b, after = snapshot(edited)
    require(digest(a) == original_sha256, 'original changed')
    changes = []
    for name in sorted(PARTS):
        old, new = before[name], after[name]
        if name == 'docProps/core.xml':
            require(normalized_core(old) == normalized_core(new), 'unapproved core metadata change')
        elif name == 'xl/worksheets/sheet1.xml':
            root = ET.fromstring(old)
            matches = root.findall(f'.//{S}c[@r="B2"]/{S}v')
            require(len(matches) == 1 and matches[0].text == '2', 'ambiguous authorized cell')
            matches[0].text = '4'
            require(ET.tostring(root) == ET.tostring(ET.fromstring(new)), 'unapproved worksheet change')
            changes.append(name)
        else:
            require(old == new, f'unapproved part change {name}')
    require(digest(snapshot(original)[0]) == original_sha256, 'original changed during verification')
    return {'changed_parts': changes, 'original_sha256': digest(a), 'edited_sha256': digest(b)}


def verify_edit(original, edited, original_sha256):
    result = verify_structural_edit(original, edited, original_sha256)
    a, _ = snapshot(original)
    b, _ = snapshot(edited)
    check_content(a, 2)
    check_content(b, 4)
    require(digest(a) == original_sha256 and digest(b) == result['edited_sha256'],
            'saved bytes changed between structural and native checks')
    return result


def edit(original, destination):
    from openpyxl import load_workbook
    source, destination = Path(original), Path(destination)
    require(source.parent.resolve() == destination.parent.resolve() and source != destination,
            'fixture edit must use a separate sibling file')
    require(destination.name == 'edited.xlsx' and not destination.exists() and not destination.is_symlink(),
            'output name unavailable')
    data, _ = snapshot(source)
    check_content(data, 2)
    book = load_workbook(io.BytesIO(data), data_only=False, keep_links=False)
    try:
        book['Evidence']['B2'] = 4
        save_new(book, destination)
    finally:
        book.close()
    return verify_edit(source, destination, digest(data))


def calculate(path, count):
    """Recalculate exact synthetic saved content in a separate calculation engine.

    This is not a claim about Excel/hosted GPT or cached results. The native
    source workbook is never rewritten by the calculation engine.
    """
    import formulas
    data, _ = snapshot(path)
    check_content(data, count)
    with tempfile.TemporaryDirectory() as temp:
        calc = Path(temp) / 'fixture.xlsx'
        calc.write_bytes(data)
        result = formulas.ExcelModel().loads(str(calc)).finish().calculate()
        values = {}
        for key in EXPECTED_FORMULAS:
            sheet, address = key.split('!')
            expected_key = f"'[fixture.xlsx]{sheet}'!{address}".upper()
            matches = [v for k, v in result.items() if str(k).upper() == expected_key]
            require(len(matches) == 1, f'calculation result missing: {key}')
            value = matches[0].value.item()
            require(isinstance(value, numbers.Real) and not isinstance(value, bool)
                    and math.isfinite(float(value)), f'formula error: {key}: {value!r}')
            values[key] = float(value)
    require(digest(snapshot(path)[0]) == digest(data), 'calculation changed source')
    return values
