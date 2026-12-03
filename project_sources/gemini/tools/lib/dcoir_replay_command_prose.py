"""Bounded command-shaped prose detection for opt-in replay contracts."""
from __future__ import annotations

import html
import re


# Bounded visible-prose guard for the opt-in fixture lanes. This is deliberately
# conservative about command-shaped text outside the one permitted fence, not
# a general natural-language classifier or command parser. Ordinary references
# to fields, sources and action names remain allowed.
_ACTION_CUE = r'(?:run|execute|invoke|issue|submit|enter|paste|type|try|call|launch)'
_INLINE_COMMAND_CUE = re.compile(
    r'(?:\b' + _ACTION_CUE + r'\s*[:,]?\s+(?:(?:the|following|native|command)\s+)*'
    r'|\b(?:command|action)\s*(?:is\s+|[:=]\s*))\x60+\s*\S', re.I,
)
_PS_CMDLET = (
    r'(?:Get|Set|Write|Read|New|Remove|Start|Stop|Test|Invoke|'
    r'Add|Clear|Copy|Move|Select|ConvertTo|ConvertFrom|Export|Import)-[A-Za-z][\w-]*'
)
_SQL_TERM = r'[\w.]+(?:\([^()\r\n]*\))?'
_OUTSIDE_COMMAND_SHAPES = re.compile(
    r'\bFROM\s+(?:"[^"\r\n]+"|\'[^\'\r\n]+\'|[^\s|]+)\s*\|'
    r'|\b(?:execute|get-file|put-file)\s+--[\w-]+'
    r'|\b(?:powershell|pwsh|cmd)\.exe\b|\b(?:powershell|pwsh)\s+-[\w-]+'
    r'|\bSELECT\s+(?:\*|' + _SQL_TERM + r'(?:\s*,\s*' + _SQL_TERM + r')*)\s+FROM\s+[\w.]+'
    r'|\bSELECT\s+(?:\*|' + _SQL_TERM + r'(?:\s*,\s*' + _SQL_TERM + r')*)\s*;'
    r'|(?<![\w.])(?:@timestamp|[a-z_][\w-]*(?:\.[\w-]+)+)\s*:\s*\S'
    r'|\b' + _PS_CMDLET + r'\s+(?:[-$\'"]|\d)'
    r'|\$[a-z_][\w:]*\s*=(?!=)', re.I,
)
# Incomplete FROM clauses are still proposed queries when capitalized as
# syntax, formatted as inline code, or introduced by an explicit action cue.
_SOURCE_TOKEN = r'(?:"[^"\r\n]+"|\'[^\'\r\n]+\'|[a-zA-Z0-9_.-]+\*?)'
_INCOMPLETE_FROM = re.compile(r'\bFROM\s+' + _SOURCE_TOKEN)
_CUED_FROM = re.compile(r'\b' + _ACTION_CUE + r'\s*[:,]?\s+(?:the\s+)?FROM\s+' + _SOURCE_TOKEN, re.I)
_INLINE_FROM = re.compile(r'\x60+\s*FROM\s+' + _SOURCE_TOKEN, re.I)
_BARE_ACTION = r'(?:processes|status|' + _PS_CMDLET + r')'
_BARE_ACTION_CUE = re.compile(
    r'(?:\b(?:' + _ACTION_CUE + r'|use|next|then|alternative)\s*[:,]?\s+'
    r'(?:(?:the|native|response-action|action|command)\s+)*[\'"]?' + _BARE_ACTION
    + r'|\b(?:command|action)\s*(?:is\s+|[:=]\s*)[\'"]?(?:processes|status))\b[\'"]?'
    r'(?!\s+(?:field|column|indicator|value|of|cmdlet)\b)', re.I,
)
_BARE_ACTION_LINE = re.compile(
    r'^[ \t]*(?:(?:>+|[-+*]|\d+[.)])[ \t]*)*[\'"]?' + _BARE_ACTION
    + r'[\'"]?[.!;]?[ \t]*$', re.I | re.M,
)


def outside_has_command(prose: str) -> bool:
    # _scan already excludes HTML comments and fenced bodies. Unescape visible
    # entity spellings and remove common formatting wrappers for shape checks.
    visible = html.unescape(prose)
    visible = visible.replace('**', '').replace('__', '')
    visible = re.sub(r'(?<!\w)([*_])([A-Za-z][\w-]*)\1(?!\w)', r'\2', visible)
    visible = re.sub(r'</?(?:code|pre)(?:\s[^>]*)?>', chr(96), visible, flags=re.I)
    if _INLINE_COMMAND_CUE.search(visible) or _INLINE_FROM.search(visible):
        return True
    plain = visible.replace(chr(96), '')
    return any(pattern.search(plain) for pattern in (
        _OUTSIDE_COMMAND_SHAPES, _INCOMPLETE_FROM, _CUED_FROM,
        _BARE_ACTION_CUE, _BARE_ACTION_LINE,
    ))
