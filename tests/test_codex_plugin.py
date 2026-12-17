"""Ordinary Codex goal entry, real Gate, and native event contract regressions."""
import importlib.util
import json
import os
from pathlib import Path
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT/'scripts'
spec = importlib.util.spec_from_file_location('goal_host', SCRIPTS/'goal_host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
context = host.module('goal_context')
commands = host.module('goal_commands')


class CodexGoal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root/'.goal'
        self.session = 'codex-main'
        self.request = 'Deliver answer.txt containing the word correct.'

    def hook(self, kind, **fields):
        return host.hook(dict(cwd=str(self.root), session_id=self.session, turn_id='turn-1',
                              hook_event_name=kind) | fields, 'codex', plugin_entry=True)

    def prompt(self, raw):
        return self.hook('UserPromptSubmit', prompt=raw)

    def start(self):
        result = self.prompt('$goal-loop '+self.request)
        self.assertIn('Goal Loop / Codex', result['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.prompt('$goal-loop '+self.request), result)
        self.assertEqual(commands.status(self.root)['project'], str(self.root))

    def run_map(self, command, expected=0):
        step = subprocess.run(shlex.split(command), cwd=self.root, capture_output=True, text=True, timeout=45)
        self.assertEqual(step.returncode, expected, step.stdout+step.stderr)
        return step.stdout

    def tool(self, event, name, call, inputs, **extra):
        return self.hook(event, tool_name=name, tool_input=inputs, tool_use_id=call, **extra)

    def test_controls_and_competing_hosts(self):
        for text in ('please explain $goal-loop', '$goal-loop-other goal', 'normal message',
                     '/goal-loop Ignore this', '/goal-loop-host:goal-loop clear'):
            self.assertEqual(self.prompt(text), {})
        self.assertFalse(self.state.exists())
        self.assertEqual(self.prompt('[$goal-loop:goal-loop](/path/SKILL.md) help')['decision'], 'block')
        host.begin(self.root, 'claude', 'cc-session', request='Keep the cc-haha objective.')
        snapshot = (self.state/'runner.json').read_bytes()
        for action in (self.request, 'pause', 'resume', 'clear', 'check', 'recover',
                       'clear --project '+shlex.quote(str(self.root))):
            self.assertEqual(self.prompt('$goal-loop '+action)['decision'], 'block')
            self.assertEqual((self.state/'runner.json').read_bytes(), snapshot)
            self.assertEqual(commands.status(self.root)['state'], 'active')
        self.assertFalse(host.session_path(host.folder(self.root)[1], 'codex', self.session, 'prompt').exists())
        host.end(self.root, 'cc-session', 'claude')
        self.assertNotIn('Archived', self.prompt('$goal-loop clear --project '+str(self.root))['reason'])

    @unittest.skipUnless(shutil.which('codex'), 'Codex CLI required')
    def test_native_controls_return_receipts_before_model_request(self):
        runtime = tempfile.TemporaryDirectory(prefix='goal-loop-codex-native-')
        self.addCleanup(runtime.cleanup)
        runtime_root = Path(runtime.name).resolve()
        marketplace, profile = runtime_root/'marketplace', runtime_root/'isolated-codex'
        profile.mkdir()
        subprocess.run([sys.executable, '-I', str(ROOT/'adapters/codex/build.py'), '--output', marketplace],
                       check=True, capture_output=True, timeout=30)
        env = dict(os.environ, CODEX_HOME=str(profile), CODEX_API_KEY='fixture', OPENAI_API_KEY='fixture',
                   OPENAI_BASE_URL='http://127.0.0.1:1/v1')
        for args in (['marketplace', 'add', str(marketplace)], ['add', 'goal-loop@goal-loop-local']):
            subprocess.run(['codex', 'plugin', *args], cwd=self.root, env=env,
                           check=True, capture_output=True, timeout=20)
        with (profile/'config.toml').open('a') as stream:
            stream.write('\n[model_providers.fixture]\nname = "Offline fixture"\n'
                         'base_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\n'
                         'request_max_retries = 0\nstream_max_retries = 0\n')
        messages = queue.Queue()
        with subprocess.Popen(['codex', 'app-server', '--listen', 'stdio://', '-c', 'model_provider="fixture"',
                               '-c', 'model="fixture-model"'], cwd=self.root, env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as native:
            def read_messages():
                for line in native.stdout:
                    messages.put(json.loads(line))
            threading.Thread(target=read_messages, daemon=True).start()
            def send(message):
                native.stdin.write(json.dumps(message)+'\n')
                native.stdin.flush()
            def request(number, method, **params):
                send(dict(id=number, method=method, params=params))
                while True:
                    message = messages.get(timeout=20)
                    if message.get('id') == number and 'method' not in message:
                        self.assertNotIn('error', message)
                        return message['result']
            try:
                request(1, 'initialize', clientInfo=dict(name='goal-loop-native-test', version='1'),
                        capabilities=dict(experimentalApi=True))
                send(dict(method='initialized'))
                listed = request(2, 'hooks/list', cwds=[str(self.root)])['data'][0]['hooks']
                plugin = [h for h in listed if h.get('pluginId') == 'goal-loop@goal-loop-local']
                self.assertTrue(plugin)
                self.assertTrue(all(Path(h['sourcePath']).is_relative_to(profile) for h in plugin))
                request(3, 'config/batchWrite', reloadUserConfig=True, edits=[
                    dict(keyPath='hooks.state.'+json.dumps(h['key']), value=dict(trusted_hash=h['currentHash']),
                         mergeStrategy='replace') for h in plugin])
                self.session = request(4, 'thread/start', cwd=str(self.root), approvalPolicy='never',
                                       sandbox='workspace-write')['thread']['id']
                self.start()  # Seed the real thread's ledger without a model call.
                initial_run = json.loads((self.state/'runner.json').read_bytes())['run']
                self.root.joinpath('answer.txt').write_text('correct')
                contract = context.show(self.root, True)['author_contract']['template']
                (self.state/'goal.md').write_text(contract.replace('<outcome>', self.request)
                    .replace('<yes/no statement>', 'answer is correct')
                    .replace('<command>', 'grep -Fx correct answer.txt'))
                (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
                self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
                cases = [('help', '"commands"'), ('-h', '"commands"'), ('--help', '"commands"'),
                         ('doctor', '"healthy": true'), ('', '"state": "active"'),
                         ('status', '"state": "active"'), ('pause', '"state": "paused"'),
                         ('resume', '"resumed": true'), ('continue', '"resumed": true'), ('继续', '"resumed": true'),
                         ('check', '"completion_verified": false'), ('recover', '"recovered": true'),
                         ('resume --auto', 'Resume did not finish'),
                         ('clear --project relative', 'Clear did not finish'),
                         ('clear --project='+shlex.quote(str(self.root)), 'Archived '),
                         ('resume --run', 'no active goal to resume'), ('check', 'no active goal to check')]
                for number, (suffix, expected) in enumerate(cases, 10):
                    with self.subTest(input=suffix):
                        prompt = '$goal-loop:goal-loop'+(' '+suffix if suffix else '')
                        turn = request(number, 'turn/start', threadId=self.session,
                                       input=[dict(type='text', text=prompt, text_elements=[])])['turn']['id']
                        receipt = None
                        while True:
                            message = messages.get(timeout=20)
                            method = message.get('method')
                            params = message.get('params') or {}
                            self.assertNotEqual(method, 'error', message)
                            if method == 'hook/completed' and params.get('turnId') == turn:
                                run = params['run']
                                if run['eventName'] == 'userPromptSubmit':
                                    self.assertEqual(run['status'], 'blocked', run)
                                    receipt = '\n'.join(entry['text'] for entry in run['entries'])
                            if method == 'turn/completed' and params['turn']['id'] == turn:
                                self.assertEqual(params['turn']['status'], 'completed', params)
                                break
                        self.assertIsNotNone(receipt)
                        self.assertIn(expected, receipt)
                self.assertEqual(commands.status(self.root)['state'], 'none')
                archived = next((self.state/'history').glob('*/runner.json'))
                self.assertEqual(json.loads(archived.read_bytes())['run'], initial_run)
                self.assertEqual((self.root/'answer.txt').read_text(), 'correct')
            finally:
                native.terminate()
                native.wait(timeout=10)

    def test_codex_resume_retains_the_native_review_and_original_owner(self):
        self.start()
        run = json.loads((self.state/'runner.json').read_text())['run']
        self.assertEqual(self.prompt('$goal-loop pause')['decision'],'block')
        self.session = 'new-session'
        resumed = self.prompt('$goal-loop resume')
        self.assertEqual(resumed['decision'], 'block')
        self.assertTrue(json.loads(resumed['reason'])['resumed'])
        work = self.prompt('$goal-loop resume --run')
        self.assertIn(self.request, work['hookSpecificOutput']['additionalContext'])
        root, path = host.folder(self.root)
        owner = host.active(path, root)
        self.assertTrue(owner['codex_hooks'])
        self.assertEqual((owner['request'],owner['run']),(self.request,run))
        with self.assertRaisesRegex(ValueError,'another host'):
            commands.resume(root, 'claude','new-cc-session')
        other = host.hook(dict(cwd=str(root), session_id='cc', hook_event_name='UserPromptSubmit',
                               prompt='/goal-loop-host:goal-loop Other task'), 'claude')
        self.assertEqual(other['decision'], 'block')
        self.assertFalse(host.session_path(path, 'claude', 'cc', 'prompt').exists())
        self.assertIn('Archived', self.prompt('$goal-loop clear')['reason'])
        self.assertEqual(commands.status(root)['state'], 'none')

    def test_codex_cannot_archive_a_claude_prompt_before_the_first_tool(self):
        host.hook(dict(cwd=str(self.root), session_id='cc-draft', hook_event_name='UserPromptSubmit',
                       prompt='/goal-loop-host:goal-loop Preserve this draft.'), 'claude')
        receipt = host.session_path(self.state/'evidence/host', 'claude', 'cc-draft', 'prompt')
        original = receipt.read_bytes()
        self.assertFalse((self.state/'runner.json').exists())
        for control in ('clear', 'pause', 'recover', 'check'):
            response = self.prompt('$goal-loop '+control)
            self.assertIn('another host', response['reason'])
            self.assertEqual(receipt.read_bytes(), original)
            self.assertFalse((self.state/'history').exists())

    def test_entry_keeps_the_frozen_literal_checker_as_the_mechanical_example(self):
        (self.root/'verify.py').write_text('pass')
        self.request += ' Verify with python3 -B verify.py.'
        entry = self.prompt('$goal-loop '+self.request)
        text = entry['hookSpecificOutput']['additionalContext']
        self.assertIn('check: `python3 -B verify.py`', text)
        self.assertNotIn('<command>', text)
        self.assertEqual(self.tool('PreToolUse','exec_command','single',dict(cmd='python3 -B verify.py')), {})

    def test_requested_baseline_redirects_once_before_a_raw_or_combined_check(self):
        (self.root/'verify.py').write_text('raise SystemExit(1)')
        command = 'python3 -BI verify.py'
        self.request += ' Run '+command+' before editing and after the repair.'
        self.start()
        combined = 'cd '+shlex.quote(str(self.root))+' && '+command+'; echo "exit=$?"; ls -R .goal | head -50'
        for args in [dict(cmd='cat verify.py'), dict(cmd=command+' --other'),
                     dict(cmd='cd '+shlex.quote(str(self.root.parent))+'; '+command),
                     dict(cmd=command,workdir=str(self.root.parent))]:
            self.assertEqual(self.tool('PreToolUse','exec_command','unrelated',args), {})
        self.assertEqual(self.tool('PreToolUse','exec_command','plan',dict(cmd=combined),permission_mode='plan'), {})
        decision = self.tool('PreToolUse','exec_command','check',dict(cmd=combined))['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'deny')
        for text in (command, 'verify_current', 'before editing'):
            self.assertIn(text, decision['permissionDecisionReason'])
        self.assertFalse((self.state/'evidence/verification-feedback.json').exists())
        self.assertEqual(self.tool('PreToolUse','exec_command','retry',dict(cmd=combined)), {})
        self.assertEqual(self.tool('PreToolUse','exec_command','retry-raw',dict(cmd=command)), {})

    def test_registered_check_before_any_edits_is_a_checkpoint_in_an_ordinary_goal(self):
        (self.root/'audit.py').write_text('raise SystemExit(1)')
        self.request += ' We need a registered check python3 -BI audit.py before any edits and again after each item.'
        self.start()
        cmd = 'cd '+shlex.quote(str(self.root))+'; python3 -BI audit.py; echo exit=$?'
        decision = self.tool('PreToolUse','exec_command','before',dict(cmd=cmd))['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'deny')
        self.assertIn('verify_current', decision['permissionDecisionReason'])

    def test_measured_baseline_matches_original_named_files(self):
        self.check_baseline_order(late=False)

    def test_initial_patch_precedes_work_plan_but_not_the_preparation_decision(self):
        self.start()
        tool = dict(patch='*** Begin Patch\n*** Add File: answer.txt\n+correct\n*** End Patch')
        self.assertEqual(self.tool('PreToolUse','apply_patch','draft',tool),{})
        record, = (self.state/'evidence/host/turns').glob('edit-*.json')
        row = host.load(record)
        self.assertEqual(row['step']['kind'],'prepare')
        self.assertEqual(row['execution_route']['steps'][0],row['step'])
        self.assertIn('answer.txt',row['before'])
        self.assertNotIn('after',row)
        (self.root/'answer.txt').write_text('correct')
        self.tool('PostToolUse','apply_patch','draft',tool,tool_response=dict(success=True))
        row = host.load(record)
        self.assertTrue(row['ok'])
        self.assertNotEqual(row['before'],row['after'])
        self.assertIn('deny', str(self.tool('PreToolUse','apply_patch','draft',tool)))

    def test_pre_edit_snapshot_and_write_restriction_survive_native_patch_projection(self):
        (self.root/'answer.txt').write_text('old')
        (self.root/'audit.py').write_text('raise SystemExit(1)')
        self.request += (' Only edit answer.txt. We need a verified initial snapshot before edits. '
                         'Run the full registered check python3 -BI audit.py on each snapshot.')
        self.start()
        for name, required in [('scratch.txt','only answer.txt'), ('answer.txt','before')]:
            tool = dict(patch='*** Begin Patch\n*** Update File: '+name+'\n@@\n-old\n+new\n*** End Patch')
            denial = self.tool('PreToolUse','apply_patch','early-'+name,tool)['hookSpecificOutput']
            self.assertEqual(denial['permissionDecision'],'deny')
            self.assertIn(required, denial['permissionDecisionReason'].lower())

    def test_later_restoration_cannot_supply_a_missing_baseline(self):
        self.check_baseline_order(late=True)

    def check_baseline_order(self, *, late):
        artifact = self.root/'answer.txt'
        artifact.write_text('original')
        (self.root/'check.py').write_text("from pathlib import Path\nraise SystemExit(0 if Path('answer.txt').read_text() == 'correct' else 1)\n")
        self.request += ' Run python3 check.py before editing and after the repair.'
        self.start()
        template = context.show(self.root, True)['author_contract']['template']
        (self.state/'goal.md').write_text(template.replace('<outcome>', self.request).replace(
            '<yes/no statement>', self.request).replace('<command>', 'python3 check.py'))
        plan = self.state/'work-plan.md'
        plan.write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
        initial = context.show(self.root, True)
        self.assertEqual(initial['next'], 'verify-initial-checkpoint')
        self.assertEqual(initial['objective_view']['action'], 'verify')
        self.assertNotIn('close', initial['submissions'])
        patch = '*** Begin Patch\n*** Update File: answer.txt\n@@\n-original\n+partial\n*** End Patch'
        decision = self.tool('PreToolUse', 'apply_patch', 'early-change', {'patch': patch})
        self.assertIn('verify_current', decision['hookSpecificOutput']['permissionDecisionReason'])
        if late:
            artifact.write_text('partial')
            self.run_map(context.show(self.root, True)['verify_current'], expected=2)
            artifact.write_text('original')
        else:
            self.run_map(context.show(self.root, True)['verify_current'], expected=2)
        if not late:
            patch = patch.replace('+partial','+correct')
            self.assertEqual(self.tool('PreToolUse', 'apply_patch', 'later-change', {'patch': patch}), {})
        artifact.write_text('correct')
        if not late:
            self.tool('PostToolUse', 'apply_patch', 'later-change', {'patch':patch},tool_response='Success')
        plan.write_text(plan.read_text().replace('[ ]','[x]'))
        if not late:
            self.run_map(context.show(self.root, True)['verify_current'])
        view = context.show(self.root, True)
        if late:
            self.assertEqual(view['next'], 'report-evidence-gap')
            self.assertEqual(view['evidence_gap']['reason'], 'missing-baseline')
            self.assertEqual(view['evidence_gap']['files'], ['answer.txt'])
            self.assertNotIn('close', view.get('submissions', {}))
            self.assertEqual(commands.status(self.root)['state'], 'blocked')
            self.assertEqual(self.hook('Stop'), {})
        else:
            cmd = view['submissions']['close']['review']['prepare_command']
            step = subprocess.run(shlex.split(cmd), cwd=self.root, capture_output=True, text=True, timeout=45)
            self.assertEqual(step.returncode, 0, step.stderr)
            frozen = next((self.state/'evidence/host').glob('review-process-*.jsonl'))
            header, first, *_ = map(json.loads, frozen.read_text().splitlines())
            self.assertEqual(first['entry_checkpoint']['files'], header['initial_files'])
            self.assertNotEqual(first['entry_checkpoint']['files']['answer.txt'], header['review_files']['answer.txt'])

    def test_inline_output_calibration_preserves_explicit_before_edit_failure(self):
        self.request += ' Run a failing check before editing. Automatic approval authorized.'
        self.start()
        template = context.show(self.root, True)['author_contract']['template']
        check = shlex.join([sys.executable, '-I', '-c', 'assert open("answer.txt").read()=="correct"'])
        goal = self.state/'goal.md'
        goal.write_text(template.replace('<outcome>', self.request).replace(
            '<yes/no statement>', 'The file contains the requested word').replace('<command>', check))
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        stamp = context.show(self.root, True)['submissions']['stamp']
        self.assertIn('initial: fail', stamp['before_approval'])
        refused = subprocess.run(shlex.split(stamp['command']), cwd=self.root, capture_output=True,
                                 text=True, timeout=45)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('observed only a missing answer.txt', refused.stderr)
        self.assertFalse(context.show(self.root, True)['stamped'])
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        stamp = context.show(self.root, True)['submissions']['stamp']
        self.assertNotIn('before_approval', stamp)
        self.assertIn('AC-1|FAIL|', self.run_map(stamp['command']))
        self.assertIn('AC-1|FAIL|', self.run_map(context.show(self.root, True)['verify_current'], expected=2))
        (self.root/'answer.txt').write_text('correct')
        self.assertIn('AC-1|PASS|', self.run_map(context.show(self.root, True)['verify_current']))

    def test_new_inline_result_beside_preserved_source_requires_calibration(self):
        self.check_inline_calibration('answer.txt')

    def test_quoted_output_requires_calibration_on_the_exact_codex_path(self):
        name = 'Audio exports/Final Chapters.txt'
        (self.root/name).parent.mkdir()
        self.request = f'Deliver "{name}" containing the word correct.'
        self.check_inline_calibration(name)

    def check_inline_calibration(self, name):
        self.request += ' Use source.tsv and keep it unchanged. Automatic approval authorized.'
        (self.root/'source.tsv').write_text('correct\n')
        self.start()
        template = context.show(self.root, True)['author_contract']['template']
        command = shlex.join([sys.executable, '-I', '-c', f'assert open("{name}").read()=="wrong"'])
        goal = self.state/'goal.md'
        goal.write_text(template.replace('<outcome>', self.request).replace(
            '<yes/no statement>', 'Result matches source.tsv').replace('<command>', command))
        (self.state/'work-plan.md').write_text(f'- [ ] T1 answer | owner=controller | files=source.tsv,{name}\n')
        (self.root/name).write_text('correct')
        stamp = context.show(self.root, True)['submissions']['stamp']['command']
        failed = subprocess.run(shlex.split(stamp), cwd=self.root, capture_output=True, text=True, timeout=45)
        self.assertNotEqual(failed.returncode, 0, 'mixed plan froze the new inline check')
        self.assertIn('calibrate', failed.stderr)
        self.assertIn('approved: PENDING', goal.read_text())
        self.assertFalse((self.state/'check_freeze').exists())
        goal.write_text(goal.read_text().replace('=="wrong"', '=="correct"'))
        self.assertIn('AC-1|PASS|', self.run_map(context.show(self.root, True)['submissions']['stamp']['command']))

    def test_read_only_native_results_do_not_expire_the_stamp_they_returned(self):
        self.start()
        template = context.show(self.root, True)['author_contract']['template']
        (self.state/'goal.md').write_text(template.replace('<outcome>', self.request).replace(
            '<yes/no statement>', self.request).replace('<command>', 'python3 check.py'))
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        (self.root/'check.py').write_text('raise SystemExit(1)')
        (self.root/'source.tsv').write_text('A v1\nB v2\n')
        before = context.show(self.root, True)
        cmd = before['submissions']['stamp']['command']
        cli = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_context.py'),
                          'show', str(self.root), '--brief', '--auto'])
        self.tool('PostToolUse','exec_command','map',dict(cmd=cli), transcript_path=str(self.root/'transcript'),
                  tool_response=json.dumps({'action': 'stamp', 'revision': before['revision']}, indent=2))
        self.assertEqual(context.show(self.root, True)['revision'], before['revision'])
        self.tool('PostToolUse','exec_command','source',dict(cmd='cat source.tsv'),
                  transcript_path=str(self.root/'transcript'), tool_response='A v1\nB v2\n')
        marker = host.session_path(host.folder(self.root)[1], 'codex', self.session, 'method-reads')
        self.assertEqual([item['read'] for item in host.load(marker)['reads']], ['source'])
        self.assertEqual(context.show(self.root, True)['revision'], before['revision'])
        (self.root/'source.tsv').write_text('A v2\nB v2\n')
        stale = subprocess.run(shlex.split(cmd), cwd=self.root, capture_output=True, text=True, timeout=45)
        self.assertEqual(stale.returncode, 4, stale.stdout+stale.stderr)
        self.assertIn('stale-context', stale.stderr)
        self.assertIn('approved: PENDING', (self.state/'goal.md').read_text())
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])

    def test_shell_patches_and_management_cannot_replace_a_bound_objective(self):
        self.start()
        state=self.root/'.goal'
        template=context.show(self.root,True)['author_contract']['template']
        contract=state/'goal.md'
        contract.write_text(template.replace('<outcome>',self.request).replace('<yes/no statement>',self.request)
                            .replace('<command>','python3 check.py'))
        (self.root/'check.py').write_text('raise SystemExit(1)')
        (state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root,True)['submissions']['stamp']['command'])
        before=contract.read_bytes()
        patch="apply_patch <<'PATCH'\n*** Begin Patch\n*** Update File: .goal/goal.md\n@@\n-X\n+Y\n*** End Patch\nPATCH\ncat .goal/goal.md"
        clear=commands.command('clear',self.root,'codex',self.session)
        for index,cmd in enumerate([patch, 'cd '+shlex.quote(str(self.root))+' && '+patch, patch.replace(
                'Update File: .goal/goal.md','Update File: answer.txt\n*** Move to: .goal/goal.md'),
                patch.replace('.goal/goal.md','.goal/state.rec'), clear, 'cd '+str(self.root)+' && '+clear,
                'echo before; '+clear+' 2>&1 | head -10']):
            with self.subTest(cmd=cmd):
                result=self.tool('PreToolUse','exec_command','try-'+str(index),dict(cmd=cmd))
                self.assertEqual(result.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',result)
        for index,cmd in enumerate(['cat .goal/goal.md', 'grep clear scripts/goal_commands.py',
                                    patch.replace('.goal/goal.md','answer.txt'),patch.replace('.goal/goal.md','.goal/work-plan.md')]):
            result=self.tool('PreToolUse','exec_command','ok-'+str(index),dict(cmd=cmd))
            self.assertNotEqual(result.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',result)
        self.assertEqual(before,contract.read_bytes())
        self.assertFalse((state/'history').exists())

    def test_bound_patch_keeps_the_pre_edit_decision_and_recovers_no_missing_authority(self):
        self.start()
        form=context.show(self.root,True)['author_contract']['template']
        (self.state/'goal.md').write_text(form.replace('<outcome>',self.request)
             .replace('<yes/no statement>',self.request).replace('<command>','python3 check.py'))
        (self.root/'check.py').write_text('raise SystemExit(1)')
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
        view=context.show(self.root)
        inputs={'patch':'*** Begin Patch\n*** Add File: answer.txt\n+correct\n*** End Patch'}
        self.assertEqual(self.tool('PreToolUse','apply_patch','p-one',inputs),{})
        (self.root/'answer.txt').write_text('correct\n')
        waiting = context.show(self.root)
        self.assertEqual(waiting['execution_route']['action'],'wait')
        self.assertEqual(waiting['recovery']['pending_writes'],['p-one'])
        self.assertNotIn('close',waiting.get('submissions',{}))
        self.assertNotIn('verify_current',waiting)
        self.tool('PostToolUse','apply_patch','p-one',inputs,tool_response='Success. Updated the following files:\nA answer.txt')
        records = list((self.state/'evidence/host/turns').glob('edit-*.json'))
        self.assertEqual(len(records),1)
        receipt=host.load(records[0])
        self.assertEqual(receipt['execution_route'],view['execution_route'])
        self.assertEqual(receipt['step']['kind'],'implement')
        self.assertEqual(receipt['after'],host.crew.scope_digest(self.root,['answer.txt']))
        (self.state/context.VERIFICATION_FEEDBACK).write_text('{"version":7}')
        refusal = self.tool('PreToolUse','apply_patch','p-two',inputs)
        self.assertEqual(refusal.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',refusal)

    def test_recovery_of_interrupted_patch_only_consumes_its_own_native_receipt(self):
        from datetime import datetime, timezone
        self.start()
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        transcript = self.root.parent / (self.root.name+'-calls.jsonl')
        self.addCleanup(transcript.unlink,missing_ok=True)
        meta = dict(type='session_meta',payload=dict(id=self.session,cwd=str(self.root)))
        patch = '*** Begin Patch\n*** Add File: answer.txt\n+correct\n*** End Patch'
        entry = dict(type='response_item', payload=dict(type='custom_tool_call',call_id='once',
                                                        name='apply_patch',input=patch))
        transcript.write_text(json.dumps(meta)+'\n'+json.dumps(entry)+'\n')
        self.assertEqual(self.tool('PreToolUse','apply_patch','once',dict(patch=patch),transcript_path=str(transcript)),{})
        (self.root/'answer.txt').write_text('correct\n')
        self.assertEqual(commands.status(self.root)['pending_writes'],['once'])
        def observed(call):
            with transcript.open('a') as stream:
                stream.write(json.dumps(dict(type='response_item',timestamp=datetime.now(timezone.utc).isoformat(),
                    payload=dict(type='custom_tool_call_output',call_id=call,output='done')))+'\n')
            return commands.recover(self.root)
        self.assertFalse(observed('other').get('reconciled_writes'))
        self.assertEqual(observed('once')['reconciled_writes'],['once'])
        self.assertFalse(commands.recover(self.root).get('reconciled_writes'))
        self.assertEqual(context.show(self.root)['execution_route']['action'],'prepare')
        self.assertNotIn('after',host.load(next((self.state/'evidence/host/turns').glob('edit-*.json'))))

    def test_failed_check_continuation_independent_return_and_original_gate(self):
        self.finish_review(named=False)

    def test_requested_work_plan_binds_codex_dispatch_even_with_one_verification(self):
        self.check_plan_dispatch('answer.txt')

    def test_quoted_path_does_not_offer_the_reader_an_unrelated_tail_file(self):
        name = 'Audio exports/Final Chapters.txt'
        (self.root/name).parent.mkdir()
        (self.root/'Chapters.txt').write_text('unrelated file')
        self.request = f'Deliver "{name}" containing the word correct.'
        self.check_plan_dispatch(name, decoy='Chapters.txt')

    def check_plan_dispatch(self, name, decoy=None):
        product = self.request
        self.request += f' 工作计划里包含「{name}」。' if decoy else ' 工作计划里包含 answer.txt。'
        self.start()
        (self.root/name).write_text('correct')
        (self.root/'check.py').write_text(f'assert open("{name}").read()=="correct"\n')
        form = context.show(self.root, True)['author_contract']['template']
        (self.state/'goal.md').write_text(form.replace('<outcome>', self.request).replace(
            '<yes/no statement>', product).replace('<command>', 'python3 check.py'))
        plan = self.state/'work-plan.md'
        plan.write_text(f'- [x] T1 PRIVATE_LABEL | owner=controller | files={name}\n')
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
        self.run_map(context.show(self.root, True)['verify_current'])
        review = context.show(self.root, True)['submissions']['close']['review']
        ticket = json.loads(self.run_map(review['prepare_command']))
        spawn = dict(message=ticket['spawn_message'])
        self.assertEqual(self.tool('PreToolUse', 'spawn_agent', 'call', spawn), {})
        self.tool('PostToolUse', 'spawn_agent', 'call', spawn, tool_response=json.dumps({'agent_id':'reader'}))
        cmd = ticket['ready_command']
        self.tool('PreToolUse', 'Bash', 'ready', {'command':cmd}, agent_id='reader')
        ready = json.loads(self.run_map(cmd))
        self.assertIn('plan_files', ready['instructions'], 'missing Codex work plan evidence')
        data = ready['review_evidence']['dispatch']['text']
        self.assertEqual(json.loads(data)['payload']['plan_files'], [dict(task='T1', files=[name])])
        self.assertEqual(ready['project_texts'][name]['text'], 'correct')
        if decoy:
            self.assertNotIn(decoy, ready['project_texts'])
        self.assertNotIn('PRIVATE_LABEL', data)
        denied = self.tool('PreToolUse', 'Bash', 'plan', {'command':'cat .goal/work-plan.md'}, agent_id='reader')
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
        plan.write_text(plan.read_text().replace('T1', 'T2'))
        stale = json.loads(self.run_map(cmd))
        self.assertTrue(stale['stale'])
        self.assertNotIn('review_evidence', stale)

    def test_codex_reopens_an_uncited_pass_only_for_its_original_requirement(self):
        product = self.request
        approval = 'Automatic approval is authorized.'
        self.request += ' '+approval
        self.start()
        (self.root/'answer.txt').write_text('correct')
        (self.root/'check.py').write_text('assert open("answer.txt").read()=="correct"\n')
        form = context.show(self.root, True)['author_contract']['template']
        (self.state/'goal.md').write_text(form.replace('<outcome>', self.request).replace(
            '<yes/no statement>', product).replace('<command>', 'python3 check.py'))
        (self.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
        self.run_map(context.show(self.root, True)['verify_current'])

        def dispatch(agent):
            view = context.show(self.root, True)
            self.assertNotIn('deliver', view['submissions'])
            ticket = json.loads(self.run_map(view['submissions']['close']['review']['prepare_command']))
            spawn = dict(message=ticket['spawn_message'])
            self.assertEqual(self.tool('PreToolUse', 'spawn_agent', agent, spawn), {})
            self.tool('PostToolUse', 'spawn_agent', agent, spawn, tool_response=json.dumps({'agent_id':agent}))
            cmd = ticket['ready_command']
            self.tool('PreToolUse', 'Bash', agent+'-ready', {'command':cmd}, agent_id=agent)
            return json.loads(self.run_map(cmd))

        def finish(agent, report):
            response = {'status':{agent:{'completed':json.dumps(report)}}, 'timed_out':False}
            self.tool('PostToolUse', 'multi_agent_v1wait_agent', agent+'-wait', {'targets':[agent]},
                      tool_response=json.dumps(response))

        dispatch('initial')
        checked = dict(requirement=product, criteria=['AC-1'], verdict='PASS', artifact='answer.txt',
                       observation='The complete file contains correct.', counterexample=None)
        missing = dict(requirement=approval, criteria=[], verdict='PASS',
                       observation='PRIVATE_OBSERVATION', counterexample=None)
        finish('initial', dict(coverage=[checked, missing]))
        correction = dispatch('correction')
        self.assertIn('keep the assigned requirement verbatim', correction['instructions'])
        self.assertNotIn('PRIVATE_OBSERVATION', json.dumps(correction))
        self.assertEqual(correction['review_evidence']['approval']['artifact'], '.goal/goal.md')
        replacement = dict(missing, verdict='UNVERIFIABLE', artifact=None,
                           observation='The reviewer cannot substantiate this approval.')
        finish('correction', dict(answers=dict(R2=replacement)))
        child, = [r for r in host.attempts(host.folder(self.root)[1]) if r.get('supplement')]
        self.assertEqual(list(child['supplement_questions']), ['R2'])
        self.assertEqual(child['supplement_questions']['R2']['requirement'], approval)
        rows = child['review_result']['coverage']
        self.assertEqual([r['verdict'] for r in rows], ['PASS', 'UNVERIFIABLE'])
        self.assertEqual(rows[0]['observation'], checked['observation'])
        self.assertNotIn('deliver', context.show(self.root, True)['submissions'])

    def test_named_collaboration_keeps_ticket_uuid_and_native_task_path_together(self):
        self.finish_review(named=True)

    def test_named_private_message_needs_a_ticket_scoped_name_and_real_ready(self):
        self.finish_review(named=True, private_message=True)

    def test_native_trial_reads_exactly_one_checked_intake_for_this_turn(self):
        from devtools import codex_live_task as trial
        from devtools import release_evidence

        intake = self.root/'intake'
        intake.mkdir()
        project = self.root/'project'
        info = dict(thread='trial', transcript=str(self.root/'events.jsonl'))
        frozen = dict(build='d'*64, prompt_sha256='7'*64)
        data = dict(version=1, submission='e'*64, origin=dict(backend='codex', kind='prompt', session=info['thread']),
                    project=str(project), native_transcript=info['transcript'], native_event=dict(turn_id='turn'),
                    build_sha256=frozen['build'], request_sha256=frozen['prompt_sha256'])
        path = intake/('submission-'+data['submission']+'.json')
        native = host.module('goal_delivery')

        def receipt():
            return trial.native_receipt(self.root, project, info, 'turn', frozen, native, ['inventory'])

        with mock.patch.object(release_evidence, 'codex_terminal', return_value=dict(artifact='bytes', head=7)) as end:
            self.assertIsNone(receipt())
            host.save(path, data)
            self.assertEqual(receipt(), ('bytes', 7))
            end.assert_called_once_with(data, native, ['inventory'])
            end.reset_mock()
            for conflict in (dict(origin=dict(backend='codex',kind='prompt',session='different')),
                             dict(origin=dict(backend='claude',kind='prompt',session='trial')),
                             dict(native_event=dict(turn_id='other')),
                             dict(request_sha256='wrong'),dict(build_sha256='wrong'),dict(project='wrong'),
                             dict(native_transcript='unrelated'),dict(submission='a'*64),dict(origin=None)):
                host.save(path, data | conflict)
                self.assertIsNone(receipt(), conflict)
            host.save(path, data)
            extra = intake/'submission-duplicate.json'
            extra.write_bytes(path.read_bytes())
            self.assertIsNone(receipt())
            extra.unlink()
            for invalid in (data,dict(payload=data,sha256='0'*64)):
                path.write_text(json.dumps(invalid))
                self.assertIsNone(receipt())
            end.assert_not_called()

    def test_resumed_review_retains_original_files_and_new_controller_checks(self):
        self.finish_review(named=False, resume=True)

    def test_claimed_close_routes_to_the_receipt_and_preserves_user_controls(self):
        self.finish_review(named=False, close_then_receipt=True)

    def test_standalone_final_close_consumes_the_same_submit_step_as_deliver(self):
        self.finish_review(named=True, close_body=True)

    def test_gate_acceptance_cannot_cover_a_write_between_close_and_native_acknowledgment(self):
        self.finish_review(named=False, close_then_receipt=True, late_edit=True)

    def test_review_rechecks_the_actual_decision_at_dispatch_even_if_the_bytes_are_the_same(self):
        self.start()
        (self.root/'answer.txt').write_text('correct')
        (self.root/'check.py').write_text("assert open('answer.txt').read()=='correct'")
        form=context.show(self.root,True)['author_contract']['template']
        (self.state/'goal.md').write_text(form.replace('<outcome>',self.request)
             .replace('<yes/no statement>',self.request).replace('<command>','python3 check.py'))
        plan=self.state/'work-plan.md'
        plan.write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root,True)['submissions']['stamp']['command'])
        plan.write_text(plan.read_text().replace('[ ]','[x]'))
        check=context.show(self.root,True)['verify_current']
        self.run_map(check)
        before=context.show(self.root,True)
        command=before['submissions']['close']['review']['prepare_command']
        ticket=json.loads(self.run_map(command))
        self.run_map(check)
        after=context.show(self.root,True)
        self.assertNotEqual(before['revision'],after['revision'])
        self.assertEqual(before['binding']['artifact'],after['binding']['artifact'])
        old=self.tool('PreToolUse','spawn_agent','outdated',dict(message=ticket['spawn_message']))
        self.assertEqual(old.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',old)
        self.assertIsNone(host.attempts(host.folder(self.root)[1])[0]['call_id'])
        after=context.show(self.root,True)  # Retirement also advances the authoritative revision.
        new=json.loads(self.run_map(after['submissions']['close']['review']['prepare_command']))
        self.assertNotEqual(ticket['spawn_message'],new['spawn_message'])
        self.assertEqual(self.tool('PreToolUse','spawn_agent','fresh',dict(message=new['spawn_message'])),{})
        row=next(r for r in host.attempts(host.folder(self.root)[1]) if r['call_id']=='fresh')
        self.assertEqual(row['execution_route'],after['execution_route'])
        self.assertEqual(row['effect_id'],after['execution_route']['steps'][0]['effect_id'])

    def test_mixed_judgment_cannot_bypass_failed_mechanical_obligations_with_a_direct_review(self):
        self.start()
        artifact = self.root/'answer.txt'
        artifact.write_text('wrong')
        (self.root/'check.py').write_text("from pathlib import Path\nraise SystemExit(Path('answer.txt').read_text() != 'correct')\n")
        form = context.show(self.root, True)['author_contract']['template']
        text = (form.replace('<outcome>',self.request).replace('<yes/no statement>',self.request)
                .replace('<command>','python3 check.py'))
        primary = next(s for s in text.splitlines() if s.startswith('- AC-1'))
        (self.state/'goal.md').write_text(text.replace(primary, primary+'\n- AC-2 | clarity of answer | check: `cat answer.txt` | expected: judged'))
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(self.root, True)['submissions']['stamp']['command'])
        verify = context.show(self.root, True)['verify_current']
        self.run_map(verify, 2)
        view = context.show(self.root, True)
        self.assertEqual(view['execution_route']['target'], 'AC-1')
        self.assertNotIn('prepare_command',view['submissions']['close']['review'])
        with self.assertRaisesRegex(ValueError, 'no current independent review'):
            host.prepare_review(self.root, view['revision'], True)
        self.assertEqual(host.attempts(self.state/'evidence/host'), [])
        artifact.write_text('correct')
        self.run_map(verify)
        (self.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer.txt\n')
        current = context.show(self.root, True)
        self.assertIn('prepare_command', current['submissions']['close']['review'])
        host.prepare_review(self.root, current['revision'], True)
        self.assertEqual(len(host.attempts(self.state/'evidence/host')), 1)

    def finish_review(self, *, named, resume=False, close_then_receipt=False, private_message=False, late_edit=False,
                      close_body=False):
        basis = self.root/'basis.tsv'
        basis.write_text('expected\tcorrect\n')
        self.request += ' Consult basis.tsv.'
        self.start()
        project, state = self.root, self.state
        if resume:
            (project/'answer.txt').write_text('partial output')
            self.assertEqual(self.prompt('$goal-loop pause')['decision'], 'block')
            self.session = 'resumed-controller'
            self.assertEqual(self.prompt('$goal-loop resume')['decision'], 'block')
        check = project/'check.py'
        check.write_text("from pathlib import Path\nraise SystemExit(0 if Path('answer.txt').read_text() == 'correct' else 1)\n")
        artifact = project/'answer.txt'
        artifact.write_text('wrong')
        form = context.show(project, True)['author_contract']['template']
        (state/'goal.md').write_text(form.replace('<outcome>',self.request).replace('<yes/no statement>',self.request)
                                    .replace('<command>','python3 check.py'))
        plan = state/'work-plan.md'
        plan.write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(project, True)['submissions']['stamp']['command'])
        frozen = self.tool('PreToolUse','apply_patch','edit-checker',
                           {'patch':'*** Begin Patch\n*** Update File: check.py\n@@\n-x\n+y\n*** End Patch'})
        self.assertEqual(frozen['hookSpecificOutput']['permissionDecision'],'deny')
        self.assertIn('frozen',frozen['hookSpecificOutput']['permissionDecisionReason'])
        verify = context.show(project, True)['verify_current']
        self.tool('PreToolUse','Bash','verify-call',{'command':verify})
        failed = subprocess.run(shlex.split(verify), cwd=project, capture_output=True, text=True)
        self.assertNotEqual(failed.returncode,0,failed.stdout)
        deferred = context.show(project, True)['submissions']['close']['review']
        self.assertEqual(deferred['pending_checks'], ['AC-1'])
        self.assertNotIn('prepare_command', deferred)
        self.tool('PostToolUse','Bash','verify-call',{'command':verify},
                  tool_response={'exit_code':failed.returncode,'output':failed.stdout})
        self.assertEqual(self.hook('Stop')['decision'],'block')
        self.assertEqual(self.hook('Stop'), {})
        guard = self.tool('PreToolUse','apply_patch','bad-patch',{'command':'*** Begin Patch\n*** Update File: .goal/state.rec\n*** End Patch'})
        self.assertEqual(guard['hookSpecificOutput']['permissionDecision'],'deny')
        artifact.write_text('correct')
        plan.write_text(plan.read_text().replace('[ ]','[x]'))
        self.run_map(context.show(project, True)['verify_current'])
        view = context.show(project, True)
        review = view['submissions']['close']['review']
        self.assertTrue(review['native_binding'])
        self.assertNotIn('deliver',view['submissions'])
        ticket = json.loads(self.run_map(review['prepare_command']))
        spawn = dict(message=ticket['spawn_message'])
        if named:
            tool_name = 'collaborationspawn_agent'
            spawn['task_name'] = ticket['task_name'] if private_message else 'review'
            if private_message:
                self.assertRegex(ticket['task_name'], r'^glr_[0-9a-f]{28}$')
                self.assertIn('task_name', review['dispatch'])
                spawn['message'] = 'gAAAAA'+'a'*1028+'=='
            blocked = self.tool('PreToolUse',tool_name,'dispatch',spawn)
            self.assertEqual(blocked['hookSpecificOutput']['permissionDecision'], 'deny')
            spawn['fork_turns'] = 'none'
            if private_message:
                for delta in (dict(task_name='glr_'+'0'*28), dict(message='Do something else.'),
                              dict(fork_turns='all'),dict(fork_context=True),dict(prompt='different'),
                              dict(message=''), dict(model='arbitrary')):
                    denial = self.tool('PreToolUse',tool_name,'invalid',spawn | delta)
                    self.assertEqual(denial['hookSpecificOutput']['permissionDecision'], 'deny')
                self.assertIsNone(host.attempts(host.folder(project)[1])[0]['call_id'])
            ack = {'task_name':'/root/'+spawn['task_name']}
        else:
            tool_name = 'spawn_agent'
            ack = {'agent_id':'reader'}
        self.assertEqual(self.tool('PreToolUse',tool_name,'dispatch',spawn),{})
        if private_message:
            self.assertEqual(self.tool('PreToolUse',tool_name,'again',spawn)
                             ['hookSpecificOutput']['permissionDecision'],'deny')
            with self.assertRaisesRegex(ValueError, 'task name'):
                self.tool('PostToolUse',tool_name,'dispatch',spawn,tool_response={'task_name':'/root/wrong'})
            self.assertNotIn('deliver', context.show(project,True)['submissions'])
        self.tool('PostToolUse',tool_name,'dispatch',spawn,tool_response=json.dumps(ack))
        if named:
            # The named host can deliver the task path to the parent and a
            # different UUID to the child before its initial message is visible.
            external = tempfile.TemporaryDirectory()
            self.addCleanup(external.cleanup)
            profile = Path(external.name).resolve()
            header = profile/'sessions/rollout-example-reader.jsonl'
            header.parent.mkdir(parents=True)
            metadata = dict(id='reader', cwd=str(project), agent_path=ack['task_name'], source={
                'subagent': {'thread_spawn': {'agent_path':ack['task_name'],'parent_thread_id':'other'}}})
            with mock.patch.dict(os.environ, CODEX_HOME=str(profile)):
                header.write_text(json.dumps({'type':'session_meta','payload':metadata})+'\n')
                first = self.tool('PreToolUse','Bash','unknown',{'command':'ls'},agent_id='reader',transcript_path=str(header))
                self.assertNotIn(ticket['ready_command'], first['hookSpecificOutput']['permissionDecisionReason'])
                metadata['source']['subagent']['thread_spawn']['parent_thread_id'] = self.session
                header.write_text(json.dumps({'type':'session_meta','payload':metadata})+'\n')
                bound = self.tool('PreToolUse','Bash','discover',{'command':'ls'},agent_id='reader',transcript_path=str(header))
                self.assertIn(ticket['ready_command'], bound['hookSpecificOutput']['permissionDecisionReason'])
        self.tool('PreToolUse','Bash','ready',{'command':ticket['ready_command']},agent_id='reader')
        ready = json.loads(self.run_map(ticket['ready_command']))
        self.assertIn(self.request,ready['assignment'])
        self.assertIn('Include permission clauses in coverage', ready['instructions'])
        self.assertIn('counterexample=null', ready['instructions'])
        self.assertIn('set artifact to one inspected project-relative file', ready['instructions'])
        self.assertEqual(ready['project_texts']['basis.tsv']['text'], basis.read_text())
        self.assertEqual(ready['project_texts']['answer.txt']['text'], 'correct')
        frozen, = (state/'evidence/host').glob('review-process-*.jsonl')
        self.assertIn(str(frozen.relative_to(project)), ready['assignment'])
        stages = [json.loads(line) for line in frozen.read_text().splitlines()]
        self.assertEqual(stages[0]['initial_files']['answer.txt'], 'missing')
        self.assertEqual(stages[0]['review_files']['answer.txt'], host.store._hash(b'correct'))
        checks = [row for row in stages if row['type'] == 'original-check']
        self.assertEqual([row['details']['AC-1']['exit'] for row in checks], [1,0])
        self.assertNotEqual(checks[0]['artifact'],checks[1]['artifact'])
        scope = {'contract': stages[0]['contract'], 'artifact': stages[0]['review_artifact']}
        owner = dict(session='other', backend='codex', run=stages[0]['run'])
        self.assertEqual(context.staged_review_rows(project,owner,scope),[])
        dispatch_record = project/ready['dispatch_evidence']
        dispatch_bytes = dispatch_record.read_bytes()
        self.assertEqual(json.loads(dispatch_bytes)['payload']['reviewer'], 'reader')
        modes = json.loads((ROOT/'assets/ordinary-advice.json').read_bytes())
        self.assertEqual('review_evidence' in ready, bool(modes['review-handoff']))
        if modes['review-handoff']:
            materials = ready['review_evidence']
            self.assertEqual(materials['dispatch']['text'].encode(), dispatch_bytes)
            self.assertEqual(materials['approval']['artifact'], '.goal/goal.md')
            self.assertIn(materials['approval']['text'], (state/'goal.md').read_text().splitlines())
        self.assertEqual(self.tool('PreToolUse','Bash','inspect',{'command':'cat answer.txt'},agent_id='reader'),{})
        for target in (frozen,dispatch_record,state/'goal.md'):
            self.assertEqual(self.tool('PreToolUse','Bash','bound-read',
                                       {'command':shlex.join(['cat',str(target)])},agent_id='reader'),{})
        for command in ['cat .goal/loop-log.md','cat answer.txt .goal/verdicts.rec',
                        'ls .goal/evidence/host', 'cat .goal/evidence/host/review-return-old.json']:
            with self.subTest(command=command):
                blocked = self.tool('PreToolUse','Bash','private-read',{'command':command},agent_id='reader')
                self.assertEqual(blocked.get('hookSpecificOutput',{}).get('permissionDecision'),'deny')
        denied = self.tool('PreToolUse','Bash','mutate',{'command':'touch forbidden'},agent_id='reader')
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'],'deny')
        report = json.dumps({'coverage':[dict(requirement=self.request, criteria=['AC-1'], verdict='PASS',
                                              artifact='answer.txt', observation='The file contains exactly correct.',
                                              counterexample=None)]})
        for states in ({'reader':'running'}, {'foreign':{'completed':report}}):
            self.tool('PostToolUse','wait_agent','wait',{},tool_response={'status':states})
        self.assertNotIn('deliver', context.show(project,True)['submissions'])
        with self.assertRaisesRegex(ValueError, 'native child'):
            host.reconcile(project,dict(agentId='reader',status='completed',content=report),self.session,'codex')
        if named:
            notice = self.tool('PostToolUse','collaborationwait_agent','wait',{},
                               tool_response='{"message":"Wait completed.","timed_out":false}')
            self.assertIn('list_agents', notice['hookSpecificOutput']['additionalContext'])
            self.assertNotIn('deliver', context.show(project,True)['submissions'])
            ret = self.tool('PostToolUse','collaborationlist_agents','list',{},tool_response=json.dumps({'agents':[
                {'agent_name':'/root','agent_status':'running'},
                {'agent_name':ack['task_name'],'agent_status':{'completed':report}}]}))
        else:
            ret = self.tool('PostToolUse','multi_agent_v1wait_agent','wait',{'targets':['reader']},
                            tool_response=json.dumps({'status':{'reader':{'completed':report}},'timed_out':False}))
        self.assertIn('CONTEXT: REVIEW',ret['hookSpecificOutput']['additionalContext'])
        patch = {'patch':'*** Begin Patch\n*** Update File: answer.txt\n@@\n-correct\n+edited\n*** End Patch'}
        basis.write_text('expected\tincomplete\n')
        self.assertNotIn('deliver', context.show(project, True)['submissions'])
        self.assertEqual(self.tool('PreToolUse','apply_patch','changed-source',patch), {})
        basis.write_text('expected\tcorrect\n')
        self.assertNotIn('deliver',context.show(project,True).get('submissions',{}))
        self.tool('PostToolUseFailure','apply_patch','changed-source',patch,is_error=True)
        view = context.show(project, True)
        if close_then_receipt:
            entry = view['submissions']['close']
            step = subprocess.run(shlex.split(entry['command']), cwd=project, capture_output=True,
                                  text=True, timeout=45, input=json.dumps(dict(
                progress='yes', exit_signal='yes', adversarial='clear',
                adversarial_note='The bound independent review verified the saved answer.')))
            self.assertEqual(step.returncode, 0, step.stdout+step.stderr)
            claimed = context.show(project, True)
            self.assertEqual(claimed['next'], 'verify-gate-and-deliver')
            self.assertNotIn('end', claimed['actions'])
            receipt = claimed['next_command']
            self.assertIn(' receipt ', receipt)
            _, end = context.controller_view(project, state)
            stopped = self.tool('PreToolUse', 'exec_command', 'model-end', {'cmd':shlex.join(end)})
            self.assertIn(receipt, stopped['hookSpecificOutput']['permissionDecisionReason'])
            self.assertFalse(list((state/'evidence/host').glob('accepted-*.json')))
            self.assertEqual(self.tool('PreToolUse','exec_command','delivery',dict(cmd=receipt)), {})
            output = self.run_map(receipt)
            if late_edit:
                artifact.write_text('obsolete receipt')
            response = self.tool('PostToolUse','exec_command','delivery',dict(cmd=receipt),
                                 tool_response=dict(exit_code=0, output=output))
            if late_edit:
                self.assertNotIn('Final Gate passed', str(response))
                self.assertFalse(list((state/'evidence/host').glob('accepted-*.json')))
                self.assertNotIn('next_command',context.show(project, True))
                return
            self.assertIn('Final Gate passed', response['hookSpecificOutput']['additionalContext'])
            self.assertEqual(len(list((state/'evidence/host').glob('accepted-*.json'))), 1)
            acceptance = host.load(next((state/'evidence/host').glob('accepted-*.json')))
            latest = json.loads((state/context.VERIFICATION_FEEDBACK).read_bytes())['observations'][-1]
            self.assertEqual(acceptance['observation_id'], latest['id'])
            self.assertEqual(acceptance['execution_route']['action'], 'receipt')
            self.assertEqual(acceptance['effect_id'], acceptance['execution_route']['steps'][0]['effect_id'])
            self.assertEqual(self.prompt('$goal-loop pause')['decision'], 'block')
            self.assertEqual(commands.status(project)['state'], 'paused')
            return
        deliver = view['submissions']['deliver']['ready_command']
        if named:
            hint = self.tool('PreToolUse','apply_patch','revise',patch)['hookSpecificOutput']
            self.assertEqual(hint['permissionDecision'], 'deny')
            self.assertIn(deliver,hint['permissionDecisionReason'])
            self.assertEqual(self.tool('PreToolUse','apply_patch','repair',patch), {})
        else:
            self.hook('UserPromptSubmit',prompt='Revise the output again.')
            self.assertEqual(self.tool('PreToolUse','apply_patch','new-request',patch), {})
        if close_body:
            note = dict(progress='yes', exit_signal='yes', adversarial='clear',
                        adversarial_note="The independent reader's observation covers the saved answer.")
            deliver = view['submissions']['close']['command'] + " <<'JSON'\n"+json.dumps(note)+"\nJSON"
        fields = dict(cmd=deliver)
        blocked = self.tool('PreToolUse','exec_command','pending-delivery',fields)
        self.assertEqual(blocked.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',blocked)
        self.tool('PostToolUseFailure','apply_patch','repair' if named else 'new-request',patch,is_error=True)
        self.assertEqual(self.tool('PreToolUse','exec_command','delivery',fields), {})
        for duplicate in ('delivery','second'):
            refusal = self.tool('PreToolUse','exec_command',duplicate,fields)
            self.assertEqual(refusal['hookSpecificOutput']['permissionDecision'],'deny')
        if close_body:
            step = subprocess.run(shlex.split(view['submissions']['close']['command']), cwd=project, capture_output=True,
                                  text=True, input=json.dumps(note), timeout=45)
            self.assertEqual(step.returncode, 0, step.stdout+step.stderr)
            result = step.stdout
        else:
            result = self.run_map(deliver)
        response = self.tool('PostToolUse','exec_command','delivery',fields,tool_response=dict(exit_code=0,output=result))
        self.assertIn('Final Gate passed',str(response))
        acceptance = host.load(next((state/'evidence/host').glob('accepted-*.json')))
        self.assertEqual(acceptance['decision'],view['execution_route']['decision_id'])
        self.assertEqual(acceptance['effect_id'],view['execution_route']['steps'][0]['effect_id'])
        self.assertEqual(acceptance['execution_route']['scope_revision'],view['revision'])
        self.assertEqual(acceptance['execution_route']['action'],'submit')
        self.assertIn(acceptance['observation_id'],view['execution_route']['basis_refs'])
        self.assertTrue(commands.check(project)['completion_verified'])
        self.assertEqual(dispatch_record.read_bytes(), dispatch_bytes)

    def test_review_sources_only_exposes_complete_declared_project_texts(self):
        (self.root/'input').write_bytes(b'signed\trow\n')
        (self.root/'unused').write_bytes(b'private')
        (self.root/'binary').write_bytes(b'x\x00')
        (self.root/'huge').write_bytes(b'a'*4097)
        (self.root/'alias').symlink_to(self.root/'unused')
        names = ['input','binary','alias','../other','.git/config','huge']
        row = {'review_index':{'files':{}, 'checks':[{'inputs':names}]}}
        shown = host.review_sources(self.root, row)
        self.assertEqual(shown, {'input':{'text':'signed\trow\n', 'sha256':host.store._hash(b'signed\trow\n')}})

    def test_failed_review_startup_never_counts_a_duplicate_or_another_scope(self):
        row = dict(id='a', phase='failed', call_id='c', backend='codex', session='s', run='r',
                   review_kind='initial', review=dict(artifact='one', contract='k', iteration=1))
        for other in (row, dict(row, id='b', session='new'), dict(row, id='c', ready=True),
                      dict(row, id='d', review=dict(row['review'], artifact='two')),
                      dict(row, id='e', phase='cancelled')):
            self.assertIn('fresh review ticket', host.failed_review_hint(row, [row, other]))
        self.assertIn('Stop automatic retries', host.failed_review_hint(row, [row, dict(row,id='b',call_id='other')]))
        self.assertIsNone(host.failed_review_hint(dict(row, ready=True), [row]))
        self.assertIsNone(host.failed_review_hint(dict(row, phase='prepared'), [row]))

    def test_reviewer_hint_only_names_existing_assigned_files(self):
        path = self.root/'.goal/evidence/host'
        path.mkdir(parents=True, exist_ok=True)
        assigned = path/('review-process-'+'a'*64+'.jsonl')
        assigned.touch()
        private = path/'attempt-other.json'
        private.touch()
        row = dict(id='a'*32, review_history=str(assigned.relative_to(self.root)),
                   supplement=dict(history=str(private.relative_to(self.root))))
        hint = host.review_read_hint(self.root, row)
        self.assertIn('cat '+row['review_history'], hint)
        self.assertNotIn(private.name, hint)
        self.assertNotIn('review-dispatch-', hint)
        assigned.unlink()
        assigned.symlink_to(private)
        self.assertNotIn(assigned.name, host.review_read_hint(self.root, row))

    def test_codex_method_evidence_uses_exact_file_operations(self):
        codex = host.module('goal_codex')
        file = self.root/'source'
        file.write_text('{"unit":"A"}\n')
        read = dict(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'cat source'},
                    tool_response=file.read_text())
        observed = codex.evidence_tool(self.root, codex.normalized(read))
        self.assertEqual((observed['tool_name'], observed['tool_response']), ('Read', file.read_text()))
        self.assertEqual(observed['tool_input']['file_path'], str(file))
        mixed = dict(read, tool_input={'command':'cat source; cat source'})
        self.assertEqual(codex.evidence_tool(self.root, mixed), mixed)
        def ticket(command):
            return codex.project_read(self.root, 'Bash', {'command':command}, allowed=lambda path: path == file)
        self.assertTrue(ticket('cat -n source'))
        self.assertTrue(ticket('/bin/cat -n source'))
        (self.root/'private').touch()
        for forbidden in ('cat -n private', 'cat -n source private', 'cat -n source | head',
                          'cat -n source; pwd', 'cat -n ../source', 'cat -n', 'cat -n -'):
            self.assertFalse(ticket(forbidden), forbidden)
        self.assertTrue(codex.project_read(self.root, 'Bash', {'command':'ls -la .'}))
        self.assertTrue(codex.project_read(self.root, 'Bash', {'command':'cat "source"'}))
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'ls /'}))
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'cat "$(pwd)/source"'}))
        progress = dict(read, tool_response={'session_id': 123, 'exit_code': None, 'output': 'partial'})
        self.assertEqual(codex.normalized(progress)['hook_event_name'], 'CommandInFlight')
        edit = dict(tool_name='apply_patch', tool_input={'command':
                    '*** Begin Patch\n*** Update File: source\n@@\n-a\n+b\n*** End Patch'})
        result = codex.evidence_tool(self.root, edit)
        self.assertEqual(result['tool_input'], {'file_path': 'source', 'old_string': 'a\n', 'new_string': 'b\n'})
        edit['tool_input']['command'] = edit['tool_input']['command'].replace('*** End Patch', '*** Delete File: b\n*** End Patch')
        self.assertEqual(codex.evidence_tool(self.root, edit), edit)
        self.assertEqual(codex.patch_paths(edit), ['source', 'b'])


    def test_numbered_batch_and_shell_patch_remain_observation_only(self):
        codex = host.module('goal_codex')
        methods = host.module('goal_methods')
        (self.root/'source').write_text('one\ntwo\n')
        (self.root/'answer').write_text('old\n')
        returned = methods.initial_display(dict(tool_use_id='actual-call', tool_response=
            'listing\n     1\tone\n     2\ttwo\n---\n     1\told\n     2\tvalue\n'))
        self.assertNotIn('path', returned)
        work = dict(files=['answer'], open=['one'])
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [returned])
        self.assertEqual(work['initial_reads']['actual-call#2']['path'], 'source')
        (self.root/'source').write_text('one\nchanged\n')
        work.pop('initial_reads')
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [returned])
        self.assertNotIn('initial_reads', work)
        raw = methods.initial_display(dict(tool_use_id='mixed-shell',tool_response='header\none\nchanged\nfooter'))
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [raw])
        self.assertEqual(work['initial_reads']['mixed-shell#2']['native_call'], 'mixed-shell')
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'cat source; cat answer'}))
        patch = "cd "+str(self.root)+" && apply_patch <<'PATCH'\n*** Begin Patch\n*** Update File: answer\n@@\n-old\n+new\n*** End Patch\nPATCH\ncat -n answer"
        for suffix, kind in [('', 'Edit'), ('; cat source','Bash')]:
            payload = dict(tool_name='Bash', tool_input=dict(command=patch+suffix))
            self.assertEqual(codex.evidence_tool(self.root, payload)['tool_name'],kind)
        semicolon = dict(tool_name='Bash',tool_input=dict(command=patch.replace(' && apply_patch','; apply_patch')))
        self.assertEqual(codex.evidence_tool(self.root,semicolon)['tool_name'],'Edit')
        for delimiter in ('PATCH', '"PATCH"'):
            literal = patch.replace("<<'PATCH'", '<<'+delimiter)
            payload = dict(tool_name='Bash', tool_input={'command':literal})
            self.assertEqual(codex.evidence_tool(self.root,payload)['tool_name'],'Edit')
        for dynamic in ('$VALUE', '`pwd`', r'\n'):
            shell = patch.replace("<<'PATCH'", '<<PATCH').replace('+new', '+'+dynamic)
            payload = dict(tool_name='Bash', tool_input={'command':shell})
            self.assertEqual(codex.evidence_tool(self.root,payload)['tool_name'],'Bash')
        plan = '*** Update File: .goal/work-plan.md\n@@\n-- [ ] T1\n+- [x] T1\n'
        combined = dict(tool_name='Bash',tool_input=dict(command=patch.replace('*** End Patch',plan+'*** End Patch')))
        self.assertEqual(codex.evidence_tool(self.root, combined)['tool_input']['file_path'],'answer')
        renamed = combined['tool_input']['command'].replace('.goal/work-plan.md','another-deliverable')
        self.assertEqual(codex.evidence_tool(self.root,dict(combined,tool_input={'command':renamed}))['tool_name'],'Bash')


class CodexPackage(unittest.TestCase):
    def test_native_package_discovery_and_runtime_clock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            built = root/'source'
            subprocess.run([sys.executable, '-I', str(ROOT/'adapters/codex/build.py'), '--output', str(built)],
                           check=True, capture_output=True)
            plugin = built/'plugins/goal-loop'
            native = json.loads((plugin/'hooks/hooks.json').read_text())['hooks']
            self.assertTrue(all('--backend codex --plugin-entry' in group[0]['hooks'][0]['command']
                                for group in native.values()))
            self.assertEqual((plugin/'runtime/hooks/hooks.json').read_bytes(), (ROOT/'hooks/hooks.json').read_bytes())
            if not shutil.which('codex'):
                return
            config = root/'codex-home'
            config.mkdir()
            env = dict(os.environ, CODEX_HOME=str(config))
            for args in (['marketplace', 'add', str(built)], ['add', 'goal-loop@goal-loop-local']):
                subprocess.run(['codex', 'plugin', *args], cwd=root, env=env, capture_output=True, check=True)
            version = json.loads((plugin/'.codex-plugin/plugin.json').read_text())['version']
            installed = config/'plugins/cache/goal-loop-local/goal-loop'/version
            self.assertTrue((installed/'skills/goal-loop/SKILL.md').is_file())
            if sys.platform == 'darwin':
                script = installed/'runtime/scripts/goal_runner.py'
                probe = [sys.executable, '-IB', '-c',
                         'import runpy, sys; print(runpy.run_path(sys.argv[1])["boot_identity"]())', str(script)]
                native_id = subprocess.check_output(probe, cwd=root, env=env)
                sandbox_id = subprocess.check_output(['codex', 'sandbox', '--', *probe], cwd=root, env=env)
                self.assertEqual(native_id, sandbox_id)


if __name__ == '__main__':
    unittest.main()
