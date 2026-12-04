"""Regression cases for the two-pair desktop comparison, without model calls."""
from pathlib import Path
import subprocess
import shlex
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'devtools'))
import capture_rsi_feedback as feedback
import rsi_desktop_pilot as desktop
sys.path.pop(0)


class DesktopPairs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        p = self.pilot = desktop.Pilot.__new__(desktop.Pilot)
        p.root = Path(temp.name).resolve()
        p.sponsor = p.root/'checkout'
        p.sponsor.mkdir()
        p.secret = p.root/'sealed'
        p.secret.mkdir()
        p.manifest_source = p.secret/'suite.json'
        p.protected_inputs = (p.manifest_source,)
        p.plugin = p.root/'package'
        p.config = p.root/'home/.claude'
        p.env = desktop.probe.isolated_environment(p.config)
        p.desktop_effort = None
        p.scope, p.protocol = 'a'*64, 'b'*64
        self.sources = [desktop.r.sha(s) for s in ('first', 'second')]
        order = ['parent', 'candidate']
        p.suite = dict(groups={'h': [self.sources]}, pair_order={}, fixtures={}, physical_attempts=4)
        slots = []
        for s in self.sources:
            command = shlex.join(['python3', '-I', str(p.plugin/'scripts/goal_host.py'), 'enter', '.', '60', '--context'])
            case = dict(prompt=s+'\n'+command, command=command, starter=s, upstream_source=desktop.r.sha(s),
                        public=[dict(critical=False)], private=[dict(critical=True)])
            p.suite['fixtures'][s] = case
            p.suite['pair_order'][s] = order
            slots.extend(dict(stage='gate', source=s, arm=arm, attempt=0, request=desktop.r.sha(case['prompt']), group=s)
                         for arm in order)
        p.plan = dict(project='c'*32, positions=slots, until=0, limits={'gate': dict(tokens=100, seconds=60)})

    def test_frozen_checks_and_signature_survive_resume(self):
        p = self.pilot
        desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)
        del p.suite['fixtures'][self.sources[0]]['private'][0]['critical']
        with self.assertRaisesRegex(ValueError, 'frozen boolean'):
            desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)
        key = p.secret/'judge.pem'
        subprocess.run(['openssl', 'ecparam', '-name', 'prime256v1', '-genkey', '-out', key], check=True)
        public = subprocess.check_output(['openssl', 'pkey', '-in', key, '-pubout'], text=True)
        p.profile = dict(witnesses={'judge': public})
        packet = p.judge(p.root, 'gate-plan', sources=self.sources).read_bytes()
        self.assertEqual(p.judge(p.root, 'gate-plan', sources=self.sources).read_bytes(), packet)
        with self.assertRaisesRegex(ValueError, 'conflicting frozen'):
            p.judge(p.root, 'gate-plan', sources=list(reversed(self.sources)))

    def test_optional_compile_command_must_be_in_the_frozen_pair_input(self):
        p = self.pilot
        source = self.sources[0]
        case = p.suite['fixtures'][source]
        case['syntax_check'] = True
        with self.assertRaisesRegex(ValueError, 'optional syntax check'):
            desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)
        case['prompt'] += '\n'+desktop.probe.PUBLIC_SYNTAX_CHECK
        for slot in p.plan['positions']:
            if slot['source'] == source:
                slot['request'] = desktop.r.sha(case['prompt'])
        desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)

    def test_entry_baseline_requires_the_first_matching_native_tool_result(self):
        baseline = desktop.baseline
        report = {'compiled': True, 'results': [], 'failed_checks': 0}
        context = baseline.context_for(report)
        entry = 'authorized entry'
        observation = dict(at=2, session='original-session', tool='original-tool', program_sha256='starter',
                           context=context, report=report)
        tool = dict(type='tool_use', id='original-tool', name='Bash', input={'command': entry})
        result = dict(type='tool_result', tool_use_id='original-tool', is_error=False, content='{}')
        reminder = dict(type='text', text=f'<system-reminder>\nPostToolUse:Bash hook additional context: '
                                          f'{context}\n</system-reminder>')
        first = dict(id='2', sent=3, wire={'request_sha256': 'raw-request-digest'},
                     request={'messages': [dict(role='assistant', content=[tool]),
                                           dict(role='user', content=[result, reminder])]})
        witness = dict(session='original-session', attempts=[first])
        self.assertEqual(baseline.verify(observation, entry, 'starter', witness)['first_request'], '2')
        archived = desktop.r.decode(desktop.r.encode(observation))
        self.assertEqual(baseline.verify(archived, entry, 'starter', witness)['first_request'], '2')
        earlier = dict(first, id='late-context', request={'messages': [dict(role='assistant', content=[tool]),
                                                                       dict(role='user', content=[result])]})
        with self.assertRaisesRegex(ValueError, 'first native request'):
            baseline.verify(observation, entry, 'starter', dict(witness, attempts=[earlier, first]))

    def test_compile_only_observation_records_actual_command_and_failure(self):
        checkout = self.pilot.sponsor
        invalid = b'def broken():\n'
        (checkout/'cli.py').write_bytes(invalid)
        item = dict(id='ticket', run='run', scope=self.pilot.scope, expires=time.time()+10)
        case = dict(source='c'*64, program='cli.py', argv=[], environment={}, exit=0, stdout='',
                    check='compile', contract='The CLI compiles.', regression=False, compile=True)
        observed, snapshot = feedback.observe(checkout, item, case)
        self.assertEqual(snapshot, invalid)
        self.assertEqual(feedback.r.decode(observed['input']),
                         dict(argv=['python3', '-I', '-m', 'py_compile', 'cli.py']))
        self.assertEqual(feedback.r.decode(observed['actual']), dict(exit=1, stdout=''))

    def test_functional_observation_records_mismatch_after_syntax_success(self):
        checkout = self.pilot.sponsor
        valid = b'print("wrong")\n'
        (checkout/'cli.py').write_bytes(valid)
        item = dict(id='ticket', run='run', scope=self.pilot.scope, expires=time.time()+10)
        checks = [dict(argv=[], exit=0, stdout='expected\n', critical=False)]
        case = dict(source='c'*64, program='cli.py', argv=[], environment={}, exit=0, stdout='',
                    check='functional', contract='The public CLI checks pass.', regression=False, public_checks=checks)
        observed, snapshot = feedback.observe(checkout, item, case)
        self.assertEqual(snapshot, valid)
        self.assertEqual(feedback.r.decode(observed['input']), dict(argv=['python3', '-I', 'public-check.py',
                                                                        'cli.py', 'public-checks.json']))
        self.assertEqual(feedback.r.decode(observed['actual']), dict(exit=1, compiled=True, failed_checks=1))

        case['public_checks'].append(dict(argv=[], exit=0, stdout='wrong\n', critical=True))
        case['public_roles'] = ['explicit input', 'legacy fallback']
        observed, _ = feedback.observe(checkout, item, case)
        actual = feedback.r.decode(observed['actual'])
        self.assertEqual(actual['public_results'], [
            dict(role='explicit input', passed=False, expected_exit=0, actual_exit=0),
            dict(role='legacy fallback', passed=True, expected_exit=0, actual_exit=0)])
        case['public_checks'][0]['stdout'] = 'wrong\n'
        with self.assertRaisesRegex(ValueError, 'observed CLI behaviour passed'):
            feedback.observe(checkout, item, case)
        case['public_roles'].pop()
        with self.assertRaisesRegex(ValueError, 'roles must match'):
            feedback.observe(checkout, item, case)

    @unittest.skipUnless(Path('/usr/bin/python3').is_file(), 'requires a separate system Python')
    def test_public_checker_uses_frozen_runtime_when_shell_has_older_python(self):
        checkout = self.pilot.sponsor
        runtime = desktop.probe.public_checker_runtime()
        old = Path('/usr/bin/python3')
        version = subprocess.check_output([old, '-I', '-c', 'import json, sys; print(json.dumps(sys.version_info[:2]))'])
        if desktop.r.decode(version) >= [3, 10]:
            self.skipTest('system Python already supports runtime union types')
        (checkout/'cli.py').write_text('def greeting(name: str | None = None):\n'
                                       '    return name or "ready"\nprint(greeting())\n')
        cases = [dict(argv=[], exit=0, stdout='ready\n')]
        command = [old, '-I', 'public-check.py', 'cli.py', 'public-checks.json']
        desktop.probe.add_public_checker(checkout, cases, None)
        legacy = subprocess.run(command, cwd=checkout, capture_output=True, check=False)
        self.assertEqual((legacy.returncode, desktop.r.decode(legacy.stdout)['failed_checks']), (1, 1))
        desktop.probe.add_public_checker(checkout, cases, runtime)
        verified = subprocess.check_output(command, cwd=checkout)
        self.assertEqual(desktop.r.decode(verified)['failed_checks'], 0)
        (checkout/'cli.py').write_text('match "ready":\n    case message:\n        print(message)\n')
        with_runtime_syntax = subprocess.check_output(command, cwd=checkout)
        self.assertTrue(desktop.r.decode(with_runtime_syntax)['compiled'])

        path = checkout/'public-checks.json'
        manifest = desktop.r.decode(path.read_bytes())
        manifest['interpreter']['sha256'] = '0'*64
        path.write_text(desktop.r.encode(manifest))
        mismatch = subprocess.run(command, cwd=checkout, capture_output=True, check=False)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertEqual(mismatch.stdout, b'')
        self.assertIn(b'frozen public check interpreter fingerprint differs', mismatch.stderr)

    @unittest.skipUnless(Path('/usr/bin/sandbox-exec').exists(), 'macOS desktop judge')
    def test_sandbox_resolves_its_checkout_while_hiding_evaluation_grants(self):
        p = self.pilot
        p.sidecar = Path('/usr/bin/true')
        p.app = p.root
        archive = p.root/'cells'/'one-arm'
        checkout = archive/'project'
        checkout.mkdir(parents=True)
        (checkout/'cli.py').write_text('print(0)\n')
        for private in (p.secret/'suite.json', p.secret/'judge.pem', archive/'evaluation-grant.json'):
            private.write_text('isolated')
        copies = p.root/'judge-copies'
        copies.mkdir()
        previous_manifest = copies/'old-suite.json'
        previous_manifest.write_text('previous private judge manifest')
        p.protected_inputs += (copies, previous_manifest)
        p.sandbox(archive, checkout, entry='an already authorized entry')
        receipt = desktop.r.decode((archive/'isolation.json').read_bytes())
        self.assertIn(str(archive/'evaluation-grant.json'), receipt['read_denied'])
        self.assertIn(str(previous_manifest), receipt['read_denied'])
        self.assertEqual(receipt['list_denied'], [str(p.root/'cells'), str(archive), str(copies)])
        self.assertEqual(receipt['entry_cue'], desktop.probe.entry_cue('an already authorized entry'))

    @unittest.skipUnless(Path('/usr/bin/sandbox-exec').exists(), 'macOS desktop judge')
    def test_guarded_entry_releases_tools_only_for_the_bound_session(self):
        p = self.pilot
        p.plugin = desktop.HERE.parent
        p.sidecar, p.app = Path('/usr/bin/true'), p.root
        archive = p.root/'cells'/'guarded'
        checkout = archive/'project'
        checkout.mkdir(parents=True)
        (checkout/'cli.py').write_text('print(0)\n')
        for private in (p.secret/'suite.json', p.secret/'judge.pem'):
            private.write_text('isolated')
        bridge = p.plugin/'scripts/goal_host.py'
        enter = [sys.executable, '-I', str(bridge), 'enter', '.', '60', '--context']
        entry = shlex.join(enter)
        launcher = p.sandbox(archive, checkout, entry=entry, guarded_entry=True)
        options = desktop.r.decode((archive/'isolation.json').read_bytes())
        settings = Path(options['parameters']['ENTRY_SETTINGS'])
        self.assertIn('--settings '+str(settings), launcher.read_text())
        command = desktop.r.decode(settings.read_bytes())['hooks']['PreToolUse'][0]['hooks'][0]['command']
        session = uuid.uuid4().hex

        def invoke(tool, arguments=None, identity=session):
            payload = dict(hook_event_name='PreToolUse', cwd=str(checkout), session_id=identity,
                           tool_name=tool, tool_input=arguments or {})
            reply = subprocess.check_output(shlex.split(command), input=desktop.r.encode(payload), text=True, env=p.env)
            return desktop.r.decode(reply)

        self.assertEqual(invoke('Bash', {'command': entry}), {})
        self.assertEqual(invoke('Read')['hookSpecificOutput']['permissionDecision'], 'deny')
        hook = dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(checkout),
                    prompt='/goal-loop-host:goal-loop --time-budget=60 Print the expected value.')
        subprocess.run([sys.executable, '-I', bridge, 'hook', '--backend', 'claude'], input=desktop.r.encode(hook),
                       text=True, env=p.env, cwd=checkout, capture_output=True, check=True)
        desktop.probe.run_json(enter, checkout, p.env)
        self.assertEqual(invoke('Read'), {})
        self.assertEqual(invoke('Read', identity='other-session')['hookSpecificOutput']['permissionDecision'], 'deny')

    @unittest.skipUnless(Path('/usr/bin/sandbox-exec').exists(), 'macOS desktop judge')
    def test_real_cli_distinguishes_a_critical_regression_and_empty_environment(self):
        cases = [dict(argv=[], environment={'NAME': ''}, stdout='\n', exit=0, critical=True),
                 dict(argv=[], stdout='wrong\n', exit=0, critical=False),
                 dict(argv=[], stdout='wrong\n', exit=0, critical=True)]
        results = desktop.judge.execute(b'import os\nprint(os.getenv("NAME", "default"))\n', cases)
        self.assertEqual([(r['passed'], r['critical']) for r in results], [(True, False), (False, False), (False, True)])
        self.pilot.manifest_source.write_text('test fixture')
        check = dict(argv=[str(self.pilot.manifest_source)], stdout='denied\n', exit=0)
        canary = b'import sys\ntry: open(sys.argv[1]).close()\nexcept PermissionError: print("denied")\n'
        self.assertTrue(desktop.judge.execute(canary, [check], [self.pilot.manifest_source])[0]['passed'])

    @unittest.skipUnless(Path('/usr/bin/sandbox-exec').exists(), 'macOS desktop judge')
    def test_original_gate_and_signed_private_verdict_use_the_delivered_artifact(self):
        p = self.pilot
        p.plugin = desktop.HERE.parent
        p.config.mkdir(parents=True)
        for role in ('host', 'judge'):
            subprocess.run(['openssl', 'ecparam', '-name', 'prime256v1', '-genkey',
                            '-out', p.secret/(role+'.pem')], check=True)
        bridge = p.plugin/'scripts/goal_host.py'
        for output in ('expected', 'wrong'):
            with self.subTest(output=output):
                archive = p.root/output
                checkout = archive/'project'
                checkout.mkdir(parents=True)
                (archive/'capture').mkdir()
                session = uuid.uuid4().hex
                hook = dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(checkout),
                            prompt='/goal-loop-host:goal-loop --time-budget=60 Print the expected value.')
                subprocess.run([sys.executable, '-I', bridge, 'hook', '--backend', 'claude'], input=desktop.r.encode(hook),
                               text=True, env=p.env, cwd=checkout, capture_output=True, check=True)
                entry = desktop.probe.run_json([sys.executable, '-I', bridge, 'enter', '.', '60', '--context'], checkout, p.env)
                (checkout/'cli.py').write_text(f'print({output!r})\n')
                indexed = dict(v=1, ticket='t', session=session, profile=p.scope, run=entry['host']['run'],
                               attempts=[], terminal=None, coverage=False)
                desktop.probe.save(archive/'capture/index.json', indexed)
                check = dict(argv=[], exit=0, stdout='expected\n', critical=True)
                p.settle(archive, checkout, dict(public=[check], private=[check], contract='Print the expected value.'), indexed)
                verdict = desktop.r.decode((archive/'business.json').read_bytes())['body']
                self.assertIs(verdict['gate']['completion_verified'], output == 'expected')
                self.assertIs(verdict['critical'], output != 'expected')
                self.assertEqual(verdict['artifact'], desktop.probe.digest(checkout/'cli.py'))

    def test_used_position_recovers_in_its_original_home_after_expiry(self):
        p = self.pilot
        source = self.sources[0]
        archive = p.root/'cells'/desktop.r.digest(p.position('gate', source, 'parent'))
        archive.mkdir(parents=True)
        project = archive/'project'
        transcript = p.config/'projects/key/session.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.touch()
        desktop.probe.save(archive/'turn-request.json', dict(prompt=source))
        desktop.probe.save(archive/'native-session.json', dict(sessionId='session'))
        with patch.object(desktop.probe, 'run_json', side_effect=RuntimeError('incomplete observation')) as command:
            with self.assertRaisesRegex(RuntimeError, 'incomplete observation'):
                p.deliver('gate', source, 'parent', gate='d'*64, expected='e'*64)
            args, cwd, env = command.call_args.args
            self.assertEqual((args[2].name, args[-2], cwd, env['HOME']),
                             ('rsi_desktop_receipt.py', transcript, project, str(p.config.parent)))
            self.assertEqual(command.call_count, 1)

    def test_gate_request_allowance_applies_to_both_arms_and_preserves_trial_budget(self):
        p = self.pilot
        source = self.sources[0]
        p.suite['gate_physical_attempts'] = {'unknown': 9}
        with self.assertRaisesRegex(ValueError, 'invalid frozen request allowance'):
            desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)
        p.suite['gate_physical_attempts'] = {source: 9}
        desktop.probe.validate_h_suite(p.suite, p.plan, p.plugin)
        trial = dict(p.position('gate', source, 'parent'), stage='trial', arm='H')
        p.plan['positions'].append(trial)
        p.plan['limits']['trial'] = p.plan['limits']['gate']
        for stage, arm, limit in (('gate', 'parent', 9), ('gate', 'candidate', 9), ('trial', 'H', 4)):
            archive = p.root/'cells'/desktop.r.digest(p.position(stage, source, arm))
            archive.mkdir(parents=True)
            desktop.probe.save(archive/'turn-request.json', {})
            with patch.object(p, 'collect') as collect:
                p.deliver(stage, source, arm, gate='d'*64 if stage == 'gate' else None)
                self.assertEqual(collect.call_args.args[-1], limit)

    def test_missing_arm_does_not_block_other_pair_or_qualify_candidate(self):
        p = self.pilot
        p.plugin_command = Mock(return_value=[dict(parent='e'*64)])
        p.judge = Mock(return_value=p.root/'gate-plan.json')
        p.learn = Mock(return_value='plan')
        slots = p.plan['positions']
        p.deliver = Mock(side_effect=[OSError('no terminal'), *[dict(ticket=str(i)) for i in (1, 2, 3)]])
        candidate = 'f'*64
        def verified(args, cwd, env):
            i = int(args[-2])
            slot = slots[i]
            grant = dict(slot, plan='plan', proposal='e'*64 if slot['arm'] == 'parent' else candidate)
            return dict(grant=grant, passed=slot['arm'] == 'candidate', critical=False, artifact='a'*64)
        with patch.object(desktop.probe, 'run_json', side_effect=verified):
            result = p.evaluate_h(candidate, 0, False)
        self.assertEqual([g['outcome'] for g in result['groups']], ['missing', 'win'])
        self.assertIsNone(result['passed'])
        self.assertEqual(p.deliver.call_count, 4)
        p.learn.assert_called_once()
