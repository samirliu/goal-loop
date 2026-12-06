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
import shlex
import shutil
import subprocess
import sys
import time

import evaluate_delivery as ev
import rsi_desktop_route_probe as desktop

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = 'goal-loop-host@goal-loop'
MODEL = 'MiniMax-M3.1-Flash'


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


def stage(case, out, profile, app, model):
    project, config = out/'project', out/'home/.claude'
    shutil.copytree(case/'project', project)
    config.mkdir(parents=True)
    (config/'cc-haha').mkdir()
    env = desktop.isolated_environment(config)
    registry = ev.read(profile/'cc-haha/providers.json')
    matches = [p for p in registry['providers'] if model in p.get('models', {}).values()]
    if len(matches) != 1:
        raise ValueError(f'expected one configured cc-haha provider for {model}; found {len(matches)}')
    provider = matches[0]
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
    package = out/'package'
    build = fingerprint(ROOT)
    python_json(ROOT/'scripts/goal_install.py', 'plugin', '--output', str(package))
    task = ev.read(case/'task.json')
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
        allow += ev.registered_check_permissions(path, project, len(task['checks']))['allow']
    for check in task['checks']:
        if check['argv'][0] == 'PYTHON':
            check['argv'][0] = sys.executable
        argv = [str(Path(check['argv'][0]).resolve(strict=True)), *check['argv'][1:]]
        allow.append(f'Bash({shlex.join(argv)})')
    settings_value['permissions'] = dict(defaultMode='acceptEdits', allow=sorted(set(allow)))
    ev.save(settings, settings_value)
    (out/'intake').mkdir()
    ev.save(config/'goal-loop-release-intake.json', dict(version=1, intake=str(out/'intake')))
    ev.save(out/'authorization.json', task)
    ev.save(out/'authorization-proof.json', python_json(installed/'scripts/goal_delivery.py', 'authorize',
                                                         str(project), str(out/'authorization.json'), env=env))
    prompt = '/goal-loop-host:goal-loop ' + task['objective']
    ev.save(out/'turn-request.json', dict(prompt=prompt, model=model, provider=pid, permissions='native',
             cwd=str(project), pluginCheck=dict(python=sys.executable, source=str(ROOT), marketplace=str(package),
                                                installed=str(installed), expected=build)))
    shutil.copyfile(case/'grade.py', out/'grade.py')
    protected = sorted({project/name for check in task['checks'] for name in check['inputs']})
    frozen = dict(source='experiment', model=model, build=build, package=str(package), installed=str(installed),
                  initial_files=ev.tree(project), protected={str(p):ev.sha(p) for p in protected},
                  grader=ev.sha(out/'grade.py'), authorization=ev.sha(out/'authorization.json'),
                  devtools={p.name: ev.sha(p) for p in (Path(__file__), ROOT/'devtools/rsi_desktop_turn.ts',
                                                        ROOT/'devtools/delivery_metrics.py')},
                  prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), files=task['files'])
    ev.save(out/'freeze.json', frozen)
    register_experiment(out, project, prompt, task['objective'], build)
    return project, config, env, binaries, sidecar, frozen


def run_turn(case, out, state):
    project, config, env, binaries, sidecar, frozen = state
    # The desktop may refresh its shell launcher. Its HOME and all receipts belong to this session.
    protected = [ROOT, case, out/'package', Path(frozen['installed'])]
    literals = [*frozen['protected'], out/'grade.py', out/'freeze.json', out/'authorization.json',
                Path.home()/'.local/bin/claude-haha']
    def restrict(operation, predicate, paths):
        return '(deny '+operation+' '+' '.join('('+predicate+' '+json.dumps(str(p))+')' for p in paths)+') '
    policy = ('(version 1) (allow default) '+restrict('file-write*', 'subpath', protected)
              + restrict('file-write*', 'literal', literals) + restrict('file-read*', 'subpath', [case])
              + restrict('file-read*', 'literal', [out/'grade.py']))
    port = desktop.unused_port()
    command = ['/usr/bin/sandbox-exec', '-p', policy, sidecar, 'server', '--app-root', binaries,
               '--host', '127.0.0.1', '--port', str(port)]
    turn = ev.read(out/'turn-request.json')
    with desktop.run_service(command, project, env, out/'sidecar.log') as server:
        desktop.wait_ready(server, lambda: desktop.rpc(port, '/health')[0] == 200, 30)
        if not fingerprint(ROOT) == frozen['build'] == fingerprint(Path(frozen['installed'])) == fingerprint(out/'package'):
            raise ValueError('plugin changed before submission; start a new attempt')
        status, session = desktop.rpc(port, '/api/sessions', 'POST', dict(workDir=str(project),
            agentProfile='standard', permissionMode='acceptEdits', launchProviderId=turn['provider'],
            providerId=turn['provider'], modelId=turn['model']))
        if status != 201:
            raise RuntimeError(f'cc-haha session creation failed ({status})')
        sid = session['sessionId']
        ev.save(out/'session.json', dict(session=sid, started=time.time(), port=port, build=frozen['build']))
        receipt = project/'.goal/evidence/host/desktop-delivery.json'
        member_file = config/'cc-haha/session-collaboration/state.json'
        with (out/'driver.log').open('wb') as log:
            driver = subprocess.Popen(['bun', ROOT/'devtools/rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}',
                                       sid, out, 'unlimited'], cwd=project, env=env, stdout=log, stderr=log)
            try:
                while server.poll() is None:
                    try:
                        core = ev.read(receipt)['payload'].get('state') if receipt.exists() else None
                        member = ev.read(member_file)['members'].get(sid, {}).get('state') if member_file.exists() else None
                    except (FileNotFoundError, ValueError):
                        time.sleep(.25)
                        continue
                    if core == 'completed' or member in ('failed', 'stopped', 'error'):
                        break
                    if driver.poll() is not None:
                        returned = ev.read(out/'native-turn.json') if (out/'native-turn.json').exists() else {}
                        if not returned.get('sawTerminal') or (member == 'completed' and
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


def journal(path):
    if not path.exists():
        return []
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.endswith('\n') and line.strip()]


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
    return dict(permission_requests=len(requests), permission_responses=len(responses),
                pending_permissions=[dict(id=k, tool=requests[k].get('toolName')) for k in requests if k not in responses],
                extra_interventions=len(responses)+followups+extra)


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
    if bound and bound.get('control_run') != core.get('run'):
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
    from release_evidence import registered_terminal, interrupted_terminal
    terminal = (registered_terminal(dict(admission,control_run=bound.get('control_run')),native)
                or interrupted_terminal(admission,native)) if admission else {}
    terminal = terminal or {}
    end = terminal.get('terminal_at')
    latest = frozen['build'] == fingerprint(ROOT)
    verified = bool(bound and frozen['build'] == admission.get('build_sha256') == fingerprint(Path(frozen['installed']))
                    == fingerprint(out/'package'))
    verified_files = {name:entry[1] for name,entry in (core.get('verified_files') or {}).items() if entry}
    graded_delivery_bytes = bool(terminal.get('artifact') and set(files)==set(frozen['files']) and files==verified_files)
    delivered = core.get('state')=='completed' and gate.get('completion_verified') is True and graded_delivery_bytes
    tools = Counter(r['event'].get('toolName') for r in events if r['direction']=='received' and r['event']['type']=='tool_use_complete')
    group_calls = {row['tool_use_id'] for row in core.get('decisions', ())
                   if row.get('source') == 'tool' and row.get('selection') == 'all' and row.get('code') == 0
                   and native.context.feedback.passed_checks(row.get('observation')) == row['checks']}
    result = dict(session=sid, submission=admission.get('submission'), control_run=bound.get('control_run'), source='experiment',
                  build=frozen['build'], native_build_verified=verified, still_latest=latest, main_models=models,
                  actual_tools=dict(tools), state=core.get('state'), original_gate=gate.get('completion_verified'),
                  graded_delivery_bytes=graded_delivery_bytes, independent_pass=grade.returncode==0,
                  after_registered_pass=after_registered_pass(events, end, group_calls, native.report_pass),
                  qualified=bool(verified and models==[frozen['model']] and delivered and grade.returncode==0),
                  child_models=child_models, user_submissions=len(sent), **interaction(events,out),
                  native_answer_at=finished[-1] if finished else None, seconds=(round(end-admission['origin']['epoch'],2) if end is not None else None),
                  terminal=terminal, files=files, transcript=str(raw) if raw else None)
    ev.save(out/'result.json', result)
    if verified and (out/'window.json').exists():
        score_experiment(out, admission, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    run = actions.add_parser('run', help='create and submit one new experimental task')
    run.add_argument('case', type=Path, help='directory with project/, task.json and independent grade.py')
    run.add_argument('output', type=Path, help='new local evidence directory outside the repository')
    run.add_argument('--profile', type=Path, default=Path.home()/'.claude')
    run.add_argument('--app', type=Path, default=Path('/Applications/Claude Code Haha.app'))
    run.add_argument('--model', default=MODEL)
    for command in ('status', 'collect'):
        actions.add_parser(command).add_argument('output', type=Path)
    args = parser.parse_args()
    if args.action != 'run':
        out = args.output.resolve(strict=True)
        sid = ev.read(out/'session.json')['session']
        if args.action == 'collect':
            if not (out/'observation-ended.json').is_file() and not (out/'native-turn.json').is_file():
                parser.error('the observed turn has not ended')
            result = collect(out, sid)
            print(json.dumps(result, indent=2))
            return int(not result['qualified'])
        else:
            receipt = out/'project/.goal/evidence/host/desktop-delivery.json'
            state = ev.read(receipt)['payload']['state'] if receipt.exists() else None
            print(json.dumps(dict(session=sid, state=state, **interaction(journal(out/'native-ws.jsonl'),out)), indent=2))
        return
    case, out = args.case.resolve(strict=True), args.output.resolve()
    if out.is_relative_to(ROOT) or out.is_relative_to(case):
        parser.error('put session files outside the repository and case directory')
    os.umask(0o077)
    out.mkdir(parents=True)
    state = stage(case, out, args.profile.resolve(strict=True), args.app, args.model)
    sid = run_turn(case, out, state)
    ev.save(out/'observation-ended.json', dict(session=sid, observed=time.time()))
    turn_file = out/'native-turn.json'
    if turn_file.is_file() and not ev.read(turn_file)['taskSent']:
        raise SystemExit('no task submitted: '+ev.read(turn_file)['reason'])
    result = collect(out, sid)
    print(json.dumps(result, indent=2))
    return int(not result['qualified'])


if __name__ == '__main__':
    sys.exit(main())
