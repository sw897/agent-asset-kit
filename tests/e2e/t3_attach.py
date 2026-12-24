"""Exercise T3 rule discovery with the home_repo CLI fixture."""

import json
import os
from pathlib import Path


def check_t3_attach(cli, check, base):
    home = base / 'T3 client home'
    library = base / 'T3 library'
    cli('init', library)
    cli('--root', library, 'configure', '--home', home, '--agents', 'antigravity')
    source = home / '.gemini/config/AGENTS.md'
    providers = home / '.t3/userdata/providers/antigravity'

    config_file = library / '.local/config.json'

    def configure_host(host=True, provider=True, **options):
        config = json.loads(config_file.read_bytes())
        config['hosts'] = {'t3-code': {'enabled': host, **options,
                                       'providers': {'antigravity': {'enabled': provider}}}}
        config_file.write_text(json.dumps(config), encoding='utf-8')

    def attach(*args):
        return cli('--root', library, 'attach', *args)['changes']

    check('attach without T3 only installs the enabled native instructions',
          [Path(row['path']) for row in attach('--apply')] == [source] and not providers.exists())
    native = source.read_bytes()
    new = providers / ('a' * 64) / 'config/rules.json'
    existing = providers / ('b' * 64) / 'config/rules.json'
    for path in (new, existing):
        path.parent.mkdir(parents=True)
    incomplete = providers / 'incomplete'
    incomplete.mkdir()
    (providers / 'metadata.json').write_bytes(b'{}')
    unrelated = providers.parent / 'other' / 'profile/config'
    unrelated.mkdir(parents=True)
    custom = {'entries': [{'path': '/custom', 'include_only': ['one.md']}],
              'inherits': [{'path': '/shared.json'}], 'exclude': ['old.md'], 'extra': {'enabled': True}}
    original = json.dumps(custom).encode()
    existing.write_bytes(b'invalid JSON must be ignored while disabled')
    check('old configurations never inspect T3, even when Antigravity is enabled',
          not attach() and not attach('--apply') and not new.exists())
    configure_host(host=False)
    check('a disabled host takes precedence over its provider', not attach('--apply'))
    config = json.loads(config_file.read_bytes())
    config['hosts'] = {'t3-code': {'enabled': True}}
    config_file.write_text(json.dumps(config), encoding='utf-8')
    check('host opt-in alone never opts in providers', not attach())
    configure_host(provider=False)
    check('disabled provider never inspects its configuration', not attach('--apply'))
    configure_host(provider='false')
    rejected = cli('--root', library, 'attach', '--apply', expected=2)
    check('strings cannot enable a host integration', 'true or false' in rejected['reason'] and not new.exists())
    configure_host(base_dir='relative')
    rejected = cli('--root', library, 'attach', '--apply', expected=2)
    check('a relative base directory cannot redirect T3 discovery', 'base_dir' in rejected['reason'])
    configure_host()
    existing.chmod(0o600)
    cli('--root', library, 'agent', 'disable', '--name', 'antigravity', '--reviewed')
    check('disabled Antigravity never attaches to T3', not attach('--apply') and not new.exists())
    cli('--root', library, 'agent', 'enable', '--name', 'antigravity', '--reviewed')
    existing.write_bytes(original)
    preview = attach()
    check('late T3 discovery previews only existing Antigravity configurations without writing',
          [Path(row['path']) for row in preview] == [new, existing] and not new.exists()
          and all(row['host'] == 't3-code' and row['agent'] == 'antigravity' for row in preview)
          and existing.read_bytes() == original)
    receipts = attach('--apply')
    check('receipts identify the host and provider',
          all(row['host'] == 't3-code' and row['agent'] == 'antigravity' for row in receipts))
    entry = {'path': str(source)}
    check('each provider references the global file and preserves unrelated data and the original backup',
          json.loads(new.read_bytes()) == {'entries': [entry]} and
          json.loads(existing.read_bytes()) == dict(custom, entries=custom['entries'] + [entry])
          and Path(receipts[1]['backup']).read_bytes() == original and receipts[0]['backup'] is None
          and not (incomplete / 'config').exists() and not (unrelated / 'rules.json').exists()
          and source.read_bytes() == native)
    check('repeat apply has no changes and retains private file modes', not attach('--apply') and
          (os.name == 'nt' or all((p.stat().st_mode & 0o777) == 0o600 for p in (new, existing))))
    retained = new.read_bytes()
    configure_host(host=False)
    check('disabling an integration preserves the installed rule reference',
          not attach('--apply') and new.read_bytes() == retained)
    configure_host()
    for equivalent in ('~/.gemini/config/AGENTS.md', os.path.relpath(source, new.parent)):
        data = json.dumps({'entries': [{'path': equivalent, 'note': 'keep'}]}).encode()
        new.write_bytes(data)
        check('equivalent path stays byte-identical: ' + equivalent, not attach('--apply') and new.read_bytes() == data)

    folder = {'path': str(source.parent), 'include_only': ['AGENTS.md']}
    new.write_text(json.dumps({'entries': [folder]}), encoding='utf-8')
    check('existing directory selection avoids a second reference', not attach('--apply'))
    new.unlink()
    source.write_bytes(b'# Keep this file\n')
    for bad in (b'{', b'[]', b'{"entries":{}}', b'{"entries":[{}]}', b'{"entries":[],"entries":[]}'):
        existing.write_bytes(bad)
        result = cli('--root', library, 'attach', '--apply', expected=2)
        check('invalid manifest blocks all writes: ' + repr(bad), 'rules.json' in result['reason']
              and not new.exists() and existing.read_bytes() == bad and source.read_bytes() == b'# Keep this file\n')
    existing.unlink()
    if os.name != 'nt':
        outside = base / 'outside.json'
        outside.write_bytes(b'{}')
        existing.symlink_to(outside)
        cli('--root', library, 'attach', '--apply', expected=2)
        check('manifest links cannot redirect writes', not new.exists() and outside.read_bytes() == b'{}')
        existing.unlink()
        linked = providers / 'linked'
        linked.symlink_to(unrelated.parent, target_is_directory=True)
        cli('--root', library, 'attach', '--apply', expected=2)
        check('provider links cannot redirect writes', not new.exists() and not (unrelated / 'rules.json').exists())
        linked.unlink()
    custom_source = home / 'custom/AGENTS.md'
    cli('--root', library, 'agent', 'add', '--kind', 'antigravity', '--instructions', custom_source, '--reviewed')
    alias = home / 'other profile/AGENTS.md'
    cli('--root', library, 'agent', 'add', '--kind', 'antigravity', '--name', 'other',
        '--instructions', alias, '--skills-root', alias.parent / 'skills', '--reviewed')
    attach('--apply')
    check('T3 uses the configured instruction path even outside the default directory',
          json.loads(new.read_bytes()) == {'entries': [{'path': str(custom_source)}]} and custom_source.is_file())

    custom_base = base / 'custom T3 base'
    custom_manifest = custom_base / 'userdata/providers/antigravity/fixture/config/rules.json'
    custom_manifest.parent.mkdir(parents=True)
    existing.write_bytes(b'invalid JSON in unused default T3 directory')
    configure_host(base_dir=str(custom_base))
    check('an explicit T3 base replaces default discovery and preserves the default directory',
          [Path(row['path']) for row in attach('--apply')] == [custom_manifest] and
          not attach() and existing.read_bytes() == b'invalid JSON in unused default T3 directory')
