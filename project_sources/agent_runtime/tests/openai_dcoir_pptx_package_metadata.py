"""Metadata checks for the exact synthetic PPTX and its chart workbook.

This is a restricted test-fixture boundary, not a general OPC sanitizer.
"""
import posixpath
import xml.etree.ElementTree as ET


REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
CT = '{http://schemas.openxmlformats.org/package/2006/content-types}'
OFFICE = 'application/vnd.openxmlformats-officedocument.'
PACKAGE = 'application/vnd.openxmlformats-package.'
ALLOWED_TYPES = {
    'application/xml', 'image/jpeg', 'image/png',
    PACKAGE + 'core-properties+xml', PACKAGE + 'relationships+xml',
} | {OFFICE + suffix for suffix in (
    'drawingml.chart+xml', 'extended-properties+xml', 'theme+xml',
    'presentationml.notesMaster+xml', 'presentationml.notesSlide+xml',
    'presentationml.presProps+xml', 'presentationml.presentation.main+xml',
    'presentationml.printerSettings', 'presentationml.slide+xml',
    'presentationml.slideLayout+xml', 'presentationml.slideMaster+xml',
    'presentationml.tableStyles+xml', 'presentationml.viewProps+xml',
    'spreadsheetml.sheet', 'spreadsheetml.sheet.main+xml',
    'spreadsheetml.styles+xml', 'spreadsheetml.worksheet+xml',
    'spreadsheetml.sharedStrings+xml',
)}


def require(condition, detail):
    if not condition:
        raise ValueError(f'PPTX qualification: {detail}')


def check_content_types(parts):
    require('[Content_Types].xml' in parts, 'missing content types')
    root = ET.fromstring(parts['[Content_Types].xml'])
    require(root.tag == CT + 'Types', 'invalid content type root')
    defaults, overrides = {}, {}
    for node in root:
        kind = node.get('ContentType')
        require(kind in ALLOWED_TYPES, 'unsupported content type')
        if node.tag == CT + 'Default':
            key = node.get('Extension', '').casefold()
            require(bool(key) and key not in defaults, 'invalid or duplicate default type')
            defaults[key] = kind
        else:
            require(node.tag == CT + 'Override', 'unsupported content type declaration')
            key = node.get('PartName', '')
            require(key.startswith('/') and key[1:] in parts
                    and key[1:] not in overrides, 'invalid or duplicate override type')
            overrides[key[1:]] = kind
    for name, kind in (
            ('ppt/presentation.xml', OFFICE + 'presentationml.presentation.main+xml'),
            ('xl/workbook.xml', OFFICE + 'spreadsheetml.sheet.main+xml')):
        if name in parts:
            require(overrides.get(name) == kind, 'missing or incorrect main part type')
    for name in parts:
        if name != '[Content_Types].xml':
            require(name in overrides or name.rpartition('.')[2].casefold() in defaults,
                    'missing declared part type')


def check_relationships(name, root, parts):
    require(root.tag == REL + 'Relationships', 'invalid relationship root')
    base = ''
    if name != '_rels/.rels':
        base, sep, leaf = name.rpartition('/_rels/')
        require(bool(sep) and '/' not in leaf and
                posixpath.join(base, leaf[:-5]) in parts, 'missing relationship source')
    ids = set()
    for node in root:
        target = node.get('Target', '')
        rid = node.get('Id', '')
        require(node.tag == REL + 'Relationship' and
                node.get('TargetMode', 'Internal') == 'Internal' and
                bool(target) and not any(c.isspace() or ord(c) < 32 for c in target) and
                not any(c in target for c in (':', '\\', '%', '#', '?')) and
                '//' not in target and not target.endswith('/'),
                'external or unsupported relationship')
        require(bool(rid) and rid not in ids, 'missing or duplicate relationship ID')
        ids.add(rid)
        resolved = posixpath.normpath(target[1:] if target.startswith('/')
                                       else posixpath.join(base, target))
        require(resolved in parts, 'dangling internal relationship')


def check_package_metadata(parts):
    check_content_types(parts)
    for name, raw in parts.items():
        if name.casefold().endswith('.rels'):
            check_relationships(name, ET.fromstring(raw), parts)
