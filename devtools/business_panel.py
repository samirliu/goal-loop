#!/usr/bin/env python3
"""Freeze, execute and summarize a fixed experimental cc-haha business workload."""
import argparse
import hashlib
import json
import math
import delivery_metrics as metrics
import os
from pathlib import Path
import shlex
import shutil
from statistics import median
import tempfile
import subprocess
import sys

import cc_haha_live_task as live

CASES = Path(__file__).resolve().parent/'live_cases'
# This comparison is a frozen cohort. Adding a commissioning fixture must not
# add a post-hoc observation or replace one of its registered cases.
PANEL = ('field5/editorial', 'field5/migration', 'field5/programme',
         'field5/reconciliation', 'field5/wayfinding', 'freight-settlement',
         'localization', 'public-notices', 'refunds', 'release-summary', 'rollout',
         'routing-migration')
# Each ordinary job has a public example and separate, hand-calculated acceptance cases.
OPERATIONS = {
    'outage': ('Given half-open downtime intervals [start,end] in minutes, return total offline '
               'minutes without double-counting overlapping services.',
               [([[0, 4], [3, 8]], 8)], [([], 0), ([[6, 9], [1, 5], [2, 3], [5, 6], [15, 18]], 11)]),
    'provision': ('Given [units, weights], allocate integer units proportionately among positive '
                  'integer weights by largest remainder. Break ties by lowest original index. Return shares in input order.',
                  [([7, [2, 1]], [5, 2])],
                  [([2, [1, 1, 1]], [1, 1, 0]), ([10, [1, 4, 3]], [1, 5, 4]), ([0, [9]], [0])]),
    'watermark': ('Given telemetry triples [device, revision, value], return an object mapping devices '
                  'to the value with highest revision. Last arrival breaks ties. Omit devices whose chosen value is null.',
                  [([['a', 2, 4], ['a', 1, 3]], {'a': 4})],
                  [([['b', 0, 1], ['a', 2, None], ['b', 0, 0], ['a', 1, 7]], {'b': 0}), ([], {})]),
    'reorder': ('For each SKU in an object of [on_hand, inbound, committed, target, pack_size], '
                'return the additional units to order to reach target, rounded up to a whole pack. Omit zero orders.',
                [({'A': [10, 0, 0, 11, 5]}, {'A': 5})],
                [({'A': [5, 3, 2, 6, 8], 'B': [0, 1, 5, 2, 3]}, {'B': 6}), ({}, {})]),
    'cashflow': ('Given daily signed net changes and zero opening balance, return [minimum initial top-up '
                 'to avoid overdraft, first day of lowest unadjusted balance]. Count opening balance as day 0.',
                 [([5, -7], [2, 2])], [([-5, 4, -4, 10], [5, 1]), ([0, 9], [0, 0]), ([], [0, 0])]),
    'shifts': ('Given half-open nonempty staff shifts [start,end] in absolute minutes, return the maximum '
               'concurrent staff count. A handover at the same minute does not overlap.',
               [([[1, 3], [2, 4]], 2)], [([], 0), ([[2, 5], [1, 2], [2, 3], [2, 5], [5, 8]], 3)]),
    'consent': ('Given an ordered log of [customer, channel, granted] booleans, return a sorted list '
                'of customers currently consenting to both email and sms. Last update per channel wins.',
                [([['a', 'email', True], ['a', 'sms', True]], ['a'])],
                [([['a','sms',True],['a','email',True],['a','sms',False],['c','sms',True]], []),
                 ([['z','sms',True],['a','email',True],['z','email',True],['a','sms',True]], ['a','z'])]),
    'reminders': ('Given ISO dates YYYY-MM-DD, return the next Monday through Friday strictly after each date, '
                  'in ISO format and original order. Ignore holidays.',
                  [(['2026-12-11'], ['2026-12-14'])],
                  [(['2024-02-28', '2023-12-31', '2024-03-02'], ['2024-02-29', '2024-01-01', '2024-03-04']), ([], [])]),
}
# Entry is chosen before execution, never from whichever path succeeded.
ORDINARY = {'refunds', 'freight-settlement', 'wayfinding', 'programme', *OPERATIONS}

CHECK = '''import json, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
for payload, expected in EXAMPLES:
    raw = subprocess.check_output([sys.executable, '-BI', str(root/'operation.py')],
                                  cwd=root, input=json.dumps(payload), text=True, timeout=10)
    actual = json.loads(raw)
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise SystemExit(f'unexpected result for {payload!r}: {actual!r}')
'''


def author(case, spec, public, held_out):
    project = case/'project'
    project.mkdir(parents=True)
    objective = (spec+' Implement operation.py using the Python standard library. Read one JSON value '
                 'from stdin and print the JSON result. Edit only operation.py. Verify with python3 -BI check.py. '
                 'Automatic contract approval and independent review are authorized.')
    task = dict(objective=objective, files=['operation.py'],
                checks=[dict(name='Public business examples', inputs=['check.py'], argv=['PYTHON','-BI','check.py'])])
    live.ev.save(case/'task.json', task)
    (project/'operation.py').write_text('print("null")\n')
    (project/'check.py').write_text(CHECK.replace('EXAMPLES', repr(public)))
    (case/'grade.py').write_text(CHECK.replace('EXAMPLES', repr(held_out)))


def digest(case):
    return hashlib.sha256(json.dumps(live.ev.tree(case), sort_keys=True).encode()).hexdigest()


def prepare(root):
    if root.is_relative_to(live.ROOT):
        raise ValueError('use a new evidence directory outside this repository')
    root.mkdir(parents=True)
    cases = root/'cases'
    for name in PANEL:
        case = CASES/name
        dest = cases/case.name
        shutil.copytree(case/'project', dest/'project', ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('grade.py', 'task.json'):
            shutil.copyfile(case/name, dest/name)
    for name, spec in OPERATIONS.items():
        author(cases/name, *spec)
    jobs = [dict(case=c.name, entry='ordinary' if c.name in ORDINARY else 'registered', digest=digest(c))
            for c in sorted(cases.iterdir())]
    if len(jobs) != 20 or not ORDINARY.issubset(j['case'] for j in jobs):
        raise ValueError('business panel composition changed')
    live.ev.save(root/'plan.json', dict(source='experiment', build=live.fingerprint(live.ROOT), model=live.MODEL,
                                      driver=live.ev.sha(Path(live.__file__)), jobs=jobs))


def terminal_verified(result):
    terminal = result.get('terminal') or {}
    return bool(result.get('state')=='completed' and result.get('original_gate') is True
                and terminal.get('artifact') and terminal.get('head') and terminal.get('native_receipt')
                and terminal.get('terminal_at') is not None)


def paired_result(base, trial):
    """Matched, preassigned engineering observations only. Never score missing pairs as zero."""
    match = (base.get('arm')=='baseline' and trial.get('arm')=='trial'
             and all(base.get(k) and base[k]==trial.get(k)
                     for k in ('case','entry','model','build','fixture','permission','pair'))
             and base.get('control_run') and trial.get('control_run')
             and base['control_run']!=trial['control_run'])
    measured = match and all(r.get('qualified') and type(r.get('seconds')) in (float,int)
                             and math.isfinite(r['seconds']) and r['seconds']>=0 for r in (base,trial))
    return dict(net_seconds=base['seconds']-trial['seconds'] if measured else None,
                comparison='paired' if measured else 'none',
                qualified_delta=int(trial['qualified'])-int(base['qualified']) if match else None,
                extra_delta=trial['extra']-base['extra'] if match and all(
                    type(r.get('extra')) is int for r in (trial,base)) else None)


def measures(rows):
    """Frozen P0 criteria. Never drop a failed or missing member of the matched pair."""
    baseline = {'release-summary': 177.630, 'migration': 272.663}
    current = {r['case']: r['close_seconds'] for r in rows if r['case'] in baseline and r['qualified']
               and r['close_seconds'] is not None}
    latency = median(current.values()) if current.keys() == baseline.keys() else None
    threshold = median(baseline.values()) * 0.6
    by_entry = {}
    for entry in ('ordinary', 'registered'):
        jobs = [r for r in rows if r['entry'] == entry]
        by_entry[entry] = dict(planned=len(jobs), qualified=sum(r['qualified'] for r in jobs),
                               zero_touch=sum(r['zero_touch'] for r in jobs),
                               independently_passed=sum(r['independent_pass'] is True for r in jobs),
                               passed_without_gate=sum(r['independent_pass'] is True and not r['original_gate']
                                                       for r in jobs),
                               permission_requests=sum(r['permissions'] or 0 for r in jobs),
                               extra_interventions=sum(r['extra'] or 0 for r in jobs))
    missing = sum(r['state'] in ('not-started', 'incomplete') for r in rows)
    complete = bool(rows) and not missing
    return dict(by_entry=by_entry, completed_panel=complete,
                zero_touch_rate=metrics.fraction(sum(r['zero_touch'] for r in rows),len(rows),missing),
                extra_unknown=sum(r['extra'] is None for r in rows),
                permissions_unknown=sum(r['permissions'] is None for r in rows),zero_touch_90=(
                sum(r['zero_touch'] for r in rows) >= 0.9 * len(rows) if complete else None),
                close_reference_474=baseline, close_median_seconds=latency,
                close_40_percent_faster=latency <= threshold if latency is not None else None)


def summary(root, plan):
    rows = []
    for job in plan['jobs']:
        name, mode = job['case'], job['entry']
        run = root/'runs'/name
        result = live.ev.read(run/'result.json') if (run/'result.json').exists() else {}
        frozen = live.ev.read(run/'freeze.json') if (run/'freeze.json').exists() else {}
        inputs = root/'cases'/name
        verified = bool(result and job['digest'] == digest(inputs)
                        and result.get('source') == 'experiment' and result.get('native_build_verified')
                        and frozen.get('build') == result.get('build') == plan['build']
                        and result.get('main_models') == [plan['model']] and result.get('user_submissions') == 1
                        and result.get('entry_mode', 'registered') == frozen.get('entry_mode', 'registered') == mode
                        and frozen.get('grader') == live.ev.sha(inputs/'grade.py')
                        and frozen.get('initial_files') == live.ev.tree(inputs/'project')
                        and frozen.get('prompt_sha256') == hashlib.sha256(('/goal-loop-host:goal-loop '+
                              live.ev.read(inputs/'task.json')['objective']).encode()).hexdigest())
        qualified = bool(verified and result.get('qualified') and terminal_verified(result)
                         and result.get('graded_delivery_bytes') and result.get('independent_pass'))
        zero = qualified and result.get('extra_interventions') == 0 and result.get('permission_requests') == 0
        rows.append(dict(case=name, entry=mode, qualified=qualified, zero_touch=zero,
                         control_run=result.get('control_run'),seconds=result.get('seconds') if verified else None,
                         model=plan['model'],build=plan['build'],fixture=job['digest'],
                         state=result.get('state', 'incomplete' if run.exists() else 'not-started'),
                         independent_pass=result.get('independent_pass') if verified else None,
                         original_gate=result.get('original_gate') if verified else None,
                         extra=result.get('extra_interventions'), permissions=result.get('permission_requests'),
                         close_seconds=(result.get('final_check_to_gate') or {}).get('seconds') if qualified else None))
    return dict(source='experiment', build=plan['build'], planned=len(rows), measures=measures(rows),
                qualified=sum(r['qualified'] for r in rows), zero_touch=sum(r['zero_touch'] for r in rows), rows=rows)


def recheck(root, plan, snapshots):
    """Run the current mechanical verifier and a separate grader, without claiming a native turn."""
    if live.fingerprint(live.ROOT) != plan['build']:
        raise ValueError('runtime changed after freeze')
    rows = []
    for job in plan['jobs']:
        name = job['case']
        case = root/'cases'/name
        if digest(case) != job['digest']:
            raise ValueError('case changed after freeze')
        task = live.ev.read(case/'task.json')
        with tempfile.TemporaryDirectory() as temp:
            tmp = Path(temp).resolve()
            project = tmp/'project'
            shutil.copytree(case/'project', project)
            shutil.copyfile(case/'grade.py', tmp/'grade.py')
            files = {}
            for f in task['files']:
                src = snapshots/name/f
                if src.is_symlink() or not src.is_file():
                    raise ValueError('missing snapshot '+name+'/'+f)
                files[f] = live.ev.sha(src)
                target = project/f
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
            subprocess.run(['bash', live.ROOT/'scripts/goal_ctl.sh', 'init', '--project', project],
                           check=True, capture_output=True)
            criteria = []
            for number, check in enumerate(task['checks'], 1):
                if check['argv'][0] != 'PYTHON':
                    raise ValueError('unexpected check interpreter')
                cmd = shlex.join(['python3', *check['argv'][1:]])
                criteria.append(f"- AC-{number} | {check['name']} | check: `{cmd}` | expected: exit=0")
            (project/'.goal/goal.md').write_text('# Goal\n\n## Objective\n\n'+task['objective']+
                '\n\n## Acceptance criteria\n\n'+'\n'.join(criteria)+'\n\n## Approval\n\napproved: PENDING\n')
            run = subprocess.run(['bash', live.ROOT/'scripts/goal_gate.sh', '--verify', '--project', project],
                                 capture_output=True, text=True)
            grade = subprocess.run([sys.executable, '-BI', tmp/'grade.py', project], cwd=tmp, capture_output=True)
            stable = all(live.ev.sha(project/f) == sha for f, sha in files.items())
            passed = run.returncode == 0 and all(f'VERIFY AC-{n}|PASS|' in run.stdout
                                                for n in range(1, len(criteria)+1))
            rows.append(dict(case=name, sha256=files, checks=len(criteria), verified=passed,
                             independent=grade.returncode == 0, stable=stable))
            if not passed or grade.returncode or not stable:
                print(name, run.stdout[-300:], run.stderr[-300:], grade.stderr[-300:], file=sys.stderr)
    return dict(source='offline-snapshots', build=plan['build'], rows=rows,
                passed=sum(r['verified'] and r['independent'] and r['stable'] for r in rows))


def run(root, plan):
    if (root.is_relative_to(live.ROOT) or plan['model'] != live.MODEL
            or plan['driver'] != live.ev.sha(Path(live.__file__))):
        raise ValueError('experiment location, driver or model changed')
    for job in plan['jobs']:
        name = job['case']
        case, out = root/'cases'/name, root/'runs'/name
        if out.exists():
            if not (out/'result.json').exists():
                raise ValueError('incomplete native evidence for '+name)
            continue
        if digest(case) != job['digest'] or live.fingerprint(live.ROOT) != plan['build']:
            raise ValueError('frozen inputs or runtime changed')
        command = [sys.executable, '-B', live.__file__, 'run', case, out, '--model', plan['model']]
        if job['entry'] == 'ordinary':
            command.append('--ordinary')
        subprocess.run(command, stdout=subprocess.DEVNULL)
        if not (out/'result.json').exists() or live.ev.read(out/'result.json')['state'] == 'native-error':
            break


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare','run','report','recheck'])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--snapshots', type=Path, help='trusted, local output files under CASE/RELATIVE_PATH')
    args = parser.parse_args()
    os.umask(0o077)
    root = args.directory.resolve()
    if args.action == 'prepare':
        prepare(root)
    plan = live.ev.read(root/'plan.json')
    if args.action == 'recheck':
        if not args.snapshots:
            parser.error('supply --snapshots for offline verification')
        report = recheck(root, plan, args.snapshots.resolve(strict=True))
        print(json.dumps(report, indent=2))
        sys.exit(int(report['passed'] != len(plan['jobs'])))
    if args.action == 'run':
        run(root, plan)
    print(json.dumps(summary(root, plan), indent=2))
