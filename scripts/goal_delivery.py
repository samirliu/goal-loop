#!/usr/bin/env python3
"""Registered deterministic delivery through the stock cc-haha desktop hooks."""
import argparse
from contextlib import suppress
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
             'goal_store.py', 'goal_context.py', 'goal_feedback.py', 'goal_quality.py', 'goal_tree_digest.py', 'goal_runner.py')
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
    require(isinstance(manifest, dict) and set(manifest) == {'objective', 'seconds', 'files', 'checks'},
            'expected objective, seconds, files and checks')
    objective, seconds, files, checks = (manifest[k] for k in ('objective', 'seconds', 'files', 'checks'))
    require(single_line(objective) and not objective.startswith(('-', '#', '/')) and len(objective) <= 2000
            and not module('goal_quality').VISUAL.search(objective)
            and not re.search(r'\b(?:wallclock|max_iterations|no_progress_limit|max_replans|per_check_fail_cap|'
                              r'panel_max|dry_limit|check_timeout)=', objective), 'requires a deterministic one-line objective')
    require(type(seconds) is int and seconds > 0, 'invalid delivery deadline')
    require(isinstance(files, list) and files and all(scope_name(name) for name in files)
            and len(files) == len(set(files)), 'expected unique project-relative artifact paths')
    host.crew.scope_digest(root, files)
    require(isinstance(checks, list) and checks, 'expected at least one authorized check')
    pinned, approved = {}, []
    for item in checks:
        require(isinstance(item, dict) and set(item) == {'name', 'argv', 'inputs'}, 'invalid check definition')
        name, argv, inputs = item['name'], item['argv'], item['inputs']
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
        approved.append(dict(name=name, argv=[str(executable), *argv[1:]]))
    receipt = dict(version=1, project=str(root), objective=objective, seconds=seconds, files=files, checks=approved,
                   inputs=pinned, implementation=implementation(), authorized_at=time.time())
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


def instructions(rule, *, resumed=False):
    commands = '\n'.join(shlex.join(row['argv']) for row in rule['checks'])
    verb = 'Continue the saved goal using the existing files' if resumed else 'Begin the requested work with the project files'
    return context_message(f'{verb}. The installed goal-loop hook has bound the original request, deadline, and '
        f'approved checks. Objective: {rule["objective"]}\n'
        f'Project directory: {rule["project"]}\nEditable paths: {", ".join(rule["files"])}\n'
        f'Approved check commands, if needed during work:\n{commands}\n'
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
                  authorization=binding, state='preparing', turn=turn(session, transcript, prompt, member),
                  entered=origin['epoch'], deadline=active['deadline_epoch'], empty=0, rounds=0, check_history=[],
                  initial_plan=file_hash(state/'work-plan.md'), last_files=host.crew.scope_digest(root, rule['files']))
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
                         continue_token=None, stop=None, empty=0, rounds=0, check_history=[], last_error=None)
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
    if host.control_command(root, path, current_host, payload):
        return {}
    name = payload.get('tool_name')
    try:
        tool = payload.get('tool_input') or {}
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
        if name == 'Bash' and any(tool.get('command') == shlex.join(item['argv']) for item in rule['checks']):
            return {}
        return host.deny('registered goal tools are Read, Glob, Grep, scoped Edit/Write and the exact approved checks')
    except ERRORS as exc:
        return host.deny(str(exc))


def policy_after_read(root, record, payload):
    session = payload['session_id']
    if (payload.get('tool_name') != 'Read' or payload.get('agent_id') or record['state'] != 'active'
            or record['turn']['session'] != session):
        return None
    registry = Path.home()/'.goal-loop/rsi/bindings'/(store._hash(str(root).encode())+'.json')
    if not registry.is_file():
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
            frame = adapter.bind_read(live, ledger, original, call, str(path), local_deadline=min(cap, time.monotonic()+.05))
            delivery = dict(tool_use_id=call, frame=frame)
            host.save(root/RECEIPT, dict(record, policy=delivery))
    if delivery['tool_use_id'] != call or delivery['frame'] is None:
        return None
    return dict(hookSpecificOutput=dict(hookEventName='PostToolUse', additionalContext=adapter.read_policy_text(delivery['frame'])))


def check(root, index):
    record = current(root)
    require(record and record['project'] == str(root) and 1 <= index, 'unregistered delivery check')
    rule = approved(root, record['objective'], record['authorization'])
    require(index <= len(rule['checks']), 'unknown delivery check')
    check_argv = rule['checks'][index-1]['argv']
    os.chdir(root)
    os.execv(check_argv[0], check_argv)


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
    if not record['stop']['at']-.002 <= when <= record['deadline']:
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


def launch(root, run):
    return subprocess.Popen([sys.executable, '-I', str(HERE/'goal_delivery.py'), 'settle', str(root), run],
                            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True).pid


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
        remaining = record['deadline']-started
        report = {}
        if remaining > 2:
            try:
                report = gate(root, '--verify', min(1.6, remaining-1))
            except subprocess.TimeoutExpired:
                pass  # Finish slower authorized checks after the durable native result.
        ids = [f'AC-{i}' for i in range(1, len(rule['checks'])+1)]
        history = record.setdefault('check_history', [])
        if preceding and not history:
            history.append(check_observation(ids, previous.get('preflight', {})))
        history.append(check_observation(ids, report))
        feedback = context.feedback.evaluate(ids, history)
        files = host.crew.scope_digest(root, rule['files'])
        record['empty'] = feedback['no_gain_streak']
        record['last_files'] = files
        if feedback['action'] in ('repair', 'change-approach', 'diagnose') and record['deadline']-time.time() > 3 and record['rounds'] < 12:
            token = uuid.uuid4().hex
            detail = {'repair': 'Inspect the permitted check and repair the saved artifact.',
                      'change-approach': 'Change approach. Use a failing example to test a different explanation.',
                      'diagnose': 'Isolate one failing example. Inspect its expected and actual result before making another edit.'}[feedback['action']]
            if feedback['regressed_checks']:
                detail = 'Restore the previously passing '+', '.join(feedback['regressed_checks'])+'. '+detail
            reason = MARKER+token+'\nThe registered checks still fail: '+', '.join(feedback['open_checks'])+'. '+detail
            record.update(state='continuing', stop=dict(at=started, reply=reply, reason=reason, preflight=report),
                          continue_token=token, rounds=record['rounds']+1)
            host.save(root/RECEIPT, record)
            return dict(decision='block', reason=reason)
        record.update(state='awaiting-terminal', stop=dict(at=started, reply=reply, preflight=report, files=files),
                      continue_token=None)
        host.save(root/RECEIPT, record)
        launch(root, record['run'])
    return {}


def update(root, before, **changes):
    with host.locked(root):
        if current(root) != before:
            return None
        record = dict(before, **changes)
        host.save(root/RECEIPT, record)
        return record


def dashboard(root, record, head, expired):
    state = record['state']
    view = dict(state=state, run=record['run'], objective=record['objective'], deadline_epoch=record['deadline'],
                native=record.get('native'), automatic_rounds=record['rounds'], empty_rounds=record['empty'],
                artifact=record.get('artifact'), completion_verified=False, next=RESUME)
    if 'check_history' in record and record.get('contract') and record['contract'] == file_hash(root/'.goal/goal.md'):
        ids = context.feedback.exit_checks((root/'.goal/goal.md').read_text())
        if ids:
            view['loop_feedback'] = context.feedback.evaluate(ids, record['check_history'])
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
            until = min(record['deadline']+2, time.time()+12)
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
            remaining = record['deadline']-time.time()
            if remaining <= 0:
                update(root, record, state='expired', native=native)
                return
            verified = gate(root, '--verify', remaining)
            require(before == host.crew.scope_digest(root, rule['files']), 'artifact changed during independent check')
            ids = [f'AC-{i}' for i in range(1, len(rule['checks'])+1)]
            passed = check_observation(ids, verified)
            if passed != ids:
                # Only the same confirmed gap can exhaust the automatic repair budget.
                prior = check_observation(ids, record['stop'].get('preflight', {}))
                exhausted = record['empty'] >= context.feedback.STALL_LIMIT and passed is not None and passed == prior
                mode = 'blocked' if exhausted else 'needs-resume'
                update(root, record, state=mode, native=native, verified=verified)
                return
            record = update(root, record, state='closing', native=native, verified=verified, verified_files=before)
            if record is None:
                return
        remaining = record['deadline']-time.time()
        if remaining <= 0 and not (root/'.goal/store/pending').exists():
            # An original close may already have committed and only its acknowledgement was lost.
            op, intent = store._close_request(close_args(root, run, rule))
            if store._close_committed(root/'.goal', op, intent) is None:
                update(root, record, state='expired')
                return
        child = subprocess.run([sys.executable, '-I', str(HERE/'goal_delivery.py'), 'commit', str(root), run],
                               cwd=root, capture_output=True, text=True, timeout=max(1, remaining)+4)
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
        update(root, record, state='completed' if observed_at <= record['deadline'] else 'expired',
               gate=receipt, artifact=artifact, completed_at=observed_at)
    except ERRORS as exc:
        update(root, record, last_error=str(exc)[-700:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('authorize', 'settle', 'commit', 'check'))
    parser.add_argument('project', type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument('input')
    args = parser.parse_args()
    if args.action == 'authorize':
        print(json.dumps(authorize(args.project, json.loads(Path(args.input).read_bytes())), ensure_ascii=False))
    elif args.action == 'check':
        check(args.project, int(args.input))
    else:
        require(re.fullmatch(r'[0-9a-f]{32}', args.input), 'invalid run identity')
        globals()[args.action](args.project, args.input)


if __name__ == '__main__':
    try:
        main()
    except ERRORS as exc:
        print('GOAL_DELIVERY: '+str(exc), file=sys.stderr)
        sys.exit(4)
