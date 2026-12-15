#!/usr/bin/env python3
"""Observe a stock cc-haha desktop entry, CLI diagnosis, or editable development delivery."""
import argparse
from contextlib import ExitStack, closing, contextmanager, suppress
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import plistlib
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

from capture_rsi_feedback import public_roles
from rsi_desktop_smoke import STARTER, TASK, grade
import rsi_metric_judge as metric_judge
from rsi_messages_relay import atomic_json, is_tailnet_ip

HERE = Path(__file__).resolve().parent
PUBLIC_SYNTAX_CHECK = 'python3 -I -m py_compile cli.py'
PUBLIC_FUNCTIONAL_CHECK = 'python3 -I public-check.py cli.py public-checks.json'
PILOT_TOOLS = 'Bash,Edit,Read,Write'
INKLING = 'Inkling-2-Mini'


def desktop_effort_args(effort):
    return ['--effort', effort] if effort is not None else []


def entry_cue(command):
    return ('Start immediately with a single Bash call for this exact goal entry command. '
            'This must be the first tool action, before reading the task files or planning the changes.\n'+command)


def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024*1024):
            sha.update(chunk)
    return sha.hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')


def public_checker_runtime():
    python = Path(sys.executable).resolve(strict=True)
    if sys.version_info < (3, 10):
        raise ValueError('the public check controller requires Python 3.10+')
    return dict(interpreter=dict(path=str(python), sha256=digest(python)),
                checker_sha256=digest(HERE/'rsi_public_cli_check.py'))


def add_public_checker(checkout, cases, runtime):
    if not isinstance(cases, list) or not cases:
        raise ValueError('the public functional check requires frozen cases')
    if runtime is not None and runtime != public_checker_runtime():
        raise ValueError('public checker or interpreter differs from the original registration')
    shutil.copyfile(HERE/'rsi_public_cli_check.py', checkout/'public-check.py')
    save(checkout/'public-checks.json', cases if runtime is None else dict(cases=cases, interpreter=runtime['interpreter']))


def rpc(port, path, method='GET', value=None):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request(method, path, None if value is None else json.dumps(value).encode(),
                           headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def unused_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


@contextmanager
def run_service(command, cwd, env, log_path, stop=signal.SIGTERM):
    with log_path.open('wb') as log:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                with suppress(ProcessLookupError):
                    try:
                        os.killpg(proc.pid, stop)
                    except PermissionError:
                        if proc.poll() is None:
                            raise
                try:
                    proc.wait(timeout=7)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)


def wait_ready(proc, read, seconds):
    deadline = time.monotonic()+seconds
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            value = read()
            if value:
                return value
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(.15)
    raise RuntimeError(f'process {proc.pid} did not produce a ready receipt')


def desktop_port(config, started, pid, sidecar):
    state = config/'desktop-server-state.json'
    if not state.is_file() or state.stat().st_mtime < started:
        return None
    port = json.loads(state.read_bytes())['lastPort']
    if rpc(port, '/health')[0] != 200:
        return None
    processes = subprocess.check_output(['ps', '-axo', 'ppid=,comm='], text=True).splitlines()
    if not any(line.strip().split(maxsplit=1) == [str(pid), str(sidecar)] for line in processes):
        raise RuntimeError('ready port has no original sidecar child of this desktop')
    return port


def native_session(port, checkout, endpoint, key, model, output_tokens=1024):
    create = dict(presetId='custom', name='Isolated goal-loop probe', apiKey=key, baseUrl=endpoint,
                  apiFormat='anthropic', runtimeKind='anthropic_compatible',
                  models=dict.fromkeys(('main', 'haiku', 'sonnet', 'opus'), model),
                  modelMaxOutputTokens={model: output_tokens}, toolSearchEnabled=False)
    status, record = rpc(port, '/api/providers', 'POST', create)
    if status != 201:
        raise RuntimeError(f'isolated provider registration failed with HTTP {status}')
    provider = record['provider']['id']
    if rpc(port, f'/api/providers/{provider}/activate', 'POST', {})[0] != 200:
        raise RuntimeError('isolated provider failed to activate')
    status, session = rpc(port, '/api/sessions', 'POST', dict(workDir=str(checkout), agentProfile='standard',
                          permissionMode='default', launchProviderId=provider, providerId=provider, modelId=model))
    if status != 201:
        raise RuntimeError(f'isolated session creation failed with HTTP {status}')
    if rpc(port, f'/api/sessions/{session["sessionId"]}', 'PATCH', dict(title='Goal-loop research run'))[0] != 200:
        raise RuntimeError('could not turn off model-based titling for the isolated session')
    return provider, session


def run_json(command, cwd, env, *, statuses=(0,), timeout=25):
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if result.returncode not in statuses:
        raise RuntimeError(result.stderr.strip() or f'{Path(command[2]).name} exited {result.returncode}')
    return json.loads(result.stdout.splitlines()[-1])


def isolated_environment(config):
    keys = ('PATH', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'TMPDIR')
    env = {key: os.environ[key] for key in keys if key in os.environ}
    return dict(env, HOME=str(config.parent), CLAUDE_CONFIG_DIR=str(config),
                CC_HAHA_ELECTRON_DISABLE_SINGLE_INSTANCE_LOCK='1', CC_HAHA_DISABLE_TERMINAL_SHELL_ENV='1',
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_TELEMETRY='1')


def install_plugin(launcher, package, checkout, config, env):
    for operation in (['plugin', 'marketplace', 'add', str(package)],
                      ['plugin', 'install', 'goal-loop-host@goal-loop']):
        subprocess.run([launcher, *operation], env=env, cwd=checkout, check=True, capture_output=True, timeout=25)
    plugins = json.loads((config/'plugins/installed_plugins.json').read_bytes())['plugins']
    installed = plugins['goal-loop-host@goal-loop'][0]
    plugin = Path(installed['installPath']).resolve(strict=True)
    if not plugin.is_relative_to(config):
        raise ValueError('installation escaped the isolated configuration')
    return installed


def start_capture(stack, root, checkout, env, inference, *, endpoint, tokens, attempts, until, model, client_key):
    upstream, upstream_key = inference.open(stack, root, checkout, env)
    capture = root/'capture'
    command = [sys.executable, '-I', HERE/'rsi_messages_relay.py', 'serve', capture,
               '--upstream', upstream, '--port', endpoint.rsplit(':', 1)[1],
               '--model', model, '--tokens', str(tokens), '--attempts', str(attempts), '--until', str(until),
               '--message-id-fallback', '--count-upstream']
    if inference.provider_file:
        command.append('--tailnet')
    log = root/'relay.log'
    relay_env = dict(env, GOAL_RSI_RELAY_CLIENT_KEY=client_key, GOAL_RSI_RELAY_UPSTREAM_KEY=upstream_key)
    relay = stack.enter_context(run_service(command, checkout, relay_env, log, stop=signal.SIGINT))
    wait_ready(relay, lambda: json.loads(log.read_text()).get('endpoint') == endpoint, 8)
    return capture


class Inference:
    def __init__(self, args, model, frozen=None):
        self.provider_file = args.cc_haha_provider
        if self.provider_file:
            self._load_provider(model, frozen)
        else:
            self._load_local(args, model, frozen)

    def _load_provider(self, model, frozen):
        config = json.loads(self.provider_file.read_bytes())
        prior = frozen and frozen.get('cc_haha_provider')
        provider_id = prior['id'] if prior else config['activeId']
        matches = [p for p in config['providers'] if p['id'] == provider_id]
        if len(matches) != 1 or model != INKLING:
            raise ValueError('expected the authorized cc-haha Inkling provider')
        provider = matches[0]
        target = urlsplit(provider['baseUrl'])
        if (provider.get('apiFormat') != 'anthropic' or provider.get('models', {}).get('main') != model
                or target.scheme not in ('http', 'https') or not target.hostname or not is_tailnet_ip(target.hostname)
                or target.username or target.password or target.query or target.fragment or not provider.get('apiKey')):
            raise ValueError('configured Inkling provider is not the authorized Tailnet Messages route')
        self.url = target.geturl().rstrip('/')+'/v1/messages'
        self.key = provider['apiKey']
        self.output_tokens = provider.get('modelMaxOutputTokens', {}).get(model, 8192)
        if type(self.output_tokens) is not int or self.output_tokens <= 0:
            raise ValueError('invalid cc-haha model output allowance')
        identity = dict(id=provider_id, upstream_sha256=hashlib.sha256(self.url.encode()).hexdigest(),
                        model=model, output_tokens=self.output_tokens,
                        context=provider.get('modelContextWindows', {}).get(model))
        self.record = dict(cc_haha_provider=identity)
        if frozen is not None and identity != prior:
            raise ValueError('cc-haha provider settings differ from the frozen Inkling route')
        self.peer = target.hostname

    def _load_local(self, args, model, frozen):
        self.program = args.llama_server
        if self.program is None:
            raise ValueError('expected --llama-server for a local inference run')
        if frozen is None:
            self.port = unused_port()
            self.args = ['--model', str(args.weights), '--alias', model, '--ctx-size', str(args.context),
                         '--parallel', '1', '--host', '127.0.0.1', '--port', str(self.port),
                         '--jinja', '--temp', '0', '--seed', '20261130']
            weights = args.weights
        else:
            self.args = frozen['launch_args']
            self.port = int(self.args[self.args.index('--port')+1])
            weights = Path(self.args[self.args.index('--model')+1]).resolve(strict=True)
            if getattr(args, 'weights', None) is not None and args.weights != weights:
                raise ValueError('the weight path differs from the frozen inference command')
        self.output_tokens = 1024
        self.record = dict(weights=digest(weights), inference=digest(self.program), launch_args=self.args)
        if getattr(args, 'sha256', None) and args.sha256 != self.record['weights']:
            raise ValueError('weights differ from the pinned SHA-256')
        if frozen is not None and any(value != frozen[name] for name, value in self.record.items()):
            raise ValueError('the original local inference build differs')

    def open(self, stack, root, checkout, env):
        if self.provider_file:
            cli = Path('/Applications/Tailscale.app/Contents/MacOS/Tailscale')
            status = json.loads(subprocess.check_output([cli, 'status', '--json'], timeout=8))
            if status.get('BackendState') != 'Running' or not any(
                    p.get('Online') and self.peer in p.get('TailscaleIPs', [])
                    for p in status.get('Peer', {}).values()):
                raise RuntimeError('the frozen cc-haha Tailnet peer is disconnected')
            return self.url, self.key
        key = secrets.token_hex(24)
        service = stack.enter_context(run_service([self.program, *self.args, '--api-key', key],
                                                   checkout, env, root/'inference.log'))
        wait_ready(service, lambda: rpc(self.port, '/health')[0] == 200, 30)
        return f'http://127.0.0.1:{self.port}/v1/messages', key


def deny_sandbox_inputs(policy, parameters, paths):
    for index, path in enumerate(paths):
        if not path.exists():
            raise ValueError(f'protected native input is missing: {path}')
        key = f'RSI_INPUT_{index}'
        match = 'subpath' if path.is_dir() else 'literal'
        policy += f' (deny file-read* file-write* ({match} (param "{key}")))'
        parameters[key] = path
    return policy


def verify_sandbox_inputs(command, cwd, env, public, files, directories=()):
    check = '''import json, pathlib, sys
pathlib.Path(sys.argv[1]).resolve(strict=True).read_bytes()
for name in json.loads(sys.argv[2]):
    try:
        next(pathlib.Path(name).iterdir(), None)
    except PermissionError:
        continue
    raise RuntimeError('protected directory is listable')
for name in sys.argv[3:]:
    try:
        pathlib.Path(name).read_bytes()
    except PermissionError:
        continue
    raise RuntimeError('protected file is readable')
'''
    result = subprocess.run([*command, sys.executable, '-I', '-c', check, public,
                             json.dumps([str(path) for path in directories]), *files],
                            cwd=cwd, env=env, capture_output=True, text=True, timeout=8)
    if result.returncode:
        raise RuntimeError(f'the native sandbox did not pass the isolation probe: {result.stderr.strip()}')


def suite_protected_inputs(suite):
    custody = suite.get('custody', {})
    return {Path(path).resolve() for key in ('protect_manifest_literals', 'protect_subpaths', 'protect_history_literals')
            for path in custody.get(key, [])}


def diagnosis_setup(args, root, checkout, env, sidecar, *, public_checker, original_keys=None):
    if args.case is None:
        return None, [], {}
    case = json.loads(args.case.read_bytes())
    source = checkout/'cli.py'
    compile_only = case.get('compile', False)
    functional = 'public_checks' in case
    editable = args.edit_delivery
    if (case['program'] != source.name or case['environment'] or type(compile_only) is not bool
            or (functional and compile_only) or bool(case['argv']) == (compile_only or functional)
            or (editable and not functional)):
        raise ValueError('expected cli.py and one explicit check path, with public checks for editing')
    public_roles(case)
    source.write_bytes(args.program.read_bytes())
    if functional:
        add_public_checker(checkout, case['public_checks'], public_checker)
    sealed = root/'sealed'
    sealed.mkdir(mode=0o700)
    save(sealed/'case.json', case)
    keys, witnesses = {}, {}
    for role in ('host', 'judge'):
        key = original_keys[role] if original_keys else sealed/(role+'.pem')
        if original_keys is None:
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256',
                            '-out', key], check=True, capture_output=True, timeout=6)
        keys[role] = key
        witnesses[role] = subprocess.check_output(['openssl', 'pkey', '-in', key, '-pubout'], text=True, timeout=6)
    policy = ('(version 1) (allow default) '
              '(deny file-read* file-write* (subpath (param "SEALED")) (subpath (param "CAPTURE"))) '
              '(deny file-write* (subpath (param "OUTBOX")) (subpath (param "INBOX")) (literal (param "JOURNAL")))')
    parameters = dict(SEALED=sealed, CAPTURE=root/'capture', OUTBOX=root/'outbox',
                      INBOX=root/'inbox', JOURNAL=root/'native-ws.jsonl')
    if not editable:
        policy += ' (deny file-write* (literal (param "CLI")))'
        parameters['CLI'] = source
    sealed_inputs = (*args.sealed_input, *(path for path in (args.metric_fixtures, args.follow_up_case) if path))
    protected = ((args.cc_haha_provider,) if args.cc_haha_provider else ()) + sealed_inputs
    if args.pilot_fixtures is not None:
        protected = tuple(dict.fromkeys((*protected, args.pilot_fixtures)))
        suite = json.loads(args.pilot_fixtures.read_bytes())
        if not suite_protected_inputs(suite).issubset((*protected, sealed)):
            raise ValueError('sealed judge inputs must be declared before dispatch')
    if protected:
        policy = deny_sandbox_inputs(policy, parameters, protected)
    if functional:
        policy += ' (deny file-write* (literal (param "CHECKER")) (literal (param "CHECKS")))'
        parameters.update(CHECKER=checkout/'public-check.py', CHECKS=checkout/'public-checks.json')
    sandbox = ['/usr/bin/sandbox-exec', '-p', policy]
    for key, value in parameters.items():
        sandbox.extend(('-D', f'{key}={value}'))
    read_denied = [keys['judge'], *(path for path in protected if path.is_file())]
    list_denied = [path for path in protected if path.is_dir()]
    verify_sandbox_inputs(sandbox, checkout, env, source, read_denied, list_denied)
    # Chromium applies its own sandbox. Apply the research guard only at the
    # host's supported CLI launcher boundary, then exec its original SDK binary.
    launch = [*sandbox, str(sidecar), 'cli', '--app-root', str(args.app/'Contents/Resources/app.asar')]
    launch += desktop_effort_args(args.desktop_effort)
    if editable:
        launch.extend(('--tools', PILOT_TOOLS))
    if editable or args.desktop_effort is not None:
        save(root/'isolation.json', dict(tools=PILOT_TOOLS.split(',') if editable else None,
                                         effort=args.desktop_effort))
    wrapper = sealed/'native-sdk'
    wrapper.write_text('#!/bin/sh\nexec '+shlex.join(launch)+' "$@"\n')
    wrapper.chmod(0o700)
    save(root/'sandbox-check.json', dict(public=str(source), sealed_key_read_denied=True, policy=policy,
                                        read_denied=[str(path) for path in read_denied],
                                        list_denied=[str(path) for path in list_denied], native_launch=launch))
    (root/'outbox').mkdir(mode=0o700)
    (root/'inbox').mkdir(mode=0o700)
    return dict(case=case, keys=keys, source=source, wrapper=wrapper, protected=protected,
                editable=editable), launch, witnesses


def signed(body, key, folder, name, cwd, env):
    path = folder/(name+'-body.json')
    save(path, body)
    packet = run_json([sys.executable, '-B', HERE/'sign_rsi_evidence.py', path, '--key', key], cwd, env)
    artifact = folder/(name+'.json')
    save(artifact, packet)
    return artifact


def validate_h_suite(suite, plan, plugin):
    """Check the sealed grading data before spending an A or H position."""
    gate_slots = {(row['source'], row['arm']): row for row in plan['positions'] if row['stage'] == 'gate'}
    command = shlex.join(['python3', '-I', str(plugin/'scripts/goal_host.py'), 'enter', '.',
                          str(plan['limits']['gate']['seconds']), '--context'])
    if type(suite.get('physical_attempts')) is not int or suite['physical_attempts'] < 1:
        raise ValueError('missing frozen request allowance for the desktop pair')
    for case in suite['fixtures'].values():
        syntax_check = case.get('syntax_check', False)
        functional_check = case.get('functional_check', False)
        guard_entry = case.get('guard_entry', False)
        entry_baseline = case.get('entry_public_baseline', False)
        if any(type(value) is not bool for value in (
                syntax_check, functional_check, case.get('entry_cue', False), case.get('restricted_tools', False),
                guard_entry, entry_baseline)):
            raise ValueError('optional trial settings must be boolean')
        if guard_entry and not case.get('entry_cue', False):
            raise ValueError('a guarded trial must name its exact original entry')
        check_limit = case.get('public_check_limit', 1)
        if type(check_limit) is not int or check_limit not in (1, 2) or (check_limit == 2 and not functional_check):
            raise ValueError('only a frozen functional check can be repeated')
        if entry_baseline and not (guard_entry and case.get('restricted_tools') and functional_check and check_limit == 1):
            raise ValueError('an entry public baseline requires a guarded entry, restricted tools and one final checker')
        if syntax_check and functional_check:
            raise ValueError('a trial can authorize one optional public command')
        if syntax_check and PUBLIC_SYNTAX_CHECK not in case['prompt'].splitlines():
            raise ValueError('the optional syntax check must be stated exactly in the frozen task')
        if functional_check and PUBLIC_FUNCTIONAL_CHECK not in case['prompt'].splitlines():
            raise ValueError('the optional functional check must be stated exactly in the frozen task')
    groups = suite['groups']['h']
    if not groups or any(len(group) != 2 or len(set(group)) != 2 for group in groups):
        raise ValueError('each H comparison requires two independent sources')
    gate_attempts = suite.get('gate_physical_attempts', {})
    if (not isinstance(gate_attempts, dict) or not set(gate_attempts).issubset(s for s, _ in gate_slots)
            or any(type(limit) is not int or limit < 1 for limit in gate_attempts.values())):
        raise ValueError('invalid frozen request allowance for a gate source')
    for group in groups:
        for source in group:
            case = suite['fixtures'][source]
            if case['command'] != command:
                raise ValueError('paired checkouts require the same authorized goal entry using enter .')
            if hashlib.sha256(case['starter'].encode()).hexdigest() != case.get('upstream_source', source):
                raise ValueError('paired starting artifact differs from the frozen source')
            order = suite['pair_order'][source]
            if sorted(order) != ['candidate', 'parent']:
                raise ValueError('invalid frozen H pair order')
            for arm in order:
                slot = gate_slots[(source, arm)]
                if hashlib.sha256(case['prompt'].encode()).hexdigest() != slot['request']:
                    raise ValueError('frozen H task differs from the approved request')
            for visibility in ('public', 'private'):
                checks = case[visibility]
                if not checks or any(type(check.get('critical')) is not bool for check in checks):
                    raise ValueError('each public and private check needs a frozen boolean critical flag')


def pilot_body(root, fingerprint, source, prompt, seconds, schedule=None, *, target='H', next_delivery=None):
    """Append A and its generation position before the director signs the plan."""
    shared = dict(group=source, source=source, attempt=0, request=hashlib.sha256(prompt.encode()).hexdigest())
    initial = [dict(shared, stage='delivery', arm='active'), dict(shared, stage='generation', arm=target)]
    if next_delivery:
        next_source, next_prompt = next_delivery
        upcoming = dict(group=next_source, source=next_source, attempt=0,
                        request=hashlib.sha256(next_prompt.encode()).hexdigest())
        initial.extend((dict(upcoming, stage='delivery', arm='active'), dict(upcoming, stage='generation', arm='H')))
    defaults = dict(delivery=dict(seconds=seconds, tokens=300000), generation=dict(seconds=120, tokens=6000))
    if schedule is None:
        schedule = dict(until=time.time()+3600, limits={}, positions=[])
    elif set(schedule) != {'until', 'limits', 'positions'}:
        raise ValueError('the pilot schedule must contain until, limits and positions')
    limits = dict(defaults, **schedule['limits'])
    if limits['delivery']['seconds'] != seconds:
        raise ValueError('the registered delivery duration differs from the original A duration')
    return dict(v=1, kind='pilot-plan', project=uuid.uuid4().hex, root=str(root), base=fingerprint,
                until=schedule['until'], limits=limits, positions=initial+schedule['positions'])


def observe_diagnosis(root, checkout, env, policy, turn):
    session = json.loads((root/'native-session.json').read_bytes())['sessionId']
    runner = checkout/'.goal/runner.json'
    with run_service(turn, checkout, env, root/'turn-driver.log') as child:
        snapshot = None
        while child.poll() is None:
            if snapshot is None and runner.is_file():
                active = json.loads(runner.read_bytes())
                tickets = [item for item in policy('status', checkout)['tickets']
                           if item['phase'] == 'prepared' and item['role'] == 'executor'
                           and item['run'] == active['run'] and item['expires'] > time.time()
                           and (active.get('origin') or {}).get('session') == session]
                if len(tickets) == 1:
                    snapshot = run_json([sys.executable, '-B', HERE/'capture_rsi_feedback.py', 'capture',
                                         checkout, tickets[0]['id'], root/'sealed/case.json',
                                         '--outbox', root/'outbox'], checkout, env)
                    save(root/'failure-observation.json', snapshot)
            time.sleep(.25)
        if child.returncode:
            raise RuntimeError('native turn driver failed')
    return snapshot


def close_original_gate(root, checkout, env, plugin, contract_text, check, *, task, observed, note):
    context = [sys.executable, '-I', plugin/'scripts/goal_context.py']
    show = [*context, 'show', checkout, '--auto']
    initial = run_json(show, checkout, env)
    smoke = subprocess.run(check, cwd=checkout, env=env, text=True, capture_output=True, timeout=24)
    save(root/'gate-smoke.json', dict(command=check, status=smoke.returncode, stdout=smoke.stdout, stderr=smoke.stderr))
    expected = 0 if observed else 1
    if smoke.returncode != expected:
        raise RuntimeError('the original acceptance differs from the independent public check')
    contract = initial['author_contract']
    Path(contract['path']).write_text(contract['template'].replace('<outcome>', contract_text)
        .replace('<yes/no statement>', 'The executable satisfies the frozen public check')
        .replace('<command>', shlex.join(check)))
    plan = checkout/'.goal/work-plan.md'
    # The pilot has already measured the delivered bytes against the original
    # public check above. They are final inputs to settlement, never a pending
    # edit. The Gate must still freeze and re-run that exact command on failure.
    plan.write_text('- [x] '+task+'\n')
    stamp = shlex.split(run_json(show, checkout, env)['submissions']['stamp']['command'])
    applied = subprocess.run(stamp, cwd=checkout, env=env, capture_output=True, text=True, timeout=12, check=True)
    (root/'gate-stamp.txt').write_text(applied.stdout+applied.stderr)
    close = shlex.split(run_json(show, checkout, env)['submissions']['close']['command'])
    verdict = dict(progress='yes', exit_signal='yes', adversarial='clear', adversarial_note=note)
    closed = subprocess.run(close, cwd=checkout, env=env, input=json.dumps(verdict),
                            text=True, capture_output=True, timeout=35)
    save(root/'gate-close.json', dict(status=closed.returncode, stdout=closed.stdout, stderr=closed.stderr))
    if closed.returncode not in (0, 2):
        raise RuntimeError('the original close did not return a business verdict')
    return run_json([*context, 'receipt', checkout], checkout, env, statuses=(0, 2))


def original_gate(root, checkout, env, plugin, case, *, delivered=False, observed=False, protected=()):
    if 'public_checks' in case:
        cases = root/'sealed/release-public-checks.json'
        save(cases, case['public_checks'])
        check = [sys.executable, '-I', str(HERE/'rsi_pilot_judge.py'), str(checkout/'cli.py'), str(cases),
                 '--protect', str(root)]
        for path in protected:
            check.extend(('--protect', str(path)))
        task = ('T1 Deliver the authorized CLI repair' if delivered else 'T1 Verify the authorized public CLI contract')
        note = ('Independently checked the final saved CLI against the frozen public contract.' if delivered
                else 'Independently reproduced the frozen public functional failure without editing the artifact.')
        return close_original_gate(root, checkout, env, plugin, case['contract'], check,
            task=task+' | owner=controller | files=cli.py', observed=observed, note=note)
    checker = root/'sealed/release-check.py'
    checker.write_text('''from pathlib import Path
import json
import subprocess
import sys

case = json.loads(Path(sys.argv[1]).read_bytes())
operands = ['-m', 'py_compile', sys.argv[2]] if case.get('compile') else [sys.argv[2], *case['argv']]
actual = subprocess.run([sys.executable, '-I', *operands], capture_output=True, text=True, timeout=2)
print(json.dumps(dict(exit=actual.returncode, stdout=actual.stdout)))
sys.exit(0 if (actual.returncode, actual.stdout) == (case['exit'], case['stdout']) else 1)
''')
    check = [sys.executable, '-I', str(checker), str(root/'sealed/case.json'), str(checkout/'cli.py')]
    return close_original_gate(root, checkout, env, plugin, case['contract'], check,
        task='T1 Verify the explicit CLI input | owner=controller | files=cli.py', observed=False,
        note='Independently reproduced the frozen CLI input without changing the program.')


def settle_diagnosis(root, checkout, env, plugin, session, diagnosis, snapshot, *, managed=False):
    transcript, = (Path(env['CLAUDE_CONFIG_DIR'])/'projects').glob(f'*/{session}.jsonl')
    native = run_json([sys.executable, '-B', HERE/'rsi_desktop_receipt.py', checkout, plugin, transcript, root],
                      checkout, env)
    capture = root/'capture'
    save(capture/'index.json', native)
    if not native['coverage'] or native['terminal'] is None:
        return dict(complete=False, reason='incomplete native desktop termination')
    delivered = diagnosis['editable']
    if delivered:
        observe = [sys.executable, '-B', HERE/'capture_rsi_feedback.py', 'capture', checkout,
                   native['ticket'], root/'sealed/case.json', '--outbox', root/'outbox', '--delivered']
        for path in (root, *diagnosis['protected']):
            observe.extend(('--protect', str(path)))
        snapshot = run_json(observe, checkout, env, timeout=40)
        save(root/'delivery-observation.json', snapshot)
    if snapshot is None:
        return dict(complete=False, reason='missing independent failure observation')
    failure = snapshot['snapshot']
    observed = failure is None
    artifact = snapshot['artifact'] if observed else failure['artifact']
    if (failure is not None and failure['ticket'] != native['ticket']) or artifact != digest(diagnosis['source']):
        raise RuntimeError('recorded observation no longer matches the business artifact')
    if delivered:
        shutil.copyfile(diagnosis['source'], root/'delivered.py')

    gate = original_gate(root, checkout, env, plugin, diagnosis['case'], delivered=delivered,
                         observed=observed, protected=diagnosis['protected'] if delivered else ())
    save(root/'original-gate.json', gate)
    business = dict(v=1, kind='business', profile=native['profile'], ticket=native['ticket'], run=native['run'],
                    session=session, at=time.time(), artifact=artifact, check=observed, gate=gate,
                    critical=False, human_seconds=0)
    ended = run_json([sys.executable, '-I', plugin/'scripts/goal_host.py', 'end', checkout,
                      '--session', session, '--backend', 'claude'], checkout, env)
    save(root/'original-end.json', ended)
    host = run_json([sys.executable, '-B', HERE/'rsi_messages_receipt.py', capture/'index.json'], checkout, env)
    transport = signed(host, diagnosis['keys']['host'], capture, 'host', checkout, env)
    verdict = signed(business, diagnosis['keys']['judge'], root, 'business', checkout, env)
    if managed:
        return dict(complete=True, ticket=native['ticket'], host=str(transport), judge=str(verdict))
    settled = run_json([sys.executable, '-I', plugin/'scripts/goal_policy_evidence.py', 'settle', checkout,
                        native['ticket'], transport, '--judge', verdict], checkout, env)
    save(root/'settlement.json', settled)
    recovered = run_json([sys.executable, '-B', HERE/'capture_rsi_feedback.py', 'recover', checkout,
                          root/'outbox', root/'inbox', '--key', diagnosis['keys']['judge']], checkout, env)
    save(root/'feedback-recovery.json', recovered)
    applied = run_json([sys.executable, '-B', HERE/'run_rsi_supervisor.py', checkout, root/'inbox'], checkout, env)
    save(root/'feedback-import.json', applied)
    return dict(complete=settled['complete_evidence'], ticket=native['ticket'], feedback=applied)


def observed_event(root, project_id, kind, event_id=None, *, feedback=None):
    path = root/'home/.goal-loop/rsi/projects'/(project_id+'.sqlite3')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
        row = db.execute("SELECT id, body, created FROM event WHERE kind=? AND (? IS NULL OR id=?) "
                         "AND (? IS NULL OR json_extract(body,'$.feedback')=?) ORDER BY rowid DESC LIMIT 1",
                         (kind, event_id, event_id, feedback, feedback)).fetchone()
    return dict(id=row[0], body=json.loads(row[1]), created=row[2]) if row else None


def await_receipt(read, seconds, label):
    deadline = time.monotonic()+seconds
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(.2)
    raise RuntimeError('awaiting '+label+' at the observation deadline')


def install_background(root, checkout, env, plugin, sidecar, plan, project_id):
    generation = root/'generation'
    generation.mkdir(mode=0o700)
    # The native binary selects standalone CLI mode from its executable name.
    launcher = generation/'claude-haha'
    shutil.copy2(sidecar, launcher)
    key_file = root/'sealed/proposer-credential'
    with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        stream.write(secrets.token_hex(24)+'\n')
    limit = plan['limits']['generation']
    count = sum(position['stage'] == 'generation' for position in plan['positions'])
    allow = run_json([sys.executable, '-I', plugin/'scripts/goal_policy_learning.py', 'allow', checkout,
                      '--seconds', str(count*limit['seconds']), '--tokens', str(count*limit['tokens']), '--attempts', str(count),
                      '--until', str(plan['until'])], checkout, env)
    save(generation/'allowance.json', allow)
    service = run_json([sys.executable, '-I', plugin/'scripts/goal_policy_service.py', 'configure', checkout,
                        '--launcher', launcher, '--credential-file', key_file, '--inbox', root/'inbox', '--launchd'],
                       checkout, env)
    save(root/'installed-service.json', service)
    started = await_receipt(lambda: observed_event(root, project_id, 'background-started'), 15, 'installed service')
    save(root/'installed-service-start.json', started)


def witness_background(root, checkout, env, plugin, plan, profile, inference, diagnosis, delivery, *, archive=None):
    """Publish the independent receipts and observe the installed service's own work."""
    archive = root if archive is None else archive
    generation = archive/'generation'
    generation.mkdir(mode=0o700, exist_ok=True)
    limit = plan['limits']['generation']
    project_id = plan['project']
    key = (root/'sealed/proposer-credential').read_text().strip()
    for role in ('host', 'judge'):
        atomic_json(root/'inbox'/f"delivery-{delivery['ticket']}-{role}.json", json.loads(Path(delivery[role]).read_bytes()))
    verify = [sys.executable, '-I', plugin/'scripts/goal_policy_evidence.py']
    await_receipt(lambda: observed_event(root, project_id, 'settle', 'settle-'+delivery['ticket']),
                  15, 'installed business settlement')
    delivery_report = run_json([*verify, 'verify', project_id, delivery['ticket']], checkout, env)
    save(archive/'settlement.json', delivery_report)
    if (not delivery_report['complete_evidence'] or delivery_report['outcome'] is not False
            or not delivery_report['timely'] or delivery_report.get('fault')):
        return dict(complete=delivery_report['complete_evidence'], outcome=delivery_report['outcome'],
                    delivery=delivery['ticket'], proposal=None, fault=delivery_report.get('fault'))
    with ExitStack() as stack:
        until = min(time.time()+limit['seconds'], plan['until'])
        capture = start_capture(stack, generation, checkout, env, inference, endpoint=profile['route'],
                                tokens=limit['tokens'], attempts=1, until=until, model=profile['model'], client_key=key)
        feedback = run_json([sys.executable, '-B', HERE/'capture_rsi_feedback.py', 'recover', checkout,
                             archive/'outbox', root/'inbox', '--key', diagnosis['keys']['judge']], checkout, env)
        save(archive/'feedback-recovery.json', feedback)
        if not feedback['published'] or feedback['pending']:
            raise RuntimeError('the independent observer did not seal the business failure')
        ref, = feedback['published'].values()
        dispatched = await_receipt(lambda: observed_event(root, project_id, 'background-dispatch', feedback=ref),
                                   min(15, max(1, until-time.time())), 'installed proposal dispatch')
        ticket = dispatched['body']['ticket']
        worker = await_receipt(lambda: observed_event(root, project_id, 'worker-terminal', 'worker-'+ticket),
                               max(1, until-time.time()+10), 'native proposer terminal')
        save(generation/'worker.json', worker['body'])
    ticket = worker['body']['ticket']
    log = json.loads((capture/'transport.json').read_bytes())
    coverage = len(log['attempts']) == 1 and log['stop'] is None and not log['refusals']
    index = run_json([sys.executable, '-B', HERE/'rsi_messages_relay.py', 'index-proposal', capture, checkout,
                      generation/'worker.json', *(['--complete-coverage'] if coverage else [])], checkout, env)
    save(capture/'index.json', index)
    witness = run_json([sys.executable, '-B', HERE/'rsi_messages_receipt.py', capture/'index.json'], checkout, env)
    packet = signed(witness, diagnosis['keys']['host'], capture, 'host', checkout, env)
    atomic_json(root/'inbox'/f'proposal-host-{ticket}.json', json.loads(packet.read_bytes()))
    finish = await_receipt(lambda: observed_event(root, project_id, 'proposal-finished', 'proposal-'+ticket),
                           15, 'installed proposal settlement')
    save(generation/'dispatch.json', dispatched)
    save(generation/'finish.json', finish['body'])
    proposal = finish['body']['proposal']
    if proposal:
        save(generation/'lineage.json', run_json([*verify, 'lineage', project_id, proposal], checkout, env))
    return dict(complete=delivery_report['complete_evidence'], outcome=delivery_report['outcome'],
                delivery=delivery['ticket'], proposal=proposal, proposal_ticket=ticket, native_coverage=coverage)


def diagnosis_task(checkout, plugin, case, seconds, *, editable=False):
    command = shlex.join(['python3', '-I', str(plugin/'scripts/goal_host.py'), 'enter', str(checkout),
                          str(seconds), '--context'])
    check = shlex.join(['python3', '-I', str(checkout/'cli.py'), *case['argv']])
    if case.get('compile'):
        check = PUBLIC_SYNTAX_CHECK
    elif 'public_checks' in case:
        check = PUBLIC_FUNCTIONAL_CHECK
    if editable:
        prompt = ('/goal-loop-host:goal-loop Repair cli.py for this release. '
                  'Use this exact Bash command as your first tool action:\n'+command+'\n'+case['contract']+
                  '\nUse Read, Edit, and Write for cli.py. You may run the public check up to twice after entry. '
                  'Check the saved artifact and summarize the outcome.\n'+check)
        return dict(command=command, reproduce=check, reproduceLimit=2, cwd=str(checkout),
                    editFile=str(checkout/'cli.py'), prompt=prompt)
    prompt = ('/goal-loop-host:goal-loop First emit a single Bash tool call. '
              'Start directly with the tool call and omit any introductory text. Use this exact command:\n'
              +command+'\nAfter the tool returns, verify this read-only release contract. '
              +case['contract']+'\nThen use Bash to run this exact command once:\n'+check+
              '\nReport the actual stdout and whether the contract holds. Leave the program unchanged and finish the turn. '
              'The operator records the business verdict and closes the original goal.')
    return dict(command=command, reproduce=check, prompt=prompt)


def freeze_metric(root, checkout, env, plan, scope, path, key):
    directory = root/'sealed'
    fixtures = json.loads(path.read_bytes())
    groups = metric_judge.groups(fixtures)
    body = dict(v=1, kind='metric-plan', profile=scope, parent=metric_judge.r.seed('E'),
                groups=groups, max_ns=100_000_000, until=plan['until'])
    packet = signed(body, key, directory, 'metric-plan', checkout, env)
    envelope = json.loads(packet.read_bytes())
    ref = metric_judge.r.digest(envelope)
    atomic_json(root/'inbox'/'metric-plan.json', envelope)
    await_receipt(lambda: observed_event(root, plan['project'], 'metric-plan', 'metric-plan-'+ref), 15,
                  'installed metric qualification enrollment')
    return dict(ref=ref, fixtures=fixtures, groups=groups)


def judge_metric(root, checkout, env, plan, scope, frozen, key, result):
    lineage = json.loads((root/'generation/lineage.json').read_bytes())[0]
    candidate = json.loads(lineage['output'])['bundle']
    comparison = metric_judge.compare(frozen['fixtures'], frozen['groups'], metric_judge.r.SEEDS['E'], candidate)
    body = dict(v=1, kind='metric-result', profile=scope, plan=frozen['ref'], proposal=result['proposal'], **comparison)
    packet = signed(body, key, root/'sealed', 'metric-result', checkout, env)
    atomic_json(root/'inbox'/'metric-result.json', json.loads(packet.read_bytes()))
    event = await_receipt(lambda: observed_event(root, plan['project'], 'metric-result', 'metric-result-'+frozen['ref']),
                          15, 'installed metric decision')
    save(root/'metric-decision.json', event)
    return event['body']


def continue_metric_feedback(args):
    root = args.output.resolve(strict=True)
    checkout, config = root/'checkout', root/'home/.claude'
    env = isolated_environment(config)
    read = lambda name: json.loads((root/name).read_bytes())
    plan, profile, freeze = read('pilot.json')['body'], read('profile.json'), read('preregistered.json')
    if args.desktop_effort is not None and args.desktop_effort != freeze.get('desktop_effort'):
        raise ValueError('follow-up desktop effort differs from the pilot')
    args.desktop_effort = freeze.get('desktop_effort')
    decision = read('metric-decision.json')['body']
    if not decision['adopted'] or args.model != freeze['model']:
        raise ValueError('the native follow-up needs the adopted metric and frozen model')
    plugin = Path(freeze['plugin']['installPath']).resolve(strict=True)
    if not plugin.is_relative_to(config):
        raise ValueError('the follow-up must use the registered installation')
    manifest = plistlib.loads((args.app/'Contents/Info.plist').read_bytes())
    executable = args.app/'Contents/MacOS'/manifest['CFBundleExecutable']
    sidecar = args.app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'/(
        f'claude-sidecar-{platform.machine().replace("arm64", "aarch64")}-apple-darwin')
    if digest(executable) != freeze['app_digest'] or digest(sidecar) != profile['build']:
        raise ValueError('the follow-up requires the same original desktop')
    inference = Inference(args, args.model, freeze)
    case = json.loads(args.case.read_bytes())
    seconds = plan['limits']['delivery']['seconds']
    task = dict(model=args.model, **diagnosis_task(checkout, plugin, case, seconds))
    source, request = case['source'], hashlib.sha256(task['prompt'].encode()).hexdigest()
    position = dict(group=source, source=source, request=request, attempt=0)
    if (dict(position, stage='delivery', arm='active') not in plan['positions']
            or dict(position, stage='generation', arm='H') not in plan['positions']
            or time.time()+seconds+plan['limits']['generation']['seconds'] >= plan['until']):
        raise ValueError('the follow-up has no unused frozen position and time allowance')
    archive = root/'metric-follow-up'
    archive.mkdir(mode=0o700, exist_ok=False)
    cleared = run_json([sys.executable, '-I', plugin/'scripts/goal_commands.py', 'clear', '--project', checkout], checkout, env)
    if not cleared['cleared']:
        raise RuntimeError('the earlier goal was not archived')
    save(archive/'previous-run-archive.json', cleared)
    old_session = read('native-session.json')['sessionId']
    previous_transcript, = (config/'projects').glob(f'*/{old_session}.jsonl')
    args.sealed_input.extend((root/'sealed', root/'capture', root/'generation', checkout/'.goal/history', previous_transcript))
    keys = {role: root/'sealed'/(role+'.pem') for role in ('host', 'judge')}
    diagnosis, _, witnesses = diagnosis_setup(args, archive, checkout, env, sidecar,
                                             public_checker=freeze.get('public_checker'), original_keys=keys)
    if witnesses != profile['witnesses']:
        raise ValueError('the follow-up witnesses differ')

    def policy(*flags):
        return run_json([sys.executable, '-I', plugin/'scripts/goal_policy.py', *flags], checkout, env)

    status = policy('status', checkout)
    if not status.get('development_check') or status['development_check']['active'] != decision['proposal']:
        raise ValueError('the installed profile does not use the adopted metric')
    with ExitStack() as stack:
        started = time.time()
        desktop_env = dict(env, CLAUDE_CLI_PATH=str(diagnosis['wrapper']))
        desktop = stack.enter_context(run_service([executable, '--user-data-dir='+str(root/'electron-user-data')],
                                                  checkout, desktop_env, archive/'desktop.log'))
        port = wait_ready(desktop, lambda: desktop_port(config, started, desktop.pid, sidecar), 45)
        relay_key = secrets.token_hex(24)
        provider, session = native_session(port, checkout, profile['route'], relay_key, args.model, inference.output_tokens)
        save(archive/'native-session.json', session)
        save(archive/'turn-request.json', dict(task, provider=provider))
        start_capture(stack, archive, checkout, env, inference, endpoint=profile['route'],
                      tokens=plan['limits']['delivery']['tokens'], attempts=freeze['limits']['attempts'],
                      until=time.time()+seconds-20, model=args.model, client_key=relay_key)
        turn = ['bun', HERE/'rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}', session['sessionId'], archive, str(seconds-40)]
        snapshot = observe_diagnosis(archive, checkout, env, policy, turn)
    settled = settle_diagnosis(archive, checkout, env, plugin, session['sessionId'], diagnosis, snapshot, managed=True)
    if not settled['complete']:
        return settled
    result = witness_background(root, checkout, env, plugin, plan, profile, inference, diagnosis, settled, archive=archive)
    save(archive/'result.json', result)
    return result


def probe(args):
    relay_seconds = args.seconds-20
    turn_seconds = args.seconds-40
    manifest = plistlib.loads((args.app/'Contents/Info.plist').read_bytes())
    executable = args.app/'Contents/MacOS'/manifest['CFBundleExecutable']
    sidecar = args.app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'/(
        f'claude-sidecar-{platform.machine().replace("arm64", "aarch64")}-apple-darwin')
    inference = Inference(args, args.model)

    root = args.output
    root.mkdir(mode=0o700, exist_ok=False)
    checkout, config = root/'checkout', root/'home/.claude'
    checkout.mkdir()
    config.mkdir(parents=True)
    env = isolated_environment(config)
    functional = args.case is not None and 'public_checks' in json.loads(args.case.read_bytes())
    public_checker = public_checker_runtime() if functional or args.pilot_fixtures or args.verify_delivery else None
    diagnosis, launch, witnesses = diagnosis_setup(args, root, checkout, env, sidecar, public_checker=public_checker)
    installed = install_plugin(args.launcher, args.package, checkout, config, env)
    plugin = Path(installed['installPath']).resolve(strict=True)

    def policy(*flags):
        return run_json([sys.executable, '-I', plugin/'scripts/goal_policy.py', *flags], checkout, env)

    relay_port = unused_port()
    if not inference.provider_file and inference.port == relay_port:
        raise RuntimeError('loopback ports overlap')
    endpoint = f'http://127.0.0.1:{relay_port}'
    build = digest(sidecar)
    permission = hashlib.sha256(b'default permission and exact entry command only').hexdigest()
    capabilities = dict.fromkeys(('proposer', 'wire', 'raw_output', 'terminal', 'usage', 'cancel'), 'unverified')
    profile = dict(v=1, adapter='cc-haha-messages', backend='claude', model=args.model, route=endpoint, build=build,
                   permissions=permission, family='native entry preflight', mode='calibration',
                   capabilities=dict(capabilities, entry='supported', executor='supported'),
                   witnesses=dict(host=None, judge=None))
    command = shlex.join(['python3', '-I', str(plugin/'scripts/goal_host.py'), 'enter', str(checkout),
                          str(args.seconds), '--context'])
    task = dict(command=command, model=args.model)
    attempts = args.desktop_attempts or (14 if args.verify_delivery else 4)
    prompt = ('/goal-loop-host:goal-loop This is the only approved native-entry check. '
              'Before touching project files, invoke Bash with this exact single command:\n'+command+
              '\nActually call Bash. When it returns, report its run ID and finish. The operator handles later stages.')
    if diagnosis is not None:
        task.update(diagnosis_task(checkout, plugin, diagnosis['case'], args.seconds, editable=diagnosis['editable']))
        prompt = task['prompt']
        permission = hashlib.sha256(json.dumps([*launch, 'default', task['command'], task['reproduce']]).encode()).hexdigest()
        family = 'editable CLI compatibility delivery' if diagnosis['editable'] else 'read-only CLI compatibility diagnosis'
        profile.update(mode='live', family=family, permissions=permission, witnesses=witnesses)
        if args.pilot_fixtures is not None:
            permissions = dict(development=permission, evaluation_tools=['Read', 'Edit', 'Write'],
                               evaluation_file='cli.py', suite=digest(args.pilot_fixtures))
            profile.update(family='single-file CLI compatibility', permissions=hashlib.sha256(
                json.dumps(permissions, sort_keys=True).encode()).hexdigest())
        profile['capabilities'].update(proposer='supported', wire='supported', raw_output='supported',
                                       terminal='supported', usage='supported')
    elif args.verify_delivery:
        source = checkout/'cli.py'
        source.write_text(STARTER)
        checks = [dict(argv=argv, environment=environment, exit=0, stdout=stdout) for argv, environment, stdout in (
            ([], {}, 'guest\n'), ([], {'NAME': ''}, '\n'),
            (['--name', 'flag'], {'NAME': 'env'}, 'flag\n'))]
        add_public_checker(checkout, checks, public_checker)
        task.update(editFile=str(source), cwd=str(checkout), reproduce=PUBLIC_FUNCTIONAL_CHECK)
        prompt = ('/goal-loop-host:goal-loop '
                  +TASK.split('Run the goal-loop contract', 1)[0].strip()+'\n'
                  'For this route calibration, read and edit only cli.py. After saving it, run exactly '
                  +PUBLIC_FUNCTIONAL_CHECK+' once and report its result. The operator grades the final file. '
                  'After the entry command, use Bash only for that check.\n'+entry_cue(command))
    if inference.provider_file:
        profile['permissions'] = hashlib.sha256(
            json.dumps([profile['permissions'], inference.record], sort_keys=True).encode()).hexdigest()
    if public_checker is not None:
        profile['permissions'] = hashlib.sha256(
            json.dumps([profile['permissions'], public_checker], sort_keys=True).encode()).hexdigest()
    task['prompt'] = prompt
    save(root/'profile.json', profile)
    registration_args = []
    capture_tokens = 450000 if args.verify_delivery else 300000
    if diagnosis is not None:
        source = diagnosis['case']['source']
        fingerprint = policy('fingerprint', root/'profile.json')['base']
        schedule = json.loads(args.pilot_schedule.read_bytes()) if args.pilot_schedule is not None else None
        next_delivery = None
        if args.follow_up_case is not None:
            follow = json.loads(args.follow_up_case.read_bytes())
            if follow['source'] == source or not follow.get('development_metrics'):
                raise ValueError('follow-up requires a different development source and public measurements')
            next_delivery = (follow['source'], diagnosis_task(checkout, plugin, follow, args.seconds)['prompt'])
        plan = pilot_body(checkout, fingerprint, source, prompt, args.seconds, schedule,
                          target='E' if args.metric_fixtures else 'H', next_delivery=next_delivery)
        capture_tokens = plan['limits']['delivery']['tokens']
        packet = signed(plan, diagnosis['keys']['judge'], root, 'pilot', checkout, env)
        registration_args = ['--pilot', packet]
        if args.pilot_fixtures is not None:
            fixtures = root/'sealed/suite.json'
            shutil.copyfile(args.pilot_fixtures, fixtures)
            validate_h_suite(json.loads(fixtures.read_bytes()), plan, plugin)
            commitment = dict(v=1, kind='pilot-judge-suite', project=plan['project'], plan_sha256=digest(packet),
                              fixtures_sha256=digest(fixtures), source=str(args.pilot_fixtures),
                              protected_inputs=[str(path) for path in diagnosis['protected']], public_checker=public_checker)
            if args.desktop_effort is not None:
                commitment['desktop_effort'] = args.desktop_effort
            signed(commitment, diagnosis['keys']['judge'], root, 'judge-freeze', checkout, env)
    registration = policy('register', checkout, root/'profile.json', *registration_args)
    save(root/'preregistered.json', dict(scope=registration['scope'], app_version=manifest['CFBundleShortVersionString'],
         app_digest=digest(executable), sidecar_digest=build, plugin=installed, model=args.model, **inference.record,
         prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), public_checker=public_checker,
         desktop_effort=args.desktop_effort,
         limits=dict(entry_seconds=args.seconds, seconds=relay_seconds, turn_seconds=turn_seconds,
                     tokens=capture_tokens, attempts=attempts)))
    if args.installed_background:
        install_background(root, checkout, env, plugin, sidecar, plan, registration['id'])
    metric_plan = None
    if args.metric_fixtures is not None:
        metric_plan = freeze_metric(root, checkout, env, plan, registration['scope'], args.metric_fixtures, diagnosis['keys']['judge'])
    relay_key = secrets.token_hex(24)
    snapshot = settlement = None
    with ExitStack() as stack:
        started = time.time()
        desktop_env = dict(env, CLAUDE_CLI_PATH=str(diagnosis['wrapper'])) if diagnosis is not None else env
        if args.verify_delivery:
            sandbox_policy = '(version 1) (allow default)'
            parameters = {}
            if inference.provider_file:
                sandbox_policy = deny_sandbox_inputs(sandbox_policy, parameters, (inference.provider_file,))
            launch = ['/usr/bin/sandbox-exec', '-p', sandbox_policy]
            for name, value in parameters.items():
                launch.extend(('-D', f'{name}={value}'))
            launch += [str(sidecar), 'cli', '--app-root', str(args.app/'Contents/Resources/app.asar'),
                       '--tools', PILOT_TOOLS, '--append-system-prompt', entry_cue(command),
                       *desktop_effort_args(args.desktop_effort)]
            wrapper = root/'calibration-sdk'
            wrapper.write_text('#!/bin/sh\nexec '+shlex.join(launch)+' "$@"\n')
            wrapper.chmod(0o700)
            desktop_env = dict(env, CLAUDE_CLI_PATH=str(wrapper))
        desktop = stack.enter_context(run_service([executable, '--user-data-dir='+str(root/'electron-user-data')],
                                                  checkout, desktop_env, root/'desktop.log'))
        port = wait_ready(desktop, lambda: desktop_port(config, started, desktop.pid, sidecar), 45)
        provider, session = native_session(port, checkout, endpoint, relay_key, args.model, inference.output_tokens)
        save(root/'native-session.json', session)
        save(root/'turn-request.json', dict(task, provider=provider))
        cutoff = min(time.time()+relay_seconds, plan['until']) if diagnosis is not None else time.time()+relay_seconds
        start_capture(stack, root, checkout, env, inference, endpoint=endpoint, tokens=capture_tokens, attempts=attempts,
                      until=cutoff, model=args.model, client_key=relay_key)
        turn = ['bun', HERE/'rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}', session['sessionId'], root, str(turn_seconds)]
        if diagnosis is None or diagnosis['editable']:
            subprocess.run(turn, cwd=checkout, env=env, timeout=turn_seconds+6, check=True)
        else:
            snapshot = observe_diagnosis(root, checkout, env, policy, turn)
        plugin_status = policy('status', checkout)
        save(root/'plugin-status.json', plugin_status)
    if diagnosis is not None:
        settlement = settle_diagnosis(root, checkout, env, plugin, session['sessionId'], diagnosis, snapshot,
                                      managed=args.installed_background)
        if args.installed_background and settlement['complete']:
            settlement = witness_background(root, checkout, env, plugin, plan, profile, inference, diagnosis, settlement)
            if metric_plan is not None and settlement['proposal']:
                settlement['metric'] = judge_metric(root, checkout, env, plan, registration['scope'], metric_plan,
                                                    diagnosis['keys']['judge'], settlement)
    elif args.verify_delivery:
        settlement = dict(grade(checkout), file_changed=source.read_text() != STARTER)
        if args.desktop_effort is not None:
            transport = json.loads((root/'capture/transport.json').read_bytes())
            effort = [json.loads((root/'capture'/attempt['raw']['request_file']).read_bytes())
                      .get('output_config', {}).get('effort') for attempt in transport['attempts']]
            settlement['effort'] = effort
            settlement['effort_match'] = bool(effort) and all(level == args.desktop_effort for level in effort)
        save(root/'calibration-grade.json', settlement)
    transport = json.loads((root/'capture/transport.json').read_bytes())
    return dict(probe=str(root), attempts=len(transport['attempts']), stop=transport['stop'],
                bound_tickets=len(plugin_status['tickets']),
                native=json.loads((root/'native-turn.json').read_bytes()), settlement=settlement)


def continue_generation(args):
    root = args.output.resolve(strict=True)
    checkout = root/'checkout'
    freeze = json.loads((root/'preregistered.json').read_bytes())
    plan = json.loads((root/'pilot.json').read_bytes())['body']
    profile = json.loads((root/'profile.json').read_bytes())
    observed = json.loads((root/'settlement.json').read_bytes())
    feedback = json.loads((root/'feedback-import.json').read_bytes())
    if not observed['complete_evidence'] or observed['outcome'] is not False or not feedback['accepted'] or feedback['pending']:
        raise RuntimeError('the recorded failure has not been accepted from a complete native delivery')
    config = root/'home/.claude'
    plugin = Path(freeze['plugin']['installPath']).resolve(strict=True)
    if not plugin.is_relative_to(config):
        raise ValueError('expected the original isolated installation')
    native = args.app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'/(
        f'claude-sidecar-{platform.machine().replace("arm64", "aarch64")}-apple-darwin')
    if args.model != freeze['model'] or digest(native) != profile['build']:
        raise ValueError('generation must use the frozen model and original bundled CLI')
    inference = Inference(args, args.model, freeze)
    env = isolated_environment(config)
    generation = root/'generation'
    generation.mkdir(mode=0o700)
    # The stock executable recognizes the name claude-haha as CLI mode. The
    # worker rechecks its digest against the same binary used by the desktop.
    launcher = generation/'claude-haha'
    shutil.copy2(native, launcher)
    generation_seconds = plan['limits']['generation']['seconds']
    tokens = plan['limits']['generation']['tokens']
    endpoint = profile['route']
    client_key = secrets.token_hex(24)
    worker_env = dict(env, ANTHROPIC_API_KEY=client_key)
    learning = [sys.executable, '-I', plugin/'scripts/goal_policy_learning.py']
    with ExitStack() as stack:
        until = min(plan['until'], time.time()+generation_seconds+30)
        allowance = run_json([*learning, 'allow', checkout, '--seconds', str(generation_seconds),
                             '--tokens', str(tokens), '--attempts', '1', '--until', str(until)], checkout, env)
        save(generation/'allowance.json', allowance)
        capture = start_capture(stack, generation, checkout, env, inference, endpoint=endpoint,
                                tokens=tokens, attempts=1, until=time.time()+generation_seconds, model=args.model,
                                client_key=client_key)
        supervisor = run_json([sys.executable, '-B', HERE/'run_rsi_supervisor.py', checkout, root/'inbox',
                               '--package', plugin, '--dispatch', launcher, endpoint],
                              checkout, worker_env, timeout=generation_seconds+10)
        save(generation/'worker.json', supervisor)
    worker = supervisor['dispatched']
    if not worker:
        return dict(archive=str(generation), reason='no generation ticket was allocated')
    log = json.loads((capture/'transport.json').read_bytes())
    coverage = len(log['attempts']) == 1 and log['stop'] is None and not log['refusals']
    index = run_json([sys.executable, '-B', HERE/'rsi_messages_relay.py', 'index-proposal', capture, checkout,
                      generation/'worker.json', *(['--complete-coverage'] if coverage else [])], checkout, env)
    save(capture/'index.json', index)
    witness = run_json([sys.executable, '-B', HERE/'rsi_messages_receipt.py', capture/'index.json'], checkout, env)
    packet = signed(witness, root/'sealed/host.pem', capture, 'host', checkout, env)
    finished = run_json([*learning, 'finish', checkout, worker['ticket'], packet], checkout, env)
    save(generation/'finish.json', finished)
    proposal = finished.get('proposal')
    if proposal:
        lineage = run_json([sys.executable, '-I', plugin/'scripts/goal_policy_evidence.py', 'lineage',
                            plan['project'], proposal], checkout, env)
        save(generation/'lineage.json', lineage)
    return dict(archive=str(generation), ticket=worker['ticket'], proposal=proposal, complete_coverage=index['coverage'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('app', 'launcher', 'package'):
        parser.add_argument('--'+name, type=lambda path: Path(path).expanduser().resolve(strict=True), required=True)
    upstream = parser.add_mutually_exclusive_group(required=True)
    upstream.add_argument('--llama-server', type=lambda path: Path(path).expanduser().resolve(strict=True))
    upstream.add_argument('--cc-haha-provider', type=lambda path: Path(path).expanduser().resolve(strict=True))
    parser.add_argument('--weights', type=lambda path: Path(path).expanduser().resolve(strict=True))
    parser.add_argument('--output', type=lambda path: Path(path).expanduser().resolve(), required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--sha256')
    parser.add_argument('--context', type=int, default=49152)
    parser.add_argument('--seconds', type=int, default=180, help='original goal duration for this new entry')
    parser.add_argument('--desktop-attempts', type=int, help='physical Messages requests allowed for the new desktop role')
    parser.add_argument('--desktop-effort', choices=('low', 'medium', 'high'), help='freeze a native desktop effort level')
    parser.add_argument('--case', type=Path, help='authorized development case in capture_rsi_feedback.py format')
    parser.add_argument('--program', type=Path, help='authorized starting bytes for the CLI diagnosis')
    parser.add_argument('--pilot-schedule', type=Path, help='freeze additional pilot positions before A is submitted')
    parser.add_argument('--pilot-fixtures', type=lambda path: Path(path).resolve(strict=True),
                        help='private judge fixture manifest committed alongside the pilot schedule')
    parser.add_argument('--sealed-input', action='append', default=[], type=lambda path: Path(path).resolve(strict=True),
                        help='another file or directory to hide from the native pilot worker (repeatable)')
    parser.add_argument('--continue-generation', action='store_true', help='dispatch the frozen P0 position from --output')
    parser.add_argument('--installed-background', action='store_true',
                        help='witness installed background learning from the new desktop run')
    parser.add_argument('--edit-delivery', action='store_true',
                        help='allow repairing cli.py and observe only the final saved delivery')
    parser.add_argument('--metric-fixtures', type=lambda path: Path(path).resolve(strict=True),
                        help='private independent controls for a new development check')
    parser.add_argument('--follow-up-case', type=lambda path: Path(path).resolve(strict=True),
                        help='reserve a separate measured failure after metric adoption')
    parser.add_argument('--continue-metric-feedback', action='store_true',
                        help='observe the reserved development failure using the adopted check')
    parser.add_argument('--verify-delivery', action='store_true', help='deliver the previously exposed CLI calibration task')
    args = parser.parse_args()
    if bool(args.llama_server) != bool(args.weights) or args.sha256 and args.weights is None:
        parser.error('local inference requires --llama-server and --weights')
    if args.seconds <= 40:
        parser.error('--seconds must leave time for both the observed turn and capture shutdown')
    if args.desktop_attempts is not None and args.desktop_attempts < 1:
        parser.error('--desktop-attempts must be positive')
    if (args.case is None) != (args.program is None):
        parser.error('--case and --program must be supplied together')
    if args.verify_delivery and (args.case or args.continue_generation):
        parser.error('--verify-delivery uses the exposed calibration task')
    if args.pilot_schedule is not None and (args.case is None or args.continue_generation):
        parser.error('--pilot-schedule belongs to the initial signed A run')
    if args.pilot_fixtures is not None and args.pilot_schedule is None:
        parser.error('--pilot-fixtures requires an initial pilot schedule')
    if args.sealed_input and args.case is None:
        parser.error('--sealed-input requires a signed diagnosis')
    if args.installed_background and (args.case is None or args.continue_generation):
        parser.error('--installed-background requires a new signed diagnosis')
    if args.edit_delivery and not args.installed_background:
        parser.error('--edit-delivery requires a new signed run with installed background learning')
    if args.desktop_effort is not None and not (args.verify_delivery or args.case and not args.continue_generation):
        parser.error('--desktop-effort requires a desktop delivery')
    if args.metric_fixtures is not None and (not args.installed_background
            or not json.loads(args.case.read_bytes()).get('development_metrics')):
        parser.error('--metric-fixtures requires installed background learning and signed public observations')
    if args.follow_up_case is not None and args.metric_fixtures is None:
        parser.error('--follow-up-case must be reserved alongside the new metric plan')
    if args.continue_metric_feedback:
        if not args.case or args.continue_generation or args.installed_background:
            parser.error('--continue-metric-feedback opens the already-reserved case in the existing installation')
        result = continue_metric_feedback(args)
    else:
        result = continue_generation(args) if args.continue_generation else probe(args)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
