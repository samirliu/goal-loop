#!/usr/bin/env python3
"""Run the installed policy inbox and proposer under the project owner's supervision."""
import argparse
import fcntl
import importlib.util
import os
from pathlib import Path
import plistlib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve()
SPEC = importlib.util.spec_from_file_location('policy_worker', SCRIPT.with_name('goal_policy_worker.py'))
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
learning = worker.learning
r, evidence = learning.r, learning.evidence
ERRORS = (ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError)
OPERATIONS = {'feedback': learning.record_feedback, 'gate-plan': learning.register_gate,
              'gate-result': learning.qualify, 'withdraw': learning.rollback,
              'regression-plan': learning.register_regression, 'search-seal': learning.seal_search,
              'trial-effect': learning.record_trial_effect,
              'metric-plan': learning.metric_receipt, 'metric-result': learning.metric_receipt}


def read_packet(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        r.need(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'expected a regular evidence file')
        packet = r.fields(r.decode(stream.read()), 'body signature', 'evidence envelope')
    r.need(isinstance(packet['body'], dict), 'invalid evidence body')
    return packet


class Inbox:
    def __init__(self, folder):
        self.folder = Path(folder).resolve(strict=True)
        self.applied = {}

    def host_receipt(self, project, reg, packet, judgements):
        with r.catalog(reg['id']) as db:
            item = learning.for_project(db, reg, packet['body']['ticket'])
            config = r.descriptor(db, item['scope'])
            if item['role'] == 'executor':
                saved = db.execute('SELECT report FROM settlement WHERE ticket=?', (item['id'],)).fetchone()
                if saved:
                    refs = r.decode(saved['report'])['evidence']
                    old_host = evidence.read(db, refs['host'], item['scope'])
                    old_judge = evidence.read(db, refs['judge'], item['scope']) if refs['judge'] else None
        if item['role'] == 'proposer':
            return learning.finish(project, item['id'], packet)
        if saved and old_judge is not None:
            body = evidence.trusted(packet, config['witnesses']['host'], config['mode'] == 'calibration')
            r.need(body == old_host['body'], 'conflicting settlement replay')
            packet, judgement = old_host, old_judge
        else:
            verified = {}
            for judge in judgements.get(item['id'], ()):
                try:
                    evidence.business(judge, item, config)
                except ERRORS:
                    continue
                verified.setdefault(r.digest(judge['body']), judge)
            r.need(len(verified) == 1, 'awaiting exactly one independent judgement')
            judgement, = verified.values()
        report = evidence.settle(project, item['id'], packet, judgement)
        if item['purpose'] == 'trial':
            report['adoption'] = learning.activate(project, item['id'])
        return report

    def receive(self, project, reg):
        inbox, judgements, blocked, accepted = {}, {}, {}, {}
        for path in sorted(self.folder.glob('*.json')):
            try:
                info = path.lstat()
                stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                if self.applied.get(path) == stamp:
                    continue
                packet = read_packet(path)
                body = packet['body']
                if body.get('profile') != reg['scope']:
                    continue
                if body['kind'] == 'business':
                    judgements.setdefault(body['ticket'], []).append(packet)
                else:
                    inbox[path] = (stamp, packet)
            except ERRORS as exc:
                blocked[path.name] = str(exc)

        # Receipts can arrive before their dependencies. Keep the original
        # packets and retry them after other receipts advance the ledger.
        while inbox:
            progressed = False
            for path, (stamp, packet) in tuple(inbox.items()):
                try:
                    kind = packet['body']['kind']
                    if kind == 'host':
                        result = self.host_receipt(project, reg, packet, judgements)
                    else:
                        r.need(kind in OPERATIONS, 'unknown receipt kind')
                        result = OPERATIONS[kind](project, packet)
                except ERRORS as exc:
                    blocked[path.name] = str(exc)
                    continue
                self.applied[path] = stamp
                del inbox[path]
                progressed = True
                blocked.pop(path.name, None)
                accepted[path.name] = result
            if not progressed:
                break
        return dict(accepted=accepted, pending=blocked)


def runtime_dir(reg):
    return r.home()/'background'/(reg['id']+'-'+reg['scope'])


def credential(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        r.need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
               'use an owner-readable private route credential file')
        return r.text(stream.read(4097).decode().strip(), 'route credential', 4096)


def publish(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                r.need(path.is_file() and not path.is_symlink() and path.read_bytes() == content,
                       'background setup already exists with different settings')
        finally:
            temporary.unlink(missing_ok=True)


def launchd(reg, directory):
    r.need(sys.platform == 'darwin', 'use a local service manager to run serve on this platform')
    label = 'org.goal-loop.rsi.'+reg['id']+'.'+reg['scope']
    agents = Path.home()/'Library/LaunchAgents'
    r.private_dir(agents)
    path = agents/(label+'.plist')
    log = directory/'service.log'
    manager = '/bin/launchctl'
    domain = f'gui/{os.getuid()}'
    env = dict(HOME=str(Path.home()), PATH=os.environ.get('PATH', os.defpath))
    publish(path, plistlib.dumps(dict(Label=label, ProgramArguments=[sys.executable, '-I', str(SCRIPT), 'serve',
         reg['project'], '--scope', reg['scope']], WorkingDirectory=str(directory), EnvironmentVariables=env,
         RunAtLoad=True, KeepAlive={'SuccessfulExit': False}, ThrottleInterval=2, ProcessType='Background',
         StandardOutPath=str(log), StandardErrorPath=str(log))))
    target = domain+'/'+label
    if subprocess.run([manager, 'print', target], capture_output=True, timeout=5).returncode:
        result = subprocess.run([manager, 'bootstrap', domain, str(path)], capture_output=True, timeout=10)
        r.need(result.returncode == 0, 'could not load the installed background service: '+result.stderr.decode().strip())
    return dict(target=target, plist=str(path), log=str(log))


def configure(project, program, inbox, key_file, *, load=False, production=False):
    reg = learning.project_registry(project, production=production)
    directory = runtime_dir(reg)
    program, inbox, key_file = (Path(path).resolve(strict=True) for path in (program, inbox, key_file))
    root = Path(reg['project'])
    r.need(all(not path.is_relative_to(root) for path in (program, inbox, key_file)) and inbox.is_dir()
           and not key_file.is_relative_to(inbox), 'launcher, independent inbox and private credential must be outside the project')
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, reg['scope'])
        adapter = evidence.host.RESEARCH_ADAPTERS.get(config['adapter'])
        r.need(config['mode'] == 'live' and all(config['witnesses'].values())
               and config['plugin'] == r.code_digest() and adapter is not None, 'expected a live installed proposer profile')
        r.need(program.is_file() and r.sha(program.read_bytes()) == config['build'], 'native launcher fingerprint differs')
        adapter(program, config['route'], credential(key_file))
    r.private_dir(directory)
    publish(directory/'config.json', r.encode(dict(v=1, registration=reg, launcher=str(program),
                                                    inbox=str(inbox), key_file=str(key_file))).encode())
    return dict(service=str(directory), **(launchd(reg, directory) if load else {}))


def ready(reg, config):
    now = time.time()
    pilot = config.get('pilot')
    if pilot is not None and ('generation' not in pilot['limits'] or now >= pilot['until']):
        return False
    seconds, tokens = r.allowance(config, 'generation', (120, 6000))
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        return bool(db.execute('SELECT 1 FROM feedback WHERE scope=? AND state=\'queued\' LIMIT 1', (scope,)).fetchone()
                    and db.execute('SELECT 1 FROM learning_budget WHERE scope=?', (scope,)).fetchone()
                    and r.research_available(db, scope, now, seconds, tokens)
                    and not db.execute('SELECT 1 FROM ticket WHERE scope=? AND expires>? '
                                       'AND phase IN (\'prepared\',\'sending\') LIMIT 1', (scope, now)).fetchone())


def serve(project, scope):
    try:
        reg = learning.project_registry(project, scope)
    except ValueError:
        return
    directory = runtime_dir(reg)
    runtime = r.fields(r.decode((directory/'config.json').read_bytes()), 'v registration launcher inbox key_file',
                       'background setup')
    r.need(runtime['v'] == 1 and runtime['registration'] == reg, 'background setup differs from registration')
    lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with r.catalog(reg['id']) as db, r.write(db):
            config = r.descriptor(db, scope)
            if config['plugin'] != r.code_digest():
                return
            service = 'background-'+uuid.uuid4().hex
            r.event(db, service, 'background-started', dict(scope=scope, pid=os.getpid(), program=str(SCRIPT),
                                                            plugin=config['plugin']))
        managed = dict(registration=reg, service=service)
        inbox = Inbox(runtime['inbox'])
        pending, dispatch_after = {}, 0
        print(r.encode(dict(scope=scope, service=service, pid=os.getpid(), program=str(SCRIPT))), flush=True)
        while True:
            try:
                if learning.project_registry(project, scope) != reg:
                    return
            except ValueError:
                return
            try:
                received = inbox.receive(project, reg)
                if received['accepted'] or received['pending'] != pending:
                    pending = received['pending']
                    print(r.encode({'accepted': sorted(received['accepted']), 'pending': pending}), flush=True)
                if time.monotonic() >= dispatch_after and ready(reg, config):
                    dispatch_after = time.monotonic()+5
                    result = worker.run(project, runtime['launcher'], config['route'], managed=managed,
                                        credential=credential(runtime['key_file']))
                    if result is not None:
                        print(r.encode(dict(ticket=result['ticket'], worker_exit=result['exit'], reason=result['reason'])),
                              flush=True)
            except ERRORS as exc:
                print('RSI BACKGROUND: '+str(exc), file=sys.stderr, flush=True)
            time.sleep(.5)
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    setup = commands.add_parser('configure')
    setup.add_argument('project')
    setup.add_argument('--launcher', required=True)
    setup.add_argument('--inbox', required=True)
    setup.add_argument('--credential-file', required=True)
    setup.add_argument('--production', action='store_true', help='serve the deployed versions during a pilot')
    setup.add_argument('--launchd', action='store_true', help='start and register the macOS user service')
    run = commands.add_parser('serve')
    run.add_argument('project')
    run.add_argument('--scope', required=True)
    args = parser.parse_args()
    if args.action == 'configure':
        print(r.encode(configure(args.project, args.launcher, args.inbox, args.credential_file, load=args.launchd,
                                 production=args.production)))
    else:
        serve(args.project, args.scope)


if __name__ == '__main__':
    try:
        main()
    except ERRORS as exc:
        print('RSI BACKGROUND: '+str(exc), file=sys.stderr)
        sys.exit(4)
