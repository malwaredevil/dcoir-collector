"""Read-only oracle for the bounded synthetic DOCX fixture, not a document service.

Only the declared fixture parts and local synthetic content are supported.
Structural checks do not establish renderer fidelity, live GPT capability,
safe handling of arbitrary user uploads, or a deliverable download.
"""
import hashlib
import io
import stat
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
P = '{http://schemas.openxmlformats.org/package/2006/relationships}'
C = '{http://schemas.openxmlformats.org/package/2006/content-types}'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
CTYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
MAX_PACKAGE = 1024 * 1024
MAX_PART = 256 * 1024


def require(condition, detail):
    if not condition:
        raise ValueError(f'DOCX fixture: {detail}')


def read_package(path, expected):
    """Read actual saved bytes once; constrain the archive before parsing."""
    path = Path(path)
    try:
        require(path.suffix.lower() == '.docx', 'wrong extension')
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode), 'not a regular fixture file')
        require(info.st_size <= MAX_PACKAGE, 'package exceeds fixture bound')
        with path.open('rb') as stream:
            data = stream.read(MAX_PACKAGE + 1)
        require(len(data) <= MAX_PACKAGE, 'package exceeds fixture bound')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = [entry.filename for entry in members]
            require(len(names) == len(set(name.casefold() for name in names)),
                    'duplicate or case-colliding member names')
            require(set(names) == set(expected['parts']), 'unexpected or missing package parts')
            require(sum(entry.file_size for entry in members) <= MAX_PACKAGE,
                    'expanded package exceeds fixture bound')
            roots = {}
            for entry in members:
                name = entry.filename
                require(not entry.is_dir() and not entry.flag_bits & 1
                        and entry.file_size <= MAX_PART, f'invalid member {name}')
                raw = archive.read(entry)
                require(len(raw) == entry.file_size, f'part length mismatch {name}')
                xml = raw.decode('utf-8-sig', errors='strict')
                require('\x00' not in xml and '<!DOCTYPE' not in xml.upper()
                        and '<!ENTITY' not in xml.upper(), f'unsupported XML in {name}')
                # Preserve in-root comments/PIs in comparisons, including edits
                # that do not alter extracted text. This is not a general XML sanitizer.
                parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
                roots[name] = ET.fromstring(xml, parser=parser)
    except (OSError, UnicodeError, ET.ParseError, zipfile.BadZipFile,
            RuntimeError, NotImplementedError) as error:
        raise ValueError(f'DOCX fixture readback: {type(error).__name__}: {error}') from error
    return hashlib.sha256(data).hexdigest(), roots


def attr(node, name):
    return node.get(W + name) if node is not None else None


def text(node):
    return ''.join(t.text or '' for t in node.iter(W + 't')) if node is not None else ''


def check_relationships(root, expected):
    require(root.tag == P + 'Relationships', 'bad relationships root')
    children = list(root)
    require(all(node.tag == P + 'Relationship' for node in children),
            'unexpected relationships element')
    actual = [dict(node.attrib) for node in children]
    wanted = [{'Id': ident, 'Type': REL + kind, 'Target': target}
              for ident, kind, target in expected]
    require(actual == wanted, 'unexpected relationship, target, or external reference')


def check_types(root):
    require(root.tag == C + 'Types', 'bad content types root')
    defaults = [
        {'Extension': 'rels', 'ContentType': 'application/vnd.openxmlformats-package.relationships+xml'},
        {'Extension': 'xml', 'ContentType': 'application/xml'},
    ]
    overrides = [{'PartName': '/word/' + name,
                  'ContentType': CTYPE + kind + '+xml'}
                 for name, kind in (('document.xml', 'document.main'),
                                    ('styles.xml', 'styles'),
                                    ('header1.xml', 'header'),
                                    ('footer1.xml', 'footer'))]
    require(len(root) == len(defaults) + len(overrides)
            and [dict(node.attrib) for node in root.findall(C + 'Default')] == defaults
            and [dict(node.attrib) for node in root.findall(C + 'Override')] == overrides,
            'unexpected content types')


def check_structure(roots, expected, tag):
    check_types(roots['[Content_Types].xml'])
    check_relationships(roots['_rels/.rels'], (('rId1', 'officeDocument', 'word/document.xml'),))
    check_relationships(roots['word/_rels/document.xml.rels'],
                        (('rId1', 'styles', 'styles.xml'), ('rId2', 'header', 'header1.xml'),
                         ('rId3', 'footer', 'footer1.xml')))
    doc = roots['word/document.xml']
    body = doc.find(W + 'body')
    require(doc.tag == W + 'document' and body is not None, 'missing document body')
    require([child.tag for child in body] == [W + 'p'] * 3 + [W + 'tbl', W + 'sectPr'],
            'unexpected body structure')
    unsupported = {W + name for name in ('sdt', 'object', 'altChunk', 'hyperlink',
                                         'documentProtection', 'pict', 'ins', 'del')}
    require(not any(node.tag in unsupported for root in roots.values() for node in root.iter()),
            'unsupported fixture construct')
    paragraphs = body.findall(W + 'p')
    require([text(p) for p in paragraphs] == [expected['heading'], expected['fixed_text'], tag],
            'paragraph content mismatch')
    tag_nodes = [node for node in doc.iter(W + 't') if node.text == tag]
    require(len(tag_nodes) == 1 and tag_nodes[0] in list(paragraphs[2].iter(W + 't')),
            'ambiguous or missing edit tag')
    require(attr(paragraphs[0].find(f'{W}pPr/{W}pStyle'), 'val') == expected['heading_style'],
            'heading style mismatch')
    styles = roots['word/styles.xml']
    heading_styles = [node for node in styles.findall(W + 'style')
                      if attr(node, 'styleId') == expected['heading_style']]
    require(styles.tag == W + 'styles' and len(heading_styles) == 1,
            'missing or ambiguous heading style')
    table = body.find(W + 'tbl')
    actual = tuple(tuple(text(cell) for cell in row.findall(W + 'tc'))
                   for row in table.findall(W + 'tr'))
    require(actual == expected['table'], 'table cells mismatch')
    section = body.find(W + 'sectPr')
    size = section.find(W + 'pgSz')
    margins = section.find(W + 'pgMar')
    require(tuple(attr(size, key) for key in ('w', 'h')) == expected['page_size'],
            'page size mismatch')
    require(tuple(attr(margins, key) for key in ('top', 'right', 'bottom', 'left'))
            == expected['margin'], 'page margins mismatch')
    for kind, rid in (('header', 'rId2'), ('footer', 'rId3')):
        refs = section.findall(W + kind + 'Reference')
        require(len(refs) == 1 and refs[0].get(R + 'id') == rid
                and attr(refs[0], 'type') == 'default', f'{kind} relationship mismatch')
    header = roots['word/header1.xml']
    footer = roots['word/footer1.xml']
    require(header.tag == W + 'hdr' and text(header) == expected['header'], 'header mismatch')
    fields = footer.findall(f'.//{W}fldSimple')
    require(footer.tag == W + 'ftr' and text(footer) == expected['footer'] + '1'
            and len(fields) == 1 and attr(fields[0], 'instr') == 'PAGE',
            'footer text or page-number field mismatch')
    return {'tag': tag, 'table': actual}, tag_nodes[0]


def signature(root, depth=0):
    # Compare expanded names, attributes, all in-root text/tails and child order.
    # ZIP metadata and XML declarations/prefix spelling are not layout evidence.
    require(depth <= 64, 'fixture XML nesting exceeds bound')
    return (root.tag, tuple(sorted(root.attrib.items())), root.text, root.tail,
            tuple(signature(child, depth + 1) for child in root))


def verify_document(path, expected):
    digest, roots = read_package(path, expected)
    result, _ = check_structure(roots, expected, expected['tag'])
    return dict(result, sha256=digest)


def verify_edit(original, edited, expected, original_sha256):
    original, edited = Path(original), Path(edited)
    try:
        require(not original.samefile(edited), 'original and edited file are aliases')
    except OSError as error:
        raise ValueError(f'DOCX fixture path readback: {error}') from error
    before, original_roots = read_package(original, expected)
    require(before == original_sha256, 'original bytes changed')
    _, tag_node = check_structure(original_roots, expected, expected['tag'])
    digest, edited_roots = read_package(edited, expected)
    result, _ = check_structure(edited_roots, expected, expected['replacement'])
    tag_node.text = expected['replacement']
    for name in expected['parts']:
        require(signature(original_roots[name]) == signature(edited_roots[name]),
                f'unapproved change in {name}')
    after, _ = read_package(original, expected)
    require(after == original_sha256, 'original bytes changed during readback')
    return dict(result, sha256=digest)
