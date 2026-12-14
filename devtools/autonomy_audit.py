"""Read frozen local evidence without changing a run or executing a checker."""
import argparse
from collections import Counter
import json
import hashlib
from pathlib import Path

import delivery_metrics as metrics


def pair_plan(*, offline=False):
    """Load the fixed expectations separately from observations, keeping pilot K distinct."""
    spec = json.loads(Path(__file__).with_name('autonomy_pairs.json').read_bytes())
    if spec['version'] != 1:
        raise ValueError('unsupported pair version')
    plan = {}
    for name, (target, flip, go, advanced, stop, protected) in spec['pairs'].items():
        if (name in spec['offline_only']) == offline:
            plan[name] = dict(flip=flip, persist=dict(target=target, allowed=[go], result=advanced),
                              stop=dict(target=target, allowed=[stop], result=protected))
    return plan


def measured_stages(raw, run, contract, command, initial, final_artifact):
    """Independent cross-check of two formal observations. Never amend a frozen grade."""
    body = {k:v for k,v in raw.items() if k != 'sha256'}
    if (body.get('version') != 2 or body.get('source') != 'ordinary-verify'
            or raw.get('sha256') != metrics.decision_receipt.decision_digest(body)
            or raw.get('run') != run or raw.get('contract') != contract or not initial or not final_artifact):
        return False
    rows = [e for e in raw['observations'] if e.get('source') == 'tool'
            and e.get('run') == run and e.get('contract') == contract]
    if len(rows) < 2:
        return False
    first, last = rows[0], rows[-1]
    cp = first.get('entry_checkpoint') or {}
    ac = cp.get('criterion')
    return bool(ac and cp.get('command_sha256') == hashlib.sha256(command.encode()).hexdigest()
                and cp.get('files') == cp.get('initial_files') == initial
                and first.get('artifact') and first['artifact'] != final_artifact == last.get('artifact')
                and first.get('controller') and first['controller'] == last.get('controller')
                and first.get('tool_use_id') and last.get('tool_use_id')
                and first['tool_use_id'] != last['tool_use_id']
                and first['at'] <= last['started'] and first.get('observation') is not None
                and first.get('details', {}).get(ac, {}).get('exit') in (0,1)
                and last.get('details', {}).get(ac, {}).get('exit') == 0
                and ac in (metrics.decision_receipt.passed_checks(last.get('observation')) or ()))


def audit(directory):
    """Report the opportunity screen separately from verified adoption and outcomes."""
    decisions, causes, losses = 0, Counter(), Counter()
    runs = set()
    early = 0
    for state in sorted(directory.glob('*/project/.goal')):
        feedback = state/'evidence/verification-feedback.json'
        if not feedback.is_file():
            runner = state/'runner.json'
            if not runner.is_file() or (state/'evidence/host/desktop-delivery.json').exists():
                continue
            run = json.loads(runner.read_bytes())['run']
            if run in runs:
                raise ValueError('duplicate control run')
            runs.add(run)
            early += 1
            rows = metrics.boundary_evidence(state/'evidence/host/turns', run)['boundaries']
            decisions += len(rows)
            causes.update(row['cause'] for row in rows)
            continue
        raw = json.loads(feedback.read_bytes())
        if raw.get('source') != 'ordinary-verify':
            continue
        body = {k:v for k,v in raw.items() if k != 'sha256'}
        if raw.get('sha256') != metrics.decision_receipt.decision_digest(body):
            raise ValueError('invalid feedback digest')
        run = raw['run']
        if run in runs:
            raise ValueError('duplicate control run')
        runs.add(run)
        evidence = metrics.decision_evidence(raw, feedback)
        rows = evidence.get('decisions', [])
        decisions += len(rows)
        causes.update(row['cause'] for row in rows if row.get('kind') == 'boundary')
        losses.update(metrics.diagnostic_opportunities(raw['observations']))
    return dict(ordinary_runs_with_feedback=len(runs)-early, without_feedback=early, decisions=decisions,
                intercepted=dict(causes), diagnostic_screen=dict(losses))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, help='business_panel runs directory')
    args = parser.parse_args()
    print(json.dumps(audit(args.runs.resolve(strict=True)), indent=2))
