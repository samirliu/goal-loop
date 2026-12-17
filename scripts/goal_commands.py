#!/usr/bin/env python3
"""User controls over the existing goal ledger, host receipts and Gate."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
import importlib.util

HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location('commands_'+name, HERE/(name+'.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


host = module('goal_host')
store, budget, require = host.store, host.budget, host.require
COMMANDS = ('status', 'pause', 'resume', 'clear', 'check', 'recover', 'doctor', 'help')
ALIASES = {'continue': 'resume', '继续': 'resume'}
CLEAR_PENDING = store.CLEAR_PENDING
PROMPT = re.compile(r'\s*/(?:goal-loop|goal-loop-host:goal-loop)(?:\s+(.*?))?\s*', re.S)


def context_result(action, *args):
    context = module('goal_context')
    try:
        return getattr(context, action)(*args)
    except context.store.StoreError as exc:
        # Each isolated loader owns its StoreError class. Normalize the
        # original state error instead of leaking a traceback/exit=1.
        raise ValueError(str(exc)) from exc


def command(action, project, backend=None, session=None):
    argv = [sys.executable, '-I', str(HERE/'goal_commands.py'), action, '--project', str(project)]
    if backend is not None:
        argv += ['--backend', backend, '--session', session]
    return shlex.join(argv)


def prompt_action(prompt):
    match = PROMPT.fullmatch(prompt)
    if match is None:
        return None
    tail = (match[1] or '').strip()
    if not tail:
        return 'status'
    if tail.startswith('-'):
        return 'help'
    # Shell punctuation on a reserved word is invalid command syntax, never a new goal.
    word = re.split(r'[\s;|&<>]', tail, maxsplit=1)[0]
    first = ALIASES.get(word, word)
    return first if first in COMMANDS else None


def prompt_options(prompt, action):
    args = shlex.split(PROMPT.fullmatch(prompt)[1] or '')
    if action == 'status' and not args:
        return []
    if action == 'help' and args in (['--help'], ['-h']):
        return []
    require(args and ALIASES.get(args[0], args[0]) == action, 'invalid command syntax; use help')
    options = args[1:]
    if action == 'resume':
        require(options in ([], ['--run']), 'resume accepts only the optional --run flag')
    elif action != 'clear':
        require(not options, action+' does not take arguments')
    return options


def clear_project(prompt):
    options = prompt_options(prompt, 'clear')
    if not options:
        return None
    if len(options) == 1 and options[0].startswith('--project='):
        options = ['--project', options[0].partition('=')[2]]
    require(len(options) == 2 and options[0] == '--project' and Path(options[1]).is_absolute(),
            'clear accepts one absolute --project path')
    return root_path(options[1])


def resume_work_command(backend):
    return ('$goal-loop' if backend == 'codex' else '/goal-loop-host:goal-loop')+' resume --run'


def root_path(project):
    root = Path(project).resolve(strict=True)
    require(root.is_dir() and not (root/'.goal').is_symlink(), 'invalid/symlink goal directory')
    return root


@contextlib.contextmanager
def access(root, write=False):
    # Reuse the same inode lock and inherited-descriptor checks as the map.
    with module('goal_context').access(root, write=write, recovery=True, verify=False) as value:
        yield value


def runner(state):
    path = host.safe(state/'runner.json')
    return budget.runner_data(path.read_bytes()) if path.exists() else None


def check_controller(root, state, backend, session, action, *, allow_released=False):
    if backend is None:
        return
    current = runner(state)
    folder = state/'evidence/host'
    if (state/CLEAR_PENDING).is_file() and (current is None or not folder.is_dir()):
        archive = archive_path(state, host.load(state/CLEAR_PENDING))
        if current is None:
            current = runner(archive)
        if not folder.is_dir():
            folder = archive/'evidence/host'
    if current is None:
        # Before a Claude prompt's first tool, its receipt already owns the
        # draft. A partially moved archive can hold that same evidence.
        owners = [host.load(p).get('origin') or {} for p in folder.glob('prompt-*.json')]
        if ((backend == 'codex' and not store.empty_ledger(state))
                or any(o.get('backend') == 'codex' for o in owners)):
            require(owners and all(o.get('backend') == backend for o in owners),
                    'this draft belongs to another host or lacks a bound controller')
        return
    path = host.safe(host.session_path(folder, backend, session))
    message = action+' target '+str(root)+' is not bound to this controller session; use the current controller'
    if action == 'clear':
        message += ', or clear --project /absolute/path after the previous controllers have released the run'
    if not path.exists() and allow_released:
        sessions, _ = records(root)
        if sessions and all(s['run'] == current['run'] and s['backend'] == backend
                            and not (s['active'] or s.get('paused')) for s in sessions):
            return
    require(path.is_file(), message)
    row = host.load(path)
    require((row['project'], row['run'], row['backend'], row['session'])
            == (str(root), current['run'], backend, session), message)
    if not (row.get('active') or row.get('paused')):
        peers = (host.load(p) for p in path.parent.glob('session-*.json') if p != path)
        require(not any(s['run'] == current['run'] and (s['active'] or s.get('paused')) for s in peers),
                'another controller owns the current run; use '+action+' in that session')


def records(root):
    path = root/'.goal/evidence/host'
    if not path.exists():
        return [], []
    host.folder(root)
    sessions = [host.load(p) for p in sorted(path.glob('session-*.json'))]
    require(all(r.get('project') == str(root) for r in sessions), 'host target mismatch')
    return sessions, host.attempts(path)


def outstanding(rows):
    return [dict(ticket=r['id']+':'+r['nonce'], agent_id=r['agent_id'], backend=r['backend'],
                 call_id=r['call_id'], task_name=r.get('codex_task_name'),
                 session=r['session'], phase=r['phase'], cancellation=r['outcome'])
            for r in rows if r['phase'] not in ('returned', 'failed', 'cancelled')]


def original_request(root, run, sessions):
    """Use the original receipt verbatim. Later controllers can have follow-up prompts."""
    origin = run.get('origin') or {}
    owner = (origin.get('backend'), origin.get('session'))
    prompt = host.origin_prompt(root, run).get('request')
    bound = [s for s in sessions if s['run'] == run['run'] and s.get('request') is not None]
    initial = [s['request'] for s in bound if (s['backend'], s['session']) == owner]
    if prompt is not None:
        initial.insert(0, prompt)
    candidates = initial or [s['request'] for s in bound]
    if not candidates:
        return None
    # Old ledgers may lack an origin request. Compare only transport differences,
    # preserving case, punctuation and whitespace within the objective.
    def body(text):
        require(isinstance(text, str) and text.strip(), 'invalid original request')
        return re.sub(r'^(?:/(?:goal-loop-host:)?goal-loop|\$goal-loop(?::goal-loop)?)\s+', '',
                      text.replace('\r\n', '\n').strip())

    key = body(candidates[0])
    require(all(body(text) == key for text in candidates[1:]),
            'conflicting original requests; retain the ledger and inspect before resuming')
    return candidates[0]


def status(project):
    root = root_path(project)
    state = root/'.goal'
    if not state.exists():
        return dict(state='none', project=str(root), next='Start a goal with /goal-loop <objective>.')
    with access(root) as (_, state, ledger_fd):
        if (state/CLEAR_PENDING).exists():
            return dict(state='recovery-required', project=str(root), next=command('recover', root),
                        reason='Interrupted clear; the archive must be finished before starting another goal.')
        if store.empty_ledger(state):
            last = host.load(host.safe(state/'cleared.json')) if (state/'cleared.json').exists() else None
            return dict(state='none', project=str(root), archive=last['archive'] if last else None,
                        next='Start a goal with /goal-loop <objective>.')
        if (state/'store/pending').exists():
            return dict(state='recovery-required', project=str(root), next=command('recover', root))
        head = store.verify_views(state)
        data = dict(line.split('=', 1) for line in (state/'state.rec').read_text().splitlines() if '=' in line)
        value = runner(state)
        cap, expired = budget.gate_limit(state, settlement=False)
        control = host.goal_control(root)
        sessions, rows = records(root)
        plan = (state/'work-plan.md').read_text() if (state/'work-plan.md').exists() else ''
        goal = (state/'goal.md').read_text() if (state/'goal.md').exists() else ''
        objective = re.search(r'^## (?:Goal|Objective)[^\n]*\n+([^#<][^\n]*)', goal, re.M)
        rounds = budget.iteration_budget(data)
        mode = ('paused' if control and control['mode'] == 'paused' else 'expired' if expired else
                'active' if any(s.get('active') for s in sessions) else 'ended' if sessions else
                'draft' if goal else 'none')
        backend = 'codex' if any(s.get('codex_hooks') for s in sessions) else 'claude'
        result = dict(state=mode, project=str(root), goal=objective[1].strip() if objective else None,
            run=value['run'] if value else None, head=head, iteration=int(data['iteration']),
            max_iterations=int(data['max_iterations']), iteration_budget=rounds, breaker=data['breaker'],
            false_completes=int(data['false_completes']), no_progress_streak=int(data['no_progress_streak']),
            deadline_epoch=None if cap is None else time.time()+cap-time.monotonic(),
            remaining_seconds=None if cap is None else max(0, cap-time.monotonic()), expired=expired,
            last_reason=data.get('last_reason'), last_hint=data.get('last_hint'),
            pending=[s for s in plan.splitlines() if s.startswith('- [ ]')],
            accepted=[s for s in plan.splitlines() if s.startswith('- [x]')], workers=outstanding(rows),
            next=('Settle with check/close, or clear; no new work budget remains.' if expired else
                  'Iteration limit reached. Use check for the current Gate or clear to archive.' if rounds['exhausted'] else
                  'Resume or clear the paused goal; its original deadline still applies.' if mode == 'paused' else
                  'Use '+resume_work_command(backend)+' to continue this run with its original budget.' if mode == 'ended' else
                  'Inspect the current context and its actual acceptance evidence.'),
            completion_verified=False)
        if (state/'evidence/host/desktop-delivery.json').is_file():
            delivery = module('goal_delivery')
            record = delivery.current(root)
            require(value and record['run'] == value['run'], 'registered delivery belongs to another run')
            view = delivery.dashboard(root, record, head, expired)
            result.update(delivery=view, completion_verified=view['completion_verified'])
            if mode != 'paused':
                result['state'] = view['state']
                if not rounds['exhausted'] or view['state'] in ('completed', 'closing', 'awaiting-terminal'):
                    result['next'] = view['next']
            if view.get('worker'):
                result['workers'].append(view['worker'])
            if 'loop_feedback' in view:
                result['loop_feedback'] = view['loop_feedback']
        else:
            if store.current_approval(state) is not None:
                measured = context_result('ordinary_feedback', state, goal, (state/'loop-log.md').read_text())
                if measured is not None:
                    result['loop_feedback'] = measured
                if mode in ('active', 'ended') and value:
                    gap = None
                    if any(s.get('codex_hooks') for s in sessions):
                        gap = context_result('checkpoint_gap', state, value['run'], store._hash(goal.encode()))
                    if not gap and sum(r.get('run') == value['run'] and bool(r.get('review_rejection'))
                                       for r in rows) >= 2:
                        view, _ = context_result('compile_view', root, state, ledger_fd)
                        gap = view.get('evidence_gap')
                    if gap:
                        result.update(state='blocked', evidence_gap=gap, next=gap['instruction'])
            owners = [s for s in sessions if s.get('active')]
            if (value and result['state'] == 'active' and not rounds['exhausted'] and len(owners) == 1
                    and owners[0].get('backend') == 'claude' and owners[0].get('review_transcript')
                    and not (state/'evidence/host'/('accepted-'+value['run']+'.json')).exists()):
                # Only a native record in this profile for the bound controller may
                # explain a stalled turn. This observation never authorizes a retry.
                delivery = module('goal_delivery')
                owner = owners[0]
                transcript = delivery.native_file(dict(transcript_path=owner['review_transcript']), owner['session'])
                if transcript:
                    with contextlib.suppress(*host.ERRORS):
                        member = delivery.native_member(transcript, owner['session']) or {}
                        native = member.get('state')
                        if native in ('failed', 'error', 'stopped'):
                            result.update(state='needs-resume', native_session_state=native,
                                          next=resume_work_command(backend))
                        elif native == 'blocked':
                            result.update(native_session_state=native,
                                          next='Inspect the outstanding request in this desktop session.')
            if value and (edits := host.pending_edits(state, value['run'])):
                result.update(pending_writes=sorted(row['tool_use_id'] for row in edits.values()),
                              next='Await the original native write or use recover for a lost return.')
        return result


def publish_control(state, control, *, archive_unapproved=False):
    """Publish control intent at the existing immutable commit point."""
    require(not (state/'store/pending').exists(), 'recovery-required: run recover before changing goal control')
    head = store.verify_views(state, archive_unapproved=archive_unapproved)
    raw = store._encode(dict(payload=control, sha256=store._hash(store._encode(control))))
    store.publish_views(state, 'control', {store.CONTROL_FILE:raw},
                        'control-'+uuid.uuid4().hex, store._encode(control),
                        expected_head=head, fault=lambda stage:fault('control-'+stage),
                        preserve_receipts=True, archive_unapproved=archive_unapproved)
    fault('control-installed')


def record_pause_decision(root, state, path, control, sessions, run):
    if not control['run'] or not (state/'goal.md').is_file():
        return
    contract = (state/'goal.md').read_text()
    requirement = [line for line in contract.splitlines() if line.startswith('- AC-')]
    objective = original_request(root, run, sessions) or next((line for line in contract.splitlines() if line.strip()), '')
    stamp = store._hash(store._encode(control))
    event = dict(id=stamp, at=control['updated'], source='control', action='paused', observation=None,
                 checks=[], operations=[], terminal=dict(id='control-'+stamp, at=control['updated'], action='wait'))
    digest = store._hash(contract.encode())
    module('goal_feedback').freeze_decision(event, run=control['run'], contract=digest, objective=objective,
        requirements=requirement or [objective], control=control)
    host.save(path/('control-decision-'+stamp+'.json'), dict(version=1, run=control['run'], contract=digest,
              decisions=[event], control_head=store.verify_views(state)))


def pause_locked(root, state, *, except_session=None, management_transcript=None, archive_unapproved=False):
    value = runner(state)
    control = dict(version=1, project=str(root), run=value['run'] if value else None,
                   mode='paused', updated=time.time())
    # Publish the fence before touching sessions or issuing cancellation.
    previous = host.goal_control(root)
    if previous and previous['run'] == control['run'] and previous['mode'] == 'paused':
        control = previous
    else:
        publish_control(state, control, archive_unapproved=archive_unapproved)
    if (state/'evidence/host').exists():
        with host.locked(root) as (_, path):
            sessions, rows = records(root)
            if not archive_unapproved:
                with contextlib.suppress(*host.ERRORS):
                    record_pause_decision(root, state, path, control, sessions, value)
            for row in rows:
                host._cancel(path, path/('attempt-'+row['id']+'.json'), row)
            for session in sessions:
                if session['active']:
                    session.update(active=False, paused=True)
                    host.save(host.session_path(path, session['backend'], session['session']), session)
    else:
        rows = []
    pending = outstanding(rows)
    if (state/'evidence/host/desktop-delivery.json').is_file():
        delivery = module('goal_delivery')
        pending.extend(delivery.cancel_native(root, delivery.current(root), except_session=except_session,
                                              management_transcript=management_transcript))
    return dict(state='paused', cancellation_pending=pending, budget_retained=True,
                next=('Interrupt pending native workers and reconcile their real terminal receipts before resume/clear.'
                      if pending else 'Use resume to continue this goal or clear to archive it.'))


def pause(project, backend=None, session=None, *, management_transcript=None):
    root = root_path(project)
    if not (root/'.goal').exists():
        return status(root)
    with access(root, True) as (_, state, _):
        require(not (state/CLEAR_PENDING).exists(), 'clear-recovery-required: run recover')
        if store.empty_ledger(state):
            return dict(state='none', project=str(root))
        require(not (state/'store/pending').exists(), 'recovery-required: run recover before pause')
        store.verify_views(state)
        check_controller(root, state, backend, session, 'pause')
        if runner(state) is None:
            return dict(state='draft', paused=False, next='Bind the goal to its host session before pausing execution.')
        return pause_locked(root, state, management_transcript=management_transcript)


def resume(project, backend, session, auto=False, *, with_context=True):
    root = root_path(project)
    require(backend is not None and session is not None, 'resume needs the actual --backend and --session from the host')
    backend, session = host.identity(backend), host.identity(session)
    with access(root, True) as (_, state, _):
        require(not (state/CLEAR_PENDING).exists() and not (state/'store/pending').exists(), 'recovery-required: run recover first')
        require(not store.empty_ledger(state), 'no active goal to resume; submit a new objective')
        store.verify_views(state)
        value = runner(state)
        require(value is not None, 'resume needs an existing host run; use enter to bind a new goal')
        cap, expired = budget.gate_limit(state, settlement=False)
        if expired or cap is not None and cap <= time.monotonic():
            return dict(state='expired', resumed=False, budget_retained=True, next='Use check/close to settle or clear to archive.'), 3
        counters = dict(line.split('=', 1) for line in (state/'state.rec').read_text().splitlines() if '=' in line)
        rounds = budget.iteration_budget(counters)
        if rounds['exhausted']:
            return dict(state='iteration-budget-exhausted', resumed=False, budget_retained=True, iteration_budget=rounds,
                        next='Use check for the current Gate or clear to archive.'), 3
        sessions, _ = records(root)
        require(sessions and all(s['run'] == value['run'] for s in sessions), 'missing/conflicting original host run')
        if any(s.get('codex_hooks') for s in sessions) or backend == 'codex' and (value.get('origin') or {}).get('backend') == 'claude':
            require(all(s['backend'] == backend for s in sessions),
                    'this goal belongs to another host; resume from its original host')
        # Never transfer an identified run to a different installed kernel.
        # Legacy prompts without a fingerprint retain their original path.
        expected = host.origin_prompt(root, value).get('build_sha256')
        if expected and host.observed_build() != expected:
            return dict(state='runtime-mismatch', resumed=False, budget_retained=True,
                        required_build=expected, next='Resume with the original plugin build. '
                        'Status and clear remain available.'), 3
        # Resolve before publishing a pause or interrupting another controller's workers.
        request = original_request(root, value, sessions)
        current = [s for s in sessions if s.get('active')]
        same = len(current) == 1 and (current[0]['backend'], current[0]['session']) == (backend, session)
        control = host.goal_control(root)
        already_active = same and not (control and control['mode'] == 'paused')
        if already_active:
            with host.locked(root) as (_, path):
                target = host.session_path(path, backend, session)
                bound = current[0]
                require(host.load(target) == bound, 'controller changed; retry resume')
                # Older cancellation records can outlive a controller. Repair
                # only those tickets, never a live or reusable preparation.
                pending = []
                for row in host.attempts(path):
                    if row['run'] == value['run'] and row['phase'] in ('preparing', 'prepared') and (
                            row['outcome'] == 'cancel-requested' or host.safe(Path(row['cancel_file'])).exists()):
                        pending.append(host._cancel(path, path/('attempt-'+row['id']+'.json'), row))
                    elif (bound.get('reused_session') and row['run'] == value['run'] and row['session'] == session
                          and row['backend'] == backend and row.get('call_id') and not row.get('agent_id')
                          and row['phase'] == 'prepared'):
                        # A native call has crossed the dispatch boundary. A
                        # session id alone cannot prove its launch failed.
                        pending.append(row)
                if waiting := outstanding(pending):
                    return dict(state='active', resumed=False, cancellation_pending=waiting,
                                next='Reconcile the original calls by ticket. Do not relaunch them.'), 3
                if request is not None and request != bound.get('request'):
                    bound = dict(bound, request=request)
                    host.save(target, bound)
        else:
            paused = pause_locked(root, state, except_session=session)
            if paused['cancellation_pending']:
                return dict(paused, resumed=False), 3
            with host.locked(root) as (_, path):
                # pause_locked already installed the durable fence.
                control = host.goal_control(root)
                require(control and control['mode'] == 'paused' and control['run'] == value['run'],
                        'controller changed; retry resume')
                sessions, _ = records(root)
                for old in sessions:
                    old.update(active=False, paused=False)
                    old.pop('ended', None)
                    host.save(host.session_path(path, old['backend'], old['session']), old)
                bound = dict(version=1, backend=backend, session=session, project=str(root), run=value['run'],
                             binding_id=uuid.uuid4().hex, seconds=budget.earliest(*(s['seconds'] for s in sessions)),
                             active=True, paused=False)
                if (any((s['backend'], s['session']) == (backend, session) for s in sessions)
                        or host.archived_session(state, backend, session)):
                    bound['reused_session'] = True
                if any(s.get('method_scope') == 'goal' for s in sessions):
                    bound['method_scope'] = 'goal'
                if checkpoints := [s['tool_checkpoint'] for s in sessions if s.get('tool_checkpoint')]:
                    host.require(all(c == checkpoints[0] for c in checkpoints), 'conflicting original checkpoint bindings')
                    bound['tool_checkpoint'] = checkpoints[0]
                if routes := [s['delegation'] for s in sessions if s.get('delegation')]:
                    # Retain the frozen policy but never inherit authority to
                    # send work through a previous controller's channel.
                    bound['delegation'] = routes[-1]
                if profiles := [s['routing_profile'] for s in sessions if s.get('routing_profile')]:
                    bound['routing_profile'] = profiles[-1]
                if any(s.get('codex_hooks') for s in sessions):
                    bound['codex_hooks'] = True
                if request is not None:
                    bound['request'] = request
                transcripts = [s['review_transcript'] for s in sessions if s.get('review_transcript')]
                if backend == 'claude' and transcripts and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', session):
                    # Resume keeps the original run. The new native callback still has to match
                    # the bound session's transcript in the same project directory.
                    bound['review_transcript'] = str(Path(transcripts[0]).with_name(session+'.jsonl'))
                    process_path = host.history.record_path(root, value['run'])
                    if process_path.exists():
                        process = host.load(process_path)
                        if process['pending']:
                            host.save(process_path, dict(process, pending={}))
                for marker in host.turn_markers(path, backend, session):
                    marker.unlink(missing_ok=True)
                host.save(host.session_path(path, backend, session), bound)
                publish_control(state, dict(control, mode='active', updated=time.time()))
    result = dict(state='active', resumed=True, already_active=already_active, budget_retained=True, host=bound)
    if with_context:
        result['context'] = context_result('show', root, auto)
    return result, 0


def fault(stage):
    if os.environ.get('GOAL_COMMAND_FAULT') == stage:
        os._exit(91)


@contextlib.contextmanager
def archive_locks(state):
    # Trials/consumers hold their policy directory; unattended runs hold this
    # fixed file inode. Never move either while it has a live owner.
    with contextlib.ExitStack() as stack:
        paths = [lock for name in ('store/runner.lock', 'evidence/host/delivery-settle.lock')
                 if (lock := host.safe(state/name)).exists()]
        proposals = state/'proposals'
        if proposals.exists():
            require(not proposals.is_symlink(), 'symlink proposals directory refused')
            paths += [Path(base) for base, _, _ in os.walk(proposals, followlinks=False)]
        for path in paths:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            try:
                store.fcntl.flock(fd, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('goal execution still owns '+str(path)+'; stop it before clear') from exc
        yield


def archive_path(state, record):
    require(set(record) == {'version', 'project', 'run', 'head', 'archive', 'cleared_at', 'entries'}
            and record['version'] == 1 and record['project'] == str(state.parent)
            and isinstance(record['archive'], str) and re.fullmatch(r'history/[0-9a-f]{32}', record['archive'])
            and isinstance(record['entries'], list), 'invalid clear journal')
    names = set()
    for row in record['entries']:
        require(isinstance(row, dict) and set(row) == {'name', 'device', 'inode'}
                and isinstance(row['name'], str) and row['name'] not in store.retained_fields() | {'', '.', '..', CLEAR_PENDING, '.archive.json'}
                and '/' not in row['name'] and '\\' not in row['name'] and '\0' not in row['name']
                and row['name'] not in names and type(row['device']) is int and type(row['inode']) is int,
                'invalid clear entry')
        names.add(row['name'])
    history = host.safe(state/'history')
    require(not history.exists() or history.is_dir(), 'invalid history directory')
    return host.safe(state/record['archive'])


def finish_clear(state):
    record = host.load(host.safe(state/CLEAR_PENDING))
    archive = archive_path(state, record)
    require(archive.is_dir(), 'missing clear archive directory')
    for row in record['entries']:
        source, target = state/row['name'], archive/row['name']
        src, dst = os.path.lexists(source), os.path.lexists(target)
        require(src != dst, 'clear conflict: '+row['name']+' must exist at exactly one recorded location')
        observed = (source if src else target).lstat()
        require((observed.st_dev, observed.st_ino) == (row['device'], row['inode']), 'clear entry changed: '+row['name'])
        if src:
            source.rename(target)
            store._fsync_dir(archive)
            store._fsync_dir(state)
            fault('moved-'+row['name'])
    allowed = store.retained_fields() | {CLEAR_PENDING}
    require({p.name for p in state.iterdir()} <= allowed, 'clear conflict: new entries appeared; preserve them before recovery')
    meta = host.safe(archive/'.archive.json')
    require(not meta.exists() or host.load(meta) == record, 'clear archive metadata changed')
    host.save(meta, record)
    host.save(state/'cleared.json', record)
    fault('archive-published')
    (state/CLEAR_PENDING).unlink()
    store._fsync_dir(state)
    return dict(state='none', cleared=True, archive=str(archive), history_retained=True,
                next='Start a new goal; the archived run keeps its original budget and receipts.')


def clear(project, backend=None, session=None, *, allow_released=False, management_transcript=None):
    root = root_path(project)
    if not (root/'.goal').exists():
        return status(root), 0
    with access(root, True) as (_, state, _):
        require(not (state/CLEAR_PENDING).exists(), 'clear-recovery-required: run recover')
        if store.empty_ledger(state):
            return dict(state='none', cleared=False), 0
        require(not (state/'store/pending').exists(), 'recovery-required: run recover before clear')
        check_controller(root, state, backend, session, 'clear', allow_released=allow_released)
        if (control := store.archive_pause_projection(state)) is not None:
            store._restore_views(state, {store.CONTROL_FILE:control})
        archive_unapproved = False
        try:
            store.verify_views(state)
        except store.ApprovalMismatch:
            _, snapshot = store.Store(state/'store/commits').read()
            archive_unapproved = json.loads(snapshot[store._VIEW_META])['approved'] is None
            if not archive_unapproved:
                store.restore_approval_line(state)
        paused = pause_locked(root, state, management_transcript=management_transcript,
                              archive_unapproved=archive_unapproved)
        if paused['cancellation_pending']:
            return dict(paused, cleared=False), 3
        with archive_locks(state):
            head = store.verify_views(state, archive_unapproved=archive_unapproved)
            value = runner(state)
            entries = [dict(name=p.name, device=p.lstat().st_dev, inode=p.lstat().st_ino)
                       for p in sorted(state.iterdir()) if p.name not in store.retained_fields()]
            record = dict(version=1, project=str(root), run=value['run'] if value else None, head=head,
                          archive='history/'+uuid.uuid4().hex, cleared_at=time.time(), entries=entries)
            archive = archive_path(state, record)
            archive.parent.mkdir(exist_ok=True)
            archive.mkdir()
            store._fsync_dir(archive.parent)
            host.save(state/CLEAR_PENDING, record)
            fault('clear-prepared')
            return finish_clear(state), 0


def recover(project, backend=None, session=None):
    root = root_path(project)
    require((root/'.goal').is_dir(), 'no goal ledger to recover')
    check_controller(root, root/'.goal', backend, session, 'recover')
    if (root/'.goal'/CLEAR_PENDING).exists():
        with access(root, True) as (_, state, _), archive_locks(root/'.goal'):
            return finish_clear(state)
    if store.empty_ledger(root/'.goal'):
        return dict(recovered=False, status=status(root))
    if not (root/'.goal/store/pending').exists():
        with access(root, True) as (_, state, _):
            if (control := store.archive_pause_projection(state)) is not None:
                store._restore_views(state, {store.CONTROL_FILE:control})
                return dict(recovered=True, state='paused', next='Run clear to finish archiving the draft.')
    result = subprocess.run(['bash', str(HERE/'goal_ctl.sh'), 'recover', '--project', str(root)],
                            capture_output=True, text=True, timeout=30)
    require(result.returncode == 0, result.stdout+result.stderr)
    outcome = dict(recovered=True, output=result.stdout.strip())
    if backend and session and (root/'.goal/evidence/host').is_dir():
        with host.locked(root) as (_, path):
            current = host.session_path(path, backend, session)
            owner = host.load(current) if current.is_file() else {}
            if owner.get('active') and owner.get('delegation'):
                binding = module('goal_delegate').owner(owner)
                for row in host.attempts(path):
                    if (row['run'] == owner['run'] and (row.get('delegated') or {}).get('owner') == binding
                            and host._retire_unlaunched(path, path/('attempt-'+row['id']+'.json'), row)):
                        outcome.setdefault('released_unsent', []).append(row['id'])
    if (root/'.goal/evidence/host/desktop-delivery.json').is_file():
        delivery = module('goal_delivery')
        record = delivery.current(root)
        if delivery.pending_writes(record):
            outcome['reconciled_writes'] = delivery.recover_writes(root, record['run'])
            record = delivery.current(root)
        if any(row.get('phase') == 'returned' for row in delivery.pending_checks(record)):
            outcome['reconciled_checks'] = delivery.recover_checks(root, record['run'])
            record = delivery.current(root)
        control = host.goal_control(root)
        if not control or control['mode'] == 'active':
            if record['state'] == 'preparing':
                rule = delivery.approved(root, record['objective'], record['authorization'])
                delivery.prepare(root, record, rule)
            elif record['state'] in ('awaiting-terminal', 'closing'):
                outcome['settlement_observer_pid'] = delivery.launch(root, record['run'])
    elif (root/'.goal/evidence/host/turns').is_dir():
        with host.locked(root):
            value = runner(root/'.goal')
            for path, row in host.pending_edits(root/'.goal', (value or {}).get('run')).items():
                if not row.get('transcript'):
                    continue
                result = module('goal_delivery').native_write_result(root, Path(row['transcript']), row,
                                                                    row['tool_use_id'])
                if result:
                    host.save(path, dict(row, native_result=result))
                    outcome.setdefault('reconciled_writes', []).append(row['tool_use_id'])
    outcome['status'] = status(root)
    return outcome


def check(project, backend=None, session=None):
    root = root_path(project)
    with access(root, True) as (_, state, _):
        check_controller(root, state, backend, session, 'check')
        require(not (state/CLEAR_PENDING).exists() and not (state/'store/pending').exists(), 'recovery-required: run recover first')
        require(not store.empty_ledger(state), 'no active goal to check')
        store.verify_views(state)
        _, snapshot = store.Store(state/'store/commits').read()
        if store.CONTROL_FILE not in json.loads(snapshot[store._VIEW_META])['views']:
            control = host.goal_control(root)
            if control is not None:
                publish_control(state, control)
    result = context_result('receipt', root)
    if (root/'.goal/evidence/host/desktop-delivery.json').is_file():
        delivery = module('goal_delivery')
        record = delivery.current(root)
        view = delivery.dashboard(root, record, result['head'], False)
        result['delivery'] = view
        if not view['completion_verified']:
            result['completion_verified'] = False
            result['unresolved'].append('current desktop delivery settlement')
    return result


def doctor():
    install = module('goal_install')
    dependencies = install.doctor()
    names = install.inventory()
    version = (HERE.parent/'VERSION').read_text().strip()
    manifest = json.loads((HERE.parent/'.claude-plugin/plugin.json').read_text())
    require(manifest['version'] == version, 'plugin version differs from VERSION')
    return dict(healthy=True, version=version, implementation=str(HERE.parent),
                files=len(names), dependencies=dependencies, commands=list(COMMANDS),
                hooks='bundled for plugin installs; standalone skills require the explicit host bridge')


def command_help():
    return dict(commands=list(COMMANDS), aliases=ALIASES, default='status',
                usage='/goal-loop-host:goal-loop <command>',
                options={'clear': '--project /absolute/path', 'resume': '--run (start goal work after resuming)'},
                budget='Pause and resume retain the original deadline. Clear archives the old run.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', nargs='?', default='status', choices=COMMANDS+tuple(ALIASES))
    parser.add_argument('--project', default='.')
    parser.add_argument('--backend')
    parser.add_argument('--session')
    parser.add_argument('--auto', action='store_true', help='resume: only with existing automatic approval authorization')
    args = parser.parse_args()
    if (args.backend is None) != (args.session is None):
        parser.error('--backend and --session must be supplied together')
    action = ALIASES.get(args.action, args.action)
    if args.auto and action != 'resume':
        parser.error('--auto is only valid for resume')
    rc = 0
    if action == 'help':
        value = command_help()
    elif action == 'pause':
        value = pause(args.project, args.backend, args.session)
    elif action == 'doctor':
        value = doctor()
    elif action == 'check':
        value = check(args.project, args.backend, args.session)
        failures = {r['result'] for r in value['checks'].values()}
        rc = 0 if value['completion_verified'] else 4 if 4 in failures else 3 if 3 in failures else 2
    elif action == 'resume':
        value, rc = resume(args.project, args.backend, args.session, args.auto)
    elif action == 'clear':
        value, rc = clear(args.project, args.backend, args.session)
    elif action == 'recover':
        value = recover(args.project, args.backend, args.session)
    else:
        value = globals()[action](args.project)
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return rc


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, store.StoreError, subprocess.SubprocessError) as exc:
        print('GOAL_COMMAND: ERROR '+str(exc), file=sys.stderr)
        sys.exit(4)
