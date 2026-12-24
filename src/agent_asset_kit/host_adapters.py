"""Optional host integrations for attach. Local configuration selects built-in adapters only."""

from pathlib import Path

from . import t3_rules
from .assetlib import Stop


ADAPTERS = {('t3-code', 'antigravity'): t3_rules}


def _section(parent, key):
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise Stop(f'expected an object for {key} in local host configuration')
    return value


def _enabled(section):
    enabled = section.get('enabled', False)
    if not isinstance(enabled, bool):
        raise Stop('host and provider enabled flags must be true or false')
    return enabled


def changes(config, endpoints):
    hosts = _section(config, 'hosts')
    for (name, agent), adapter in ADAPTERS.items():
        host = _section(hosts, name)
        if not _enabled(host):
            continue
        providers = _section(host, 'providers')
        if not _enabled(_section(providers, agent)):
            continue
        selected = [row for row in endpoints if row['kind'] == agent and row.get('instructions')]
        if selected:
            for change in adapter.changes(Path(config['home']), host, selected):
                yield dict(change, host=name, agent=agent)


def verify(change):
    path = Path(change['path'])
    ADAPTERS[change['host'], change['agent']].check_path(path)
    if not path.parent.is_dir():
        raise Stop('host configuration directory disappeared during attachment')
