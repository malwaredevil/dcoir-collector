"""Bounded reference for synthetic UTF-8 TXT/MD/CSV/TSV/JSON authoring.

The caller supplies a trusted, private, canonical output directory, never
a user-supplied directory. Only use after actual tool/permission preflight.
This is not a general file service, hostile-directory defense or Office tool.
"""
import csv
import hashlib
import io
import json
import os
import re
import stat
import unicodedata
from pathlib import Path

FORMATS = {'txt', 'md', 'csv', 'tsv', 'json'}
MAX_BYTES = 4 * 1024 * 1024
FAILURES = (OSError, ValueError, TypeError, csv.Error, RuntimeError)


def destination(root, name, fmt):
    root = Path(root)
    if (fmt not in FORMATS or not isinstance(name, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.' + fmt, name)):
        raise ValueError('Unsafe name or unsupported format')
    if re.fullmatch(r'CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]', name.split('.')[0], re.I):
        raise ValueError('Reserved device name')
    if (not root.is_absolute() or root.resolve(strict=True) != root
            or not root.is_dir() or reparse(root.lstat())):
        raise ValueError('Invalid private output directory')
    return root / name


def reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & 0x400)


def literal_cell(value):
    if type(value) is not str:
        raise ValueError('Table cells must be exact strings')
    for ch in unicodedata.normalize('NFKC', value):
        if unicodedata.category(ch)[0] in ('C', 'M'):
            raise ValueError('Unsafe leading control, format or combining character')
        if not ch.isspace():
            if ch in '=+-@':
                raise ValueError('Possible formula')
            break
    if any(unicodedata.category(ch) in ('Cc', 'Cs')
           and ch not in '\t\r\n' for ch in value):
        raise ValueError('Unsafe control character')


def check_rows(rows):
    if type(rows) is not list or not rows or type(rows[0]) is not list:
        raise ValueError('Missing header')
    head = rows[0]
    if not head or any(type(v) is not str or not v.strip() for v in head):
        raise ValueError('Invalid header')
    if len({v.strip().casefold() for v in head}) != len(head):
        raise ValueError('Duplicate header')
    for row in rows:
        if type(row) is not list or len(row) != len(head):
            raise ValueError('Ragged table')
        for value in row:
            literal_cell(value)


def json_value(value):
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValueError('Non-string JSON key')
        for item in value.values():
            json_value(item)
    elif type(value) is list:
        for item in value:
            json_value(item)
    elif type(value) not in (str, bool, int, float, type(None)):
        raise ValueError('Not a JSON value')


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def bad_constant(value):
    raise ValueError('Non-finite JSON value')


def encode(fmt, content):
    if fmt in ('txt', 'md'):
        if type(content) is not str:
            raise ValueError('Expected exact text')
        text = content
    elif fmt in ('csv', 'tsv'):
        check_rows(content)
        stream = io.StringIO(newline='')
        csv.writer(stream, delimiter=',' if fmt == 'csv' else '\t',
                   quoting=csv.QUOTE_ALL, lineterminator='\r\n').writerows(content)
        text = stream.getvalue()
    elif fmt == 'json':
        json_value(content)
        text = json.dumps(content, ensure_ascii=False, allow_nan=False,
                          separators=(',', ':')) + '\n'
    else:
        raise ValueError('Unsupported reference format')
    data = text.encode('utf-8')
    if len(data) > MAX_BYTES:
        raise ValueError('Outside bounded reference size')
    return data


def decode(fmt, raw):
    text = raw.decode('utf-8')
    if fmt in ('txt', 'md'):
        return text
    if fmt in ('csv', 'tsv'):
        rows = list(csv.reader(io.StringIO(text, newline=''), strict=True,
                               delimiter=',' if fmt == 'csv' else '\t'))
        check_rows(rows)
        return rows
    value = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=bad_constant)
    encode('json', value)  # Reject overflow, invalid Unicode and non-finite numbers.
    return value


def file_identity(info):
    if (not stat.S_ISREG(info.st_mode) or reparse(info)
            or info.st_nlink != 1 or info.st_size > MAX_BYTES):
        raise ValueError('Unsafe, aliased or oversized output')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def status():
    return dict(created=False, parsed=False, content_verified=False,
                visual_checked=False, verified_path=None, sha256=None, reason='')


def verify_saved(root, name, fmt, expected, *, delivery_available,
                 visual_required=False):
    """Read only the exact authorized local output, not arbitrary uploaded inputs."""
    result = status()
    try:
        path = destination(root, name, fmt)
        if [p.name for p in path.parent.iterdir()
                if p.name.casefold() == name.casefold()] != [name]:
            raise ValueError('Missing or ambiguous filename')
        before = file_identity(path.lstat())
        with path.open('rb') as handle:
            opened = file_identity(os.fstat(handle.fileno()))
            # Windows path and handle APIs can disagree on ctime semantics.
            # Compare stable identity across APIs; compare all fields within each API.
            if opened[:4] != before[:4]:
                raise ValueError('Output identity changed')
            raw = handle.read(MAX_BYTES + 1)
            if (len(raw) > MAX_BYTES or len(raw) != opened[2]
                    or file_identity(os.fstat(handle.fileno())) != opened):
                raise ValueError('Output changed during read')
        if file_identity(path.lstat()) != before:
            raise ValueError('Output replaced')
        result['sha256'] = hashlib.sha256(raw).hexdigest()
        actual = decode(fmt, raw)
        result['parsed'] = True
        # Compare typed content AND the exact canonical serialization;
        # do not silently repair malformed or reformatted saved bytes.
        expected_raw = encode(fmt, expected)
        if raw != expected_raw or encode(fmt, actual) != expected_raw:
            result['reason'] = 'Saved content or serialization mismatch'
        else:
            result['content_verified'] = True
            if visual_required is not False:
                result['reason'] = 'Required visual check unavailable'
            elif delivery_available is not True:
                result['reason'] = 'Delivery unavailable'
            else:
                result['verified_path'] = str(path)
    except FAILURES:
        result['reason'] = 'Required saved-file check failed'
    return result


def create_checked(root, name, fmt, expected, *, available, permitted,
                   delivery_available, visual_required=False):
    """Create exclusively and reopen. A verified path is NOT a download link."""
    result = status()
    if available is not True or permitted is not True:
        result['reason'] = 'Authoring tool or permission unavailable'
        return result
    if visual_required is not False:
        result['reason'] = 'Required visual check unavailable'
        return result
    try:
        path = destination(root, name, fmt)
        raw = encode(fmt, expected)
        if any(p.name.casefold() == name.casefold() for p in path.parent.iterdir()):
            raise ValueError('Output already exists')
        with path.open('xb') as handle:
            if handle.write(raw) != len(raw):
                raise OSError('Incomplete write')
        result = verify_saved(root, name, fmt, expected,
                              delivery_available=delivery_available)
        result['created'] = True
    except FAILURES:
        result['reason'] = 'Creation not confirmed; no validated file link'
    return result
