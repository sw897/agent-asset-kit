"""Read-only change summaries and reviewed single-skill maintenance."""

import argparse
import json

from . import agent_adapters, skill_acceptance, skill_audit, skill_versions
from .assetlib import (ACTIVE_TRIAL_STATES, LOCAL, PRIMARY, ROOT, Stop, cli_display, deployment_receipts,
                       git, git_head, guard_deployments, key, link_like, load, lookup_package, native_path,
                       owned_path, pending_deployments, read_native, read_package, registry, tree_hash)
from .quick_skills import deployment_matches, receipt_path


REVISION_FIELDS = {'sha256', 'files', 'bytes', 'file_modes', 'reviewed_by', 'reviewed_at', 'native_loading'}


def scoped_changes(paths, staged=False):
    diff = ['--no-optional-locks', 'diff', '--no-renames', '--name-only', '-z']
    names = git(*diff, '--cached' if staged else 'HEAD').stdout
    if not staged:
        names += git('ls-files', '--others', '--exclude-standard', '-z').stdout
    changed = sorted(set(filter(None, names.split('\0'))))
    other = [name for name in changed if not any(name == part or name.startswith(part + '/') for part in paths)]
    if other:
        raise Stop('changes outside the selected skill scope; review separately: ' + ', '.join(other))
    return changed


def manifest_policy(manifest, ident):
    packages = dict(manifest['packages'])
    packages[ident] = {key: value for key, value in lookup_package(manifest, ident).items()
                       if key not in REVISION_FIELDS}
    return dict(manifest, packages=packages, version=2)


def sync_skill(args):
    from .assets import reviewed, revision, sync, sync_preflight

    if ROOT != PRIMARY or not args.local_only or args.branch_only:
        raise Stop('single-skill sync requires --local-only on the primary main checkout')
    sync_preflight(args)
    guard_deployments()
    head = git_head(ROOT)
    if not head:
        raise Stop('single-skill sync requires a committed library baseline')
    if not args.dry_run:
        reviewed(args)
    manifest, _ = registry()
    ident = args.skill_id
    record = lookup_package(manifest, ident)
    paths = [record['path'], 'skills/manifest.json']
    if args.index:
        paths.append('skills/README.md')
    changes = set(scoped_changes(paths))
    committed = json.loads(git('show', head + ':skills/manifest.json').stdout)
    if (manifest['version'] < committed['version'] or
            manifest_policy(committed, ident) != manifest_policy(manifest, ident)):
        raise Stop('manifest has changes beyond the selected revision; review them separately')
    releases = load(ROOT / 'skills/releases.json', {}).get('skills', {})
    if ident in releases or record.get('lifecycle') == 'reviewed':
        raise Stop('the selected skill has separate release or trial metadata; use revision and sync separately')
    available, _ = skill_versions.stable_selection(ident, record, ROOT)
    if not available:
        raise Stop('the selected skill is retired; review its catalog decision first')
    path, files = read_package(ROOT, record)
    if 'SKILL.md' not in files:
        raise Stop('SKILL.md is required; preserve and review the selected package')
    skill_audit.entry_fields(path / 'SKILL.md')
    digest = tree_hash(files)
    revised = digest != record['sha256']
    if revised and record['origin']['kind'] != 'custom':
        raise Stop('review and record third-party revisions separately before single-skill sync')
    tracked = set(git('--literal-pathspecs', 'ls-files', '--cached', '-z', '--', record['path']).stdout.split('\0'))
    required = {record['path'] + '/' + name for name in files}
    planned = changes | (required - tracked)
    if revised:
        planned.add('skills/manifest.json')
    result = {'skill_id': ident, 'name': record['name'], 'sha256': digest,
              'recorded_sha256': record['sha256'], 'revision_required': revised}
    if args.index:
        index_path = owned_path('skills/README.md')
        existing = index_path.read_bytes() if index_path.exists() else None
        replacement = skill_audit.index_content(manifest)
        if 'skills/README.md' in changes and existing != replacement:
            raise Stop('skills/README.md has existing edits; review them separately before regenerating the index')
        result['index_would_change'] = replacement != existing
        if result['index_would_change']:
            planned.add('skills/README.md')
    result['paths'] = sorted(planned)
    if args.dry_run:
        return dict(result, dry_run=True, head=head)
    if revised:
        result['revision'] = revision(argparse.Namespace(skill_id=ident, agent=args.agent, reviewed=True,
                                                        executable=None, not_executable=None,
                                                        expected_sha256=digest))
    audit = skill_audit.audit(argparse.Namespace(library_only=True, target='all', output=None))
    result['audit'] = {'status': audit['status'], 'issues': audit['issues']}
    if audit['status'] == 'BLOCKED':
        return dict(result, status='BLOCKED', reason='library audit failed before Git staging', head=head)
    if args.index:
        result['index'] = skill_audit.index(args)
    if git_head(ROOT) != head:
        raise Stop('Git HEAD changed during maintenance; inspect the retained edits')
    result.update(sync(args, paths=paths))
    result['next'] = 'deploy --skill-id ' + ident
    return result


def native_change(ident, record, config, binding, canonical_digest, state, receipts, trials):
    name = key(binding)
    row = {'skill_id': ident, 'name': record['name'], 'binding': name, **binding}
    try:
        _, path = native_path(config, binding)
        if name in config.get('excluded_bindings', {}):
            return None
        row['native_path'] = str(path)
        if name in trials:
            return dict(row, status='TRIAL', trial_id=trials[name], next='trial status')
        available, stable = skill_versions.stable_selection(ident, record)
        if not available:
            return None
        expected = stable['sha256'] if stable else record['sha256']
        base = state.get(name, {})
        row.update(expected_sha256=expected, base_sha256=base.get('sha256'))
        if link_like(path):
            return dict(row, status='UNKNOWN', next='inspect the link and collect')
        if not path.exists():
            return (dict(row, status='MISSING', next='inspect the missing copy') if base else
                    dict(row, status='INSTALL_PENDING', next='preview deploy'))
        observed = tree_hash(read_native(config, binding, record, state, path))
        row['actual_sha256'] = observed
        if observed == expected:
            return None
        if base.get('skill_id') != ident or base.get('path') != record['path']:
            return dict(row, status='UNKNOWN', next='collect')
        if observed == base['sha256']:
            return dict(row, status='UPDATE_PENDING', next='preview deploy')
        if base['sha256'] != expected or canonical_digest != record['sha256']:
            return dict(row, status='CONFLICT', next='collect and reconcile')
        quick = load(receipt_path(binding), {})
        if record.get('lifecycle') != 'reviewed' and canonical_digest == expected and (
                deployment_matches(binding, path, base, receipts) or
                (quick.get('target') == str(path.resolve()) and quick.get('saved_hash') == expected)):
            return dict(row, status='NATIVE_EDIT', next='save --dry-run')
        return dict(row, status='UNKNOWN', next='collect')
    except (Stop, OSError, ValueError) as error:
        return dict(row, status='ERROR', reason=str(error), next='inspect the copy')


def library_digest(record, root):
    _, files = read_package(root, record)
    if 'SKILL.md' not in files:
        raise Stop('SKILL.md is required')
    return tree_hash(files)


def change_summary(configuration, skill_id):
    manifest, _ = registry()
    if skill_id is not None:
        lookup_package(manifest, skill_id)
    primary = manifest if ROOT == PRIMARY else registry(PRIMARY)[0]
    receipts = deployment_receipts()
    trials = {key(binding): trial['id'] for path in (LOCAL / 'trials').glob('*/trial.json')
              for trial in [load(path)] if trial['state'] in ACTIVE_TRIAL_STATES
              for binding in trial['bindings']}
    base_state = load(LOCAL / 'baselines.json', {})
    library, native, digests = [], [], {}
    for ident, record in manifest['packages'].items():
        if skill_id is not None and ident != skill_id:
            continue
        row = {'skill_id': ident, 'name': record['name'], 'path': record['path'], 'recorded_sha256': record['sha256']}
        try:
            digests[ident] = library_digest(record, ROOT)
            if digests[ident] != record['sha256']:
                library.append(dict(row, status='REVISION_REQUIRED', actual_sha256=digests[ident],
                                    next='review the package diff'))
        except (Stop, OSError, ValueError) as error:
            library.append(dict(row, status='ERROR', reason=str(error), next='inspect the library package'))
    if configuration:
        for ident, record in primary['packages'].items():
            if skill_id is not None and ident != skill_id:
                continue
            bindings = [b for logical in record['bindings'] for b in agent_adapters.expand(configuration, logical)]
            if not bindings:
                continue
            digest = digests.get(ident)
            if ROOT != PRIMARY:
                try:
                    digest = library_digest(record, PRIMARY)
                except (Stop, OSError, ValueError):
                    digest = None
            for binding in bindings:
                row = native_change(ident, record, configuration, binding, digest, base_state, receipts, trials)
                if row:
                    native.append(row)
    return {'library_changes': library, 'native_changes': native,
            'pending_deployments': pending_deployments(receipts)}


def status(args):
    configuration = load(LOCAL / 'config.json', {})
    git_initialized = (PRIMARY / '.git').exists()
    result = {'workspace': str(ROOT), 'primary': str(PRIMARY),
              'configured': bool(configuration), 'git_initialized': git_initialized,
              'enabled_agents': [row['id'] for row in agent_adapters.configured(configuration)],
              'publication_enabled': configuration.get('publication_enabled', False),
              'git': git('--no-optional-locks', 'status', '--short', '--branch').stdout if git_initialized else '',
              'next': None if configuration else cli_display(ROOT) + ' configure --agents AGENT',
              'pending_candidates': len(load(LOCAL / 'last-collection.json', {}).get('candidates', [])),
              'pending_acceptances': skill_acceptance.pending(),
              'last_tick': load(LOCAL / 'last-tick.json', {})}
    if args.changes or args.skill_id is not None:
        result.update(change_summary(configuration, args.skill_id))
    if result['pending_acceptances']:
        result['next'] = 'inspect the unfinished acceptance and use accept --recover in its original workspace'
    elif result.get('pending_deployments'):
        result['next'] = 'inspect the unfinished deployment and use recheck'
    return result
