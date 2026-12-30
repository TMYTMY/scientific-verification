import argparse
import ast
import hashlib
import importlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

RISK = re.compile(r'prod(?:uction)?\b|deploy|billing|revenue|payment|payroll|money|financial|auth(?:entication|orization)?\b|credential|migration|external report|release|\.github/workflows|正式報表|對外|收入|金額|付款|部署|生產環境|權限', re.I)
WRITE = re.compile(r'\b(?:insert\s+into|merge\s+into|delete\s+from|truncate\s+table|drop\s+table|update\s+\S+\s+set)\b', re.I)


def register(sub):
    for name in ('begin', 'verify', 'finish', 'checkpoint', 'abandon', 'review'):
        p = sub.add_parser(name, help='task: ' + name)
        p.set_defaults(task_handler=main)
        if name == 'begin':
            p.add_argument('goal')
            p.add_argument('--config', type=Path)
            p.add_argument('--local-checkpoints', action='store_true')
            p.add_argument('--strict', action='store_true')
        if name == 'review':
            p.add_argument('--bugs', type=int, required=True)
            p.add_argument('--false-alarms', type=int, required=True)
            p.add_argument('--tool-calls', type=int, required=True)
        if name == 'verify':
            p.add_argument('--test', nargs=argparse.REMAINDER)


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, timeout=20).decode('utf-8').rstrip('\n')


def save(path, obj):
    temp = path.with_suffix('.new')
    temp.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf8')
    temp.replace(path)


def inspect_tree(root, state):
    base = state['base']
    git(root, 'merge-base', '--is-ancestor', base, 'HEAD')
    if state['branch'] != git(root, 'rev-parse', '--abbrev-ref', 'HEAD'):
        raise ValueError('branch changed')
    changed = git(root, 'diff', '--name-only', '--no-renames', '-z', base)
    extra = git(root, 'ls-files', '--others', '--exclude-standard', '-z')
    paths = sorted(set((changed + extra).split('\0')) - {''})
    digest = hashlib.sha256(git(root, 'rev-parse', 'HEAD').encode())
    risk = []
    for name in paths:
        file = root / name
        if file.is_symlink() or root not in file.resolve().parents:
            raise ValueError('unsafe path: ' + name)
        data = file.read_bytes() if file.exists() else None
        digest.update(json.dumps([name, None if data is None else hashlib.sha256(data).hexdigest(), file.stat().st_mode if data is not None else None]).encode())
        if RISK.search(name) or (data and WRITE.search(data.decode('utf8', 'ignore'))):
            risk.append(name)
    return paths, digest.hexdigest(), risk


def optional_skip(domain, row, cfg):
    name, detail = row['name'], row['detail']
    if domain == 'data':
        return detail in ('no sql paths supplied', 'no table declares schema', 'not configured')
    if domain == 'airflow':
        return (name == 'dagbag' and detail.startswith('DagBag validation not enabled') or
                name == 'dag_cycle' and detail.startswith('no task dependency edges') or
                name == 'idempotency' and detail.startswith('no write/load evidence'))
    if domain == 'web':
        requested = any(cfg.get(k) for k in ('interactions', 'api_fixtures', 'fixtures', 'playwright_required'))
        pw = cfg.get('playwright')
        requested = requested or isinstance(pw, dict) and pw.get('required')
        if name == 'browser_checks':
            return not requested and detail.startswith('Playwright checks disabled')
        return detail in ('no interactions configured', 'no API fixtures configured', 'blank check disabled by config', 'overflow check disabled by config', 'console check disabled by config')
    return False


def checks(root, paths, config, command):
    results = []
    def record(name, status, detail):
        results.append(dict(name=name, status=status, detail=detail))
    live = [p for p in paths if (root / p).is_file()]
    groups = {'airflow': [], 'web': [], 'data': []}
    for name in live:
        f = root / name
        ext = f.suffix.lower()
        if ext == '.py':
            try:
                tree = ast.parse(f.read_bytes(), name)
                compile(tree, name, 'exec')
                record(name, 'pass', 'syntax only')
            except (ValueError, SyntaxError) as e:
                record(name, 'fail', str(e))
            if 'dags' in f.parts or b'airflow' in f.read_bytes():
                groups['airflow'].append(name)
        if ext in ('.html', '.css', '.js', '.jsx', '.tsx', '.vue', '.ts'):
            groups['web'].append(name)
        if ext in ('.sql', '.csv'):
            groups['data'].append(name)
    for domain, files in groups.items():
        if files or domain in config:
            if not Path(__file__).with_name('task_' + domain + '.py').is_file():
                record(domain, 'skip', 'adapter not installed; verification incomplete')
                continue
            module = importlib.import_module('task_' + domain)
            rows = module.run(root, files, config.get(domain, {}))
            if not rows:
                record(domain, 'skip', 'no applicable check')
            for row in rows:
                if row['status'] not in ('pass', 'warn', 'skip', 'fail'):
                    raise ValueError('unknown check status')
                record(domain + ': ' + row['name'], row['status'], row['detail'])
                if row['status'] == 'skip' and optional_skip(domain, row, config.get(domain, {})):
                    results[-1]['optional'] = True
            if domain == 'data':
                tables = config.get('data', {}).get('tables', {})
                covered = {str(Path(t['path'])) for t in tables.values()} if isinstance(tables, dict) and all(isinstance(t, dict) and isinstance(t.get('path'), str) for t in tables.values()) else set()
                missing = [p for p in files if p.lower().endswith('.csv') and p not in covered]
                if missing or not any(x['status'] != 'skip' for x in rows):
                    record('data scope', 'skip', 'no applicable contract: ' + ', '.join(missing))
    if command:
        result = subprocess.run(command, cwd=root, timeout=180, stdout=sys.stderr)
        record('test', 'fail' if result.returncode else 'pass', 'exit ' + str(result.returncode))
    return results


def run(args):
    start = time.monotonic()
    root = Path(git(args.repo, 'rev-parse', '--show-toplevel')).resolve()
    store = Path(git(root, 'rev-parse', '--absolute-git-dir'))
    path = store / 'sv-task.json'
    if args.cmd == 'begin':
        if args.strict or RISK.search(args.goal):
            return 1, dict(mode='strict', verdict='requires pre-change strict gates')
        if args.goal.casefold() == 'explore':
            return 0, dict(mode='explore', verdict='not verified')
        if not args.goal.strip() or git(root, 'status', '--porcelain'):
            raise ValueError('requires a goal and a clean worktree; use an isolated worktree')
        config = json.loads(args.config.read_text(encoding='utf8')) if args.config else {}
        if not isinstance(config, dict) or set(config) - {'data', 'web', 'airflow', 'test'}:
            raise ValueError('invalid task config')
        cmd = config.get('test')
        if cmd is not None and (not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd)):
            raise ValueError('test must be an argv array')
        state = dict(goal=args.goal, mode='standard', base=git(root, 'rev-parse', 'HEAD'), branch=git(root, 'rev-parse', '--abbrev-ref', 'HEAD'), local=args.local_checkpoints, started=time.time(), config=config, attempts=0)
        with path.open('x', encoding='utf8') as out:
            json.dump(state, out)
        return 0, dict(goal=args.goal, mode='standard', base=state['base'])
    state = json.loads(path.read_text(encoding='utf8'))
    if args.cmd == 'abandon':
        path.rename(store / ('sv-unverified-%s.json' % time.time_ns()))
        return 0, dict(verdict='archived unverified')
    if args.cmd == 'review':
        values = dict(bugs=args.bugs, false_alarms=args.false_alarms, tool_calls=args.tool_calls)
        if min(values.values()) < 0:
            raise ValueError('counts must be nonnegative')
        state['review'] = values
        save(path, state)
        return 0, values
    paths, digest, risk = inspect_tree(root, state)
    if risk or state['mode'] == 'strict':
        state['mode'] = 'strict'
        save(path, state)
        return 1, dict(mode='strict', paths=risk, verdict='stop; strict evidence required')
    if args.cmd == 'checkpoint':
        if not state['local'] or not paths or git(root, 'diff', '--name-only') or git(root, 'ls-files', '--others', '--exclude-standard'):
            raise ValueError('requires opt-in and fully staged local work')
        return 0, dict(mode='standard', verdict='checkpoint only')
    if args.cmd == 'finish':
        if state.get('verified') != digest:
            raise ValueError('verify the current tree first')
        path.rename(store / ('sv-card-%s.json' % time.time_ns()))
        return 0, dict(verdict='archived')
    config = state['config']
    command = config.get('test') or args.test
    state.pop('verified', None)
    state['attempts'] += 1
    save(path, state)
    results = checks(root, paths, config, command)
    if inspect_tree(root, state)[1] != digest:
        raise ValueError('worktree changed during tests; review and rerun')
    from checks import scanners
    scan = scanners.scan(str(root), state['base'], pre_hashes={})
    for kind in ('added', 'removed'):
        hits = scan[kind]['hits']
        if hits:
            results.append(dict(name='scan_' + kind, status='warn', detail=hits))
    statuses = {x['status'] for x in results if not x.get('optional')}
    verdict = 'incomplete'
    if 'fail' in statuses:
        verdict = 'fail'
    elif paths and command and statuses == {'pass'}:
        verdict = 'pass'
        state['verified'] = digest
    card = dict(goal=state['goal'], mode='standard', base=state['base'], paths=paths, acceptance=command, evidence=results, verdict=verdict, replay=[sys.executable, str(Path(__file__).with_name('run.py')), '--repo', str(root), 'verify'] + (['--test'] + command if command else []), attempts=state['attempts'], elapsed_ms=round((time.monotonic()-start)*1000), skipped=sum(x['status']=='skip' for x in results))
    task_ms = max(1, round((time.time()-state['started'])*1000))
    state['verification_ms'] = state.get('verification_ms', 0) + card['elapsed_ms']
    card['metrics'] = dict(task_ms=task_ms, verification_ms=state['verification_ms'], review=state.get('review'), verification_share=state['verification_ms']/task_ms)
    state['card'] = card
    save(path, state)
    return int(verdict != 'pass'), card


def main(args):
    try:
        code, output = run(args)
    except Exception as error:
        code, output = 2, dict(verdict='error', reason=str(error))
    print(json.dumps(output, ensure_ascii=True))
    return code
