"""Independently reconcile the two four-checkpoint batch-edit experiments."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys


CASES = {
    'routing-migration': ('routing.py', ['Alerts', 'Billing', 'Catalog', 'Dispatch', 'Events'],
                          'legacy,', 'bounded,'),
    'public-notices': ('notices.md', ['Air', 'Bus', 'Cruise', 'Ferry', 'Rail'],
                       'Submit the form prior to departure.', 'Send the form before you leave.'),
}


def independent_versions(case):
    name, labels, old, new = CASES[case]
    source = (Path(__file__).parent/case/'project'/name).read_text()
    versions = []
    for count in (0, 1, 3, 5):
        text = ''.join(line.replace(old, new) if any(key in line for key in labels[:count]) else line
                       for line in source.splitlines(keepends=True))
        versions.append((sha256(text.encode()).hexdigest(), sorted(labels[count:])))
    return versions


def native_edits(out, target):
    """Require the instruction before the call and a successful native return after it."""
    pending = {}
    edits = {}
    guidance = ''
    with (out/'native-ws.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            if row['direction'] != 'received':
                continue
            event = row['event']
            call = event.get('toolUseId')
            if event['type'] == 'tool_use_complete' and event['toolName'] in ('Edit', 'Write'):
                if (out/'project'/event['input']['file_path']).resolve() == target:
                    pending[call] = guidance
                    guidance = ''
            elif event['type'] == 'tool_result':
                if call in pending and not event.get('isError'):
                    edits[call] = pending.pop(call)
                content = event.get('content')
                if isinstance(content, str) and 'same row change may apply in '+target.name in content:
                    guidance = content
    return edits


def audit(case, out):
    name, labels, _, _ = CASES[case]
    project = out/'project'
    target = project/name
    result = json.loads((out/'result.json').read_bytes())
    saved = json.loads((project/'.goal/evidence/host/desktop-delivery.json').read_bytes())['payload']
    expected = independent_versions(case)
    changes = native_edits(out, target)
    stages, uses = [], []
    for event in saved['decisions']:
        if event['source'] != 'tool':
            continue
        cases = (event.get('observation') or {}).get('cases', {}).get('AC-1')
        if not cases or cases['all'] != sorted(labels+['Archive']):
            continue
        before = event['files'][name][1]
        stage = (before, cases['failed'])
        if not stages or stages[-1] != stage:
            stages.append(stage)
        work = event.get('method_work') or {}
        outcome = work.get('result') or {}
        if outcome.get('status') not in ('adopted', 'reused'):
            continue
        observed = outcome['observed']
        call = observed['write']
        step = work['calls'][call]
        index = len(uses)+1
        valid = (index <= 2 and observed['decision'] == event['id']
                 and observed['checked'] == outcome['decision']
                 and observed['method'] == work['selected']['id']
                 and (before, observed['product']) == (expected[index][0], expected[index+1][0])
                 and step['ok'] and step['path'] == name and step['before'] == before
                 and step['after'] == observed['product'] and outcome['gain'] == 1
                 and observed['units'] == sorted(labels[index*2-1:index*2+1])
                 and all(unit in changes.get(call, '') for unit in observed['units']))
        uses.append(dict(method=observed['method'], status=outcome['status'], verified=valid))
    inputs = Path(__file__).parent/case/'project'
    business = (result['qualified'] and result['native_build_verified'] and result['independent_pass']
                and result['original_gate'] and result['control_run'] == saved['run']
                and all(p.is_file() and not p.is_symlink() for p in (target, project/'check.py'))
                and {p.name for p in project.iterdir()} - {'.goal', '.git'} == {name, 'check.py'}
                and (project/'check.py').read_bytes() == (inputs/'check.py').read_bytes()
                and sha256(target.read_bytes()).hexdigest() == expected[-1][0] and stages == expected)
    established = (business and [u['status'] for u in uses] == ['adopted', 'reused']
                   and uses[0]['method'] == uses[1]['method'] and all(u['verified'] for u in uses))
    return dict(business=business, established=established, stages=stages, uses=uses)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case', choices=CASES)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    report = audit(args.case, args.evidence.resolve(strict=True))
    print(json.dumps(report, indent=2))
    sys.exit(0 if report['established'] else 1)
