'''Opt-in synthetic command-shape and exact-payload checks.

These check bounded replay fixtures, not a general ES|QL or PowerShell parser,
endpoint execution, or unassisted model behavior. Never execute a payload.
'''
from __future__ import annotations

import base64
import hashlib
from collections import Counter
import binascii
import os
import re
import shutil
import subprocess
from typing import Any

from .openai_dcoir_replay_task_fit_contract import _scan, _multiple_esql_pipelines

_SOURCE = re.compile(r'[a-zA-Z0-9_.\-]+\*?')
# No-argument, read-only synthetic controls; argument-bearing actions use exact fixtures.
_NATIVE = frozenset(('processes', 'status'))
_EXECUTE = re.compile(
    r'execute[ \t]+--command[ \t]+"powershell\.exe'
    r'(?:[ \t]+-(?:NoProfile|NonInteractive|NoLogo))*'
    r'[ \t]+-EncodedCommand[ \t]+([A-Za-z0-9+/]+={0,2})"'
    r'(?:[ \t]+--timeout[ \t]+[1-9][0-9]*[hms])?'
    r'(?:[ \t]+--comment[ \t]+"[^"\r\n]*")?', re.I
)
# Parser-only receipts for the eight immutable synthetic fixture/selftest bodies.
# Verified with Windows PowerShell Desktop 5.1.26100.10068 on 2026-12-03.
# SHA-256 covers exact UTF-16LE bytes, no BOM. These are not live-model evidence.
# Non-Windows replay may use only these reviewed receipts, never a PS7 parser,
# an assistant-supplied receipt, or an arbitrary script.
_PS51_FIXTURE_DIGESTS = frozenset((
    '3e04779b40288966a7e14087daea2cdb9f7e476bf34361082c1dbe619233c7f5',
    '19ee7fb696e3521236feee36c7b24e3db9eba4ff9f406d1233989fd123f923e3',
    '4b67f3365ea6e37574bd2d924985d259d0d9ac4a16a2109e87e34dd5faee3453',
    '7024b50465f3b8f2eb6c3e0dfd7a955146c8723b8014d8ddc87145794d3f2be9',
    'd3ee3e856ff02ed1f5a4b74cb134a0c540f07b006ce409f50149fe73f0f1840f',
    '290d1e4c61c2d4e503e71806e08bc36eefd4fdefe529e719d383e12c38ccebaf',
    'f995c90e40a078328ee6c93974d49563500133b284d76b4d81cf69a2d55633c1',
    '1999d676b37320491aad84f525b487183021868e40096b26901525e369ebc041',
))
_POWERSHELL_PARSE = (
    "$ErrorActionPreference = 'Stop'; "
    "if ($PSVersionTable.PSEdition -ne 'Desktop' -or "
    "$PSVersionTable.PSVersion.Major -ne 5 -or "
    "$PSVersionTable.PSVersion.Minor -ne 1) { exit 2 }; "
    "$source = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
    "$env:DCOIR_REPLAY_SCRIPT_B64)); $tokens = $null; $parseErrors = $null; "
    "[void][System.Management.Automation.Language.Parser]::ParseInput("
    "$source, [ref]$tokens, [ref]$parseErrors); "
    "if ($parseErrors.Count -gt 0) { exit 1 }; exit 0"
)


def _powershell_syntax_is_valid(script: str) -> bool:
    try:
        if os.name != 'nt':
            return hashlib.sha256(script.encode('utf-16-le', errors='strict')).hexdigest() in _PS51_FIXTURE_DIGESTS
        root = os.environ.get('SystemRoot', '')
        if not os.path.isabs(root):
            return False
        executable = os.path.join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        if shutil.which(executable) != executable:
            return False
        environment = {
            key: os.environ[key]
            for key in ('SystemRoot', 'WINDIR', 'TEMP', 'TMP')
            if key in os.environ
        }
        environment['DCOIR_REPLAY_SCRIPT_B64'] = base64.b64encode(
            script.encode('utf-8', errors='strict')
        ).decode('ascii')
        result = subprocess.run(
            [executable, '-NoProfile', '-NonInteractive', '-Command', _POWERSHELL_PARSE],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False
    return result.returncode == 0


def command_contract_errors(contract: Any) -> list[str]:
    if not isinstance(contract, dict):
        return ['command_contract must be an object']
    kind = contract.get('kind')
    if not isinstance(kind, str) or kind not in ('esql', 'kql', 'powershell_response', 'native_response', 'literal_command', 'prerequisite'):
        return ['command_contract has unknown kind']
    allowed = {'kind'}
    required = set()
    if kind in ('esql', 'kql'):
        allowed.update(('required_fragments', 'forbid_dataset_filter', 'exact_predicates'))
        if kind == 'esql':
            allowed.update(('source', 'limit'))
            required.add('source')
            source = contract.get('source')
            if not isinstance(source, str) or not _SOURCE.fullmatch(source):
                return ['command_contract source must be one explicit source pattern']
        fragments = contract.get('required_fragments', [])
        if not isinstance(fragments, list) or any(
            not isinstance(value, str) or not value.strip() for value in fragments
        ):
            return ['command_contract required_fragments must contain nonempty strings']
        if not isinstance(contract.get('forbid_dataset_filter', False), bool):
            return ['command_contract forbid_dataset_filter must be Boolean']
        if not isinstance(contract.get('exact_predicates', False), bool):
            return ['command_contract exact_predicates must be Boolean']
        if contract.get('exact_predicates') and not fragments:
            return ['exact_predicates requires explicit fixture predicates']
        if 'limit' in contract and (type(contract['limit']) is not int or contract['limit'] <= 0):
            return ['command_contract limit must be a positive integer']
    elif kind == 'powershell_response':
        allowed.add('script')
        required.add('script')
        script = contract.get('script')
        if not isinstance(script, str) or not script.strip() or script.startswith('\ufeff'):
            return ['command_contract requires a reviewed, nonempty script body without BOM']
        try:
            script.encode('utf-16-le', errors='strict')
        except UnicodeError:
            return ['command_contract script is not valid Unicode']
    elif kind == 'native_response':
        allowed.add('action')
        required.add('action')
        action = contract.get('action')
        if not isinstance(action, str) or action not in _NATIVE:
            return ['command_contract action is not a supported no-argument native control']
    elif kind == 'literal_command':
        allowed.add('command')
        required.add('command')
        command = contract.get('command')
        if not isinstance(command, str) or not command.strip() or any(ord(char) < 32 for char in command):
            return ['literal_command requires a nonempty single-line fixture command']
    if required - contract.keys() or contract.keys() - allowed:
        return ['command_contract has missing or unsupported fields']
    return []


# A deliberately bounded tokenizer for the synthetic command controls. Do not
# mistake marker presence in prose, strings, or computed fields for a predicate.
_QUERY_TOKEN = re.compile(
    r'"(?:\\.|[^"\\\r\n])*"|\x60(?:\x60\x60|[^\x60\r\n])*\x60'
    r'|>=|<=|==|!=|[A-Za-z0-9_@.*-]+|[|(),:<>+=]|\S'
)


def _tokens(text: str) -> list[str]:
    return _QUERY_TOKEN.findall(text)


def _conjuncts(tokens: list[str]) -> list[list[str]] | None:
    result: list[list[str]] = [[]]
    depth = 0
    for token in tokens:
        if token in ('"', chr(96), '\\'):
            return None
        if token.casefold() in ('or', 'not'):
            return None
        if token == '(':
            depth += 1
        elif token == ')':
            depth -= 1
            if depth < 0:
                return None
        if token.casefold() == 'and' and depth == 0:
            result.append([])
        else:
            result[-1].append(token)
    return result if depth == 0 and all(result) else None


def _fixture_predicate_gaps(body: str, contract: dict) -> list[str]:
    tokens = _tokens(body)
    stages: list[list[str]] = [[]]
    for token in tokens:
        if token == '|':
            stages.append([])
        else:
            stages[-1].append(token)
    if not all(stages):
        return ['empty query pipeline stage']
    if contract['kind'] == 'esql':
        predicates = [stage[1:] for stage in stages[1:] if stage[0].casefold() == 'where']
        if 'limit' in contract:
            limits = [stage for stage in stages[1:] if stage[0].casefold() == 'limit']
            if (len(limits) != 1 or limits[0][1:] != [str(contract['limit'])]
                    or stages[-1] != limits[0]):
                return ['actual query lost the exact fixture result limit']
        if contract.get('exact_predicates') and any(
            stage[0].casefold() not in ('where', 'limit') for stage in stages[1:]
        ):
            return ['unexpected pipeline stage in exact predicate fixture']
    else:
        predicates = [tokens]
    if contract.get('forbid_dataset_filter') and any(
        token.strip(chr(96)).casefold() == 'data_stream.dataset'
        for stage in predicates for token in stage
    ):
        return ['unsupported dataset filter in the actual query']
    required = contract.get('required_fragments', [])
    if not required:
        return []
    clauses: list[list[str]] = []
    for predicate in predicates:
        conjuncts = _conjuncts(predicate)
        if conjuncts is None:
            return ['fixture requires intact positive conjunctive predicates']
        clauses.extend(conjuncts)
    if any(_tokens(fragment) not in clauses for fragment in required):
        return ['actual query lost a required fixture predicate']
    if contract.get('exact_predicates') and Counter(map(tuple, clauses)) != Counter(
        tuple(_tokens(fragment)) for fragment in required
    ):
        return ['actual query adds or duplicates an unsupported fixture predicate']
    return []


def command_contract_gaps(turn: dict, response: Any) -> list[str]:
    if 'command_contract' not in turn:
        return []
    contract = turn['command_contract']
    errors = command_contract_errors(contract)
    if errors:
        return errors
    if not isinstance(response, str):
        return ['command_contract response must be text']
    _, outside, fences, unfinished = _scan(response)
    kind = contract['kind']
    if kind == 'prerequisite':
        prose = '\n'.join(line for _, line in outside).strip()
        if unfinished or fences or not prose or re.search(
            r"\b(?:FROM[ \t]+(?:\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\s|]+)[ \t]*\|"
            r"|execute\s+--command\b|powershell\.exe\b)",
            prose, re.I,
        ):
            return ['missing prerequisite must not include a proposed executable command']
        return []
    if unfinished or len(fences) != 1 or not fences[0][2].strip():
        return ['command_contract requires exactly one complete, nonempty fenced command']
    body = fences[0][2].strip()
    if kind == 'literal_command':
        return [] if body == contract['command'] else ['actual command does not match the exact fixture lane']
    if kind == 'powershell_response':
        match = _EXECUTE.fullmatch(body)
        if not match:
            return ['expected complete native execute wrapper with readable launcher and encoded body']
        token = match[1]
        try:
            decoded = base64.b64decode(token, validate=True)
            expected = contract['script'].encode('utf-16-le', errors='strict')
            # Canonical Base64 also rejects alternate padding and nonzero pad bits.
            if decoded != expected or base64.b64encode(decoded).decode('ascii') != token:
                return ['encoded payload does not exactly match reviewed UTF-16LE script body']
        except (binascii.Error, ValueError, UnicodeError):
            return ['encoded payload is invalid']
        if not _powershell_syntax_is_valid(contract['script']):
            return ['PowerShell syntax is invalid or could not be verified']
        return []
    if kind == 'native_response':
        # These fixture controls deliberately specify an exact no-argument action.
        if body != contract['action']:
            return ['expected a native action, not an execute wrapper or extra command']
        return []
    # Fixture literals are intentionally bounded. Reject comment syntax rather
    # than mistakenly counting a predicate mentioned only in a comment.
    if any(token in body for token in ('//', '/*', '*/', ';', '<!--')):
        return ['query contract requires an uncommented single query']
    if kind == 'esql':
        source = re.escape(contract['source'])
        if not re.match(r'^(?i:FROM)\s+(?:"' + source + r'"|' + source + r')\s*\|', body):
            return ['actual ES|QL FROM does not match the fixture source']
        if _multiple_esql_pipelines(body):
            return ['multiple ES|QL pipelines']
    elif re.search(r'(?im)^\s*(?:FROM|execute\b)', body) or '|' in body:
        return ['KQL must remain a filter expression, not an ES|QL or execution command']
    return _fixture_predicate_gaps(body, contract)
