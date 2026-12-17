#!/usr/bin/env python3
"""Compile current ledger facts into a small action map; no new state authority."""
import argparse
import contextlib
from functools import cache
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
import importlib.util
HERE = Path(__file__).resolve().parent
if __name__ == '__main__':
    runtime_spec = importlib.util.spec_from_file_location('goal_python', HERE/'goal_python.py')
    runtime = importlib.util.module_from_spec(runtime_spec)
    runtime_spec.loader.exec_module(runtime)
    runtime.prepare()

SPEC = importlib.util.spec_from_file_location('context_crew', Path(__file__).with_name('goal_crew.py'))
crew = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(crew)
store, budget = crew.store, crew.budget
QUALITY_SPEC = importlib.util.spec_from_file_location('context_quality', HERE/'goal_quality.py')
quality = importlib.util.module_from_spec(QUALITY_SPEC)
QUALITY_SPEC.loader.exec_module(quality)
FEEDBACK_SPEC = importlib.util.spec_from_file_location('context_feedback', HERE/'goal_feedback.py')
feedback = importlib.util.module_from_spec(FEEDBACK_SPEC)
FEEDBACK_SPEC.loader.exec_module(feedback)
@cache
def method_module():
    spec = importlib.util.spec_from_file_location('goal_methods', HERE/'goal_methods.py')
    methods = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(methods)
    return methods


def planned_files(state):
    return {name.strip() for _, names in PLAN_SCOPE.findall((state/'work-plan.md').read_text())
            for name in names.split(',') if name.strip()}


FROM_DISK = object()
DERIVED_CLOSE_FIELDS = frozenset(('operation_id', 'checks_source', 'receipt', 'expect_artifact'))
VERIFICATION_FEEDBACK = 'evidence/verification-feedback.json'
PLAN_SCOPE = re.compile(r'^- \[[ x]\] (T[0-9]+)\b[^\n]*?\bfiles[=:] *([^|\n]+)', re.M)


@contextlib.contextmanager
def access(project, write=False, recovery=False, verify=True):
    root = Path(project).resolve(strict=True)
    state = root / '.goal'
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    inherited = os.environ.get('GOAL_ACCESS_FD')
    try:
        if inherited is not None:
            other = int(inherited)
            a, b = os.fstat(fd), os.fstat(other)
            crew.require((a.st_dev, a.st_ino) == (b.st_dev, b.st_ino), 'inherited lock target mismatch')
            owner = int(os.environ['GOAL_ACCESS_OWNER_PID'])
            os.kill(owner, 0)
            crew.require(not write or (os.environ.get('GOAL_ACCESS_MODE') == 'write' and owner == os.getpid()), 'nested-writer')
            os.close(fd)
            fd = os.dup(other)
        else:
            store.fcntl.flock(fd, (store.fcntl.LOCK_EX if write else store.fcntl.LOCK_SH) | store.fcntl.LOCK_NB)
        pending = (state / 'store/pending').exists()
        crew.require(recovery or not pending, 'recovery-required: run goal_ctl.sh recover --project ' + shlex.quote(str(root)))
        if not pending and verify:
            store.verify_views(state)
        yield root, state, fd
    finally:
        os.close(fd)


def protected(root, command, cap, fd, mode='read', *, max_seconds=None):
    """Reuse the existing process supervisor and the one shared deadline."""
    remaining = None if cap is None else max(0, cap-time.monotonic())
    if max_seconds is not None:
        remaining = max_seconds if remaining is None else min(remaining, max_seconds)
    crew.require(remaining is None or remaining > 0, 'time-budget-exhausted')
    descriptor, name = tempfile.mkstemp(prefix='goal-context-', dir=tempfile.gettempdir())
    os.close(descriptor)
    receipt = Path(name)
    env = dict(os.environ, GOAL_ACCESS_FD=str(fd), GOAL_ACCESS_OWNER_PID=str(os.getpid()), GOAL_ACCESS_MODE=mode)
    env.pop('GOAL_ACCESS_EXEC_PID', None)
    if cap is not None:
        env['GOAL_RUNNER_MONOTONIC_END'] = str(cap)
    try:
        started = time.monotonic()
        allowance = [] if remaining is None else ['--seconds', str(remaining)]
        result = subprocess.run([sys.executable, '-I', str(HERE / 'goal_bounded.py'), '--owner', str(os.getpid()),
                                 *allowance, '--receipt', name, '--kind', 'verification',
                                 '--label', 'context', '--', *command], cwd=root, env=env, pass_fds=(fd,),
                                capture_output=True, text=True, timeout=None if remaining is None else remaining+3)
        crew.require(result.returncode == 0 and receipt.read_text().strip().isdigit(), 'context command supervision failed')
        return dict(command=command, result=int(receipt.read_text()), stdout=result.stdout,
                    stderr=result.stderr, elapsed=time.monotonic()-started)
    finally:
        receipt.unlink(missing_ok=True)


def read_input(path):
    """An authored request is input, never a replacement ledger or verdict."""
    crew.require(not path.is_symlink(), 'symlink action input refused')
    return path.read_bytes() if path.exists() else None


def verification_receipt(data, *, strict=False, writable=False):
    try:
        receipt = json.loads(data) if data else {}
        crew.require(isinstance(receipt, dict), 'invalid verification receipt')
        if data is not None and (strict or writable):
            legacy = set(receipt) == {'contract','observations'}
            crew.require((legacy and not writable) or receipt.get('source') == 'ordinary-verify' and receipt.get('version') == 2,
                         'unrecognized verification receipt; preserve the original run for reconciliation')
        if receipt.get('source') == 'ordinary-verify':
            body = {key: value for key, value in receipt.items() if key != 'sha256'}
            crew.require(receipt.get('version') == 2 and isinstance(receipt.get('run'), str)
                         and store._OPERATION.fullmatch(receipt['run']) and receipt.get('sha256') == store._hash(store._encode(body)),
                         'ordinary verification receipt checksum mismatch')
        rows = receipt.get('observations', [])
        crew.require(isinstance(rows, list) and (not rows or isinstance(receipt.get('contract'), str))
                     and all(isinstance(row, dict) and type(row.get('iteration')) is int
                     and isinstance(row.get('artifact'), str) and 'observation' in row for row in rows),
                     'invalid verification observations')
        return receipt
    except (UnicodeError, ValueError):
        if strict or writable:
            raise
        return {}


def verification_bytes(run, contract, rows):
    body = dict(version=2, source='ordinary-verify', run=run, contract=contract, observations=rows)
    body['sha256'] = store._hash(store._encode(body))
    return store._encode(body)


def save_verification(path, run, contract, rows):
    store._atomic(path, verification_bytes(run, contract, rows), mode=0o600)


def verification_records(receipt, digest):
    return [row for row in receipt.get('observations', []) if row.get('contract', receipt.get('contract')) == digest]


def archive_local_checks(state):
    """Separate controller-free checks before the first runner acquires this ledger."""
    path = store._close_path(state, VERIFICATION_FEEDBACK)
    with budget.ledger(state):
        if (state/'runner.json').exists() or not path.exists():
            return
        data = read_input(path)
        receipt = verification_receipt(data)
        rows = receipt.get('observations') or []
        if (receipt.get('source') != 'ordinary-verify' or not rows
                or receipt['contract'] != store._hash(read_input(state/'goal.md') or b'')
                or any(row.get('controller') is not None or row.get('run') != receipt['run']
                       or row.get('source') != 'tool' or row.get('tool_use_id') for row in rows)):
            return
        history = path.with_name('verification-before-host-'+store._hash(data)+'.json')
        crew.require(not history.exists() and not history.is_symlink(), 'local check history already exists')
        path.rename(history)


def checkpoint_gap(state, run, contract):
    """A later measurement cannot change the first recorded pre-edit checkpoint."""
    receipt = verification_receipt(read_input(store._close_path(state, VERIFICATION_FEEDBACK)))
    if receipt.get('run') != run:
        return
    first = next((row for row in verification_records(receipt, contract) if row.get('entry_checkpoint')), {})
    checkpoint = first.get('entry_checkpoint')
    if checkpoint and (checkpoint['files'] != checkpoint['initial_files'] or checkpoint.get('changed_before_check')):
        changed = [name for name, digest in checkpoint['initial_files'].items()
                   if checkpoint['files'].get(name) != digest or name in checkpoint.get('changed_before_check',())]
        return dict(reason='missing-baseline', decision=first['id'], criterion=checkpoint['criterion'],
                    files=changed, instruction='Report the missing pre-edit evidence for '+checkpoint['criterion']+
                    ' in '+', '.join(changed)+'. Keep the saved work and the original check records. '
                    'The first recorded check used changed files. Restoring earlier bytes cannot establish the original order.')


def staged_review_rows(root, session, scope, *, ordinary_native=False, delegated_inputs=None):
    """A compact view of the ordinary controller's original checks, for an independent reader."""
    data = read_input(store._close_path(root/'.goal', VERIFICATION_FEEDBACK))
    receipt = verification_receipt(data)
    if (receipt.get('source') != 'ordinary-verify' or receipt.get('run') != session['run']
            or receipt.get('contract') != scope['contract']):
        return []
    # verify_with_feedback binds each observation to this exact control
    # generation, including when resume reuses the native session ID.
    control = read_input(root/'.goal'/store.CONTROL_FILE)
    controller = [session['backend'], session['session'], store._hash(control) if control is not None else None]
    stages = []
    for row in verification_records(receipt, scope['contract']):
        if row.get('source') != 'tool' or row.get('controller') != controller or row.get('run') != session['run']:
            continue
        if ordinary_native and not row.get('tool_use_id'):
            continue
        stages.append(dict(type='original-check', decision=row['id'], artifact=row['artifact'],
                           native_call=row.get('tool_use_id'),
                           started=row.get('started'), finished=row.get('at'), checks=row['checks'],
                           observation=row['observation']))
        if delegated_inputs is None:
            stages[-1]['details'] = row.get('details')
        if checkpoint := row.get('entry_checkpoint'):
            crew.require(checkpoint['files'] == checkpoint['initial_files'] and not checkpoint.get('changed_before_check'),
                         'review-result: the first recorded check was on changed files. '
                         'Report the missing pre-edit evidence. Restoring earlier bytes cannot prove order.')
            if delegated_inputs is not None:
                checkpoint = dict(checkpoint, **{
                    field:{key:value for key,value in checkpoint[field].items() if key in delegated_inputs}
                    for field in ('files','initial_files')})
            stages[-1]['entry_checkpoint'] = checkpoint
        if delegated_inputs is not None:
            continue  # Do not disclose tool traces, raw output or controller advice to an isolated worker.
        for call, edit in row.get('method_work', {}).get('calls', {}).items():
            if edit.get('kind') in ('Edit','Write') and edit.get('ok'):
                stages.append(dict(type='observed-edit', after_decision=row['id'], native_call=call,
                                   path=edit['path'], before=edit['before'], after=edit['after']))
    if len({item['artifact'] for item in stages if item['type'] == 'original-check'}) < (1 if ordinary_native else 2):
        return []
    if delegated_inputs is not None and stages[-1]['artifact'] != scope['artifact']:
        return []
    return [dict(type='binding', run=session['run'], session=session['session'], contract=scope['contract'],
                 review_artifact=scope['artifact'], verification_sha256=receipt['sha256']), *stages]


def ordinary_feedback(state, contract, log, artifact=None, *, binding=None, data=None):
    if data is None:
        data = read_input(store._close_path(state, VERIFICATION_FEEDBACK))
    try:
        receipt = verification_receipt(data, writable=binding is not None)
    except (UnicodeError, ValueError):
        binding['unreadable_verification'] = store._hash(data)
        return None
    rows = verification_records(receipt, store._hash(contract.encode()))
    if binding is not None and data is not None:
        if binding['budget']['runner'] and receipt.get('run') != binding['verification_scope']:
            binding['unreadable_verification'] = store._hash(data)
            return None
        # A new measurement, even of the same bytes, can change the selected
        # action. Delivery acknowledgments and read-only tool telemetry cannot.
        # A projection cannot be part of its own input revision. Bind the
        # frozen facts instead, including the identity of this measurement.
        keys = ('id', 'controller', 'contract', 'artifact', 'observation', 'before_sha256', 'checks', 'focus',
                'revalidation', 'measurement_issues', 'external_pending', 'visual', 'entry_checkpoint')
        binding['verification'] = feedback.decision_digest([receipt.get('run'), receipt.get('contract'),
            [{k: row[k] for k in keys if k in row} for row in rows]])
    summary = feedback.ledger(state, contract, log, verifications=rows, artifact=artifact)
    if summary and summary['source'] == 'close' and summary.get('artifact_current') and summary['open_checks']:
        number = re.findall(r'^## iteration ([1-9][0-9]*)[ \t]*$',log,re.M)[-1]
        raw = state/'evidence/raw'/(number+'.txt')
        if raw.is_file():
            contract_ids, ids = feedback.feedback_scope(contract)
            text = raw.read_text(errors='replace')
            details = feedback.verifier_details(text,feedback.observation(ids,text,contract_ids=contract_ids),ids)
            if len(summary['open_checks']) > 1:
                summary['dependencies'] = check_dependencies(state)
            summary.update(id='close:'+number,focus=feedback.repair_focus(summary,details),
                           evidence=raw.relative_to(state.parent).as_posix())
    if (summary and summary['source'] == 'verify' and summary.get('artifact_current')
            and rows and rows[-1].get('focus')):
        summary['focus'] = rows[-1]['focus']
    review = feedback.visual_feedback([row for row in rows if row.get('visual')], artifact)
    result = choose_feedback(summary, review)
    if rows and rows[-1].get('artifact') == artifact and (issues := rows[-1].get('measurement_issues')):
        return dict(summary or feedback.evaluate([], []), source='verify', artifact_current=True,
                    measurement_issues=issues, action='resolve-check-evidence', instruction=feedback.issue_guidance(issues))
    if result and rows and rows[-1].get('artifact') == artifact and rows[-1].get('method_outcome'):
        result['method_outcome'] = rows[-1]['method_outcome']
    if result and rows and rows[-1].get('guidance') and result.get('artifact_current'):
        if instruction := method_module().guidance(state.parent, rows[-1]):
            result = dict(result, instruction=instruction, _applicable_method=rows[-1].get('method_work'))
    if result and rows and result.get('artifact_current') and rows[-1].get('artifact') == artifact:
        result['id'] = rows[-1]['id']
        if rows[-1].get('local_trial'):
            result['_diagnostic'] = rows[-1]
        if result.get('source') == 'review':
            result['visual'] = rows[-1].get('visual')
    if (result and result.get('artifact_current') and result.get('source') == 'verify'
            and rows and rows[-1].get('artifact') == artifact and rows[-1].get('external_pending')):
        result = dict(result, external_pending=rows[-1]['external_pending'],
                      independent_checks=rows[-1].get('independent_checks', []))
    return result


def choose_feedback(summary, review):
    if review is not None:
        if review['artifact_current'] and not (summary and summary.get('artifact_current') and summary['open_checks'] != []):
            return dict(review, mechanical=summary)
        if summary is not None:
            summary['visual_review'] = review
    return summary


def record_visual_decision(state, session, ticket, fd):
    crew.require(quality.delivery_review(ticket), 'expected a current delivery review')
    scope, result = ticket['review'], ticket['review_result']
    path = store._close_path(state, VERIFICATION_FEEDBACK)
    saved = verification_receipt(read_input(path), writable=True)
    crew.require(saved.get('run', session['run']) == session['run'], 'verification receipt belongs to another run')
    history = saved.get('observations', [])
    if any(row.get('review_ticket') == ticket['id'] for row in history):
        return
    control = read_input(state/store.CONTROL_FILE)
    visual = result['visual']
    measurement = {key:visual[key] for key in ('criterion', 'verdict', 'views')}
    event = dict(id=uuid.uuid4().hex, run=session['run'], contract=scope['contract'],
                 controller=[session['backend'], session['session'], store._hash(control) if control else None],
                 source='review', iteration=scope['iteration'], artifact=scope['artifact'],
                 at=time.time(), observation=measurement, operations=[], review_ticket=ticket['id'],
                 tool_use_id=ticket['call_id'], checks=[scope['visual']['ac']], visual=visual)
    if route := ticket.get('execution_route'):
        event['origin'] = dict(execution_route=route, step=route['steps'][0])
    contract = (state/'goal.md').read_text()
    observations = verification_records(saved, scope['contract']) if history else []
    mechanical = feedback.ledger(state, contract, (state/'loop-log.md').read_text(),
                                 verifications=observations, artifact=scope['artifact'])
    prior = [row for row in observations if row.get('visual')]
    advice = choose_feedback(mechanical, feedback.visual_feedback([*prior, event], scope['artifact']))
    if mechanical and mechanical['artifact_current']:
        measurement['mechanical'] = {key:mechanical[key] for key in
                                     ('source', 'trend', 'open_checks', 'failing_cases', 'failing_metrics')}
    event.update({k:advice[k] for k in ('action', 'trend', 'no_gain_streak', 'open_checks', 'regressed_checks', 'failing_cases')})
    previous = feedback.reserve_origin(history, event)
    feedback.bind_outcome(previous, event)
    requirements = [line for line in contract.splitlines() if line.startswith('- AC-')]
    pending = [line for line in (state/'work-plan.md').read_text().splitlines() if line.startswith('- [ ]')]
    feedback.freeze_decision(event, run=session['run'], contract=scope['contract'],
                             objective=session.get('request') or contract, requirements=requirements,
                             previous=history, pending=pending, control=dict(paused=False))
    enabled = session.get('method_scope')=='goal' and not (state/'proposals/improvement.json').exists()
    if enabled or previous and previous.get('method_work'):
        instruction = method_module().decide(state.parent, history, event, planned_files(state), enabled=enabled)
        if instruction:
            event['guidance'] = instruction
    # A judgement is one observation. Only the combined, current map can
    # authorize the next step, including settlement of an in-flight review.
    rows = [*history, event]
    try:
        view, _ = compile_view(state.parent, state, fd, scope['auto'],
                               verification=verification_bytes(session['run'], scope['contract'], rows))
        if route := feedback.current_plan(view):
            event.update(execution_route=route, action=route['action'],
                         expected_observation=route['expected_observation'])
        return view
    finally:
        save_verification(path, session['run'], scope['contract'], rows)


def close_feedback(project):
    """Read the committed observation from a direct close without rerunning checks."""
    with access(project) as (root, state, fd):
        value, _ = compile_view(root,state,fd)
        committed_close_feedback(state,value)


def committed_close_feedback(state,value):
    summary = value.get('loop_feedback')
    route = feedback.current_plan(value)
    if not route or not summary or not summary.get('artifact_current') or not summary['open_checks'] or summary['source'] != 'close':
        return
    block = re.split(r'^## iteration\b', (state/'loop-log.md').read_text(),flags=re.M)[-1]
    reported = re.search(r'^checks_fail=([0-9]+)$', block, re.M)
    if reported and int(reported[1]) < len(summary['open_checks']):
        summary['reported_failures'] = int(reported[1])
    summary.update(artifact=value['binding']['artifact'], action=route['action'], next=value['next'])
    print('CONTEXT: FEEDBACK ' + json.dumps(summary, ensure_ascii=False))


def verification_invocation(state, session, payload, command, *, checked=None):
    """Bind the native launch to its ledger prefix, outside the command revision."""
    host = controller_host()
    folder = host.safe(state/'evidence/host/turns')
    path = host.session_path(folder, session['backend'], session['session'], 'verify-starts')
    starts = host.load(path) if path.is_file() else {}
    control = read_input(state/store.CONTROL_FILE)
    contract = store._hash((state/'goal.md').read_bytes())
    scope = [session['run'], session.get('binding_id'), contract, store._hash(control) if control else None]
    if starts.get('scope') != scope:
        starts = dict(version=1, scope=scope, calls={})
    calls = starts['calls']
    call = payload['tool_use_id']
    request = feedback.decision_digest([command, payload.get('transcript_path')])
    if checked is None:
        prior = verification_receipt(read_input(store._close_path(state, VERIFICATION_FEEDBACK)), writable=True)
        rows = prior.get('observations') or []
        tip = rows[-1]['id'] if rows and prior.get('run') == session['run'] else None
        if call not in calls:
            folder.mkdir(mode=0o700, exist_ok=True)
            calls[call] = dict(request=request, tip=tip)
            host.save(path, starts)
        return
    candidates = [ref for ref, step in calls.items() if step['tip'] == checked.get('input_receipt')]
    return (candidates == [call] and calls[call]['request'] == request and checked.get('contract') == contract
            and checked.get('run') == session['run'] and 'input_receipt' in checked)


def ordinary_tool_event(root, session, payload):
    """Pair a native tool's start and return with the advice available when it started."""
    name, call = payload.get('tool_name'), payload.get('tool_use_id')
    if name in ('functions.exec_command', 'shell_command', 'shell'):
        name = 'exec_command'
    elif name == 'functions.apply_patch':
        name = 'apply_patch'
    kind = payload['hook_event_name']
    if not isinstance(call, str) or not call or name not in (
            'Read', 'Write', 'Edit', 'Grep', 'Glob', 'Bash', 'exec_command', 'apply_patch'):
        return
    inputs = payload.get('tool_input')
    event = dict(kind=name, tool_use_id=call, at=time.time())
    command = inputs.get('command', inputs.get('cmd')) if isinstance(inputs, dict) else inputs
    response = payload.get('tool_response')
    returned = response if response is not None else payload.get('error')
    if isinstance(returned, dict):
        returned = returned.get('stdout') or returned.get('content')
    verification = None
    args = []
    if isinstance(command, str) and 'goal_context.py' in command:
        try:
            args = shlex.split(command)
        except ValueError:
            pass
    if (len(args) >= 6 and args[1:3] == ['-I', str(HERE/'goal_context.py')]
            and args[4] == str(root) and (args[3] == 'verify' or args[3] == 'run' and args[6:7] == ['verify'])
            and not payload.get('agent_id')):
        if kind == 'PreToolUse' and session.get('active'):
            with access(root, write=True, verify=False) as (_, state, _):
                verification_invocation(state, session, payload, command)
            return
        if not isinstance(returned, str):
            return
        marker = 'CONTEXT: FEEDBACK '
        for line in reversed(returned.splitlines()):
            if line.startswith(marker):
                verification = json.loads(line[len(marker):])
                break
    if kind == 'PreToolUse':
        if name in ('Edit', 'Write', 'Read'):
            target = inputs.get('file_path') if isinstance(inputs, dict) else None
            if not isinstance(target, str):
                return
            path = (root/target).resolve()
            if not path.is_relative_to(root):
                return
            event['path'] = path.relative_to(root).as_posix()
            if path.is_relative_to(root/'.goal') and (name != 'Read' or not re.fullmatch(
                    r'\.goal/evidence/host/quality-[0-9a-f]{64}\.json', event['path'])):
                return
        elif name not in ('Grep', 'Glob'):
            command = inputs.get('command', inputs.get('cmd', inputs.get('patch', inputs.get('input')))) if isinstance(inputs, dict) else inputs
            if not isinstance(command, str) or not command or re.search(r'\bgoal_\w+\.(?:py|sh)\b|\.goal/', command):
                return
            event['input_sha256'] = store._hash(command.encode())
            if isinstance(inputs, dict) and isinstance(inputs.get('description'), str):
                event['description'] = inputs['description'][:160]
    with access(root, write=True, verify=False) as (_, state, fd):
        path = store._close_path(state, VERIFICATION_FEEDBACK)
        data = read_input(path)
        receipt = verification_receipt(data) if data else {}
        if (receipt.get('source') != 'ordinary-verify' or receipt.get('run') != session['run']
                or receipt['contract'] != store._hash((state/'goal.md').read_bytes())):
            return
        control = read_input(state/store.CONTROL_FILE)
        owner = [session['backend'], session['session'], store._hash(control) if control is not None else None]
        native = [*owner[:2], payload.get('transcript_path')]
        rows = receipt['observations']
        trial_call = name in ('Read', 'Edit', 'Write') and any(row.get('local_trial') for row in rows)
        paused = control is not None and json.loads(control)['payload']['mode'] == 'paused'
        if not rows or rows[-1].get('controller') != owner or not session.get('active') or paused:
            if trial_call and improvement_module().late_tool_return(rows, payload, native):
                save_verification(path, receipt['run'], receipt['contract'], rows)
            return
        # A single native shell call may edit and run the bound verifier before its
        # PostToolUse arrives. Settle only after both the edit and that exact check return.
        identity = dict(controller=owner, contract=receipt['contract'], run=session['run'])
        current = feedback.unique(row for row in rows if row.get('method_pending_return') == call
                                  and row.get('controller') == owner)
        if (kind != 'PreToolUse' and current
                and payload.get('enclosed_verification') == receipt['run'] and isinstance(returned, str)
                and not current.get('operations') and not payload.get('agent_id')):
            prior = feedback.origin(rows, current, checks=current['checks'])
            if not prior:
                return
            step = prior.get('method_work', {}).get('calls', {}).get(call, {})
            if (step.get('enclosed_verification') == receipt['run'] and 'ok' not in step
                    and step.get('path') in planned_files(state) and prior.get('controller') == owner):
                feedback_lines = [line.removeprefix('CONTEXT: FEEDBACK ') for line in returned.splitlines()
                                  if line.startswith('CONTEXT: FEEDBACK ')]
                success = 'Success. Updated the following files:\n'+('M ' if name == 'Edit' else 'A ')+inputs['file_path']
                if (len(feedback_lines) == 1 and json.loads(feedback_lines[0]).get('decision') == current['id']
                        and (success+'\n') in (returned+'\n')):
                    completed = dict(payload, hook_event_name='PostToolUse', is_error=False)
                    methods = method_module()
                    if methods.observe_tool(root, prior, completed, step['path']) and step.get('ok'):
                        current.pop('method_pending_return')
                        instruction = methods.decide(root, rows, current, planned_files(state))
                        if instruction:
                            current['guidance'] = instruction
                        feedback.apply_route(current)
                        instruction = current.get('guidance')
                        current['tool_use_id'] = call
                        save_verification(path, receipt['run'], receipt['contract'], rows)
                        return dict(decision=current['id'], instruction=instruction)
        if current:
            # Neither half of a combined call can settle separately on a truncated return.
            return
        owner_row = feedback.tool_origin(rows, identity, call, kind == 'PreToolUse')
        if owner_row and owner_row.get('method_work') and not payload.get('agent_id'):
            relative = (root/(inputs.get('file_path') or '.')).resolve() if isinstance(inputs,dict) else root
            if relative.is_relative_to(root) and method_module().observe_tool(
                    root, owner_row, payload, relative.relative_to(root).as_posix()):
                save_verification(path, receipt['run'], receipt['contract'], rows)
        if trial_call:
            improve = improvement_module()
            origin = improve.pending_trial(rows)
            if not origin or not improve.same_decision_owner(origin, identity):
                changed = improve.late_tool_return(rows, payload, native)
            else:
                current = name != 'Read'
                trial = origin['local_trial']
                step = trial.get('calls', {}).get(call)
                if name == 'Read' and not trial.get('read') and (
                        kind == 'PreToolUse' and step is None and event.get('path') == trial['action']['path']
                        or kind == 'PostToolUse' and step and 'ok' not in step):
                    cap, expired = budget.gate_limit(state, settlement=False)
                    if not expired and (cap is None or cap > time.monotonic()):
                        digest = protected(root, ['bash', str(HERE/'goal_gate.sh'), '--digest', '--project', str(root)], cap, fd)
                        current = digest['result'] == 0 and digest['stdout'].strip() == origin['artifact']
                changed = improve.trial_tool(root, rows, identity, name, call, event.get('path'), improve.tool_phase(payload),
                                             inputs=inputs, native=native, response=response, product_current=current)
            if changed:
                save_verification(path, receipt['run'], receipt['contract'], rows)
        if isinstance(verification, dict) and verification.get('decision'):
            checked = feedback.unique(row for row in rows if row.get('id') == verification['decision']
                                      and row.get('controller') == owner)
            if (checked is not None and not checked.get('tool_use_id') and
                    verification_invocation(state, session, payload, command, checked=checked) and
                    not any(row.get('tool_use_id') == call for row in rows)):
                checked['tool_use_id'] = call
                if (not payload.get('agent_id')
                        and verification.get('artifact') == checked.get('artifact')
                        and verification.get('execution_route') == checked.get('execution_route')):
                    feedback.method_return(checked, call, verification.get('instruction'))
                if verification.get('deliver') or verification.get('next') == 'review-and-submit-close':
                    checked['advised_action'] = 'submit'
                origin = feedback.origin(rows, checked, checks=checked['checks'])
                following = (origin or {}).get('next') or {}
                if following.get('decision') == checked['id'] and following.get('kind') == 'check':
                    following.update(tool_use_id=call, ok=checked['observation'] is not None)
                save_verification(path, receipt['run'], receipt['contract'], rows)
                if checked is rows[-1] and session.get('method_scope') == 'goal' and checked.get('open_checks'):
                    return checked['id']
            return
        matches = ((row, step) for row in rows if row.get('controller') == owner
                   for step in row.get('operations', []) if step['tool_use_id'] == call)
        found = feedback.unique(matches)
        if kind == 'PreToolUse':
            row = owner_row
            if not row:
                return
            if event.get('path', '').startswith('.goal/') and event['path'] != (row.get('visual') or {}).get('report'):
                return
            if (found or row.get('action') not in feedback.REPAIR_STEPS or 'outcome' in row
                    or any(prior.get('pending_tool', {}).get('tool_use_id') == call for prior in rows)):
                return
            event['predecessor'] = row['id']
            row.setdefault('operations', []).append(event)
        elif found:
            row, step = found
            if 'completed_at' in step:
                return
            step.update(completed_at=event['at'], ok=kind == 'PostToolUse')
            row.setdefault('next', dict(step))
        else:
            row = next((r for r in reversed(rows) if r.get('controller') == owner
                        and r.get('pending_tool', {}).get('tool_use_id') == call), None)
            if row is None:
                return
            row['next'] = dict(row.pop('pending_tool'), completed_at=event['at'], ok=kind == 'PostToolUse')
        save_verification(path, receipt['run'], receipt['contract'], rows)


def context_returned(root, session, call, handoff):
    """A combined patch/check returns its *next* guidance on the native hook stream."""
    with access(root, write=True, verify=False) as (_, state, _):
        path = store._close_path(state, VERIFICATION_FEEDBACK)
        receipt = verification_receipt(read_input(path))
        if receipt.get('run') != session['run'] or receipt.get('contract') != store._hash((state/'goal.md').read_bytes()):
            return
        control = read_input(state/store.CONTROL_FILE)
        owner = [session['backend'], session['session'], store._hash(control) if control is not None else None]
        rows = receipt['observations']
        row = feedback.unique(r for r in rows if r.get('id') == handoff['decision'] and r.get('controller') == owner)
        if row and not row.get('outcome') and feedback.method_return(row, call, handoff['instruction']):
            save_verification(path, receipt['run'], receipt['contract'], rows)


def artifact_digest(root, fd, cap):
    digest = protected(root, ['bash', str(HERE / 'goal_gate.sh'), '--digest', '--project', str(root)], cap, fd,
                       max_seconds=30)
    crew.require(digest['result'] == 0 and re.fullmatch(r'v2-[0-9a-f]{64}', digest['stdout'].strip()), 'artifact digest unavailable')
    return digest['stdout'].strip()


def ordinary_terminal_event(root, session, native, delivered):
    """An accepted result is attributable only to the decision captured at submission."""
    with access(root, write=True, verify=False) as (_, state, fd):
        path = store._close_path(state, VERIFICATION_FEEDBACK)
        receipt = verification_receipt(read_input(path))
        if receipt.get('run') != session['run'] or not receipt.get('observations'):
            return
        rows = receipt['observations']
        if delivered:
            if (not isinstance(delivered, dict) or not delivered.get('call') or not delivered.get('decision')
                    or any(delivered.get(k) != session[k] for k in ('run','backend','session'))
                    or delivered.get('head') != store.verify_views(state) or native['at'] < delivered['at']):
                return
            plan = delivered.get('execution_route') or {}
            if (not feedback.valid_plan(plan) or plan['action'] not in ('submit','receipt')
                    or plan.get('run') != session['run'] or plan.get('artifact') != delivered.get('artifact')
                    or plan['decision_id'] != delivered['decision'] or not delivered.get('observation_id')
                    or delivered['observation_id'] != next(iter(plan.get('basis_refs',())),None)
                    or not any(s['kind'] == plan['action'] and s['effect_id'] == delivered.get('effect_id')
                               for s in plan['steps'])):
                return
            decision = feedback.unique(row for row in rows if row.get('id') == delivered['observation_id'])
            if (not decision or decision.get('artifact') != delivered.get('artifact')
                    or decision.get('contract') != plan.get('contract')
                    or decision.get('contract') != store._hash((state/'goal.md').read_bytes())
                    or delivered['artifact'] != artifact_digest(root, fd, budget.gate_limit(state, settlement=True)[0])):
                return
            native = dict(native, gate_call=delivered['call'], head=delivered['head'], artifact=delivered['artifact'],
                          decision_id=plan['decision_id'], effect_id=delivered['effect_id'], step=plan['action'])
        else:
            decision = rows[-1]
        control = read_input(state/store.CONTROL_FILE)
        owner = [session['backend'], session['session'], store._hash(control) if control is not None else None]
        if (decision.get('controller') != owner or decision.get('terminal') is not None
                or native['at'] < decision['at']):
            return
        action = native['step'] if delivered else 'wait' if decision.get('action') == 'wait' and decision.get('external_pending') else 'handoff'
        decision['terminal'] = dict(native, action=action)
        if delivered and any(row.get('local_trial') for row in rows):
            improvement_module().close_trial(rows, decision, decision['terminal'])
        save_verification(path, receipt['run'], receipt['contract'], rows)


def actions(root, revision, commands, auto=False, details=None):
    base = [sys.executable, '-I', str(HERE/'goal_context.py'), 'run', str(root), revision]
    return {name: dict(command=shlex.join(base+[name]+(['--auto'] if auto else [])) if cmd else None,
                       executes=shlex.join(cmd) if cmd else None,
                       parameters=(details or {}).get(name, {}).get('parameters', {'project': str(root)}),
                       missing=(details or {}).get(name, {}).get('missing', []),
                       sources=(details or {}).get(name, {}).get('sources', [str(root/'.goal/state.rec')]))
            for name, cmd in commands.items()}


def close_input(root, state, head, counters, contract, plan, data=FROM_DISK):
    path = store._close_path(state, 'proposals/close-iteration.json')
    if data is FROM_DISK:
        data = read_input(path)
    known = dict(operation_id='context-i%s-%s' % (int(counters['iteration'])+1, head[:20]),
                 task=None, files=None)
    rows = PLAN_SCOPE.findall(plan)
    if len(rows) == 1:
        known.update(task=rows[0][0], files=rows[0][1].strip())
    template = dict(known, checks_pass=None, checks_fail=None, checks_unverifiable=None,
                    progress=None, exit_signal=None, adversarial=None, adversarial_note=None)
    objective = re.search(r'^objective: *(maximize|minimize) +(AC-[0-9]+)', contract, re.M)
    if objective:
        template.update(score=None, strategy=None)
    if re.search(r'^exit: *forge', contract, re.M):
        template['dry'] = None
    # Opt-in template: the original close measures these counts itself. Keep
    # the existing template and manual protocol unchanged for all callers.
    measurable = bool(feedback.exit_checks(contract))
    measured_template = {key: value for key, value in template.items() if not key.startswith('checks_')}
    measured_template.update(checks_source='verify', receipt='yes')
    request = json.loads(data) if data is not None else template
    fields = set(template) | {'score', 'judge_score', 'strategy', 'strategy_delta', 'dry',
                              'error_signature', 'fault', 'fault_outcome', 'fault_note', 'checks_source', 'receipt',
                              'expect_artifact'}
    crew.require(isinstance(request, dict) and set(request) <= fields, 'unknown close input fields')
    crew.require(request.get('checks_source') in (None, 'verify'), 'invalid close checks_source')
    crew.require(request.get('receipt') in (None, 'yes'), 'invalid close receipt')
    measured = request.get('checks_source') == 'verify'
    expected_artifact = request.get('expect_artifact')
    crew.require(expected_artifact is None or (isinstance(expected_artifact, str)
                 and re.fullmatch(r'v2-[0-9a-f]{64}', expected_artifact)), 'invalid close artifact')
    crew.require(not measured or measurable or expected_artifact, 'measured close needs deterministic exit checks')
    crew.require(not measured or not any(request.get(key) is not None for key in
                     ('checks_pass', 'checks_fail', 'checks_unverifiable')), 'measured close rejects manual counts')
    sources = dict(operation_id='Use this ID for this request and every retry; never replace it after interruption.',
        task=str(state/'work-plan.md')+' or the actual wave task identity',
        files=str(state/'work-plan.md')+' and the actual changed output scope; existence does not prove acceptance',
        checks_pass='Count PASS in the actual named check output from the verify action.',
        checks_fail='Count FAIL/BROKEN in the actual named check output; do not copy work-plan ticks.',
        checks_unverifiable='Actual unresolved judged checks and their PROBE/REASON evidence.',
        progress='yes or no, based on observed changes. For no, also give strategy_delta.',
        exit_signal='yes to request final acceptance, no to book an incomplete iteration.',
        adversarial='Actual second pass against the current artifact: clear or finding; never inferred.',
        adversarial_note='Commands/observations from that second pass.',
        score='Numeric result as a string from the frozen objective check; the controller remeasures it.',
        strategy='The preregistered strategy actually used in this wave.',
        dry='Actual critic receipt and executed frozen probes; never infer dry from checks alone.',
        strategy_delta='Observed reason and changed next approach when progress=no.')
    required = {'operation_id', 'task', 'files', 'checks_pass', 'checks_fail', 'checks_unverifiable', 'progress', 'exit_signal'}
    if measured:
        required -= {'checks_pass', 'checks_fail', 'checks_unverifiable'}
    if request.get('exit_signal') == 'yes':
        required.update(('adversarial', 'adversarial_note'))
    if objective:
        required.update(('score', 'strategy'))
    if 'dry' in template:
        required.add('dry')
    if request.get('progress') == 'no':
        required.add('strategy_delta')
    if request.get('fault') is not None or request.get('fault_outcome') is not None:
        required.update(('fault', 'fault_outcome'))
        sources.update(fault='Actual observed worker failure; references/crew.md fault vocabulary.',
                       fault_outcome='Actual recovery action paired with the observed fault.')
    missing = [dict(name=k, source=sources[k]) for k in sorted(required) if request.get(k) in (None, '')]
    for name, value in request.items():
        if value is None:
            continue
        if name in ('checks_pass', 'checks_fail', 'checks_unverifiable'):
            crew.require(type(value) is int and value >= 0, 'invalid close count: '+name)
        else:
            crew.require(isinstance(value, str) and value and '\0' not in value, 'invalid close input: '+name)
    for name, options in [('progress', ('yes', 'no')), ('exit_signal', ('yes', 'no')),
                          ('dry', ('yes', 'no')), ('adversarial', ('clear', 'finding'))]:
        crew.require(request.get(name) is None or request[name] in options, 'invalid close choice: '+name)
    if request.get('operation_id') is not None:
        crew.require(bool(store._OPERATION.fullmatch(request['operation_id'])), 'invalid close operation_id')
    argv = ['close-iteration', '--project', str(root)]
    # Fixed order is part of the existing exact-argument idempotency protocol.
    for name in ('operation_id', 'task', 'files', 'checks_pass', 'checks_fail', 'checks_unverifiable',
                 'progress', 'exit_signal', 'adversarial', 'adversarial_note', 'score', 'judge_score',
                 'strategy', 'strategy_delta', 'dry', 'error_signature', 'fault', 'fault_outcome', 'fault_note'):
        if request.get(name) is not None:
            argv.extend(('--'+name.replace('_', '-'), str(request[name])))
    if measured:
        argv.append('--checks-from-verify')
    if expected_artifact:
        argv.extend(('--expect-artifact', expected_artifact))
    if request.get('receipt') == 'yes':
        argv.append('--receipt')
    if data is None:
        missing.insert(0, dict(name='request_file', source='Write the template to '+str(path)+'; fill required nulls from real evidence, then regenerate context.'))
    return dict(path=str(path), template=template, measured_template=measured_template if measurable else None,
                values=request, missing=missing, sources=sources,
                sha256=store._hash(data) if data is not None else None), argv


def recovery_view(root, state, auto):
    pending = read_input(state/'store/pending')
    envelope = json.loads(pending)
    record = envelope.get('payload')
    crew.require(isinstance(record, dict) and envelope.get('sha256') == store._hash(store._encode(record)), 'corrupt recovery journal')
    if record.get('version') in (1, 2, 3, 6):
        record = store._close_record(state/'store/pending')
    request = read_input(state/'proposals/close-iteration.json')
    binding = dict(head=store.Store(state/'store/commits').read()[0], pending=store._hash(pending),
                   views=store.guard_digest(state), close_input=store._hash(request) if request else None, auto=auto)
    sessions, end_command = controller_view(root, state)
    binding['host_sessions'] = sessions
    revision = store._hash(store._encode(binding))
    commands = {'recover': ['bash', str(HERE/'goal_ctl.sh'), 'recover', '--project', str(root)]}
    if end_command:
        commands['end'] = end_command
    value = dict(version=2, project=str(root), revision=revision, binding=binding, next='recover-ledger',
                 actions=actions(root, revision, commands, auto),
                 recovery=dict(operation_id=record.get('operation'), intent=record.get('intent'),
                               original_arguments=record.get('arguments'),
                               source=str(state/'store/pending'), request_path=str(state/'proposals/close-iteration.json'),
                               next='Recover first, regenerate context, then retry the same request with its original ID and parameters. Recovery never replays checks.'))
    return value, commands


def initial_view(root, auto):
    info = root.stat()
    state = root/'.goal'
    current = state.stat() if state.exists() else None
    marker = read_input(state/'cleared.json') if state.exists() else None
    binding = dict(project=[info.st_dev, info.st_ino], state_exists=state.exists(), auto=auto,
                   directory=[current.st_dev, current.st_ino] if current else None,
                   cleared=store._hash(marker) if marker else None)
    revision = store._hash(store._encode(binding))
    commands = {'init': ['bash', str(HERE/'goal_ctl.sh'), 'init', '--project', str(root),
                         '--operation-id', 'context-init-'+revision[:20]]}
    return dict(version=2, project=str(root), revision=revision, binding=binding,
                execution_route=feedback.decide(dict(approved=False, scope_revision=revision)),
                next='initialize-ledger', actions=actions(root, revision, commands, auto),
                entry=dict(source='Actual host identity. Supply seconds only for an explicit time limit.',
                           missing=['backend', 'session'],
                           next='Use goal_host.py begin with those actual inputs before execution; it also initializes the ledger.')), commands


def host_input_digest(state, name):
    path = store._close_path(state, name)
    if re.fullmatch(r'ordinary-process-[a-f0-9]{32}\.json', path.name):
        # Raw process observations keep their own call IDs. The review basis
        # already collapses duplicate observations, never a changed outcome.
        host = controller_host()
        record = host.load(path)
        events = record['events']
        crew.require(record['basis'] == host.history.semantic_digest(events), 'invalid process basis')
        unknown = [e for e in events if e.get('outcome') == 'unknown']
        return store._hash(store._encode(dict(record, events=unknown)))
    return store._hash(path.read_bytes())


def execution_view(root, state, head, waves, enabled, default_policy_state=None):
    """Describe existing crew/host entrypoints without running a policy/planner."""
    graph_path = store._close_path(state, 'proposals/crew.json')
    graph_bytes = read_input(graph_path)
    # Initial display signatures are optional read hints, never action authority.
    # A read between show and submit must not revoke the map that just returned.
    # Keep the actual artifact, sessions, review evidence and trials bound.
    host_files = {str(p.relative_to(state)): host_input_digest(state, str(p.relative_to(state)))
                  for p in sorted((state/'evidence/host').glob('*.json'))
                  if p.is_symlink() or not re.fullmatch(r'method-reads-[0-9a-f]{64}\.json', p.name)}
    binding = dict(host=host_files)
    commands, details = {}, {}
    graph_input = dict(graph_path=str(graph_path),
        path_bases=dict(files=str(root), inputs=str(root), instruments=str(graph_path.parent)),
        next='Save the graph at graph_path. Use absolute instrument paths when checks live in the project; relative instruments resolve beside this JSON. Wave IDs come from begin-wave output, never a graph filename.')
    if graph_bytes is None:
        return binding, commands, details, graph_input
    binding['graph_bytes'] = store._hash(graph_bytes)
    try:
        graph, _, edges = crew.load_graph(graph_path)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        graph_input['error'] = str(exc)
        binding['graph_error'] = str(exc)
        return binding, commands, details, graph_input
    binding['graph'] = store._hash(store._encode(graph))
    path = store._close_path(state, 'proposals/execution.json')
    data = read_input(path)
    request = json.loads(data) if data else {}
    if default_policy_state is not None and 'policy_state' not in request:
        request['policy_state'] = default_policy_state
    crew.require(isinstance(request, dict) and set(request) <= {'mode', 'trial', 'policy_state', 'receipts', 'retry_note'}, 'unknown execution input fields')
    receipts = request.get('receipts', {})
    crew.require(isinstance(receipts, dict) and all(isinstance(k, str) and isinstance(v, dict)
                 and set(v) <= {'launch', 'terminal'} and all(isinstance(s, str) and s and '\0' not in s for s in v.values())
                 for k, v in receipts.items()), 'invalid execution receipt paths')
    binding['input'] = store._hash(data) if data else None
    automatic = graph['version']==2 and len(graph['jobs'])>=2
    default_mode = 'auto' if automatic else None
    draft = dict(mode=default_mode, trial='context-'+head[:20]+'-w'+str(len(waves)+1),
                 policy_state=request.get('policy_state'), receipts={})
    description = dict(graph_input, path=str(path), template=draft,
                       next='Use begin-wave for the measured auto route or select inline for serial work. Supply actual receipts only.' if automatic else
                            'Run plan, choose mode from its measured advice, and provide actual host receipt paths when available; regenerate context.',
                       ready_jobs=[task for task,deps in edges.items() if not deps])
    if not enabled:
        return binding, commands, details, description
    common = [sys.executable, '-I', str(HERE/'goal_crew.py')]
    args = ['--project', str(root), '--graph', str(graph_path)]
    if request.get('policy_state') is not None:
        policy_path = Path(request['policy_state']).resolve(strict=True)
        crew.require(policy_path.is_relative_to(state/'proposals'), 'policy must be in project proposals')
        engine = crew.evolution()
        lock = engine.policy_lock(policy_path, False)
        try:
            engine.require_settled(policy_path)
            binding['policy'] = engine.enabled_policy(policy_path)
        finally:
            os.close(lock)
        args += ['--policy-state', str(policy_path)]
    commands['plan'] = common+['plan', *args]
    active = sorted([w for w in waves if w['finished'] is None], key=lambda w: w['started'])
    if not active:
        mode, trial = request.get('mode',default_mode), request.get('trial', draft['trial'])
        if mode == 'auto' and (state/'runner.json').exists() and not crew.covered_jobs(state, graph):
            description.update(error='plan-scope-mismatch',next='Reconcile job scopes with the approved work plan.')
            return binding, commands, details, description
        crew.require(mode is None or mode in ('inline', 'crew','auto'), 'invalid execution mode')
        crew.require(isinstance(trial, str) and trial, 'invalid execution trial')
        repeated = any(w['trial'] == trial for w in waves)
        commands['begin-wave'] = common+['begin', *args, '--mode', mode, '--trial', trial] if mode and not repeated else None
        if commands['begin-wave'] and request.get('retry_note'):
            commands['begin-wave'] += ['--retry-note', request['retry_note']]
        details['begin-wave'] = dict(parameters=dict(graph=str(graph_path), mode=mode, trial=trial),
            missing=([dict(name='mode', source='plan output and controller judgment; write '+str(path))] if not mode else [])+
                    ([dict(name='trial', source='This trial already exists; use the new template for a new wave, or resume the recorded wave.')] if repeated else []), sources=[str(graph_path), str(path)])
        return binding, commands, details, description
    if len(active) > 1:
        description['error'] = 'multiple active waves; retain receipts, inspect native terminals, finish/book actual outcomes before further dispatch'
        description['active_waves'] = [w['id'] for w in active]
        return binding, {}, details, description
    wave = active[0]
    description.update(ready_jobs=crew.ready_jobs(wave),routing=wave.get('routing_evidence'))
    # Load checksummed host receipts with the existing adapter's reader.
    spec = importlib.util.spec_from_file_location('context_host', HERE/'goal_host.py')
    host = importlib.util.module_from_spec(spec); spec.loader.exec_module(host)
    folder = state/'evidence/host'
    sessions = [host.load(p) for p in sorted(folder.glob('session-*.json'))]
    sessions = [s for s in sessions if s.get('active') and s.get('project') == str(root)]
    attempts = [host.load(p) for p in sorted(folder.glob('attempt-*.json'))]
    host_command = [sys.executable, '-I', str(HERE/'goal_host.py')]
    for task, row in wave['jobs'].items():
        if row.get('reused_from') or row.get('adopted') is not None:
            continue
        found = [r for r in attempts if r['wave'] == wave['id'] and r['task'] == task]
        if not found:
            ready = row['dispatch'] is None and row['returned'] is None and all(
                wave['jobs'][d]['adopted'] is not None for d in wave['edges'][task])
            capacity = 1 if wave['mode'] == 'inline' else wave['graph']['capacity']
            ready &= sum(r['dispatch'] is not None and r['returned'] is None for r in wave['jobs'].values()) < capacity
            if ready:
                commands['prepare-'+task] = host_command+['prepare', str(root), wave['id'], task, '--session', sessions[0]['session']] if len(sessions) == 1 else None
                details['prepare-'+task] = dict(parameters=dict(wave=wave['id'], task=task), sources=[str(folder)],
                    missing=[] if len(sessions) == 1 else [dict(name='host_session', source='Bind actual host identity with goal_host.py begin; do not guess a session.')])
            continue
        crew.require(len(found) == 1, 'ambiguous host attempt')
        attempt = found[0]; ticket = attempt['id']+':'+attempt['nonce']
        phase = attempt['phase']
        if phase == 'returned':
            commands['validate-'+task] = host_command+['validate', str(root), ticket]
            if row['validations'] and row['validations'][-1]['result'] == 0:
                commands['adopt-'+task] = host_command+['adopt', str(root), ticket]
        elif phase not in ('cancelled', 'failed'):
            name = 'attach-'+task if attempt.get('agent_id') is None else 'reconcile-'+task
            kind = 'launch' if name.startswith('attach') else 'terminal'
            receipt = request.get('receipts', {}).get(task, {}).get(kind)
            if receipt:
                source = Path(receipt).resolve(strict=True)
                binding[name] = store._hash(read_input(source))
                commands[name] = host_command+(['attach', str(root), ticket, str(source)] if kind == 'launch' else ['reconcile', str(root), str(source), '--session', attempt['session'], '--backend', attempt['backend']])
            else:
                commands[name] = None
            details[name] = dict(parameters=dict(wave=wave['id'], task=task, ticket=ticket), sources=[str(folder), str(path)],
                                 missing=[] if receipt else [dict(name=kind+'_receipt', source='Actual native host '+kind+' tool result; set receipts.'+task+'.'+kind+' in '+str(path))])
    if all(r['returned'] is not None for r in wave['jobs'].values()):
        commands['finish-wave'] = common+['finish', '--project', str(root), '--wave', wave['id']]
    return binding, commands, details, description


@cache
def controller_host():
    spec = importlib.util.spec_from_file_location('context_controller', HERE/'goal_host.py')
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


def controller_view(root, state):
    host = controller_host()
    rows = [host.load(p) for p in sorted((state/'evidence/host').glob('session-*.json'))]
    current = [r for r in rows if r.get('active') and r.get('project') == str(root)]
    command = None
    if len(current) == 1:
        row = current[0]
        command = [sys.executable, '-I', str(HERE/'goal_host.py'), 'end', str(root),
                   '--session', row['session'], '--backend', row['backend']]
    return rows, command


def stamped_evidence(root, state, fd, cap):
    """Read both original Gate facts in one supervised, read-only process group."""
    observed = protected(root, ['bash', '-c',
                         'bash "$1" --digest --project "$3" && source "$2" && gp_script_freeze "$3"',
                         'goal-context-evidence', str(HERE/'goal_gate.sh'), str(HERE/'goal_parse.sh'), str(root)],
                         cap, fd, max_seconds=60)
    artifact, separator, scripts = observed['stdout'].partition('\n')
    crew.require(separator and re.fullmatch(r'v2-[0-9a-f]{64}',artifact), 'artifact digest unavailable')
    crew.require(observed['result'] == 0, 'instrument-freeze-invalid: '+observed['stderr'])
    def entries(value):
        return dict(item.rsplit('=', 1) for item in value.strip().split(';') if item and '=' in item)
    current = entries(scripts)
    frozen = entries((state/'check_freeze').read_text())
    frozen = {k: v for k, v in frozen.items() if k.endswith(('.sh', '.py', '.rb', '.js', '.mjs', '.cjs'))}
    changed = sorted(k for k in set(current) | set(frozen) if current.get(k) != frozen.get(k))
    return artifact, dict(error='check-script-tampered' if changed else None, changed=changed,
        next='Restore the exact stamped checker if the edit was accidental. If its original expectation was wrong, '
             'show the user the check, the source and the proposed correction for approval. Preserve this run and its original Gate.')


@cache
def improvement_module():
    spec = importlib.util.spec_from_file_location('context_improve', HERE/'goal_improve.py')
    improve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(improve)
    return improve


def improvement_view(root, ledger_fd):
    source = root/'.goal/proposals/improvement.json'
    if not source.exists():
        return None, {}
    improve = improvement_module()
    try:
        return improve.view(root, ledger_fd=ledger_fd)
    except (ValueError, OSError, KeyError, TypeError, improve.engine.ExperimentError) as exc:
        return dict(error=str(exc), next='repair-improvement-proposal',
                    binding=dict(input=store._hash(read_input(source)))), {}


def review_requirements(root, fd, cap, acceptance, tracked, iteration, artifact, quality_ac, visual):
    """Use the Gate's judgment checks for the next claim without running an instrument."""
    if len(tracked) == len(acceptance):
        return [], [], {}
    observed = protected(root, ['bash', '-c', 'source "$1"; shift; gp_review_status "$@"',
                               'goal-context-review', str(HERE/'goal_parse.sh'), str(root),
                               str(iteration), artifact, quality_ac], cap, fd, max_seconds=30)
    crew.require(observed['result'] == 0, 'review status unavailable: '+observed['stderr'])
    rows = {}
    for line in observed['stdout'].splitlines():
        criterion, verdict, good, bad, reason = line.split('\t', 4)
        rows[criterion] = verdict, good, bad, reason
    bound, outstanding, templates = [], [], {}
    for line in acceptance:
        criterion = line.split()[1]
        if criterion in tracked:
            continue
        external = re.search(r'\bexternal:', re.sub(r'`[^`]*`', '', line))
        if criterion in rows:
            verdict, good, bad, reason = rows[criterion]
            if visual and criterion == visual['criterion'] and visual['artifact_current'] and visual['action'] in (
                    'resolve-review-conflict', 'resolve-review-evidence'):
                outstanding.append(dict(criterion=line, status='unverifiable', reason=visual['action'],
                                        action='Resolve the finding from the frozen report and capture current evidence.',
                                        report=visual['report']))
                continue
            if verdict == 'PASS':
                bound.append(criterion)
            else:
                if reason == 'not-covered:'+criterion:
                    status = 'missing'
                elif reason.startswith(('not-covered:', 'digest-version-mismatch:')):
                    status = 'stale'
                elif reason.startswith('open-FAIL:'):
                    status = 'failed'
                elif verdict == 'UNVERIFIABLE':
                    status = 'unverifiable'
                else:
                    status = 'invalid'
                action = {
                    'missing': 'Obtain the independent verdict on this requirement and bind it.',
                    'stale': 'Review the current artifact and bind the new independent verdict.',
                    'failed': 'Repair the finding from the bound verdict before requesting another review.',
                    'unverifiable': 'Resolve the missing evidence reported by the reviewer.',
                    'invalid': 'Resolve the reported evidence problem using the original reviewer observations.',
                }[status]
                outstanding.append(dict(criterion=line, status=status, reason=reason or None, action=action,
                                        guide=str(HERE.parent/'references/packs/instrument.md')))
                if status in ('missing', 'stale', 'invalid'):
                    evidence = '<observation> artifact: <project-relative file> digest: <sha256>'
                    templates[criterion] = f'{criterion}|<PASS or FAIL>|{iteration}|{artifact}|-|{evidence}'
                    if good and bad:
                        outstanding[-1]['calibration'] = {'good': good, 'bad': bad}
                        for side, grade, fixture in [('good', 'PASS', good), ('bad', 'FAIL', bad)]:
                            key = f'{criterion}#{side}'
                            templates[key] = f'{key}|{grade}|{iteration}|{artifact}|-|<observation> artifact: {fixture} digest: <sha256>'
        if external:
            outstanding.append(dict(criterion=line, status='external', action='Obtain the external result for this '
                                    'artifact under the original contract.', guide=str(HERE.parent/'references/packs/external.md')))
    return bound, outstanding, templates


def author_contract(state):
    return dict(path=str(state/'goal.md'), already_initialized=True,
                first_step='When the requested outcome, target and evidence are clear, take the smallest useful '
                           'business action: reproduce the issue, check the source value, or make the scoped edit. '
                           'Capture any required before-change baseline first. If a missing fact would change '
                           'that action, inspect that fact, then proceed. The host already created the ledger '
                           'for this run. A missing goal.md at this stage is expected. Use the project sources '
                           'and the template below. Preserve the requested outcome, limits and permissions. '
                           'If no check was supplied, use project Read and derive observable criteria from the '
                           'original materials. Skip optional shell probes, system inventory and temporary files. '
                           'Put authorized read-only checks on AC lines. The stamp command runs all of them. '
                           'Checks start at the project root. In .goal/checks use Path.cwd() for project files. '
                           'The Gate freezes script paths named on a check command line. Write any named '
                           '.goal/checks script before approval and calibrate it; a missing internal checker '
                           'keeps approval PENDING. Read unfinished script outputs as data inside a separate checker. '
                           'Use verify_current for preflight and after edits; after approval rely on the frozen checks '
                           'instead of standalone reruns. '
                           'Calibrate every authored checker against a known good result and a plausible near miss. '
                           'Exercise the full output path, including parsing and case reporting. '
                           'For an authorized new file, use its first draft before stamping when permitted. '
                           'For an authored .goal/checks script that should fail on the starting artifact, inspect every '
                           'failed case and declare | initial: fail | before check:; an undeclared red baseline stays PENDING. '
                           'If calibration itself fails in .goal/checks/, print SELFTEST FAIL: with the cause and '
                           'exit 1. Report an unavailable observation with GOAL_EVIDENCE_MISSING: or '
                           'GOAL_PERMISSION_REQUIRED: and its cause. A normal business mismatch should fail without these markers. '
                           'Check individual facts and protected behavior, not just totals or existence. '
                           'For repeatable cases end the AC with expected: exit=0 alone. Print '
                           'GOAL_CASES all=id1,id2 failed=id2 (failed=- on success) on checker stdout only. '
                           'For qualitative criteria put the independent review rubric in the statement before '
                           'check: `<evidence command>`. The last field must be expected: judged. '
                           'Report missing evidence as unknown. '
                           'Write approved: PENDING in the draft. The edit receipt '
                           'supplies the stamp command. With explicit user authorization for automatic approval, '
                           'append --auto to that command. Consult '
                           'plugin internals when a concrete plugin error or the commission calls for it.',
                template='# Goal\n\n## Objective\n\n<outcome>\n\n## Acceptance criteria\n\n'
                         '- AC-1 | <yes/no statement> | check: `<command>` | expected: exit=0\n\n'
                         '## Approval\n\napproved: PENDING\n',
                work_plan=str(state/'work-plan.md'),
                task_line='- [ ] T1 <deliverable> | owner=controller | files=<comma-separated project-relative paths with literal spaces and no quotes>',
                next='Record the original objective and its acceptance checks, then the work-plan task line. '
                     'Keep each check command on its AC line; put multiline code in a named check script. '
                     'Confirm the expected results of newly authored checks against known examples before stamping. '
                     'Use the stamp command returned by the edit, or refresh the map after both saves.')


def compile_view(root, state, fd, auto=False, *, driver_basis=False, verification=None, prepared_review=None,
                 checking=False):
    crew.require(not (state/store.CLEAR_PENDING).exists(), 'clear-recovery-required: run goal_commands.py recover')
    if (state/'store/pending').exists():
        return recovery_view(root, state, auto)
    head = store.verify_views(state)
    contract_path = state/'goal.md'
    contract = contract_path.read_text() if contract_path.exists() else ''
    authored = bool(contract.strip())
    counters = dict(line.split('=', 1) for line in (state / 'state.rec').read_text().splitlines() if '=' in line)
    rounds = budget.iteration_budget(counters)
    cap, expired = budget.gate_limit(state, settlement=False)
    expired |= cap is not None and cap <= time.monotonic()
    runner_file = state/'runner.json'
    runner = budget.runner_data(runner_file.read_bytes()) if runner_file.exists() else None
    artifact = instruments = None
    stamped = re.search(r'^approved: [0-9a-f]{6,}', contract, re.M) is not None
    settlement_cap = budget.gate_limit(state, settlement=True)[0] if expired else cap
    if stamped:
        artifact, instruments = stamped_evidence(root, state, fd, settlement_cap)
    elif authored:
        artifact = artifact_digest(root, fd, settlement_cap)
    plan = (state / 'work-plan.md').read_text() if (state / 'work-plan.md').exists() else ''
    log = (state / 'loop-log.md').read_text()
    acceptance = [line for line in contract.splitlines() if re.match(r'^- AC-[0-9]+\b', line)]
    quality_info = quality.context(root)
    iteration = int(counters['iteration'])+1
    contract_digest = store._hash(contract.encode()) if authored else None
    coverage = quality.coverage_status(root, contract_digest, artifact, iteration) if stamped else None
    coverage_open = coverage is not None and coverage['status'] != 'passed'
    evidence_gap = (coverage or {}).get('gap')
    sessions, end_command = controller_view(root, state)
    ordinary = [s for s in sessions if s.get('active') and (
        s.get('codex_hooks') or s.get('review_transcript') or s.get('tool_checkpoint'))]
    if stamped and runner and ordinary:
        evidence_gap = checkpoint_gap(state, runner['run'], contract_digest) or evidence_gap
    control_path = state/store.CONTROL_FILE
    control_bytes = read_input(control_path)
    control = None
    if control_bytes is not None:
        spec = importlib.util.spec_from_file_location('context_control_host', HERE/'goal_host.py')
        host = importlib.util.module_from_spec(spec); spec.loader.exec_module(host)
        control = host.goal_control(root)
    paused = control is not None and control['mode'] == 'paused'
    waves = [crew.load(p) for p in sorted((state/'evidence/crew').glob('*.json'))]
    units, policies = {}, {}
    for wave in sorted(waves, key=lambda w: w['started']):
        policy_matches = True
        if wave.get('policy'):
            path = Path(wave['policy']['state'])
            engine = crew.evolution()
            lock = engine.policy_lock(path, False)
            try:
                engine.require_settled(path)
                policies[str(path)] = engine.enabled_policy(path)
                policy_matches = policies[str(path)] == wave['policy']['selection']
            finally:
                os.close(lock)
        for task, row in wave['jobs'].items():
            if not row.get('unit_key'):
                continue
            current = policy_matches and row.get('proof') is not None and row['proof'] == crew.unit_binding(root, wave['graph'], task, wave.get('policy'), ledger=state)
            units[row['unit_key']] = dict(task=task, wave=wave['id'], accepted=current,
                                         scope=list(row.get('adopted_digest') or {}),
                                         repair=row.get('repair'), fault=row.get('fault'))
    interface = state/'interfaces.md'
    crew.require(not interface.is_symlink(), 'symlink interface refused')
    binding = dict(head=head, contract=contract_digest, artifact=artifact,
                   work_plan=store._hash(plan.encode()), units=store._hash(store._encode(units)), policies=policies,
                   interfaces=store._hash(interface.read_bytes()) if interface.exists() else None, auto=auto,
                   budget=dict(contract=counters.get('deadline'), runner=store._hash(runner_file.read_bytes()) if runner else None,
                               inherited=os.environ.get('GOAL_RUNNER_MONOTONIC_END')))
    registered = [s for s in sessions if s.get('active') and s.get('delegation')]
    crew.require(len(registered)<=1, 'ambiguous driver binding')
    profiles = [s['routing_profile'] for s in sessions if s.get('active') and s.get('routing_profile')]
    crew.require(not profiles or all(p==profiles[0] for p in profiles), 'conflicting active routes')
    configuration = registered[0]['delegation'] if registered else profiles[0] if profiles else {}
    if ordinary or configuration:
        driver_host = controller_host()
        router = driver_host.module('goal_model_route')
    if configuration:
        binding['routing'] = router.digest(configuration)
    binding['verification_scope'] = runner['run'] if runner else contract_digest
    pending = {}
    if runner and (state/'evidence/host/turns').is_dir():
        pending = controller_host().pending_edits(state, runner['run'])
    close, close_argv = close_input(root, state, head, counters, contract, plan)
    binding['close_input'] = close['sha256']
    binding['evidence'] = store.guard_digest(state)
    binding['crew'] = store._hash(store._encode(waves))
    blocks = re.split(r'^## iteration\b', log, flags=re.M)
    claim_intent = len(blocks) > 1 and re.search(r'^exit_signal=yes\s*$', blocks[-1], re.M) is not None
    last_digest = re.search(r'^digest=(\S+)\s*$', blocks[-1], re.M)
    loop_feedback = ordinary_feedback(state, contract, log, artifact, binding=binding, data=verification) if stamped else None
    if pending:
        edit = next(iter(pending.values()))
        enclosed = edit.get('enclosed') or {}
        # The verifier in the exact same native command may measure the saved
        # bytes once. It cannot unseal the edit or authorize its own delivery.
        if (checking and stamped and len(pending)==1 and enclosed and edit['control']==control
                and edit['execution_route']['contract']==binding['contract']
                and feedback.permits(edit['execution_route'],'verify')
                and enclosed['verification']==binding.get('verification')
                and (crew.scope_digest(root,[enclosed['path']])[enclosed['path']] or [None])[-1]==enclosed['digest']):
            binding['enclosed_check'] = edit['tool_use_id']
        else:
            binding['pending_writes'] = sorted(r['tool_use_id'] for r in pending.values())
    # An exit declaration is not an accepted product. A rejected/stale claim
    # must expose a fresh close after repair; retry-close stays historical.
    claimed = (claim_intent and counters.get('last_reason', 'ok') == 'ok'
               and last_digest is not None and last_digest[1] == artifact)
    ticked = any(s.startswith('- [x]') for s in plan.splitlines())
    unbooked_wave = any(w['finished'] is not None and
        (w.get('book_iteration') == int(counters['iteration']) or len(blocks) == 1) for w in waves)
    unbooked = (len(blocks) == 1 and ticked) or unbooked_wave
    improvement, improvement_commands = improvement_view(root, fd)
    execution, exec_commands, exec_details, exec_input = execution_view(root, state, head, waves,
        stamped and not expired and not paused and not claimed and not unbooked,
        improvement.get('routing_state') if improvement else None)
    if prepared_review is not None:
        # Preparing a ticket writes exactly this receipt. Replay its decision
        # with every other input current, including new checks of the same bytes.
        receipt = 'evidence/host/attempt-'+prepared_review+'.json'
        crew.require(receipt in execution['host'], 'missing prepared review')
        del execution['host'][receipt]
    binding['execution'] = execution
    if improvement is not None:
        binding['improvement'] = improvement['binding']
    binding['host_sessions'] = sessions
    binding['control'] = store._hash(control_bytes) if control_bytes is not None else None
    binding['instruments'] = instruments
    binding['implementation'] = {path.name: store._hash(path.read_bytes()) for path in sorted(HERE.iterdir())
                                 if path.is_file() and path.suffix in ('.py', '.sh', '.awk')}
    binding['quality'] = store._hash(store._encode(quality_info))
    if coverage is not None:
        binding['original_review'] = store._hash(store._encode(coverage))
    if registered:
        delegate = driver_host.module('goal_delegate')
        tickets = delegate.bind(driver_host, root, binding, registered[0])
    revision = store._hash(store._encode(binding))
    commands = {'status': ['bash', str(HERE / 'goal_ctl.sh'), 'status', '--project', str(root)],
                'audit': ['bash', str(HERE / 'goal_audit.sh'), '--project', str(root)],
                'gate': ['bash', str(HERE / 'goal_gate.sh'), '--check', '--project', str(root)]}
    details = {name: dict(parameters={'project': str(root)}, sources=[str(state/'goal.md'), str(state/'state.rec')]) for name in commands}
    if authored:
        commands['verify'] = ['bash', str(HERE/'goal_gate.sh'), '--verify', '--project', str(root)]
    if not stamped and authored and not expired:
        commands['stamp'] = ['bash', str(HERE / 'goal_ctl.sh'), 'stamp', '--project', str(root)] + (['--auto'] if auto else [])
        if quality_info['error']:
            commands.pop('stamp', None)
    if expired or not authored:
        commands = {'status': commands['status']}
    objective = re.search(r'^## (?:Goal|Objective)[^\n]*\n+([^#<][^\n]*)', contract, re.M)
    review_ready = (stamped and not expired and not rounds['exhausted'] and not paused and not claimed and not unbooked_wave
                    and not instruments['error'] and not quality_info['error']
                    and not any(w['finished'] is None for w in waves))
    _, tracked = feedback.feedback_scope(contract)
    bound, outstanding, templates = ([], [], {})
    if review_ready:
        bound, outstanding, templates = review_requirements(
            root, fd, cap, acceptance, tracked, iteration, artifact,
            (quality_info['declaration'] or {}).get('ac', ''),
            (loop_feedback if loop_feedback.get('source') == 'review' else loop_feedback.get('visual_review'))
            if loop_feedback else None)
    needs_review = outstanding or coverage_open
    pending_tasks = [s for s in plan.splitlines() if s.startswith('- [ ]')]
    current = loop_feedback or {}
    seen = bool(current.get('observations'))
    has_result = seen and current.get('artifact_current')
    first = stamped and not seen and not claimed and not expired and not paused and not rounds['exhausted']
    controllers = [s for s in sessions if s.get('active')]
    baseline = bool(first and (ordinary or configuration) and len(controllers)==1
                    and driver_host.pending_checkpoint(root, controllers[0]))
    facts = dict(run=binding['verification_scope'], contract=contract_digest, artifact=artifact,
                 approved=stamped, scope_revision=revision, checks=[line.split()[1] for line in acceptance],
                 paused=paused, exhausted=rounds['exhausted'], expired=expired, gate_claim=claimed,
                 recovering=bool(binding.get('unreadable_verification') or binding.get('pending_writes')),
                 baseline_required=baseline, work_available=bool(pending_tasks) and not seen,
                 recheck=bool(binding.get('enclosed_check')),
                 work_plan=binding['work_plan'], pending_tasks=bool(pending_tasks),
                 unbooked_wave=unbooked_wave, unbooked_tasks=unbooked and bool(tracked),
                 in_flight=any(w['finished'] is None for w in waves),
                 instrument_error=(instruments or {}).get('error'), contract_error=quality_info.get('error'),
                 quality_required=quality_info['required'],
                 needs_review=bool(needs_review), evidence_gap=evidence_gap, original_review=coverage,
                 uncovered=(coverage or {}).get('uncovered'),
                 review_required=coverage is not None, bound_checks=bound,
                 other_checks=[k for k in (current.get('other_checks') or ()) if k not in bound])
    if seen:
        facts['current'] = bool(has_result)
    if has_result:
        facts.update({k:current[k] for k in ('id','focus','trend','progressing','measurement_issues','no_gain_streak',
                     'open_checks','regressed_checks','conflicts','external_pending','independent_checks') if k in current})
        if len(current.get('open_checks') or ()) > 1:
            facts['dependencies'] = check_dependencies(state)
        if current.get('external_pending') and ordinary:
            facts['independent_checks'] = independent_checks(state, current['open_checks'], current['external_pending'])
        mechanical = current
        if current.get('source') == 'review':
            facts['visual'] = current.get('visual')
            mechanical = current.get('mechanical') or {}
            facts['other_checks'] = [k for k in facts['checks'] if k not in tracked and k not in bound]
        if not tracked:
            facts['observation'] = list(bound)
        elif mechanical.get('artifact_current') and mechanical.get('open_checks') is not None:
            facts['observation'] = [key for key in tracked if key not in mechanical['open_checks']] + list(bound)
        else:
            facts['observation'] = None
    elif not tracked and stamped and (needs_review or bound) and ticked and not pending_tasks:
        facts.update(current=True, observation=list(bound), open_checks=[],
                     other_checks=[key for key in facts['checks'] if key not in bound])
    method = current.pop('_applicable_method', None)
    diagnostic = current.pop('_diagnostic', None)
    wave = exec_details.get('begin-wave', {}).get('parameters', {})
    if wave.get('mode') == 'auto' and exec_commands.get('begin-wave'):
        facts['wave_scope'] = dict(graph=execution['graph'], trial=wave['trial'], ready=exec_input['ready_jobs'])
    if method or diagnostic:
        facts['authorized_files'] = sorted(planned_files(state))
        if len(controllers) == 1:
            facts['controller'] = [controllers[0]['backend'], controllers[0]['session'], binding['control']]
        if (diagnostic and diagnostic.get('controller') == facts.get('controller')
                and improvement_module().trial_is_current(root, diagnostic['local_trial'])):
            facts.update(local_trial=diagnostic['local_trial'], before_sha256=diagnostic['before_sha256'])
    selected = feedback.decide(facts, method)
    if method and not selected.get('method_id') or diagnostic and not selected.get('diagnostic_id'):
        current.pop('instruction', None)
    next_step = feedback.ordinary_step(selected, facts)
    if stamped:
        commands['receipt'] = [sys.executable, '-I', str(HERE/'goal_context.py'), 'receipt', str(root)]
        # A complete request may be historical after a lost acknowledgement.
        # The original controller decides REPLAY and never books it twice.
        commands['close'] = ['bash', str(HERE/'goal_ctl.sh'), *close_argv] if not close['missing'] else None
        details['close'] = dict(parameters=close['values'], missing=close['missing'], sources=[close['path'], str(state/'work-plan.md')])
        if not close['missing']:
            op, intent = store._close_request(close_argv)
            prior = store._close_committed(state, op, intent)
            if prior is not None:
                details['close']['parameters'] = dict(close['values'], historical_result=prior[0]['result'])
                commands['close'] = None
                details['close']['missing'] = [dict(name='fresh_judgments', source='Use submissions.close or save a new close_input.template. The old request is available only as retry-close.')]
        if claimed:
            # Do not suggest another close/work wave after an exit declaration.
            commands.pop('close', None)
        _, snapshot = store.Store(state/'store/commits').read()
        if store._CLOSE_META in snapshot:
            meta = json.loads(snapshot[store._CLOSE_META])
            if meta.get('version') == 2:
                store._close_committed(state, meta['operation'], meta['intent'])
                commands['retry-close'] = ['bash', str(HERE/'goal_ctl.sh'), *meta['arguments']]
                details['retry-close'] = dict(parameters=dict(operation_id=meta['operation'], intent=meta['intent'],
                    original_arguments=meta['arguments'], historical_result=meta['result']),
                    sources=[str(state/'store/commits')], missing=[])
    if wave.get('mode') == 'auto':
        if not feedback.permits(selected, 'begin-wave'):
            exec_commands.pop('begin-wave',None)
            exec_input['next']='Finish the current required action before planning another wave.'
        elif exec_commands.get('begin-wave'):
            exec_commands['begin-wave'] += ['--decision', selected['decision_id']] + (['--map-auto'] if auto else [])
    commands.update(exec_commands)
    details.update(exec_details)
    if not expired:
        if not stamped:
            commands = {k: v for k, v in commands.items() if k in ('status', 'verify', 'stamp')}
        elif claimed:
            commands = {k: v for k, v in commands.items() if k in ('status', 'receipt', 'retry-close')}
        else:
            commands.pop('gate', None)
            if not claim_intent:
                commands.pop('receipt', None)
    if instruments and instruments['error']:
        commands = {k: v for k, v in commands.items() if k in ('status', 'receipt', 'close', 'retry-close')}
    if stamped and not claimed and not paused and not unbooked and not (instruments and instruments['error']):
        commands.update({k:v for k, v in improvement_commands.items()
                         if not expired or k == 'recover-improvement'})
    if 'recover-improvement' in improvement_commands:
        commands['recover-improvement'] = improvement_commands['recover-improvement']
    if end_command:
        commands['end'] = end_command
    if rounds['exhausted']:
        commands['receipt'] = [sys.executable, '-I', str(HERE/'goal_context.py'), 'receipt', str(root)]
        commands = {k:v for k, v in commands.items() if k in ('status', 'receipt', 'retry-close', 'recover-improvement', 'end')}
    if paused:
        commands = {k:v for k, v in commands.items() if k in ('status', 'receipt', 'close', 'retry-close', 'recover-improvement', 'end')}
    if evidence_gap and not (claimed or paused or expired):
        commands = {name: command for name, command in commands.items() if name in ('status', 'recover-improvement', 'end')}
    if binding.get('unreadable_verification') or binding.get('pending_writes'):
        commands = {k:v for k, v in commands.items() if k in ('status','end','recover-improvement')}
    value = dict(version=2, project=str(root), revision=revision, binding=binding,
                 goal=objective[1].strip() if objective else (contract.splitlines() or ['Goal contract not authored'])[0], stamped=stamped,
                 acceptance=acceptance,
                 iteration=counters.get('iteration'), breaker=counters.get('breaker'),
                 iteration_budget=rounds,
                 deadline_epoch=None if cap is None else time.time()+cap-time.monotonic(), deadline_monotonic=cap,
                 budget_scope=runner['scope'] if runner else 'contract-only',
                 paused=paused, claim_intent=claim_intent, claim_current=bool(claimed),
                 remaining_seconds=None if cap is None else max(0, cap-time.monotonic()),
                 expired=expired, accepted=[s for s in plan.splitlines() if s.startswith('- [x]')],
                 read_deadline=settlement_cap,
                 pending=[s for s in plan.splitlines() if s.startswith('- [ ]')],
                 accepted_units=[u for u in units.values() if u['accepted']],
                 repair_units=[u for u in units.values() if not u['accepted']], policies=policies,
                 unknown=['work-plan ticks are not acceptance; only a fresh gate decides GO'],
                 next=next_step, execution_route=selected,
                 actions=actions(root, revision, commands, auto, details),
                 settle_command=actions(root, revision, {'receipt': commands['receipt']}, auto)['receipt']['command'] if 'receipt' in commands else None,
                 evidence=dict(contract=str(state/'goal.md'), ledger=str(state/'store/commits'),
                               log=str(state/'loop-log.md'), host=str(state/'evidence/host')))
    if instruments:
        value['instruments'] = instruments
    if binding.get('unreadable_verification'):
        value['recovery'] = dict(reason='Original verification evidence is unreadable or belongs to another run. '
                                 'Keep the receipt and reconcile it with its originating build.')
    if binding.get('pending_writes'):
        value['recovery'] = dict(reason='Await the original native write or use recover for a lost return.',
                                 pending_writes=binding['pending_writes'])
    if loop_feedback is not None:
        # Historical measurements remain visible. Only the current decision
        # can describe the next action, including after a product revision.
        loop_feedback.update(execution_route=selected, action=selected['action'])
        if hint := feedback.direction_hint(selected,loop_feedback.get('focus')):
            loop_feedback['instruction'] = hint
        value['loop_feedback'] = loop_feedback
    if improvement is not None:
        rows = verification_records(verification_receipt(verification if verification is not None else
                                    read_input(store._close_path(state, VERIFICATION_FEEDBACK))),
                                    binding['contract'])
        if status := improvement_module().local_status(root, rows):
            origin = improvement_module().pending_trial(rows)
            if (not selected.get('diagnostic_id') or paused or expired or rounds['exhausted'] or not origin or origin['artifact'] != artifact
                    or origin['controller'] not in [[r['backend'], r['session'], binding['control']]
                                                    for r in sessions if r.get('active')]):
                status['next'] = None
            value['local_trial'] = status
    if 'verify' in commands:
        verify = [sys.executable, '-I', str(HERE/'goal_context.py'), 'verify', str(root), binding['verification_scope']]
        value['verify_current'] = shlex.join(verify+(['--auto'] if auto else []))
    if improvement is not None:
        value['improvement'] = improvement
    if end_command:
        value['session_end'] = dict(action='end', completion_verified=False,
            next='Use end when stopping this goal. It retains receipts and the original budget, requests worker cancellation, and releases the controller. Interrupt native workers and observe their terminal receipts separately.')
    if quality_info['required'] or quality_info['original_requests'] or quality_info['error']:
        value['quality'] = quality_info
    if stamped and not claimed:
        value['close_input'] = {k: v for k, v in close.items() if k != 'values' or close['sha256'] is not None}
        value['implementation'] = dict(tasks=value['pending'], source=str(state/'work-plan.md'),
            judgment=('Implement the named scope and perform actual review; submit judgments with submissions.close. '
                      'The original verifier measures eligible counts; other contracts still require actual check observations. '
                      'Legacy close_input remains available. Ticks and worker reports never supply PASS or clear.'))
    if exec_input:
        value['execution_input'] = exec_input
    if not authored and not expired:
        value['author_contract'] = author_contract(state)
        if len(quality_info['original_requests']) == 1:
            request = quality_info['original_requests'][0]
            record = json.loads(quality.read_file(root, request['source']))['payload']
            value['author_contract'] = controller_host().ordinary_author(
                root, request['text'], record.get('initial_files') or {})
    # Submission consumes the observed revision before writing the supplied
    # intent. The caller need not write a proposal and acquire a second map.
    # Existing mapped actions remain available for compatibility and recovery.
    submissions = {}
    for action in ('stamp', 'close'):
        if action not in commands:
            continue
        command = [sys.executable, '-I', str(HERE/'goal_context.py'), 'submit', str(root), revision, action]
        if auto:
            command.append('--auto')
        if action == 'close':
            command.extend(('--input', '-'))
        template = (close['measured_template'] or close['template']) if action == 'close' else {}
        submissions[action] = dict(command=shlex.join(command),
            template={name: None for name, value in template.items() if value is None},
            source='Actual controller judgments; original checks, approval, recovery and Gate still apply.')
        if action == 'stamp' and len(ordinary) == 1:
            submissions[action].update(draft_advice(root, state, ordinary[0], acceptance, plan))
        if action == 'close':
            submissions[action]['source'] += (' Supply only the missing judgments in submissions.close.template '
                                              'as one JSON object on stdin. '
                                              'Do not copy the separate close_input file template.')
            submissions[action]['fields'] = {name: close['sources'][name] for name in submissions[action]['template']}
            if bound:
                submissions[action]['bound_verdicts'] = bound
            if feedback.selected(value, 'submit') and bound and len(tracked)+len(bound) == len(acceptance):
                submissions[action]['observed_counts'] = dict(checks_pass=len(tracked)+len(bound),
                                                              checks_fail=0, checks_unverifiable=0)
            if needs_review:
                review = dict(requirements=outstanding, iteration=iteration, artifact=artifact)
                if coverage_open:
                    review['coverage'] = coverage
                active_sessions = [session for session in sessions if session.get('active')]
                # The final request-coverage review cannot close a known failed
                # revision. Preserve separate judgments and their calibration.
                authorized_review = feedback.selected(value, 'review','request-review')
                desktop = state/'evidence/host/desktop-delivery.json'
                if desktop.exists():
                    delivery = controller_host().module('goal_delivery')
                    invitation = delivery.review_request(delivery.current(root))
                    authorized_review = bool(invitation.get('prepare_review')
                                             and invitation.get('review',{}).get('artifact') == artifact)
                if (loop_feedback and loop_feedback['source'] == 'verify'
                        and loop_feedback['artifact_current'] and loop_feedback['open_checks']):
                    review['pending_checks'] = loop_feedback['open_checks']
                    review['dispatch'] = ('Repair the open checks and run verify_current on the saved revision. '
                                          'Request the final coverage review after the mechanical checks pass.')
                elif (authorized_review and (templates or coverage_open) and (not coverage_open or coverage['status'] == 'pending')
                        and len(active_sessions) == 1
                        and (active_sessions[0]['backend'] == 'claude' or active_sessions[0].get('codex_hooks'))):
                    prepare = [sys.executable, '-I', str(HERE/'goal_host.py'), 'prepare-review', str(root), revision]
                    review['prepare_command'] = shlex.join(prepare+(['--auto'] if auto else []))
                    origin = (runner or {}).get('origin') or {}
                    review['native_binding'] = quality.native_review_supported(origin, quality_info, contract)
                    review['dispatch'] = ('Run prepare_command. Use next_command or an in-flight handle when returned. A fresh ticket has header and role for the Agent call. '
                                          'Keep the reviewed artifact fixed. ' +
                                          ('Follow CONTEXT: REVIEW from the tool return.' if review['native_binding']
                                           else 'Use the returned observation with the named bind command.'))
                    if active_sessions[0].get('codex_hooks'):
                        review['dispatch'] = ('Run prepare_command. Send its exact spawn_message to a fresh Codex '
                                              'reviewer without inherited context. For collaboration.spawn_agent copy '
                                              'task_name from the ticket verbatim and use fork_turns="none". Wait for its native terminal '
                                              'result, then use CONTEXT: REVIEW or refresh this map.')
                if authorized_review and templates and not review.get('native_binding'):
                    show = [sys.executable, '-I', str(HERE/'goal_context.py'), 'show', str(root), '--brief']
                    review['bind'] = dict(
                        command=shlex.join(['bash', str(HERE/'goal_ctl.sh'), 'bind', '--project', str(root)]),
                        rows=templates, source='Send the completed rows on stdin using the actual independent reviewer '
                        'observations and file SHA-256. Keep each row on one line. Submit the valid calibration grades '
                        'with the judgment when declared. Use a fresh reviewer when no valid observation is available.',
                        after=shlex.join(show+(['--auto'] if auto else [])))
                submissions[action]['review'] = review
    planned_tasks = PLAN_SCOPE.findall(plan)
    if (review_ready and feedback.selected(value, 'submit') and not value['pending']
            and not waves and not quality_info['declaration'] and not feedback.SPECIALIZED.search(contract)
            and acceptance and len(set(tracked) | set(bound)) == len(acceptance)
            and planned_tasks and len(planned_tasks) == len(value['accepted'])):
        paths = dict.fromkeys(name.strip() for _, names in planned_tasks for name in names.split(',') if name.strip())
        command = [sys.executable, '-I', str(HERE/'goal_context.py'), 'submit', str(root), revision, 'deliver']
        submissions['deliver'] = dict(command=shlex.join(command+(['--auto'] if auto else [])),
            scope=dict(task=planned_tasks[-1][0], files=','.join(paths)),
            review='When the actual final review finds the artifact ready, append --review-note with the check and its observation as one quoted argument.')
        if coverage and coverage['status'] == 'passed':
            receipt = coverage['receipts'][0]
            note = (f'Independent original-request review {receipt} passed '
                    f'{len(coverage["observations"])} recorded obligations on {artifact}.')
            submissions['deliver']['ready_command'] = shlex.join(
                [*command, *(['--auto'] if auto else []), '--review-note', note])
    if submissions:
        value['submissions'] = submissions
    if next_step == 'report-evidence-gap':
        value['evidence_gap'] = evidence_gap
    if not paused and ordinary and not (state/'evidence/host/desktop-delivery.json').exists():
        delivery = submissions.get('deliver', {}).get('ready_command')
        if feedback.selected(value,'receipt') and 'receipt' in commands:
            delivery = shlex.join(commands['receipt'])
        if delivery or next_step == 'report-evidence-gap':
            value['actions'].pop('end', None)
            value.pop('session_end', None)
        if delivery:
            value['next_command'] = delivery
    if selected['action'] in ('wait', 'resolve-check-evidence'):
        commands.pop('begin-wave', None)
        value['actions'].pop('begin-wave', None)
    if loop_feedback and selected['action'] not in ('repair', 'diagnose', 'change-approach', 'resolve-check-evidence'):
        loop_feedback.pop('instruction', None)
    if selected['reason_code']=='required-initial':
        value['submissions'] = {}
        for key in set(commands)-{'verify','status'}:
            commands.pop(key,None)
            value['actions'].pop(key,None)
    if ordinary or configuration:
        if stamped and not feedback.SPECIALIZED.search(contract):
            value['evaluation'] = quality.evaluation(acceptance, tracked, loop_feedback, bound, outstanding)
        objective_view = router.view(value, configuration)
        objective_view.update(deliverables=sorted({name.strip() for _, names in planned_tasks
                                                   for name in names.split(',') if name.strip()}),
                              exit_policy=next((line for line in contract.splitlines() if line.startswith('exit:')), None),
                              method_scope='goal' if any(s.get('method_scope') == 'goal' for s in ordinary) else None)
        value['objective_view'] = objective_view
        if configuration and not driver_basis:
            delegate = delegate if registered else driver_host.module('goal_delegate')
            available = delegate.availability(driver_host, value, registered[0] if registered else {}, tickets if registered else [])
            execution = feedback.bind_execution(selected, available)
            if execution is not selected:
                value['execution_route'] = execution
                delegate.attach(feedback, root, value, commands, available)
    if (commands.get('close') and close['values'].get('exit_signal') == 'yes'
            and not feedback.claim_step(value, 'close')):
        # The file is still a request, never a separate source of authority.
        commands.pop('close')
        value['actions'].pop('close', None)
    return value, commands


def prepared_review_current(project, row):
    """Only revalidate an unlaunched review. Never export the replay's commands."""
    with access(project, recovery=True, verify=False) as (root, state, fd):
        view, _ = compile_view(root, state, fd, row['review_auto'], prepared_review=row['id'])
        return feedback.current_plan(view) == row['execution_route']


def show(project, auto=False):
    root = Path(project).resolve(strict=True)
    if not (root/'.goal').exists():
        return initial_view(root, auto)[0]
    # compile_view validates the views immediately, under this same lock.
    with access(project, recovery=True, verify=False) as (root, state, fd):
        if (state/store.CLEAR_PENDING).exists():
            command = shlex.join([sys.executable, '-I', str(HERE/'goal_commands.py'), 'recover', '--project', str(root)])
            return dict(version=2, project=str(root), next='recover-clear',
                        actions={'recover': dict(command=command, executes=command)},
                        recovery=dict(source=str(state/store.CLEAR_PENDING), next='Finish the same archive; no checks or external tools are replayed.'))
        if store.empty_ledger(state):
            return initial_view(root, auto)[0]
        value, _ = compile_view(root, state, fd, auto)
        return value


def brief_view(value):
    """Presentation only: run always recompiles the complete binding under lock."""
    result = {k: v for k, v in value.items() if k != 'binding'}
    if 'close_input' in result:
        # Missing fields already carry their evidence source. Keep the exact
        # submitted values visible, including after an interrupted request.
        result['close_input'] = {k: v for k, v in result['close_input'].items()
                                 if k != 'sources'}
    return result


def entry_view(value):
    if (not feedback.selected(value,'prepare') or 'author_contract' not in value
            or value.get('accepted') or value.get('pending') or value.get('quality', {}).get('required')):
        return brief_view(value)
    return {key: value[key] for key in ('project', 'next', 'author_contract', 'deadline_monotonic', 'expired', 'objective_view', 'execution_route') if key in value}


def verification_handoff(root, state, fd, summary, auto, *, verification=None):
    fresh, _ = compile_view(root, state, fd, auto, verification=verification)
    for key in ('submit','deliver','next_command','execution_route'):
        summary.pop(key, None)
    route = feedback.current_plan(fresh)
    if not route:
        summary.pop('verify',None)
        summary.update(next='wait', action='wait', instruction='Refresh the current map before further work.')
        return
    summary.update(next=fresh['next'], execution_route=route, action=route['action'])
    if gap := fresh.get('evidence_gap'):
        summary.update(evidence_gap=gap, action='report-gap', instruction=gap['instruction'])
        return
    if route['action'] in ('dispatch','wait'):
        summary.pop('verify',None)
        summary.update(next=route['reason_code'], instruction='Wait for the outstanding operation or capability. Do not edit or launch a second worker.')
        for step in ('delegate','collect'):
            if feedback.projected(fresh, step) and (mapped := fresh.get(step+'_command')):
                summary.update(next_command=mapped, instruction='Run only this worker command. Keep the same ticket.')
        return
    if feedback.selected(fresh,'review','request-review','submit','account'):
        summary.pop('instruction',None)
        ordinary = any(s.get('active') and s.get('method_scope') == 'goal'
                       for s in fresh['binding']['host_sessions'])
        if ordinary:
            summary['evidence_policy'] = (
                'Use the saved results for this revision. Before optional probes, inspect the source and '
                'let independent review identify any concrete gap. Avoid scratch files and shell experiments. '
                'Preserve mandatory runtime checks and report missing evidence.')
        if fresh['pending'] and ordinary:
            summary.update(next='finish-work-plan', pending_tasks=fresh['pending'],
                           plan=str(state/'work-plan.md'), after_plan_edit=fresh['verify_current'],
                           instruction='Check that each task is actually complete. Mark only finished tasks '
                                       'with [x] using Edit. Follow the edit handoff for independent review. '
                                       'If the handoff is missing, run after_plan_edit.')
            return
        summary['submit'] = fresh['submissions']['close']
        if (ordinary and feedback.selected(fresh,'review','request-review')
                and not fresh['pending'] and not fresh.get('paused') and not fresh.get('expired')
                and not fresh.get('iteration_budget', {}).get('exhausted')
                and (prepare := summary['submit'].get('review', {}).get('prepare_command'))):
            summary.update(next_command=prepare, instruction='Prepare the independent review on these files now. '
                           'Use its returned ticket. The original Gate still decides delivery.')
        if feedback.selected(fresh,'submit') and 'deliver' in fresh['submissions']:
            summary['deliver'] = fresh['submissions']['deliver']
            if command := summary['deliver'].get('ready_command'):
                summary['next_command'] = command
        if fresh['pending']:
            summary['pending_tasks'] = fresh['pending']
            summary['plan'] = str(state/'work-plan.md')
            summary['after_plan_edit'] = fresh['verify_current']
    elif feedback.selected(fresh,'repair-review'):
        summary['coverage'] = fresh['submissions']['close']['review']['coverage']


def check_graph(state):
    """Require an explicit AC-to-job mapping in the existing v2 plan."""
    graph_path = store._close_path(state, 'proposals/crew.json')
    if not graph_path.is_file() or not (state/'work-plan.md').is_file():
        return {}, {}
    try:
        graph, jobs, edges = crew.load_graph(graph_path)
    except (ValueError, KeyError, TypeError, OSError):
        return {}, {}
    if graph['version'] != 2:
        return {}, {}
    rows = (state/'work-plan.md').read_text().splitlines()
    bindings = {}
    for job in jobs:
        matches = [line for line in rows if re.match(r'^- \[[ x]\] '+job['id']+r'\b', line)]
        if len(matches) != 1 or set(job['files']) != {f.strip() for _,files in PLAN_SCOPE.findall(matches[0]) for f in files.split(',')}:
            return {}, {}
        checks = re.findall(r'\bAC-\d+\b', matches[0])
        for ac in checks:
            if ac in bindings:
                return {}, {}
            bindings[ac] = job['id']
    if not all((state.parent/name).is_file() and (state.parent/name).resolve() == state.parent/name
               for name in graph['inputs']):
        return {}, {}
    return bindings, edges


def check_dependencies(state):
    bindings, edges = check_graph(state)
    return {key:[parent for parent, source in bindings.items() if source in edges[job]]
            for key, job in bindings.items() if edges[job]}


def independent_checks(state, opened, blocked):
    bindings, edges = check_graph(state)
    if not blocked or not set(blocked) <= bindings.keys():
        return []
    # Writing an ancestor can invalidate a pending consumer. Exclude the
    # entire upstream closure, even when the producer is itself ready.
    waiting = {bindings[k] for k in blocked}
    stack = list(waiting)
    while stack:
        deps = edges[stack.pop()] - waiting
        stack.extend(deps)
        waiting.update(deps)
    return [k for k in opened or () if k in bindings and bindings[k] not in waiting
            and not edges[bindings[k]]]


def verify_with_feedback(root, state, fd, command, value):
    binding = value['binding']
    artifact = binding['artifact']
    path = store._close_path(state, VERIFICATION_FEEDBACK)
    before = read_input(path)
    saved = verification_receipt(before, writable=True)
    controllers = [row for row in binding['host_sessions'] if row.get('active')]
    checkpoint = None
    if len(controllers) == 1 and any(controllers[0].get(k) for k in (
            'codex_hooks','review_transcript','tool_checkpoint')) and not any(
            row.get('entry_checkpoint') for row in verification_records(saved, binding['contract'])):
        checkpoint = controller_host().entry_checkpoint(root, controllers[0])
    started = time.time()
    result = protected(root, [*command, '--expect-artifact', artifact], value['deadline_monotonic'], fd, 'exclusive-read')
    sys.stdout.write(result['stdout'])
    sys.stderr.write(result['stderr'])
    if result['result'] in (0, 2, 124):
        contract = (state/'goal.md').read_text()
        crew.require(store._hash(contract.encode()) == binding['contract'] and store.verify_views(state) == binding['head']
                     and read_input(store._close_path(state, VERIFICATION_FEEDBACK)) == before,
                     'verification evidence changed during the check')
        contract_ids, ids = feedback.feedback_scope(contract)
        output = result['stdout'] + '\n' + result['stderr']
        measured = feedback.observation(ids, output, result['result'], contract_ids=contract_ids)
        runner = state/'runner.json'
        run = budget.runner_data(runner.read_bytes())['run'] if runner.exists() else saved.get('run') or uuid.uuid4().hex
        crew.require(saved.get('run', run) == run, 'verification receipt belongs to another run')
        history = saved.get('observations', [])
        crew.require(saved.get('contract', binding['contract']) == binding['contract']
                     or all('contract' in row for row in history), 'unbound legacy history requires its original build')
        observations = verification_records(saved, binding['contract'])
        controller = None
        if len(controllers) == 1:
            controller = [controllers[0]['backend'], controllers[0]['session'], binding['control']]
        event = dict(id=uuid.uuid4().hex, run=run, contract=binding['contract'], controller=controller, source='tool', started=started,
                     iteration=int(value['iteration'])+1, artifact=artifact, at=time.time(), observation=measured, operations=[])
        origin = feedback.current_plan(value)
        if feedback.permits(origin, 'verify'):
            event['origin'] = dict(execution_route=origin, step=next(s for s in origin['steps'] if s['kind']=='verify'))
        else:
            event['origin'] = dict(source='explicit-check', scope=binding['verification_scope'])
        if checkpoint is not None:
            event['entry_checkpoint'] = checkpoint
        event['work_key'] = feedback.decision_digest([run, controller, binding['contract'], artifact, contract_ids])
        event['input_receipt'] = history[-1]['id'] if history else None
        event['checks'] = contract_ids
        previous = feedback.reserve_origin(history, event) or {}
        observations.append(event)
        recent = feedback.ledger(state, contract, (state/'loop-log.md').read_text(),
                                 verifications=observations, artifact=artifact, record=event)
        review = feedback.visual_feedback([row for row in observations if row.get('visual')], artifact)
        recent = choose_feedback(recent, review)
        if recent is None:
            action = 'review' if result['result'] == 0 else 'observe'
            recent = dict(feedback.evaluate([], []), action=action, other_checks=contract_ids)
        external = {}
        for line in output.splitlines():
            match = feedback.VERIFY_ROW.fullmatch(line)
            if match and match[3] == 'DEFERRED' and match[2] in contract_ids:
                external[match[2]] = match[4]
        if external:
            event['external_pending'] = external
            # A controller-less local-only checker can repair its own bound floor.
            # In a native run require an existing graph and disjoint ready work.
            if not controllers and not value['pending']:
                event['independent_checks'] = [k for k in recent['open_checks'] if k not in external]
            else:
                event['independent_checks'] = independent_checks(state, recent['open_checks'], external)
            if (not recent['open_checks'] and not value['pending']
                    and not (set(recent['other_checks']) - external.keys())):
                recent = dict(recent, action='wait')
        fields = ('action', 'trend', 'no_gain_streak', 'open_checks', 'regressed_checks', 'failing_cases', 'failing_metrics', 'other_checks')
        summary = {key: recent[key] for key in fields}
        if len(recent.get('open_checks') or ()) > 1:
            event['dependencies'] = recent['dependencies'] = check_dependencies(state)
        if recent.get('progressing'):
            event['progressing'] = recent['progressing']
        if result['result'] != 0 and (issues := feedback.measurement_issues(output, contract_ids)):
            summary.update(measurement_issues=issues, action='resolve-check-evidence')
            event['guidance'] = feedback.issue_guidance(issues)
        event.update(summary)
        if previous:
            if 'pending_tool' not in previous and all('completed_at' in step for step in previous.get('operations', [])):
                previous.setdefault('next', dict(kind='check', at=started, decision=event['id'], predecessor=previous['id']))
            feedback.bind_outcome(previous, event)
        details = feedback.verifier_details(output, measured, ids)
        if details:
            event['details'] = details
        focus = feedback.repair_focus(recent, details)
        if focus:
            criterion = focus['criterion']
            focus['requirement'] = next(line for line in value['acceptance'] if line.split()[1] == criterion)
            if previous.get('outcome', {}).get('decision') == event['id']:
                focus['prior'] = feedback.prior_attempt(previous, previous['artifact'] == artifact)
            event['focus'] = summary['focus'] = focus
        close = value.get('submissions', {}).get('close', {})
        review = close.get('review') or {}
        coverage = review.get('coverage') or {}
        bound = close.get('bound_verdicts', [])
        event.update(checks=contract_ids, approved=value['stamped'], current=True,
                     authorized_files=sorted(planned_files(state)),
                     bound_checks=bound, pending_tasks=bool(value['pending']),
                     other_checks=[k for k in recent['other_checks'] if k not in bound],
                     original_review=coverage, needs_review=bool(review) or bool(set(recent['other_checks']) - set(bound)),
                     uncovered=coverage.get('uncovered'), evidence_gap=value.get('evidence_gap'))
        originals = value.get('quality', {}).get('original_requests', [])
        request = '\n'.join(row['text'] for row in originals) if originals else value['goal']
        feedback.freeze_decision(event, run=run, contract=binding['contract'], objective=request,
                                 requirements=value['acceptance'], previous=history, pending=value['pending'],
                                 control=dict(paused=value['paused'], expired=value['expired'],
                                              exhausted=value['iteration_budget']['exhausted'],
                                              in_flight=(value.get('execution_route') or {}).get('reason_code') == 'pending',
                                              deadline=value['deadline_epoch']))
        exclusive = (state/'proposals/improvement.json').exists()
        enabled = (not exclusive and 'measurement_issues' not in event and len(controllers) == 1
                   and controllers[0].get('method_scope') == 'goal' and not value['iteration_budget']['exhausted']
                   and not external)
        if previous.get('method_work') or enabled and feedback.case_results(measured):
            instruction = method_module().decide(root, history, event, event['authorized_files'], enabled=enabled)
            if instruction:
                event['guidance'] = instruction
        if exclusive or any(row.get('local_trial') for row in history):
            improve = improvement_module()
            trial = improve.local_check(root, observations, event, run, binding['contract'], ledger_fd=fd,
                                        allow_offer=not value['iteration_budget']['exhausted'],
                                        publish=lambda: save_verification(path, run, binding['contract'], [*history, event]))
            if trial and 'result' not in trial:
                event['baseline_action'] = event['action']
                event['guidance'] = improve.trial_guidance(trial)
            if status := improve.local_status(root, observations):
                summary['local_trial'] = status
        selected = feedback.apply_route(event)
        if event.get('method_outcome'):
            summary['method_outcome'] = event['method_outcome']
        summary['execution_route'] = selected
        if selected['reason_code'] == 'independent-local-check':
            event['guidance'] = 'Repair only '+selected['target']+'. Keep external requirements pending.'
        summary['action'] = selected['action']
        if event.get('guidance'):
            summary['instruction'] = event['guidance']
            if selected['reason_code'] == 'repeat-unchanged' and controllers and controllers[0].get('review_transcript'):
                summary['instruction'] += controller_host().module('goal_ordinary').repeat_advice(selected)
        recent = dict(recent,action=selected['action'])
        summary.update(artifact=artifact, decision=event['id'], verify=value['verify_current'],
                       next=feedback.REPAIR_STEPS.get(recent['action']))
        if recent.get('report'):
            summary.update(report=recent['report'], conflicts=recent['conflicts'])
        if recent['action'] == 'wait':
            if selected['reason_code'] == 'external':
                summary.update(next='wait-for-external-result', external_pending=external,
                               instruction='Use the registered source and its freshness window for the next observation.')
            else:
                summary.update(next='wait', instruction='Respect the current control or pending operation. Refresh before resuming.')
        rows = [*history, event]
        try:
            if recent['action'] in ('review', 'account', 'submit', 'repair-review') or (
                    recent['action'] in ('repair','change-approach','diagnose')
                    and any(s.get('active') and (s.get('delegation') or s.get('routing_profile'))
                            for s in binding['host_sessions'])):
                verification_handoff(root, state, fd, summary, binding['auto'],
                                     verification=verification_bytes(run, binding['contract'], rows))
                if route := summary.get('execution_route'):
                    event.update(execution_route=route, action=route['action'],
                                 expected_observation=route['expected_observation'])
        finally:
            # Keep the raw observation on a failed projection. Publish the
            # actual offer and its underlying measurement before any handoff.
            save_verification(path, run, binding['contract'], rows)
        print('CONTEXT: FEEDBACK ' + json.dumps(summary, ensure_ascii=False))
    return result['result']


def run(project, revision, action, auto=False, *, current_check=False):
    if action == 'stamp' and not current_check:
        # Both commands advertised in the action map must run the same draft
        # checks, under the same lock and revision, before approval.
        return submit(project, revision, action, {}, auto=auto)
    if action != 'verify':
        return run_bound_action(project, revision, action, auto, current_check=current_check)
    # The ordinary Gate checks the entire current contract. All concurrent requests
    # share its evidence directory while the owner verifies the original binding.
    root = Path(project).resolve(strict=True)
    directory = store._close_path(root/'.goal', VERIFICATION_FEEDBACK).parent
    handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            store.fcntl.flock(handle, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
        except BlockingIOError:
            print('CONTEXT: Current verification is in flight. Use its result at '+str(directory/'verification-feedback.json')
                  +'. Recheck changed inputs after its return.')
            return 75
        os.set_inheritable(handle, True)
        return run_bound_action(project, revision, action, auto, current_check=current_check)
    finally:
        os.close(handle)


def revision_matches(value, revision, action):
    if value['revision'] == revision:
        return True
    # An explicit --auto on a stamp authorizes approval of the mapped draft.
    # Reconstruct the manual map's key without overlooking any other change.
    binding = value.get('binding', {})
    return (action == 'stamp' and binding.get('auto') is True
            and store._hash(store._encode(dict(binding, auto=False))) == revision)


def require_current_action(root, value, revision, action):
    if not revision_matches(value, revision, action):
        # A stale submission cannot carry authority into the next revision.
        refresh = shlex.join([sys.executable, '-I', str(HERE/'goal_context.py'), 'show', str(root), '--brief'])
        raise ValueError('stale-context: the project or goal changed. No action ran. '
                         'Inspect the current map and recheck the request before resubmitting.\n'+refresh)


CHECK_SCRIPT_SUFFIXES = ('.sh', '.py', '.rb', '.js', '.mjs', '.cjs')


def internal_checker_refs(root, acceptance):
    """Return ACs and tokens naming scripts under .goal/checks."""
    root = Path(root)
    instruments = (root/'.goal/checks').resolve()
    found = []
    for line in acceptance or ():
        key = next((part for part in line.split() if re.fullmatch(r'AC-[0-9]+', part)), None)
        if not key:
            continue
        for field in re.findall(r'(?:^|\|)\s*(?:check|probe|external):\s*`([^`]*)`', line):
            try:
                argv = shlex.split(field)
            except ValueError:
                continue
            for token in argv:
                if not token.endswith(CHECK_SCRIPT_SUFFIXES):
                    continue
                path = Path(token)
                target = (path if path.is_absolute() else root/path).resolve()
                if target.is_relative_to(instruments):
                    found.append((key, token))
    return sorted(set(found), key=lambda row: (int(row[0].split('-')[1]), row[1]))


def missing_internal_checkers(root, acceptance):
    """Return contract ACs naming .goal/checks scripts that do not exist yet."""
    root = Path(root)
    missing = []
    for key, token in internal_checker_refs(root, acceptance):
        path = Path(token)
        target = (path if path.is_absolute() else root/path).resolve()
        if not target.is_file():
            missing.append((key, token))
    return missing


def missing_checker_instruction(missing):
    places = ', '.join(key+' ('+path+')' for key, path in missing)
    return ('Before approval, write and calibrate the missing internal checker: '+places+'. '
            'A named .goal/checks script must exist at stamp; creating it after approval would change '
            'the frozen instrument set. Approval remains PENDING. Refresh the map after saving the checker.')


def guard_draft(value):
    if value.get('stamped'):
        return
    if missing := missing_internal_checkers(value.get('project', ''), value.get('acceptance', ())):
        raise ValueError(missing_checker_instruction(missing))
    for owner in value.get('binding', {}).get('host_sessions', []):
        request = owner.get('request') or ''
        if not request:
            continue
        forbidden = controller_host().module('goal_ordinary').forbidden_before(request)
        for line in value.get('acceptance', []):
            if any(cmd in check for check in re.findall(r'check: *`([^`]+)`', line) for cmd in forbidden):
                raise ValueError('Pre-edit check prohibited by original request. Stamp runs the checks. '
                                 'Resolve the ordering conflict before approval.')


def run_bound_action(project, revision, action, auto, *, current_check):
    # The lock is retained across exec, so a cooperating ledger writer cannot
    # change the validated revision before the existing command consumes it.
    if action == 'init':
        root = Path(project).resolve(strict=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            store.fcntl.flock(fd, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
            crew.require(store.empty_ledger(root/'.goal'), 'stale-context: ledger already initialized')
            value, commands = initial_view(root, auto)
            crew.require(value['revision'] == revision, 'stale-context: regenerate context')
            os.execvp(commands[action][0], commands[action])
        finally:
            os.close(fd)
    with access(project, write=action in ('stamp', 'gate', 'verify', 'close', 'retry-close', 'receipt', 'recover'), recovery=action in ('recover', 'end'), verify=False) as (root, state, fd):
        value, commands = compile_view(root, state, fd, auto, checking=current_check)
        if action in ('stamp','verify','gate'):
            guard_draft(value)
        if current_check:
            crew.require(action == 'verify' and revision and value.get('binding', {}).get('verification_scope') == revision,
                         'stale-check: use the current goal check command')
        else:
            require_current_action(root, value, revision, action)
        if action == 'verify' and (gap := value.get('evidence_gap')):
            raise ValueError(gap['instruction'])
        if action == 'verify' and value.get('stamped'):
            plan = feedback.current_plan(value)
            crew.require(plan and plan.get('reason_code') != 'control',
                         'action unavailable; no current decision authorizes this check')
        if action == 'begin-wave' and '--decision' in (commands.get(action) or ()):
            crew.require(feedback.projected(value,'begin-wave'), 'automatic wave no longer authorized')
        if action not in ('recover', 'end'):
            _, expired_now = budget.gate_limit(state, settlement=False)
            value['expired'] = value.get('expired', False) or expired_now
        if action == 'verify' and (value.get('instruments') or {}).get('error') and not value.get('expired'):
            instruments = value['instruments']
            raise ValueError(instruments['error']+': '+', '.join(instruments['changed'])+'. '+instruments['next'])
        crew.require(action in commands and commands[action] is not None and (not value.get('expired') or action in ('status', 'close', 'retry-close', 'receipt', 'recover', 'recover-improvement', 'end')),
                     'action unavailable; settle with goal_context.py receipt')
        submissions = value.get('submissions', {})
        if action == 'close' and value['close_input']['values'].get('exit_signal') == 'yes':
            crew.require(feedback.claim_step(value, 'close'), 'action unavailable; no current step for this claim')
        if action == 'verify' and value['stamped'] and (value.get('loop_feedback') is not None
                or 'deliver' in submissions or 'review' in submissions.get('close', {})):
            return verify_with_feedback(root, state, fd, commands[action], value)
        os.set_inheritable(fd, True)
        env = dict(os.environ, GOAL_ACCESS_FD=str(fd), GOAL_ACCESS_OWNER_PID=str(os.getpid()),
                   GOAL_ACCESS_EXEC_PID=str(os.getpid()), GOAL_ACCESS_MODE='write' if action in ('stamp', 'close', 'retry-close', 'receipt', 'recover') else
                   'exclusive-read' if action in ('gate', 'verify') else 'read')
        # Preserve any actual inherited deadline. The map's bounded read is
        # not a new aggregate close budget: the original controller owns its
        # existing raw-verification and acceptance envelopes independently.
        os.execvpe(commands[action][0], commands[action], env)


def check_draft_imports(root, acceptance, output):
    """Do not freeze a failing isolated inline check that cannot import its local target."""
    import ast
    for line in output.splitlines():
        error = re.fullmatch(r"GATE: VERIFY (AC-\d+)\|FAIL\|exit=1 .*ModuleNotFoundError: No module named '(\w+)'", line)
        if not error:
            continue
        key, name = error.groups()
        if not (root/(name+'.py')).is_file() and not (root/name/'__init__.py').is_file():
            continue
        criterion = next((ac for ac in acceptance if ac.split()[1] == key), '')
        check = re.search(r'\|\s*check:\s*`([^`]+)`', criterion)
        if not check or not re.search(r'\|\s*expected:\s*exit\s*=\s*0\s*$', criterion):
            continue
        try:
            argv = shlex.split(check[1])
            if (len(argv) < 4 or not re.fullmatch(r'python(?:3(?:\.\d+)?)?', Path(argv[0]).name)
                    or argv[-2] != '-c' or not all(re.fullmatch('-[BIEsS]+', arg) for arg in argv[1:-2])
                    or not any('I' in arg for arg in argv[1:-2])):
                continue
            statements = ast.parse(argv[-1]).body
        except (SyntaxError, ValueError, RecursionError):
            continue
        if any((isinstance(node, ast.Import) and any(a.name.split('.')[0] == name for a in node.names))
               or (isinstance(node, ast.ImportFrom) and node.module == name) for node in statements):
            raise ValueError(f'{key} could not import local {name} under Python -I. The draft is still pending. '
                             'Use an explicit file path (e.g. runpy.run_path) in the authored check, preserve '
                             'all assertions and original commands, then submit the updated draft.')


def mentions_output(text, targets, root):
    """Match a project path, including ./name, its absolute spelling and final punctuation."""
    prefix = r'(?<![\w./-])(?:\./|'+re.escape(str(root))+'/)?'
    return any(re.search(prefix+re.escape(name)+r'(?![\w/-]|\.[\w.-])', text)
               for name in targets)


def draft_output_checks(acceptance, request, targets, root=None):
    """Local check scripts and newly written inline programs that name a planned product."""
    for ac in acceptance:
        match = re.search(r'\|\s*check:\s*`([^`]+)`\s*\|\s*expected:\s*exit\s*=\s*0\s*$', ac)
        if not match or re.search(r'\|\s*initial:\s*fail\s*\|\s*check:', ac):
            continue
        command = match[1]
        if '.goal/checks/' in command:
            yield ac.split()[1]
            continue
        if command in request or not mentions_output(command, targets, root or Path.cwd()):
            continue
        try:
            argv = shlex.split(command)
        except ValueError:
            continue
        if (argv and re.fullmatch(r'python(?:3(?:\.\d+)?)?|node|ruby|perl|php|bash|sh', Path(argv[0]).name)
                and any(flag in ('-c','-e','-r','--eval') for flag in argv[1:-1])):
            yield ac.split()[1]


def planned_outputs(root, state, session):
    """Use the entry observation, never a later guess about which files were new."""
    host = controller_host()
    if session.get('codex_hooks'):
        # Codex has no cc-haha process transcript. Its adopted prompt owns
        # the same entry observations, including after a controller resume.
        runner = budget.runner_data((state/'runner.json').read_bytes())
        record = host.origin_prompt(root, runner) if runner['run'] == session['run'] else {}
    else:
        path = host.history.record_path(root, session['run'])
        record = host.load(path) if path.exists() else {}
    # Internal instruments may be listed alongside their products in the
    # same task. They are frozen separately and are never project outputs.
    targets = {name for name in planned_files(state)
               if not Path(name).is_relative_to('.goal/checks')}
    missing = {name for name, observed in (record.get('initial_files') or {}).items()
               if observed == 'missing' and name in targets and host.history.local_name(name)}
    return record, targets, missing


def draft_advice(root, state, session, acceptance, plan):
    """Point out a split command immediately. The original Gate remains authoritative."""
    split = [line.split()[1] for line in acceptance if re.search(r'\|\s*check:\s*`[^`]*$', line)]
    if split:
        return dict(repair_before_stamp=(
            'Close the check command for '+', '.join(split)+'. Keep the complete command and expected field '
            'on the same AC line. For multiline code, put the original assertions in a named script under '
            '.goal/checks/ and reference it from that line. Preserve every requirement and keep approval '
            'PENDING. Refresh the map after saving the draft.'))
    if missing := missing_internal_checkers(root, acceptance):
        return dict(repair_before_stamp=missing_checker_instruction(missing))
    authored = sorted({key for key, _ in internal_checker_refs(root, acceptance)},
                      key=lambda key: int(key.split('-')[1]))
    calibration = (
        'Before approval, calibrate the authored .goal/checks checker for '+', '.join(authored)+
        ' against a known good result and a plausible near miss, and inspect every reported FAIL case. '
        'Stamp freezes the checker. If the starting artifact is the intended cause, add | initial: fail | '
        'before check: on that AC; an undeclared red baseline stays PENDING. ' if authored else '')
    host = controller_host()
    if required := host.pending_checkpoint(root, session):
        command, _ = required
        source = host.history.check_source(root, session['request'], command, draft_hint=True)
        if not source or not source.startswith('AC-'):
            return dict(missing_checkpoint=command, repair_before_stamp=(
                'Include the exact required before-edit command in a check field before approval. '
                'Keep all original requirements. The requested command is '+command))
        return dict(initial_checkpoint=source, before_approval=(
            'Keep the starting files unchanged until the required verification after approval. '+calibration))
    if not plan:
        return dict(before_approval=calibration) if calibration else {}
    _, _, missing = planned_outputs(root, state, session)
    absent = {name for name in missing if not (root/name).exists() and not (root/name).is_symlink()}
    if absent and any(draft_output_checks(acceptance, session.get('request') or '', absent, root)):
        return dict(before_approval=(
            'Before stamping, derive expected results independently from the original inputs. '
            'When permitted, save the authorized first draft so the checks exercise its contents. '
            'If the task requires a red baseline, insert | initial: fail | before the check field. '+calibration))
    return dict(before_approval=calibration) if calibration else {}


def check_new_output_baseline(root, state, acceptance, output, *, auto=False):
    """Disambiguate a red baseline from an uncalibrated check on a new delivery."""
    failed = set(re.findall(r'^GATE: VERIFY (AC-\d+)\|FAIL\|', output, re.M))
    if not failed or not (state/'work-plan.md').is_file():
        return
    sessions, _ = controller_view(root, state)
    active = [s for s in sessions if s.get('active') and s.get('project') == str(root)]
    if len(active) != 1:
        return
    record, targets, missing = planned_outputs(root, state, active[0])
    if not targets:
        return
    local = [key for key in draft_output_checks(acceptance, active[0].get('request') or '', targets, root)
             if key in failed]
    if not local:
        return
    # A check can handle a missing file yet crash as soon as there is a
    # product. Only act on an explicit missing-file diagnostic for a named
    # new output. A requested red baseline can still be frozen deliberately.
    for name in sorted(missing):
        if (root/name).exists():
            continue
        for key in local:
            line = next((row for row in output.splitlines() if row.startswith('GATE: VERIFY '+key+'|FAIL|')), '')
            if (mentions_output(line, (name,), root)
                    and re.search(r'\b(missing|not found|no such file|does not exist)\b', line, re.I)):
                raise ValueError(key+' observed only a missing '+name+'. Approval remains PENDING. '
                                 'Derive computed expectations independently from the original inputs in the '
                                 'check. Copying planned output can freeze the same error in both places. '
                                 'When permitted, save the authorized draft and submit again to test the actual '
                                 'output. If a failing baseline is intentional, calibrate the full checker '
                                 'including input parsing and case reporting, then add | initial: fail | before '
                                 'check: on that AC. Keep all final requirements.')
    initial = record.get('initial_inventory')
    # An ordinary request need not ask for an exhaustive inventory. The
    # entry hook already observed the named files without walking the tree.
    fresh = {name for name in missing if (root/name).is_file() and (root/name).resolve() == root/name}
    if targets - fresh and initial is not None:
        current = controller_host().history.project_files(root)
        if current is not None:
            fresh.update(targets.intersection(set(current) - set(initial)))
    if not fresh:
        # Preserve legitimate red baselines. When the user supplied the original
        # checker, a failing, independently authored extension needs calibration
        # before it can become another immutable condition of automatic approval.
        request = active[0].get('request') or ''
        supplied = controller_host().module('goal_ordinary').draft_example(request, record.get('initial_files') or {})
        if auto and supplied and any(re.search(r'\|\s*check:\s*`'+re.escape(supplied)+'`', ac) for ac in acceptance):
            raise ValueError(', '.join(local)+' failed in addition to the supplied check. Approval remains PENDING. '
                             'Calibrate each added example against a known input and derive its expected outcome '
                             'from the original requirement. Correct unsupported assumptions in the draft. '
                             'For a verified failing baseline add | initial: fail | before check: on that AC. '
                             'Keep the supplied checker, every required outcome and independent review.')
        return
    # An existing input or an unwritten sibling in the plan does not turn
    # an observed new report into an old product under repair. In a mixed
    # plan only challenge the failing criteria that identify a new draft.
    if targets - fresh:
        local = [ac.split()[1] for ac in acceptance
                 if ac.split()[1] in local and mentions_output(ac, fresh, root)]
    if local:
        raise ValueError(', '.join(local) + ' failed on newly created deliverables. Approval remains PENDING. '
                         'Check the exact mismatch against the source and calibrate the draft checker on a '
                         'known good and a near miss. Repair the deliverable or checker while preserving every '
                         'requirement. Fix a failed self-test before approval. Only for a required failing '
                         'business baseline, add | initial: fail | before '
                         'check: on that AC. Resubmit the draft. Final verification still requires a pass.')


def unconfirmed_script_baselines(root, acceptance, output):
    failed = set(re.findall(r'^GATE: VERIFY (AC-\d+)\|FAIL\|', output, re.M))
    scripts = {key for key, _ in internal_checker_refs(root, acceptance)}
    needed = []
    for line in acceptance or ():
        key = next((part for part in line.split() if re.fullmatch(r'AC-[0-9]+', part)), None)
        if (key in failed and key in scripts
                and not re.search(r'\|\s*initial:\s*fail\s*\|\s*check:', line)):
            needed.append(key)
    return sorted(set(needed), key=lambda key: int(key.split('-')[1]))


def require_authored_script_calibration(root, acceptance, output):
    pending = unconfirmed_script_baselines(root, acceptance, output)
    if pending:
        raise ValueError(
            ', '.join(pending) + ' use an authored .goal/checks checker that currently FAILS. '
            'Approval remains PENDING and the checker is still editable. Inspect every failed case and '
            'calibrate the checker against a known good result and a plausible near miss before retrying. '
            'If each failure is a real defect in the starting artifact, add | initial: fail | before check: '
            'on those ACs and submit again. Do not freeze an uncalibrated checker.')


def submit(project, revision, action, request=None, auto=False, *, review_note=None):
    """Apply explicit intent at one bound version, then use original entrypoints."""
    crew.require(action in ('stamp', 'close', 'deliver'), 'unsupported submission action')
    crew.require(isinstance(request, dict), 'submission must be a JSON object')
    with access(project, write=True, verify=False) as (root, state, fd):
        value, commands = compile_view(root, state, fd, auto)
        require_current_action(root, value, revision, action)
        crew.require(action in value.get('submissions', {}), 'submission unavailable; use current context')
        if action in ('deliver','stamp'):
            crew.require(feedback.selected(value,'submit' if action == 'deliver' else 'prepare'),
                         'submission unavailable; no matching current decision')
        if action == 'stamp':
            crew.require(not request, 'stamp submission takes no judgment fields')
            guard_draft(value)
            stamp = value['submissions']['stamp']
            if stamp.get('missing_checkpoint'):
                # After approval the edit guard cannot accept a different
                # check for the original before-edit requirement.
                raise ValueError(stamp['repair_before_stamp'])
            # Smoke and approval share the existing deadline and write lock.
            # A repair normally starts with failing criteria. A completed
            # FAIL is a valid smoke observation, never a completion claim;
            # broken, mutating or incomplete instruments must not be stamped.
            measured = protected(root, commands['verify'], value['read_deadline'], fd, 'exclusive-read')
            print(measured['stdout'], end='', flush=True)
            print(measured['stderr'], end='', file=sys.stderr, flush=True)
            initial_failure = measured['result'] == 2 and re.fullmatch(
                r'GATE: NO-GO reason=verify-failures:fail=[1-9][0-9]* broken=0\s*', measured['stderr'])
            if measured['result'] != 0 and not initial_failure:
                raise SystemExit(measured['result'])
            if initial_failure:
                check_draft_imports(root, value['acceptance'], measured['stdout'])
                check_new_output_baseline(root, state, value['acceptance'], measured['stdout'], auto=auto)
                require_authored_script_calibration(root, value['acceptance'], measured['stdout'])
            crew.require(not budget.gate_limit(state, settlement=False)[1], 'time-budget-exhausted')
            argv = commands['stamp']
            # Some hosts show only stdout from the CLI, without the post-tool
            # handoff. Only a runner's verification scope survives stamping.
            if value.get('verify_current') and stamp.get('initial_checkpoint'):
                print('CONTEXT: If stamp succeeds, run this standalone command now, before editing the deliverable. '
                      'Approval tested the draft. This command records the required baseline. Run it again '
                      'after the repair.\n'+value['verify_current'], flush=True)
            elif any(s.get('active') and (s.get('delegation') or s.get('routing_profile',{}).get('routing'))
                   for s in value['binding']['host_sessions']):
                refresh=shlex.join([sys.executable,'-I',str(HERE/'goal_context.py'),'show',str(root),'--brief'])
                print('CONTEXT: If stamp succeeds, refresh the action map before any edit. '
                      'Use delegate_command for assigned work and collect_command for an existing ticket.\n'+refresh,flush=True)
            elif value.get('verify_current') and (state/'runner.json').is_file():
                print('CONTEXT: If stamp exits successfully, the contract is frozen. '
                      'The checks above describe the starting files. Repair open items under the original plan. '
                      'For a required baseline still missing, verify the initial version before editing. '
                      'This runs ALL frozen checks, including inline criteria. Do not invoke them separately '
                      'unless the user requests it. Run this standalone command '
                      'at each requested checkpoint and after the final edit:\n'+value['verify_current'], flush=True)
        else:
            counters = dict(line.split('=', 1) for line in (state/'state.rec').read_text().splitlines() if '=' in line)
            contract = (state/'goal.md').read_text()
            plan = (state/'work-plan.md').read_text() if (state/'work-plan.md').exists() else ''
            head = value['binding']['head']
            draft, _ = close_input(root, state, head, counters, contract, plan)
            original = draft['measured_template'] or draft['template']
            intent = dict(original)
            if action == 'deliver':
                crew.require(not request and isinstance(review_note, str) and review_note.strip(),
                             'deliver requires --review-note with the actual final check and observation')
                intent = dict(value['submissions']['deliver']['scope'], operation_id=original['operation_id'])
                intent.update(progress='yes', exit_signal='yes', checks_source='verify',
                              expect_artifact=value['binding']['artifact'],
                              adversarial='clear', adversarial_note=review_note.strip())
            else:
                crew.require(not DERIVED_CLOSE_FIELDS.intersection(request),
                             'submission operation_id/checks_source/receipt/expect_artifact are derived; use retry-close for historical requests')
                intent.update(request)
            if intent.get('exit_signal') == 'yes':
                coverage = value['submissions']['close'].get('review', {}).get('coverage')
                crew.require(coverage is None, 'original-request-review:'+str((coverage or {}).get('status')))
                # Explicit controller judgments can request a fresh Gate on
                # unmeasured work. They cannot turn a wait or a repair into GO.
                crew.require(feedback.claim_step(value,action),
                             'submission unavailable; reconcile the outstanding decision before claiming completion')
                intent['receipt'] = 'yes'
            else:
                intent.pop('receipt', None)
            # Reuse the same schema and exact ordered argv as file requests.
            close, arguments = close_input(root, state, head, counters, contract, plan, store._encode(intent))
            crew.require(not close['missing'], 'submission missing: ' + ', '.join(row['name'] for row in close['missing']))
            path = store._close_path(state, 'proposals/close-iteration.json')
            path.parent.mkdir(exist_ok=True)
            store._atomic(path, store._encode(intent))
            # Persist the validated request for the ORIGINAL journal/recovery
            # path, without any model-authored intermediate protocol file.
            argv = ['bash', str(HERE/'goal_ctl.sh'), *arguments]
        os.set_inheritable(fd, True)
        env = dict(os.environ, GOAL_ACCESS_FD=str(fd), GOAL_ACCESS_OWNER_PID=str(os.getpid()),
                   GOAL_ACCESS_EXEC_PID=str(os.getpid()), GOAL_ACCESS_MODE='write')
        os.execvpe(argv[0], argv, env)


def receipt(project):
    # The checks below validate before AND after the original audit/Gate.
    with access(project, write=True, verify=False) as (root, state, fd):
        before = store.verify_views(state)
        cap, _ = budget.gate_limit(state, settlement=True)
        checks = {name: protected(root, ['bash', str(HERE/script), *args, '--project', str(root)], cap, fd, 'exclusive-read')
                  for name, script, args in [('audit', 'goal_audit.sh', []), ('gate', 'goal_gate.sh', ['--check'])]}
        crew.require(before == store.verify_views(state), 'ledger changed during receipt')
        rows = [crew.load(p) for p in sorted((state/'evidence/crew').glob('*.json'))]
        result = dict(version=1, project=str(root), head=before,
                      completion_verified=all(r['result'] == 0 for r in checks.values()), checks=checks,
                      policies=[dict(wave=w['id'], **w['policy']) for w in rows if w.get('policy')],
                      reused_units=[dict(wave=w['id'], task=t, source=r['reused_from'])
                                    for w in rows for t, r in w['jobs'].items() if r.get('reused_from')],
                      unresolved=[name for name, r in checks.items() if r['result'] != 0], tokens=None, money=None)
        if result['completion_verified']:
            result['next'] = 'report-verified-delivery'
            path = store._close_path(state, VERIFICATION_FEEDBACK)
            if saved := verification_receipt(read_input(path)):
                observations = saved.get('observations', [])
                if any(row.get('local_trial') and 'result' not in row['local_trial'] for row in observations):
                    improve = improvement_module()
                    improve.close_trial(observations, observations[-1], dict(head=before, action='submit'))
                    save_verification(path, saved['run'], saved['contract'], observations)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('show', 'run', 'verify', 'submit', 'receipt', 'close-feedback',
                                            'delegate', 'collect'))
    parser.add_argument('project')
    parser.add_argument('revision', nargs='?')
    parser.add_argument('operation', nargs='?')
    parser.add_argument('--auto', action='store_true', help='only with existing authorization for automatic contract approval')
    parser.add_argument('--brief', action='store_true', help='show: omit internal binding hashes and repeated close fields')
    parser.add_argument('--input', help='submit: JSON file, or - for stdin; never an acceptance verdict')
    parser.add_argument('--review-note', help='submit deliver: actual final check and observation')
    args = parser.parse_args()
    if args.brief and args.action != 'show':
        parser.error('--brief is only valid for show')
    if args.input is not None and args.action != 'submit':
        parser.error('--input is only valid for submit')
    if args.review_note is not None and (args.action, args.operation) != ('submit', 'deliver'):
        parser.error('--review-note is only valid for submit deliver')
    if args.action in ('delegate','collect'):
        delegate = controller_host().module('goal_delegate')
        print(json.dumps(delegate.invoke(sys.modules[__name__],args.project,args.action,
                                         args.revision,args.operation,args.auto),ensure_ascii=False))
        return 0
    if args.action == 'submit':
        try:
            request = (json.load(sys.stdin) if args.input == '-' else
                       json.loads(Path(args.input).read_bytes()) if args.input else {})
        except json.JSONDecodeError:
            if args.operation != 'close' or args.input != '-':
                raise
            raise ValueError('Missing or invalid JSON on stdin. Follow the current review or evidence step first. '
                             'When ready to close, supply the judgments from submissions.close.template '
                             'as one JSON object on stdin.') from None
        submit(args.project, args.revision, args.operation, request, args.auto, review_note=args.review_note)
    if args.action == 'run':
        if args.revision is None:
            parser.error('run requires a mapped revision')
        return run(args.project, args.revision, args.operation, args.auto)
    if args.action == 'verify':
        if not args.revision or args.operation is not None:
            parser.error('verify requires the current goal scope')
        return run(args.project, args.revision, 'verify', args.auto, current_check=True)
    if args.action == 'close-feedback':
        close_feedback(args.project)
        return 0
    result = show(args.project, args.auto) if args.action == 'show' else receipt(args.project)
    if args.brief:
        result = brief_view(result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if args.action == 'show' or result['completion_verified'] else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, store.StoreError, subprocess.SubprocessError) as exc:
        print('CONTEXT: ERROR ' + str(exc), file=sys.stderr)
        sys.exit(4)
