"""The installed hook and original Gate meet at the durable native result."""
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid


SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
SPEC = importlib.util.spec_from_file_location('desktop_delivery', SCRIPTS/'goal_delivery.py')
delivery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(delivery)


class DesktopDelivery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='goal-desktop-delivery-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base/'project'
        self.root.mkdir()
        self.config = self.base/'home/.claude'
        self.project = self.config/'projects/work'
        self.project.mkdir(parents=True)
        self.native_state = self.config/delivery.DESKTOP
        self.native_state.parent.mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(self.config.parent), CLAUDE_CONFIG_DIR=str(self.config))
        patch_env = patch.dict(os.environ, HOME=self.env['HOME'], CLAUDE_CONFIG_DIR=self.env['CLAUDE_CONFIG_DIR'])
        patch_env.start()
        self.addCleanup(patch_env.stop)
        self.artifact = self.root/'cli.py'
        self.artifact.write_text('print("bad")\n')
        (self.root/'check.py').write_text('from pathlib import Path\nimport sys\n'
            'sys.exit(0 if Path(sys.argv[1]).read_text().splitlines()[0] == \'print("fixed")\' else 1)\n')
        self.objective = 'Repair cli.py to keep the explicit value.'
        self.prompt = '/goal-loop-host:goal-loop '+self.objective
        self.session = str(uuid.uuid4())
        self.old_result = str(uuid.uuid4())
        self.set_member(self.session, 'running', completionResultId=self.old_result)
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[
            dict(name='Explicit value', argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))

    def transcript(self, session):
        return self.project/(session+'.jsonl')

    def set_member(self, session, state, **fields):
        members = json.loads(self.native_state.read_text())['members'] if self.native_state.exists() else {}
        members[session] = dict(sessionId=session, rootSessionId=session, state=state, stopped=state=='stopped', **fields)
        self.native_state.write_text(json.dumps(dict(members=members)))

    def hook(self, kind, *, session=None, **fields):
        use = session or self.session
        return delivery.host.hook(dict(hook_event_name=kind, cwd=str(self.root), session_id=use,
            transcript_path=str(self.transcript(use)), **fields), 'claude')

    def append(self, session, kind, message, **fields):
        point = datetime.now(timezone.utc).isoformat()
        row = dict(type=kind, cwd=str(self.root), sessionId=session, isSidechain=False, uuid=str(uuid.uuid4()),
                   timestamp=point, message=message, **fields)
        with self.transcript(session).open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        return row

    def command(self, name, *args):
        return subprocess.run([sys.executable, '-I', str(SCRIPTS/name), *map(str, args)],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=18)

    def test_exact_objective_and_uncovered_follow_up(self):
        other = str(uuid.uuid4())
        self.set_member(other, 'running')
        extra = self.prompt+' Also visually inspect the UI.'
        self.assertEqual(self.hook('UserPromptSubmit', session=other, prompt=extra), {})
        self.assertFalse((self.root/'.goal/runner.json').exists())
        accepted = self.hook('UserPromptSubmit', prompt=self.prompt)
        instructions = accepted['hookSpecificOutput']['additionalContext']
        self.assertIn('approved checks', instructions)
        self.assertIn(f'Project directory: {self.root}', instructions)
        self.assertIn('with offset 1 and limit 80', instructions)
        denied = self.hook('PreToolUse', tool_name='Write', tool_input={'file_path': 'check.py'})
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
        self.hook('UserPromptSubmit', prompt='Also require a visual review of the output.')
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['state'], 'review-required')
        self.assertEqual(status['delivery']['unresolved'], ['Also require a visual review of the output.'])
        self.assertFalse(status['completion_verified'])

    def test_wait_for_native_result_then_recover_once_and_invalidate_modified_delivery(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        user = self.append(self.session, 'user', dict(content=self.prompt))
        self.artifact.write_text('print("fixed")\n')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='The repair is saved.', stop_hook_active=False)
        with patch.object(delivery, 'launch') as launch:
            delivery.stop(self.root, delivery.current(self.root), payload)
            delivery.stop(self.root, delivery.current(self.root), payload)
            self.assertEqual(launch.call_count, 1)
        pending = delivery.current(self.root)
        self.assertEqual(pending['state'], 'awaiting-terminal')
        self.assertIsNone(delivery.terminal(self.root, pending))
        answer = self.append(self.session, 'assistant', dict(content=[dict(type='text', text=payload['last_assistant_message'])],
                                                               stop_reason='end_turn'), parentUuid=user['uuid'])
        when = datetime.now(timezone.utc).isoformat()
        self.set_member(self.session, 'completed', completionResultId=self.old_result, completedAt=when,
                        result=payload['last_assistant_message'])
        self.assertIsNone(delivery.terminal(self.root, pending))
        self.set_member(self.session, 'completed', completionResultId=str(uuid.uuid4()), completedAt=when,
                        result=payload['last_assistant_message'])
        self.assertEqual(delivery.terminal(self.root, pending)['assistant'], answer['uuid'])
        for _ in range(2):
            resumed = self.command('goal_delivery.py', 'settle', self.root, pending['run'])
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
        result = delivery.current(self.root)
        self.assertEqual(result['state'], 'completed', result.get('last_error'))
        self.assertTrue(result['gate']['completion_verified'])
        self.assertEqual((self.root/'.goal/loop-log.md').read_text().count('## iteration '), 1)
        # The digest must become stale even when the checked behavior stays the same.
        self.artifact.write_text('print("fixed")\n# unrelated change\n')
        observed = self.command('goal_commands.py', 'status', '--project', self.root)
        self.assertEqual(json.loads(observed.stdout)['state'], 'stale')
        observed = self.command('goal_commands.py', 'check', '--project', self.root)
        self.assertNotEqual(observed.returncode, 0)
        self.assertFalse(json.loads(observed.stdout)['completion_verified'])

    def test_three_empty_automatic_rounds_and_resume_keep_original_run(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        before = delivery.current(self.root)
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Still working.', stop_hook_active=False)
        failure = dict(result=2, stdout='GATE: VERIFY AC-1|FAIL|exit=1\n',
                       stderr='GATE: NO-GO reason=verify-failures:fail=1 broken=0\n')
        with patch.object(delivery, 'gate', return_value=failure), patch.object(delivery, 'launch'):
            reply = delivery.stop(self.root, before, payload)
            for index in range(3):
                self.assertEqual(reply['decision'], 'block')
                if index == 1:
                    self.assertIn('Change approach', reply['reason'])
                elif index == 2:
                    self.assertIn('Isolate one failing example', reply['reason'])
                duplicate = delivery.stop(self.root, delivery.current(self.root), payload)
                self.assertEqual(duplicate, reply)
                self.assertEqual(len(delivery.current(self.root)['check_history']), index + 1)
                self.artifact.write_text(f'print("bad")\n# edit {index}\n')
                self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+reply['reason']), isMeta=True)
                reply = delivery.stop(self.root, delivery.current(self.root), dict(payload, stop_hook_active=True))
        current = delivery.current(self.root)
        self.assertEqual(reply, {})
        self.assertEqual(current['empty'], 3)
        self.assertEqual(current['rounds'], 3)
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['loop_feedback']['action'], 'report-gap')
        self.assertEqual(status['loop_feedback']['comparisons'], 3)
        self.set_member(self.session, 'stopped')
        resumed_session = str(uuid.uuid4())
        self.set_member(resumed_session, 'running')
        result = self.hook('UserPromptSubmit', session=resumed_session, prompt=delivery.RESUME)
        self.assertIn('Continue the saved goal', result['hookSpecificOutput']['additionalContext'])
        after = delivery.current(self.root)
        self.assertEqual((before['run'], before['deadline']), (after['run'], after['deadline']))
        self.assertEqual(after['turn']['session'], resumed_session)
        self.assertEqual(after['objective'], before['objective'])
        self.assertEqual(after['check_history'], [])

    def test_unmeasurable_final_check_cannot_confirm_an_exhausted_business_repair(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        record = delivery.current(self.root)
        failed = dict(result=2, stdout='GATE: VERIFY AC-1|FAIL|exit=1\n',
                      stderr='GATE: NO-GO reason=verify-failures:fail=1 broken=0\n')
        stopped = delivery.update(self.root, record, state='awaiting-terminal', empty=3,
            stop=dict(files=record['last_files'], preflight=failed))
        broken = dict(result=2, stdout='GATE: VERIFY AC-1|BROKEN|checker unavailable\n',
                      stderr='GATE: NO-GO reason=verify-failures:fail=0 broken=1\n')
        with patch.object(delivery, 'gate', return_value=broken), patch.object(delivery, 'terminal', return_value={'result': 'saved'}):
            delivery.settle_owned(self.root, stopped['run'])
        final = delivery.current(self.root)
        self.assertEqual(final['state'], 'needs-resume')
        self.assertEqual(final['verified'], broken)


if __name__ == '__main__':
    unittest.main()
