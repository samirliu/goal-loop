#!/usr/bin/env python3
"""Run the reserved H evaluation and production trial on the original desktop."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
from pathlib import Path
import platform
import plistlib
import secrets
import shlex
import subprocess
import sys
import time

import rsi_desktop_entry_baseline as baseline
import rsi_desktop_receipt as wire
import rsi_desktop_route_probe as probe
import rsi_pilot_judge as judge
from sign_rsi_evidence import sign

HERE = Path(__file__).resolve().parent
r = wire.r


class Pilot:
    def __init__(self, args):
        self.root = args.root.resolve(strict=True)
        self.sponsor = self.root/'checkout'
        self.config = self.root/'home/.claude'
        self.secret = self.root/'sealed'
        self.env = probe.isolated_environment(self.config)
        self.profile = self.read('profile.json')
        self.frozen = self.read('preregistered.json')
        self.scope = self.frozen['scope']
        public = self.profile['witnesses']['judge']
        self.plan = r.verify_signature(self.read('pilot.json'), public)
        commitment = r.verify_signature(self.read('judge-freeze.json'), public)
        r.need(commitment['kind'] == 'pilot-judge-suite' and commitment['project'] == self.plan['project']
               and commitment['plan_sha256'] == probe.digest(self.root/'pilot.json')
               and commitment['fixtures_sha256'] == probe.digest(self.secret/'suite.json'),
               'the precommitted trial suite differs')
        self.protocol = commitment['fixtures_sha256']
        self.public_checker = commitment.get('public_checker')
        r.need(self.public_checker == self.frozen.get('public_checker'), 'the frozen public checker differs')
        self.desktop_effort = commitment.get('desktop_effort')
        r.need(self.desktop_effort == self.frozen.get('desktop_effort'), 'the frozen desktop effort differs')
        self.manifest_source = commitment['source']
        self.protected_inputs = tuple(Path(path) for path in commitment.get('protected_inputs', [self.manifest_source]))
        self.suite = self.read('sealed/suite.json')
        required = probe.suite_protected_inputs(self.suite) | {Path(self.manifest_source)}
        r.need(required.issubset((*self.protected_inputs, self.secret)),
               'the signed isolation plan omits private trial inputs')
        self.plugin = Path(self.frozen['plugin']['installPath']).resolve(strict=True)
        probe.validate_h_suite(self.suite, self.plan, self.plugin)
        r.need(self.plan['root'] == str(self.sponsor) and self.plugin.is_relative_to(self.config),
               'the pilot sponsor or isolated installation differs')
        self.app = args.app.resolve(strict=True)
        manifest = plistlib.loads((self.app/'Contents/Info.plist').read_bytes())
        self.electron = self.app/'Contents/MacOS'/manifest['CFBundleExecutable']
        arch = platform.machine().replace('arm64', 'aarch64')
        self.sidecar = self.app/'Contents/Resources/app.asar.unpacked/src-tauri/binaries'/f'claude-sidecar-{arch}-apple-darwin'
        self.inference = probe.Inference(args, self.profile['model'], self.frozen)
        r.need(probe.digest(self.electron) == self.frozen['app_digest']
               and probe.digest(self.sidecar) == self.profile['build'],
               'the original desktop differs')
        self.route = self.profile['route']
        self.model = self.profile['model']

    def read(self, path):
        return r.decode((self.root/path).read_bytes())

    def plugin_command(self, name, *args):
        return probe.run_json([sys.executable, '-I', self.plugin/'scripts'/(name+'.py'), *args], self.sponsor, self.env)

    def learn(self, operation, *args):
        return self.plugin_command('goal_policy_learning', operation, self.sponsor, *args)

    def managed(self):
        return (self.root/'installed-service.json').is_file()

    def deposit(self, name, path):
        wire.relay.atomic_json(self.root/'inbox'/f'{name}.json', r.decode(path.read_bytes()))

    def managed_result(self, kind, event_id):
        return probe.await_receipt(lambda: probe.observed_event(self.root, self.plan['project'], kind, event_id),
                                   15, 'installed '+kind)['body']

    def judge(self, folder, kind, **fields):
        body = dict(v=1, kind=kind, profile=self.scope, **fields)
        path = folder/(kind+'.json')
        if path.exists():
            saved = r.verify_signature(r.decode(path.read_bytes()), self.profile['witnesses']['judge'])
            r.need(saved == body, 'conflicting frozen '+kind)
        else:
            wire.relay.atomic_json(path, sign(body, self.secret/'judge.pem'))
        return path

    def position(self, stage, source, arm):
        matches = [row for row in self.plan['positions'] if (row['stage'], row['source'], row['arm'], row['attempt'])
                   == (stage, source, arm, 0)]
        r.need(len(matches) == 1, 'the requested run has no unique reserved position')
        return matches[0]

    def sandbox(self, archive, checkout, *, entry=None, restricted_tools=False, guarded_entry=False,
                baseline_starter=None):
        policy = ('(version 1) (allow default) '
                  '(deny file-read* file-write* (subpath (param "SEALED"))) '
                  '(deny file-read* file-write* (require-all (subpath (param "CELLS")) '
                  '(require-not (subpath (param "CHECKOUT"))))) '
                  '(deny file-read* (subpath (param "HISTORY"))) '
                  '(deny file-write* (subpath (param "PLUGIN")) (literal (param "CHECKER")) (literal (param "CHECKS"))) '
                  '(allow file-read-metadata (literal (param "CELLS")) (literal (param "ARCHIVE")))')
        parameters = dict(SEALED=self.secret, CELLS=self.root/'cells', CHECKOUT=checkout,
                          ARCHIVE=archive, HISTORY=checkout/'.goal/history', PLUGIN=self.plugin,
                          CHECKER=checkout/'public-check.py', CHECKS=checkout/'public-checks.json')
        entry_settings = None
        if guarded_entry:
            r.need(entry is not None, 'the guarded entry requires the sealed command')
            guard = checkout/'.goal-rsi-entry-guard.py'
            guard.write_bytes((HERE/'rsi_desktop_entry_guard.py').read_bytes())
            entry_settings = checkout/'.goal-rsi-entry-settings.json'
            guard_command = shlex.join([sys.executable, '-I', str(guard), str(self.plugin/'scripts'), str(checkout), entry])
            hooks = {'PreToolUse': [{'hooks': [{'type': 'command', 'command': guard_command, 'timeout': 5}]}]}
            policy += ' (deny file-write* (literal (param "ENTRY_HOOK")) (literal (param "ENTRY_SETTINGS")))'
            parameters.update(ENTRY_HOOK=guard, ENTRY_SETTINGS=entry_settings)
            if baseline_starter is not None:
                checker_hook = checkout/'.goal-rsi-entry-baseline.py'
                checker_hook.write_bytes((HERE/'rsi_desktop_entry_baseline.py').read_bytes())
                checker_command = shlex.join([sys.executable, '-I', str(checker_hook), str(self.plugin/'scripts'),
                                              str(checkout), entry, baseline_starter])
                hooks['PostToolUse'] = [{'matcher': 'Bash', 'hooks': [
                    {'type': 'command', 'command': checker_command, 'timeout': 12}]}]
                policy += ' (deny file-write* (literal (param "ENTRY_BASELINE_HOOK")))'
                parameters['ENTRY_BASELINE_HOOK'] = checker_hook
            probe.save(entry_settings, {'hooks': hooks})
        policy = probe.deny_sandbox_inputs(policy, parameters, self.protected_inputs)
        command = ['/usr/bin/sandbox-exec', '-p', policy]
        for name, value in parameters.items():
            command += ['-D', f'{name}={value}']
        probes = [str(self.secret/'suite.json'), str(self.secret/'judge.pem'),
                  *(str(path) for path in self.protected_inputs if path.is_file())]
        if (archive/'evaluation-grant.json').exists():
            probes.append(str(archive/'evaluation-grant.json'))
        directories = [str(self.root/'cells'), str(archive),
                       *(str(path) for path in self.protected_inputs if path.is_dir())]
        probe.verify_sandbox_inputs(command, checkout, self.env, checkout/'cli.py', probes, directories)
        launch = [*command, str(self.sidecar), 'cli', '--app-root', str(self.app/'Contents/Resources/app.asar'),
                  *probe.desktop_effort_args(self.desktop_effort)]
        hint = probe.entry_cue(entry) if entry is not None else None
        if hint is not None:
            launch += ['--append-system-prompt', hint]
        if restricted_tools:
            launch += ['--tools', probe.PILOT_TOOLS]
        if entry_settings is not None:
            launch += ['--settings', str(entry_settings)]
        wrapper = self.secret/(archive.name+'-sdk')
        wrapper.write_text('#!/bin/sh\nexec '+shlex.join(launch)+' "$@"\n')
        wrapper.chmod(0o700)
        probe.save(archive/'isolation.json', dict(policy=policy, read_denied=probes, list_denied=directories, entry_cue=hint,
                                                 tools=probe.PILOT_TOOLS.split(',') if restricted_tools else None,
                                                 effort=self.desktop_effort,
                                                 guarded_entry=guarded_entry,
                                                 parameters=parameters_json(parameters)))
        return wrapper

    def deliver(self, stage, source, arm, *, gate=None, expected=None):
        slot = self.position(stage, source, arm)
        case = self.suite['fixtures'][source]
        r.need(r.sha(case['prompt']) == slot['request'] and r.sha(case['starter']) == case.get('upstream_source', source),
               'trial input differs from the sealed source')
        duration, tokens = (self.plan['limits'][stage][key] for key in ('seconds', 'tokens'))
        attempts = self.suite['physical_attempts']
        if stage == 'gate':
            attempts = self.suite.get('gate_physical_attempts', {}).get(source, attempts)
        cell_id = r.digest(slot)
        archive = self.root/'cells'/cell_id
        checkout = self.sponsor if gate is None else archive/'project'
        prior = archive/'settlement.json'
        if prior.is_file():
            saved = r.decode(prior.read_bytes())
            r.need(saved['proposal'] == expected and saved['scope'] == self.scope, 'saved delivery differs from the requested arm')
            self.confirm_entry_baseline(archive, checkout, case)
            return saved
        # A native task may already have been sent. Recover that turn only.
        if (archive/'turn-request.json').exists():
            return self.collect(archive, checkout, case, gate, expected, attempts)
        r.need(time.time()+duration+45 < self.plan['until'], 'the reserved pilot window is too short to start this run')
        archive.mkdir(mode=0o700, parents=True, exist_ok=True)
        if gate is None:
            if not (archive/'position.json').exists():
                self.plugin_command('goal_commands', 'clear', '--project', checkout)
        else:
            checkout.mkdir(exist_ok=True)
        artifact = checkout/'cli.py'
        artifact.write_text(case['starter'])
        if case.get('functional_check', False):
            probe.add_public_checker(checkout, case['public'], self.public_checker)
        if gate is not None:
            grant = self.judge(archive, 'evaluation-grant', **slot, plan=gate, project=str(checkout),
                               proposal=expected, seconds=duration, tokens=tokens, until=self.plan['until'])
            self.learn('grant', grant)
        probe.save(archive/'position.json', slot)
        starter_hash = r.sha(case['starter']) if case.get('entry_public_baseline') else None
        wrapper = self.sandbox(archive, checkout, entry=case['command'] if case.get('entry_cue', False) else None,
                               restricted_tools=case.get('restricted_tools', False),
                               guarded_entry=case.get('guard_entry', False), baseline_starter=starter_hash)
        client = secrets.token_hex(24)
        with ExitStack() as stack:
            env = dict(self.env, CLAUDE_CLI_PATH=str(wrapper))
            started = time.time()
            desktop = stack.enter_context(probe.run_service(
                [self.electron, '--user-data-dir='+str(self.root/'electron-user-data')], checkout, env,
                archive/'desktop.log'))
            port = probe.wait_ready(desktop, lambda: probe.desktop_port(self.config, started, desktop.pid, self.sidecar), 45)
            provider, native = probe.native_session(port, checkout, self.route, client, self.model,
                                                    self.inference.output_tokens)
            probe.save(archive/'native-session.json', native)
            probe.start_capture(stack, archive, checkout, env, self.inference, endpoint=self.route,
                                tokens=tokens, attempts=attempts, until=time.time()+duration-20,
                                model=self.model, client_key=client)
            session = native['sessionId']
            turn = dict(prompt=case['prompt'], command=case['command'], provider=provider, model=self.model,
                        cwd=str(checkout), editFile=str(artifact))
            if case.get('syntax_check', False):
                turn['reproduce'] = probe.PUBLIC_SYNTAX_CHECK
            elif case.get('functional_check', False):
                turn['reproduce'] = probe.PUBLIC_FUNCTIONAL_CHECK
                turn['reproduceLimit'] = case.get('public_check_limit', 1)
            wire.relay.atomic_json(archive/'turn-request.json', turn)
            subprocess.run(['bun', HERE/'rsi_desktop_turn.ts', f'ws://127.0.0.1:{port}', session, archive, str(duration-40)],
                           env=env, cwd=checkout, timeout=duration-34, check=True)
        return self.collect(archive, checkout, case, gate, expected, attempts)

    def collect(self, archive, checkout, case, gate, expected, attempts):
        business = archive/'business.json'
        host = archive/'capture/host.json'
        if not (business.is_file() and host.is_file()):
            session = r.decode((archive/'native-session.json').read_bytes())['sessionId']
            transcripts = list((self.config/'projects').glob(f'*/{session}.jsonl'))
            r.need(len(transcripts) == 1, 'original desktop transcript unavailable or ambiguous')
            indexed = probe.run_json([sys.executable, '-B', HERE/'rsi_desktop_receipt.py',
                                      checkout, self.plugin, transcripts[0], archive], checkout, self.env)
            r.need(indexed['profile'] == self.scope and indexed['session'] == session
                   and indexed['coverage'] and indexed['terminal'] is not None, 'incomplete original desktop receipt')
            log = wire.relay.closed_log(archive/'capture')
            r.need(log['attempt_limit'] == attempts, 'capture request allowance differs from the sealed source')
            status = self.plugin_command('goal_policy', 'status', checkout)
            role = 'evaluation' if gate is not None else 'trial'
            r.need(any(row['id'] == indexed['ticket'] and row['purpose'] == role for row in status['tickets']),
                   'the original turn did not bind the reserved ticket')
            wire.relay.atomic_json(archive/'capture/index.json', indexed)
            self.settle(archive, checkout, case, indexed)
        ticket = r.decode(business.read_bytes())['body']['ticket']
        if gate is None and self.managed():
            self.deposit('trial-host-'+ticket, host)
            self.deposit('trial-business-'+ticket, business)
            self.managed_result('settle', 'settle-'+ticket)
            settled = self.plugin_command('goal_policy_evidence', 'verify', self.plan['project'], ticket)
        else:
            settled = self.plugin_command('goal_policy_evidence', 'settle', checkout, ticket, host, '--judge', business)
        r.need(settled['scope'] == self.scope and settled['proposal'] == expected, 'delivery used another policy')
        wire.relay.atomic_json(archive/'settlement.json', settled)
        self.confirm_entry_baseline(archive, checkout, case)
        return settled

    def confirm_entry_baseline(self, archive, checkout, case):
        if case.get('entry_public_baseline'):
            witness = wire.receipt.witness(archive/'capture/index.json')
            observed = r.decode(judge.artifact(checkout/baseline.RECORD))
            receipt = baseline.verify(observed, case['command'], r.sha(case['starter']), witness)
            wire.relay.atomic_json(archive/'entry-baseline.json', receipt)

    def settle(self, archive, checkout, case, indexed):
        if case.get('functional_check') and self.public_checker is not None:
            r.need(self.public_checker == probe.public_checker_runtime(),
                   'the judge interpreter differs from the original registration')
        artifact = checkout/'cli.py'
        program = judge.artifact(artifact)
        delivered = archive/'delivered.py'
        if delivered.exists():
            r.need(delivered.read_bytes() == program, 'delivery changed during evidence recovery')
        else:
            delivered.write_bytes(program)
        protected = (self.root, *self.protected_inputs)
        public = judge.execute(program, case['public'], protected)
        private = judge.execute(program, case['private'], protected)
        probe.save(archive/'independent-checks.json', dict(public=public, private=private))
        frozen_checks = self.secret/(archive.name+'-public.json')
        probe.save(frozen_checks, case['public'])
        check = [sys.executable, '-B', str(HERE/'rsi_pilot_judge.py'), str(artifact), str(frozen_checks)]
        for path in protected:
            check.extend(['--protect', str(path)])
        gate_path = archive/'original-gate.json'
        if gate_path.is_file():
            original = r.decode(gate_path.read_bytes())
        else:
            original = probe.close_original_gate(archive, checkout, self.env, self.plugin, case['contract'], check,
                       task='T1 Restore the declared CLI behaviour | owner=controller | files=cli.py',
                       observed=all(row['passed'] for row in public), note='Executed the reserved public and private CLI checks.')
            wire.relay.atomic_json(gate_path, original)
        judge_at = time.time()
        if not (archive/'original-end.json').is_file():
            core = self.plugin_command('goal_host', 'end', checkout, '--session', indexed['session'], '--backend', 'claude')
            wire.relay.atomic_json(archive/'original-end.json', core)
        host_body = wire.receipt.witness(archive/'capture/index.json')
        wire.relay.atomic_json(archive/'capture/host.json', sign(host_body, self.secret/'host.pem'))
        self.judge(archive, 'business', gate=original, artifact=hashlib.sha256(program).hexdigest(),
                   ticket=indexed['ticket'], run=indexed['run'], session=indexed['session'], at=judge_at,
                   human_seconds=0, check=all(row['passed'] for row in public+private),
                   critical=any(row['critical'] for row in public+private))

    def evaluate_h(self, candidate, group, one):
        r.identity(candidate, r.SHA, 'H candidate')
        output = self.root/'qualification'/candidate
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        sources = self.suite['groups']['h'][group]
        lineage = self.plugin_command('goal_policy_evidence', 'lineage', self.plan['project'], candidate)
        parent = lineage[0]['parent']
        plan_id = self.learn('plan', self.judge(output, 'gate-plan', proposal=candidate, parent=parent,
                                               protocol=self.protocol, sources=sources))
        pairs, outcomes = [], []
        for source in sources:
            pair = dict(source=source)
            arms = {}
            for arm in self.suite['pair_order'][source]:
                slot = self.position('gate', source, arm)
                archive = self.root/'cells'/r.digest(slot)
                observed = (archive/'settlement.json').is_file() or (archive/'missing.json').is_file()
                expected = parent if arm == 'parent' else candidate
                try:
                    report = self.deliver('gate', source, arm, gate=plan_id, expected=expected)
                    receipt = probe.run_json([sys.executable, '-I', HERE.parent/'scripts/goal_policy_evidence.py',
                                              'verify', self.plan['project'], report['ticket'], '--evaluation'],
                                             self.sponsor, self.env)
                    grant = receipt['grant']
                    r.need(grant['plan'] == plan_id and grant['proposal'] == expected
                           and all(grant[k] == v for k, v in slot.items()), 'receipt belongs to another evaluation position')
                    arms[arm] = dict(ticket=report['ticket'], passed=receipt['passed'], critical=receipt['critical'],
                                     artifact=receipt['artifact'], archive=str(archive))
                    if receipt['passed'] is None:
                        arms[arm]['reason'] = (report.get('fault') or report.get('reason')
                                               or f"unscorable receipt, native status={report['status']}, "
                                                  f"elapsed={receipt['seconds']}, tokens={receipt['tokens']}")
                    pair[arm] = report['ticket']
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    arms[arm] = dict(passed=None, reason=str(exc), archive=str(archive))
                    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
                    wire.relay.atomic_json(archive/'missing.json', arms[arm])
                if one and not observed:
                    return arms[arm]
            pairs.append(pair)
            passed = (arms['parent']['passed'], arms['candidate']['passed'])
            outcome = {(True, True): 'tie', (False, False): 'tie',
                       (False, True): 'win', (True, False): 'loss'}.get(passed, 'missing')
            outcomes.append(dict(source=source, arms=arms, outcome=outcome))
        if any(pair['outcome'] == 'missing' for pair in outcomes):
            result = dict(proposal=candidate, passed=None, groups=outcomes)
            wire.relay.atomic_json(output/'incomplete.json', result)
            return result
        decision = self.learn('qualify', self.judge(output, 'gate-result', plan=plan_id, pairs=pairs))
        result = dict(decision, groups=outcomes)
        wire.relay.atomic_json(output/'decision.json', result)
        return result


def parameters_json(parameters):
    return {key: str(value) for key, value in parameters.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--app', type=Path, required=True)
    upstream = parser.add_mutually_exclusive_group(required=True)
    upstream.add_argument('--llama-server', type=lambda path: Path(path).expanduser().resolve(strict=True))
    upstream.add_argument('--cc-haha-provider', type=lambda path: Path(path).expanduser().resolve(strict=True))
    parser.add_argument('--candidate', help='explicit genuine H candidate, otherwise use the first generation')
    parser.add_argument('--group', type=int, choices=(0, 1), default=0)
    parser.add_argument('--one', action='store_true', help='settle at most one previously unused H qualification position')
    parser.add_argument('--trial', action='store_true', help='run the reserved B after H qualifies')
    args = parser.parse_args()
    candidate = args.candidate
    if candidate is None:
        finish = r.decode((args.root/'generation/finish.json').read_bytes())
        candidate = finish['proposal']
        if candidate is None:
            print(json.dumps(dict(proposal=None, pairs=0, reason=finish.get('error')), ensure_ascii=False))
            return
    r.identity(candidate, r.SHA, 'H candidate')
    with (args.root/'desktop-pilot.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pilot = Pilot(args)
        if args.trial:
            r.need(pilot.read(f'qualification/{candidate}/decision.json')['passed'], 'candidate did not qualify')
            settled = pilot.deliver('trial', pilot.suite['cases']['B'], 'H', expected=candidate)
            result = dict(settlement=settled)
            if pilot.managed():
                result['adoption'] = pilot.managed_result('activate', 'activate-'+settled['ticket'])
            elif settled['qualified_consumption']:
                result['adoption'] = pilot.learn('activate', settled['ticket'])
        else:
            result = pilot.evaluate_h(candidate, args.group, args.one)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
