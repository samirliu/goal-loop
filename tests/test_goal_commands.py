"""User controls compose real host fences, archives, recovery and acceptance."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT/'scripts/goal_commands.py'


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


commands = module('test_controls', CLI)
host = commands.host
fixtures = module('controls_fixture', ROOT/'tests/test_context_actions.py')


class CommandPrompts(unittest.TestCase):
    def test_first_installation_probe_gets_draft_once_and_retry_keeps_permissions(self):
        for command in ['ls -la .goal/ && cat .goal/*.md 2>/dev/null | head -60',
                        'ls -R '+str(ROOT)+' | head -80', 'pwd; ls '+str(ROOT/'scripts')+'; ls '+str(ROOT/'references'),
                        'cd .goal/store/commits && cat current; echo "=== generations ==="; ls -la generations/*/']:
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                self.check_startup_probe(Path(directory).resolve(), command)

    def check_startup_probe(self, root, command):
        subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'init', '--project', str(root)],
                       check=True, capture_output=True)
        host.begin(root, 'claude', 'reader', request='Deliver the company report.')
        def probe(command):
            return host.hook(dict(hook_event_name='PreToolUse', cwd=str(root), session_id='reader',
                             tool_name='Bash', tool_input=dict(command=command)), 'claude')
        self.assertEqual(probe('ls '+str(root)), {})
        result = probe(command)['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn('approved: PENDING', result['permissionDecisionReason'])
        self.assertEqual(probe(command), {})
        other = ('ls '+str(ROOT/'scripts') if '.goal/store' in command else 'ls .goal/store')
        self.assertIn('approved: PENDING', probe(other)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(other), {})
        help_command = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), '--help'])
        self.assertEqual(probe(help_command+'; echo extra'), {})
        help_command += ' 2>&1 | head -60'
        self.assertIn('approved: PENDING', probe(help_command)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(help_command), {})
        self.assertFalse((root/'.goal/goal.md').exists())

    def test_combined_help_after_draft_returns_a_fresh_map_without_changing_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'init', '--project', str(root)],
                           check=True, capture_output=True)
            host.begin(root, 'claude', 'reader', request='Deliver the company report.')
            (root/'.goal/goal.md').write_text('approved: PENDING\n')
            def probe(command):
                return host.hook(dict(hook_event_name='PreToolUse', cwd=str(root), session_id='reader',
                                 tool_name='Bash', tool_input=dict(command=command)), 'claude')
            command = '; echo ---; '.join(shlex.join([sys.executable, '-I', str(ROOT/'scripts'/name), '--help'])
                            + ' 2>&1 | head -40' for name in ['goal_context.py','goal_host.py'])
            self.assertEqual(probe(command + '; echo unrelated'), {})
            self.assertIn('show', probe(command)['hookSpecificOutput']['permissionDecisionReason'])
            self.assertEqual(probe(command), {})

    def test_only_new_subset_repairs_earn_another_continuation(self):
        row = dict(artifact='before', contract='a', iteration=1, controller=['claude','c',None],
                   tool_use_id='checked', checks=['AC-1'], open_checks=['AC-1'],
                   observation=dict(cases={'AC-1': dict(all=list('abc'), failed=list('abc'))}))
        current = dict(row, artifact='after', trend='advanced',
                       observation=dict(cases={'AC-1': dict(all=list('abc'), failed=['a'])}))
        self.assertTrue(host.repair_advanced(row, current))
        for change in (dict(artifact='before'), dict(controller=['claude','d',None]),
                       dict(contract='b'), dict(trend='no-new-pass'), dict(regressed_checks=['AC-2']),
                       dict(observation=row['observation']), dict(observation=dict(cases={})),
                       dict(open_checks=[])):
            self.assertFalse(host.repair_advanced(row, dict(current, **change)))

    def test_clear_consumes_invalid_input_without_a_model_or_state_change(self):
        with tempfile.TemporaryDirectory() as project:
            payload = dict(hook_event_name='UserPromptSubmit', prompt='/goal-loop-host:goal-loop clear',
                           cwd=project, session_id='controller')
            for change in ({'session_id': None}, {'cwd': None}, {'agent_id': 'child'},
                           {'prompt': '/goal-loop-host:goal-loop clear --project .'},
                           {'prompt': '/goal-loop-host:goal-loop clear and start another task'}):
                with self.subTest(change=change):
                    result = host.hook(dict(payload, **change), 'claude')
                    self.assertEqual(result['decision'], 'block')
                    self.assertIn('Clear did not finish', result['reason'])
                    self.assertFalse((Path(project)/'.goal').exists())

    def test_controls_and_aliases_never_initialize_or_capture_a_goal(self):
        with tempfile.TemporaryDirectory(prefix='goal-control-prompts-') as directory:
            root = Path(directory)
            for prefix, backend in (('/goal-loop', 'claude'), ('/goal-loop-host:goal-loop', 'claude'),
                                    ('$goal-loop', 'codex'), ('$goal-loop:goal-loop', 'codex')):
                for word in ('', *commands.COMMANDS, *commands.ALIASES, '-h', '--help', 'resume --run'):
                    with self.subTest(prefix=prefix, word=word):
                        output = host.hook(dict(hook_event_name='UserPromptSubmit', session_id='actual-session',
                            cwd=directory, prompt=prefix+(' '+word if word else '')), backend)
                        self.assertEqual(output['decision'], 'block')
                        self.assertNotIn('hookSpecificOutput', output)
                        if word == 'clear':
                            self.assertIn('No active goal', output['reason'])
                        elif word in ('resume', 'continue', '继续', 'recover', 'check', 'resume --run'):
                            self.assertIn('did not finish', output['reason'])
                        else:
                            self.assertIsInstance(json.loads(output['reason']), dict)
                        self.assertFalse((root/'.goal').exists())

    def test_invalid_management_arguments_are_consumed_by_both_hosts(self):
        with tempfile.TemporaryDirectory(prefix='goal-control-args-') as directory:
            for prefix, backend in (('/goal-loop', 'claude'), ('$goal-loop', 'codex')):
                for tail in ('clear extra', 'clear --project', 'clear --project relative',
                             'clear --project "unterminated', 'resume --auto', 'continue --run extra',
                             'resume; echo injected', 'status --project /tmp', 'pause more',
                             'check --run', 'recover more', 'doctor more', 'help more', '--bogus'):
                    with self.subTest(prefix=prefix, tail=tail):
                        output = host.hook(dict(hook_event_name='UserPromptSubmit', session_id='actual-session',
                            cwd=directory, prompt=prefix+' '+tail), backend)
                        self.assertEqual(output['decision'], 'block')
                        self.assertIn('did not finish', output['reason'])
                        self.assertFalse((Path(directory)/'.goal').exists())

    def test_help_doctor_and_empty_status_are_read_only(self):
        with tempfile.TemporaryDirectory(prefix='goal-empty-controls-') as directory:
            for action in ('help', 'doctor', 'status', 'pause', 'clear'):
                result = subprocess.run([sys.executable, '-I', str(CLI), action, '--project', directory],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
                self.assertFalse((Path(directory)/'.goal').exists())
            self.assertEqual(commands.doctor()['version'], (ROOT/'VERSION').read_text().strip())


class GoalCommands(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ContextActions()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = self.f.project.resolve()
        self.state = self.root/'.goal'
        self.backend, self.session = 'claude', 'actual-controls-fixture'
        host.begin(self.root, self.backend, self.session, 120, request='Deliver the exact answer bytes.')
        contract = self.f.view()['author_contract']['template'].replace('<outcome>', 'Deliver the exact answer bytes.').replace(
            '<yes/no statement>', 'answer matches the independent expectation').replace('<command>', 'python3 check.py')
        (self.state/'goal.md').write_text(contract)
        (self.root/'check.py').write_text('from pathlib import Path\nraise SystemExit(0 if Path("answer").read_bytes()==b"correct" else 1)\n')
        (self.root/'answer').write_bytes(b'correct')
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | files=answer\n')
        self.f.execute(self.f.view(), 'verify')
        self.f.execute(self.f.view(), 'stamp')

    def cli(self, action, expected=0, *, env=None, session=None):
        argv = [sys.executable, '-I', str(CLI), action, '--project', str(self.root)]
        if action == 'resume':
            argv += ['--backend', self.backend, '--session', session or self.session]
        result = subprocess.run(argv, capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result

    def budget_bytes(self):
        return {name:(self.state/name).read_bytes() for name in ('runner.json', 'runner.clock', 'runner.deadline')}

    def test_clear_targets_the_explicit_bound_project_from_a_different_launcher_directory(self):
        with tempfile.TemporaryDirectory(prefix='goal-clear-launcher-') as launcher:
            prompt = '/goal-loop-host:goal-loop clear --project ' + shlex.quote(str(self.root))
            payload = dict(cwd=launcher, session_id=self.session, hook_event_name='UserPromptSubmit', prompt=prompt)
            reply = host.hook(payload, self.backend)
            self.assertEqual(reply['decision'], 'block')
            archive = next((self.state/'history').iterdir())
            self.assertIn(str(archive), reply['reason'])
            self.assertTrue((archive/'runner.json').is_file())
            self.assertFalse((self.state/'runner.json').exists())
            self.assertFalse((Path(launcher)/'.goal').exists())

    def test_clear_for_an_unbound_session_leaves_the_launcher_goal_unchanged(self):
        session = 'different-launcher-session'
        prompt = host.hook(dict(cwd=str(self.root), session_id=session, hook_event_name='UserPromptSubmit',
                                prompt='/goal-loop-host:goal-loop clear'), self.backend)
        result = subprocess.run(shlex.split(commands.command('clear', self.root, self.backend, session)),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertFalse((self.state/'control.json').exists())
        self.assertFalse((self.state/'history').exists())
        self.assertEqual(prompt['decision'], 'block')
        self.assertIn('not bound', prompt['reason'])

    def test_historical_controller_cannot_clear_a_resumed_run(self):
        newer = 'new-controller'
        commands.resume(self.root, self.backend, newer, with_context=False)
        reply = host.hook(dict(cwd=str(self.root), session_id=self.session, hook_event_name='UserPromptSubmit',
                               prompt='/goal-loop-host:goal-loop clear'), self.backend)
        self.assertEqual(reply['decision'], 'block')
        self.assertIn('another controller', reply['reason'])
        self.assertEqual(commands.status(self.root)['state'], 'active')
        self.assertFalse((self.state/'history').exists())

    def test_fresh_session_can_archive_an_explicit_released_project(self):
        host.end(self.root, self.session, self.backend)
        payload = dict(cwd=str(self.root), session_id='fresh', hook_event_name='UserPromptSubmit',
                       prompt='/goal-loop-host:goal-loop clear --project '+shlex.quote(str(self.root)))
        self.assertIn('Archived', host.hook(payload, self.backend)['reason'])
        self.assertTrue(next((self.state/'history').glob('*/runner.json')).is_file())

    @unittest.skipUnless(shutil.which('claude-haha'), 'cc-haha CLI required')
    def test_cc_haha_management_receipts_with_zero_model_turns(self):
        with tempfile.TemporaryDirectory(prefix='goal-clear-native-') as directory:
            temp = Path(directory)
            config, plugin = temp/'config', temp/'plugin'
            config.mkdir()
            subprocess.run([sys.executable, '-I', ROOT/'scripts/goal_install.py', 'plugin', '--output', plugin],
                           check=True, capture_output=True)
            launcher = temp/'other launcher'
            launcher.mkdir()
            env = dict(os.environ, CLAUDE_CONFIG_DIR=str(config), ANTHROPIC_BASE_URL='http://127.0.0.1:1',
                       ANTHROPIC_API_KEY='test', ANTHROPIC_AUTH_TOKEN='test', API_MAX_RETRIES='0',
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
            alias = temp/'project with spaces'
            alias.symlink_to(self.root, target_is_directory=True)
            for action in ('help', '-h', '--help', 'doctor', '', 'status', 'check', 'pause', 'recover', 'resume',
                           'continue', '继续', 'resume --auto', 'clear --project='+shlex.quote(str(alias))):
                with self.subTest(action=action):
                    native_session = str(uuid.uuid4())
                    if action in ('pause', 'recover', 'check'):
                        commands.resume(self.root, self.backend, native_session, with_context=False)
                    run = subprocess.run([shutil.which('claude-haha'), '-p', '--session-id', native_session, '--verbose',
                        '--output-format', 'stream-json', '--plugin-dir', plugin, '--', '/goal-loop-host:goal-loop '+action],
                        cwd=launcher if action.startswith('clear ') else self.root, env=env,
                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    receipt = json.loads(run.stdout.splitlines()[-1])
                    self.assertEqual((receipt['num_turns'], receipt['modelUsage']), (0, {}))
                    if action == 'pause':
                        self.assertEqual(commands.status(self.root)['state'], 'paused')
                    elif action in ('resume', 'continue', '继续'):
                        row = host.load(host.session_path(host.folder(self.root)[1], 'claude', native_session))
                        self.assertEqual(row['request'], 'Deliver the exact answer bytes.')
                        self.assertEqual(host.goal_control(self.root)['mode'], 'active')
            self.assertEqual(len(list((self.state/'history').glob('*/runner.json'))), 1)
            self.assertFalse((self.state/'runner.json').exists())
            self.assertEqual((self.root/'answer').read_bytes(), b'correct')

    def test_terminal_resume_auto_and_flag_validation(self):
        before = self.budget_bytes()
        base = [sys.executable, '-I', CLI, 'resume', '--project', self.root]
        for options in (['--backend', 'claude'], ['--session', self.session], ['--aut'], ['--run']):
            rejected = subprocess.run([*base, *options], capture_output=True, text=True, timeout=15)
            self.assertEqual(rejected.returncode, 2, rejected.stdout+rejected.stderr)
        resume = subprocess.run([*base, '--backend', self.backend, '--session', self.session, '--auto'],
                                capture_output=True, text=True, check=True, timeout=20)
        result = json.loads(resume.stdout)
        self.assertTrue(result['resumed'])
        self.assertTrue(result['context']['binding']['auto'])
        self.assertEqual(self.budget_bytes(), before)

    def test_same_project_check_retains_host_permissions(self):
        prefix = 'cd '+shlex.quote(str(self.root))+' && '
        event = dict(hook_event_name='PreToolUse', cwd=str(self.root), session_id=self.session,
                     tool_name='Bash', tool_use_id='approved-check')
        def observe(command, **fields):
            reply = host.hook(dict(event, tool_input=dict(command=command), **fields), self.backend)
            return reply.get('hookSpecificOutput', {})
        step = observe(prefix+'python3 check.py')
        self.assertEqual(step['updatedInput']['command'], 'python3 check.py')
        self.assertNotIn('permissionDecision', step)
        for suffix in ('python3 check.py && echo extra', 'python3 check.py; echo $?', 'python3 other.py'):
            self.assertNotIn('updatedInput', observe(prefix+suffix))
        self.assertNotIn('updatedInput', observe(prefix+'python3 check.py', permission_mode='plan'))

    def test_mistyped_ledger_path_does_not_request_external_access(self):
        for name in ('work-plan.md', 'runner.json', 'evidence/host/prompt.json'):
            path = self.root/'missing-project/.goal'/name
            result = host.hook(dict(hook_event_name='PreToolUse', cwd=str(self.root), session_id=self.session,
                      tool_name='Read', tool_input=dict(file_path=str(path)), tool_use_id='typo'), self.backend)
            self.assertEqual(result['hookSpecificOutput']['permissionDecision'], 'deny')
            self.assertIn(str(self.root/'.goal'/name), result['hookSpecificOutput']['permissionDecisionReason'])
            self.assertFalse(path.exists())
        self.assertIsNone(host.misplaced_project_file(self.root, dict(tool_name='Read',
                          tool_input=dict(file_path=str(self.root/'other/input.md')))))
        source = self.root/'input.tsv'
        source.write_text('order\tvalue\n')
        missing = self.root.parent/'wrong-prefix'/self.root.name/source.name
        read = dict(tool_name='Read', tool_input=dict(file_path=str(missing)))
        hint = host.misplaced_project_file(self.root, read)['hookSpecificOutput']
        self.assertIn(str(source), hint['permissionDecisionReason'])
        self.assertNotIn('updatedInput', hint)
        self.assertIsNone(host.misplaced_project_file(self.root, dict(read, tool_name='Write')))
        self.assertIsNone(host.misplaced_project_file(self.root, dict(tool_name='Read',
                          tool_input=dict(file_path=str(self.root.parent/'foreign'/source.name)))))

    def worker(self, *, attach=True):
        graph = self.root/'graph.json'
        graph.write_text(json.dumps(dict(version=1, context={}, capacity=1, inputs=[], instruments=[],
            jobs=[dict(id='T1', files=['answer'], deps=[], check=['true'])], final_check=['true'])))
        wave = host.crew.begin(self.root, graph, 'crew', 'controls-worker')
        item = host.prepare(self.root, wave, 'T1')
        if attach:
            host.attach(self.root, item['ticket'], {'agentId':'controlled-worker'})
        return item

    def hook(self, command, agent=None):
        payload = dict(hook_event_name='PreToolUse', session_id=self.session, cwd=str(self.root),
                       tool_name='Bash', tool_input={'command':command})
        if agent:
            payload['agent_id'] = agent
        return host.hook(payload, self.backend)

    def test_status_reads_effective_host_budget_without_modifying_any_files(self):
        before = {str(p):p.read_bytes() for p in self.state.rglob('*') if p.is_file()}
        value = json.loads(self.cli('status').stdout)
        self.assertEqual(value['state'], 'active')
        self.assertGreater(value['remaining_seconds'], 0)
        self.assertLess(value['remaining_seconds'], 120)
        self.assertFalse(value['completion_verified'])
        old = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'status', '--project', str(self.root)],
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(old.returncode, 0, old.stdout+old.stderr)
        self.assertNotIn('time_left=off', old.stdout)
        self.assertEqual(before, {str(p):p.read_bytes() for p in self.state.rglob('*') if p.is_file()})

    def test_old_close_cannot_continue_after_pause_and_same_id_resume(self):
        view, _ = self.f.request(claim='no', correct=False)
        payload = dict(cwd=str(self.root), session_id=self.session)
        host.hook(dict(payload, hook_event_name='PreToolUse', tool_name='Bash',
                       tool_input=dict(command=view['actions']['close']['command'])), self.backend)
        self.f.execute(self.f.view(), 'close', expected=2)
        self.cli('pause')
        self.cli('resume')
        reply = host.hook(dict(payload, hook_event_name='Stop', last_assistant_message='Old round.'), self.backend)
        self.assertEqual(reply, {})

    def test_resume_does_not_move_a_pinned_run_to_a_different_build(self):
        from unittest.mock import patch
        before = self.budget_bytes()
        with patch.object(host, 'origin_prompt', return_value={'build_sha256':'old'}), \
             patch.object(host, 'observed_build', return_value='new'):
            result, code = commands.resume(self.root, self.backend, 'replacement')
        self.assertEqual((code, result['state'], result['resumed']), (3, 'runtime-mismatch', False))
        self.assertEqual(self.budget_bytes(), before)
        self.assertEqual(commands.status(self.root)['state'], 'active')

    def test_active_resume_preserves_owner_and_map(self):
        initial = self.f.view()
        owner_path = host.session_path(self.state/'evidence/host', self.backend, self.session)
        owner = owner_path.read_bytes()
        before = (self.state/'store/commits/current').read_bytes()
        result = json.loads(self.cli('resume').stdout)
        self.assertTrue(result['resumed'])
        self.assertEqual(owner_path.read_bytes(), owner)
        self.assertEqual((self.state/'store/commits/current').read_bytes(), before)
        self.assertEqual(self.f.view()['revision'], initial['revision'])

    def test_native_pause_is_immediate_and_unowned_session_cannot_clear_it(self):
        payload = dict(hook_event_name='UserPromptSubmit', session_id=self.session, cwd=str(self.root))
        reply = host.hook(dict(payload, prompt='/goal-loop-host:goal-loop pause'), self.backend)
        self.assertEqual(commands.status(self.root)['state'], 'paused')
        self.assertEqual(reply['decision'], 'block')
        self.check_paused_owner(payload)

    def test_paused_controller_retains_archive_ownership(self):
        self.cli('pause')
        self.check_paused_owner(dict(hook_event_name='UserPromptSubmit', cwd=str(self.root)))

    def check_paused_owner(self, payload):
        denied = host.hook(dict(payload, session_id='other-controller',
            prompt='/goal-loop-host:goal-loop clear --project '+shlex.quote(str(self.root))), self.backend)
        self.assertTrue((self.state/'runner.json').is_file(), denied['reason'])
        self.assertFalse((self.state/'history').exists())
        allowed = host.hook(dict(payload, session_id=self.session, prompt='/goal-loop-host:goal-loop clear'), self.backend)
        self.assertIn('Archived', allowed['reason'])

    def test_late_session_end_for_a_reused_identity_does_not_revoke_new_work(self):
        self.cli('pause')
        rebound = json.loads(self.cli('resume').stdout)['host']
        record = host.session_path(self.state/'evidence/host', self.backend, self.session)
        event = dict(hook_event_name='SessionEnd', session_id=self.session, cwd=str(self.root))
        for extra in ({}, dict(binding_id='earlier')):
            self.assertEqual(host.hook(dict(event, **extra), self.backend), {})
            self.assertEqual(host.load(record), rebound)
        self.assertEqual(host.hook(dict(event, binding_id=rebound['binding_id']), self.backend), {})
        self.assertFalse(host.load(record)['active'])

    def test_automatic_graph_cannot_expand_an_active_controllers_work_plan(self):
        proposals = self.state/'proposals'
        proposals.mkdir(exist_ok=True)
        graph = dict(version=2, context={}, capacity=2, inputs=[], instruments=[], final_check=['true'],
                     jobs=[dict(id='T'+str(i), files=[name], inputs=[], deps=[], check=['true'])
                           for i, name in enumerate(('answer','unapproved'),1)])
        (self.state/'interfaces.md').write_text('No shared writes.\n')
        (proposals/'crew.json').write_text(json.dumps(graph))
        view = self.f.view()
        self.assertIn('plan', view['actions'])
        self.assertNotIn('begin-wave', view['actions'])
        self.assertNotIn('wave_scope', view['execution_route'])
        self.assertFalse(list((self.state/'evidence/crew').glob('*.json')))

    def test_pause_resume_same_session_preserves_budget_request_and_invalidates_old_map(self):
        original, old = self.budget_bytes(), self.f.view()
        self.cli('pause')
        self.assertEqual(commands.status(self.root)['state'], 'paused')
        view = self.f.view()
        self.assertTrue(view['paused'])
        self.assertNotIn('verify', view['actions'])
        with self.assertRaisesRegex(ValueError, 'paused'):
            host.begin(self.root, self.backend, self.session, 10000)
        resumed = json.loads(self.cli('resume').stdout)
        self.assertTrue(resumed['resumed'])
        self.assertEqual(resumed['host']['request'], 'Deliver the exact answer bytes.')
        self.assertEqual(self.budget_bytes(), original)
        self.assertIn('verify', resumed['context']['actions'])
        self.f.execute(old, 'verify', expected=4)

    def test_resume_in_new_real_session_keeps_original_request_and_enter_selects_current(self):
        original = self.budget_bytes()
        self.cli('pause')
        result = json.loads(self.cli('resume', session='new-actual-session').stdout)
        self.assertEqual(result['host']['session'], 'new-actual-session')
        self.assertEqual(result['host']['request'], 'Deliver the exact answer bytes.')
        self.assertEqual(self.budget_bytes(), original)
        view, _ = self.f.request()
        self.f.execute(view, 'close')
        value = host.enter(self.root, 9999)
        self.assertEqual(value['session'], 'new-actual-session')
        self.assertEqual(value['run'], result['host']['run'])
        self.assertEqual(json.loads((self.state/'runner.json').read_bytes())['deadline'],
                         json.loads(original['runner.json'])['deadline'])
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id='unbound-actual-session',
                       cwd=str(self.root), prompt='/goal-loop another real prompt'), self.backend)
        with self.assertRaisesRegex(ValueError, 'ambiguous recorded host identity'):
            host.enter(self.root, 60)

    def test_resume_uses_run_origin_across_rephrased_followups(self):
        original = 'Deliver the exact answer bytes.'
        followup = '/goal-loop-host:goal-loop 在当前仓库下继续交付原来的答案。'
        host.end(self.root, self.session, self.backend)
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id='followup', cwd=str(self.root),
                       prompt=followup), self.backend)
        host.begin(self.root, self.backend, 'followup')
        host.end(self.root, 'followup', self.backend)
        before = self.budget_bytes()
        folder = host.folder(self.root)[1]
        receipt = host.session_path(folder, self.backend, 'followup', 'prompt')
        self.assertEqual(host.load(receipt)['request'], followup)
        for session in ('new-owner', 'followup', 'followup', self.session):
            result = json.loads(self.cli('resume', session=session).stdout)
            self.assertEqual(result['host']['request'], original)
            self.assertEqual(host.enter(self.root)['request'], original)
            self.assertEqual(host.load(receipt)['request'], followup)
            self.assertEqual(self.budget_bytes(), before)

    def test_unresolved_request_conflict_does_not_pause_or_cancel_live_work(self):
        item = self.worker()
        origin = host.session_path(host.folder(self.root)[1], self.backend, self.session)
        missing = host.load(origin)
        del missing['request']
        host.save(origin, missing)
        host.begin(self.root, self.backend, 'one', request='Deliver A')
        host.begin(self.root, self.backend, 'two', request='Deliver B')
        before = {p:p.read_bytes() for p in self.state.rglob('*') if p.is_file()}
        with self.assertRaisesRegex(ValueError, 'conflicting original requests'):
            commands.resume(self.root, self.backend, 'other', with_context=False)
        self.assertFalse(Path(item['cancel_file']).exists())
        self.assertEqual({p:p.read_bytes() for p in self.state.rglob('*') if p.is_file()}, before)

    def test_legacy_request_aliases_do_not_change_embedded_text(self):
        run = dict(run='legacy')
        text = 'Test exact bytes\n  keep  two spaces'
        rows = [dict(run='legacy', backend='claude', session=str(i), request=request)
                for i, request in enumerate((text, '/goal-loop-host:goal-loop '+text.replace('\n','\r\n'),
                                              '$goal-loop '+text+'\n', '/goal-loop '+text))]
        self.assertEqual(commands.original_request(self.root, run, rows), text)
        rows[-1]['request'] = text.replace('keep  two', 'keep two')
        with self.assertRaisesRegex(ValueError, 'conflicting original requests'):
            commands.original_request(self.root, run, rows)

    def test_active_followup_resume_keeps_worker_and_corrects_objective(self):
        host.end(self.root, self.session, self.backend)
        session = 'already-running'
        host.begin(self.root, self.backend, session, request='Continue previous work')
        item = self.worker()
        result, code = commands.resume(self.root, self.backend, session, with_context=False)
        self.assertEqual((code, result['already_active']), (0, True))
        self.assertEqual(host.enter(self.root)['request'], 'Deliver the exact answer bytes.')
        self.assertFalse(Path(item['cancel_file']).exists())

    def test_external_worker_without_launch_callback_stays_fenced_until_ack(self):
        item = self.worker(attach=False)
        host.end(self.root, self.session, self.backend)
        self.assertTrue(Path(item['cancel_file']).exists())
        paused, code = commands.resume(self.root, self.backend, 'next', with_context=False)
        self.assertEqual((code, paused['cancellation_pending'][0]['ticket']), (3, item['ticket']))
        self.assertEqual(commands.clear(self.root)[1], 3)
        host.attach(self.root, item['ticket'], {'agentId':'deferred'})
        host.reconcile(self.root, {'agentId':'deferred', 'status':'interrupted'}, self.session, self.backend)
        self.assertEqual(commands.resume(self.root, self.backend, 'next', with_context=False)[1], 0)

    def test_end_releases_unlaunched_hook_worker_and_wave_slot(self):
        host.end(self.root, self.session, self.backend)
        session = 'worker-controller'
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(self.root),
                       prompt='/goal-loop Continue this task'), self.backend)
        host.begin(self.root, self.backend, session)
        ticket = self.worker(attach=False)
        path = host.folder(self.root)[1]
        marker = self.root/'unexpected'
        attempt = subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host_command.py'), str(self.root),
                                  ticket['ticket'], '--', 'touch', str(marker)], capture_output=True, timeout=10)
        self.assertNotEqual(attempt.returncode, 0)
        self.assertFalse(marker.exists())
        for _ in range(2):
            host.end(self.root, session, self.backend)
        row = host.get(path, ticket['ticket'])[1]
        self.assertEqual((row['phase'], row['receipts']), ('cancelled', []))
        self.assertFalse(Path(ticket['cancel_file']).exists())
        self.assertFalse(commands.status(self.root)['workers'])
        job = host.crew.load(host.crew.Wave(self.root, row['wave']).path)['jobs']['T1']
        self.assertEqual(job['fault']['kind'], 'not-dispatched')
        self.assertIsNone(job['started'])
        self.assertIsNone(job['result'])
        self.assertEqual(commands.resume(self.root, self.backend, session, with_context=False)[1], 0)
        with self.assertRaisesRegex(ValueError, 'not dispatched'):
            host.attach(self.root, ticket['ticket'], {'agentId':'late'})
        with self.assertRaisesRegex(ValueError, 'not active'):
            host.ready(self.root, ticket['ticket'])
        self.assertEqual(commands.clear(self.root)[1], 0)

    def test_pause_reclaims_legacy_native_reservation_but_keeps_cancellation_evidence(self):
        host.end(self.root, self.session, self.backend)
        session = 'legacy-native'
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(self.root),
                       prompt='/goal-loop Deliver the exact answer bytes.'), self.backend)
        host.begin(self.root, self.backend, session)
        item = self.worker(attach=False)
        path = host.folder(self.root)[1]
        target, row = host.get(path, item['ticket'])
        row.pop('hook_dispatch')
        token = Path(row['cancel_file'])
        token.write_text('cancel-requested\n')
        host.save(target, dict(row, outcome='cancel-requested'))
        self.assertEqual(commands.pause(self.root)['cancellation_pending'], [])
        self.assertEqual(host.load(target)['cancellation_basis'], 'worker-never-dispatched')
        self.assertEqual(token.read_text(), 'cancel-requested\n')
        self.assertEqual(commands.resume(self.root, self.backend, 'new-controller', with_context=False)[1], 0)
        proposals = self.state/'proposals'
        proposals.mkdir(exist_ok=True)
        shutil.copyfile(self.root/'graph.json', proposals/'crew.json')
        actions = self.f.view()['actions']
        self.assertNotIn('attach-T1', actions)
        self.assertNotIn('prepare-T1', actions)
        self.assertIn('finish-wave', actions)

    def test_expired_resume_never_reopens_or_renews_the_run(self):
        self.cli('pause')
        host.budget.adopt_host(self.state, host.capture(self.backend, self.session, 'tool'), .1)
        time.sleep(.12)
        original = self.budget_bytes()
        result = json.loads(self.cli('resume', expected=3).stdout)
        self.assertFalse(result['resumed'])
        self.assertEqual(result['state'], 'expired')
        self.assertEqual(self.budget_bytes(), original)
        self.assertEqual(commands.status(self.root)['state'], 'paused')

    def test_ordinary_stop_requires_a_new_failed_close_in_the_current_turn(self):
        view, _ = self.f.request(claim='no', correct=False)
        command = view['actions']['close']['command']
        payload = dict(session_id=self.session, cwd=str(self.root))
        stop = dict(payload, hook_event_name='Stop', last_assistant_message='Round booked.')
        self.assertEqual(host.hook(dict(payload, hook_event_name='PreToolUse', tool_name='Bash',
                                        tool_input={'command':command}), self.backend), {})
        self.assertEqual(host.hook(stop, self.backend), {})
        self.f.execute(self.f.view(), 'close', expected=2)
        self.assertEqual(host.hook(dict(stop, permission_mode='plan'), self.backend), {})
        self.assertEqual(host.hook(dict(stop, agent_id='child'), self.backend), {})
        context = host.module('goal_context')
        actual = context.show(self.root)
        modules = host.module
        with patch.object(host, 'module', side_effect=lambda name: context if name=='goal_context' else modules(name)):
            for route in (None, context.feedback.decide(dict(in_flight=True)), dict(actual['execution_route'], revision='old')):
                with patch.object(context, 'compile_view', return_value=(dict(actual, execution_route=route), {})):
                    self.assertEqual(host.hook(stop, self.backend), {})
        self.assertEqual(host.hook(stop, self.backend)['decision'], 'block')
        self.assertEqual(host.hook(dict(stop, stop_hook_active=True), self.backend), {})
        host.hook(dict(payload, hook_event_name='UserPromptSubmit', prompt='What is the status?'), self.backend)
        self.assertEqual(host.hook(stop, self.backend), {})

    def test_stop_must_wait_for_external_worker_without_native_child_identity(self):
        view, _ = self.f.request(claim='no', correct=False)
        command = view['actions']['close']['command']
        payload = dict(session_id=self.session, cwd=str(self.root))
        stop = dict(payload, hook_event_name='Stop', last_assistant_message='Round booked.')
        self.assertEqual(host.hook(dict(payload, hook_event_name='PreToolUse', tool_name='Bash',
                                       tool_input={'command':command}), self.backend), {})
        self.f.execute(self.f.view(), 'close', expected=2)
        folder = self.state/'evidence/host'
        current = host.active(folder,self.root)
        key = uuid.uuid4().hex
        target = folder/('attempt-'+key+'.json')
        row = dict(version=1, run=current['run'],id=key,backend=self.backend,session=self.session,
                   project=str(self.root),wave=None,task=None,agent_id=None,call_id=None,ready=None,
                   phase='delegated',outcome='running',delegated=dict(status='sending'))
        host.save(target, row)
        reply = host.hook(stop, self.backend)
        self.assertFalse(reply.get('decision') == 'block' and 'Continue the authorized repair' in reply.get('reason',''),
                         'WAIT_CONFLICT: ordinary Stop prompted a second repair')
        self.assertEqual(reply, {})
        host.save(target, dict(row,phase='returned',outcome='returned',delegated=dict(status='returned')))
        self.assertEqual(host.hook(stop,self.backend)['decision'],'block')
        self.assertEqual(host.hook(stop,self.backend), {})

    def test_pause_cancels_real_owned_process_but_waits_for_native_terminal_before_resume(self):
        item = self.worker()
        marker = self.root/'answer'
        code = ('import time; from pathlib import Path\np=Path(%r)\n'
                'while True:\n with p.open("ab") as f: f.write(b"x"); f.flush()\n time.sleep(.02)\n') % str(marker)
        process = subprocess.Popen([sys.executable, '-I', str(ROOT/'scripts/goal_host_command.py'),
            str(self.root), item['ticket'], '--', sys.executable, '-I', '-c', code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        until = time.monotonic()+5
        while marker.stat().st_size <= len(b'correct'):
            self.assertIsNone(process.poll())
            self.assertLess(time.monotonic(), until)
            time.sleep(.02)
        paused = json.loads(self.cli('pause').stdout)
        self.assertEqual(paused['cancellation_pending'][0]['agent_id'], 'controlled-worker')
        out, err = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 130, out+err)
        stopped = marker.read_bytes()
        time.sleep(.08)
        self.assertEqual(marker.read_bytes(), stopped)
        self.assertEqual(self.hook(item['owned_ready_command'], 'controlled-worker')['hookSpecificOutput']['permissionDecision'], 'deny')
        self.cli('resume', expected=3)
        row = host.get(host.folder(self.root)[1], item['ticket'])[1]
        self.assertEqual(row['phase'], 'prepared', 'a cancellation request was falsely treated as terminal')
        host.reconcile(self.root, {'agentId':'controlled-worker', 'status':'interrupted'}, self.session, self.backend)
        self.assertTrue(json.loads(self.cli('resume').stdout)['resumed'])

    def test_clear_waits_for_actual_terminal_and_keeps_worker_evidence(self):
        item = self.worker()
        first = json.loads(self.cli('clear', expected=3).stdout)
        self.assertFalse(first['cleared'])
        self.assertTrue((self.state/'runner.json').exists())
        self.assertEqual(host.get(host.folder(self.root)[1], item['ticket'])[1]['phase'], 'prepared')
        host.reconcile(self.root, {'agentId':'controlled-worker', 'status':'interrupted'}, self.session, self.backend)
        archive = Path(json.loads(self.cli('clear').stdout)['archive'])
        row = host.load(archive/'evidence/host'/('attempt-'+item['ticket'].split(':')[0]+'.json'))
        self.assertEqual(row['phase'], 'cancelled')

    def test_clear_archives_same_inode_and_new_goal_gets_new_run_with_old_budget_preserved(self):
        original = self.budget_bytes()
        inode = self.state.stat().st_ino
        digest = subprocess.check_output(['bash', str(ROOT/'scripts/goal_gate.sh'), '--digest', '--project', str(self.root)])
        archive = Path(json.loads(self.cli('clear').stdout)['archive'])
        self.assertEqual(self.state.stat().st_ino, inode)
        self.assertEqual(host.load(archive/'.archive.json')['head'],
                         json.loads((archive/'store/commits/current').read_bytes())['head'])
        self.assertEqual((archive/'runner.json').read_bytes(), original['runner.json'])
        self.assertEqual((self.root/'answer').read_bytes(), b'correct')
        self.assertEqual(commands.status(self.root)['state'], 'none')
        self.assertEqual(digest, subprocess.check_output(['bash', str(ROOT/'scripts/goal_gate.sh'), '--digest', '--project', str(self.root)]))
        self.assertEqual(self.f.view()['next'], 'initialize-ledger')
        # The actual next prompt initializes in the retained directory.
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id=self.session,
                       cwd=str(self.root), prompt='/goal-loop-host:goal-loop Deliver the next artifact'), self.backend)
        fresh = host.enter(self.root, 120)
        self.assertNotEqual(fresh['run'], json.loads(original['runner.json'])['run'])
        self.assertEqual((archive/'runner.json').read_bytes(), original['runner.json'])
        self.assertEqual(self.state.stat().st_ino, inode)

    def test_clear_refuses_live_runner_and_policy_directory_locks(self):
        policy = self.state/'proposals/policy'; policy.mkdir(parents=True)
        lock = self.state/'store/runner.lock'; lock.touch()
        for path in (lock, policy):
            with self.subTest(path=path):
                fd = os.open(path, os.O_RDONLY)
                try:
                    host.store.fcntl.flock(fd, host.store.fcntl.LOCK_SH)
                    result = self.cli('clear', expected=4)
                    self.assertIn('still owns', result.stderr)
                    self.assertTrue((self.state/'runner.json').exists())
                    self.assertFalse((self.state/'clear-pending.json').exists())
                finally:
                    os.close(fd)

    def test_interrupted_clear_recovers_same_archive_without_replaying_checks(self):
        original = self.budget_bytes()
        env = dict(os.environ, GOAL_COMMAND_FAULT='moved-evidence')
        self.cli('clear', expected=91, env=env)
        pending = host.load(self.state/'clear-pending.json')
        self.assertEqual(self.f.view()['next'], 'recover-clear')
        denied = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'init', '--project', str(self.root)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(denied.returncode, 4)
        self.assertIn('clear-recovery-required', denied.stderr)
        recovered = json.loads(self.cli('recover').stdout)
        self.assertEqual(Path(recovered['archive']), self.state/pending['archive'])
        self.assertEqual((Path(recovered['archive'])/'runner.json').read_bytes(), original['runner.json'])
        self.assertFalse((self.state/'clear-pending.json').exists())

    def test_clear_after_archive_publication_recovers_via_original_controller_recover(self):
        self.cli('clear', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='archive-published'))
        def recover(session):
            return host.hook(dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(self.root),
                                  prompt='/goal-loop-host:goal-loop recover'), self.backend)
        self.assertIn('not bound', recover('another-session')['reason'])
        self.assertTrue((self.state/'clear-pending.json').exists())
        result = recover(self.session)
        self.assertEqual(result['decision'], 'block')
        self.assertTrue(json.loads(result['reason'])['history_retained'])
        self.assertFalse((self.state/'clear-pending.json').exists())

    def test_clear_journal_before_any_move_is_recoverable(self):
        original = self.budget_bytes()
        self.cli('clear', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='clear-prepared'))
        self.assertTrue((self.state/'runner.json').exists())
        recovered = json.loads(self.cli('recover').stdout)
        self.assertEqual((Path(recovered['archive'])/'runner.json').read_bytes(), original['runner.json'])
        self.assertFalse(json.loads(self.cli('recover').stdout)['recovered'])

    def test_clear_after_moving_the_store_still_fences_new_goal_entry_and_recovers(self):
        self.cli('clear', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='moved-store'))
        self.assertFalse((self.state/'store').exists())
        with self.assertRaisesRegex(ValueError, 'clear-recovery-required'):
            host.begin(self.root, self.backend, 'new-entry', 9999)
        self.assertEqual(json.loads(self.cli('status').stdout)['state'], 'recovery-required')
        self.assertTrue(json.loads(self.cli('recover').stdout)['history_retained'])

    def test_clear_recovery_rejects_a_resealed_path_escape_without_touching_external_files(self):
        self.cli('clear', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='clear-prepared'))
        pending = self.state/'clear-pending.json'
        record = host.load(pending)
        record['entries'][0]['name'] = '../answer'
        host.save(pending, record)
        result = self.cli('recover', expected=4)
        self.assertIn('invalid clear entry', result.stderr)
        self.assertEqual((self.root/'answer').read_bytes(), b'correct')
        self.assertTrue((self.state/'runner.json').exists())

    def test_resume_finishes_a_pause_interrupted_before_session_or_cancellation_updates(self):
        item = self.worker()
        # Kill the actual durable first step, before host cancellation/flags.
        self.cli('pause', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='control-installed'))
        result = json.loads(self.cli('resume', expected=3).stdout)
        self.assertFalse(result['resumed'])
        self.assertEqual(result['cancellation_pending'][0]['agent_id'], 'controlled-worker')
        self.assertTrue(Path(item['cancel_file']).exists())

    def control_fault(self, stage, paused):
        original = self.budget_bytes()
        self.cli('pause', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='control-'+stage))
        if paused:
            self.cli('status', expected=4)
            with self.assertRaisesRegex(host.store.StoreError, 'ledger-view-mismatch'):
                host.begin(self.root, self.backend, 'must-not-dispatch', 9999)
        self.cli('recover')
        self.assertEqual(commands.status(self.root)['state'], 'paused' if paused else 'active')
        self.assertEqual(self.budget_bytes(), original)
        if paused:
            self.assertTrue(json.loads(self.cli('resume').stdout)['resumed'])

    def test_control_crash_before_commit_keeps_previous_fence(self):
        self.control_fault('generation-published', False)

    def test_control_crash_after_commit_requires_recovery_and_retains_pause(self):
        self.control_fault('pointer-published', True)

    def test_pause_cannot_advance_head_while_a_close_transaction_is_pending(self):
        self.f.request(claim='no')
        env = fixtures.faults.CloseCommit.fault_env(self.f, 'generation-published')
        self.f.execute(self.f.view(), 'close', expected=None, env=env)
        self.assertTrue((self.state/'store/pending').exists())
        before = {str(p):p.read_bytes() for p in self.state.rglob('*') if p.is_file()}
        self.assertIn('recovery-required', self.cli('pause', expected=4).stderr)
        self.assertEqual(before, {str(p):p.read_bytes() for p in self.state.rglob('*') if p.is_file()})
        self.cli('recover')
        self.assertFalse((self.state/'store/pending').exists())

    def test_check_adopts_existing_legacy_control_without_changing_its_mode_or_budget(self):
        commits = host.store.Store(self.state/'store/commits')
        head, snapshot = commits.read()
        meta = json.loads(snapshot[host.store._VIEW_META])
        meta['views'].pop('control.json')
        snapshot[host.store._VIEW_META] = host.store._encode(meta)
        commits.commit('legacy-control-fixture', b'legacy sidecar', snapshot, expected_head=head)
        run = json.loads((self.state/'runner.json').read_bytes())['run']
        control = dict(version=1, project=str(self.root), run=run, mode='paused', updated=time.time())
        host.save(self.state/'control.json', control)
        original = self.budget_bytes()
        self.cli('check', expected=2)
        _, adopted = commits.read()
        self.assertIn('control.json', json.loads(adopted[host.store._VIEW_META])['views'])
        self.assertEqual(host.load(self.state/'control.json'), control)
        self.assertEqual(self.budget_bytes(), original)
        self.assertEqual(commands.status(self.root)['state'], 'paused')

    def test_clear_recovery_preserves_conflicting_new_files(self):
        self.cli('clear', expected=91, env=dict(os.environ, GOAL_COMMAND_FAULT='moved-evidence'))
        path = self.state/'evidence'; path.mkdir(); valuable = path/'user-file'; valuable.write_text('preserve')
        result = self.cli('recover', expected=4)
        self.assertIn('clear conflict', result.stderr)
        self.assertEqual(valuable.read_text(), 'preserve')
        self.assertTrue((self.state/'clear-pending.json').exists())

    def test_management_commands_remain_available_after_deadline_and_reject_shell_suffixes(self):
        host.budget.adopt_host(self.state, host.capture(self.backend, self.session, 'tool'), .1)
        time.sleep(.12)
        for action in commands.COMMANDS:
            with self.subTest(action=action):
                cmd = commands.command(action, self.root, self.backend, self.session)
                self.assertEqual(self.hook(cmd), {})
                for invalid in (cmd+'; touch forbidden', cmd+' > redirected', 'env '+cmd):
                    self.assertEqual(self.hook(invalid)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_check_uses_fresh_original_audit_and_gate(self):
        view, _ = self.f.request()
        self.f.execute(view, 'close')
        receipt = json.loads(self.cli('check').stdout)
        self.assertTrue(receipt['completion_verified'])
        (self.root/'answer').write_bytes(b'changed')
        receipt = json.loads(self.cli('check', expected=2).stdout)
        self.assertFalse(receipt['completion_verified'])

    def test_check_rejects_corrupt_ledger_as_state_error_without_repairing_it(self):
        path = self.state/'state.rec'
        changed = path.read_bytes()+b'unsigned=changed\n'
        path.write_bytes(changed)
        result = self.cli('check', expected=4)
        self.assertIn('ledger-view-mismatch', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertEqual(path.read_bytes(), changed)

    def test_rejected_claim_can_be_repaired_and_submitted_again_without_replaying_old_judgment(self):
        (self.root/'answer').write_bytes(b'wrong')
        (self.state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        request = dict(progress='yes', exit_signal='yes', adversarial='finding',
                       adversarial_note='Controlled rejected claim: wrong bytes must fail.')
        rejected = self.f.view()
        result = subprocess.run(shlex.split(rejected['submissions']['close']['command']), input=json.dumps(request),
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
        old = self.f.view()
        self.assertIn('verify', old['actions'])
        self.assertIn('close', old['submissions'])
        self.assertIsNone(old['actions']['close']['command'])
        self.f.execute(old, 'retry-close', expected=2)
        (self.root/'answer').write_bytes(b'correct')
        fixed = self.f.view()
        self.f.execute(fixed, 'verify')
        request.update(adversarial='clear', adversarial_note='Actual check.py independently verifies the repaired exact bytes.')
        result = subprocess.run(shlex.split(fixed['submissions']['close']['command']), input=json.dumps(request),
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertIn('stale-context', result.stdout+result.stderr)
        self.assertIn('iteration=1\n', (self.state/'state.rec').read_text())
        verified = self.f.view()
        result = subprocess.run(shlex.split(verified['submissions']['close']['command']), input=json.dumps(request),
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('"completion_verified": true', result.stdout)
        self.assertIn('iteration=2\n', (self.state/'state.rec').read_text())
        self.assertIn('false_completes=1\n', (self.state/'state.rec').read_text())


class ControlIntegrity(unittest.TestCase):
    def case(self, checker):
        temporary = tempfile.TemporaryDirectory(prefix='goal-control-integrity-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        host.begin(root, 'claude', 'integrity-fixture', 180, request='Deliver answer.')
        state = root/'.goal'
        (root/'answer').write_text('correct')
        (root/'check.py').write_text('from pathlib import Path\nassert Path("answer").read_text()=="correct"\n'+checker)
        (state/'goal.md').write_text('# Goal\n\n## Objective\n\nDeliver answer.\n\n## Acceptance criteria\n\n'
            '- AC-1 | exact answer | check: `python3 check.py` | expected: exit=0\n\n## Approval\n\napproved: PENDING\n')
        (state/'work-plan.md').write_text('- [ ] T1 answer | files=answer\n')
        return root, state

    def submit(self, root, action, request):
        view = commands.context_result('show', root, True)
        return subprocess.run(shlex.split(view['submissions'][action]['command']), input=json.dumps(request),
                              capture_output=True, text=True, timeout=25)

    def test_smoke_cannot_stamp_a_check_that_mutates_management_state(self):
        for name in ('control.json', 'clear-pending.json', 'cleared.json', 'pre-reg.md'):
            with self.subTest(name=name):
                root, state = self.case('Path(%r).write_text("changed by check")\n' % ('.goal/'+name))
                result = self.submit(root, 'stamp', {})
                self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
                self.assertIn('check-mutated-ledger', result.stdout+result.stderr)
                self.assertIn('approved: PENDING', (state/'goal.md').read_text())

    def test_check_cannot_unpause_and_original_recover_restores_the_committed_fence(self):
        root, state = self.case('import hashlib,json\np=Path(".goal/control.json")\nif p.exists():\n'
            ' r=json.loads(p.read_text());r["payload"]["mode"]="active"\n'
            ' r["sha256"]=hashlib.sha256(json.dumps(r["payload"],sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()\n'
            ' p.write_text(json.dumps(r))\n')
        stamped = self.submit(root, 'stamp', {})
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        closed = self.submit(root, 'close', dict(progress='yes',exit_signal='yes',adversarial='clear',
            adversarial_note='Controlled integrity fixture: the exact answer check passes before pause.'))
        self.assertEqual(closed.returncode, 0, closed.stdout+closed.stderr)
        commands.pause(root)
        fence = (state/'control.json').read_bytes()
        budget_before = (state/'runner.json').read_bytes()
        checked = subprocess.run([sys.executable,'-I',str(CLI),'check','--project',str(root)],
                                 capture_output=True,text=True,timeout=25)
        self.assertEqual(checked.returncode, 4, checked.stdout+checked.stderr)
        self.assertNotIn('"completion_verified": true', checked.stdout)
        with self.assertRaisesRegex(host.store.StoreError, 'ledger-view-mismatch'):
            host.begin(root, 'claude', 'unauthorized-entry', 9999)
        commands.recover(root)
        self.assertEqual((state/'control.json').read_bytes(), fence)
        self.assertEqual((state/'runner.json').read_bytes(), budget_before)
        self.assertEqual(commands.status(root)['state'], 'paused')
        with self.assertRaisesRegex(ValueError, 'paused'):
            host.begin(root, 'claude', 'still-must-not-enter', 9999)


if __name__ == '__main__':
    unittest.main()
