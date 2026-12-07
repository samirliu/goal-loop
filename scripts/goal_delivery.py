#!/usr/bin/env python3
"""Registered deterministic delivery through the stock cc-haha desktop hooks."""
import argparse
from contextlib import ExitStack, suppress
from datetime import datetime
import hashlib
from http.client import HTTPConnection, HTTPException
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True


def module(name):
    spec = importlib.util.spec_from_file_location('delivery_'+name, HERE/(name+'.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


if __name__ == '__main__':
    module('goal_python').prepare()

host, context = module('goal_host'), module('goal_context')
store, budget, require = host.store, host.budget, host.require
ERRORS = (*host.ERRORS, context.store.StoreError)
RECEIPT = Path('.goal/evidence/host/desktop-delivery.json')
DESKTOP = Path('cc-haha/session-collaboration/state.json')
SUBMIT = re.compile(r'^\s*/(?:goal-loop-host:goal-loop|goal-loop)\s+(\S[^\r\n]*?)\s*$')
ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
FILE = re.compile(r'[\w./-]+')
MARKER = 'goal-loop desktop continuation '
RESUME = '/goal-loop-host:goal-loop resume'


def checksum(value):
    return store._hash(store._encode(value))


def approval_path(root, objective):
    base = Path.home()/'.goal-loop/delivery'
    return base/(checksum([str(root), objective])+'.json')


def implementation():
    names = ('goal_delivery.py', 'goal_host.py', 'goal_ctl.sh', 'goal_gate.sh', 'goal_audit.sh', 'goal_parse.sh',
             'goal_store.py', 'goal_context.py', 'goal_feedback.py', 'goal_quality.py', 'goal_tree_digest.py', 'goal_runner.py',
             'goal_improve.py', 'goal_evolve.py')
    return checksum([(name, file_hash(HERE/name)) for name in names])


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
    return digest.hexdigest()


def scope_name(name):
    return isinstance(name, str) and FILE.fullmatch(name) and host.crew.safe_file(name) and not name.startswith('-')


def single_line(value):
    return isinstance(value, str) and value == value.strip() and value and not re.search(r'[\x00-\x1f`|<>]', value)


def authorize(root, manifest):
    fields = {'objective', 'files', 'checks'}
    require(isinstance(manifest, dict) and fields <= manifest.keys() <= fields | {'seconds', 'diagnostic_trial'},
            'expected objective, files, checks and optional seconds or diagnostic_trial')
    require(type(manifest.get('diagnostic_trial', False)) is bool, 'diagnostic_trial must be boolean')
    objective, files, checks = (manifest[k] for k in ('objective', 'files', 'checks'))
    seconds = manifest.get('seconds')
    require(single_line(objective) and not objective.startswith(('-', '#', '/')) and len(objective) <= 2000
            and not module('goal_quality').VISUAL.search(objective)
            and not re.search(r'\b(?:wallclock|max_iterations|no_progress_limit|max_replans|per_check_fail_cap|'
                              r'panel_max|dry_limit|check_timeout)=', objective), 'requires a deterministic one-line objective')
    require(seconds is None or type(seconds) is int and seconds > 0, 'invalid delivery deadline')
    require(isinstance(files, list) and files and all(scope_name(name) for name in files)
            and len(files) == len(set(files)), 'expected unique project-relative artifact paths')
    host.crew.scope_digest(root, files)
    require(isinstance(checks, list) and checks, 'expected at least one authorized check')
    pinned, approved = {}, []
    required = {'name', 'argv', 'inputs'}
    for item in checks:
        require(isinstance(item, dict) and required <= item.keys() <= required | {'reuse', 'covers'}, 'invalid check definition')
        name, argv, inputs = item['name'], item['argv'], item['inputs']
        reuse = item.get('reuse', False)
        require(type(reuse) is bool, 'check reuse must be true or false')
        require(single_line(name) and not re.search(r'\b(?:expected|check|probe|external|watch|calib):', name),
                'invalid check name')
        require(isinstance(argv, list) and argv and all(single_line(arg) for arg in argv) and Path(argv[0]).is_absolute(),
                'check argv requires an absolute executable and literal arguments')
        require(isinstance(inputs, list) and all(scope_name(f) and f not in files for f in inputs),
                'check inputs must be separate project-relative paths')
        instruments = host.crew.scope_digest(root, inputs)
        require(all(instruments.values()), 'missing authorized check input')
        executable = Path(argv[0]).resolve(strict=True)
        require(executable.is_file() and os.access(executable, os.X_OK), 'authorized check executable required')
        pinned[str(executable)] = file_hash(executable)
        pinned.update({str(root/name): digest[1] for name, digest in instruments.items()})
        entry = dict(name=name, argv=[str(executable), *argv[1:]])
        covers = item.get('covers', [])
        require(isinstance(covers, list) and all(single_line(s) and s in objective for s in covers),
                'covers must quote exact excerpts of the objective proved by this check')
        if covers:
            entry['covers'] = covers
        if reuse:
            entry['reuse'] = True
        approved.append(entry)
    receipt = dict(version=1, project=str(root), objective=objective, seconds=seconds, files=files, checks=approved,
                   inputs=pinned, implementation=implementation(), authorized_at=time.time())
    if manifest.get('diagnostic_trial'):
        receipt['diagnostic_trial'] = True
    path = approval_path(root, objective)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    host.save(path, receipt)
    return dict(authorization=str(path), sha256=checksum(receipt), objective=objective)


def approved(root, objective, expected=None):
    row = host.load(approval_path(root, objective))
    require(row['project'] == str(root) and row['objective'] == objective
            and (expected is None or checksum(row) == expected), 'delivery authorization changed')
    require(row['implementation'] == implementation(), 'delivery authorization belongs to a different plugin build')
    for name, digest in row['inputs'].items():
        path = Path(name)
        require(path.resolve(strict=True) == path and path.is_file() and file_hash(path) == digest,
                'authorized check input changed: '+name)
    return row


def native_file(payload, session):
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude').resolve()
    value = payload.get('transcript_path')
    if not isinstance(value, str) or not ID.fullmatch(session):
        return None
    path = Path(value)
    if path.name != session+'.jsonl' or path != path.resolve() or path.parent.parent != config/'projects':
        return None
    return path


def native_member(transcript, session):
    path = transcript.parents[2]/DESKTOP
    try:
        member = json.loads(host.safe(path).read_bytes())['members'].get(session)
    except FileNotFoundError:
        return None
    if member and member.get('sessionId') == member.get('rootSessionId') == session:
        return member
    return None


def current(root):
    path = root/RECEIPT
    return host.load(path) if os.path.lexists(path) else None


def context_message(message):
    return dict(hookSpecificOutput=dict(hookEventName='UserPromptSubmit', additionalContext=message))


def observe_argv(root, selection='all'):
    return [sys.executable, '-I', str(HERE/'goal_delivery.py'), 'observe', str(root), str(selection)]


def instructions(rule, *, resumed=False):
    commands = '\n'.join(shlex.join(row['argv']) for row in rule['checks'])
    verify = shlex.join(observe_argv(rule['project']))
    verb = 'Continue the saved goal using the existing files' if resumed else 'Begin the requested work with the project files'
    return context_message(f'{verb}. The installed goal-loop hook has bound the original request and '
        f'approved checks. Objective: {rule["objective"]}\n'
        f'Project directory: {rule["project"]}\nEditable paths: {", ".join(rule["files"])}\n'
        f'Approved check commands, if needed during work:\n{commands}\n'
        f'To check all registered acceptance criteria together, use Bash: {verify}\n'
        'For work on an existing artifact, start with Read on its absolute path with offset 1 and limit 80, '
        'before editing or running a check. Read further excerpts as needed. Use Bash for the listed commands only. '
        'Work directly on the artifact, '
        'then summarize the result. The hook handles the ledger and acceptance.')


def contract(rule, approval):
    # The Gate freezes the installed executor as an instrument. The registry
    # separately pins checker inputs, so an artifact named in argv stays editable.
    command = shlex.join([sys.executable, '-I', str(HERE/'goal_delivery.py'), 'check', rule['project']])
    require('`' not in command and '\n' not in command, 'unsupported delivery checker path')
    rows = [f'- AC-{i} | {row["name"]} | check: `{command} {i}` | expected: exit=0'
            for i, row in enumerate(rule['checks'], 1)]
    return ('# Goal contract\n\n## Objective\n\n'+rule['objective']+
            '\n\n## Exit policy\n\nexit: threshold\n\n## Acceptance criteria\n\n'+'\n'.join(rows)+
            '\n\n## Approval\n\ndelivery-authorization: '+approval+'\napproved: <pending>\n').encode()


def plan(rule):
    return ('- [ ] T1 Deliver the registered objective | owner=controller | files='+','.join(rule['files'])+'\n').encode()


def turn(session, transcript, prompt, member):
    return dict(session=session, transcript=str(transcript), prompt=prompt, at=time.time(),
                prior_result=member.get('completionResultId'), generation=uuid.uuid4().hex)


def start(root, backend, session, origin, prompt, payload):
    match = SUBMIT.fullmatch(prompt)
    if not match or not approval_path(root, match[1]).is_file():
        return None
    transcript = native_file(payload, session)
    member = native_member(transcript, session) if transcript else None
    if not member or member.get('state') not in ('running', 'blocked'):
        return None
    state = root/'.goal'
    if (state/'runner.json').exists() or (state/'goal.md').exists() or current(root):
        return None
    rule = approved(root, match[1])
    binding = checksum(rule)
    active = host.begin(root, backend, session, rule['seconds'], origin, request=prompt, exclusive=True)
    record = dict(version=1, project=str(root), run=active['run'], objective=rule['objective'],
                  review_phrases=context.quality.uncovered_phrases(rule['objective'],
                      [s for check in rule['checks'] for s in check.get('covers', [])]),
                  diagnostic_mode='active' if rule.get('diagnostic_trial') else 'shadow',
                  authorization=binding, state='preparing', turn=turn(session, transcript, prompt, member),
                  entered=origin['epoch'], deadline=active['deadline_epoch'], empty=0, rounds=0,
                  initial_plan=file_hash(state/'work-plan.md'), last_files=host.crew.scope_digest(root, rule['files']))
    if record['review_phrases']:
        record.update(initial_files=record['last_files'], initial_writes=[])
    with host.locked(root):
        require(not current(root) and not (state/'goal.md').exists(), 'a goal already owns the project ledger')
        host.save(root/RECEIPT, record)
    prepare(root, record, rule)
    return instructions(rule)


def prepare(root, record, rule):
    with context.access(root, write=True) as (_, state, _):
        require(current(root) == record and record['state'] == 'preparing', 'registered contract preparation changed')
        draft = contract(rule, record['authorization'])
        goal, work_plan = state/'goal.md', state/'work-plan.md'
        if goal.exists():
            body = re.sub(rb'^approved: [0-9a-f]{8} .*$', b'approved: <pending>', goal.read_bytes(), flags=re.M)
            require(body == draft, 'registered contract draft changed')
        else:
            store._atomic(goal, draft)
        planned = plan(rule)
        if work_plan.read_bytes() != planned:
            require(record.get('initial_plan') == file_hash(work_plan), 'initial work plan changed')
            store._atomic(work_plan, planned)
    result = subprocess.run(['bash', str(HERE/'goal_ctl.sh'), 'stamp', '--project', str(root), '--auto',
                             '--operation-id', 'desktop-stamp-'+record['run']], cwd=root, capture_output=True,
                            text=True, timeout=3)
    require(result.returncode == 0, result.stderr.strip() or 'desktop contract stamp failed')
    require(update(root, record, state='active', contract=file_hash(goal), last_error=None) is not None,
            'registered delivery changed during entry')


def on_prompt(root, record, backend, session, action, prompt, payload):
    if action == 'resume' and len(prompt.split()) == 2 and record['state'] != 'review-required':
        if record['state'] == 'completed':
            return context_message('This goal already has a saved settlement. Report the current status if needed.')
        transcript = native_file(payload, session)
        member = native_member(transcript, session) if transcript else None
        if not member or member.get('state') not in ('running', 'blocked'):
            return context_message('The original desktop identity is unavailable. Report the registered goal as awaiting recovery.')
        state = root/'.goal'
        if (state/'store/pending').exists():
            return context_message('Recover the original pending ledger transaction before resuming.')
        control = host.goal_control(root)
        attempt = record['turn']
        old = native_member(Path(attempt['transcript']), attempt['session'])
        paused = control and control['mode'] == 'paused'
        if record['state'] == 'closing' or (record['state'] == 'awaiting-terminal' and not paused and
                                           (session != attempt['session'] and old and old['state'] != 'stopped')):
            launch(root, record['run'])
            return context_message('The original turn has a pending settlement. Observe that receipt with status; continue when it is resolved.')
        if session != attempt['session'] and old and old['state'] in ('running', 'blocked'):
            return context_message('The original desktop session is still running or awaiting approval. Keep that handle and report its status.')
        require(record['state'] != 'preparing', 'registered contract preparation was interrupted; inspect with recover')
        rule = approved(root, record['objective'], record['authorization'])
        require(file_hash(state/'goal.md') == record['contract'], 'registered acceptance contract changed')
        value, status_code = module('goal_commands').resume(root, backend, session, True, with_context=False)
        if status_code or not value.get('resumed'):
            return context_message(value['next'])
        resumed = update(root, record, state='active', turn=turn(session, transcript, prompt, member),
                         continue_token=None, stop=None, empty=0, rounds=0, idle_rounds=0, stop_advances=0, review_defects=None, check_history=[], last_error=None)
        require(resumed is not None, 'delivery changed while resuming; inspect status')
        return instructions(rule, resumed=True)
    if record['turn']['session'] != session or record['state'] not in ('active', 'continuing', 'awaiting-terminal', 'closing'):
        return None
    if action is not None:
        return None
    if prompt == record['turn']['prompt']:
        return context_message('The original goal is already registered in this session. Observe the existing run.')
    if update(root, record, state='review-required', amendment=prompt) is not None:
        return context_message('The latest user instruction takes priority. Review it against the original bound contract '
                               'using the ordinary goal-loop flow before further acceptance.')
    return None


def pretool(root, path, record, session, payload):
    if record['turn']['session'] != session or record['state'] == 'review-required':
        return None
    current_host = host.load(host.session_path(path, 'claude', session))
    name = payload.get('tool_name')
    try:
        tool = payload.get('tool_input') or {}
        if payload.get('agent_id') or name in ('Agent', 'Task'):
            require(record.get('review_phrases') and record['state'] in ('active', 'continuing'),
                    'no independent desktop review pending')
            if not payload.get('agent_id'):
                match = host.HEADER.match(tool.get('prompt', ''))
                require(match and host.get(path, match[1])[1].get('review'), 'expected an independent review ticket')
            # The host binds the invocation, verifies ready, and fences reviewer reads.
            return None
        if host.control_command(root, path, current_host, payload):
            return {}
        if name in ('Read', 'Glob', 'Grep'):
            target = (root/Path(tool.get('file_path' if name == 'Read' else 'path') or '.')).resolve()
            require(target == root or root in target.parents, 'read outside the registered project')
            return {}
        require(record['state'] in ('active', 'continuing'), 'use status or resume for the registered goal')
        host.limits(root)
        rule = approved(root, record['objective'], record['authorization'])
        require(not payload.get('agent_id'), 'the registered goal runs in the primary session')
        if name in ('Edit', 'Write'):
            host.owned_write(root, rule['files'], tool.get('file_path'))
            target = Path(tool['file_path'])
            require((root/target).resolve().relative_to(root).as_posix() in rule['files'], 'write outside approved files')
            return {}
        if name == 'Bash':
            command = tool.get('command')
            prepared = (record.get('stop') or {}).get('prepare_review')
            if prepared and command == prepared:
                return {}
            selection = 'all' if command == shlex.join(observe_argv(root)) else next((
                index for index, item in enumerate(rule['checks'], 1)
                if command == shlex.join(item['argv'])), None)
            if selection is not None:
                require(payload.get('transcript_path') == record['turn']['transcript'], 'unbound check transcript')
                call = host.identity(payload.get('tool_use_id'))
                argv = observe_argv(root, selection) + ['--tool', record['turn']['generation'], call]
                updated = dict(tool, command=shlex.join(argv))
                return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': updated}}
        return host.deny('registered goal tools are Read, Glob, Grep, scoped Edit/Write and the exact approved checks')
    except ERRORS as exc:
        return host.deny(str(exc))


def policy_after_read(root, record, payload):
    session = payload['session_id']
    if (payload.get('tool_name') != 'Read' or payload.get('agent_id') or record['state'] != 'active'
            or record['turn']['session'] != session):
        return None
    if not host.policy_registered(root):
        return None
    value = (payload.get('tool_input') or {}).get('file_path')
    call = payload.get('tool_use_id')
    if not isinstance(value, str) or not isinstance(call, str) or not call:
        return None
    path = (root/value).resolve()
    if root not in path.parents or path.relative_to(root).as_posix() not in record['last_files']:
        return None
    delivery = record.get('policy')
    adapter = module('goal_policy_host')
    if delivery is None:
        with host.locked(root) as (_, receipts):
            if current(root) != record or host.crew.scope_digest(root, record['last_files']) != record['last_files']:
                return None
            original = host.load(host.session_path(receipts, 'claude', session, 'prompt'))['origin']
            bound = host.active(receipts, root, session=session, backend='claude')
            deadline, cap = host.limits(root)
            with host.crew.read_ledger(root) as (state, _):
                ledger = store.verify_views(state)
            live = dict(bound, deadline_epoch=deadline, deadline_monotonic=cap, scope='host-prompt-entry')
            frame = adapter.bind_tool(live, ledger, original, dict(tool_use_id=call, file=str(path)),
                                      local_deadline=budget.earliest(cap, time.monotonic()+.05))
            delivery = dict(tool_use_id=call, frame=frame)
            host.save(root/RECEIPT, dict(record, policy=delivery))
    if delivery['tool_use_id'] != call or delivery['frame'] is None:
        return None
    return dict(hookSpecificOutput=dict(hookEventName='PostToolUse', additionalContext=adapter.read_policy_text(delivery['frame'])))


def checker_env():
    # Gate retains its ledger lock while measuring, but closes the descriptor
    # in the checker. Independent projects must acquire their own locks.
    return {key: value for key, value in os.environ.items()
            if not key.startswith(('GOAL_ACCESS_', 'GOAL_CLOSE_', 'GOAL_WRITER_', 'GOAL_GATE_'))}


def check(root, index):
    record = current(root)
    require(record and record['project'] == str(root) and 1 <= index, 'unregistered delivery check')
    rule = approved(root, record['objective'], record['authorization'])
    require(index <= len(rule['checks']), 'unknown delivery check')
    check_argv = rule['checks'][index-1]['argv']
    os.chdir(root)
    os.execve(check_argv[0], check_argv, checker_env())


def native_rows(transcript):
    # A desktop history can grow across many runs. Never walk older history in a hook.
    with transcript.open('rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        if size > 8*1024*1024:
            stream.seek(size-8*1024*1024)
            stream.readline()
        else:
            stream.seek(0)
        for line in stream:
            if line.endswith(b'\n'):
                yield json.loads(line)


def timestamp(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(dt.tzinfo is not None, 'native terminal timestamp has no time zone')
    return dt.timestamp()


def visible(content):
    if isinstance(content, str):
        return content
    return '\n'.join(block['text'] for block in content if block.get('type') == 'text') if isinstance(content, list) else ''


def final_text(value):
    # cc-haha's native completion projection retains at most 8,000 characters.
    return checksum(value.strip()[:8000])


def descends_from(answer, user, nodes):
    parent, seen = answer.get('parentUuid'), set()
    while parent in nodes and parent not in seen:
        if parent == user['uuid']:
            return True
        seen.add(parent)
        predecessor = nodes[parent]
        if predecessor['type'] == 'user' and not (predecessor.get('isMeta') or predecessor.get('sourceToolAssistantUUID')):
            break
        parent = predecessor.get('parentUuid')
    return False


def terminal(root, record):
    attempt = record['turn']
    transcript, session = Path(attempt['transcript']), attempt['session']
    member = native_member(transcript, session)
    if not member or member.get('state') != 'completed' or member.get('stopped') is not False:
        return None
    result = member.get('completionResultId')
    if not isinstance(result, str) or not ID.fullmatch(result) or result == attempt['prior_result']:
        return None
    when = timestamp(member['completedAt'])
    if when < record['stop']['at']-.002 or record['deadline'] is not None and when > record['deadline']:
        return None
    identity = final_text(member['result'])
    if identity != record['stop']['reply']:
        return None
    slash, args = attempt['prompt'].split(maxsplit=1)
    expanded = (f'<command-message>{slash.removeprefix("/")}</command-message>\n'
                f'<command-name>{slash}</command-name>\n<command-args>{args}</command-args>')
    user, answer, nodes = None, None, {}
    for row in native_rows(transcript):
        if (row.get('sessionId') != session or row.get('isSidechain') is not False
                or row.get('cwd') != str(root) or row['type'] not in ('user', 'assistant')
                or timestamp(row['timestamp']) < attempt['at']-5):
            continue
        message = row['message']
        identifier = row['uuid']
        if identifier in nodes and nodes[identifier] != row:
            return None
        nodes[identifier] = row
        if row['type'] == 'user' and not (row.get('isMeta') or row.get('sourceToolAssistantUUID')):
            user, answer = (row if visible(message['content']) in (attempt['prompt'], expanded) else None), None
        elif user and row['type'] == 'assistant':
            answer = row
    if (not user or not answer or answer.get('isApiErrorMessage') or answer['message'].get('stop_reason') != 'end_turn'
            or final_text(visible(answer['message']['content'])) != identity or timestamp(answer['timestamp']) > when
            or not descends_from(answer, user, nodes)):
        return None
    return dict(source='cc-haha-desktop-result', session=session, result=result, at=when,
                user=user['uuid'], assistant=answer['uuid'], reply_sha256=identity)


def gate(root, mode, seconds):
    result = subprocess.run(['bash', str(HERE/'goal_gate.sh'), mode, '--project', str(root)], cwd=root,
                            capture_output=True, text=True, timeout=seconds)
    return dict(result=result.returncode, stdout=result.stdout, stderr=result.stderr)


def report_pass(report):
    return report.get('result') == 0 and re.search(r'^GATE: VERIFY-OK checked=[1-9][0-9]*$', report['stdout'], re.M)


def check_observation(ids, report):
    if report.get('result') in (0, 2):
        return context.feedback.observation(ids, report['stdout']+'\n'+report['stderr'], report['result'])
    return None


def check_ids(rule):
    return [f'AC-{i}' for i in range(1, len(rule['checks'])+1)]


def freeze_check_decision(root, record, rule, event, *, pending=(), review=None):
    contract = (root/'.goal/goal.md').read_text()
    requirements = [line for line in contract.splitlines() if line.startswith('- AC-')]
    control = dict(authorization=record['authorization'], deadline=record['deadline'], files=rule['files'],
                   review_phrases=record.get('review_phrases', []))
    if review is not None:
        control['original_review'] = review
    context.feedback.freeze_decision(
        event, run=record['run'], contract=record['contract'], objective=record['objective'],
        requirements=requirements, previous=record.get('decisions', ()), pending=pending, control=control)


def next_action(record, event, outcome=None):
    for decision in reversed(record.get('decisions', [])):
        if decision['generation'] != event['generation']:
            break
        if decision.get('action') and decision['at'] <= event['at'] and decision['id'] != event.get('decision'):
            decision.setdefault('operations', []).append(event)
            decision.setdefault('next', event)
            if outcome and set(decision['checks']).issubset(outcome['checks']):
                decision.setdefault('outcome', dict(decision=outcome['id'], at=outcome['at'], files=outcome['files'],
                    trend=outcome['trend'], open_checks=outcome['open_checks'], reused=bool(outcome.get('evidence'))))
            return decision
    return None


def tool_return(root, record, payload):
    name = payload.get('tool_name')
    inputs = payload.get('tool_input') or {}
    target = inputs.get('file_path', inputs.get('path', '.')) if isinstance(inputs, dict) else None
    call = payload.get('tool_use_id')
    if (name not in ('Read', 'Grep', 'Glob', 'Edit', 'Write') or not isinstance(target, str) or not isinstance(call, str)
            or not call or payload.get('agent_id') is not None or payload.get('session_id') != record['turn']['session']
            or payload.get('transcript_path') != record['turn']['transcript']):
        return
    write = name in ('Edit', 'Write')
    response = payload.get('tool_response')
    if write and (payload.get('hook_event_name') != 'PostToolUse' or payload.get('is_error')
                  or isinstance(response, dict) and (response.get('is_error') or response.get('success') is False)):
        return
    with host.locked(root):
        live = current(root)
        if (not live or live['run'] != record['run'] or live['turn'] != record['turn']
                or live['state'] not in ('active', 'continuing')
                or (host.goal_control(root) or {}).get('mode') == 'paused'):
            return
        decisions = live.get('decisions', [])
        if not decisions and not (write and 'initial_writes' in live):
            return
        if (any(step.get('tool_use_id') == call for step in live.get('initial_writes', ()))
                or any(step.get('tool_use_id') == call for d in decisions
                       for step in [d.get('next') or {}, *d.get('operations', [])])):
            return
        path = (root/target).resolve()
        if not path.is_relative_to(root):
            return
        event = dict(generation=live['turn']['generation'], at=time.time(), kind=name, tool_use_id=call,
                     path=path.relative_to(root).as_posix(), ok=payload['hook_event_name'] == 'PostToolUse')
        if write:
            if event['path'] not in live['last_files']:
                return
            if live.get('review_phrases'):
                file_state = host.crew.scope_digest(root, [event['path']])[event['path']]
                if file_state is None:
                    return
                event.update(session=payload['session_id'], sha256=file_state[1])
        if event['ok'] and name in ('Read', 'Grep', 'Glob'):
            event['inspection'] = checksum([name, inputs, payload.get('tool_response')])
        if not next_action(live, event):
            if not write or 'initial_writes' not in live:
                return
            live['initial_writes'].append(event)
        host.save(root/RECEIPT, live)


def local_trial_tool(root, record, payload):
    kind = payload.get('tool_name')
    call = payload.get('tool_use_id')
    inputs = payload.get('tool_input')
    target = inputs.get('file_path') if isinstance(inputs, dict) else None
    if (kind not in ('Read', 'Edit', 'Write') or not isinstance(target, str) or not isinstance(call, str)
            or payload.get('agent_id') or not any(d.get('local_trial') for d in record.get('decisions', []))):
        return
    with host.locked(root):
        live = current(root)
        if not live or live['run'] != record['run']:
            return
        improve = context.improvement_module()
        rows = live['decisions']
        origin = improve.pending_trial(rows)
        native = ['claude', payload.get('session_id'), payload.get('transcript_path')]
        owner = dict(generation=live['turn']['generation'], run=live['run'], contract=live['contract'])
        if (not origin or not improve.same_decision_owner(origin, owner) or live['turn'] != record['turn']
                or live['state'] not in ('active', 'continuing') or (host.goal_control(root) or {}).get('mode') == 'paused'
                or native[1:] != [live['turn']['session'], live['turn']['transcript']]):
            if improve.late_tool_return(rows, payload, native):
                host.save(root/RECEIPT, live)
            return
        rule = approved(root, live['objective'], live['authorization'])
        resolved = (root/target).resolve()
        if not resolved.is_relative_to(root):
            return
        relative = resolved.relative_to(root).as_posix()
        if kind != 'Read' and relative not in rule['files']:
            return
        response = payload.get('tool_response')
        valid = kind != 'Read' or origin['files'] == host.crew.scope_digest(root, rule['files'])
        if improve.trial_tool(root, rows, owner, kind, call, relative, improve.tool_phase(payload), inputs=inputs,
                              native=native, response=response, product_current=valid):
            host.save(root/RECEIPT, live)


def freeze_review_history(root, record, artifact):
    """Publish only observed writes and check results. The caller holds the host lock."""
    rows = [dict(type='binding', run=record['run'], contract=record['contract'], artifact=artifact,
                 authorization=record['authorization'], initial_files=record.get('initial_files'),
                 initial_write_capture='recorded' if 'initial_writes' in record else 'unknown (legacy receipt)',
                 times='Unix seconds; writes are observed at PostToolUse; null means unavailable')]
    rule = approved(root, record['objective'], record['authorization'])
    for index, check in enumerate(rule['checks'], 1):
        rows.append(dict(type='criterion', id=f'AC-{index}', name=check['name'], argv=check['argv'],
                         covers=check.get('covers', [])))
    events, writes = [], list(record.get('initial_writes', ()))
    for decision in record.get('decisions', ()):
        # Old receipts may record only the first next action.
        writes.extend(decision.get('operations', ()))
        if decision.get('next'):
            writes.append(decision['next'])
        observed = decision.get('observation')
        passed = context.feedback.passed_checks(observed) if observed is not None else None
        ids = decision.get('checks', [])
        results = {key: 'UNKNOWN' if passed is None else ('PASS' if key in passed else 'FAIL') for key in ids}
        events.append(dict(type='check', source=decision.get('source'), decision=decision.get('id'),
                           generation=decision.get('generation'), tool_use_id=decision.get('tool_use_id'),
                           started=decision.get('started'), at=decision.get('at'), checks=ids,
                           selection=decision.get('selection'), results=results, files=decision.get('files'),
                           reused_from=decision.get('evidence', {}), details=decision.get('details', {})))
    seen = set()
    for write in writes:
        key = (write.get('generation'), write.get('tool_use_id'))
        if (not key[1] or key in seen or not write.get('ok') or write.get('kind') not in ('Edit', 'Write')
                or write.get('path') not in record['last_files']):
            continue
        seen.add(key)
        events.append(dict(type='write', source='PostToolUse', kind=write['kind'], generation=key[0],
                           session=write.get('session'), tool_use_id=key[1], at=write.get('at'),
                           path=write['path'], sha256=write.get('sha256')))
    rows.extend(sorted(events, key=lambda item: (item['at'] is None, item['at'] or 0)))
    return publish_review_history(root, rows)


def publish_review_history(root, rows):
    data = b''.join(store._encode(row)+b'\n' for row in rows)
    path = host.safe(root/RECEIPT.parent/('review-process-'+store._hash(data)+'.jsonl'))
    if path.exists():
        require(path.is_file() and path.read_bytes() == data, 'frozen review process evidence changed')
    else:
        store._atomic(path, data)
    return path.relative_to(root).as_posix()


REPAIR_GUIDANCE = {
    'repair': 'Inspect the permitted check and repair the saved artifact.',
    'change-approach': 'Change approach. Inspect one failing example and test a different explanation.',
    'diagnose': 'Isolate one failing example. Inspect its expected and actual result before making another edit.',
    'report-gap': 'Report the remaining gap and its evidence.',
}
SUBMIT_GUIDANCE = (
    'All registered checks passed on the current files. Finish this turn with your final reply '
    'summarizing the saved files and the checks that passed. The desktop Stop hook runs the original '
    'final verification and records its outcome.'
)
STALLED_ACTIONS = {'change-approach', 'diagnose', 'report-gap'}


def repair_guidance(feedback, details, focus=None):
    text = 'The registered checks still fail: '+', '.join(feedback['open_checks'])+'.'
    for key, cases in feedback['failing_cases'].items():
        text += ' '+key+' failing cases: '+', '.join(cases[:8])+'.'
    if feedback['regressed_checks']:
        text += ' Restore the previously passing evidence for '+', '.join(feedback['regressed_checks'])+'.'
    if feedback['trend'] == 'advanced':
        text += ' Verified progress. Continue from the remaining failures.'
    action = feedback['action']
    if focus and focus.get('diagnostic_record'):
        return (text+f" Read {focus['diagnostic_record']} now. The direct check passed and the group "
                "failed on the same criterion and saved files. Compare the commands and failure output "
                "before choosing the next repair.")
    if focus and focus.get('prior'):
        prior = focus['prior']
        if prior['same_artifact']:
            text += ' The previous observation covered the same saved files.'
        actions = [step.get('path', step['kind']) for step in prior['actions']]
        if actions:
            text += ' Recorded actions before this result include '+', '.join(actions)+'.'
    if action in ('change-approach', 'diagnose') and feedback['failing_cases']:
        for key, cases in feedback['failing_cases'].items():
            example = details.get(key, {}).get('example')
            if example and example['case'] in cases:
                expected, actual = json.dumps(example['expected']), json.dumps(example['actual'])
                return (text+f' {REPAIR_GUIDANCE[action]} Trace {key} case {example["case"]}.'
                        f' The check expected {expected} and got {actual}.')
        key, cases = next(iter(feedback['failing_cases'].items()))
        return text+f' {REPAIR_GUIDANCE[action]} Start with {key} case {cases[0]}.'
    text += ' '+REPAIR_GUIDANCE[action]
    if focus and action in ('change-approach', 'diagnose'):
        text += ' '+focus['probe']
    return text


def check_details(report, observed, ids, selection, code):
    """Capture exit status and one short, structured example from the verifier."""
    if observed is None:
        return {}
    if selection == 'all':
        return context.feedback.verifier_details(report['stdout'], observed, ids)
    lines = report['stdout'].splitlines()
    marker = lines[-2].removeprefix('GOAL_DIAG ') if len(lines) > 1 and lines[-2].startswith('GOAL_DIAG ') else ''
    key = ids[0]
    detail = dict(exit=code)
    failures = context.feedback.case_results(observed).get(key, {}).get('failed')
    if example := context.feedback.failure_example(marker, failures):
        detail['example'] = example
    return {key: detail}


def run_observation(root, rule, selection, ids, seconds, deadline):
    if selection == 'all':
        report = gate(root, '--verify', seconds)
        observed = check_observation(ids, report)
        # This tool reports a measurement. The FAIL verdict remains in its output.
        return report, observed, 0 if observed is not None else report['result']
    argv = rule['checks'][int(selection)-1]['argv']
    state = dict(line.split('=', 1) for line in (root/'.goal/state.rec').read_text().splitlines() if '=' in line)
    timeout = budget.earliest(int(state['check_timeout']), seconds)
    limit = ['--deadline-epoch', str(deadline)] if deadline is not None else []
    command = [sys.executable, '-I', str(HERE/'goal_bounded.py'), '--owner', str(os.getpid()),
               '--seconds', str(timeout), *limit, '--', *argv]
    result = subprocess.run(command, cwd=root, env=checker_env(), capture_output=True, text=True, errors='replace')
    observed = None
    if 0 <= result.returncode <= 128 and result.returncode not in (124, 127) and not result.stderr.startswith('BOUNDED: ERROR'):
        lines = result.stdout.splitlines()
        observed = context.feedback.check_result(ids[0], result.returncode == 0, lines[-1] if lines else '')
    return dict(stdout=result.stdout, stderr=result.stderr), observed, result.returncode


def direct_pass_before(record, event, key):
    """The most recent measurement of this criterion must be an actual direct pass."""
    preceding = [row for row in completed_observations(record) if row['id'] != event['id'] and key in row['checks']]
    if not preceding:
        return None
    prior = preceding[-1]
    if (prior.get('selection') == key[3:] and prior['files'] == event['files']
            and prior['at'] <= event['started'] and not prior.get('evidence')
            and prior['observation'] is not None and key in context.feedback.passed_checks(prior['observation'])):
        return prior


def conflict_advice(root, rule, record, event, feedback, report):
    if (event['selection'] != 'all' or event.get('evidence') or feedback['trend'] == 'advanced'
            or feedback['action'] not in ('repair', 'change-approach', 'diagnose')):
        return None
    for key in feedback['open_checks']:
        prior = direct_pass_before(record, event, key)
        if prior is None:
            continue
        mode = 'active' if rule.get('diagnostic_trial') and not record.get('trial_withdrawn') else 'shadow'
        relative = RECEIPT.parent/('check-conflict-'+event['id']+'.json')
        check = rule['checks'][int(key[3:])-1]
        groups = [row for row in completed_observations(record) if row.get('selection') == 'all'
                  and not row.get('evidence') and row['at'] <= event['at']]
        trend = context.feedback.evaluate(event['checks'], [row['observation'] for row in groups])['trend']
        receipt = dict(version=1, run=record['run'], contract=record['contract'], files=event['files'],
                       criterion=key, requirement=check['name'], direct_decision=prior['id'],
                       direct_argv=check['argv'], direct_exit=prior['details'][key]['exit'],
                       group_decision=event['id'], group_trend=trend,
                       group_argv=['bash', str(HERE/'goal_gate.sh'), '--verify', '--project', str(root)],
                       gate_row=next(line for line in report['stdout'].splitlines()
                                     if line.startswith('GATE: VERIFY '+key+'|FAIL|')))
        try:
            host.save(root/relative, receipt)
        except (ValueError, OSError) as exc:
            print(f'Goal Loop diagnostic record unavailable: {exc}', file=sys.stderr)
            return None
        return dict(policy='direct-pass-group-fail-v1', mode=mode, criterion=key,
                    direct_decision=prior['id'], record=relative.as_posix(),
                    recommendation='repair' if trend == 'advanced' else 'diagnose')
    return None


def withdraw_trial(root, run):
    with host.locked(root):
        record = current(root)
        require(record and record['run'] == run, 'trial run mismatch')
        if not record.get('trial_withdrawn'):
            record['trial_withdrawn'] = time.time()
            host.save(root/RECEIPT, record)
    return dict(run=run, trial='withdrawn')


def observe(root, selection, generation, call):
    with ExitStack() as execution:
        return observe_check(root, selection, generation, call, execution)


def claimed_observation(path, key, execution):
    fd = os.open(path/('check-'+key+'.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    execution.callback(os.close, fd)
    try:
        host.store.fcntl.flock(fd, host.store.fcntl.LOCK_EX | host.store.fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def submission_readiness(root, path, record, event):
    """Check remaining obligations on the verified files under the host lock."""
    pending = [dict(kind='check', id=row['id']) for row in record['decisions']
               if row['generation'] == event['generation'] and 'observation' not in row]
    review = dict(status='pending') if record.get('review_phrases') else None
    try:
        attempts = [row for row in host.attempts(path) if row['run'] == record['run']]
        pending.extend(dict(kind='attempt', id=row['id']) for row in attempts
                       if row['phase'] not in ('returned', 'failed', 'cancelled'))
        if (root/'.goal/store/pending').exists():
            pending.append(dict(kind='ledger-transaction'))
        remaining = None if record['deadline'] is None else record['deadline']-time.time()
        if review is not None and not pending and (remaining is None or remaining > 0) and any(
                (row.get('review_result') or {}).get('coverage') for row in attempts):
            original = original_review(root, remaining)
            review = {key: original[key] for key in ('status', 'artifact', 'receipts') if key in original}
    except ERRORS:
        pending.append(dict(kind='controller-evidence', status='unavailable'))
    ready = (not pending and (review is None or review['status'] == 'passed')
             and (record['deadline'] is None or time.time() < record['deadline']))
    return ready, pending, review


def observe_check(root, selection, generation, call, execution):
    identity = checksum([generation, host.identity(call)])
    deadline, cap = host.limits(root)
    with host.locked(root) as (_, path):
        record = current(root)
        require(record and record['turn']['generation'] == generation and record['state'] in ('active', 'continuing')
                and (host.goal_control(root) or {}).get('mode') != 'paused',
                'the original tool turn is no longer active')
        rule = approved(root, record['objective'], record['authorization'])
        require(file_hash(root/'.goal/goal.md') == record['contract'], 'registered acceptance contract changed')
        ids = check_ids(rule)
        if selection != 'all':
            require(selection.isdigit() and 1 <= int(selection) <= len(ids), 'unknown registered check')
            ids = [ids[int(selection)-1]]
        decisions = record.setdefault('decisions', [])
        files = host.crew.scope_digest(root, rule['files'])
        prior = next((d for d in decisions if d['id'] == identity), None)
        if prior is not None:
            if prior['files'] == files and 'code' in prior:
                if prior['action'] == 'submit' and (completed_observations(record)[-1] is not prior
                        or not submission_readiness(root, path, record, prior)[0]):
                    print('Goal Loop check '+identity[:12]+' was already recorded. Use the latest registered evidence.')
                else:
                    emit_observation(root, prior)
                return prior['code']
            print('Goal Loop check '+identity[:12]+' already recorded. Await the original result or inspect its status.')
            return 75
        key = checksum([record['run'], generation, record['contract'], record['authorization'], files, selection])
        if not claimed_observation(path, key, execution):
            in_flight = next((d['id'] for d in reversed(decisions) if d.get('work_key') == key), None)
            if in_flight:
                print('Goal Loop check '+in_flight[:12]+' is already in flight. Use its original result.')
            else:
                print('An equivalent Goal Loop check is already in flight.')
            return 75
        event = dict(id=identity, generation=generation, source='tool', selection=selection, checks=ids, action=None,
                     tool_use_id=call, started=time.time(), files=files, work_key=key)
        reused = reuse_check(record, rule, ids, event['files'], selection)
        decisions.append(event)
        host.save(root/RECEIPT, record)
    if reused is not None:
        report, observed, code, evidence, details = reused
    else:
        evidence = {}
        try:
            seconds = None if cap is None else max(0, cap-time.monotonic())
            report, observed, code = run_observation(root, rule, selection, ids, seconds, deadline)
        except subprocess.TimeoutExpired:
            report = dict(stdout='', stderr='Registered verification reached the original deadline.\n')
            observed, code = None, 124
        details = check_details(report, observed, ids, selection, code)
    with host.locked(root) as (_, path):
        live = current(root)
        require(live and live['turn'] == record['turn'] and live['state'] in ('active', 'continuing')
                and (host.goal_control(root) or {}).get('mode') != 'paused', 'registered tool turn ended during verification')
        approved(root, live['objective'], live['authorization'])
        require(file_hash(root/'.goal/goal.md') == live['contract']
                and event['files'] == host.crew.scope_digest(root, rule['files']),
                'registered artifact or contract changed during verification')
        decisions = live['decisions']
        event = next(row for row in decisions if row['id'] == identity)
        finished = time.time()
        if record['deadline'] is not None and finished > record['deadline']:
            observed, code = None, 124
            evidence, details = {}, {}
        event.update(at=finished, observation=observed, code=code)
        if evidence:
            event['evidence'] = evidence
        if details:
            event['details'] = details
        feedback = desktop_feedback(live, ids)
        event.update(action=feedback['action'], trend=feedback['trend'], open_checks=feedback['open_checks'])
        prior = next_action(live, dict(generation=generation, at=event['started'], kind='check', decision=identity,
                                      tool_use_id=call, ok=observed is not None), event)
        focus = context.feedback.repair_focus(feedback, details)
        trial = conflict_advice(root, rule, live, event, feedback, report)
        if trial:
            event['diagnostic_trial'] = trial
            if trial['mode'] == 'active':
                event['baseline_action'] = event['action']
                event['action'] = feedback['action'] = trial['recommendation']
                if trial['recommendation'] == 'diagnose':
                    focus = dict(criterion=trial['criterion'], diagnostic_record=trial['record'],
                                 probe='Compare the direct and group check results on the same files.')
                else:
                    feedback.update(trend='advanced', regressed_checks=[])
        if focus:
            if prior:
                focus['prior'] = context.feedback.prior_attempt(prior, prior['files'] == event['files'])
            event['focus'] = focus
        if feedback['action'] in REPAIR_GUIDANCE:
            event['guidance'] = repair_guidance(feedback, details, focus)
        pending, review = (), None
        if (selection == 'all' and code == 0 and all(event['files'].values())
                and report_pass(report) and context.feedback.passed_checks(observed) == ids):
            ready, pending, review = submission_readiness(root, path, live, event)
            if ready:
                event.update(action='submit', guidance=SUBMIT_GUIDANCE)
        freeze_check_decision(root, live, rule, event, pending=pending, review=review)
        if (root/'.goal/proposals/improvement.json').is_file() or any(d.get('local_trial') for d in decisions):
            improve = context.improvement_module()
            local = improve.local_check(root, decisions, event, live['run'], live['contract'],
                                        publish=lambda: host.save(root/RECEIPT, live))
            if local and 'result' not in local:
                event['baseline_action'] = event['action']
                event['baseline_guidance'] = event.get('guidance')
                event.update(action='diagnose', guidance=improve.trial_guidance(local))
            elif local:
                event['guidance'] = (event.get('guidance') or '') + ' Local diagnostic trial '+local['result']['status']+'.'
        host.save(root/RECEIPT, live)
    sys.stdout.write(report['stdout'])
    sys.stderr.write(report['stderr'])
    if 'guidance' in event:
        emit_observation(root, event)
    return code


def emit_observation(root, event):
    message = event.get('guidance') or f"Registered observation recorded with route {event['action']}."
    local = event.get('local_trial') or {}
    if local and not context.improvement_module().local_status(root, [event])['next']:
        message = event.get('baseline_guidance') or 'Use the current registered check evidence.'
    print('Goal Loop '+event['id'][:12]+'. '+message)


def completed_observations(record):
    generation = record['turn']['generation']
    return sorted((event for event in record.get('decisions', [])
                   if event['generation'] == generation and 'observation' in event), key=lambda event: event['at'])


def combine_observations(ids, latest):
    if any(latest.get(key) is None for key in ids):
        return None
    passed = [key for key in ids if key in context.feedback.passed_checks(latest[key])]
    cases = {key: context.feedback.case_results(latest[key])[key] for key in ids
             if key in context.feedback.case_results(latest[key])}
    metrics = {key: latest[key]['metrics'][key] for key in ids if isinstance(latest[key], dict)
               and key in latest[key].get('metrics', {})}
    if metrics:
        return dict(passed=passed, cases=cases, metrics=metrics)
    return dict(passed=passed, cases=cases) if cases else passed


def observation_series(record, ids, since=None):
    """Measure the first duplicate, then count only new evidence or distinct inspections."""
    checks = set(ids)
    seen, history = set(), []
    last, repeats, inspections = None, 0, set()
    new_inspection = ignored = False
    for event in completed_observations(record):
        if since is not None and event['at'] < since:
            continue
        evidence = event.get('evidence', {})
        basis = tuple(evidence.get(key, event['id']) for key in ids)
        if checks.issubset(event['checks']) and (basis not in seen or event['source'] == 'tool'):
            fresh = basis not in seen
            seen.add(basis)
            observation = combine_observations(ids, dict.fromkeys(ids, event['observation']))
            signature = (event['files'], observation,
                         [event.get('details', {}).get(key, {}).get('example') for key in ids])
            if signature != last:
                repeats, inspections = 0, set()
            else:
                repeats += 1
            ignored = repeats >= 2 and not new_inspection
            if fresh and (repeats < 2 or new_inspection):
                history.append(observation)
            last, new_inspection = signature, False
        for step in event.get('operations', []):
            key = step.get('inspection')
            if key and key not in inspections:
                inspections.add(key)
                new_inspection = True
    if not history and since is None:
        # Earlier receipts only recorded full Stop checks.
        history = [combine_observations(ids, dict.fromkeys(ids, row)) for row in record.get('check_history', [])]
    return history, ignored


def observation_history(record, ids, *, since=None):
    return observation_series(record, ids, since)[0]


def measured_feedback(record, ids, since=None):
    history, ignored = observation_series(record, ids, since)
    feedback = context.feedback.evaluate(ids, history)
    if ignored and feedback['action'] in ('change-approach', 'diagnose'):
        feedback.update(action='report-gap', reason='repeated check after diagnosis without new evidence')
    return feedback


def desktop_feedback(record, ids):
    feedback = measured_feedback(record, ids)
    open_checks = feedback['open_checks']
    if not open_checks or open_checks == ids or feedback['trend'] == 'advanced':
        return feedback
    # A group of partial checks can prove stagnation on all remaining criteria.
    advanced_at = next((event['at'] for event in reversed(completed_observations(record))
                        if event['checks'] == ids and event.get('trend') == 'advanced'), None)
    partial = measured_feedback(record, open_checks, advanced_at)
    if partial['no_gain_streak'] > feedback['no_gain_streak']:
        feedback.update(action=partial['action'], no_gain_streak=partial['no_gain_streak'], stall_checks=open_checks)
    return feedback


def current_observation(record, ids, files):
    """Read the latest tool evidence for each criterion on the current saved files."""
    latest, evidence = {}, {}
    for event in reversed(completed_observations(record)):
        reusable = event['files'] == files and (event['source'] == 'tool' or 'evidence' in event)
        for key in ids:
            if key not in event['checks']:
                continue
            latest.setdefault(key, event['observation'] if reusable else None)
            evidence.setdefault(key, event.get('evidence', {}).get(key, event['id']))
        if len(latest) == len(ids):
            break
    observed = combine_observations(ids, latest)
    return (observed, evidence) if observed is not None else (None, {})


def referenced_details(record, evidence):
    by_id = {event['id']: event.get('details', {}) for event in record.get('decisions', [])}
    details = {}
    for key, identity in evidence.items():
        source = by_id.get(identity, {})
        if key in source:
            details[key] = source[key]
    return details


def reuse_check(record, rule, ids, files, selection):
    if not all(rule['checks'][int(key[3:])-1].get('reuse') for key in ids):
        return None
    observed, evidence = current_observation(record, ids, files)
    if observed is None:
        return None
    feedback = desktop_feedback(record, ids)
    if feedback['action'] not in STALLED_ACTIONS:
        return None
    failed = set(ids).difference(context.feedback.passed_checks(observed))
    cases = context.feedback.case_results(observed)
    if not failed or not failed.issubset(cases):
        return None
    details = referenced_details(record, evidence)
    if details.keys() != set(ids):
        return None
    output = []
    for key in ids:
        exit_code = details[key]['exit']
        status = 'FAIL' if exit_code else 'PASS'
        output.append(f'Reused registered check {key} from {evidence[key][:12]}. {status} (exit {exit_code}).\n')
    code = 0 if selection == 'all' else details[ids[0]]['exit']
    return dict(stdout=''.join(output), stderr=''), observed, code, evidence, details


def launch(root, run):
    return subprocess.Popen([sys.executable, '-I', str(HERE/'goal_delivery.py'), 'settle', str(root), run],
                            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True).pid


def original_review(root, remaining):
    state = root/'.goal'
    digest = gate(root, '--digest', remaining)
    artifact = digest['stdout'].strip()
    require(digest['result'] == 0 and re.fullmatch(r'v2-[0-9a-f]{64}', artifact), 'no current artifact digest')
    iteration = re.search(r'^iteration=(\d+)$', (state/'state.rec').read_text(), re.M)
    require(iteration, 'missing registered iteration')
    coverage = context.quality.coverage_status(root, file_hash(state/'goal.md'), artifact, int(iteration[1])+1)
    require(coverage is not None, 'missing registered original-request review freeze')
    prepare = shlex.join([sys.executable, '-I', str(HERE/'goal_host.py'), 'prepare-review', str(root), artifact, '--auto'])
    return dict(coverage, artifact=artifact, prepare_review=prepare if coverage['status'] == 'pending' else None)


def stop(root, record, payload):
    attempt = record['turn']
    if (record['state'] not in ('active', 'continuing', 'awaiting-terminal')
            or attempt['session'] != payload['session_id'] or attempt['transcript'] != payload.get('transcript_path')
            or not isinstance(payload.get('last_assistant_message'), str)):
        return {}
    with host.locked(root):
        if current(root) != record:
            return {}
        if record['state'] == 'awaiting-terminal':
            return {}
        control = host.goal_control(root)
        if control and control['mode'] == 'paused':
            return {}
        rule = approved(root, record['objective'], record['authorization'])
        active = payload.get('stop_hook_active') is True
        reply = final_text(payload['last_assistant_message'])
        previous = record.get('stop') or {}
        preceding = record.get('continue_token')
        if preceding:
            # Stock cc-haha writes the accepted Stop feedback as a meta user row.
            # A second notification for the original Stop cannot spend another round.
            seen = any(line.get('isMeta') is True and line.get('type') == 'user' and
                       visible(line['message']['content']).startswith('Stop hook feedback:\n'+MARKER+preceding)
                       for line in native_rows(Path(attempt['transcript']))) if active else False
            if not seen:
                return dict(decision='block', reason=previous['reason'])
        started = time.time()
        remaining = None if record['deadline'] is None else record['deadline']-started
        require(file_hash(root/'.goal/goal.md') == record['contract'], 'registered acceptance contract changed')
        files = host.crew.scope_digest(root, rule['files'])
        ids = check_ids(rule)
        observed, evidence = current_observation(record, ids, files)
        report = {}
        timed_out = False
        already_requested = previous.get('verification_requested') and previous.get('files') == files
        if observed is None and (remaining is None or remaining > 2) and not already_requested:
            try:
                report = gate(root, '--verify', 1.6 if remaining is None else min(1.6, remaining-1))
                observed = check_observation(ids, report)
            except subprocess.TimeoutExpired:
                timed_out = True
        if files != host.crew.scope_digest(root, rule['files']):
            observed, evidence = None, {}
        token = uuid.uuid4().hex
        decision = dict(id=token, generation=attempt['generation'], at=time.time(), source='stop',
                        files=files, checks=ids, observation=observed)
        if evidence:
            decision['evidence'] = evidence
            details = referenced_details(record, evidence)
        else:
            details = check_details(report, observed, ids, 'all', report.get('result'))
        if details:
            decision['details'] = details
        freeze_check_decision(root, record, rule, decision)
        record.setdefault('decisions', []).append(decision)
        feedback = desktop_feedback(record, ids)
        record['empty'] = feedback['no_gain_streak']
        record['last_files'] = files
        action = 'verify' if timed_out else feedback['action']
        focus = None
        if len(set(evidence.values())) == 1 and not record.get('trial_withdrawn'):
            source_id = next(iter(evidence.values()))
            source = next((row for row in reversed(record['decisions'][:-1]) if row['id'] == source_id), {})
            trial = source.get('diagnostic_trial') or {}
            if (trial.get('mode') == 'active' and source['files'] == files
                    and source['generation'] == attempt['generation'] and source['checks'] == ids):
                focus = source['focus']
                decision['baseline_action'] = action
                decision['advice_from'] = source_id
                feedback['action'] = action = trial['recommendation']
                if action == 'repair':
                    feedback.update(trend='advanced', regressed_checks=[])
        decision['trend'] = feedback['trend']
        decision['open_checks'] = feedback['open_checks']
        stop_result = dict(at=started, reply=reply, preflight=report, files=files, observation=observed,
                           decision=token)
        if evidence:
            stop_result['evidence'] = evidence
        detail = None
        review = None
        if action == 'review' and record.get('review_phrases') and (remaining is None or remaining > 0):
            review = original_review(root, remaining)
            stop_result['review'] = review
            decision['original_review'] = {key: review[key] for key in ('artifact', 'status', 'receipts') if key in review}
            if review['status'] == 'pending' and review['prepare_review']:
                action = 'request-review'
                stop_result['prepare_review'] = review['prepare_review']
                detail = ('Run this Bash command, then call the returned role as a foreground Agent '
                          'with its header as prompt:\n'+review['prepare_review'])
            elif review['status'] != 'passed':
                action = 'repair-review'
                detail = ('Repair the independent findings on '+review['artifact']+' before reporting. '+
                          json.dumps(review, ensure_ascii=False))
        gains = feedback['advances']
        advanced = gains > record.get('stop_advances', 0)
        record['stop_advances'] = max(gains, record.get('stop_advances', 0))
        if action == 'repair-review':
            defects = {row['requirement'] for row in review.get('observations', []) if row['verdict'] != 'PASS'}
            best = record.get('review_defects')
            if best is None or defects and defects < set(best):
                advanced = True
                record['review_defects'] = sorted(defects)
        waiting_again = previous.get('review', {}).get('status') == 'pending'
        idle = record.get('idle_rounds', 0) + int(action != 'request-review' or waiting_again)
        record['idle_rounds'] = 0 if advanced else idle
        repeated_review = review and previous.get('review') == review
        repeated_evidence = evidence and previous.get('evidence') == evidence and not review
        can_continue = ((record['deadline'] is None or record['deadline']-time.time() > 3)
                        and record['idle_rounds'] <= context.feedback.STALL_LIMIT and not repeated_evidence and not repeated_review)
        if action in ('verify', 'repair', 'change-approach', 'diagnose', 'request-review', 'repair-review') and can_continue:
            if action == 'verify':
                detail = ('Run the registered checks in the current turn with this Bash command:\n'
                          +shlex.join(observe_argv(root))+'\nUse its result to repair any confirmed failures before reporting.')
                stop_result['verification_requested'] = True
            elif detail is None:
                detail = repair_guidance(feedback, details, focus)
            reason = MARKER+token+'\n'+detail
            next_action(record, dict(generation=attempt['generation'], at=started, kind='stop', decision=token,
                                     route='continue'), decision)
            decision.update(action=action, route='continue')
            record.update(state='continuing', stop=dict(stop_result, reason=reason),
                          continue_token=token, rounds=record['rounds']+1)
            host.save(root/RECEIPT, record)
            return dict(decision='block', reason=reason)
        next_action(record, dict(generation=attempt['generation'], at=started, kind='stop', decision=token,
                                 route='settle'), decision)
        decision.update(action=action, route='settle')
        record.update(state='awaiting-terminal', stop=stop_result, continue_token=None)
        host.save(root/RECEIPT, record)
        launch(root, record['run'])
    return {}


def update(root, before, **changes):
    with host.locked(root):
        if current(root) != before:
            return None
        record = dict(before, **changes)
        receipt = record.get('native')
        stop = record.get('stop') or {}
        if receipt and stop.get('decision') and record['state'] in ('completed', 'blocked', 'needs-resume', 'expired'):
            decision = next((d for d in record.get('decisions', ()) if d['id'] == stop['decision']), None)
            if decision is not None and receipt['at'] >= record['entered']:
                outcome = dict(id=receipt['result'], at=receipt['at'], state=record['state'],
                               action='submit' if record['state'] == 'completed' else 'handoff')
                record['decisions'] = [dict(d, terminal=outcome) if d is decision else d for d in record['decisions']]
                if record['state'] in ('completed', 'expired') and any(d.get('local_trial') for d in record['decisions']):
                    context.improvement_module().close_trial(record['decisions'], decision, outcome)
        host.save(root/RECEIPT, record)
        return record


def dashboard(root, record, head, expired):
    state = record['state']
    view = dict(state=state, run=record['run'], objective=record['objective'], deadline_epoch=record['deadline'],
                native=record.get('native'), automatic_rounds=record['rounds'], empty_rounds=record['empty'],
                artifact=record.get('artifact'), completion_verified=False, next=RESUME)
    if 'diagnostic_mode' in record:
        view['diagnostic_mode'] = 'withdrawn' if record.get('trial_withdrawn') else record['diagnostic_mode']
    if any(d.get('local_trial') for d in record.get('decisions', [])):
        improve = context.improvement_module()
        status = improve.local_status(root, record['decisions'])
        if expired or state not in ('active', 'continuing') or (host.goal_control(root) or {}).get('mode') == 'paused':
            status['next'] = None
        elif status['next'] and (origin := improve.pending_trial(record['decisions'])):
            if (origin['generation'] != record['turn']['generation']
                    or origin['files'] != host.crew.scope_digest(root, origin['files'])):
                status['next'] = None
        view['local_trial'] = status
    review = record.get('review') or (record.get('stop') or {}).get('review')
    if review:
        view['original_review'] = {key: value for key, value in review.items() if key != 'prepare_review'}
    if record.get('contract') and record['contract'] == file_hash(root/'.goal/goal.md'):
        ids = context.feedback.exit_checks((root/'.goal/goal.md').read_text())
        if ids:
            view['loop_feedback'] = desktop_feedback(record, ids)
    attempt = record['turn']
    session = attempt['session']
    with suppress(*ERRORS):
        member = native_member(Path(attempt['transcript']), session)
        if member and member['state'] in ('running', 'blocked'):
            view['worker'] = dict(backend='claude', session=session, state=member['state'],
                                  wake='original desktop turn completes or approval is resolved')
    if state == 'completed':
        try:
            approved(root, record['objective'], record['authorization'])
            current_digest = gate(root, '--digest', 3)
            valid = (record['gate']['head'] == head and current_digest['result'] == 0
                     and current_digest['stdout'].strip() == record['artifact'])
        except ERRORS:
            valid = False
        view.update(state='completed' if valid else 'stale', completion_verified=valid,
                    next='/goal-loop-host:goal-loop check')
    elif expired:
        view.update(state='expired', next='/goal-loop-host:goal-loop status')
    elif state in ('awaiting-terminal', 'closing', 'preparing'):
        view['next'] = '/goal-loop-host:goal-loop recover'
    elif state == 'review-required':
        view['unresolved'] = [record['amendment']]
    elif state == 'blocked':
        if review and review['status'] != 'passed':
            view['reason'] = 'original request review: '+review['status']
        else:
            view['reason'] = 'automatic repairs exhausted without verified acceptance progress' if record['empty'] >= context.feedback.STALL_LIMIT else 'registered checks remain open'
    if record.get('last_error'):
        view['reason'] = record['last_error']
    return view


def cancel_native(root, record, *, except_session=None):
    """A paused fence is already durable. Confirm native interruption independently."""
    attempt = record['turn']
    session, transcript = attempt['session'], Path(attempt['transcript'])
    if session == except_session or record['state'] in ('completed', 'expired', 'blocked', 'needs-resume'):
        return []
    member = native_member(transcript, session)
    if member and member['state'] in ('stopped', 'completed', 'failed'):
        return []
    pending = dict(backend='claude', session=session, phase='cancellation-pending', cancellation='unconfirmed')
    try:
        require(member is not None and ID.fullmatch(session), 'missing persistent native session')
        config = transcript.parents[2]
        status = json.loads(host.safe(config/'desktop-server-state.json').read_bytes())
        port = status['lastPort']
        require(type(port) is int and 0 < port < 65536, 'invalid desktop server port')
        connection = HTTPConnection('127.0.0.1', port, timeout=.5)
        try:
            base = '/api/sessions/'+session
            connection.request('GET', base+'/summary')
            response = connection.getresponse()
            summary = json.loads(response.read(64*1024))
            require(response.status == 200 and summary['id'] == session and Path(summary['workDir']).resolve() == root,
                    'native session does not match the bound project')
            connection.request('POST', base+'/chat/stop')
            response = connection.getresponse()
            result = json.loads(response.read(64*1024))
            require(response.status == 200 and result['ok'] is True, 'desktop did not acknowledge stop')
        finally:
            connection.close()
        pending['cancellation'] = 'requested'
        until = time.monotonic()+.45
        while time.monotonic() < until:
            actual = native_member(transcript, session)
            if actual and actual['state'] in ('stopped', 'completed', 'failed'):
                return []
            time.sleep(.05)
    except (*ERRORS, HTTPException) as exc:
        pending['reason'] = str(exc)
    return [pending]


def close_args(root, run, rule):
    return ['close-iteration', '--project', str(root), '--operation-id', 'desktop-close-'+run,
            '--task', 'T1', '--files', ','.join(rule['files']), '--checks-from-verify', '--receipt',
            '--progress', 'yes', '--exit-signal', 'yes', '--adversarial', 'clear',
            '--adversarial-note', 'Independent registered checker passed on the saved artifact before the Gate.']


def commit(root, run):
    with context.access(root, write=True) as (_, state, fd):
        record = current(root)
        require(record['run'] == run and record['state'] == 'closing', 'delivery close lost ownership')
        control = host.goal_control(root)
        require(not control or control['mode'] == 'active', 'delivery close paused')
        rule = approved(root, record['objective'], record['authorization'])
        require(terminal(root, record) == record['native'], 'native result changed before close')
        require(file_hash(state/'goal.md') == record['contract'] and report_pass(record['verified']) and
                host.crew.scope_digest(root, rule['files']) == record['verified_files'], 'delivery evidence changed before close')
        argv = close_args(root, run, rule)
        operation, intent = store._close_request(argv)
        prior = store._close_committed(state, operation, intent)
        cap, expired = budget.gate_limit(state, settlement=False)
        require(prior is not None or not expired, 'registered goal deadline passed before close')
        original = plan(rule)
        ticked = original.replace(b'- [ ]', b'- [x]', 1)
        require((state/'work-plan.md').read_bytes() in (original, ticked), 'registered work plan changed')
        if prior is None:
            store._atomic(state/'work-plan.md', ticked)
        os.set_inheritable(fd, True)
        env = dict(os.environ, GOAL_ACCESS_FD=str(fd), GOAL_ACCESS_OWNER_PID=str(os.getpid()),
                   GOAL_ACCESS_EXEC_PID=str(os.getpid()), GOAL_ACCESS_MODE='write')
        if not expired and cap is not None:
            env['GOAL_RUNNER_MONOTONIC_END'] = str(cap)
        command = ['bash', str(HERE/'goal_ctl.sh'), *argv]
        os.execvpe(command[0], command, env)


def settle(root, run):
    _, host_dir = host.folder(root)
    lock = os.open(host_dir/'delivery-settle.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            store.fcntl.flock(lock, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
        except BlockingIOError:
            return
        settle_owned(root, run)
    finally:
        os.close(lock)


def settle_owned(root, run):
    record = current(root)
    if not record or record['run'] != run or record['state'] not in ('awaiting-terminal', 'closing'):
        return
    try:
        control = host.goal_control(root)
        if control and control['mode'] == 'paused':
            return
        rule = approved(root, record['objective'], record['authorization'])
        if record['state'] == 'awaiting-terminal':
            native = None
            until = time.time()+12
            if record['deadline'] is not None:
                until = min(until, record['deadline']+2)
            while time.time() < until and current(root) == record:
                with suppress(FileNotFoundError):
                    native = terminal(root, record)
                if native:
                    break
                time.sleep(.1)
            else:
                return  # Keep the original handle reconcilable after observer or desktop restart.
            if file_hash(root/'.goal/goal.md') != record['contract']:
                raise ValueError('registered acceptance contract changed')
            before = host.crew.scope_digest(root, rule['files'])
            require(all(before.values()) and before == record['stop'].get('files', record['last_files']),
                    'the saved artifact is missing or differs from the native Stop observation')
            remaining = None if record['deadline'] is None else record['deadline']-time.time()
            if remaining is not None and remaining <= 0:
                update(root, record, state='expired', native=native)
                return
            verified = gate(root, '--verify', remaining)
            require(before == host.crew.scope_digest(root, rule['files']), 'artifact changed during independent check')
            ids = check_ids(rule)
            observed = check_observation(ids, verified)
            if context.feedback.passed_checks(observed) != ids:
                # Only the same confirmed gap can exhaust the automatic repair budget.
                stop_result = record['stop']
                prior = stop_result.get('observation', check_observation(ids, stop_result.get('preflight', {})))
                exhausted = (record['decisions'][-1].get('action') == 'report-gap' if record.get('decisions')
                             else record['empty'] >= context.feedback.STALL_LIMIT)
                exhausted = exhausted and observed is not None and observed == prior
                mode = 'blocked' if exhausted else 'needs-resume'
                update(root, record, state=mode, native=native, verified=verified)
                return
            if record.get('review_phrases'):
                review = original_review(root, remaining)
                if review['status'] != 'passed':
                    update(root, record, state='blocked', native=native, verified=verified, review=review)
                    return
            record = update(root, record, state='closing', native=native, verified=verified, verified_files=before)
            if record is None:
                return
        remaining = None if record['deadline'] is None else record['deadline']-time.time()
        if remaining is not None and remaining <= 0 and not (root/'.goal/store/pending').exists():
            # An original close may already have committed and only its acknowledgement was lost.
            op, intent = store._close_request(close_args(root, run, rule))
            if store._close_committed(root/'.goal', op, intent) is None:
                update(root, record, state='expired')
                return
        child = subprocess.run([sys.executable, '-I', str(HERE/'goal_delivery.py'), 'commit', str(root), run],
                               cwd=root, capture_output=True, text=True, timeout=None if remaining is None else max(1, remaining)+4)
        receipt = json.loads(child.stdout.splitlines()[-1]) if child.stdout.strip() else None
        if child.returncode != 0 or not receipt or receipt.get('completion_verified') is not True:
            update(root, record, last_error=child.stderr.strip()[-700:] or 'original Gate has not verified completion')
            return
        require(host.crew.scope_digest(root, rule['files']) == record['verified_files'], 'artifact changed after the Gate')
        digest = gate(root, '--digest', 3)
        artifact = digest['stdout'].strip()
        require(digest['result'] == 0 and re.fullmatch(r'v2-[0-9a-f]{64}', artifact), 'no current artifact digest')
        require(re.search(r'^digest='+re.escape(artifact)+r'$', (root/'.goal/loop-log.md').read_text(), re.M),
                'the saved artifact changed after close')
        observed_at = time.time()
        update(root, record, state='completed' if record['deadline'] is None or observed_at <= record['deadline'] else 'expired',
               gate=receipt, artifact=artifact, completed_at=observed_at)
    except ERRORS as exc:
        update(root, record, last_error=str(exc)[-700:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('authorize', 'settle', 'commit', 'check', 'observe', 'withdraw-trial'))
    parser.add_argument('project', type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument('input')
    parser.add_argument('--tool', nargs=2, metavar=('GENERATION', 'CALL'))
    args = parser.parse_args()
    if args.action == 'authorize':
        print(json.dumps(authorize(args.project, json.loads(Path(args.input).read_bytes())), ensure_ascii=False))
    elif args.action == 'check':
        check(args.project, int(args.input))
    elif args.action == 'observe':
        require(args.tool, 'run this check through the registered desktop Bash tool')
        sys.exit(observe(args.project, args.input, *args.tool))
    elif args.action == 'withdraw-trial':
        print(json.dumps(withdraw_trial(args.project, args.input)))
    else:
        require(re.fullmatch(r'[0-9a-f]{32}', args.input), 'invalid run identity')
        globals()[args.action](args.project, args.input)


if __name__ == '__main__':
    try:
        main()
    except ERRORS as exc:
        print('GOAL_DELIVERY: '+str(exc), file=sys.stderr)
        sys.exit(4)
