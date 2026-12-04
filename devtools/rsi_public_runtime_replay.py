#!/usr/bin/env python3
"""Replay one exposed public check on stock cc-haha with the old and frozen runtimes."""
import argparse
from contextlib import ExitStack
from pathlib import Path
import platform
import plistlib
import secrets
import shlex
import subprocess
import sys
import time

import rsi_desktop_receipt as wire
import rsi_desktop_route_probe as probe

r = wire.r
FILES = ('cli.py', 'public-check.py', 'public-checks.json')


def check_command():
    script = ('import json,runpy,sys; '
              'print(json.dumps(dict(python=sys.executable, version=list(sys.version_info[:3]))),flush=True); '
              'sys.argv=["public-check.py","cli.py","public-checks.json"]; '
              'runpy.run_path(sys.argv[0],run_name="__main__")')
    return shlex.join(['python3', '-I', '-c', script])


def observed_check(journal, command):
    events = [r.decode(line)['event'] for line in journal.read_bytes().splitlines()]
    calls = [event['toolUseId'] for event in events if event['type'] == 'tool_use_complete'
             and event.get('toolName') == 'Bash' and (event.get('input') or {}).get('command') == command]
    r.need(len(calls) == 1, 'the desktop did not make exactly one public check call')
    results = [event for event in events if event['type'] == 'tool_result' and event.get('toolUseId') == calls[0]]
    r.need(len(results) == 1, 'the observed public check lacks a unique native result')
    result, = results
    native, report = [r.decode(line) for line in result['content'].splitlines() if line.startswith('{')]
    r.need(report['compiled'] and bool(report['failed_checks']) == result['isError'], 'public check result differs')
    return dict(tool=calls[0], interpreter=native, report=report)


def collect(output, protocol, arm):
    checkout, config = output/'checkout', output/'home/.claude'
    env = probe.isolated_environment(config)
    plugins = r.decode((config/'plugins/installed_plugins.json').read_bytes())['plugins']
    package = Path(plugins['goal-loop-host@goal-loop'][0]['installPath']).resolve(strict=True)
    r.need(package.is_relative_to(config), 'the installed package differs from the isolated profile')
    request = r.decode((output/'turn-request.json').read_bytes())
    native = r.decode((output/'native-session.json').read_bytes())
    session = native['sessionId']
    command = protocol['command']
    inputs = {name: probe.digest(checkout/name) for name in FILES}
    profile_path = output/'profile.json'
    profile = r.decode(profile_path.read_bytes())
    r.need(request['reproduce'] == command and profile['permissions'] == r.digest([request['command'], command, inputs]),
           'the native check changed a frozen input')
    expected = probe.run_json([sys.executable, '-I', package/'scripts/goal_policy.py', 'fingerprint', profile_path],
                              checkout, env)['base']
    observed = observed_check(output/'native-ws.jsonl', command)
    [transcript] = (config/'projects').glob(f'*/{session}.jsonl')
    index = probe.run_json([sys.executable, '-B', probe.HERE/'rsi_desktop_receipt.py', checkout, package,
                            transcript, output], checkout, env)
    probe.save(output/'capture/index.json', index)
    log = wire.relay.closed_log(output/'capture')
    r.need(log['upstream_sha256'] == protocol['route']['upstream_sha256'] and not log['refusals']
           and log['stop'] is None and index['coverage'] and index['terminal']['status'] == 'success'
           and index['profile'] == expected and index['session'] == session,
           'desktop replay did not complete with its original evidence')
    result = dict(arm=arm, **observed, inputs=inputs, scope=expected, session=session,
                  attempts=len(log['attempts']), tokens=sum(row['tokens'] for row in log['attempts']),
                  seconds=round(index['terminal']['observed']-log['attempts'][0]['raw']['sent'], 3))
    probe.save(output/'result.json', result)
    print(r.encode(result), flush=True)


def replay(args, protocol, arm, app, sidecar, source, inference):
    output = args.output/arm
    if (output/'turn-request.json').exists():
        collect(output, protocol, arm)
        return
    checkout, config = output/'checkout', output/'home/.claude'
    checkout.mkdir(parents=True)
    config.mkdir(parents=True)
    env = probe.isolated_environment(config)
    installed = probe.install_plugin(args.launcher, args.package, checkout, config, env)
    package = Path(installed['installPath']).resolve(strict=True)
    for name in FILES:
        (checkout/name).write_bytes((source/'project'/name).read_bytes())
    if arm == 'pinned':
        probe.add_public_checker(checkout, r.decode((checkout/'public-checks.json').read_bytes()), protocol['runtime'])
    bindings = {name: probe.digest(checkout/name) for name in FILES}
    limits = protocol['limits']
    entry = shlex.join(['python3', '-I', str(package/'scripts/goal_host.py'), 'enter', '.', str(limits['seconds']), '--context'])
    command = protocol['command']
    prompt = (f"/goal-loop-host:goal-loop --time-budget={limits['seconds']} Inspect this already repaired CLI using a read-only check. "
              'Run exactly the entry command as the first tool call, then run the second command once as written. '
              'Give a short report and finish. No other commands or edits are needed.\n'+entry+'\n'+command)
    parameters = {f'PUBLIC_{i}': checkout/name for i, name in enumerate(FILES)}
    policy = '(version 1) (allow default) (deny file-write* ' + ' '.join(
        f'(literal (param "{key}"))' for key in parameters) + ')'
    policy = probe.deny_sandbox_inputs(policy, parameters, (args.cc_haha_provider, args.original, probe.HERE.parent))
    sandbox = ['/usr/bin/sandbox-exec', '-p', policy]
    for key, value in parameters.items():
        sandbox.extend(('-D', f'{key}={value}'))
    launch = [*sandbox, str(sidecar), 'cli', '--app-root', str(args.app/'Contents/Resources/app.asar'),
              '--tools', 'Bash', '--append-system-prompt', probe.entry_cue(entry)]
    wrapper = output/'native-sdk'
    wrapper.write_text('#!/bin/sh\nexec '+shlex.join(launch)+' "$@"\n')
    wrapper.chmod(0o700)
    endpoint = f'http://127.0.0.1:{probe.unused_port()}'
    profile = dict(v=1, adapter='cc-haha-messages', backend='claude', model=probe.INKLING, route=endpoint,
                   build=protocol['sidecar'], permissions=r.digest([entry, command, bindings]),
                   family='exposed desktop public check', mode='calibration', witnesses=dict(host=None, judge=None),
                   capabilities={name: 'supported' if name in ('entry', 'executor', 'wire', 'raw_output', 'terminal', 'usage')
                                 else 'unverified' for name in r.CAPABILITIES})
    probe.save(output/'profile.json', profile)
    probe.run_json([sys.executable, '-I', package/'scripts/goal_policy.py', 'register', checkout,
                    output/'profile.json'], checkout, env)
    key = secrets.token_hex(24)
    with ExitStack() as stack:
        started = time.time()
        desktop = stack.enter_context(probe.run_service([app, '--user-data-dir='+str(output/'electron-user-data')],
            checkout, dict(env, CLAUDE_CLI_PATH=str(wrapper)), output/'desktop.log'))
        port = probe.wait_ready(desktop, lambda: probe.desktop_port(config, started, desktop.pid, sidecar), 45)
        provider, session = probe.native_session(port, checkout, endpoint, key, probe.INKLING, inference.output_tokens)
        probe.save(output/'native-session.json', session)
        probe.save(output/'turn-request.json', dict(prompt=prompt, command=entry, reproduce=command, reproduceLimit=1,
                                                   model=probe.INKLING, provider=provider, cwd=str(checkout)))
        probe.start_capture(stack, output, checkout, env, inference, endpoint=endpoint, tokens=limits['tokens'],
                            attempts=limits['attempts'], until=time.time()+limits['seconds']-20,
                            model=probe.INKLING, client_key=key)
        subprocess.run(['bun', probe.HERE/'rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}', session['sessionId'], output,
                        str(limits['seconds']-40)], env=env, cwd=checkout, timeout=limits['seconds']-34, check=True)
    collect(output, protocol, arm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('app', 'launcher', 'package', 'cc-haha-provider', 'original', 'output'):
        parser.add_argument('--'+name, required=True, type=lambda path: Path(path).expanduser().resolve())
    parser.add_argument('--cell', required=True)
    parser.add_argument('--pinned-only', action='store_true', help='recheck a revised checker after the original control')
    args = parser.parse_args()
    source = args.original/'cells'/r.identity(args.cell, r.SHA, 'exposed cell')
    frozen = r.decode((args.original/'preregistered.json').read_bytes())
    inference = probe.Inference(args, probe.INKLING, frozen)
    manifest = plistlib.loads((args.app/'Contents/Info.plist').read_bytes())
    app = args.app/'Contents/MacOS'/manifest['CFBundleExecutable']
    arch = platform.machine().replace('arm64', 'aarch64')
    sidecar = args.app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'/f'claude-sidecar-{arch}-apple-darwin'
    r.need(probe.digest(app) == frozen['app_digest'] and probe.digest(sidecar) == frozen['sidecar_digest'],
           'the original exposed desktop build differs')
    order = ['pinned'] if args.pinned_only else ['legacy', 'pinned']
    protocol = dict(source=args.cell, order=order, model=probe.INKLING,
                    limits=dict(seconds=180, attempts=4, tokens=240000), command=check_command(),
                    sidecar=frozen['sidecar_digest'], app=frozen['app_digest'], route=inference.record['cc_haha_provider'],
                    runtime=probe.public_checker_runtime())
    path = args.output/'protocol.json'
    if path.is_file():
        previous = r.decode(path.read_bytes())
        r.need(previous == dict(protocol, at=previous['at']), 'the replay differs from its original protocol')
        protocol = previous
    else:
        args.output.mkdir(mode=0o700, exist_ok=False)
        protocol['at'] = time.time()
        probe.save(path, protocol)
    for arm in protocol['order']:
        replay(args, protocol, arm, app, sidecar, source, inference)


if __name__ == '__main__':
    main()
