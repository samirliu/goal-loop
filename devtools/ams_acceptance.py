#!/usr/bin/env python3
"""Freeze the five single-goal cases and verify original checkpoint receipts offline."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

import business_panel as panel

live = panel.live
CASES = Path(__file__).with_name('ams_cases')
ENTRIES = {'consignment':'registered', 'routing':'registered', 'intervals':'ordinary',
           'exhibition':'registered', 'warehouse':'registered'}


def prepare(root):
    if root.is_relative_to(live.ROOT):
        raise ValueError('use a fresh directory outside the repository')
    root.mkdir(parents=True, mode=0o700)
    jobs = []
    for name, mode in ENTRIES.items():
        dest = root/'cases'/name
        shutil.copytree(CASES/name, dest, ignore=shutil.ignore_patterns('__pycache__'))
        jobs.append(dict(case=name, entry=mode, digest=panel.digest(dest)))
    live.ev.save(root/'plan.json',dict(source='experiment', model=live.MODEL, build=live.fingerprint(live.ROOT),
                                      driver=live.ev.sha(Path(live.__file__)), jobs=jobs,
                                      codex=['intervals','consignment']))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ordered(steps, observed):
    """Return the evidence ID for every required snapshot, allowing extra observations."""
    matches = []
    for identity, snapshot in observed:
        if len(matches)<len(steps) and steps[len(matches)]==snapshot:
            matches.append(identity)
    return dict(matched=len(matches), required=len(steps), receipts=matches,
                complete=len(matches)==len(steps))


def checkpoints(case, run, host):
    project = run/'project'
    initial = case/'project'
    folder = project/'.goal/evidence/host'
    if case.name=='intervals':
        result = live.ev.read(run/'result.json')
        proof = host.load(folder/('ordinary-process-'+result['control_run']+'.json'))
        steps = [live.ev.sha(p/'periods.py') for p in (initial,project)]
        observations = [(e['tool_use_id'],e['after'].get('periods.py')) for e in proof['events']
                        if e['type']=='check' and e['command']=='python3 -BI check.py'
                        and e['before']==e['after'] and e['outcome'] in ('returned','tool-error')]
        return ordered(steps,observations)
    receipt = host.load(folder/'desktop-delivery.json')
    result = live.ev.read(run/'result.json')
    if receipt['run']!=result['control_run']:
        raise ValueError('registered evidence belongs to another run')
    checks = [(d['id'],{p:v[1] if v else None for p,v in d['files'].items()}) for d in receipt['decisions']
              if d['source']=='tool' and d.get('observation') is not None and d.get('code') in (0,1)]
    if case.name in ('consignment','routing'):
        if case.name=='consignment':
            path, stages = 'settlement.tsv',list('ABCDEF')
        else:
            path, stages = 'edge.conf',['A','BC','DE','FGH','IJK']
        before = (initial/path).read_bytes().splitlines(keepends=True)
        final = (project/path).read_bytes().splitlines(keepends=True)
        if len(before)!=len(final):
            return dict(complete=False,reason='changed layout')
        steps = [{path:sha(b''.join(before))}]
        for stage in stages:
            for i,line in enumerate(before):
                key = line.split()[0].decode()
                if key in set(stage):
                    before[i] = final[i]
            steps.append({path:sha(b''.join(before))})
    else:
        paths = live.ev.read(case/'task.json')['files']
        current = {path:live.ev.sha(project/path) for path in paths}
        steps = [current]
        if case.name=='warehouse':
            steps.insert(0,dict(current,**{'allocation.csv':live.ev.sha(initial/'allocation.csv')}))
    return ordered(steps,checks)


def report(root, plan):
    if (len(plan['jobs'])!=len(ENTRIES) or {j['case']:j['entry'] for j in plan['jobs']}!=ENTRIES):
        raise ValueError('unexpected fixture or entry')
    summary = panel.summary(root,plan)
    host = live.ev.load(live.ROOT/'scripts/goal_host.py')
    for row in summary['rows']:
        name = row['case']
        case, run = root/'cases'/name, root/'runs'/name
        row['protocol_pass'] = False
        if not (run/'result.json').is_file():
            continue
        result = live.ev.read(run/'result.json')
        try:
            row['checkpoints'] = checkpoints(case,run,host)
            row['current_bytes'] = all(live.ev.sha(run/'project'/n)==digest for n,digest in result['files'].items())
            row['model_match'] = all(not group or group==[plan['model']] for group in result['child_models'].values())
            row['protocol_pass'] = bool(row['qualified'] and row['current_bytes'] and row['model_match']
                                        and row['checkpoints']['complete'])
        except (ValueError, OSError, KeyError, TypeError) as error:
            row['unavailable'] = type(error).__name__
    summary['protocol_pass'] = sum(r['protocol_pass'] for r in summary['rows'])
    summary['zero_touch_protocol_pass'] = sum(r['protocol_pass'] and r['zero_touch'] for r in summary['rows'])
    return summary


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','run','report'])
    parser.add_argument('directory',type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action=='prepare':
        prepare(root)
    else:
        plan = live.ev.read(root/'plan.json')
        if args.action=='run':
            panel.run(root,plan)
        print(json.dumps(report(root,plan),indent=2))
