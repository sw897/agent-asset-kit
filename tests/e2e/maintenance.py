#!/usr/bin/env python3
"""Synthetic CLI coverage for small reviewed edits and deployed-copy backflow."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile
import time
import traceback


ROOT = Path(__file__).resolve().parents[2]
BODY = '---\nname: demo\ndescription: Synthetic maintenance fixture.\n---\n\nUse the fixture.\n'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scanner', required=True)
    args = parser.parse_args()
    output = ROOT / 'artifacts/e2e/maintenance' / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + str(os.getpid()))
    output.mkdir(parents=True)
    commands, checks = [], []
    report = {'status': 'FAIL', 'platform': platform.platform(), 'python': sys.version,
              'scope': 'installed CLI, synthetic Home Repo and clients, local Git and Gitleaks'}

    with tempfile.TemporaryDirectory(prefix='aak-maintenance-test-') as temp:
        directory = Path(temp).resolve()
        repo, home = directory / 'library', directory / 'synthetic-home'
        environment = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        environment.pop('AGENT_ASSET_KIT_ROOT', None)

        def run(argv, expected=0):
            p = subprocess.run(list(map(str, argv)), cwd=directory, env=environment, capture_output=True,
                               text=True, encoding='utf-8', timeout=90)
            commands.append({'argv': list(map(str, argv)), 'exit': p.returncode,
                             'stdout': p.stdout, 'stderr': p.stderr})
            assert p.returncode == expected, f'{argv[2:]}: exit {p.returncode}, expected {expected}: {p.stdout[:900]} {p.stderr[:400]}'
            return p.stdout

        def cli(*argv, expected=0):
            return json.loads(run(['aak', '--root', repo, *argv], expected))

        def git(*argv):
            return run(['git', '-C', repo, *argv]).strip()

        def check(name, condition):
            assert condition, name
            checks.append(name)

        def write(path, text):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8', newline='\n')

        def data(path):
            return json.loads(path.read_text(encoding='utf-8'))

        def put(path, value):
            write(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n')

        try:
            cli('init')
            check('status and static audit leave an unconfigured library untouched',
                  not cli('status', '--changes')['library_changes'] and
                  cli('audit', '--library-only')['status'] == 'PASS' and not (repo / '.local').exists())
            cli('configure', '--home', home, '--agents', 'codex,claude', '--gitleaks', Path(args.scanner).resolve())
            git('config', 'user.name', 'Synthetic maintainer')
            git('config', 'user.email', 'fixture@example.invalid')
            local = repo / '.local'
            canonical = repo / 'skills/custom/demo/SKILL.md'
            write(canonical, BODY)
            outsider = repo / 'skills/custom/other/SKILL.md'
            write(outsider, BODY.replace('name: demo', 'name: other'))
            register = ('register', '--agent', 'codex', '--reviewed', '--path')
            ident = cli(*register, 'skills/custom/demo', '--targets', 'codex,claude')['skill_id']
            other_id = cli(*register, 'skills/custom/other')['skill_id']
            cli('index', '--agent', 'codex', '--reviewed')
            commit = ('sync', '--agent', 'codex', '--message', 'Reviewed synthetic maintenance', '--local-only')
            scoped = (*commit, '--skill-id', ident, '--index')
            deploy = ('deploy', '--skill-id', ident)
            source = ('save', 'demo', '--from', 'codex')
            cli(*commit)
            first_head = git('rev-parse', 'HEAD')
            config = local / 'config.json'
            manifest = repo / 'skills/manifest.json'
            baselines = local / 'baselines.json'
            index = repo / 'skills/README.md'
            codex = home / '.codex/skills/demo/SKILL.md'
            claude = home / '.claude/skills/demo/SKILL.md'

            write(codex, BODY + '\nUnknown preexisting copy.\n')
            check('an unknown native copy is visible and cannot be saved or overwritten',
                  cli('status', '--skill-id', ident)['native_changes'][0]['status'] == 'UNKNOWN' and
                  'no tried, shared or deployed copy' in cli(*source, '--reviewed', expected=2)['reason'] and
                  'conflict' in cli(*deploy, expected=2)['reason'] and 'Unknown' in codex.read_text(encoding='utf-8'))
            codex.unlink()
            codex.parent.rmdir()
            cli(*deploy, '--apply', '--plan', cli(*deploy)['plan_id'])

            edited = BODY.replace('Synthetic maintenance fixture.', 'Reviewed fixture description.')
            write(canonical, edited)
            ignored = 'skills/custom/demo/references/required.md'
            with (repo / '.git/info/exclude').open('a', encoding='utf-8', newline='\n') as exclude:
                exclude.write('\n/' + ignored + '\n')
            write(repo / ignored, 'Required synthetic reference.\n')
            before = manifest.read_bytes(), index.read_bytes(), baselines.read_bytes(), git('write-tree')
            status = cli('status', '--changes')
            preview = cli(*scoped, '--dry-run')
            check('status and single-skill sync preview show registration and index changes without writes',
                  [row['skill_id'] for row in status['library_changes']] == [ident]
                  and not status['native_changes'] and preview['revision_required'] and preview['index_would_change']
                  and preview['paths'] == ['skills/README.md', 'skills/custom/demo/SKILL.md', ignored,
                                           'skills/manifest.json']
                  and before == (manifest.read_bytes(), index.read_bytes(), baselines.read_bytes(), git('write-tree'))
                  and git('rev-parse', 'HEAD') == first_head)
            check('hash and commit require explicit review and local-only scope',
                  '--reviewed' in cli(*scoped, expected=2)['reason'] and
                  '--local-only' in cli('sync', '--agent', 'codex', '--message', 'Invalid scope',
                                        '--skill-id', ident, '--reviewed', expected=2)['reason']
                  and manifest.read_bytes() == before[0])
            remaining = repo / 'README.md'
            original_readme = remaining.read_bytes()
            write(remaining, '# Unrelated documentation edit\n')
            git('add', '--', 'README.md')
            check('pre-existing staged edits block before rehashing or committing',
                  'unknown staged' in cli(*scoped, '--reviewed', expected=2)['reason'] and
                  git('diff', '--cached', '--name-only') == 'README.md' and manifest.read_bytes() == before[0])
            git('restore', '--staged', '--', 'README.md')
            check('unrelated unstaged edits also block single-skill sync before changes',
                  'outside the selected skill scope' in cli(*scoped, '--reviewed', expected=2)['reason']
                  and git('write-tree') == before[3] and remaining.read_bytes() != original_readme)
            remaining.write_bytes(original_readme)
            changed_manifest = data(manifest)
            changed_manifest['packages'][other_id]['reviewed_by'] = 'another synthetic maintainer'
            put(manifest, changed_manifest)
            check('an edit to a different skill in the shared manifest stops the shortcut',
                  'manifest has changes beyond' in cli(*scoped, '--reviewed', expected=2)['reason']
                  and manifest.read_bytes() != before[0])
            manifest.write_bytes(before[0])
            write(index, '# Manually edited index\n')
            check('generation stops on an unknown dirty index and preserves the text',
                  'existing edits' in cli(*scoped, '--reviewed', expected=2)['reason'] and
                  index.read_text(encoding='utf-8') == '# Manually edited index\n')
            index.write_bytes(before[1])
            write(canonical, edited + '\n[Missing fixture](references/absent.md)\n')
            blocked = cli(*scoped, '--reviewed', expected=2)
            check('library audit failure leaves repaired metadata and user content for retry without staging',
                  blocked['audit']['status'] == 'BLOCKED' and index.read_bytes() == before[1]
                  and git('write-tree') == before[3] and git('rev-parse', 'HEAD') == first_head
                  and 'Missing fixture' in canonical.read_text(encoding='utf-8'))
            write(canonical, edited)
            synced = cli(*scoped, '--reviewed')
            check('one reviewed sync rehashes, audits, updates the index and commits only the skill locally',
                  synced['head'] != first_head and synced['revision_required'] and synced['audit']['status'] == 'PASS'
                  and not synced['pushed'] and sorted(git('diff', '--name-only', 'HEAD^', 'HEAD').splitlines()) ==
                  ['skills/README.md', 'skills/custom/demo/SKILL.md', ignored, 'skills/manifest.json']
                  and 'Reviewed fixture description.' in index.read_text(encoding='utf-8') and
                  codex.read_text(encoding='utf-8') == claude.read_text(encoding='utf-8') == BODY)
            check('status sees both old copies as update pending',
                  {row['status'] for row in cli('status', '--changes')['native_changes']} == {'UPDATE_PENDING'})
            next_plan = cli(*deploy)['plan_id']
            write(codex, BODY + '\nIndependent native edit.\n')
            check('two-sided changes block save and stale deployment while preserving both sides',
                  'both changed' in cli(*source, '--reviewed', expected=2)['reason'] and
                  'conflict' in cli(*deploy, '--apply', '--plan', next_plan, expected=2)['reason'] and
                  'CONFLICT' in {row['status'] for row in cli('status', '--changes')['native_changes']}
                  and canonical.read_text(encoding='utf-8') == edited and 'Independent' in codex.read_text(encoding='utf-8'))
            candidate = cli('collect')['candidates'][0]
            check('the original common baseline and native snapshot remain available for merge',
                  candidate['base_versions']['codex:demo']['commit'] == first_head and
                  git('show', first_head + ':skills/custom/demo/SKILL.md') == BODY.strip()
                  and (local / 'candidates' / candidate['id'] / 'package/SKILL.md').is_file())
            write(codex, BODY)
            installed = cli(*deploy, '--apply', '--plan', next_plan)

            old_configuration = config.read_bytes()
            modified = data(config)
            relocated = directory / 'other-codex-root'
            modified['agents']['codex']['skills_root'] = str(relocated)
            write(relocated / 'demo/SKILL.md', edited + '\nOther root content.\n')
            put(config, modified)
            check('changing a client root cannot transfer deployment provenance to an unknown copy',
                  'no verified copy' in cli(*source, '--reviewed', expected=2)['reason']
                  and canonical.read_text(encoding='utf-8') == edited)
            config.write_bytes(old_configuration)

            # Simulate a baseline and completed journal from a pre-upgrade deployment.
            state = data(baselines)
            state['codex:demo'].pop('target')
            put(baselines, state)
            journal_path = Path(installed['journal'])
            journal = data(journal_path)
            for item in journal['changes']:
                if item['bindings'][0]['agent'] == 'codex':
                    item['after_baseline'].pop('target')
            put(journal_path, journal)
            incoming = edited + '\nReviewed native improvement.\n'
            write(codex, incoming)
            check('ambiguous deployed copies require a source and a known native-only edit is actionable',
                  'multiple copies' in cli('save', 'demo', '--dry-run', expected=2)['reason'] and
                  cli('status', '--changes')['native_changes'][0]['status'] == 'NATIVE_EDIT')
            snapshot = cli(*source, '--dry-run')
            check('existing installs can preview through the completed journal without a quick receipt',
                  snapshot['source'] == 'deployment' and snapshot['changed_from_library'] == ['SKILL.md'] and
                  not (local / 'quick-trials').exists() and canonical.read_text(encoding='utf-8') == edited)
            check('deployed backflow requires review and stops on a changed preview digest',
                  '--reviewed' in cli(*source, expected=2)['reason'] and
                  'reviewed digest' in cli(*source, '--reviewed', '--expect-sha256', '0' * 64, expected=2)['reason']
                  and canonical.read_text(encoding='utf-8') == edited)

            journal = local / 'deployments/pending-fixture.json'
            acceptance = local / 'acceptances/pending-fixture.json'
            put(journal, {'state': 'SWITCHING', 'changes': []})
            put(acceptance, {'state': 'SWITCHING', 'root': str(repo)})
            pending = cli('status', '--changes')
            check('pending receipts remain visible and stop shortcut operations',
                  pending['pending_deployments'] and pending['pending_acceptances']
                  and 'unfinished acceptance' in cli(*source, '--reviewed', expected=2)['reason']
                  and 'unfinished acceptance' in cli(*scoped, '--reviewed', expected=2)['reason'])
            acceptance.unlink()
            check('an unfinished deployment also stops save previews and scoped updates',
                  'unfinished deployment' in cli(*source, '--dry-run', expected=2)['reason'] and
                  'unfinished deployment' in cli(*scoped, '--reviewed', expected=2)['reason'])
            journal.unlink()

            secret = codex.parent / 'secret.txt'
            write(secret, 'access_token = "ghp_' + hashlib.sha256(b'synthetic maintenance rejection').hexdigest()[:36] + '"\n')
            check('managed save still uses the scanner and keeps the library unchanged on rejection',
                  'secret scanner rejected' in cli(*source, '--reviewed', expected=2)['reason']
                  and canonical.read_text(encoding='utf-8') == edited and secret.exists())
            secret.unlink()
            accepted = cli(*source, '--reviewed', '--expect-sha256', snapshot['sha256'])
            check('managed save uses recoverable acceptance and leaves native copies and HEAD alone',
                  accepted['skill_id'] == ident and
                  canonical.read_text(encoding='utf-8') == codex.read_text(encoding='utf-8') == incoming
                  and claude.read_text(encoding='utf-8') == edited and not codex.parent.is_symlink()
                  and git('rev-parse', 'HEAD') == synced['head']
                  and data(local / 'acceptances' / (accepted['acceptance_id'] + '.json'))['state'] == 'COMPLETE')
            put(baselines, state)
            retried = cli(*source, '--reviewed', '--expect-sha256', snapshot['sha256'])
            check('retry after completed acceptance advances the baseline without rewriting the package',
                  'acceptance_id' not in retried and data(baselines)['codex:demo']['sha256'] == snapshot['sha256']
                  and canonical.read_text(encoding='utf-8') == incoming and git('rev-parse', 'HEAD') == synced['head'])
            after_save = cli(*scoped, '--reviewed')
            check('single-skill sync also handles an already registered save without rehashing',
                  not after_save['revision_required'] and after_save['audit']['status'] == 'PASS' and not git('status', '--porcelain'))
            claude_deploy = (*deploy, '--target', 'claude')
            cli(*claude_deploy, '--apply', '--plan', cli(*claude_deploy)['plan_id'])
            retained = directory / 'retained-native-copy'
            codex.parent.rename(retained)
            check('missing managed copies are reported and never restored or propagated by save or deploy',
                  cli('status', '--changes')['native_changes'][0]['status'] == 'MISSING' and
                  'missing' in cli(*source, '--dry-run', expected=2)['reason'] and
                  'missing' in cli(*deploy, expected=2)['reason']
                  and not codex.parent.exists() and (retained / 'SKILL.md').is_file() and
                  canonical.read_text(encoding='utf-8') == claude.read_text(encoding='utf-8') == incoming)
            vendor = repo / 'skills/third-party/vendor'
            upstream = {'repository': 'https://github.com/example/vendor', 'path': 'skills/vendor', 'ref': 'fixture-version'}
            vendor_body = BODY.replace('name: demo', 'name: vendor')
            license_text = 'Synthetic license evidence.\n'
            write(vendor / 'SKILL.md', vendor_body)
            write(vendor / 'LICENSE', license_text)
            put(vendor / 'UPSTREAM.json', upstream)
            vendor_id = cli(*register, 'skills/third-party/vendor', '--targets', 'codex')['skill_id']
            vendor_manifest = data(manifest)
            vendor_manifest['packages'][vendor_id]['license_file'] = 'LICENSE'
            put(manifest, vendor_manifest)
            cli(*commit)
            vendor_deploy = ('deploy', '--skill-id', vendor_id)
            cli(*vendor_deploy, '--apply', '--plan', cli(*vendor_deploy)['plan_id'])
            vendor_native = home / '.codex/skills/vendor'
            vendor_save = ('save', 'vendor', '--from', 'codex', '--reviewed')
            put(vendor_native / 'UPSTREAM.json', dict(upstream, ref='another-version'))
            check('managed third-party save refuses upstream metadata changes',
                  'upstream metadata or license' in cli(*vendor_save, expected=2)['reason'] and
                  data(vendor / 'UPSTREAM.json') == upstream)
            put(vendor_native / 'UPSTREAM.json', upstream)
            write(vendor_native / 'LICENSE', 'Modified license fixture.\n')
            check('managed third-party save preserves the original license',
                  'upstream metadata or license' in cli(*vendor_save, expected=2)['reason'] and
                  (vendor / 'LICENSE').read_text(encoding='utf-8') == license_text)
            write(vendor_native / 'LICENSE', license_text)
            write(vendor_native / 'SKILL.md', vendor_body + '\nReviewed vendor copy edit.\n')
            vendor_result = cli(*vendor_save)
            check('managed third-party save retains provenance during a reviewed local edit',
                  vendor_result['skill_id'] == vendor_id and
                  data(manifest)['packages'][vendor_id]['origin'] == vendor_manifest['packages'][vendor_id]['origin'] and
                  data(vendor / 'UPSTREAM.json') == upstream)

            filter_script = directory / 'fixture_filter.py'
            fixture_pat = 'ghp_' + hashlib.sha256(b'synthetic Git staging rejection').hexdigest()[:36]
            secret_line = f'access_token = "{fixture_pat}"'
            write(filter_script, 'import sys\nsys.stdin.buffer.read()\n'
                  f'print("Synthetic working copy." if sys.argv[1] == "smudge" else {secret_line!r})\n')
            for mode in ('clean', 'smudge'):
                git('config', 'filter.maintenance-fixture.' + mode,
                    shlex.join([Path(sys.executable).as_posix(), filter_script.as_posix(), mode]))
            with (repo / '.gitattributes').open('a', encoding='utf-8', newline='\n') as attributes:
                attributes.write('memory/staged-fixture.txt -text filter=maintenance-fixture\n')
            write(repo / 'memory/staged-fixture.txt', 'Synthetic working copy.\n')
            head = git('rev-parse', 'HEAD')
            stopped = cli(*commit, expected=2)
            check('sync scans the staged blob even if a Git filter changes the checkout bytes',
                  'secret scanner rejected' in stopped['reason'] and 'staged changes retained' in stopped['reason']
                  and git('rev-parse', 'HEAD') == head
                  and 'memory/staged-fixture.txt' in git('diff', '--cached', '--name-only'))
            report['status'] = 'PASS'
        except Exception:
            report['error'] = traceback.format_exc()
            print(report['error'], file=sys.stderr)
    report.update(assertions=checks, commands=commands)
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': report['status'], 'assertions': len(checks), 'report': str(output / 'report.json')}))
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
