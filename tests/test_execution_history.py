"""Dual-host diagnostic history and native Codex release evidence."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('evaluation', ROOT/'devtools/evaluate_delivery.py')
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)
evidence = evaluation.load(ROOT/'devtools/release_evidence.py')
native = evaluation.load(ROOT/'scripts/goal_delivery.py')
host = native.host


class ExecutionHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.project, self.profile, self.intake = base/'project', base/'config', base/'intake'
        self.session, self.turn = 'session-1', 'turn-1'
        self.transcript = self.profile/'sessions/2026/12/12/rollout-test-session-1.jsonl'
        self.transcript.parent.mkdir(parents=True)
        self.project.mkdir()
        self.intake.mkdir()
        (self.profile/'goal-loop-release-intake.json').write_text(json.dumps(dict(version=1, intake=str(self.intake))))
        self.prompt = '$goal-loop Build report.txt from data.tsv.'
        self.payload = dict(hook_event_name='UserPromptSubmit', prompt=self.prompt,
                            cwd=str(self.project), session_id=self.session, turn_id=self.turn,
                            transcript_path=str(self.transcript))
        with patch.dict(os.environ, CODEX_HOME=str(self.profile), GOAL_LOOP_RELEASE_INTAKE=''):
            for _ in range(2):
                reply = host.hook(self.payload, 'codex', plugin_entry=True)
                self.assertIn('hookSpecificOutput', reply, reply)
        submission, = self.intake.glob('submission-*')
        binding, = self.intake.glob('binding-*')
        self.admission = dict(host.load(submission), control_run=host.load(binding)['control_run'])
        self.names = evaluation.read(ROOT/'assets/install-files.json')
        self.artifact = 'v2-'+'a'*64

    def rollout(self, *, wrong_call=False, result_code=0, final=True, child=False, echoed=None, standalone=None):
        project, turn = str(self.project), self.turn
        command = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_context.py'), 'submit', project,
                              '1'*64, 'deliver', '--auto', '--review-note', 'Independent review passed.'])
        checks = {name: dict(command=['bash', str(ROOT/'scripts'/f'goal_{name}.sh'), *opts, '--project', project],
                             result=0, stdout='') for name, opts in [('audit', []), ('gate', ['--check'])]}
        gate = 'GATE: GO digest='+self.artifact
        checks['gate']['stdout'] = gate
        result = dict(version=1, completion_verified=True, unresolved=[], project=project, head='f'*64, checks=checks)
        output = f'Process exited with code {result_code}\nOutput:\n'+gate+'\n'+json.dumps(result)
        if standalone is not None:
            command = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_context.py'), standalone, project])
            output = f'Process exited with code {result_code}\nOutput:\n'+json.dumps(result)
        if echoed is not None:
            command = 'cd '+shlex.quote(project)+' && '+command+'; echo "EXIT=$?"'
            output += '\nEXIT='+str(echoed)+'\n'
        rows = [
            ('session_meta', dict(id=self.session, cwd=project, parent_thread_id='worker' if child else None)),
            ('event_msg', dict(type='task_started', turn_id=turn)),
            ('turn_context', dict(turn_id=turn, cwd=project)),
            ('response_item', dict(type='message', role='user', content=[dict(type='input_text', text=self.prompt)])),
            ('response_item', dict(type='function_call', name='exec_command', arguments=json.dumps(dict(cmd=command)),
                                   call_id='deliver')),
            ('response_item', dict(type='function_call_output', call_id='other' if wrong_call else 'deliver', output=output)),
        ]
        if final:
            rows.append(('event_msg', dict(type='task_complete', turn_id=turn, last_agent_message='Delivered.')))
        with self.transcript.open('w') as f:
            for n, (kind, payload) in enumerate(rows):
                at = datetime.fromtimestamp(self.admission['origin']['epoch']+n, timezone.utc).isoformat()
                f.write(json.dumps(dict(timestamp=at, type=kind, payload=payload))+'\n')

    def test_matching_original_prompt_command_return_and_final_answer(self):
        self.rollout()
        end = evidence.codex_terminal(self.admission, native, self.names)
        self.assertEqual(end['artifact'], self.artifact)
        scope = dict(transcripts=[str(self.transcript)], projects=[str(self.project)],
                     started_at=0, observed_through=end['terminal_at'])
        coverage = evidence.intake_coverage(scope, {'one': self.admission}, native)
        self.assertTrue(coverage['complete'])
        window = dict(release_window=dict(admissions=[], build_sha256=self.admission['build_sha256'], native_scope=scope))
        captured = evaluation.release_intake(window, self.intake)
        self.assertEqual(captured['runs'][0]['artifact'], self.artifact)
        self.assertNotIn('accepted', captured['runs'][0])
        self.rollout(echoed=0)
        self.assertEqual(evidence.codex_terminal(self.admission, native, self.names)['artifact'], self.artifact)
        self.assertEqual(evaluation.loop_history([], [self.intake])['groups'][0]['gate_verified'], 1)
        for changes in [dict(wrong_call=True), dict(result_code=1), dict(child=True), dict(final=False), dict(echoed=2)]:
            self.rollout(**changes)
            self.assertIsNone(evidence.codex_terminal(self.admission, native, self.names))
        self.rollout()
        for key, value in [('native_event', dict(turn_id='wrong')), ('request_sha256', '0'*64), ('build_sha256', '0'*64)]:
            self.assertIsNone(evidence.codex_terminal(dict(self.admission, **{key: value}), native, self.names))

    def test_native_receipt_can_finish_a_close_with_its_own_bound_result(self):
        self.rollout(standalone='receipt')
        self.assertEqual(evidence.codex_terminal(self.admission, native, self.names)['artifact'], self.artifact)
        for changes in (dict(standalone='end'), dict(standalone='receipt', wrong_call=True),
                        dict(standalone='receipt', result_code=2), dict(standalone='receipt', final=False)):
            self.rollout(**changes)
            self.assertIsNone(evidence.codex_terminal(self.admission, native, self.names))

    def test_group_by_host_and_build_keep_archived_and_unbound_without_credit(self):
        run = self.admission['control_run']
        project = self.project
        state = project/'.goal'
        accepted = state/'evidence/host'/('accepted-'+run+'.json')
        host.save(accepted, dict(version=1, backend='codex', run=run, at=1, artifact=self.artifact,
                                 build_sha256=self.admission['build_sha256']))
        archive = project/'previous'
        state.rename(archive)
        (state/'history').mkdir(parents=True)
        archive.rename(state/'history/old')
        for backend, build in [('claude', self.admission['build_sha256']), ('codex', '9'*64)]:
            origin = host.capture(backend, backend+'-missing', 'prompt')
            installer = host.module('goal_install')
            with patch.object(installer, 'fingerprint', return_value=dict(sha256=build)), patch.object(
                    host, 'module', return_value=installer):
                host.record_release_submission(self.intake, project, self.transcript, origin, self.prompt, 'other')
        report = evaluation.loop_history([project, project], [self.intake, self.intake])
        self.assertEqual(report['unreadable'], [])
        self.assertEqual(len(report['groups']), 3)
        self.assertEqual(len(report['runs']), 3)
        self.assertEqual(sum(row['gate_verified'] for row in report['groups']), 1)
        self.assertIsNone(report['independent_pass'])
        self.assertIsNone(report['extra_interventions'])
        (state/'history/old'/accepted.relative_to(state)).write_text('corrupt')
        bad = evaluation.loop_history([], [self.intake])
        self.assertEqual(sum(row['gate_verified'] for row in bad['groups']), 0)
        self.assertTrue(bad['unreadable'])


if __name__ == '__main__':
    unittest.main()
