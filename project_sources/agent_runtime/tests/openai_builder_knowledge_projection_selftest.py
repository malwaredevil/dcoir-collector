#!/usr/bin/env python3
"""Independent hostile tests of the canonical two-target Knowledge projection owner."""
from __future__ import annotations
import copy
import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'project_sources/agent_runtime/tools'))
from openai_builder_knowledge_projection import validate_knowledge_projections

CONTRACT = ROOT / 'project_sources/agent_runtime/Knowledge_Projection_Manifest.json'
TARGET_LABELS = (('DCOIR', 'openai_dcoir_analyst'), ('USB', 'openai_usb_reporting'))


def expected_targets(contract):
    assert contract['schema'] == 'dcoir.agent_runtime.knowledge_projection.v1'
    ceiling = contract['strict_file_count_ceiling']
    assert type(ceiling) is int and ceiling > 0
    targets = []
    for label, target in TARGET_LABELS:
        spec = contract['targets'][target]
        count = spec['expected_projection_count']
        groups = spec['projection_groups']
        assert spec['mode'] == 'consolidated_projection'
        assert type(count) is int and 0 < count <= ceiling
        assert isinstance(groups, list) and len(groups) == count
        assert [group['order'] for group in groups] == list(range(count))
        assert len({group['id'] for group in groups}) == count
        assert len({group['output_path'] for group in groups}) == count
        targets.append((label, target, count))
    return tuple(targets)


CANONICAL = json.loads(CONTRACT.read_text(encoding='utf-8'))
TARGETS = expected_targets(CANONICAL)
SCHEMA = 'dcoir.agent_runtime.knowledge_projection.target.v1'


def fixture(target):
    return json.loads((ROOT / f'project_sources/agent_runtime/generated/knowledge/{target}/manifest.json').read_text())


def check(root, label, target, count, manifest):
    errors = []
    records = validate_knowledge_projections(root, manifest, errors,
        target_id=target, schema=SCHEMA, expected_count=count, label=label)
    return records, errors


def test_safe_projection_records():
    for label, target, count in TARGETS:
        manifest = fixture(target)
        records, errors = check(ROOT, label, target, count, manifest)
        assert not errors and len(records) == count, (target, errors)
        assert [x['order'] for x in records] == list(range(count))
        groups = CANONICAL['targets'][target]['projection_groups']
        assert [(rec['id'], rec['order'], rec['path']) for rec in records] == [
            (group['id'], group['order'], group['output_path']) for group in groups
        ]
        for rec, source in zip(records, manifest['projections']):
            assert set(rec) == {'id', 'order', 'path', 'sha256', 'bytes'}
            assert rec['sha256'] == source['sha256'] and rec['bytes'] == source['bytes']


def test_hostile_manifest_shapes_and_drift():
    for label, target, count in TARGETS:
        original = fixture(target)
        variants = (
            ('schema', lambda p: p.__setitem__('schema', 'bad'), 'Unexpected'),
            ('target', lambda p: p.__setitem__('target_id', 'other'), 'wrong target_id'),
            ('list', lambda p: p.__setitem__('projections', 'bad'), 'must be an array'),
            ('extra', lambda p: p['projections'].append(copy.deepcopy(p['projections'][0])), 'Expected'),
            ('missing', lambda p: p['projections'].pop(), 'Expected'),
            ('order', lambda p: p['projections'][0].__setitem__('order', 99), 'contiguous'),
            ('object', lambda p: p['projections'].__setitem__(0, 'bad'), 'non-object'),
            ('hash', lambda p: p['projections'][0].__setitem__('sha256', '0'*64), 'drift'),
            ('length', lambda p: p['projections'][0].__setitem__('bytes', -1), 'drift'),
            ('absolute', lambda p: p['projections'][0].__setitem__('output_path', '/tmp/escape'), 'absolute'),
            ('traversal', lambda p: p['projections'][0].__setitem__('output_path', chr(46)*2 + '/escape'), 'traversal'),
            ('ceiling', lambda p: p.__setitem__('strict_file_count_ceiling', False), 'ceiling is invalid'),
        )
        for name, mutate, expected in variants:
            altered = copy.deepcopy(original)
            mutate(altered)
            _, errors = check(ROOT, label, target, count, altered)
            assert any(expected in e for e in errors), (target, name, errors)


def test_cross_target_and_symlink_escape_rejected():
    for label, target, count in TARGETS:
        altered = fixture(target)
        other = 'openai_usb_reporting' if label == 'DCOIR' else 'openai_dcoir_analyst'
        altered['projections'][0]['output_path'] = f'project_sources/agent_runtime/generated/knowledge/{other}/manifest.json'
        _, errors = check(ROOT, label, target, count, altered)
        assert any('outside its declared root' in e for e in errors), errors
        with tempfile.TemporaryDirectory(prefix='openai-knowledge-target-') as temp:
            root = Path(temp)
            folder = root / f'project_sources/agent_runtime/generated/knowledge/{target}'
            folder.mkdir(parents=True)
            outside = root / 'outside.txt'
            outside.write_text('sentinel')
            link = folder / 'link.md'
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                continue
            m = fixture(target)
            m['projections'][0]['output_path'] = link.relative_to(root).as_posix()
            _, errors = check(root, label, target, count, m)
            assert any('must not be a symlink' in e for e in errors), errors
            assert outside.read_text() == 'sentinel'
            for location in ('leaf', 'ancestor', 'loop'):
                link.unlink()
                content = b'same-root governed bytes'
                real = folder / 'real.md'
                real.write_bytes(content)
                if location == 'ancestor':
                    directory = folder / 'real'
                    directory.mkdir()
                    (directory / 'nested.md').write_bytes(content)
                    link.symlink_to(directory, target_is_directory=True)
                    output = link / 'nested.md'
                else:
                    link.symlink_to(link if location == 'loop' else real)
                    output = link
                m['projections'][0].update(
                    output_path=output.relative_to(root).as_posix(),
                    bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                )
                records, errors = check(root, label, target, count, m)
                assert any('must not be a symlink' in e for e in errors), (location, errors)
                assert not any(rec['path'] == output.relative_to(root).as_posix() for rec in records)
                assert real.read_bytes() == content


def test_lexical_knowledge_root_symlinks_are_rejected():
    for label, target, count in TARGETS:
        for location in ('target', 'ancestor'):
            with tempfile.TemporaryDirectory(prefix='openai-knowledge-root-') as temp:
                root = Path(temp)
                knowledge_parent = (
                    root / 'project_sources/agent_runtime/generated/knowledge'
                )
                target_root = knowledge_parent / target
                if location == 'target':
                    knowledge_parent.mkdir(parents=True)
                    other_target = (
                        'openai_usb_reporting'
                        if target == 'openai_dcoir_analyst'
                        else 'openai_dcoir_analyst'
                    )
                    redirected = knowledge_parent / other_target
                    redirected.mkdir()
                    link = target_root
                    marker = redirected / 'redirected.md'
                else:
                    knowledge_parent.parent.mkdir(parents=True)
                    redirected = root / 'redirected'
                    redirected.mkdir()
                    (redirected / target).mkdir()
                    link = knowledge_parent
                    marker = redirected / target / 'redirected.md'
                marker.write_text('sentinel')
                try:
                    link.symlink_to(redirected, target_is_directory=True)
                except (NotImplementedError, OSError):
                    continue
                manifest = fixture(target)
                manifest['projections'][0]['output_path'] = (
                    f'project_sources/agent_runtime/generated/knowledge/'
                    f'{target}/redirected.md'
                )
                records, errors = check(root, label, target, count, manifest)
                assert records == [], (target, location, records)
                assert any(
                    'Knowledge target root must not be a symlink' in error
                    for error in errors
                ), (target, location, errors)
                assert marker.read_text() == 'sentinel'


def test_canonical_count_is_independent_of_generated_manifest():
    for _, target, count in TARGETS:
        for bad in (True, 0, -1, str(count), count + 1):
            altered = copy.deepcopy(CANONICAL)
            altered['targets'][target]['expected_projection_count'] = bad
            try:
                expected_targets(altered)
            except AssertionError:
                pass
            else:
                raise AssertionError((target, bad, 'invalid governed count accepted'))
        altered = copy.deepcopy(CANONICAL)
        altered['targets'][target]['projection_groups'].pop()
        try:
            expected_targets(altered)
        except AssertionError:
            pass
        else:
            raise AssertionError((target, 'missing governed group accepted'))


def main():
    tests = (test_safe_projection_records, test_canonical_count_is_independent_of_generated_manifest,
             test_hostile_manifest_shapes_and_drift,
             test_cross_target_and_symlink_escape_rejected,
             test_lexical_knowledge_root_symlinks_are_rejected)
    for case in tests:
        case()
    print(json.dumps({'success': True, 'tests': [t.__name__ for t in tests]}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
