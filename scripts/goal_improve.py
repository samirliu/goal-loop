#!/usr/bin/env python3
"""Bound recursive execution-policy improvement to one existing goal run.

The host agent writes candidates. goal_evolve remains the experiment/selection
authority; its reports and existing runtime spans supply history and usage.
This module never rewrites the installed skill, grader or goal acceptance.
"""
import argparse
import contextlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shlex
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location('improve_'+name, HERE/(name+'.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


crew, trace = module('goal_crew'), module('goal_trace')
host = module('goal_host')
engine, budget = crew.evolution(), crew.budget
require = crew.require
CAMPAIGN = 'improvement-campaign.json'
CONFIG = '.goal/proposals/improvement.json'
ALLOCATION = '.goal/evidence/improvement-allocation.json'
DECISIONS = (('.goal/evidence/verification-feedback.json', 'observations'),
             ('.goal/evidence/host/desktop-delivery.json', 'decisions'))


def path(root, name, *, proposals=False, exists=True):
    require(isinstance(name, str) and name and not Path(name).is_absolute()
            and all(p not in ('', '.', '..') for p in name.split('/')) and '\\' not in name,
            'improvement paths must be project-relative')
    target = root
    for part in name.split('/'):
        target = target/part
        require(not target.is_symlink(), 'symlink improvement path refused')
    if proposals:
        require(len(Path(name).parts) > 2 and Path(name).parts[:2] == ('.goal', 'proposals'),
                'improvement state/protocol must be under .goal/proposals')
    if exists:
        require(target.exists(), 'missing improvement input: '+name)
    return target


def config(root, inputs=True):
    source = path(root, CONFIG)
    value = json.loads(source.read_bytes())
    fields = {'version', 'scope', 'consumer', 'state', 'protocol', 'max_attempts', 'reserve_fraction',
              'intent', 'trigger', 'hypothesis'}
    require(isinstance(value, dict) and fields - {'reserve_fraction'} <= value.keys() <= fields | {'local_trial'} and type(value['version']) is int
            and value['version'] == 1, 'invalid improvement declaration')
    require(value['consumer'] in ('tool', 'routing', 'proposer') and (not inputs or value['intent'] in ('improve', 'monitor')),
            'invalid improvement consumer/intent')
    require(type(value['max_attempts']) is int and 1 <= value['max_attempts'] <= 100,
            'max_attempts must be between 1 and 100')
    fraction = value.setdefault('reserve_fraction', None)
    require(fraction is None or type(fraction) in (int, float) and math.isfinite(fraction) and 0 < fraction < 1, 'reserve_fraction must be between zero and one')
    require(all(isinstance(value[k], str) and value[k].strip() for k in (('scope', 'hypothesis') if inputs else ('scope',))),
            'scope and hypothesis require actual observations')
    if 'local_trial' in value:
        plan = value['local_trial']
        require(value['consumer'] == 'tool' and isinstance(plan, dict) and plan.keys() == {'baseline', 'criterion', 'files'}
                and isinstance(plan['baseline'], str) and plan['baseline'].isalnum()
                and isinstance(plan['criterion'], str) and plan['criterion'].startswith('AC-')
                and plan['criterion'][3:].isdigit() and isinstance(plan['files'], list) and plan['files']
                and all(isinstance(name, str) and crew.safe_file(name) and Path(name).parts[0] not in ('.git', '.goal')
                        for name in plan['files']), 'invalid local diagnostic trial')
    state = path(root, value['state'], proposals=True, exists=False)
    if not inputs:
        return value, state, None
    protocol = path(root, value['protocol'], proposals=True)
    require(not protocol.is_relative_to(state), 'keep experiment inputs outside the policy state directory')
    trigger = value['trigger']
    require(isinstance(trigger, dict) and set(trigger) == {'artifact', 'sha256', 'observation'}
            and isinstance(trigger['observation'], str) and trigger['observation'].strip(), 'invalid improvement trigger')
    evidence = path(root, trigger['artifact'])
    require(evidence.is_file() and engine.digest(evidence.read_bytes()) == trigger['sha256'],
            'improvement trigger evidence changed')
    return value, state, protocol


def binding(root, ledger_fd=None):
    with crew.read_ledger(root, ledger_fd=ledger_fd) as (state, _):
        require((state/'runner.json').is_file(), 'improvement requires an existing host run')
        runner = budget.runner_data((state/'runner.json').read_bytes())
        sessions = [host.load(p) for p in sorted((state/'evidence/host').glob('session-*.json'))]
        require(any(r.get('active') and r.get('run') == runner['run'] and r.get('project') == str(root) for r in sessions),
                'goal host session ended or missing; no recursive work')
        cap, expired = budget.gate_limit(state, settlement=False)
        value = dict(project=str(root), run=runner['run'], boot=budget.boot_identity(),
            contract=engine.digest((state/'goal.md').read_bytes()),
            checks=engine.digest((state/'check_freeze').read_bytes()),
            kernel={p.name:engine.digest(p.read_bytes()) for p in sorted(HERE.iterdir())
                    if p.is_file() and p.suffix in ('.py', '.sh', '.awk')})
    return value, cap, expired


def oracle(protocol, programs, phases):
    return dict(version=protocol['version'], grader=engine.digest(engine.program_bytes(programs['grader'])),
        entry=protocol.get('entry'),
        calibration=engine.digest(engine.encode([(kind, index, engine.digest(output), engine.digest(expected))
                                               for kind, index, output, expected in phases['calibration']])),
        minimum_cost_gain=protocol['minimum_cost_gain'], quality_tolerance=protocol['quality_tolerance'])


def declaration(value):
    return {k:value[k] for k in ('scope', 'consumer', 'state', 'max_attempts', 'reserve_fraction', 'local_trial') if k in value}


def campaign(state):
    record = json.loads(engine.optional_bytes(state/CAMPAIGN))
    require(isinstance(record, dict) and set(record) == {'payload', 'sha256'}
            and engine.digest(engine.encode(record['payload'])) == record['sha256'], 'improvement campaign checksum mismatch')
    return record['payload'], record['sha256']


def allocation(root, state, identity=None):
    source = path(root, ALLOCATION, exists=False)
    if not source.exists():
        return None
    row = json.loads(engine.optional_bytes(source))
    require(isinstance(row, dict) and set(row) == {'payload', 'sha256'}
            and row['sha256'] == engine.digest(engine.encode(row['payload'])), 'improvement allocation checksum mismatch')
    require(row['payload']['state'] == str(state.relative_to(root))
            and (identity is None or row['payload']['campaign'] == identity),
            'goal improvement allocation is fixed; do not fork state to reset attempts or testing history')
    return row['payload']


def reports(state, record, identity, ignore=None):
    found = []
    for run, checksum in record['ancestors'].items():
        require(engine.digest(engine.optional_bytes(state/run/'report.json') or b'') == checksum,
                'ancestor experiment report changed or missing')
    for source in sorted(state.glob('*/report.json')):
        run = source.parent.name
        require(engine.hash_identity(run, 32), 'unknown improvement run directory')
        if run == ignore:
            continue
        raw = source.read_bytes()
        if run in record['ancestors']:
            continue
        report = json.loads(raw)
        require(report.get('run') == run and report.get('improvement', {}).get('campaign') == identity,
                'policy state contains an unattributed experiment; retain its evidence and inspect before continuing')
        found.append(report)
    found.sort(key=lambda r:r['improvement']['attempt'])
    require([r['improvement']['attempt'] for r in found] == list(range(1, len(found)+1)),
            'improvement attempt history is not contiguous')
    return found


def uses(root, state, selected):
    if not selected or not selected['policy']:
        return []
    if 'local_trial' in campaign(state)[0]['declaration']:
        return adopted_uses(root, state, selected)
    prefix = ['improvement-consume', str(state.relative_to(root)), selected['policy'], selected.get('qualification')]
    found = [r['id'] for r in trace.records(root) if r['label'] == 'improvement-consume'
            and r['state'] == 'complete' and r['result'] == 0 and r['command'][:4] == prefix
            and r['contract_sha256'] == trace.file_hash(root/'.goal/goal.md')]
    for source in sorted((root/'.goal/evidence/crew').glob('*.json')):
        wave = crew.load(source)
        policy = wave.get('policy') or {}
        if (policy.get('state') == str(state) and policy.get('selection') == selected
                and wave['finished'] is not None and wave['quality']
                and any(j['adopted'] is not None for j in wave['jobs'].values())):
            found.append('crew:'+wave['id'])
    return found


def adopted_uses(root, state, selected):
    record, identity = campaign(state)
    for name, collection in DECISIONS:
        source = root/name
        if not source.is_file():
            continue
        raw = json.loads(source.read_bytes())
        if collection == 'decisions':
            raw = host.load(source)
        elif raw.get('sha256') != crew.store._hash(crew.store._encode({k:v for k,v in raw.items() if k != 'sha256'})):
            continue
        if raw.get('run') != record['binding']['run']:
            continue
        matches = [row for row in raw[collection] if (trial := row.get('local_trial'))
                   and trial['campaign'] == identity and trial['selection'] == selected
                   and trial.get('result')]
        if matches and matches[-1]['local_trial']['result']['status'] == 'adopted':
            return [matches[-1]['id']]
    return []


def diagnostic_input(event, criterion):
    """Stable input shared by qualification and both live check entrypoints."""
    return engine.encode(dict(criterion=criterion, checks=event['checks'],
                              observation=event['observation'], details=event.get('details', {}).get(criterion)))


def same_decision_owner(left, right):
    def identity(row):
        before = row.get('before') or {}
        return (row.get('controller'), row.get('generation'), row.get('contract', before.get('contract')),
                row.get('run', before.get('control_run')))
    return identity(left) == identity(right)


def product(event):
    return event.get('artifact') or event.get('files')


def pending_trial(rows):
    pending = [row for row in rows if row.get('local_trial') and 'result' not in row['local_trial']]
    return pending[0] if len(pending) == 1 else None


def returned_diagnostic(origin):
    trial = origin['local_trial']
    delivery = trial.get('delivery') or {}
    route = origin.get('execution_route') or {}
    fb = module('goal_feedback')
    return (origin.get('tool_use_id') and delivery.get('call') == origin['tool_use_id']
            and delivery.get('decision') == origin['id'] and fb.permits(route, 'diagnose')
            and route.get('diagnostic_id') == trial['selection']['policy']
            and fb.diagnostic_matches(trial, route.get('target'), route['expected_observation'].get('case'), origin)
            and delivery.get('instruction') == fb.decision_digest(origin.get('guidance'))
            and delivery.get('binding') == fb.decision_digest([trial['selection'],trial['action'],trial['before_sha256']]))


def close_trial(rows, owner, terminal):
    origin = pending_trial(rows)
    if origin and same_decision_owner(origin, owner):
        trial = origin['local_trial']
        trial['result'] = dict(status='unproven' if trial.get('read') else 'unused',
                               reason='goal-ended', terminal=terminal, repeated_checks=len(trial['repeats']),
                               elapsed=max(0, terminal.get('at', time.time())-origin['at']))


def file_version(root, relative):
    source = path(root, relative)
    require(Path(relative).parts[0] not in ('.goal', '.git') and source.is_file(), 'expected a project file')
    return engine.digest(source.read_bytes())


def settle_trial(root, origin, event):
    trial = origin['local_trial']
    if not same_decision_owner(origin, event):
        end_unproven(origin, event, 'controller-changed')
        return
    if event['checks'] != origin['checks'] or event.get('selection') != origin.get('selection') or event.get('evidence'):
        return
    if event.get('predecessor') != (trial['repeats'] or [origin['id']])[-1]:
        end_unproven(origin, event, 'unresolved-predecessor')
        return
    if not returned_diagnostic(origin):
        end_unproven(origin, event, 'missing-return')
        return
    observed = event['observation']
    if observed is None or 'external_pending' in event:
        end_unproven(origin, event, 'incomplete-verification')
        return
    fb = module('goal_feedback')
    passed = fb.passed_checks
    criterion = trial['criterion']
    before_pass = set(passed(origin['observation']))
    after_pass = set(passed(observed))
    before_cases, after_cases = fb.case_results(origin['observation']), fb.case_results(observed)
    if (fb.measurement_scope(origin['observation']) != fb.measurement_scope(observed)
            or any(key not in after_cases or suite['all'] != after_cases[key]['all']
                   for key, suite in before_cases.items())):
        end_unproven(origin, event, 'changed-measurement')
        return
    lost = any(set(after_cases[key]['failed']) - set(suite['failed']) for key, suite in before_cases.items())
    same_product = product(origin) == product(event)
    if (not lost and same_product and diagnostic_input(origin, criterion) == diagnostic_input(event, criterion)):
        trial['repeats'].append(event['id'])
        return
    if any(write['path'] not in trial['files'] for write in trial.get('writes', [])):
        end_unproven(origin, event, 'write-outside-trial-scope')
        return
    used = None
    read = trial.get('read')
    expected = trial['action'].get('repair', {})
    if read and read['path'] != expected.get('path'):
        try:
            if file_version(root, read['path']) != read['sha256']:
                end_unproven(origin, event, 'diagnostic-input-changed')
                return
        except (OSError, ValueError):
            end_unproven(origin, event, 'diagnostic-input-unavailable')
            return
    for write in reversed(trial.get('writes', [])):
        if write['path'] != expected.get('path') or write['sha256'] != expected.get('sha256'):
            continue
        try:
            files = event.get('files')
            version = (files.get(write['path']) or [None, None])[1] if files is not None else file_version(root, write['path'])
            if version == write['sha256']:
                used = write
                break
        except (OSError, ValueError):
            continue
    if read and not used and trial.get('writes') and not same_product:
        status = 'unused'
    elif not read or not used or same_product:
        status = 'unused' if not read else 'unproven'
    elif criterion not in after_pass or not before_pass <= after_pass or lost:
        status = 'reverted'
    elif trial['repeats']:
        status = 'no-gain'
    else:
        status = 'adopted'
    trial['result'] = dict(status=status, decision=event['id'], before_sha256=event['before_sha256'],
                           product=product(event), passed=sorted(after_pass), used=used,
                           repeated_checks=len(trial['repeats']), elapsed=max(0, event['at']-origin['at']))


def end_unproven(origin, event, reason):
    origin['local_trial']['result'] = dict(status='unproven', decision=event['id'], reason=reason,
        repeated_checks=len(origin['local_trial']['repeats']), elapsed=max(0, event['at']-origin['at']))


@contextlib.contextmanager
def trial_archive(root, trial):
    directory = None
    try:
        value, state, _ = config(root, inputs=False)
        record, identity = campaign(state)
        current = value['intent'] == 'improve' and declaration(value) == record['declaration'] and identity == trial['campaign']
        if current:
            directory = engine.policy_lock(state, False)
            engine.require_settled(state)
            current = engine.enabled_policy(state) == trial['archive_head']
            if current:
                engine.qualified_policy(state, trial['selection'])
    except (OSError, ValueError, KeyError, TypeError, engine.ExperimentError):
        current = False
    try:
        yield current
    finally:
        if directory is not None:
            os.close(directory)


def tool_phase(payload):
    if payload['hook_event_name'] == 'PreToolUse':
        return 'start'
    response = payload.get('tool_response')
    ok = (payload['hook_event_name'] == 'PostToolUse' and not payload.get('is_error')
          and not (isinstance(response, dict) and (response.get('is_error') or response.get('success') is False)))
    return 'success' if ok else 'failed'


def trial_is_current(root, trial):
    with trial_archive(root, trial) as current:
        return current


def late_tool_return(rows, payload, native):
    inputs, call = payload.get('tool_input'), payload.get('tool_use_id')
    phase = tool_phase(payload)
    if phase == 'start' or not isinstance(inputs, dict) or not isinstance(call, str):
        return False
    request = engine.digest(engine.encode(inputs))
    for row in reversed(rows):
        step = (row.get('local_trial') or {}).get('calls', {}).get(call)
        if (step and 'ok' not in step and step.get('native') == native
                and step['kind'] == payload.get('tool_name') and step.get('input_sha256') == request):
            step.update(ok=False, late=True, returned=phase, response_sha256=engine.digest(engine.encode(payload.get('tool_response'))))
            return True
    return False


def trial_tool(root, rows, owner, kind, call, relative, phase, *, inputs, native, response=None, product_current=True):
    """Bind Read and edit to the actual native invocation and eventual checked version."""
    origin = pending_trial(rows)
    if (not origin or not same_decision_owner(origin, owner) or kind not in ('Read', 'Write', 'Edit')
            or not isinstance(inputs, dict)):
        return False
    trial = origin['local_trial']
    calls = trial.get('calls', {})
    request = engine.digest(engine.encode(inputs))
    if phase == 'start':
        if call in calls or not trial_is_current(root, trial) or not returned_diagnostic(origin):
            return False
        if kind == 'Read':
            if (not product_current or relative != trial['action']['path'] or trial.get('read') or trial['repeats']
                    or set(inputs) - {'file_path'}):
                return False
        elif not trial.get('read') or relative is None:
            return False
        try:
            version = file_version(root, relative)
        except (OSError, ValueError):
            return False
        if kind == 'Read' and version != trial['action']['sha256']:
            return False
        step = dict(kind=kind, path=relative, before_sha256=version, input_sha256=request, native=native)
        if kind == 'Write':
            content = inputs.get('content')
            if not isinstance(content, str):
                return False
            step['output_sha256'] = engine.digest(content.encode())
        if kind == 'Edit':
            old, new = inputs.get('old_string'), inputs.get('new_string')
            if not isinstance(old, str) or not old or not isinstance(new, str):
                return False
            source = path(root, relative).read_bytes()
            if engine.digest(source) != version or old.encode() not in source:
                return False
            step['output_sha256'] = engine.digest(source.replace(old.encode(), new.encode(), -1 if inputs.get('replace_all') else 1))
        trial.setdefault('calls', {})[call] = step
        return True
    step = calls.get(call)
    if not step or step['kind'] != kind or step.get('input_sha256') != request or step.get('native') != native or 'ok' in step:
        return False
    step['ok'] = False
    if phase == 'success' and response and trial_is_current(root, trial):
        try:
            version = file_version(root, step['path'])
            if (kind == 'Read' and product_current and version == trial['action']['sha256']
                    and module('goal_methods').initial_read(root, dict(tool_input=inputs, tool_use_id=call, tool_response=response))
                    or kind != 'Read' and version == step['output_sha256']):
                step.update(ok=True, sha256=version, response_sha256=engine.digest(engine.encode(response)))
                proof = dict(tool_use_id=call, path=step['path'], sha256=version, input_sha256=request,
                             response_sha256=engine.digest(engine.encode(response)))
                if kind == 'Read':
                    trial.setdefault('read', proof)
                elif version != step.get('before_sha256'):
                    trial.setdefault('writes', []).append(proof)
        except (OSError, ValueError):
            pass
    return True


def local_check(root, rows, event, run, contract, *, ledger_fd=None, allow_offer=True, publish=None):
    """Settle on a real check return and offer only qualification-bound diagnostic Reads."""
    pending = pending_trial(rows)
    if pending is None and any(r.get('local_trial') and 'result' not in r['local_trial'] for r in rows):
        return None
    if pending:
        trial = pending['local_trial']
        with trial_archive(root, trial) as current:
            if current:
                settle_trial(root, pending, event)
            else:
                end_unproven(pending, event, 'trial-binding-changed')
            if 'result' in trial and publish:
                publish()
        return trial if 'result' in trial else None
    if not allow_offer:
        return None
    try:
        return offer_diagnostic(root, rows, event, run, contract, ledger_fd)
    except (OSError, ValueError, KeyError, TypeError, engine.ExperimentError, crew.store.StoreError):
        # Missing or stale optional research never changes the normal repair path.
        return None


def offer_diagnostic(root, rows, event, run, contract, ledger_fd):
    if (event.get('observation') is None or event.get('evidence') or event.get('external_pending')
            or event.get('trend') == 'advanced' or not (root/CONFIG).is_file()):
        return None
    intent = module('goal_feedback').decide(dict(event['before'].get('routing_inputs', {}), **event))
    if (intent.get('alignment') or intent['action'] not in ('repair','change-approach','diagnose')
            or intent['reason_code'] == 'independent-local-check'):
        return None
    value, state, _ = config(root)
    plan = value.get('local_trial')
    if (not plan or plan['criterion'] != intent['target'] or value['intent'] != 'improve'
            or not set(plan['files']) <= set(event.get('authorized_files', ()))):
        return None
    criterion = plan['criterion']
    baseline = next((row for row in rows if row['id'] == plan['baseline']), None)
    if (not baseline or not baseline.get('before_sha256') or baseline.get('source') != 'tool'
            or baseline['before']['contract'] != contract
            or baseline['before']['control_run'] != run or baseline.get('selection') != event.get('selection')
            or (baseline['before'].get('control') or {}).get('authorization')
            != (event['before'].get('control') or {}).get('authorization')
            or product(baseline) is None or baseline['observation'] is None or baseline.get('evidence')):
        return None
    facts = diagnostic_input(event, criterion)
    duplicate = next((row for row in rows if row.get('before_sha256') and row['at'] > baseline['at']
                      and row.get('source') == 'tool' and row.get('selection') == baseline.get('selection')
                      and not row.get('evidence') and not row.get('external_pending') and same_decision_owner(row, baseline)
                      and product(row) == product(baseline) and diagnostic_input(row, criterion) == facts), None)
    if (diagnostic_input(baseline, criterion) != facts or not duplicate
            or any(step.get('kind') != 'check' and step.get('ok')
                   and step.get('at', duplicate['at']) < duplicate['at'] for step in baseline.get('operations', []))
            or event.get('files') is not None and not set(plan['files']) <= event['files'].keys()):
        return None
    record, identity = campaign(state)
    bound, cap, expired = binding(root, ledger_fd)
    if (record['binding'] != bound or bound['run'] != run or bound['contract'] != contract
            or record['declaration'] != declaration(value) or expired or not has_time(cap)):
        return None
    allocation(root, state, identity)
    if same_decision_owner(baseline, event) and product(event) == product(baseline):
        event['local_trial_eligible'] = True
    directory = engine.policy_lock(state, False)
    try:
        engine.require_settled(state)
        archive_head = engine.enabled_policy(state)
        selected = archive_head
        latest = {}
        for row in reversed(rows):
            trial = row.get('local_trial')
            if trial and trial['campaign'] == identity:
                latest.setdefault(trial['selection']['policy'], trial)
        previous = latest.get(selected['policy']) if selected else None
        adopted = previous and previous.get('result', {}).get('status') == 'adopted'
        if (previous and not adopted) or not selected or selected.get('policy') is None:
            withdrawn = {r['policies']['candidate'] for r in reports(state, record, identity)
                         if r['status'] in ('withdrawn', 'blocked-no-qualified-policy')}
            fallback = next((t for policy, t in latest.items() if policy not in withdrawn
                             and t.get('result', {}).get('status') == 'adopted'), None)
            if not fallback:
                return None
            selected, adopted = fallback['selection'], True
        selected, report = engine.qualified_policy(state, selected, with_report=True)
        if (not report or report.get('status') != 'enabled' or report['policies']['candidate'] != selected['policy']
                or report.get('improvement', {}).get('campaign') != identity):
            return None
        if not adopted and (intent['reason_code'] == 'restore-guards'
                            or not same_decision_owner(baseline, event) or product(event) != product(baseline)):
            return None
        pair = next(((i, pair) for i, pair in enumerate(report['phases']['development']['pairs'])
                     if pair['case'] == engine.digest(facts) and pair['candidate']['ok']), None)
        if not pair:
            return None
        index, proof = pair
        raw = engine.material_path(state/selected['run'], 'development-'+str(index)+'-candidate.out').read_bytes()
        require(engine.digest(raw) == proof['candidate']['output_sha256'], 'diagnostic output changed')
        action = json.loads(raw)
        require(isinstance(action, dict) and action.keys() == {'path', 'sha256', 'repair'}
                and file_version(root, action['path']) == action['sha256'], 'diagnostic input changed')
        repair = action['repair']
        require(isinstance(repair, dict) and repair.keys() == {'path', 'sha256'} and repair['path'] in plan['files']
                and isinstance(repair['sha256'], str) and len(repair['sha256']) == 64
                and all(c in '0123456789abcdef' for c in repair['sha256'])
                and file_version(root, repair['path']) != repair['sha256'], 'diagnostic repair witness not applicable')
        trial = dict(campaign=identity, selection=selected, parent=report['policies']['baseline'],
                     criterion=criterion, unit=intent['expected_observation'].get('case'),
                     metric='avoidable-repeated-checks', baseline_count=1,
                     baseline=[baseline['id'], duplicate['id']], action=action, repeats=[], files=plan['files'],
                     archive_head=archive_head,
                     decision=event['id'], before_sha256=event['before_sha256'],
                     qualification_seconds=report.get('elapsed'), mode='adopted-use' if adopted else 'trial')
        event['local_trial'] = trial
        return trial
    finally:
        os.close(directory)


def trial_guidance(trial):
    return ('Read '+json.dumps(trial['action']['path'], ensure_ascii=False)
            +' to diagnose '+trial['criterion']+' before another check. '
            +'Apply the resulting repair to '+json.dumps(trial['action']['repair']['path'], ensure_ascii=False)
            +' if supported by the evidence, then run the original verification.')


def local_status(root, rows):
    trials = [r['local_trial'] for r in rows if r.get('local_trial')]
    if trials:
        trial = trials[-1]
        result = trial.get('result')
        ready = not (result or trial.get('read') or trial['repeats']) and trial_is_current(root, trial)
        return dict(decision=trial['decision'], method=trial['selection']['policy'], result=result,
                    next=trial_guidance(trial) if ready else None)


def depths(record, history):
    result = {record['baseline']:0}
    for report in history:
        meta = report['improvement']
        if report['status'] == 'enabled' and meta['intent'] == 'improve':
            result[report['policies']['candidate']] = meta['candidate_depth']
    return result


def has_time(end):
    return end is None or time.monotonic() < end


def initialize(project):
    root = Path(project).resolve(strict=True)
    value, state, protocol_path = config(root)
    bound, cap, expired = binding(root)
    require(not expired and has_time(cap), 'time-budget-exhausted; no improvement')
    protocol, programs, phases, _, _ = engine.load_protocol(protocol_path, root)
    state.mkdir(parents=True, exist_ok=True)
    # One allocation receipt fixes this goal's experiment state. It does not
    # grant acceptance or duplicate the engine's trial/selection ledger.
    allocation_fd = os.open(root/'.goal/evidence', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        crew.store.fcntl.flock(allocation_fd, crew.store.fcntl.LOCK_EX | crew.store.fcntl.LOCK_NB)
        fd = engine.policy_lock(state, True)
    except BaseException:
        os.close(allocation_fd)
        raise
    try:
        engine.require_settled(state)
        allocation(root, state)
        if (state/CAMPAIGN).exists():
            existing, _ = campaign(state)
            require(existing['binding'] == bound and existing['declaration'] == declaration(value),
                    'improvement campaign is immutable; do not renew its attempts or budget')
            record = existing
        else:
            selected = engine.qualified_policy(state)
            baseline = engine.digest(engine.program_bytes(programs['baseline']))
            require(selected is None or selected['policy'] in (None, baseline),
                    'start improvement from the actual currently enabled archive')
            now = time.monotonic()
            cutoff = cap
            if cap is not None and value['reserve_fraction'] is not None:
                cutoff = now+(cap-now)*(1-value['reserve_fraction'])
            record = dict(version=1, binding=bound, declaration=declaration(value), baseline=baseline,
                oracle=oracle(protocol, programs, phases), cutoff=cutoff,
                ancestors={p.parent.name:engine.digest(p.read_bytes()) for p in state.glob('*/report.json')})
            engine.atomic(state/CAMPAIGN, dict(payload=record, sha256=engine.digest(engine.encode(record))))
        identity = engine.digest(engine.encode(record))
        if allocation(root, state, identity) is None:
            row = dict(state=value['state'], campaign=identity, run=record['binding']['run'])
            engine.atomic(root/ALLOCATION, dict(payload=row, sha256=engine.digest(engine.encode(row))))
        return record
    finally:
        os.close(fd)
        os.close(allocation_fd)


def inspect(project, ignore=None, inputs=True, ledger_fd=None):
    root = Path(project).resolve(strict=True)
    value, state, protocol_path = config(root, inputs)
    bound, cap, expired = binding(root, ledger_fd)
    record, identity = campaign(state)
    require(allocation(root, state, identity) is not None, 'start the improvement allocation before evaluation')
    require(record['binding'] == bound and record['declaration'] == declaration(value),
            'goal, kernel or immutable improvement declaration changed')
    history = reports(state, record, identity, ignore)
    selected = engine.qualified_policy(state)
    cutoff = budget.earliest(cap, record['cutoff'])
    return root, value, state, protocol_path, record, identity, history, selected, cutoff, expired


@contextlib.contextmanager
def deadline(end):
    if end is None:
        yield
        return
    previous = os.environ.get('GOAL_RUNNER_MONOTONIC_END')
    os.environ['GOAL_RUNNER_MONOTONIC_END'] = str(engine.run_deadline(end))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('GOAL_RUNNER_MONOTONIC_END', None)
        else:
            os.environ['GOAL_RUNNER_MONOTONIC_END'] = previous


def evaluate(project):
    root = Path(project).resolve(strict=True)
    value, state, protocol_path = config(root)
    record, identity = campaign(state)

    def guard(locked_state, current, protocol, programs, run):
        _, actual, target, source, frozen, fingerprint, history, selected, cutoff, expired = inspect(root, run)
        require(target == locked_state.resolve() and source == protocol_path and actual == value
                and fingerprint == identity and frozen == record and current == selected,
                'improvement proposal/parent changed; regenerate context')
        if run is None:
            require(not expired and has_time(cutoff), 'improvement reserve reached; finish the original goal')
        require(len(history) < record['declaration']['max_attempts'], 'improvement attempt limit reached')
        _, _, phases, _, _ = engine.load_protocol(protocol_path, root)
        require(oracle(protocol, programs, phases) == record['oracle'],
                'improvement cannot change the grader, calibration or success thresholds')
        baseline, candidate = [engine.digest(engine.program_bytes(programs[k])) for k in ('baseline', 'candidate')]
        parent = selected['policy'] if selected else None
        known_depths = depths(record, history)
        if actual['intent'] == 'monitor':
            require(selected and candidate == parent, 'monitor must test the actual active candidate')
            _, qualified = engine.qualified_policy(state, selected, with_report=True)
            require(baseline == qualified['policies']['baseline'], 'monitor must retain the qualified fallback')
        else:
            require(baseline == (parent or record['baseline']), 'next generation must descend from the active archive')
            require(not history or not parent or parent == record['baseline'] or uses(root, state, selected),
                    'consume the qualified parent on actual work before proposing its next generation')
        return dict(campaign=identity, attempt=len(history)+1, intent=actual['intent'],
            parent=selected, candidate_depth=known_depths.get(baseline, 0)+1,
            trigger=actual['trigger'], hypothesis=actual['hypothesis'], consumer=actual['consumer'])

    _, _, _, _, _, _, _, _, cutoff, expired = inspect(root)
    require(not expired and has_time(cutoff), 'improvement reserve reached; finish the original goal')
    with deadline(cutoff):
        return engine.experiment(protocol_path, state, root, proposal_guard=guard)


def consume(project, seconds, data, validator=None, expected=None):
    require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0, 'invalid consumption budget')
    root = Path(project).resolve(strict=True)
    value, state, _ = config(root, inputs=False)
    require('local_trial' not in value, 'use the diagnostic action from the current local trial receipt')
    fd = engine.policy_lock(state, False)
    try:
        engine.require_settled(state)
        _, _, _, _, _, _, _, selected, _, _ = inspect(root, inputs=False)
        require(expected is None or selected == expected, 'selected policy changed; regenerate the parent input')
        _, cap, expired = binding(root)
        require(not expired and has_time(cap) and selected and selected['policy'],
                'no remaining goal allowance or qualified policy')
        command = ['improvement-consume', str(state.relative_to(root)), selected['policy'],
                   selected['qualification'], engine.digest(data)]
        span = trace.Trace(root, 'command', 'improvement-consume', command)
        with deadline(cap):
            output, rc, reason, error = engine.run_enabled(state, seconds, data)
        span.data['artifact'] = engine.digest(output)
        if rc == 0 and reason is None and validator is not None:
            try:
                validator(output)
            except (ValueError, TypeError, KeyError):
                span.finish(4)
                raise
        span.finish(rc if rc is not None else 4)
        return output, rc, reason, error
    finally:
        os.close(fd)


def suggest(project):
    """Let the qualified proposer operate on its own source and real feedback.

    Output is a candidate proposal for host review, never a direct file edit.
    Neither fresh holdout gold nor a model client enters this interface.
    """
    root = Path(project).resolve(strict=True)
    _, value, state, _, record, _, history, selected, cutoff, expired = inspect(root, inputs=False)
    require(value['consumer'] == 'proposer' and selected and selected['policy'], 'no qualified proposer selected')
    require(not expired and has_time(cutoff) and len(history) < record['declaration']['max_attempts'],
            'improvement reserve or attempt limit reached; finish the original goal')
    request = dict(version=1, scope=value['scope'], goal=(root/'.goal/goal.md').read_text(), parent=selected,
        parent_program=engine.material_path(state, selected['program']).read_text(),
        feedback=engine.feedback(state, history[-1]['run']) if history else None)
    def validate(output):
        proposal = json.loads(output)
        require(isinstance(proposal, dict) and set(proposal) == {'hypothesis', 'files'}
                and isinstance(proposal['hypothesis'], str) and proposal['hypothesis'].strip(), 'invalid proposer hypothesis')
        files = proposal['files']
        require(isinstance(files, dict) and files and all(crew.safe_file(k) and (v is None or isinstance(v, str))
                                                       for k, v in files.items()), 'invalid proposer file scope')
    with deadline(cutoff):
        output, rc, reason, error = consume(root, 2, engine.encode(request), validator=validate, expected=selected)
    require(rc == 0 and reason is None, 'qualified proposer failed: '+str(error or reason or rc))
    return dict(parent=selected, proposal=json.loads(output), output_sha256=engine.digest(output),
                next='Host reviews these proposed files in a new experiment directory; preserve the evaluator and supply fresh holdout. Nothing was applied.')


def view(project, ledger_fd=None):
    """Read-only action input; no execution, auto-promotion or extra ledger."""
    root = Path(project).resolve(strict=True)
    if not (root/CONFIG).exists():
        return None, {}
    value, state, _ = config(root, inputs=False)
    allocation(root, state)
    result = dict(scope=value['scope'], consumer=value['consumer'],
        state=str(state), binding=dict(config=engine.digest(engine.encode(value))),
        guidance='The host agent proposes code from actual feedback. Keep the grader and goal fixed; use the active archive as parent, fresh holdout and the same state. A consumed result is not a quality PASS.')
    command = [sys.executable, '-I', str(HERE/'goal_improve.py')]
    if not (state/CAMPAIGN).exists() or not (root/ALLOCATION).exists():
        _, _, protocol_path = config(root)
        _, _, _, _, fingerprint = engine.load_protocol(protocol_path, root, ledger_fd)
        result['binding']['protocol'] = fingerprint
        result['next'] = 'start-improvement'
        return result, {'start-improvement':command+['start', str(root)]}
    fd = engine.policy_lock(state, False)
    try:
        pending = engine.optional_bytes(state/engine.PENDING)
        if pending:
            result.update(next='recover-improvement', pending=True)
            result['binding']['pending'] = engine.digest(pending)
            return result, {'recover-improvement':command+['recover', str(root)]}
        _, _, _, _, record, identity, history, selected, cutoff, expired = inspect(root, inputs=False, ledger_fd=ledger_fd)
        result['binding'].update(campaign=identity, reports=engine.digest(engine.encode(history)), selection=selected,
                                 uses=uses(root, state, selected))
        result.update(attempts=len(history), max_attempts=record['declaration']['max_attempts'],
            cutoff_monotonic=cutoff, selected=selected, actual_uses=result['binding']['uses'],
            generation_depth=depths(record, history).get(selected['policy'], 0) if selected else 0,
            lineage=[dict(run=r['run'], status=r['status'], enabled=r['enabled'], **r['improvement']) for r in history])
        if history:
            result['feedback'] = engine.feedback(state, history[-1]['run'])
        stopped = expired or not has_time(cutoff) or len(history) >= record['declaration']['max_attempts']
        needs_use = value['intent'] == 'improve' and selected and selected['policy'] and selected['policy'] != record['baseline'] and not result['actual_uses']
        result['next'] = 'finish-original-goal' if stopped else 'consume-or-stop' if needs_use else 'propose-and-evaluate'
        commands = {} if stopped or needs_use else {'evaluate-improvement':command+['evaluate', str(root)]}
        _, cap, _ = binding(root, ledger_fd)
        result['consume_command'] = shlex.join(command+['consume', str(root), '--seconds', '2']) if selected and selected['policy'] and not expired and has_time(cap) else None
        if 'local_trial' in value:
            result['consume_command'] = None
            if needs_use:
                result['next'] = 'await-local-diagnostic-check'
        result['parent_archive'] = str(state/selected['program']) if selected and selected['policy'] else None
        result['routing_state'] = str(state) if value['consumer'] == 'routing' and selected and selected['policy'] else None
        if value['consumer'] == 'proposer' and selected and selected['policy'] and not stopped:
            commands['suggest-improvement'] = command+['suggest', str(root)]
            if needs_use:
                result['next'] = 'generate-next-proposal'
        try:
            _, _, protocol_path = config(root)
            protocol, programs, phases, _, fingerprint = engine.load_protocol(protocol_path, root, ledger_fd)
            result['binding']['protocol'] = fingerprint
            result['protocol'] = str(protocol_path)
            if not stopped and not needs_use:
                require(oracle(protocol, programs, phases) == record['oracle'],
                        'retain the frozen evaluator and thresholds in the next proposal')
                baseline, candidate = [engine.digest(engine.program_bytes(programs[k])) for k in ('baseline', 'candidate')]
                parent = selected['policy'] if selected else None
                if value['intent'] == 'improve':
                    require(baseline == (parent or record['baseline']), 'prepare the next generation from parent_archive')
                else:
                    require(parent and candidate == parent, 'monitor the actual active archive')
                exposed = set(json.loads(engine.optional_bytes(state/'used-holdout.json') or b'[]'))
                require(not exposed.intersection(case[0] for case in phases['holdout']),
                        'prepare fresh held-out inputs before the next evaluation')
        except (ValueError, OSError, KeyError, TypeError, engine.ExperimentError) as exc:
            result['proposal_error'] = str(exc)
            if not stopped and not needs_use:
                result.update(error=str(exc), next='prepare-next-generation')
            commands.pop('evaluate-improvement', None)
        return result, commands
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('start', 'evaluate', 'consume', 'suggest', 'show', 'recover'))
    parser.add_argument('project')
    parser.add_argument('--seconds', type=float, default=2)
    args = parser.parse_args()
    if args.command == 'consume':
        output, rc, reason, error = consume(args.project, args.seconds, sys.stdin.buffer.read())
        sys.stdout.buffer.write(output)
        if error or reason:
            print(error or reason, file=sys.stderr)
        return 4 if rc is None else rc
    if args.command == 'recover':
        root = Path(args.project).resolve(strict=True)
        _, state, _ = config(root, inputs=False)
        result = engine.recover_policy(state, abort_incomplete=True)
    elif args.command == 'show':
        result = view(args.project)[0]
    elif args.command == 'suggest':
        result = suggest(args.project)
    else:
        result = initialize(args.project) if args.command == 'start' else evaluate(args.project)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, engine.ExperimentError, crew.store.StoreError) as exc:
        print('IMPROVE: ERROR '+str(exc), file=sys.stderr)
        sys.exit(4)
