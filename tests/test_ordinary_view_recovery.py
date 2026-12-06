"""Exercise ordinary tool admission and original recovery on a real committed ledger."""
from hashlib import sha256
import json
from pathlib import Path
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

    def management(self):
        message = self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop recover')['additionalContext']
        return message.split('Run exactly: ', 1)[1].splitlines()[0]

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
