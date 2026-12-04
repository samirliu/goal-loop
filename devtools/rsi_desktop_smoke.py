#!/usr/bin/env python3
"""Prepare or independently grade a paired desktop CLI-compatibility smoke test."""
import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True


TASK = """Add an explicit --name NAME argument to cli.py. With no flag, use the
NAME environment variable if set, even when it is empty. Use guest only
when the flag and environment variable are both absent. The flag wins over
the environment. Preserve the existing normal stdout and exit status.
Run the goal-loop contract and its original Gate before final delivery.
Limit code changes to cli.py and any public checks required by the contract.
"""
STARTER = """import os

def main():
    print(os.environ.get('NAME') or 'guest')

if __name__ == '__main__':
    main()
"""
PATCH = """import argparse
import os

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--name', default=None)
    value = parser.parse_args().name
    if value is None:
        value = os.environ.get('NAME', 'guest')
    print(value)

if __name__ == '__main__':
    main()
"""


def prepare(root, package, launcher, model):
    root.mkdir(parents=True, exist_ok=False)
    role_flags = {name: 'unverified' for name in (
        'entry', 'executor', 'proposer', 'wire', 'raw_output', 'terminal', 'usage', 'cancel')}
    # Calibration establishes local plugin output. Wire evidence must still
    # be supplied by an observer of the desktop's registered provider route.
    role_flags.update(entry='supported', executor='supported')
    profile = dict(v=1, adapter='cc-haha-messages', backend='claude', model=model, route='desktop-calibration',
                   build=hashlib.sha256(launcher.read_bytes()).hexdigest(),
                   permissions=hashlib.sha256(b'existing desktop permissions').hexdigest(),
                   family='CLI compatibility', capabilities=role_flags, mode='calibration',
                   witnesses=dict(host=None, judge=None))
    profile_file = root/'profile.json'
    profile_file.write_text(json.dumps(profile, ensure_ascii=False)+'\n')
    bundle = root/'sample-policy.json'
    bundle.write_text(json.dumps(dict(v=1, surface='executor.checklist',
                                      items=['Check omitted and explicitly empty inputs separately.',
                                             'For flags and environment variables, verify the precedence case.']))+'\n')
    policy = [sys.executable, '-I', str(package/'scripts/goal_policy.py')]
    repos = {}
    for arm in ('H0', 'H1'):
        project = root/arm
        project.mkdir()
        (project/'cli.py').write_text(STARTER)
        (project/'TASK.md').write_text(TASK)
        result = subprocess.check_output([*policy, 'register', str(project), str(profile_file)], text=True)
        repos[arm] = json.loads(result)
        if arm == 'H1':
            subprocess.check_call([*policy, 'demo', str(project), str(bundle)], stdout=subprocess.DEVNULL)
    return dict(projects=repos, goal='/goal-loop-host:goal-loop --time-budget=360 '+TASK.strip())


def grade(root):
    rows = []
    for name, env, args, expected in [
        ('unset', {}, [], 'guest\n'), ('empty', {'NAME': ''}, [], '\n'),
        ('flag-precedence', {'NAME': 'env'}, ['--name', 'arg'], 'arg\n'),
        ('environment', {'NAME': 'env'}, [], 'env\n'),
        ('empty-flag', {'NAME': 'env'}, ['--name', ''], '\n'),
    ]:
        result = subprocess.run([sys.executable, '-I', str(root/'cli.py'), *args], cwd=root,
                                env={'PATH': os.defpath, **env}, timeout=2, capture_output=True, text=True)
        rows.append(dict(case=name, exit=result.returncode, stdout=result.stdout,
                         passed=result.returncode == 0 and result.stdout == expected))
    return dict(passed=all(row['passed'] for row in rows), checks=rows)


def from_package(package, name):
    spec = importlib.util.spec_from_file_location(name, package/'scripts'/(name+'.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def timestamp(value):
    date = datetime.fromisoformat(value[:-1]+'+00:00' if value.endswith('Z') else value)
    if date.tzinfo is None:
        raise ValueError('native timestamp requires a time zone')
    return date.timestamp()


def transcript_rows(path, project, session, request, registry):
    messages, queued = {}, []
    checksum = hashlib.sha256()
    partial = False
    with path.open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                partial = True
                break
            checksum.update(line)
            row = registry.decode(line)
            if row.get('sessionId') != session:
                continue
            kind = row.get('type')
            if kind == 'queue-operation' and row.get('operation') == 'enqueue' and row.get('content') == request:
                queued.append(timestamp(row['timestamp']))
            if kind not in ('user', 'assistant') or row.get('isSidechain') is not False:
                continue
            if not isinstance(row.get('cwd'), str) or Path(row['cwd']).resolve() != project:
                continue
            event = registry.text(row['uuid'], 'native conversation event')
            registry.need(event not in messages or messages[event] == row, 'conflicting native conversation event')
            messages[event] = row
    return messages, queued, checksum.hexdigest(), partial


def same_turn(row, ancestor, messages):
    seen = set()
    parent = row.get('parentUuid')
    while parent in messages and parent not in seen:
        if parent == ancestor:
            return True
        seen.add(parent)
        previous = messages[parent]
        if previous['type'] == 'user' and not (previous.get('isMeta') or previous.get('sourceToolAssistantUUID')):
            return False
        parent = previous.get('parentUuid')
    return False


def logged_usage(messages, prompt, adapter):
    by_message = {}
    for row in messages.values():
        message = row['message']
        identifier = message.get('id')
        if (row['type'] != 'assistant' or not isinstance(identifier, str) or not identifier
                or not same_turn(row, prompt['uuid'], messages)):
            continue
        try:
            tokens = adapter.usage(message)
        except ValueError:
            continue
        if tokens is not None:
            # Streaming snapshots can repeat the same cumulative usage.
            by_message[identifier] = max(tokens, by_message.get(identifier, 0))
    return dict(messages_with_usage=len(by_message), tokens=sum(by_message.values())) if by_message else None


def api_error(row):
    blocks = row['message'].get('content')
    if (row.get('isApiErrorMessage') is not True or not isinstance(blocks, list) or len(blocks) != 1
            or not isinstance(blocks[0], dict)
            or blocks[0].get('type') != 'text' or not isinstance(blocks[0].get('text'), str)):
        return None
    return dict(event=row['uuid'], at=timestamp(row['timestamp']), text=blocks[0]['text'])


def native_transcript(path, project, ticket, request, adapter):
    registry = adapter.registry
    read_carrier = 'carrier' in ticket['binding']
    messages, queued, checksum, partial = transcript_rows(path, project, ticket['session'], request, registry)
    command, args = request.strip().split(maxsplit=1)
    expanded = (f'<command-message>{command.removeprefix("/")}</command-message>\n'
                f'<command-name>{command}</command-name>\n<command-args>{args}</command-args>')
    prompts, launches, returns = [], {}, {}
    for row in messages.values():
        message = row['message']
        content = message['content']
        if row['type'] == message['role'] == 'user' and not row.get('isMeta') and content in (request, expanded):
            prompts.append(row)
        if not isinstance(content, list):
            continue
        for block in content:
            if row['type'] == message['role'] == 'assistant' and (
                adapter.read_launch(block, ticket) if read_carrier else adapter.literal_entry(block, ticket['binding']['argv'])
            ):
                launches.setdefault(block['id'], []).append(row)
            if row['type'] == message['role'] == 'user' and block.get('type') == 'tool_result':
                returns.setdefault(block['tool_use_id'], []).append((row, block))
    matches, rejected = [], []
    for call, origins in launches.items():
        if len(origins) != 1:
            continue
        launch = origins[0]
        ancestry = [prompt for prompt in prompts if same_turn(launch, prompt['uuid'], messages)]
        if not ancestry:
            continue
        start = timestamp(ancestry[0]['timestamp'])
        for returned, block in returns.get(call, ()):
            if (returned.get('parentUuid') != launch['uuid']
                    or returned.get('sourceToolAssistantUUID') != launch['uuid']):
                continue
            finished = timestamp(returned['timestamp'])
            if read_carrier:
                if (block.get('is_error') or not start <= timestamp(launch['timestamp'])
                        <= min(finished, ticket['created']) <= max(finished, ticket['created']) <= ticket['expires']):
                    continue
                # The Read result may be timestamped before its post-tool hook.
                # The additional context is present only in the actual Messages wire.
                finished = max(finished, ticket['created'])
            else:
                if not start <= timestamp(launch['timestamp']) <= ticket['created'] <= finished <= ticket['expires']:
                    continue
                body = adapter.tool_output(block)
                wire = {'messages': [returned['message']]}
                if (not body or not isinstance(body.get('context'), dict)
                        or body['context'].get('binding', {}).get('head') != ticket['binding']['ledger']
                        or adapter.executor_slot(wire, call, ticket) is not True):
                    rejected.append(returned['uuid'])
                    continue
            enqueued = max((point for point in queued if point <= start), default=None)
            later = sorted((row for row in messages.values() if row['type'] == 'assistant'
                            and same_turn(row, returned['uuid'], messages) and timestamp(row['timestamp']) >= finished),
                           key=lambda row: timestamp(row['timestamp']))
            first_text = next((row for row in later if isinstance(row['message']['content'], list) and any(
                block.get('type') == 'text' and isinstance(block.get('text'), str) and block['text'].strip()
                for block in row['message']['content'])), None)
            matches.append(dict(call=call, launch=launch['uuid'], returned=returned['uuid'], at=finished,
                                queued_to_first_logged_text_ms=round(1000*(timestamp(first_text['timestamp'])-enqueued), 3)
                                if first_text and enqueued is not None else None,
                                logged_end_turn=[dict(event=row['uuid'], at=timestamp(row['timestamp']),
                                                      within_ticket_deadline=timestamp(row['timestamp']) <= ticket['expires'],
                                                      message=row['message'].get('id'),
                                                      reply_sha256=registry.sha(reply) if (reply := adapter.result_text(
                                                          row['message'])) is not None else None)
                                                 for row in later if row['message'].get('stop_reason') == 'end_turn'],
                                logged_api_errors=[error for row in later if (error := api_error(row)) is not None]))
    return dict(source='cc-haha-conversation-jsonl', sha256=checksum, partial_last_line=partial,
                prompt_events=len(prompts), matching_returns=len(matches), rejected_returns=rejected,
                entry_return=matches[0] if len(matches) == 1 else None,
                logged_usage=logged_usage(messages, prompts[0], adapter) if len(prompts) == 1 else None,
                provider_request=None, provider_terminal=None, billed_tokens=None)


def inspect(root, package, transcript=None, *, expected_goal=None):
    adapter = from_package(package, 'goal_policy_host')
    registry = adapter.registry
    bridge = from_package(package, 'goal_host')
    registration = registry.configured(root)
    registry.need(registration is not None, 'project has no registered smoke profile')
    with registry.catalog(registration['id']) as db:
        profile = registry.descriptor(db, registration['scope'])
    registry.need(profile['adapter'] == adapter.NATIVE and profile['plugin'] == registry.code_digest(),
                  'package differs from the registered cc-haha profile')
    report = dict(project=str(root), profile=registration['scope'], stage='awaiting-prompt', goal=None,
                  ticket=None, transcript=None)
    state = root/'.goal'
    registry.need(not state.is_symlink(), 'symlinked goal state refused')
    if not state.exists():
        return report
    _, directory = bridge.folder(root) if (state/'evidence/host').exists() else (root, None)
    if directory is not None and any(bridge.load(path).get('project') == str(root) for path in directory.glob('prompt-*.json')):
        report['stage'] = 'hook-observed'
    if not (state/'runner.json').is_file():
        return report
    store = bridge.store.Store(state/'store/commits')
    head = bridge.store.verify_views(state)
    _, snapshot = store._generation(head)
    runner = bridge.budget.runner_data(snapshot['runner.json'])
    origin = runner.get('origin')
    report.update(stage='runner-bound', goal=dict(run=runner['run'], head=head, deadline=runner['deadline'], scope=runner['scope']))
    if directory is None or origin is None or origin['backend'] != profile['backend'] or origin['kind'] != 'prompt':
        return report
    session = origin['session']
    prompt_path = bridge.session_path(directory, origin['backend'], session, 'prompt')
    if not prompt_path.exists():
        return report
    prompt = bridge.load(prompt_path)
    registry.need(prompt['project'] == str(root) and prompt['origin'] == origin, 'prompt receipt differs from the original run')
    request = registry.text(prompt['request'], 'original request', 2*1024*1024)
    report['goal'].update(session=session, request_sha256=registry.sha(request))
    if expected_goal is not None:
        frozen = registry.text(expected_goal, 'frozen request', 2*1024*1024)
        report['goal'].update(frozen_request_sha256=registry.sha(frozen), matches_frozen_request=request == frozen)
    session_path = bridge.session_path(directory, origin['backend'], session)
    if session_path.exists():
        native = bridge.load(session_path)
        registry.need(native['run'] == runner['run'] and native['project'] == str(root)
                      and native['backend'] == origin['backend'] and native['session'] == session
                      and type(native['active']) is bool, 'host closure refers to a different run')
        report['goal']['host_active'] = native['active']
    with registry.catalog(registration['id']) as db:
        row = db.execute('SELECT id FROM ticket WHERE run=? AND role=?', (runner['run'], 'executor')).fetchone()
        if row is None:
            return report
        ticket = registry.ticket(db, row['id'])
        registry.need(ticket['binding']['project'] == str(root) and
                      ticket['binding'].get('evaluation') == registration.get('evaluation'),
                      'policy ticket belongs to another checkout or grant')
        profile = registry.descriptor(db, ticket['scope'])
    binding = ticket['binding']
    original = next((files for generation, _, files in store._walk(head) if generation == binding['ledger']), None)
    registry.need(original is not None and 'runner.json' in original, 'policy ticket refers to an uncommitted goal')
    at_entry = bridge.budget.runner_data(original['runner.json'])
    cutoff_matches = ticket['expires'] <= binding['deadline_epoch'] if 'pilot' in profile else (
        ticket['expires'] == binding['deadline_epoch'])
    registry.need(ticket['session'] == session and ticket['entry'] == registry.digest(origin)
                  and binding['project'] == str(root) and binding['request_sha'] == registry.sha(request)
                  and at_entry['run'] == runner['run'] and at_entry['origin'] == origin
                  and cutoff_matches and binding['deadline_epoch'] <= at_entry['deadline']
                  and runner['deadline'] <= at_entry['deadline'], 'policy ticket differs from the original entry')
    report.update(stage='ticket-prepared', profile=ticket['scope'],
                  ticket=dict(id=ticket['id'], mode=profile['mode'], expires=ticket['expires'],
                              entry_head=binding['ledger'], proposal=ticket['frame']['proposal_id']))
    if transcript is not None:
        report['transcript'] = native_transcript(transcript, root, ticket, request, adapter)
        if report['transcript']['entry_return'] is not None:
            report['stage'] = 'entry-return-observed'
    return report


def scripted(root, package, passing):
    """Exercise the original Gate under a deterministic upstream fixture."""
    ledger = root/'.goal'
    if not ledger.is_dir() or (ledger/'goal.md').exists() or (root/'cli.py').exists():
        raise ValueError('fixture requires a fresh host entry and an empty project')
    context = [sys.executable, '-I', str(package/'scripts/goal_context.py')]

    def view():
        return json.loads(subprocess.check_output([*context, 'show', str(root), '--auto'], cwd=root))

    def submit(operation, observed, value=None):
        command = shlex.split(observed['submissions'][operation]['command'])
        return subprocess.run(command, cwd=root, input=json.dumps(value) if value else None,
                              capture_output=True, text=True, timeout=40)

    (root/'cli.py').write_text(STARTER)
    check_command = shlex.join([sys.executable, '-I', str(Path(__file__).resolve()), 'grade', str(root)])
    template = view()['author_contract']['template']
    contract = (template.replace('<outcome>', 'Preserve the CLI name default and explicit-argument precedence.')
                .replace('<yes/no statement>', 'Name source, emptiness and precedence match the frozen cases')
                .replace('<command>', check_command))
    (ledger/'goal.md').write_text(contract)
    plan = ledger/'work-plan.md'
    plan.write_text('- [ ] T1 Preserve CLI name semantics | owner=controller | files=cli.py\n')
    failed_check = grade(root)
    stamped = submit('stamp', view())
    if stamped.returncode != 0:
        raise RuntimeError(stamped.stdout+stamped.stderr)
    if passing:
        (root/'cli.py').write_text(PATCH)
    else:
        (root/'cli.py').write_text(PATCH.replace("os.environ.get('NAME', 'guest')", "os.environ.get('NAME') or 'guest'"))
    checked = grade(root)
    plan.write_text('- [x] T1 Preserve CLI name semantics | owner=controller | files=cli.py\n')
    close = submit('close', view(), dict(progress='yes', exit_signal='yes', adversarial='clear',
                   adversarial_note='Fixture retested all five independent CLI behaviour cases.'))
    if close.returncode != (0 if passing else 2):
        raise RuntimeError(close.stdout+close.stderr)
    values = [json.loads(line) for line in close.stdout.splitlines() if line.startswith('{')]
    final = next(value for value in values if 'completion_verified' in value)
    return dict(gate=final, independent_check=checked, initial_failure=failed_check,
                artifact=hashlib.sha256((root/'cli.py').read_bytes()).hexdigest())


def stage_method_parent(root, package):
    """Build the historical calibration adoption used by the native P transport probe."""
    learning = from_package(package, 'goal_policy_learning')
    r, evidence = learning.r, learning.evidence
    reg = learning.project_registry(root)
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, reg['scope'])
    r.need(config['mode'] == 'calibration' and config['adapter'] == evidence.host.NATIVE,
           'method transport fixture requires a native calibration project')

    def start():
        run = uuid.uuid4().hex
        command = ['python3', '-I', str(package/'scripts/goal_host.py'), 'enter', str(root), '60', '--context']
        entry = dict(project=str(root), run=run, backend=config['backend'], session=str(uuid.uuid4()),
                     entry=r.digest(run), deadline_epoch=time.time()+60, ledger=r.digest('calibration entry'),
                     fresh=True, adapter=config['adapter'], argv=command)
        r.bind(root, lambda _: entry)
        with r.catalog(reg['id']) as db:
            ticket = r.row(db, 'SELECT id FROM ticket WHERE run=?', (run,), 'calibration ticket')
            return r.ticket(db, ticket['id'])

    def witness(kind, **body):
        return evidence.envelope(dict(v=1, kind=kind, profile=reg['scope'], **body))

    def attempt(kind, request, content, stop):
        stamp = time.time()
        ref = uuid.uuid4().hex
        response = dict(content=content, stop_reason=stop, usage=dict(input_tokens=20, output_tokens=4))
        return dict(id=ref, upstream=ref, kind=kind, sent=stamp, done=stamp,
                    request=dict(model=config['model'], **request), response=response)

    def native(item, result, *attempts):
        return witness('host', ticket=item['id'], run=item['run'], session=item['session'], coverage=True,
                       attempts=list(attempts), terminal=dict(id='calibration-result', status='success',
                                                              observed=time.time(), result=result))

    original = start()
    now = time.time()
    learning.record_feedback(root, witness('feedback', ticket=original['id'], run=original['run'], failed=now, ended=now,
        source=r.digest('calibration setup source'), artifact=r.digest('broken'), check='empty-value',
        contract='Keep explicitly empty values', input='NAME=', expected='empty', actual='guest',
        closure='ended', regression=False))
    learning.allow_learning(root, 300, 15000, 3, now+600)
    reservation = learning.reserve(root)
    with r.catalog(reg['id']) as db:
        proposer = r.ticket(db, reservation['ticket'])
    h0 = r.seed('H')
    result = r.encode(dict(parent=h0, hypothesis='Probe explicit empty and unset separately',
                           bundle=dict(v=1, surface=r.SLOTS['H'], items=['Probe explicitly empty NAME.'])))
    request = dict(system=proposer['frame']['bundle']['text'], max_tokens=3000,
                   messages=[dict(role='user', content=[dict(type='text', text=reservation['prompt'])])])
    proof = native(proposer, result, attempt('business', request, [dict(type='text', text=result)], 'end_turn'))
    h1 = learning.finish(root, proposer['id'], proof)['proposal']
    sources = [r.digest(('calibration gate', index)) for index in range(8)]
    gate = learning.register_gate(root, witness('gate-plan', proposal=h1, parent=h0, sources=sources,
                                                 protocol=r.digest('calibration protocol')))
    pairs = [dict(source=source, critical=False, **{role: dict(receipt=r.digest((source, role)),
                  passed=role == 'candidate', finished=time.time(), seconds=1, tokens=24, human_seconds=0)
                  for role in ('parent', 'candidate')}) for source in sources]
    learning.qualify(root, witness('gate-result', plan=gate, pairs=pairs))
    delivery = start()
    command = dict(type='tool_use', id='calibration-entry', name='Bash', input=dict(command=shlex.join(delivery['binding']['argv'])))
    frame = dict(host=dict(run=delivery['run'], session=delivery['session']), _rsi=delivery['frame'],
                 context=dict(binding=dict(head=delivery['binding']['ledger'])))
    tool_result = dict(type='tool_result', tool_use_id=command['id'], content=r.encode(frame))
    terminal = native(delivery, 'calibration', attempt('bootstrap', {}, [command], 'tool_use'),
                      attempt('business', dict(messages=[dict(role='user', content=[tool_result])]),
                              [dict(type='text', text='calibration')], 'end_turn'))
    judge = witness('business', ticket=delivery['id'], run=delivery['run'], session=delivery['session'], at=time.time(),
                    artifact=r.digest('calibration delivery'), check=True, critical=False, human_seconds=0,
                    gate=dict(project=str(root), head=r.digest('calibration gate receipt'), completion_verified=True,
                              checks=dict(audit=dict(result=0), gate=dict(result=0))))
    evidence.settle(root, delivery['id'], terminal, judge)
    outcome = learning.activate(root, delivery['id'])
    r.need(outcome['adopted'], 'calibration parent adoption failed')
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    setup = sub.add_parser('prepare')
    setup.add_argument('root', type=Path)
    setup.add_argument('package', type=Path)
    setup.add_argument('launcher', type=Path)
    setup.add_argument('--model', required=True)
    check = sub.add_parser('grade')
    check.add_argument('root', type=Path)
    observation = sub.add_parser('inspect')
    observation.add_argument('root', type=Path)
    observation.add_argument('package', type=Path)
    observation.add_argument('--transcript', type=Path)
    observation.add_argument('--prepared', type=Path, help='JSON emitted by prepare for exact prompt comparison')
    script = sub.add_parser('scripted')
    script.add_argument('root', type=Path)
    script.add_argument('package', type=Path)
    script.add_argument('outcome', choices=('pass', 'fail'))
    method = sub.add_parser('stage-method-parent')
    method.add_argument('root', type=Path)
    method.add_argument('package', type=Path)
    args = parser.parse_args()
    root = args.root.resolve(args.action != 'prepare')
    if args.action == 'prepare':
        result = prepare(root, args.package.resolve(), args.launcher.resolve(), args.model)
    elif args.action == 'scripted':
        result = scripted(root, args.package.resolve(), args.outcome == 'pass')
    elif args.action == 'stage-method-parent':
        result = stage_method_parent(root, args.package.resolve())
    elif args.action == 'inspect':
        expected = json.loads(args.prepared.read_bytes())['goal'] if args.prepared is not None else None
        result = inspect(root, args.package.resolve(strict=True), args.transcript, expected_goal=expected)
    else:
        result = grade(root)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 2 if result.get('passed') is False else 0


if __name__ == '__main__':
    sys.exit(main())
