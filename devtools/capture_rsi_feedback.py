#!/usr/bin/env python3
"""Capture a CLI failure before repair and bind it to the eventual goal closure."""
import argparse
import base64
import contextlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]


def module(name, directory='scripts'):
    spec = importlib.util.spec_from_file_location(name, ROOT/directory/(name+'.py'))
    instance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(instance)
    return instance


r = module('goal_policy')
host = module('goal_host')
context = module('goal_context')
commands = module('goal_commands')
evidence = module('goal_policy_evidence')
signer = module('sign_rsi_evidence', 'devtools')
judge = module('rsi_pilot_judge', 'devtools')
store = host.store
ERRORS = (ValueError, OSError, KeyError, TypeError, store.StoreError, sqlite3.Error, subprocess.SubprocessError)


def business_ticket(project, ref):
    registration = r.configured(project)
    r.need(registration is not None and 'evaluation' not in registration, 'expected a registered business project')
    with r.catalog(registration['id']) as db:
        item = r.ticket(db, ref)
    r.need(item['scope'] == registration['scope'] and item['role'] == 'executor'
           and item['binding']['project'] == registration['project'], 'wrong goal or ticket')
    return Path(registration['project']), item, registration['id']


def run_sessions(root, state, item):
    directory = host.safe(host.safe(state/'evidence')/'host')
    sessions = [host.load(path) for path in sorted(directory.glob('session-*.json'))]
    r.need(all(s['run'] == item['run'] and s['project'] == str(root) for s in sessions), 'native run has changed')
    matching = [s for s in sessions if (s['backend'], s['session']) == (item['binding']['backend'], item['session'])]
    r.need(len(matching) == 1, 'missing or conflicting original native session')
    return directory, sessions, matching[0]


def public_roles(case):
    if 'public_roles' not in case:
        return ()
    roles, checks = case['public_roles'], case.get('public_checks')
    r.need(isinstance(roles, list) and isinstance(checks, list) and roles and len(roles) == len(checks),
           'public roles must match the frozen public checks')
    return tuple(r.text(role, 'public check role', 128) for role in roles)


def development_observations(roles, cases, report):
    rules = r.metric_rules()
    observations = []
    for i, (role, case) in enumerate(zip(roles, cases, strict=True)):
        actual = report['results'][i]['actual'] if report['compiled'] else dict(exit=None, stdout='')
        row = dict(role=role, compiled=report['compiled'], exit=actual['exit'], stdout=actual['stdout'],
                   expected_exit=case['exit'], expected_stdout=case['stdout'])
        if report['compiled'] and actual['exit'] is not None:
            r.need(rules.correct(row) == report['results'][i]['passed'], 'metric observation needs exact public output')
        observations.append(row)
    return rules.observations(observations)


def observe(root, item, case, *, delivered=False, protected=()):
    fields = 'source program argv environment exit stdout check contract regression'
    optional = ''.join(' '+name for name in ('compile', 'public_checks', 'public_roles', 'development_metrics') if name in case)
    r.fields(case, fields + optional, 'frozen CLI case')
    r.identity(case['source'], r.SHA, 'upstream source family')
    target = root/case['program']
    r.need(target.parent == root and target.is_file() and not target.is_symlink(), 'expected a project-local CLI program')
    arguments = case['argv']
    r.need(isinstance(arguments, list) and all(isinstance(arg, str) for arg in arguments), 'invalid fixture arguments')
    env = case['environment']
    r.need(isinstance(env, dict) and set(env) <= {'NAME'} and all(isinstance(val, str) for val in env.values()),
           'invalid CLI environment')
    compile_only = case.get('compile', False)
    functional = 'public_checks' in case
    r.need(type(compile_only) is bool and not (compile_only and functional), 'conflicting CLI check modes')
    r.need(not (compile_only or functional) or case['program'] == 'cli.py' and not arguments and not env,
           'the release check requires the project CLI and no operands')
    if functional:
        r.need(isinstance(case['public_checks'], list) and case['public_checks'], 'expected frozen public checks')
    roles = public_roles(case)
    measured = case.get('development_metrics', False)
    r.need(type(measured) is bool and (not measured or functional and roles),
           'development metrics require authorized functional checks with public roles')
    r.need(not delivered or functional, 'editable delivery requires frozen public checks')
    snapshot = judge.artifact(target) if delivered else target.read_bytes()
    if delivered:
        report = delivered_checks(snapshot, case['public_checks'], protected)
        invocation = ('-I', 'public-check.py', target.name, 'public-checks.json')
        status = int(not report['compiled'] or report['failed_checks'] != 0)
    else:
        invocation, status, output = observe_cli(snapshot, target.name, item, case, functional)
        if functional:
            report = r.decode(output)
    at = time.time()
    r.need(at <= item['expires'], 'check ended after the original deadline')
    r.need(status >= 0, 'independent check was interrupted')
    if functional:
        expected = dict(exit=case['exit'], compiled=True, failed_checks=0)
        actual = dict(exit=status, compiled=report['compiled'], failed_checks=report['failed_checks'])
    else:
        expected = dict(exit=case['exit'], stdout=case['stdout'])
        actual = dict(exit=status, stdout=output)
    if expected == actual:
        r.need(delivered, 'observed CLI behaviour passed')
        return None, snapshot
    if (delivered or measured) and report['compiled']:
        for check, row in zip(case['public_checks'], report['results'], strict=True):
            if not row['passed']:
                example = dict(argv=check['argv'], expected=dict(exit=check['exit'], stdout=check['stdout']),
                               actual=row['actual'])
                if len(r.encode(example).encode()) <= 1500:
                    actual['example'] = example
                break
    if roles and report['compiled']:
        actual['public_results'] = [dict(role=role, passed=row['passed'], expected_exit=row['expected']['exit'],
                                         actual_exit=row['actual']['exit'])
                                    for role, row in zip(roles, report['results'], strict=True)]
        r.text(r.encode(actual), 'public feedback', 4096)
    inputs = dict(argv=['python3', *invocation]) if compile_only or functional else dict(argv=arguments, environment=env)
    body = dict(v=1, kind='feedback', profile=item['scope'], ticket=item['id'], run=item['run'], failed=at,
                source=case['source'], artifact=r.sha(snapshot), check=case['check'], contract=case['contract'],
                input=r.encode(inputs), expected=r.encode(expected), actual=r.encode(actual), regression=case['regression'])
    if measured:
        body['observations'] = development_observations(roles, case['public_checks'], report)
    return body, snapshot


def delivered_checks(program, checks, protected):
    try:
        compile(program, 'cli.py', 'exec')
    except SyntaxError:
        return dict(compiled=False, failed_checks=len(checks), results=[])
    results = [dict(expected=dict(exit=case['exit']), actual=dict(exit=row['status'], stdout=row['stdout']),
                    passed=row['passed'])
               for case, row in zip(checks, judge.execute(program, checks, protected), strict=True)]
    return dict(compiled=True, failed_checks=sum(not row['passed'] for row in results), results=results)


def observe_cli(snapshot, name, item, case, functional):
    with tempfile.TemporaryDirectory(prefix='goal-rsi-judge-') as folder:
        program = Path(folder)/name
        program.write_bytes(snapshot)
        remaining = item['expires']-time.time()
        r.need(remaining > 0, 'business work is no longer active')
        invocation = ('-I', '-m', 'py_compile', name) if case.get('compile') else ('-I', str(program), *case['argv'])
        limit = 2
        if functional:
            (Path(folder)/'public-check.py').write_bytes((ROOT/'devtools/rsi_public_cli_check.py').read_bytes())
            (Path(folder)/'public-checks.json').write_text(r.encode(case['public_checks']))
            invocation = ('-I', 'public-check.py', program.name, 'public-checks.json')
            limit = 1+2*len(case['public_checks'])
        result = subprocess.run([sys.executable, *invocation], cwd=folder,
                                env=dict(case['environment'], PATH=os.defpath), capture_output=True, text=True,
                                timeout=min(limit, remaining))
    return invocation, result.returncode, result.stdout


def still_active(root, state, item, *, delivered=False):
    runner = commands.runner(state)
    r.need(runner and runner['run'] == item['run'], 'native run has changed')
    _, _, session = run_sessions(root, state, item)
    control = host.goal_control(root)
    # SessionEnd can release the native controller before the independent judge
    # closes the original goal. Only a verified delivery may use that window.
    deliverable = session['active'] or delivered and not session.get('paused') and 'ended' not in session
    r.need(deliverable and (not control or control['mode'] != 'paused')
           and time.time() < item['expires'], 'business work is no longer active')


def capture_attempt(root, item, case, *, delivered=False, protected=()):
    with context.access(root, verify=False) as (_, state, _):
        head = store.verify_views(state)
        still_active(root, state, item, delivered=delivered)
    snapshot, program = observe(root, item, case, delivered=delivered, protected=protected)
    with context.access(root, verify=False) as (_, state, _):
        r.need(head == store.verify_views(state), 'original ledger changed during the observation')
        still_active(root, state, item, delivered=delivered)
    return head, snapshot, program


def capture(project, ticket, case):
    root, item, _ = business_ticket(project, ticket)
    _, snapshot, _ = capture_attempt(root, item, case)
    return snapshot


def original_ledger(state, run):
    current = commands.runner(state)
    if current and current['run'] == run:
        return state, store.verify_views(state)
    history = host.safe(state/'history')
    matches = []
    for child in sorted(history.glob('*')):
        record_path = host.safe(host.safe(child)/'.archive.json')
        if not record_path.is_file():
            continue
        record = host.load(record_path)
        if record['run'] == run:
            archive = commands.archive_path(state, record)
            r.need(archive == child, 'archive location differs from original journal')
            matches.append((archive, record['head']))
    r.need(len(matches) == 1, 'missing or conflicting original ledger')
    archive, head = matches[0]
    runner = commands.runner(archive)
    r.need(runner and runner['run'] == run and store.verify_views(archive) == head, 'original archive differs from its journal')
    return archive, head


def closed_generation(state, head, since):
    """Find the latest close after capture in the original resolved ledger."""
    latest = None
    has_close = False
    for ref, commit, files in store.Store(state/'store/commits')._walk(head):
        if ref == since:
            return latest
        if has_close or store._CLOSE_META not in files:
            continue
        close = r.decode(files[store._CLOSE_META])
        if close['operation'] != commit['op']:
            continue
        has_close = True
        if close['version'] != 2 or close['result'] != 0 or '--no-gate' in close['arguments']:
            continue
        last = files['loop-log.md'].decode().rsplit('\n## iteration ', 1)[-1].splitlines()
        if last[0] == str(close['iteration']) and 'exit_signal=yes' in last[1:]:
            latest = ref
    raise ValueError('capture head is absent from the original history')


def closure(root, item, snapshot, since=None):
    r.need(snapshot['run'] == item['run'] and snapshot['profile'] == item['scope'], 'snapshot scope differs')
    with context.access(root, verify=False) as (_, state, _):
        r.need(not (state/store.CLEAR_PENDING).exists(), 'original clear is pending recovery')
        original, head = original_ledger(state, item['run'])
        directory, sessions, session = run_sessions(root, original, item)
        r.need(not commands.outstanding(host.attempts(directory)), 'awaiting native worker terminals')
        delivered = closed_generation(original, head, since) if since else None
        if delivered:
            return dict(snapshot, closure='delivered', ended=time.time()), delivered
        if not any(s['active'] or s.get('paused') for s in sessions):
            ended = max((r.number(s['ended'], 'original end') for s in sessions if 'ended' in s), default=0)
            if snapshot['failed'] <= ended <= time.time():
                return dict(snapshot, closure='ended', ended=ended), head
        control = host.goal_control(root) if original == state else None
        may_check = since is None and original == state and session['active'] and (not control or control['mode'] != 'paused')
    if may_check:
        result = context.receipt(root)
        if result['completion_verified'] and result['head'] == head:
            return dict(snapshot, closure='delivered', ended=time.time()), head
    raise ValueError('awaiting a committed Gate GO or an explicit goal end')


def finalize(project, snapshot):
    root, item, _ = business_ticket(project, snapshot['ticket'])
    result, _ = closure(root, item, snapshot)
    return result


def independent_directory(path, root):
    directory = path.resolve(strict=True)
    r.need(directory.is_dir() and not directory.is_relative_to(root), 'use an observer directory outside the worktree')
    return directory


@contextlib.contextmanager
def outbox_access(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        store.fcntl.flock(fd, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def stage(project, ticket, case, outbox, *, delivered=False, protected=()):
    root, item, _ = business_ticket(project, ticket)
    directory = independent_directory(outbox, root)
    key = r.digest(dict(scope=item['scope'], run=item['run'], ticket=ticket, source=case['source'], check=case['check']))
    with outbox_access(directory):
        target = host.safe(directory/('feedback-'+key+'.json'))
        if target.exists():
            record = host.load(target)
            r.need(record['case'] == r.digest(case) and record['project'] == str(root), 'staged case changed')
            return dict(id=key, snapshot=record['snapshot'])
        head, snapshot, program = capture_attempt(root, item, case, delivered=delivered, protected=protected)
        if snapshot is None:
            return dict(id=None, snapshot=None, artifact=r.sha(program))
        host.save(target, dict(version=1, project=str(root), case=r.digest(case), head=head, snapshot=snapshot,
                               program=base64.b64encode(program).decode('ascii'), sealed=None))
    return dict(id=key, snapshot=snapshot)


def recover(project, outbox, inbox, key):
    root = Path(project).resolve(strict=True)
    directory, output = (independent_directory(path, root) for path in (outbox, inbox))
    r.need(directory != output, 'observer outbox and evidence inbox must differ')
    published, pending = {}, {}
    with outbox_access(directory), outbox_access(output):
        for target in sorted(directory.glob('feedback-*.json')):
            try:
                record = host.load(target)
                if record['project'] != str(root):
                    continue
                snapshot = record['snapshot']
                root, item, catalog = business_ticket(root, snapshot['ticket'])
                r.need(snapshot['profile'] == item['scope'] and snapshot['run'] == item['run'], 'snapshot scope differs')
                r.need(r.sha(base64.b64decode(record['program'], validate=True)) == snapshot['artifact'], 'original artifact differs')
                sealed = record['sealed']
                if sealed is None:
                    body, observed = closure(root, item, snapshot, record['head'])
                    packet = signer.sign(body, key)
                    with r.catalog(catalog) as db:
                        config = r.descriptor(db, item['scope'])
                    evidence.trusted(packet, config['witnesses']['judge'], calibration=False)
                    sealed = dict(receipt=observed, packet=packet)
                    record['sealed'] = sealed
                    host.save(target, record)
                destination = host.safe(output/target.name)
                data = r.encode(sealed['packet']).encode()+b'\n'
                if destination.exists():
                    r.need(destination.read_bytes() == data, 'inbox packet differs from sealed feedback')
                else:
                    store._atomic(destination, data)
                published[target.name] = r.digest(sealed['packet'])
            except ERRORS as exc:
                pending[target.name] = str(exc)
    return dict(published=published, pending=pending)


def decision_feedback_body(project, ticket, report, receipt):
    """The independent witness can turn a scored decision loss into scoped feedback."""
    _, item, catalog = business_ticket(project, ticket)
    finding = report.get('next_review', {}).get('loss')
    r.need(isinstance(finding, dict) and finding.get('control_run') == item['run']
           and finding.get('cause') in ('advice', 'execution'), 'no independently reviewed loss for this ticket')
    metrics = module('delivery_metrics', 'devtools')
    path = Path(finding['basis'].rsplit('#', 1)[0]).resolve(strict=True)
    r.need(path == receipt.resolve(strict=True) and path.is_relative_to(Path(project).resolve()/'.goal'),
           'decision receipt is outside the original project evidence')
    raw = r.decode(path.read_bytes())
    record = (context.verification_receipt(path.read_bytes(), strict=True) if raw.get('payload', raw).get('source') == 'ordinary-verify'
              else host.load(path))
    directory = path.parent if path.name == 'desktop-delivery.json' else path.parent/'host'
    expected_receipt = (directory/'desktop-delivery.json' if path.name == 'desktop-delivery.json'
                        else directory.parent/'verification-feedback.json')
    r.need(directory.name == 'host' and directory.parent.name == 'evidence' and expected_receipt == path,
           'expected the original decision receipt')
    prompt = host.load(host.session_path(directory, item['binding']['backend'], item['session'], 'prompt'))
    r.need(prompt.get('release_submission') == finding.get('run')
           or prompt.get('release_submission') is None and finding.get('run') == item['run'],
           'scored loss belongs to another original submission')
    allowed = metrics.allowed_actions(finding['allowed_actions'])
    actual = finding['advised_action'] if finding['cause'] == 'advice' else finding['actual_action']
    r.need(allowed and actual in metrics.ACTIONS and actual not in allowed, 'scored decision has no observed loss')
    extracted = metrics.decision_evidence(record, path)
    label = dict(run=extracted['run'], control_run=finding['control_run'], decision=finding['decision'],
                 basis=finding['basis'], before_sha256=finding['before_sha256'], review_basis=finding['judgement'],
                 allowed_actions=allowed, actual_action=finding.get('actual_action'),
                 action_receipt=finding.get('action_receipt'))
    verified = metrics.apply_decision_labels([extracted], [label])[0]
    decision, = [row for row in verified['decisions'] if row['id'] == label['decision']]
    r.need(decision['advised_action'] == finding['advised_action'], 'scored advice differs from the original')
    with r.catalog(catalog) as db:
        config = r.descriptor(db, item['scope'])
        settled, native, _ = evidence.verify_settlement(db, item, config)
    r.need(settled['business'] is not None and native['body']['terminal'] is not None,
           'take the decision from a settled business ticket')
    artifact = decision.get('artifact') or r.digest(decision['files'])
    artifact = r.identity(artifact.removeprefix('v2-'), r.SHA, 'decision artifact')
    source = r.digest([item['scope'], item['run'], decision['id'], decision['before_sha256']])
    body = dict(v=1, kind='feedback', profile=item['scope'], ticket=item['id'], run=item['run'], source=source,
                artifact=artifact, check=finding['cause'], contract=decision['contract'],
                input=r.encode(dict(decision=decision['id'], before_sha256=decision['before_sha256'])),
                expected=r.encode(allowed), actual=r.encode(actual), failed=decision['at'],
                ended=native['body']['terminal']['observed'], closure='delivered' if settled['outcome'] else 'ended',
                regression=False)
    return body, config


def decision_feedback(project, ticket, report, receipt, key):
    body, config = decision_feedback_body(project, ticket, report, receipt)
    packet = signer.sign(body, key)
    evidence.trusted(packet, config['witnesses']['judge'], calibration=False)
    return packet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    intake = actions.add_parser('capture')
    intake.add_argument('project')
    intake.add_argument('ticket')
    intake.add_argument('case', type=Path)
    intake.add_argument('--outbox', type=Path)
    intake.add_argument('--delivered', action='store_true', help='check a saved delivery before original goal closure')
    intake.add_argument('--protect', action='append', type=Path, default=[])
    handoff = actions.add_parser('finalize')
    handoff.add_argument('project')
    handoff.add_argument('snapshot', type=Path)
    scan = actions.add_parser('recover')
    scan.add_argument('project')
    scan.add_argument('outbox', type=Path)
    scan.add_argument('inbox', type=Path)
    scan.add_argument('--key', type=Path, required=True)
    verdict = actions.add_parser('decision')
    verdict.add_argument('project')
    verdict.add_argument('ticket')
    verdict.add_argument('report', type=Path)
    verdict.add_argument('receipt', type=Path)
    verdict.add_argument('--key', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'capture':
        case = r.decode(args.case.read_bytes())
        if args.delivered and not args.outbox or args.protect and not args.delivered:
            parser.error('editable observations require an outbox and support protected paths')
        result = (stage(args.project, args.ticket, case, args.outbox,
                        delivered=args.delivered, protected=args.protect) if args.outbox else
                  capture(args.project, args.ticket, case))
    elif args.action == 'recover':
        result = recover(args.project, args.outbox, args.inbox, args.key)
    elif args.action == 'decision':
        result = decision_feedback(args.project, args.ticket, r.decode(args.report.read_bytes()), args.receipt, args.key)
    else:
        result = finalize(args.project, r.decode(args.snapshot.read_bytes()))
    print(r.encode(result))


if __name__ == '__main__':
    try:
        main()
    except ERRORS as exc:
        print('RSI FEEDBACK: ' + str(exc), file=sys.stderr)
        sys.exit(4)
