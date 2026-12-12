"""Exercise ordinary tool admission and original recovery on a real committed ledger."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
HOST = [sys.executable, '-I', str(SCRIPTS / 'goal_host.py')]


class OrdinaryViewRecovery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.session = 'primary-ordinary'
        self.state = self.root / '.goal'
        self.log = self.state / 'loop-log.md'
        self.cli = shlex.join(['bash', str(SCRIPTS / 'goal_ctl.sh'), 'recover', '--project', str(self.root)])
        subprocess.run([*HOST, 'begin', str(self.root), 'claude', self.session], capture_output=True, check=True)

    def hook(self, event='PreToolUse', session=None, **fields):
        payload = dict(cwd=str(self.root), session_id=session or self.session, hook_event_name=event, **fields)
        result = subprocess.run([*HOST, 'hook', '--backend', 'claude'], input=json.dumps(payload),
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout).get('hookSpecificOutput', {})

    def bash(self, command, **fields):
        return self.hook(tool_name='Bash', tool_input={'command': command}, **fields)

    def assert_denied(self, output):
        self.assertEqual(output.get('permissionDecision'), 'deny', output)

    def management(self, action='recover'):
        # Native management prompts execute immediately. Fault injection needs
        # the standalone command so the test controls exactly when it runs.
        return shlex.join([sys.executable, '-I', str(SCRIPTS/'goal_commands.py'), action,
                           '--project', str(self.root), '--backend', 'claude', '--session', self.session])

    def test_managed_edit_refused_at_dispatch_while_user_authored_files_remain_writable(self):
        (self.root / 'alias').symlink_to(self.log)
        for tool, path in [('Write', self.log), ('Edit', '.goal/runner.clock'), ('MultiEdit', 'alias'),
                           ('Write', '.goal/store/commits/current'), ('Edit', '.goal/evidence/raw/12.txt')]:
            with self.subTest(path=path):
                self.assert_denied(self.hook(tool_name=tool, tool_input={'file_path': str(path)}))
        for path in ['.goal/goal.md', '.goal/work-plan.md', '.goal/pre-reg.md', '.goal/proposals/close-iteration.json',
                     '.goal/evidence/external-review.md', 'router.js']:
            with self.subTest(path=path):
                self.assertEqual(self.hook(tool_name='Write', tool_input={'file_path': path}), {})
        self.assertEqual(self.hook(tool_name='Read', tool_input={'file_path': str(self.log)}), {})

    def test_scoped_controller_can_recover_view_and_continue_on_original_run(self):
        original = self.log.read_bytes()
        pointer = self.state / 'store/commits/current'
        committed = pointer.read_bytes()
        runner = (self.state / 'runner.json').read_bytes()
        for command in [self.cli, self.management()]:
            with self.subTest(command=command):
                self.log.write_bytes(original + b'uncommitted change\n')
                self.assertFalse((self.state / 'store/pending').exists())
                self.assert_denied(self.bash('pwd'))
                self.assertEqual(self.bash(command), {})
                subprocess.run(shlex.split(command), capture_output=True, check=True)
                self.assertEqual(self.log.read_bytes(), original)
                self.assertEqual(pointer.read_bytes(), committed)
                self.assertEqual((self.state / 'runner.json').read_bytes(), runner)
                self.assertEqual(self.bash('pwd'), {})
                self.assertEqual(self.hook(tool_name='Edit', tool_input={'file_path': 'router.js'}), {})

    def test_only_bound_recovery_reaches_controller_on_view_mismatch(self):
        command = self.management()
        self.log.write_bytes(b'uncommitted edit\n')
        for candidate in [self.cli + ' && pwd', self.cli + '\ntrue', self.cli.replace(str(self.root), '/tmp'),
                          self.cli.replace(str(SCRIPTS), '/tmp'), command.replace(self.session, 'other')]:
            with self.subTest(command=candidate):
                self.assert_denied(self.bash(candidate))
        self.assert_denied(self.bash(self.cli, agent_id='worker'))
        self.assert_denied(self.bash(self.cli, session='other'))
        self.assert_denied(self.bash(command, session='other'))
        self.assert_denied(self.hook(tool_name='Bash', tool_input={'command': command, 'run_in_background': True}))
        self.assertEqual(self.bash('pwd', session='unrelated-ordinary-session'), {})

    def stamped_contract(self):
        goal = self.state / 'goal.md'
        goal.write_text('# Goal\n\n## Objective\n\nSave the answer.\n\n## Acceptance criteria\n\n'
                        '- AC-1 | answer is correct | check: `test -f answer.txt` | expected: exit=0\n\n'
                        '## Budget knobs\n\nmax_iterations=1\n\n'
                        '## Approval\n\napproved: PENDING\n')
        (self.root / 'answer.txt').write_text('correct\n')
        ctl = ['bash', str(SCRIPTS / 'goal_ctl.sh')]
        subprocess.run([*ctl, 'stamp', '--auto', '--project', str(self.root)], capture_output=True, check=True)
        return goal

    def test_controller_cannot_replace_a_stamped_approval_with_native_edits(self):
        goal = self.stamped_contract()
        original = goal.read_text()
        marker = re.search(r'^approved: .+$', original, re.M).group()
        reset = dict(old_string=marker, new_string='approved: PENDING')
        for tool, fields in [('Edit', reset), ('MultiEdit', dict(edits=[reset])),
                             ('Write', dict(content=original.replace(marker, 'approved: deadbeef'))),
                             ('Write', dict(content=original+'\n'+marker+'\n'))]:
            with self.subTest(tool=tool, fields=fields):
                result = self.hook(tool_name=tool, tool_input=dict(file_path=str(goal), **fields))
                self.assert_denied(result)
                self.assertIn('approval marker', result['permissionDecisionReason'])
        self.assertEqual(self.hook(tool_name='Write', tool_input=dict(file_path=str(goal), content=original)), {})
        self.assertEqual(self.hook(tool_name='Read', tool_input=dict(file_path='answer.txt')), {})
        self.assertEqual(goal.read_text(), original)

    def test_native_body_change_with_valid_marker_must_not_invalidate_the_gate(self):
        goal = self.stamped_contract()
        original = goal.read_text()
        edit = dict(old_string='expected: exit=0', new_string='expected: exit=1')
        for tool, fields in [('Edit', edit), ('MultiEdit', dict(edits=[edit])),
                             ('Write', dict(content=original.replace('answer is correct', 'all good'))),
                             ('Write', dict(content=original+'objective: maximize AC-1\n'))]:
            with self.subTest(tool=tool):
                result = self.hook(tool_name=tool, tool_input=dict(file_path=str(goal), **fields))
                self.assert_denied(result)
                self.assertIn('proposed amendment', result['permissionDecisionReason'])
                self.assertEqual(goal.read_text(), original)
        # Keep legitimate edits outside the R3 surface possible.
        note = dict(file_path=str(goal), content=original+'\n## Notes\nDelivery in progress.\n')
        self.assertEqual(self.hook(tool_name='Write', tool_input=note), {})

    def test_resume_and_status_agree_with_dispatch_at_iteration_limit(self):
        self.stamped_contract()
        subprocess.run(['bash', str(SCRIPTS/'goal_ctl.sh'), 'close-iteration', '--project', str(self.root),
                        '--task', 'T1', '--files', 'answer.txt', '--checks-pass', '1', '--checks-fail', '0',
                        '--checks-unverifiable', '0', '--exit-signal', 'no', '--no-gate'], capture_output=True, check=True)
        cli = [sys.executable, '-I', str(SCRIPTS/'goal_commands.py')]
        head = self.state/'store/commits/current'
        before = head.read_bytes()
        response = subprocess.run([*cli, 'resume', '--project', str(self.root), '--backend', 'claude',
                                   '--session', self.session], capture_output=True, text=True)
        self.assertEqual(response.returncode, 3)
        self.assertFalse(json.loads(response.stdout)['resumed'])
        self.assertEqual(head.read_bytes(), before)
        status = json.loads(subprocess.check_output([*cli, 'status', '--project', str(self.root)]))
        self.assertTrue(status['iteration_budget']['exhausted'])
        self.assertIn('check', status['next'])

    def test_clear_can_archive_a_run_with_an_approval_from_a_previous_run(self):
        goal = self.stamped_contract()
        ctl = ['bash', str(SCRIPTS / 'goal_ctl.sh')]
        closed = subprocess.run([*ctl, 'close-iteration', '--project', str(self.root), '--task', 'T1',
                                 '--files', 'answer.txt', '--checks-pass', '1', '--checks-fail', '0',
                                 '--checks-unverifiable', '0', '--exit-signal', 'no', '--no-gate'],
                                capture_output=True, text=True)
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        state = (self.state / 'state.rec').read_bytes()
        self.assertIn(b'iteration=1\n', state)
        self.assertIn(b'max_iterations=1\n', state)
        next_close = subprocess.run([*ctl, 'close-iteration', '--project', str(self.root), '--task', 'T1',
                                     '--files', 'answer.txt', '--checks-pass', '1', '--checks-fail', '0',
                                     '--checks-unverifiable', '0', '--exit-signal', 'no', '--no-gate'],
                                    capture_output=True, text=True)
        self.assertEqual(next_close.returncode, 3, next_close.stdout + next_close.stderr)
        self.assertEqual((self.state / 'state.rec').read_bytes(), state)
        self.assertIn('iteration-budget-exhausted', self.bash('pwd')['permissionDecisionReason'])
        self.assertEqual(self.hook(tool_name='Read', tool_input={'file_path':'answer.txt'}), {})
        self.assertEqual(self.bash(self.management('check')), {})
        original_runner = (self.state / 'runner.json').read_bytes()
        original = goal.read_bytes()
        goal.write_bytes(re.sub(rb'^approved: [0-9a-f]+', b'approved: deadbeef', original, flags=re.M))
        for tool_name, tool_input in [('Read', {'file_path':'answer.txt'}), ('Write', {'file_path':'answer.txt'}),
                                      ('Bash', {'command':'pwd'}), ('Agent', {'prompt':'Continue.'})]:
            denied = self.hook(tool_name=tool_name, tool_input=tool_input)
            self.assert_denied(denied)
            self.assertIn('contract-approval-mismatch', denied['permissionDecisionReason'])
        clear = self.management('clear')
        self.assert_denied(self.bash(clear, agent_id='worker'))
        self.assert_denied(self.bash(clear+' && pwd'))
        self.assertEqual(self.bash(clear), {})
        payload = dict(hook_event_name='UserPromptSubmit', session_id=self.session, cwd=str(self.root),
                       prompt='/goal-loop-host:goal-loop clear')
        reply = json.loads(subprocess.check_output([*HOST, 'hook', '--backend', 'claude'],
                                                   input=json.dumps(payload).encode()))
        self.assertEqual(reply['decision'], 'block')
        archived, = (self.state/'history').iterdir()
        self.assertIn(str(archived), reply['reason'])
        self.assertEqual((archived / 'goal.md').read_bytes(), original)
        self.assertEqual((archived / 'runner.json').read_bytes(), original_runner)
        self.assertEqual((archived / 'state.rec').read_bytes(), state)
        self.assertEqual((archived / self.log.name).read_text().count('## iteration '), 1)
        self.assertTrue((self.root / 'answer.txt').is_file())
        self.assertFalse(goal.exists())
        self.assertIn('Ordinary Goal Loop entry', self.hook(
            'UserPromptSubmit', prompt='/goal-loop-host:goal-loop Deliver the next artifact.')['additionalContext'])
        subprocess.run([*HOST, 'enter', str(self.root)], capture_output=True, check=True)
        replacement = json.loads((self.state / 'runner.json').read_bytes())
        self.assertNotEqual(replacement['run'], json.loads(original_runner)['run'])

    def test_clear_preserves_a_copied_stamp_in_an_unapproved_draft(self):
        goal = self.state / 'goal.md'
        previous = b'# Draft\n\napproved: deadbeef 2025-01-01\n'
        goal.write_bytes(previous)
        (self.root/'answer.txt').write_text('work in progress')
        self.assert_denied(self.bash('pwd'))
        command = self.management('clear')
        self.assertEqual(self.bash(command), {})
        result = subprocess.run(shlex.split(command), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = Path(json.loads(result.stdout)['archive'])
        self.assertEqual((archive/'goal.md').read_bytes(), previous)
        self.assertFalse((archive/'check_freeze').exists())
        self.assertEqual((self.root/'answer.txt').read_text(), 'work in progress')

    def test_clear_can_resume_after_archive_fence_and_archive_publication(self):
        goal = self.state/'goal.md'
        original = b'# Draft\n\napproved: deadbeef 2025-01-01\n'
        goal.write_bytes(original)
        clear = self.management('clear')
        for stage in ('control-pointer-published', 'archive-published'):
            result = subprocess.run(shlex.split(clear), env=dict(os.environ, GOAL_COMMAND_FAULT=stage),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 91, result.stdout + result.stderr)
            self.assertEqual(self.bash(clear if stage == 'control-pointer-published' else self.management()), {})
            if stage == 'control-pointer-published':
                recovered = subprocess.run(shlex.split(self.management()), capture_output=True, text=True)
                self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                self.assertEqual(json.loads(recovered.stdout)['state'], 'paused')
        result = subprocess.run(shlex.split(self.management()), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = Path(json.loads(result.stdout)['archive'])
        self.assertEqual((archive/'goal.md').read_bytes(), original)

    def test_recover_restores_the_original_stamp_and_refuses_contract_body_changes(self):
        goal = self.stamped_contract()
        original = goal.read_bytes()
        head = self.state / 'store/commits/current'
        committed = head.read_bytes()
        frozen = (self.state / 'check_freeze').read_bytes()
        stale = re.sub(rb'^approved: [^\n]+', b'approved: deadbeef 2025-01-01', original, flags=re.M)
        command = self.management('recover')
        goal.write_bytes(stale)
        self.assertEqual(self.bash(command), {})
        for _ in range(2):
            result = subprocess.run(shlex.split(command), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(goal.read_bytes(), original)
        self.assertEqual(head.read_bytes(), committed)
        self.assertEqual((self.state / 'check_freeze').read_bytes(), frozen)
        self.assertEqual(self.bash('pwd'), {})
        edited = stale.replace(b'test -f answer.txt', b'true')
        goal.write_bytes(edited)
        for action in ('recover', 'clear'):
            result = subprocess.run(shlex.split(self.management(action)), capture_output=True, text=True)
            self.assertEqual(result.returncode, 4)
            self.assertIn('original contract outside the approval line', result.stderr)
            self.assertEqual(goal.read_bytes(), edited)
            self.assertEqual(head.read_bytes(), committed)

    def test_corrupt_authority_and_wrong_committed_run_cannot_grant_recovery(self):
        self.log.write_bytes(b'uncommitted edit\n')
        session_file, = (self.state / 'evidence/host').glob('session-*.json')
        record = json.loads(session_file.read_bytes())
        original = session_file.read_bytes()
        record['payload']['run'] = '0' * 32
        encoded = json.dumps(record['payload'], sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        record['sha256'] = sha256(encoded).hexdigest()
        session_file.write_text(json.dumps(record))
        denied = self.bash(self.cli)
        self.assert_denied(denied)
        self.assertIn('another run', denied['permissionDecisionReason'])
        session_file.write_bytes(original)
        (self.state / 'store/commits/current').write_bytes(b'corrupt')
        self.assert_denied(self.bash(self.cli))
