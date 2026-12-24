"""Discover T3's per-provider Antigravity rule manifests for the selected T3 data directory."""

import json
from pathlib import Path

from .assetlib import Stop, link_like, sha


def check_path(path):
    for current in [*reversed(path.parents), path]:
        if link_like(current):
            raise Stop(f'T3 Antigravity path traverses a link: {current}')


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def _covers(entry, home, folder, source):
    value = Path(entry['path'])
    if value.parts and value.parts[0] == '~':
        value = home.joinpath(*value.parts[1:])
    target = (folder / value).resolve()
    if target == source:
        return True
    if target != source.parent:
        return False
    # Directory entries can already select this file, with or without its extension.
    names = {source.name, source.stem}
    return (not names.intersection(entry.get('exclude', [])) and
            ('include_only' not in entry or bool(names.intersection(entry['include_only']))))


def _merge(path, home, source):
    existed = path.exists()
    original = path.read_bytes() if existed else b''
    try:
        data = json.loads(original.decode('utf-8-sig'), object_pairs_hook=_unique_keys) if existed else {}
        if not isinstance(data, dict) or not isinstance(data.get('entries', []), list):
            raise ValueError('expected an object with an optional entries array')
        entries = data.setdefault('entries', [])
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('path'), str) or not entry['path'].strip():
                raise ValueError('expected rule entries with non-empty paths')
            for key in ('include_only', 'exclude'):
                if key in entry and not (isinstance(entry[key], list) and all(isinstance(v, str) for v in entry[key])):
                    raise ValueError(f'invalid {key} filter')
        if any(_covers(entry, home, path.parent, source) for entry in entries):
            return None
        entries.append({'path': str(source)})
        content = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    except (ValueError, RuntimeError) as error:
        raise Stop(f'cannot merge {path}: {error}') from None
    return {'path': str(path), 'before_sha256': sha(original),
            'content': content, 'existed': existed, 'kind': 't3-rules'}


def changes(home, host, endpoints):
    base = host.get('base_dir', str(home / '.t3'))
    if not isinstance(base, str) or not Path(base).is_absolute() or '..' in Path(base).parts:
        raise Stop('hosts.t3-code.base_dir must be an absolute T3 data directory without ..')
    root = Path(base) / 'userdata/providers/antigravity'
    check_path(root)
    if not root.is_dir():
        return
    targets = {endpoint['id']: Path(endpoint['instructions']).resolve() for endpoint in endpoints}
    source = targets.get('antigravity')
    if source is None and len(set(targets.values())) == 1:
        source = next(iter(targets.values()))
    for provider in sorted(root.iterdir()):
        if provider.name.startswith('.'):
            continue
        check_path(provider)
        if not provider.is_dir():
            continue
        folder = provider / 'config'
        check_path(folder)
        if not folder.is_dir():
            continue
        path = folder / 'rules.json'
        check_path(path)
        if source in (folder / 'AGENTS.md', folder / 'GEMINI.md'):
            continue
        if path.exists() and not path.is_file():
            raise Stop(f'expected a regular file: {path}')
        if source is None:
            raise Stop('multiple Antigravity instruction paths for T3; specify a primary antigravity instance')
        if source == path:
            raise Stop(f'T3 rules manifest cannot also be an instruction file: {path}')
        change = _merge(path, home, source)
        if change:
            yield change
