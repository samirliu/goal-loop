#!/usr/bin/env python3
"""Run a self-authored task once on the installed cc-haha desktop and grade its files."""
import argparse
from collections import Counter
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import evaluate_delivery as ev
from delivery_metrics import final_check_to_gate
import rsi_desktop_route_probe as desktop
import trial_route

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = 'goal-loop-host@goal-loop'
MODEL = trial_route.model()


def python_json(script, *args, env=None):
    return json.loads(subprocess.check_output([sys.executable, '-BI', script, *args], env=env))


def fingerprint(directory):
    return python_json(directory/'scripts/goal_install.py', 'fingerprint')['sha256']


def register_experiment(out, project, prompt, objective, build):
    request_hash = hashlib.sha256(prompt.encode()).hexdigest()
    identity = dict(project=str(project), work_ref=objective, request_sha256=request_hash)
    original = out/'commission.json'
    ev.save(original, dict(identity, prompt=prompt, verdict='experiment', created_by='cc-haha live task evaluator'))
    review = out/'origin-review.json'
    ev.save(review, dict(identity, task='live-task', build_sha256=build, verdict='experiment',
                         reason='Self-authored test submitted through the native desktop.',
                         source=original.name, source_sha256=ev.sha(original)))
    task = out/'assignment.json'
    ev.save(task, dict(id='live-task', project=str(project), work_ref=objective, task_family='experiment',
                       deadline_mode='unlimited', acceptance=['Original gate and the frozen independent grade.py'],
                       origin_review=dict(path=review.name, sha256=ev.sha(review))))
    window, request = out/'window.json', out/'prompt.txt'
    ev.save(window, dict(release_window=dict(build_sha256=build, admissions=[]), runs=[]))
    request.write_text(prompt+'\n')
    ev.assign_release_task(window, task, request, out/'intake')


def ordinary_permissions(plugin, project):
    """Allow the controller's project-bound operations while leaving other shell calls interactive."""
    rules = []
    operations = {
        'goal_host.py': {'enter': ['', ' --context', ' --context --brief', ' --context --auto'],
                         'prepare-review': [' *'], 'ready': [' *']},
        'goal_context.py': {'show': ['', ' --brief', ' --auto', ' --auto --brief'],
                         'verify': [' *'], 'receipt': [''], 'run': [' * stamp', ' * stamp --auto'],
                            'submit': [' * stamp', ' * stamp --auto', ' * deliver --review-note *',
                                       ' * deliver --auto --review-note *', ' * close --input -',
                                       ' * close --auto --input -']}}
    for python in dict.fromkeys([sys.executable, str(Path(sys.executable).resolve()), 'python3']):
        for script, commands in operations.items():
            for operation, suffixes in commands.items():
                start = shlex.join([python, '-I', str(plugin/'scripts'/script), operation, str(project)])
                rules.extend(f'Bash({start}{suffix})' for suffix in suffixes)
    for script, options in [('goal_gate.sh', ['--digest', '--verify', '--check']), ('goal_audit.sh', ['']),
                            ('goal_ctl.sh', ['context', 'status', 'stamp'])]:
        for option in options:
            argv = ['bash', str(plugin/'scripts'/script), *([option] if option else []), '--project', str(project)]
            rules.append(f'Bash({shlex.join(argv)})')
    for filename in ('goal.md', 'work-plan.md'):
        rules.extend(f'{tool}(./.goal/{filename})' for tool in ('Edit', 'Write'))
    return rules


def status_permissions(plugin, project):
    interpreters = dict.fromkeys([sys.executable, str(Path(sys.executable).resolve()), 'python3'])
    return ['Bash('+shlex.join([python, '-I', str(plugin/'scripts/goal_commands.py'),
                                'status', '--project', str(project)])+')' for python in interpreters]


def isolated_provider(provider, model, review_model=None):
    """Pin the test roles in a copy. The user's provider can map reviewers elsewhere."""
    roles = {'main', 'haiku', 'sonnet', 'opus', 'fable', *provider.get('models', {})}
    models = dict.fromkeys(sorted(roles), model)
    if review_model:
        if review_model not in provider['models'].values():
            raise ValueError('review model unavailable from selected provider')
        models.update(sonnet=review_model, opus=review_model)
    return dict(provider, models=models)


selected_provider = trial_route.selected_provider


def provider_environment(config, profile, app, model, review_model=None, *, reference=None):
    config.mkdir(parents=True)
    (config/'cc-haha').mkdir()
    env = desktop.isolated_environment(config)
    registry = ev.read(profile/'cc-haha/providers.json')
    provider = isolated_provider(selected_provider(registry,model,reference), model, review_model)
    if provider.get('apiFormat') != 'anthropic' or provider.get('authStrategy') not in ('auth_token', 'api_key'):
        raise ValueError('this driver needs an Anthropic-compatible cc-haha provider')
    pid = provider['id']
    ev.save(config/'cc-haha/providers.json', dict(registry, providers=[provider], activeId=pid, providerOrder=[pid]))
    model_env = {'ANTHROPIC_MODEL': model, 'ANTHROPIC_BASE_URL': provider['baseUrl'],
                 'ANTHROPIC_API_KEY': '', 'ANTHROPIC_AUTH_TOKEN': ''}
    key = 'ANTHROPIC_API_KEY' if provider['authStrategy'] == 'api_key' else 'ANTHROPIC_AUTH_TOKEN'
    model_env[key] = provider['apiKey']
    for role in ('haiku', 'sonnet', 'opus', 'fable'):
        model_env['ANTHROPIC_DEFAULT_'+role.upper()+'_MODEL'] = provider['models'].get(role, model)
    ev.save(config/'cc-haha/settings.json', dict(providerEnvOwner=pid, env=model_env))
    env.update(model_env)
    binaries = app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'
    sidecar = binaries/('claude-sidecar-'+platform.machine().replace('arm64', 'aarch64')+'-apple-darwin')
    return env, binaries, sidecar, pid


def remove_private_provider(out):
    """Retire generated credentials and cc-haha's numbered migration copies."""
    folder = out/'home/.claude/cc-haha'
    if out.absolute() != out.resolve() or folder.resolve() != folder:
        raise ValueError('refuse redirected private provider directory')
    for name in ('providers.json','settings.json'):
        (folder/name).unlink(missing_ok=True)
    for path in folder.glob('*.json.bak-before-migration-*'):
        if re.fullmatch(r'(providers|settings)\.json\.bak-before-migration-[0-9]+-[0-9a-f]+', path.name):
            if path.is_symlink() or path.is_file():
                path.unlink(missing_ok=True)


def verify_provider(route, pid, env):
    if route and (pid != route['provider'] or
                  hashlib.sha256(env['ANTHROPIC_BASE_URL'].encode()).hexdigest() != route['endpoint_sha256']):
        raise ValueError('trial provider changed before launch')


def stage(case, out, profile, app, model, *, ordinary=False, await_permissions=False, review_model=None,
          commission=None, mapped_shell=False):
    if await_permissions and not ordinary:
        raise ValueError('awaiting operator permissions requires ordinary entry')
    project, config = out/'project', out/'home/.claude'
    shutil.copytree(case/'project', project)
    route = trial_route.binding(model, profile)
    env, binaries, sidecar, pid = provider_environment(
        config, profile, app, model, review_model, reference=route['provider'] if route else None)
    verify_provider(route, pid, env)
    package = out/'package'
    build = fingerprint(ROOT)
    python_json(ROOT/'scripts/goal_install.py', 'plugin', '--output', str(package))
    task = ev.read(case/'task.json')
    if commission is not None:
        if not ordinary or commission['build'] != build:
            raise ValueError('campaign requires the frozen ordinary runtime')
        # A fixture provides input bytes and the independent rubric, never
        # instructions or permission to approve a different commission.
        task['objective'] = commission['objective']
    settings = config/'settings.json'
    for command in (['marketplace', 'add', str(package)], ['install', PLUGIN]):
        step = subprocess.run([sidecar, 'cli', '--app-root', binaries, 'plugin', *command],
                              cwd=project, env=env, capture_output=True, text=True)
        if step.returncode:
            raise RuntimeError(f'plugin {command[0]} failed: {step.stderr[-1000:]}')
    registration, = ev.read(config/'plugins/installed_plugins.json')['plugins'][PLUGIN]
    installed = Path(registration['installPath']).resolve()
    if not installed.is_relative_to(config) or not build == fingerprint(package) == fingerprint(installed):
        raise ValueError('source, package and registered cc-haha installation differ')
    python_json(installed/'scripts/goal_install.py', 'doctor', env=env)
    settings_value = ev.read(settings) if settings.exists() else {}
    allow = []
    for path in (installed, package):
        allow += status_permissions(path, project)
        allow += (ordinary_permissions(path, project) if ordinary else
                  ev.registered_check_permissions(path, project, len(task['checks']))['allow'])
    for check in task['checks']:
        if check['argv'][0] == 'PYTHON':
            check['argv'][0] = sys.executable
        argv = [str(Path(check['argv'][0]).resolve(strict=True)), *check['argv'][1:]]
        allow.append(f'Bash({shlex.join(argv)})')
        if ordinary and check['argv'][0] == sys.executable:
            for interpreter in ('python3', sys.executable):
                allow.append(f'Bash({shlex.join([interpreter, *argv[1:]])})')
    settings_value['permissions'] = dict(defaultMode='acceptEdits', allow=sorted(set(allow)))
    if commission and commission.get('snapshot'):
        settings_value['permissions']['deny'] = ['ScheduledTask']
    ev.save(settings, settings_value)
    if mapped_shell:
        if not ordinary:
            raise ValueError('mapped shell is for an ordinary controller')
        commands = []
        for check in task['checks']:
            command = shlex.join(['python3', *check['argv'][1:]])
            if check['argv'][0] == sys.executable and command in task['objective']:
                commands.append(command)
        ev.save(config/'goal-loop-shell.json', dict(version=1, mode='mapped', project=str(project), commands=commands,
                                                    project_writes_only=True,
                                                    project_reads_only=bool(os.environ.get('GOAL_DEVELOPMENT_SCOPE')
                                                                            or os.environ.get('GOAL_FIELD_SCOPE')
                                                                            or commission and commission.get('snapshot'))))
    (out/'intake').mkdir()
    ev.save(config/'goal-loop-release-intake.json', dict(version=1, intake=str(out/'intake')))
    ev.save(out/'authorization.json', task)
    if not ordinary:
        ev.save(out/'authorization-proof.json', python_json(installed/'scripts/goal_delivery.py', 'authorize',
                                                           str(project), str(out/'authorization.json'), env=env))
    prompt = '/goal-loop-host:goal-loop ' + task['objective']
    ev.save(out/'turn-request.json', dict(prompt=prompt, model=model, provider=pid, permissions='native',
             awaitPermissions=await_permissions, haltOnPlanLimit=True,
             cwd=str(project), pluginCheck=dict(python=sys.executable, source=str(ROOT), marketplace=str(package),
                                                installed=str(installed), expected=build)))
    shutil.copyfile(case/'grade.py', out/'grade.py')
    protected = sorted({project/name for check in task['checks'] for name in check['inputs']})
    frozen = dict(source='experiment', model=model, build=build, package=str(package), installed=str(installed),
                  initial_files=ev.tree(project), protected={str(p):ev.sha(p) for p in protected},
                  grader=ev.sha(out/'grade.py'), authorization=ev.sha(out/'authorization.json'),
                  devtools={p.name: ev.sha(p) for p in (Path(__file__), ROOT/'devtools/rsi_desktop_turn.ts',
                                                        ROOT/'devtools/delivery_metrics.py',
                                                        ROOT/'devtools/trial_route.py')},
                  prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), files=task['files'])
    if route:
        frozen['trial_route'] = route
    if commission is not None:
        frozen['commission'] = commission
    if review_model:
        frozen['review_model'] = review_model
    if ordinary:
        frozen['entry_mode'] = 'ordinary'
        frozen['shell'] = 'mapped' if mapped_shell else 'interactive'
    if await_permissions:
        (out/'operator-replies').mkdir(mode=0o700)
        frozen['await_permissions'] = True
    ev.save(out/'freeze.json', frozen)
    register_experiment(out, project, prompt, task['objective'], build)
    return project, config, env, binaries, sidecar, frozen


def field_preflight(policy, project, installed, case, out, *, station=None):
    """Test the effective Seatbelt profile before spending a native submission."""
    probe = """
from pathlib import Path
import sys, tempfile
project, installed, package, work, grader, original = map(Path, sys.argv[1:])
for path in (project, installed, package):
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError('unreachable runtime')
with tempfile.TemporaryFile(dir=project) as check:
    check.write(b'field')
for op in (lambda: list(work.iterdir()), grader.read_bytes, original.read_bytes):
    try:
        op()
    except PermissionError:
        continue
    raise ValueError('exposed private area')
"""
    result = subprocess.run(['/usr/bin/sandbox-exec', '-p', policy, sys.executable, '-BI', '-c', probe,
                             project, installed, out/'package', station or out.parent, out/'grade.py', case/'grade.py'],
                            cwd=project, capture_output=True)
    if result.returncode:
        raise ValueError('independent field sandbox failed preflight')


def run_turn(case, out, state, *, cancelled=None, on_session=None, private=()):
    project, config, env, binaries, sidecar, frozen = state
    # The desktop may refresh its shell launcher. Its HOME and all receipts belong to this session.
    protected = [ROOT, case, out/'package', Path(frozen['installed'])]
    literals = [*frozen['protected'], out/'grade.py', out/'freeze.json', out/'authorization.json',
                Path.home()/'.local/bin/claude-haha']
    def restrict(operation, predicate, paths):
        return '(deny '+operation+' '+' '.join('('+predicate+' '+json.dumps(str(p))+')' for p in paths)+') '
    policy = ('(version 1) (allow default) '+restrict('file-write*', 'subpath', protected)
              + restrict('file-write*', 'literal', literals) + restrict('file-read*', 'subpath', [case])
              + restrict('file-read*', 'literal', [out/'grade.py', ROOT/'devtools/business_panel.py',
                                                   ROOT/'tests/test_business_panel.py']))
    if private:
        policy += restrict('file-read*', 'subpath', private) + restrict('file-write*', 'subpath', private)
        # Permit the client to lstat its exact owner-only Unix socket.
        # Registration, prompts and staged results remain unreadable.
        if on_session:
            policy += '(allow file-read-metadata ' + ''.join(
                '(literal '+json.dumps(str(path))+')'
                for base in private for path in (base,base/'driver',base/'driver/channel')) + ') '
    if scope := os.environ.get('GOAL_DEVELOPMENT_SCOPE'):
        work = Path(scope).resolve(strict=True)
        if (work != out.parent or case != work/'development' or out != work/'run'
                or work.is_relative_to(ROOT) or not frozen.get('shell') == 'mapped'):
            raise ValueError('invalid independent development scope')
        # The untrusted project gets a copy of the public inputs. The fixed
        # parent, the decision, the private tests and sibling runs stay outside.
        hidden = [ROOT, *[p for p in work.iterdir() if p != out],
                  *[p for p in work.parent.iterdir() if p != work],
                  *[Path(p).resolve(strict=True) for p in json.loads(os.environ.get('GOAL_BLIND_INPUTS','[]'))]]
        policy += restrict('file-read*', 'subpath', hidden)
        if os.environ.get('GOAL_IMPROVEMENT_CONTROL'):
            policy += restrict('file-write*', 'subpath', [work.parent])
        policy += restrict('file-write*', 'subpath', [*hidden,work, Path.home()])
        policy += '(allow file-write* (subpath '+json.dumps(str(out))+')) '
        policy += restrict('file-write*', 'subpath', protected)
        policy += restrict('file-write*', 'literal', literals)
    if scope := os.environ.get('GOAL_FIELD_SCOPE'):
        work = Path(scope).resolve(strict=True)
        if (out.parent != work or not frozen.get('shell') == 'mapped'
                or work.is_relative_to(ROOT) or case.is_relative_to(out)
                or frozen.get('entry_mode') != 'ordinary' or os.environ.get('GOAL_DEVELOPMENT_SCOPE')):
            raise ValueError('invalid independent field scope')
        # The broker runs a verified data-only build. Only the single task's
        # fresh profile, project and receipts are visible from this experiment.
        policy += restrict('file-read*', 'subpath', [work,ROOT,case.parent])
        policy += restrict('file-write*', 'subpath', [work,ROOT,case.parent,Path.home()])
        # realpath() must lstat the exact parent. This permits neither
        # directory enumeration nor access to another trial's receipts.
        policy += '(allow file-read-metadata (literal '+json.dumps(str(work))+')) '
        policy += '(allow file-read* file-write* (subpath '+json.dumps(str(out))+')) '
        policy += restrict('file-read*','literal',[out/'grade.py'])
        policy += restrict('file-write*', 'subpath', protected)
        policy += restrict('file-write*', 'literal', literals + [out/'turn-request.json',config/'settings.json',
                           config/'goal-loop-shell.json',out/'native-ws.jsonl',out/'session.json',out/'result.json'])
    if os.environ.get('GOAL_IMPROVEMENT_CONTROL'):
        policy += restrict('file-write*', 'literal', [out/'interrupt.json', out/'cancelled.json',
                                                       out/'.result.pending', out/'result.json'])
    station = None
    if control := os.environ.get('GOAL_CAMPAIGN_CONTROL'):
        root = Path(control).resolve(strict=True)
        if out.parent != root/'work':
            raise ValueError('unexpected campaign workspace')
        policy += restrict('file-write*', 'subpath', [root/'builds', root/'snapshots'])
        if frozen.get('commission', {}).get('snapshot'):
            station = Path(os.environ['GOAL_CAMPAIGN_PROJECT']).resolve(strict=True)
            private = [root.parent/'authorizations', root.parent/'evaluations', root.parent/'bindings',
                       root/'snapshots', station]
            policy += restrict('file-write*', 'subpath', private)
            policy += restrict('file-read*', 'subpath', private)
            policy += restrict('file-write*', 'literal', [out/'turn-request.json', out/'batch-boundary.json',
                               out/'native-ws.jsonl',
                               config/'goal-loop-shell.json',config/'settings.json'])
        policy += restrict('file-write*', 'literal', [root/name for name in (
            'history.sqlite','history.sqlite-journal','history.sqlite-wal','history.sqlite-shm',
            'owner.lock','active.json')]+[out/'result.json',out/'session.json',out/'interrupt.json',
                                          out/'cancelled.json',out/'.result.pending',out.with_suffix('.owner'),
                                          out.with_suffix('.request.json')])
    ordinary = frozen.get('entry_mode') == 'ordinary'
    if (case.parent.parent/'plan.json').is_file() and case.parent.name == 'cases':
        policy += restrict('file-read*', 'subpath', [ROOT/'devtools/live_cases', case.parent])
        policy += restrict('file-write*', 'subpath', [case.parent])
        policy += restrict('file-write*', 'literal', [case.parent.parent/'plan.json'])
    if ordinary or case.parent.name == 'cases':
        policy += restrict('file-read*', 'subpath', [ROOT/'devtools'])
        # Other parallel cases and their private graders are outside this commission.
        others = [p for p in case.parent.iterdir() if p != case and (p/'task.json').is_file()]
        others += [p for p in out.parent.iterdir() if p != out and (p/'freeze.json').is_file()]
        if others:
            policy += restrict('file-read*', 'subpath', others) + restrict('file-write*', 'subpath', others)
    if frozen.get('await_permissions'):
        policy += restrict('file-write*', 'subpath', [out/'operator-replies'])
        policy += restrict('file-write*', 'literal', [out/name for name in (
            'native-ws.jsonl','interventions.jsonl','session.json','turn-request.json','pending-request.json')])
    try:
        if os.environ.get('GOAL_FIELD_SCOPE'):
            field_preflight(policy, project, Path(frozen['installed']), case, out)
        if station is not None:
            from devtools.autonomy.continuous import batch_boundary
            if 'ScheduledTask' not in ev.read(config/'settings.json')['permissions'].get('deny', []):
                raise ValueError('batch worker must not control scheduling')
            field_preflight(policy, project, Path(frozen['installed']), case, out, station=station)
            save_result(out, batch_boundary(frozen['commission']), 'batch-boundary.json')
        return native_turn(out, state, policy, cancelled=cancelled, on_session=on_session)
    finally:
        remove_private_provider(out)


def session_permission_mode(frozen):
    # A read-only worker has no operator to grant additional access. Return
    # the host's denial to that worker so it can correct a mistyped input.
    return 'dontAsk' if frozen.get('plain_worker') and frozen.get('read_only') else 'acceptEdits'


def native_turn(out, state, policy, *, cancelled=None, on_session=None):
    """Run either an ordinary controller or an isolated, explicitly scoped native worker."""
    project, config, env, binaries, sidecar, frozen = state
    port = desktop.unused_port()
    command = ['/usr/bin/sandbox-exec', '-p', policy, sidecar, 'server', '--app-root', binaries,
               '--host', '127.0.0.1', '--port', str(port)]
    turn = ev.read(out/'turn-request.json')
    with desktop.run_service(command, project, env, out/'sidecar.log') as server:
        desktop.wait_ready(server, lambda: desktop.rpc(port, '/health')[0] == 200, 30)
        if not frozen.get('plain_worker') and not fingerprint(ROOT) == frozen['build'] == fingerprint(Path(frozen['installed'])) == fingerprint(out/'package'):
            raise ValueError('plugin changed before submission; start a new attempt')
        status, session = desktop.rpc(port, '/api/sessions', 'POST', dict(workDir=str(project),
            agentProfile='standard', permissionMode=session_permission_mode(frozen), launchProviderId=turn['provider'],
            providerId=turn['provider'], modelId=turn['model']))
        if status != 201:
            raise RuntimeError(f'cc-haha session creation failed ({status})')
        sid = session['sessionId']
        ev.save(out/'session.json', dict(session=sid, started=time.time(), port=port, build=frozen['build']))
        if cancelled and cancelled():
            ev.save(out/'interrupt.json', dict(session=sid, at=time.time()))
            return sid
        receipt = project/'.goal/evidence/host/desktop-delivery.json'
        member_file = config/'cc-haha/session-collaboration/state.json'
        with (out/'driver.log').open('wb') as log:
            driver = subprocess.Popen(['bun', ROOT/'devtools/rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}',
                                       sid, out, 'unlimited'], cwd=project, env=env, stdout=log, stderr=log)
            cursor = 0
            outstanding = {}
            last_pending = None
            try:
                while server.poll() is None:
                    if on_session:
                        on_session(sid)
                    if cancelled and cancelled():
                        ev.save(out/'interrupt.json', dict(session=sid, at=time.time()))
                        break
                    try:
                        core = ev.read(receipt)['payload'].get('state') if receipt.exists() else None
                        member = ev.read(member_file)['members'].get(sid, {}).get('state') if member_file.exists() else None
                    except (FileNotFoundError, ValueError):
                        time.sleep(.25)
                        continue
                    if core == 'completed' or member in ('failed', 'stopped', 'error'):
                        break
                    ws = out/'native-ws.jsonl'
                    if ws.exists():
                        with ws.open('rb') as stream:
                            stream.seek(cursor)
                            for line in stream:
                                if not line.endswith(b'\n'):
                                    break
                                cursor = stream.tell()
                                update_pending(outstanding, json.loads(line))
                    if outstanding and member == 'blocked':
                        request_id = next(iter(outstanding))
                        if request_id != last_pending:
                            ev.save(out/'pending-request.json', outstanding[request_id])
                            last_pending = request_id
                        if not frozen.get('await_permissions'):
                            break
                    if driver.poll() is not None:
                        returned = ev.read(out/'native-turn.json') if (out/'native-turn.json').exists() else {}
                        if failed_native_turn(returned, sid) or not returned.get('sawTerminal') or (member == 'completed' and
                                core in (None, 'needs-resume', 'blocked', 'review-required', 'expired')):
                            break
                    time.sleep(.4)
            finally:
                try:
                    driver.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        driver.terminate()
                    driver.wait()
    return sid


def failed_native_turn(turn, session):
    """The native driver saw an error followed by completion on this task's socket."""
    return (turn.get('session') == session and turn.get('taskSent') is True
            and turn.get('sawTerminal') is True and turn.get('reason') == 'native-error-complete')


def plan_hold(turn, session, events):
    """Only corroborate a stop. A retry can never authorize a fresh request."""
    return (turn.get('session') == session and turn.get('taskSent') is True
            and turn.get('sawTerminal') is False and turn.get('reason') == 'native-quota-hold'
            and any(event.get('type') == 'api_retry' and event.get('errorStatus') == 429
                    and event.get('errorType') == 'rate_limit'
                    and isinstance(event.get('errorMessage'), str)
                    and re.search(r'Token Plan\s*用量上限.*\(2056\)\s*$', event['errorMessage'])
                    for event in events))


def provider_failure(text):
    """A hard spending limit takes precedence over an HTTP overload status."""
    if re.search(r'(?i)insufficient_quota|quota exceeded|usage limit|balance is too low|'
                 r'用量上限|额度(?:已)?(?:耗尽|用尽)|余额不足', text):
        return 'quota'
    if re.search(r'(?i)unsupported model|model (?:is )?not (?:found|supported)|model_not_found', text):
        return 'unsupported'
    if re.search(r'(?i)\b(?:429|503|529)\b|temporarily overloaded|rate_limit_error', text):
        return 'transient'
    return 'unknown'


def native_failure(events):
    # Only the host's terminal error can authorize another billed attempt.
    # A reply, tool output, internal retry or transcript identifier cannot.
    return provider_failure(' '.join(str(e.get(field, '')) for e in events if e.get('type') == 'error'
                                     for field in ('code', 'message', 'errorStatus', 'errorMessage')))


def journal(path):
    if not path.exists():
        return []
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.endswith('\n') and line.strip()]


def update_pending(outstanding, row):
    event = row['event']
    kind = event['type']
    if row['direction'] == 'received' and kind in ('permission_request', 'computer_use_permission_request'):
        outstanding[event['requestId']] = row
    elif row['direction'] == 'sent' and kind in ('permission_response', 'computer_use_permission_response'):
        outstanding.pop(event['requestId'], None)
    elif row['direction'] == 'received' and kind == 'tool_result' and outstanding:
        # The child result includes a parent prefix; its permission carries the local call ID.
        call = (event.get('toolUseId') or '').split('/')[-1]
        for key, request in list(outstanding.items()):
            if call and (request['event'].get('toolUseId') or '').split('/')[-1] == call:
                del outstanding[key]


def interaction(events, out):
    requests = {r['event']['requestId']: r['event'] for r in events if r['direction']=='received'
                and r['event']['type'] in ('permission_request','computer_use_permission_request')}
    sent = [r['event'] for r in events if r['direction']=='sent']
    external = journal(out/'interventions.jsonl')
    responses = {v['requestId'] for v in sent + external if v.get('type') in
                 ('permission_response','computer_use_permission_response')}
    if not responses.issubset(requests):
        raise ValueError('an intervention has no corresponding native permission request')
    followups = max(0, sum(v['type']=='user_message' for v in sent)-1)
    extra = sum(v.get('type') not in ('permission_response','computer_use_permission_response') for v in external)
    pending = {}
    for row in events:
        update_pending(pending, row)
    return dict(permission_requests=len(requests), permission_responses=len(responses),
                pending_permissions=[dict(id=k, tool=requests[k].get('toolName')) for k in pending if k not in responses],
                extra_interventions=len(responses)+followups+extra)


def queue_permission(out, sid, request_id, decision):
    """Publish one external decision for the live driver, which owns the session socket."""
    frozen = ev.read(out/'freeze.json')
    if (frozen.get('entry_mode') != 'ordinary' or not frozen.get('await_permissions')
            or ev.read(out/'session.json')['session'] != sid or (out/'observation-ended.json').exists()
            or (out/'native-turn.json').exists()):
        raise ValueError('expected a live ordinary session with --await-permissions')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id) or decision not in ('grant','deny'):
        raise ValueError('invalid permission decision')
    events = journal(out/'native-ws.jsonl')
    if not any(r['direction']=='received' and r['event'].get('type')=='connected'
               and r['event'].get('sessionId')==sid for r in events):
        raise ValueError('session connection is not witnessed')
    if not any(q['id']==request_id for q in interaction(events,out)['pending_permissions']):
        raise ValueError('unknown or already answered native permission request')
    folder = out/'operator-replies'
    fd, tmp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(dict(session=sid,requestId=request_id,decision=decision),stream)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp,folder/(request_id+'.json'))
        except FileExistsError as exc:
            raise ValueError('decision already queued for this request') from exc
    finally:
        os.unlink(tmp)


def after_registered_pass(events, terminal_at, group_calls, report_pass):
    """Measure work between the first successful full check and native settlement."""
    calls, returns = {}, {}
    errors = set()
    first = None
    for index, row in enumerate(events):
        if row['direction'] != 'received' or (terminal_at is not None and row['at'] > terminal_at):
            continue
        event = row['event']
        call = event.get('toolUseId')
        if not call:
            continue
        if event['type'] == 'tool_use_complete':
            calls.setdefault(call, index)
        elif event['type'] == 'tool_result':
            returns.setdefault(call, index)
            if event.get('isError') is True:
                errors.add(call)
            if first is None and call in group_calls and event.get('isError') is False:
                output = event.get('content')
                if isinstance(output, str) and report_pass(dict(result=0, stdout=output)):
                    first = index, row['at'], call
    if first is None:
        return None
    index, at, call = first
    subsequent = {key for key, seen in calls.items() if seen > index and key != call}
    result_only = {key for key, seen in returns.items() if seen > index and key not in calls}
    return dict(at=at, tool_use_id=call, later_tools=len(subsequent),
                later_tool_errors=len(subsequent & errors), later_results_without_call=len(result_only),
                later_errors_without_call=len(result_only & errors),
                seconds_to_terminal=round(terminal_at-at, 2) if terminal_at is not None else None)


def review_repair_intervals(transcript, attempts, project, files, timestamp):
    """Parent-tool distance from a bound adverse review to a successful native deliverable edit."""
    blocked, passed = {}, {}
    for attempt in attempts:
        result = attempt.get('review_result') or {}
        if any(row['verdict'] != 'PASS' for row in result.get('coverage', [])) or result.get('ambiguities'):
            blocked[attempt['call_id']] = attempt
        elif result.get('coverage') and all(row['verdict'] == 'PASS' for row in result['coverage']):
            passed[attempt['call_id']] = attempt
    if not blocked:
        return []
    targets = {(project/name).resolve() for name in files}
    intervals, open_reviews, edits, seen = [], [], {}, set()
    awaiting_review = []
    calls = 0
    with transcript.open() as stream:
        for line in stream:
            if not line.endswith('\n'):
                continue
            row = json.loads(line)
            if row.get('isSidechain'):
                continue
            content = (row.get('message') or {}).get('content')
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if row.get('type') == 'assistant' and block.get('type') == 'tool_use' and block['id'] not in seen:
                    seen.add(block['id'])
                    calls += 1
                    target = block.get('input', {}).get('file_path')
                    if (open_reviews and block.get('name') in ('Write', 'Edit', 'MultiEdit') and isinstance(target, str)
                            and (project/target).resolve() in targets):
                        edits[block['id']] = (list(open_reviews), calls)
                if row.get('type') != 'user' or block.get('type') != 'tool_result':
                    continue
                key = block.get('tool_use_id')
                if key in blocked:
                    adverse = blocked.pop(key)
                    entry = dict(review=adverse['id'], calls_to_edit=None, seconds_to_edit=None,
                                 calls_to_passing_review=None, seconds_to_passing_review=None)
                    intervals.append(entry)
                    start = timestamp(row['timestamp'])
                    open_reviews.append((entry, calls, start))
                    awaiting_review.append((adverse, entry, calls, start))
                if key in passed:
                    later = passed[key]
                    covered = {r['requirement'] for r in later['review_result']['coverage']}
                    for item in awaiting_review.copy():
                        adverse, entry, first_call, start = item
                        old, new = adverse['review'], later['review']
                        required = {r['requirement'] for r in adverse['review_result']['coverage'] if r['verdict'] != 'PASS'}
                        if not required:
                            required = {r['requirement'] for r in adverse['review_result']['coverage']}
                        if (required and old['contract'] == new['contract']
                                and all(any(phrase in quote for quote in covered) for phrase in required) and
                                any(old.get(k) != new.get(k) for k in ('artifact', 'process_basis'))):
                            entry.update(calls_to_passing_review=calls-first_call,
                                         seconds_to_passing_review=round(timestamp(row['timestamp'])-start, 2))
                            awaiting_review.remove(item)
                            pending_edit = (entry, first_call, start)
                            if pending_edit in open_reviews:
                                open_reviews.remove(pending_edit)
                if key in edits and not block.get('is_error'):
                    waiting, at_call = edits.pop(key)
                    for item in waiting:
                        if item in open_reviews:
                            entry, start, at = item
                            entry.update(calls_to_edit=at_call-start, seconds_to_edit=round(timestamp(row['timestamp'])-at, 2))
                            open_reviews.remove(item)
    # A missing native return has no measurable start, even when a ledger entry exists.
    intervals.extend(dict(review=a['id'], calls_to_edit=None, seconds_to_edit=None,
                          calls_to_passing_review=None, seconds_to_passing_review=None) for a in blocked.values())
    return intervals


def score_experiment(out, admission, result):
    """Score only a task that was registered before the native submission."""
    window = ev.read(out/'window.json')
    terminal = result['terminal']
    identity = dict(run=result['submission'], build_sha256=result['build'], request_sha256=admission['request_sha256'])
    outcome = dict(identity, interventions=result['extra_interventions'])
    if terminal:
        outcome.update(native_receipt=terminal['native_receipt'], terminal_at=terminal['terminal_at'])
        if terminal.get('artifact'):
            artifact = terminal['artifact']
            outcome.update(delivered=True, completion_claimed=True, artifact=artifact)
            if result['graded_delivery_bytes']:
                acceptance = out/'acceptance.json'
                ev.save(acceptance, dict(identity, artifact=artifact, passed=result['independent_pass'],
                                         evidence_sha256=ev.sha(out/'independent-result.json')))
                outcome.update(accepted_artifact=artifact, acceptance_receipt=str(acceptance))
        elif terminal.get('status') == 'interrupted':
            outcome['delivered'] = False
    window['runs'] = [outcome]
    window['release_window']['native_scope'] = dict(transcripts=[result['transcript']], projects=[str(out/'project')],
        started_at=ev.read(out/'session.json')['started'], observed_through=time.time())
    scored = out/'scored-window.json'
    ev.save(scored, window)
    ev.save(out/'score.json', python_json(ROOT/'devtools/evaluate_delivery.py', 'loop-score', str(scored),
                                          '--intake', str(out/'intake')))


def ordinary_close(project, context, run, terminal):
    """Use only the contract, run and artifact that actually reached the Gate."""
    state = project/'.goal'
    record = context.verification_receipt(context.read_input(state/context.VERIFICATION_FEEDBACK))
    if not run or record.get('source') != 'ordinary-verify' or record.get('run') != run:
        return None
    contract = (state/'goal.md').read_bytes()
    if record.get('contract') != hashlib.sha256(contract).hexdigest():
        return None
    required = context.feedback.exit_checks(contract.decode())
    return final_check_to_gate(context.verification_records(record, record['contract']), 'artifact',
                               terminal.get('artifact'), required, terminal.get('gate_at'))


def review_roles_verified(reviews, children, reviewer, controller):
    # Prepared reservations are not model calls. Require positive retirement
    # evidence and reject any ambiguous launch or missing native response.
    observed = set()
    for row in reviews:
        if (row.get('phase') == row.get('outcome') == 'cancelled'
                and row.get('cancellation_basis') == 'review-never-dispatched'
                and row.get('receipts') == []
                and all(row.get(k) is None for k in ('call_id','agent_id','parent_agent_id','ready','codex_task_name'))):
            continue
        agent = row.get('agent_id')
        if (row.get('phase') != 'returned' or not row.get('ready') or not agent or not row.get('call_id')
                or children.get('agent-'+agent+'.jsonl') != [reviewer]):
            return False
        observed.add('agent-'+agent+'.jsonl')
    return bool(observed) and all(models == [reviewer if name in observed else controller]
                                  for name,models in children.items())


def collect(out, sid):
    project = out/'project'
    frozen = ev.read(out/'freeze.json')
    events = journal(out/'native-ws.jsonl')
    sent = [r for r in events if r['direction'] == 'sent' and r['event']['type'] == 'user_message']
    if len(sent) != 1 or hashlib.sha256(sent[0]['event']['content'].encode()).hexdigest() != frozen['prompt_sha256']:
        raise ValueError('unexpected native submissions')
    admissions = list((out/'intake').glob('submission-*.json'))
    if len(admissions) > 1:
        raise ValueError('multiple admissions for one trial')
    host = ev.load(ROOT/'scripts/goal_host.py')
    admission = host.load(admissions[0]) if admissions else {}
    if admission and (admission['origin']['session'] != sid or admission['request_sha256'] != frozen['prompt_sha256']):
        raise ValueError('admission differs from the actual request')
    receipt = project/'.goal/evidence/host/desktop-delivery.json'
    core = host.load(receipt) if receipt.is_file() else {}
    binding = out/'intake'/('binding-'+admission.get('submission','')+'.json')
    bound = host.load(binding) if binding.exists() else {}
    gate = core.get('gate') or {}
    native = ev.load(Path(frozen['installed'])/'scripts/goal_delivery.py')
    ordinary = frozen.get('entry_mode') == 'ordinary'
    joined = dict(admission, control_run=bound.get('control_run'))
    from release_evidence import admitted_state, ordinary_terminal, registered_terminal, interrupted_terminal
    if ordinary and core:
        raise ValueError('ordinary trial unexpectedly used registered desktop delivery')
    if ordinary and bound:
        _, session_binding = admitted_state(joined, native)
        if not session_binding or session_binding['run'] != bound.get('control_run'):
            raise ValueError('ordinary control and original prompt receipt differ')
    elif bound and bound.get('control_run') != core.get('run'):
        raise ValueError('native control and active receipt differ')
    raw = Path(admission['native_transcript']) if admission else None
    def models_in(path):
        return sorted({r['message']['model'] for r in native.native_rows(path) if r.get('type') == 'assistant'
                     and (r.get('message') or {}).get('model') not in (None, '<synthetic>')})
    models = models_in(raw) if raw and raw.exists() else []
    child_models = {p.name:models_in(p) for p in (raw.parent/raw.stem/'subagents').glob('agent-*.jsonl')} if raw else {}
    if ev.sha(out/'grade.py') != frozen['grader'] or ev.sha(out/'authorization.json') != frozen['authorization']:
        raise ValueError('grader or task changed')
    if any(ev.sha(Path(p)) != digest for p,digest in frozen['protected'].items()):
        raise ValueError('task inputs changed')
    files = {f:ev.sha(project/f) for f in frozen['files'] if (project/f).is_file()}
    grade = subprocess.run([sys.executable,'-BI',out/'grade.py',project], capture_output=True, text=True)
    if files != {f:ev.sha(project/f) for f in frozen['files'] if (project/f).is_file()}:
        raise ValueError('independent grader changed the artifact')
    ev.save(out/'independent-result.json', dict(exit=grade.returncode, output=grade.stdout, error=grade.stderr, files=files))
    finished = [r['at'] for r in events if r['direction']=='received' and r['event']['type']=='message_complete']
    message_complete_at = finished[-1] if finished else None
    turn_file = out/'native-turn.json'
    turn = ev.read(turn_file) if turn_file.is_file() else {}
    held = plan_hold(turn, sid, (row['event'] for row in events if row['direction']=='received'))
    failed = held or failed_native_turn(turn, sid)
    interactions = interaction(events, out)
    waiting = bool(interactions['pending_permissions'])
    terminal = None
    if admission:
        if ordinary:
            names = ev.read(Path(frozen['installed'])/'assets/install-files.json')
            terminal = ordinary_terminal(joined, native, names)
        else:
            terminal = registered_terminal(joined, native)
        if not terminal and not waiting:
            terminal = interrupted_terminal(admission, native)
    terminal = terminal or {}
    end = terminal.get('terminal_at')
    latest = frozen['build'] == fingerprint(ROOT)
    verified = bool(bound and frozen['build'] == admission.get('build_sha256') == fingerprint(Path(frozen['installed']))
                    == fingerprint(out/'package'))
    verified_files = {name:entry[1] for name,entry in (core.get('verified_files') or {}).items() if entry}
    graded_delivery_bytes = bool(terminal.get('artifact') and set(files)==set(frozen['files']) and files==verified_files)
    delivered = core.get('state')=='completed' and gate.get('completion_verified') is True and graded_delivery_bytes
    state = core.get('state')
    original_gate = gate.get('completion_verified')
    if ordinary:
        original_gate = True if terminal.get('artifact') and terminal.get('head') else None
        digest = native.gate(project, '--digest', None) if original_gate else {}
        graded_delivery_bytes = bool(original_gate and len(files) == len(frozen['files'])
                                     and digest.get('result') == 0 and digest['stdout'].strip() == terminal['artifact'])
        delivered = bool(original_gate and graded_delivery_bytes)
        state = ('completed' if delivered else 'needs-intervention' if waiting
                 else terminal.get('status', 'ended-without-verified-delivery'))
    elif waiting and not delivered:
        state = 'needs-intervention'
    if failed and not delivered:
        state = 'native-error'
    tools = Counter(r['event'].get('toolName') for r in events if r['direction']=='received' and r['event']['type']=='tool_use_complete')
    group_calls = {row['tool_use_id'] for row in core.get('decisions', ())
                   if row.get('source') == 'tool' and row.get('selection') == 'all' and row.get('code') == 0
                   and native.context.feedback.passed_checks(row.get('observation')) == row['checks']}
    raw_models, raw_children = models, child_models
    route = frozen.get('trial_route')
    report_ok = True
    if route:
        try:
            models = trial_route.canonical(raw_models, route)
            child_models = {name: (values if frozen.get('review_model') and values == [frozen['review_model']]
                                   and frozen['review_model'] != frozen['model']
                                   else trial_route.canonical(values, route)) for name,values in raw_children.items()}
        except ValueError:
            report_ok = False
    role_ok = all(not group or group == [frozen['model']] for group in child_models.values())
    if frozen.get('review_model'):
        reviews = [a for a in host.attempts(receipt.parent) if a.get('review')
                   and a['run']==bound.get('control_run') and a['session']==sid]
        role_ok = review_roles_verified(reviews, child_models, frozen['review_model'], frozen['model'])
    # The requested profile, its native selection and reports on individual
    # responses are independent facts. Keep the original strict score below.
    applied = [r['event'] for r in events if r['direction']=='received'
               and r['event']['type']=='runtime_config_applied']
    selection = applied[0].get('modelId') if len(applied)==1 else None
    model_constraint = (False if not report_ok or not role_ok or models and models!=[frozen['model']]
                        else None if not selection else selection==frozen['model']
                        and applied[0].get('providerId')==ev.read(out/'turn-request.json')['provider']
                        and (not route or route['provider']==applied[0].get('providerId')
                             and route['model']==selection))
    evidence = dict(authorization=verified, model_constraint=model_constraint,
                    host_completed=bool(terminal.get('artifact') and end is not None) if terminal else None)
    result = dict(session=sid, submission=admission.get('submission'), control_run=bound.get('control_run'), source='experiment',
                  delivery_evidence=evidence, requested_model=frozen['model'], resolved_model=selection,
                  observed_models=models or None,
                  build=frozen['build'], native_build_verified=verified, still_latest=latest, main_models=models,
                  actual_tools=dict(tools), state=state, original_gate=original_gate,
                  graded_delivery_bytes=graded_delivery_bytes, independent_pass=grade.returncode==0,
                  after_registered_pass=after_registered_pass(events, end, group_calls, native.report_pass),
                  qualified=bool(verified and models==[frozen['model']] and delivered and grade.returncode==0
                                 and role_ok and model_constraint is True),
                  child_models=child_models, user_submissions=len(sent), **interactions,
                  native_answer_at=terminal.get('native_answer_at', None if failed else message_complete_at),
                  native_message_complete_at=message_complete_at,
                  seconds=(round(end-admission['origin']['epoch'],2) if end is not None else None),
                  terminal=terminal, files=files, transcript=str(raw) if raw else None)
    if route:
        result.update(trial_route=route, raw_main_models=raw_models, raw_child_models=raw_children)
    if state == 'native-error' and failed:
        result['failure_kind'] = 'quota' if held else native_failure(
            r['event'] for r in events if r['direction']=='received')
        if held:
            result['quota_hold'] = True
    ended = out/'observation-ended.json'
    if not ordinary:
        required = ['AC-'+str(i) for i in range(1, len(ev.read(out/'authorization.json')['checks'])+1)]
        result['final_check_to_gate'] = final_check_to_gate(core.get('decisions', ()), 'files',
            core.get('verified_files'), required, core.get('completed_at') if delivered else None)
    result['observed_seconds'] = (round(ev.read(ended)['observed']-admission['origin']['epoch'],2)
                                  if ended.exists() and admission else None)
    if ordinary:
        result['entry_mode'] = 'ordinary'
        result['final_check_to_gate'] = (ordinary_close(project, native.context, bound.get('control_run'), terminal)
                                         if delivered else None)
        if raw and raw.is_file() and bound:
            attempts = [a for a in host.attempts(receipt.parent)
                        if a['run'] == bound['control_run'] and a['session'] == sid]
            result['review_to_deliverable_edit'] = review_repair_intervals(
                raw, attempts, project, frozen['files'], native.timestamp)
    # A recovering supervisor may observe this file while this process runs.
    save_result(out, result)
    if verified and (out/'window.json').exists():
        score_experiment(out, admission, result)
    return result


def save_result(out, result, name='result.json'):
    pending = out/'.result.pending'
    with pending.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(out/name)


def improvement_stop(out):
    """The isolated trial owner may withdraw its own calls, never another session."""
    control = os.environ.get('GOAL_IMPROVEMENT_CONTROL')
    if not control:
        return None
    owner = Path(control).resolve(strict=True)
    field = os.environ.get('GOAL_FIELD_SCOPE')
    development = os.environ.get('GOAL_DEVELOPMENT_SCOPE')
    if (bool(field) == bool(development) or not (owner/'commission.json').is_file()
            or field and not (Path(field) == owner == out.parent)
            or development and not (Path(development) == out.parent and owner == out.parent.parent
                                      and out.name == 'run')):
        raise ValueError('unbound improvement owner')
    return owner/'STOP'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    run = actions.add_parser('run', help='create and submit one new experimental task')
    run.add_argument('case', type=Path, help='directory with project/, task.json and independent grade.py')
    run.add_argument('output', type=Path, help='new local evidence directory outside the repository')
    run.add_argument('--profile', type=Path, default=trial_route.profile())
    run.add_argument('--app', type=Path, default=Path('/Applications/Claude Code Haha.app'))
    run.add_argument('--model', default=trial_route.model())
    run.add_argument('--review-model')
    run.add_argument('--commission', type=Path, help='frozen ordinary campaign submission')
    run.add_argument('--ordinary', action='store_true', help='use the ordinary goal hook and its original Gate')
    run.add_argument('--mapped-shell', action='store_true', help='steer unattended shell calls back to authorized actions')
    run.add_argument('--await-permissions', action='store_true', help='keep an ordinary session attached for explicit operator decisions')
    respond = actions.add_parser('respond', help='queue one explicit decision for a pending native permission request')
    respond.add_argument('output', type=Path)
    respond.add_argument('session')
    respond.add_argument('request_id')
    respond.add_argument('decision', choices=['grant','deny'])
    for command in ('status', 'collect'):
        actions.add_parser(command).add_argument('output', type=Path)
    args = parser.parse_args()
    if args.action != 'run':
        out = args.output.resolve(strict=True)
        sid = ev.read(out/'session.json')['session']
        if args.action == 'respond':
            try:
                queue_permission(out,args.session,args.request_id,args.decision)
            except ValueError as exc:
                parser.error(str(exc))
            print(json.dumps(dict(session=args.session, requestId=args.request_id, queued=args.decision)))
            return
        if args.action == 'collect':
            if not (out/'observation-ended.json').is_file() and not (out/'native-turn.json').is_file():
                parser.error('the observed turn has not ended')
            result = collect(out, sid)
            print(json.dumps(result, indent=2))
            return int(not result['qualified'])
        else:
            receipt = out/'project/.goal/evidence/host/desktop-delivery.json'
            state = ev.read(receipt)['payload']['state'] if receipt.exists() else None
            counts = interaction(journal(out/'native-ws.jsonl'),out)
            if (out/'result.json').is_file():
                state = ev.read(out/'result.json')['state']
            elif counts['pending_permissions']:
                state = 'needs-intervention'
            elif not state:
                state = 'observing'
            print(json.dumps(dict(session=sid, state=state, **counts), indent=2))
        return
    case, out = args.case.resolve(strict=True), args.output.resolve()
    if out.is_relative_to(ROOT) or out.is_relative_to(case):
        parser.error('put session files outside the repository and case directory')
    if args.await_permissions and not args.ordinary:
        parser.error('--await-permissions requires --ordinary')
    os.umask(0o077)
    commission = None
    monitor = None
    if args.commission:
        sys.path.insert(0, str(ROOT))
        from devtools.autonomy.artifacts import tree
        from scripts.goal_ordinary import forbids_ledger
        commission = ev.read(args.commission)
        approved = case.parent == ROOT/'devtools/live_cases' and tree(case) == commission['input_sha']
        if commission.get('snapshot') and args.mapped_shell:
            from devtools.autonomy import continuous, supervisor
            from devtools.autonomy.state import State
            control = Path(os.environ['GOAL_CAMPAIGN_CONTROL']).resolve(strict=True)
            owner = State(control)
            try:
                spec = continuous.validate(owner.config)['resolved']
                ticket = owner.db.execute('SELECT * FROM operation WHERE id=?',(commission['operation'],)).fetchone()
                approved = bool(ticket and ticket['state'] in ('sending','in_flight','reconciling')
                    and owner.config['id']==commission['campaign']
                    and control == continuous.home()/commission['campaign']
                    and case == control/'snapshots'/commission['snapshot'] and tree(case)==commission['snapshot']
                    and tree(case/'project')==commission['input_sha']
                    and out == supervisor.workspace(owner,ticket['id'])
                    and args.commission.resolve() == out.with_suffix('.request.json')
                    and supervisor.commission(owner,ticket['id'])==commission)
                os.environ['GOAL_CAMPAIGN_PROJECT'] = spec['authority']['project']
                monitor = control
            finally:
                owner.db.close()
        if (not args.ordinary or not approved or not commission['objective'].strip()
                or forbids_ledger(commission['objective'])):
            parser.error('campaign input mismatch or read-only request')
    stop = improvement_stop(out)
    if stop and commission:
        parser.error('two controllers for one session')
    out.mkdir(parents=True)
    watcher = State(monitor) if monitor else None
    def cancelled():
        return (stop is not None and (stop.exists() or stop.is_symlink())
                or watcher is not None and not watcher.dispatch_current(commission['operation']))
    try:
        sid = None
        if not cancelled():
            state = stage(case, out, args.profile.resolve(strict=True), args.app, args.model, ordinary=args.ordinary,
                          await_permissions=args.await_permissions, review_model=args.review_model, commission=commission,
                          mapped_shell=args.mapped_shell)
            if not cancelled():
                sid = run_turn(case, out, state, cancelled=cancelled if monitor or stop else None)
        if (monitor or stop) and (sid is None or (out/'interrupt.json').exists()):
            # The native process group has exited. This receipt grants no delivery credit.
            operation = commission['operation'] if monitor else str(out.relative_to(stop.parent))
            build = commission['build'] if monitor else fingerprint(ROOT)
            save_result(out, dict(operation=operation, session=sid, state='cancelled',
                                  qualified=False, build=build), 'cancelled.json')
            return 1
    finally:
        if watcher is not None:
            watcher.db.close()
        remove_private_provider(out)
    ev.save(out/'observation-ended.json', dict(session=sid, observed=time.time()))
    turn_file = out/'native-turn.json'
    if turn_file.is_file() and not ev.read(turn_file)['taskSent']:
        raise SystemExit('no task submitted: '+ev.read(turn_file)['reason'])
    result = collect(out, sid)
    print(json.dumps(result, indent=2))
    return int(not result['qualified'])


if __name__ == '__main__':
    sys.exit(main())
