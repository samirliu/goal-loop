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

    def test_claude_receipt_requires_its_own_original_call_and_accepted_version(self):
        import hashlib
        self.rollout(standalone='receipt')
        events = list(map(json.loads,self.transcript.read_text().splitlines()))
        cmd = json.loads(events[4]['payload']['arguments'])['cmd']
        content = events[5]['payload']['output'].split('Output:\n',1)[1]
        session = '720a0a24-1fe7-45be-9833-c449267e7ee5'
        path = self.profile/'projects'/'project'/(session+'.jsonl')
        path.parent.mkdir(parents=True)
        at = self.admission['origin']['epoch']
        admission = dict(self.admission, native_transcript=str(path),
                         origin=dict(backend='claude', session=session, epoch=at))
        run = admission['control_run']
        folder = self.project/'.goal/evidence/host'
        host.save(host.session_path(folder,'claude',session,'prompt'), dict(
            version=1, native_transcript=str(path), release_submission=admission['submission'],request=self.prompt))
        host.save(host.session_path(folder,'claude',session), dict(
            version=1,session=session,project=str(self.project),run=run))
        def row(n,kind,blocks,**kw):
            return dict(uuid=str(n),parentUuid=str(n-1),sessionId=session,type=kind,cwd=str(self.project),
                        isSidechain=False,timestamp=datetime.fromtimestamp(at+n,timezone.utc).isoformat(),
                        message=dict(content=blocks,stop_reason='end_turn'),**kw)
        rows = [row(0,'user',self.prompt), row(1,'assistant',[dict(
            type='tool_use', name='Bash', id='gate', input=dict(command=cmd))]),
            row(2,'user',[dict(type='tool_result',tool_use_id='gate',content=content)],sourceToolAssistantUUID='1'),
            row(3,'assistant','Delivered')]
        path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        accepted = dict(version=1,run=run,session=session,backend='claude',artifact=self.artifact,
                        head='f'*64, call='gate', at=at+1.9, build_sha256=admission['build_sha256'],
                        command=hashlib.sha256(cmd.encode()).hexdigest())
        marker = folder/('accepted-'+run+'.json')
        for wrong in (dict(call='different'),dict(session='another'),dict(head='c'*64),
                      dict(artifact='another'),dict(build_sha256='wrong'),dict(command='different'),
                      dict(run='other'),dict(at=at-1)):
            host.save(marker,accepted | wrong)
            self.assertIsNone(evidence.ordinary_terminal(admission,native,self.names))
        host.save(marker,accepted)
        terminal = evidence.ordinary_terminal(admission,native,self.names)
        self.assertIsNotNone(terminal)
        self.assertEqual((terminal['artifact'],terminal['gate_result']),(self.artifact,'2'))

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

    def wrapped(self, *, standalone=None):
        """A Codex exec script and its nested native command have distinct IDs."""
        self.rollout(standalone=standalone)
        rows = list(map(json.loads, self.transcript.read_text().splitlines()))
        call, reply = rows[4:6]
        command = json.loads(call['payload']['arguments'])['cmd']
        output = reply['payload']['output'].split('Output:\n', 1)[1]
        finished = datetime.fromisoformat(reply['timestamp']).timestamp()
        item = dict(type='CommandExecution', id='exec-1', source='unified_exec_startup',
                    command=['/bin/zsh', '-lc', command], cwd=self.project.as_uri(),
                    status='completed', exit_code=0, aggregated_output=output)
        call['payload'] = dict(type='custom_tool_call', name='exec', call_id='outer', status='completed',
                               input='text(await tools.exec_command({cmd:load("delivery")}))')
        reply['payload'] = dict(type='item_completed', thread_id=self.session, turn_id=self.turn, item=item,
                                started_at_ms=int((finished-.8)*1000), completed_at_ms=int(finished*1000))
        rows[5:6] = [dict(reply, type='event_msg'), dict(rows[-1], type='response_item', payload=dict(
            type='custom_tool_call_output', call_id='outer', output=[dict(type='input_text', text=output)]))]
        run = self.admission['control_run']
        self.accepted = self.project/'.goal/evidence/host'/('accepted-'+run+'.json')
        host.save(self.accepted, dict(version=1, run=run, backend='codex', session=self.session, call='exec-1',
                                     artifact=self.artifact, head='f'*64, at=finished+.1,
                                     build_sha256=self.admission['build_sha256']))
        return rows

    def score(self, rows):
        self.transcript.write_text(''.join(json.dumps(row)+'\n' for row in rows))
        return evidence.codex_terminal(self.admission, native, self.names)

    def test_wrapped_exec_uses_the_host_command_and_verified_plugin_receipt(self):
        for standalone in (None, 'receipt'):
            rows = self.wrapped(standalone=standalone)
            rows[6]['payload']['output'] = []  # Display may be truncated or omitted.
            result = self.score(rows)
            self.assertIsNotNone(result)
            self.assertEqual((result['artifact'], result['gate_result']), (self.artifact, 'exec-1'))
            self.assertAlmostEqual(result['settlement_seconds'], .8, places=2)
            self.assertEqual(result['terminal_binding'], 'direct')

    def test_wrapped_exec_rejects_printed_results_and_foreign_or_failed_commands(self):
        rows = self.wrapped()
        # The script may print a valid-looking receipt or even a serialized event.
        self.assertIsNone(self.score(rows[:5]+rows[6:]))
        self.assertIsNone(self.score(rows[:5]+[dict(rows[5], type='response_item')]+rows[6:]))
        self.assertIsNone(self.score(rows[:4]+rows[5:]))
        self.assertIsNone(self.score(rows[:6]+rows[7:]))
        self.assertIsNone(self.score(rows[:-1]))
        self.assertIsNone(self.score(rows[:-1]+[dict(rows[-1], type='response_item')]))
        self.assertIsNone(self.score(rows[:6]+[rows[5]]+rows[6:]))
        for index, delta in [(4, dict(name='other')), (5, dict(thread_id='child')), (5, dict(turn_id='other')),
                             (5, dict(started_at_ms=0)), (6, dict(call_id='different'))]:
            changed = self.wrapped()
            changed[index]['payload'].update(delta)
            self.assertIsNone(self.score(changed), delta)
        command = rows[5]['payload']['item']['command']
        for delta in (dict(cwd='file:///elsewhere'), dict(id='other'), dict(source='user_shell'),
                      dict(exit_code=1), dict(exit_code=False),
                      dict(status='failed'), dict(aggregated_output=''), dict(command=['/bin/echo', *command[1:]]),
                      dict(command=[*command[:2], command[2]+' | cat']), dict(command=[*command[:2], 'echo ok'])):
            changed = self.wrapped()
            changed[5]['payload']['item'].update(delta)
            self.assertIsNone(self.score(changed), delta)

    def test_wrapped_exec_requires_the_same_accepted_run_build_and_revision(self):
        rows = self.wrapped()
        saved = host.load(self.accepted)
        for field in ('session', 'backend', 'run', 'call', 'head', 'artifact', 'build_sha256', 'at'):
            host.save(self.accepted, dict(saved, **{field: 0 if field == 'at' else 'wrong'}))
            self.assertIsNone(self.score(rows), field)
        self.accepted.write_text(json.dumps(dict(payload=saved, sha256='0'*64)))
        self.assertIsNone(self.score(rows))
        self.accepted.unlink()
        self.assertIsNone(self.score(rows))

    def test_later_native_edit_in_the_same_exec_requires_a_current_delivery(self):
        rows = self.wrapped()
        later = dict(rows[5], payload=dict(rows[5]['payload'], item=dict(type='FileChange', id='edit')))
        rows.insert(6, later)
        with patch.object(evidence, 'unchanged_since_gate', return_value=False) as verify:
            self.assertIsNone(self.score(rows))
            verify.assert_called_once()
            verify.return_value = True
            self.assertEqual(self.score(rows)['terminal_binding'], 'unchanged-since-gate')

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
