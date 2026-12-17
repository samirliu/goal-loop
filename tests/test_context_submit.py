"""Submit real judgments against one observed version, without a refresh hop."""
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/'scripts/goal_context.py'
spec = importlib.util.spec_from_file_location('submit_context_fixture', ROOT/'tests/test_context_actions.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class ContextSubmit(unittest.TestCase):
    def test_stamped_status_reads_both_gate_facts_under_one_supervisor_without_running_the_checker(self):
        from scripts import goal_context as ctx
        project = self.f.project.resolve()
        frozen = (self.f.state/'check_freeze').read_bytes()
        def read():
            with patch.object(ctx,'protected',wraps=ctx.protected) as supervise:
                shown = ctx.show(project)
            self.assertEqual(supervise.call_count,1)
            self.assertEqual(shown['binding']['artifact'],subprocess.check_output(
                ['bash',ROOT/'scripts/goal_gate.sh','--digest','--project',project],text=True).strip())
            self.assertEqual((self.f.state/'check_freeze').read_bytes(),frozen)
            return shown
        baseline = read()
        self.assertEqual(baseline['instruments']['changed'],[])
        (project/'check.py').write_text('open("unexpected","w").write("ran")\n')
        changed = read()
        self.assertEqual(changed['instruments']['changed'],['check.py'])
        self.assertEqual(changed['execution_route']['action'],'wait')
        self.assertNotEqual(changed['revision'],baseline['revision'])
        self.assertFalse((project/'unexpected').exists())

    def setUp(self):
        self.f = fixtures.ContextActions()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.initialize()
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')

    def judgment(self):
        return dict(progress='yes', exit_signal='yes', adversarial='clear',
                    adversarial_note='Actual second pass: answer bytes are correct and check.py independently compares them.')

    def submit(self, view, request=None, env=None):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), 'submit', str(self.f.project),
                               view['revision'], 'close', '--auto', '--input', '-'],
                              input=json.dumps(self.judgment() if request is None else request),
                              capture_output=True, text=True, timeout=30, env=env)

    def receipt(self, result):
        values=[]
        for line in result.stdout.splitlines():
            try: value=json.loads(line)
            except ValueError: continue
            if isinstance(value, dict) and 'completion_verified' in value: values.append(value)
        self.assertEqual(len(values), 1, result.stdout+result.stderr)
        return values[0]

    def test_one_observed_version_accepts_judgments_and_runs_fresh_original_gate(self):
        view=self.f.view()
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
        result=self.submit(view)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(self.receipt(result)['completion_verified'])
        self.assertEqual(self.receipt(result)['next'], 'report-verified-delivery')
        log=(self.f.state/'loop-log.md').read_text()
        self.assertIn('checks_pass=1\n', log)
        self.assertEqual(log.count('## iteration'), 1)
        request=json.loads((self.f.state/'proposals/close-iteration.json').read_text())
        self.assertEqual(request['operation_id'], view['close_input']['template']['operation_id'])
        self.assertEqual(request['checks_source'], 'verify')
        self.assertNotIn('checks_pass', request)

    def test_emitted_submission_requires_only_actual_judgments(self):
        view=self.f.view(); entry=view['submissions']['close']
        self.assertIn(' submit ', entry['command'])
        self.assertIn('stdin', entry['source'])
        self.assertEqual(set(entry['template']), set(self.judgment()))
        self.assertTrue(all(value is None for value in entry['template'].values()))

    def test_close_hint_never_redirects_a_different_operation_or_input_file(self):
        args = [sys.executable, '-I', str(SCRIPT), 'submit', str(self.f.project), self.f.view()['revision']]
        for op in ('stamp', 'deliver'):
            for body in ('', '   \n', '{"private note":'):
                result = subprocess.run([*args, op, '--input', '-'], input=body,
                                        text=True, capture_output=True, timeout=25)
                self.assertEqual(result.returncode, 4)
                self.assertNotIn('submissions.close', result.stderr)
                self.assertNotIn('private note', result.stderr)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'invalid.json'
            path.write_text('{"private note":')
            result = subprocess.run([*args, 'close', '--input', str(path)],
                                    text=True, capture_output=True, timeout=25)
            self.assertEqual(result.returncode, 4)
            self.assertNotIn('stdin', result.stderr)
            self.assertNotIn('private note', result.stderr)

    def test_close_explains_missing_stdin_without_consuming_the_observed_revision(self):
        view = self.f.view()
        entry = view['submissions']['close']
        args = shlex.split(entry['command'])
        self.assertEqual(args[-2:], ['--input', '-'])
        before = (self.f.state/'loop-log.md').read_bytes()
        for body in ('', '   \n', '{"private note":'):
            refused = subprocess.run(args, input=body, text=True, capture_output=True, timeout=25)
            self.assertEqual(refused.returncode, 4)
            self.assertIn('stdin', refused.stderr.lower(), 'close rejection omitted stdin recovery')
            self.assertIn('submissions.close.template', refused.stderr)
            self.assertIn('JSON', refused.stderr)
            self.assertRegex(refused.stderr.lower(), r'\b(review|evidence|map)\b')
            self.assertNotIn('private note', refused.stderr)
            self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
            self.assertEqual((self.f.state/'loop-log.md').read_bytes(), before)
        self.assertEqual(self.f.view()['revision'], view['revision'])
        accepted = subprocess.run(args, input=json.dumps(self.judgment()), text=True, capture_output=True, timeout=25)
        self.assertEqual(accepted.returncode, 0, accepted.stdout+accepted.stderr)
        self.assertTrue(self.receipt(accepted)['completion_verified'])

    def test_passing_check_hands_current_submit_command_to_the_controller(self):
        output = self.f.execute(self.f.view(), 'verify').stdout
        offer = json.loads(output.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual(offer['next'], 'review-and-submit-close')
        self.assertEqual((offer['action'], offer['execution_route']['action']), ('submit', 'submit'))
        saved = json.loads((self.f.state/'evidence/verification-feedback.json').read_bytes())['observations'][-1]
        self.assertEqual(saved['execution_route'], offer['execution_route'])
        self.assertEqual(saved['execution_route'], self.f.view()['execution_route'])
        self.assertEqual(saved['origin']['step']['kind'],'verify')
        self.assertIn(saved['origin']['step'],saved['origin']['execution_route']['steps'])
        self.assertNotIn('review', offer['submit'])
        self.assertNotIn('method_id', offer['execution_route'])
        self.assertEqual(self.f.view()['next'], offer['next'])
        self.assertEqual(offer['other_checks'], [])
        self.assertEqual(set(offer['submit']['fields']), set(self.judgment()))
        result = subprocess.run(shlex.split(offer['submit']['command']), input=json.dumps(self.judgment()),
                                text=True, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(self.receipt(result)['completion_verified'])

    def test_automatic_exit_rechecks_the_plan_even_with_a_current_legacy_command(self):
        from scripts import goal_context as ctx, goal_host as host
        view = self.f.view()
        self.f.execute(view, 'verify')
        observed = ctx.show(self.f.project, auto=True)
        self.assertIn('deliver', observed['submissions'])
        scope = dict(artifact=observed['binding']['artifact'], auto=True)
        plan = observed['execution_route']
        old = ctx.feedback._seal(dict(plan, scope_revision='old'))
        waiting = ctx.feedback._seal(dict(plan, action='wait', reason_code='pending'))
        for replacement in (None, old, waiting, dict(plan, steps=[])):
            with self.subTest(plan=replacement):
                broken = dict(observed)
                if replacement is None:
                    broken.pop('execution_route')
                else:
                    broken['execution_route'] = replacement
                with patch.object(ctx, 'compile_view', return_value=(broken, {})):
                    summary = dict(action='submit', submit=observed['submissions']['close'], next_command='stale')
                    ctx.verification_handoff(self.f.project, self.f.state, None, summary, True)
                    self.assertFalse({'deliver','submit','next_command'} & summary.keys())
                    handoff = host.review_handoff(self.f.project, scope, 'review', ctx)
                    self.assertFalse({'deliver','submit','next_command'} & handoff.keys())
                    with self.assertRaisesRegex(ValueError, 'unavailable'):
                        ctx.submit(self.f.project, observed['revision'], 'deliver', {}, True,
                                   review_note='Verified the answer against the original request.')
                    with patch.object(ctx.os, 'execvpe', side_effect=AssertionError('unexpected close')):
                        with self.assertRaisesRegex(ValueError, 'unavailable'):
                            ctx.submit(self.f.project, observed['revision'], 'close', self.judgment(), True)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())

    def test_saved_file_claim_cannot_bypass_a_missing_stale_or_waiting_decision(self):
        from scripts import goal_context as ctx
        saved,_ = self.f.request()
        with ctx.access(self.f.project,verify=False) as (root,state,fd):
            observed, commands = ctx.compile_view(root,state,fd,True)
        self.assertTrue(commands['close'])
        self.assertEqual(saved['revision'],observed['revision'])
        plan = observed['execution_route']
        for broken in (None, ctx.feedback._seal(dict(plan,scope_revision='old')),
                       ctx.feedback._seal(dict(plan,action='wait',reason_code='pending')), dict(plan,steps=[])):
            with self.subTest(reason=(broken or {}).get('reason_code')), \
                    patch.object(ctx,'compile_view',return_value=(dict(observed,execution_route=broken),commands)), \
                    patch.object(ctx.os,'execvpe',side_effect=AssertionError('unexpected close')) as ran:
                with self.assertRaisesRegex(ValueError,'unavailable'):
                    ctx.run(self.f.project, observed['revision'], 'close', True)
                ran.assert_not_called()
        self.assertIn('iteration=0\n',(self.f.state/'state.rec').read_text())

    def test_delivery_accepts_one_explicit_review_and_books_once(self):
        view = self.f.view()
        self.assertNotIn('deliver', view['submissions'])
        (self.f.project/'notes').write_text('Verified answer')
        (self.f.state/'work-plan.md').write_text(
            '- [x] T1 record the answer | files=answer\n- [x] T2 record supporting notes | files=notes\n')
        verified = subprocess.run(shlex.split(view['verify_current']), capture_output=True, text=True, timeout=25)
        self.assertEqual(verified.returncode, 0, verified.stdout+verified.stderr)
        output = verified.stdout
        ready = json.loads(output.split('CONTEXT: FEEDBACK ')[1])['deliver']
        command = shlex.split(ready['command'])
        note = 'Compared the saved answer byte for byte with the expected result.'
        incomplete = subprocess.run(command, capture_output=True, text=True, timeout=25)
        self.assertEqual(incomplete.returncode, 4, incomplete.stdout+incomplete.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
        command += ['--review-note', note]
        result = subprocess.run(command, capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(self.receipt(result)['completion_verified'])
        self.assertIn(note, (self.f.state/'evidence/adversarial.rec').read_text())
        self.assertIn('files_modified=answer,notes\n', (self.f.state/'loop-log.md').read_text())
        duplicate = subprocess.run(command, capture_output=True, text=True, timeout=25)
        self.assertEqual(duplicate.returncode, 4, duplicate.stdout+duplicate.stderr)
        self.assertEqual((self.f.state/'loop-log.md').read_text().count('## iteration'), 1)
        self.check_native_delivery_evidence(command, result.stdout)

    def check_native_delivery_evidence(self, command, stdout):
        spec = importlib.util.spec_from_file_location('release_evidence_fixture', ROOT/'devtools/evaluate_delivery.py')
        evaluation = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluation)
        host = evaluation.load(ROOT/'scripts/goal_host.py')
        metrics = evaluation.load(ROOT/'devtools/delivery_metrics.py')
        with tempfile.TemporaryDirectory(prefix='goal-release-evidence-') as folder:
            root = Path(folder).resolve()
            project = self.f.project.resolve()
            intake = root/'intake'
            intake.mkdir()
            session = str(uuid.uuid4())
            transcript = root/'projects/fixture'/(session+'.jsonl')
            transcript.parent.mkdir(parents=True)
            origin = host.capture('claude', session, 'prompt')
            prompt = '/goal-loop-host:goal-loop Report the verified answer.'
            run = host.record_release_submission(intake, project, transcript, origin, prompt, 'fixture-turn')
            receipt = host.load(intake/('submission-'+run+'.json'))
            identity = {key: receipt[key] for key in ('build_sha256', 'request_sha256')}
            window = dict(release_window=dict(build_sha256=identity['build_sha256'], admissions=[
                dict(run=run, task_family='code', deadline_mode='unlimited')]), runs=[])

            def row(kind, offset, content, parent=None, **extra):
                timestamp = datetime.fromtimestamp(origin['epoch']+offset, timezone.utc).isoformat()
                return dict(type=kind, sessionId=session, cwd=str(project), isSidechain=False, uuid=str(uuid.uuid4()),
                            timestamp=timestamp, parentUuid=parent['uuid'] if parent else None,
                            message=dict(content=content), **extra)

            user = row('user', .01, '<command-message>goal-loop-host:goal-loop</command-message>\n'
                       '<command-name>/goal-loop-host:goal-loop</command-name>\n'
                       '<command-args>Report the verified answer.</command-args>')
            call = row('assistant', 10, [dict(type='tool_use', id='call_fixture', name='Bash',
                       input=dict(command=shlex.join(command)))], user)
            returned = row('user', 11, [dict(type='tool_result', tool_use_id='call_fixture', content=stdout)],
                           call, sourceToolAssistantUUID=call['uuid'])
            reply = row('assistant', 12, [dict(type='text', text='The answer is ready.')], returned)
            reply['message']['stop_reason'] = 'end_turn'

            def record(*rows):
                transcript.write_text(''.join(json.dumps(item)+'\n' for item in rows))

            record(user, call, returned)
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [])
            record(user, call, returned, reply)
            joined = evaluation.release_intake(window, intake)
            proof, = joined['observed_native_terminals']
            self.assertIn('GATE: GO digest='+proof['artifact'], stdout)
            self.assertTrue(proof['native_receipt'].endswith('#'+reply['uuid']))
            self.assertAlmostEqual(proof['settlement_seconds'], 1)
            self.assertEqual(metrics.release_score(joined)['qualified'], 0)

            # A project-local shell cd can appear on intermediate native rows.
            # Keep the exact original request, final answer, actual Gate result and ancestry.
            record(user, dict(call, cwd=str(project/'.goal/evidence')), dict(returned, cwd=str(project/'.goal/evidence')), reply)
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [proof])
            record(user, dict(call, cwd=str(root)), dict(returned, cwd=str(root)), reply)
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [])
            record(user, call, returned, reply)

            outcome = dict(run=run, **identity, delivered=True, completion_claimed=True, interventions=0,
                           accepted=True, acceptance_receipt='#independent-check', accepted_artifact=proof['artifact'])
            review = dict(run=run, **identity, artifact=proof['artifact'], passed=True)
            score = metrics.release_score(evaluation.release_intake(dict(window, runs=[outcome], **{'independent-check':review}), intake))
            self.assertEqual((score['qualified'], score['zero_touch_qualified']), (1, 1))
            self.assertAlmostEqual(score['costs']['wall_seconds']['known_sum'], 12, delta=1e-6)

            other = row('user', 11.5, 'A different request.', returned)
            record(user, call, returned, other, dict(reply, parentUuid=other['uuid']))
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [])

            later = row('assistant', 11.5, [dict(type='tool_use', id='later_edit', name='Edit')], returned)
            record(user, call, returned, later, dict(reply, parentUuid=later['uuid']))
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [])

            read = row('assistant', 11.5, [dict(type='tool_use', id='read_final', name='Read',
                       input=dict(file_path=str(project/'answer')))], returned)
            read_result = row('user', 11.6, [dict(type='tool_result', tool_use_id='read_final', content='verified')],
                              read, sourceToolAssistantUUID=read['uuid'])
            record(user, call, returned, read, read_result, dict(reply, parentUuid=read_result['uuid']))
            trailing, = evaluation.release_intake(window, intake)['observed_native_terminals']
            self.assertEqual((trailing['artifact'], trailing['terminal_binding']), (proof['artifact'], 'unchanged-since-gate'))
            # cc-haha splits a parallel message into assistant blocks, each with its own child reply.
            read['message']['id'] = 'parallel-message'
            sibling = row('assistant', 11.55, [dict(type='tool_use', id='other_read', name='Read')], read)
            sibling['message']['id'] = 'parallel-message'
            sibling_reply = row('user', 11.7, [dict(type='tool_result', tool_use_id='other_read', content='ok')],
                                sibling, sourceToolAssistantUUID=sibling['uuid'])
            end = dict(reply, parentUuid=sibling_reply['uuid'])
            def parallel(*first_results):
                record(user, call, returned, read, sibling, *first_results, sibling_reply, end)
                return evaluation.release_intake(window, intake)['observed_native_terminals']

            self.assertEqual(parallel(read_result)[0]['gate_result'], trailing['gate_result'])
            self.assertEqual(parallel(), [])
            self.assertEqual(parallel(dict(read_result, parentUuid=sibling['uuid'])), [])
            self.assertEqual(parallel(read_result, dict(read_result, uuid=str(uuid.uuid4()))), [])
            self.assertEqual(parallel(dict(read_result, timestamp=row('user', 14, '')['timestamp'])), [])
            read['message']['id'] = 'another-message'
            self.assertEqual(parallel(read_result), [])
            read['message']['id'] = 'parallel-message'
            self.assertTrue(parallel(read_result))
            evidence = evaluation.load(ROOT/'devtools/release_evidence.py')
            native = evaluation.load(ROOT/'scripts/goal_delivery.py')
            settled = time.time()
            self.assertTrue(evidence.unchanged_since_gate(native, project, proof['artifact'], proof['head'], settled))
            (project/'answer').write_bytes((project/'answer').read_bytes())
            self.assertFalse(evidence.unchanged_since_gate(native, project, proof['artifact'], proof['head'], settled))
            (project/'answer').write_text('different after the Gate')
            self.assertEqual(evaluation.release_intake(window, intake)['observed_native_terminals'], [])

    def test_artifact_change_rejects_before_writing_request_or_booking(self):
        view=self.f.view(); before=(self.f.state/'state.rec').read_bytes()
        (self.f.project/'answer').write_bytes(b'changed')
        result=self.submit(view)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertIn('stale-context', result.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
        self.assertEqual(before, (self.f.state/'state.rec').read_bytes())

    def test_replaced_proposal_invalidates_observed_version(self):
        view=self.f.view(); path=self.f.state/'proposals/close-iteration.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(view['close_input']['measured_template']))
        before=path.read_bytes(); result=self.submit(view)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertIn('stale-context', result.stderr)
        self.assertEqual(path.read_bytes(), before)

    def test_contract_and_plan_changes_reject_old_judgments(self):
        view=self.f.view()
        for path in [self.f.state/'goal.md', self.f.state/'work-plan.md']:
            before=path.read_bytes(); path.write_bytes(before+b'\nchanged after review\n')
            result=self.submit(view)
            self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
            self.assertIn('stale-context', result.stderr)
            self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
            path.write_bytes(before)

    def test_missing_review_is_not_inferred_from_passing_checks(self):
        request=self.judgment(); del request['adversarial']
        result=self.submit(self.f.view(), request)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertIn('adversarial', result.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
        self.assertFalse((self.f.state/'evidence/adversarial.rec').exists())

    def test_manual_counts_cannot_override_automatic_evidence(self):
        result=self.submit(self.f.view(), dict(self.judgment(), checks_pass=999))
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())

    def test_derived_protocol_controls_cannot_be_overridden(self):
        view=self.f.view()
        for key, value in [('receipt', 'no'), ('operation_id', 'another-id'), ('checks_source', None),
                           ('expect_artifact', None)]:
            result=self.submit(view, dict(self.judgment(), **{key:value}))
            self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
            self.assertIn('are derived', result.stderr)
            self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())

    def test_actual_business_failure_stays_failed_and_charges_false_claim(self):
        (self.f.project/'answer').write_bytes(b'wrong')
        result=self.submit(self.f.view())
        self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
        self.assertFalse(self.receipt(result)['completion_verified'])
        self.assertIn('checks_fail=1\n', (self.f.state/'loop-log.md').read_text())
        self.assertIn('false_completes=1\n', (self.f.state/'state.rec').read_text())

    def test_expired_inherited_budget_is_not_renewed(self):
        view=self.f.view(); result=self.submit(view, env=dict(os.environ, GOAL_RUNNER_MONOTONIC_END='1'))
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())

    def test_committed_checks_change_the_next_action_even_if_controller_claims_progress(self):
        for index, next_step in enumerate(('repair-open-check', 'change-approach-on-open-check')):
            (self.f.project/'answer').write_text(f'wrong version {index}')
            if index == 0:
                result = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'close-iteration',
                                         '--project', str(self.f.project), '--task', 'T1', '--files', 'answer',
                                         '--checks-pass', '1', '--checks-fail', '0', '--checks-unverifiable', '0',
                                         '--progress', 'yes', '--exit-signal', 'no'],
                                        capture_output=True, text=True, timeout=30)
            else:
                result = self.submit(self.f.view(), dict(progress='yes', exit_signal='no'))
            self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
            self.assertIn('CONTEXT: FEEDBACK ', result.stdout)
            summary = next(json.loads(line.removeprefix('CONTEXT: FEEDBACK ')) for line in result.stdout.splitlines()
                           if line.startswith('CONTEXT: FEEDBACK '))
            self.assertEqual(summary['next'], next_step)
            self.assertEqual(summary['execution_route']['target'],'AC-1')
            self.assertEqual(summary['execution_route']['action'],summary['action'])
            self.assertEqual(summary['execution_route']['basis_refs'][0], 'close:'+str(index+1))
            if index == 0:
                self.assertEqual(summary['reported_failures'], 0)
                self.assertEqual(summary['open_checks'], ['AC-1'])
            view = self.f.view()
            self.assertEqual(view['next'], next_step)
            self.assertEqual(view['loop_feedback']['open_checks'], ['AC-1'])
            self.assertEqual(view['loop_feedback']['no_gain_streak'], index)
        (self.f.project/'answer').write_text('correct')
        changed = self.f.view()
        self.assertFalse(changed['loop_feedback']['artifact_current'])
        self.assertEqual(changed['loop_feedback']['action'], changed['execution_route']['action'])
        self.assertNotIn('instruction', changed['loop_feedback'])
        self.assertNotEqual(changed['next'], 'change-approach-on-open-check')
        result = self.submit(changed)
        self.assertTrue(self.receipt(result)['completion_verified'])
        self.assertEqual(self.f.view()['loop_feedback']['advances'], 1)

    def test_closing_a_verified_failure_does_not_count_the_same_result_twice(self):
        (self.f.project/'answer').write_bytes(b'wrong')
        self.f.execute(self.f.view(), 'verify', expected=2)
        closed = self.submit(self.f.view(), dict(progress='yes', exit_signal='no'))
        self.assertEqual(closed.returncode, 2, closed.stdout+closed.stderr)
        view = self.f.view()
        self.assertEqual((view['iteration'], view['loop_feedback']['observations']), ('1', 1))
        self.assertEqual(view['next'], 'repair-open-check')

    def test_precommit_crash_retains_exact_request_for_original_recovery(self):
        env=fixtures.faults.CloseCommit.fault_env(self.f, 'generation-published')
        view=self.f.view(); result=self.submit(view, env=env)
        self.assertNotEqual(result.returncode, 0)
        saved=(self.f.state/'proposals/close-iteration.json').read_bytes()
        recovery=self.f.view(); args=recovery['recovery']['original_arguments']
        self.assertIn('--checks-from-verify', args); self.assertIn('--receipt', args)
        self.f.execute(recovery, 'recover')
        restored=self.f.view()
        self.assertEqual((self.f.state/'proposals/close-iteration.json').read_bytes(), saved)
        self.assertEqual(restored['close_input']['values']['adversarial_note'], self.judgment()['adversarial_note'])
        result=self.f.execute(restored, 'close')
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(self.receipt(result)['completion_verified'])

    def test_committed_request_cannot_be_booked_again_with_old_revision(self):
        view=self.f.view(); first=self.submit(view)
        self.assertEqual(first.returncode, 0, first.stdout+first.stderr)
        stale=self.submit(view)
        self.assertEqual(stale.returncode, 4, stale.stdout+stale.stderr)
        current=self.f.view(); replay=self.f.execute(current, 'retry-close')
        self.assertIn('CTL: REPLAY', replay.stdout)
        self.assertTrue(self.receipt(replay)['completion_verified'])
        self.assertEqual((self.f.state/'loop-log.md').read_text().count('## iteration'), 1)

    def test_postcommit_crash_recovers_original_arguments_without_rebooking(self):
        env=fixtures.faults.CloseCommit.fault_env(self.f, 'pointer-published')
        result=self.submit(self.f.view(), env=env)
        self.assertNotEqual(result.returncode, 0)
        pending=self.f.view()
        self.assertIn('--receipt', pending['recovery']['original_arguments'])
        self.f.execute(pending, 'recover')
        replay=self.f.execute(self.f.view(), 'retry-close')
        self.assertIn('CTL: REPLAY', replay.stdout)
        self.assertTrue(self.receipt(replay)['completion_verified'])
        self.assertEqual((self.f.state/'loop-log.md').read_text().count('## iteration'), 1)


class ContextEntry(unittest.TestCase):
    review_session = '5e586f36-1831-43a3-b860-9b3a4071c27a'
    def setUp(self):
        self.f=fixtures.ContextActions(); self.f.setUp(); self.addCleanup(self.f.doCleanups)

    def test_first_ledger_probe_supplies_the_draft_from_the_original_prompt(self):
        root, state = self.f.project, self.f.state
        (root/'check.py').write_text('raise SystemExit(1)\n')
        self.native_hook('UserPromptSubmit', prompt='/goal-loop Write answer. Verify with python3 check.py.')
        host = state/'evidence/host'
        prompt = json.loads(next(host.glob('prompt-*.json')).read_bytes())['payload']
        command = ('ls -la '+str(state)+'; cat '+str(state/'goal.md')+
                   ' 2>/dev/null; echo "---WORKPLAN---"; cat '+str(state/'work-plan.md')+' 2>/dev/null')
        def probe(cmd):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input={'command':cmd},
                                    transcript_path=prompt['native_transcript'], tool_use_id=uuid.uuid4().hex)
        self.assertEqual(probe(command+'; touch unexpected'), {})
        self.assertFalse((state/'runner.json').exists())
        guidance = probe(command)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('approved: PENDING', guidance)
        self.assertIn('check: `python3 check.py`', guidance)
        self.assertTrue((state/'runner.json').exists())
        self.assertFalse((state/'goal.md').exists())

    def test_fresh_native_read_binds_original_goal_without_authorizing_tool(self):
        prompt = '/goal-loop Read the project answer and report its value.'
        entry = self.native_hook('UserPromptSubmit', prompt=prompt)
        self.assertIn('start with the first useful project read', entry['hookSpecificOutput']['additionalContext'].lower())
        runner = self.f.state/'runner.json'
        host = self.f.state/'evidence/host'
        [origin_file] = host.glob('prompt-*.json')
        captured = json.loads(origin_file.read_text())['payload']
        self.assertFalse(runner.exists())

        (self.f.project/'answer').write_text('correct\n')
        args = dict(tool_name='Read', tool_use_id='project-read', transcript_path=captured['native_transcript'])
        self.native_hook('PreToolUse', **args, tool_input={'file_path': str(ROOT/'README.md')})
        self.native_hook('PreToolUse', **args, tool_input={'file_path': 'answer'}, agent_id='worker')
        self.assertFalse(runner.exists())
        result = self.native_hook('PreToolUse', **args, tool_input={'file_path': 'answer'})
        self.assertEqual(result, {})
        established = json.loads(runner.read_text())
        self.assertEqual(established['origin'], captured['origin'])
        self.assertIsNone(established['deadline'])
        [session_file] = host.glob('session-*.json')
        bound = json.loads(session_file.read_text())['payload']
        self.assertEqual(bound['request'], prompt)
        self.assertNotIn('policy_tool', bound)
        self.assertEqual(self.native_hook('PostToolUse', **args, tool_input={'file_path': 'answer'},
                                         tool_response='correct'), {})
        self.assertEqual(self.native_hook('PreToolUse', **args, tool_input={'file_path': 'answer'}), {})
        self.assertEqual(json.loads(runner.read_text()), established)

    def test_brief_native_entry_supplies_both_templates_and_preserves_the_full_map(self):
        prompt = '/goal-loop Deliver answer with the specified wording.'
        notice = self.native_hook('UserPromptSubmit', prompt=prompt)['hookSpecificOutput']['additionalContext']
        cmd = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter', str(self.f.project), '--context']
        self.assertEqual(shlex.split(notice.splitlines()[-1]),
                         [*cmd[:4], str(self.f.project.resolve()), '--context', '--brief'])
        full = json.loads(subprocess.check_output(cmd))
        short = json.loads(subprocess.check_output([*cmd, '--brief']))
        self.assertEqual(short['host'], full['host'])
        author = short['context']['author_contract']
        self.assertEqual(author, full['context']['author_contract'])
        for key in ('template', 'task_line', 'path', 'work_plan'):
            self.assertIn(author[key], notice)
        self.assertIn(author['first_step'], notice)
        self.assertNotIn('binding', short['context'])
        self.assertIn('binding', full['context'])
        self.author(full)
        current = json.loads(subprocess.check_output([*cmd, '--brief']))['context']
        self.assertIn('stamp', current['submissions'])
        self.assertIn('pending', current)

    def test_native_goal_with_deadline_can_bind_it_before_project_tools(self):
        entry = self.native_hook('UserPromptSubmit', prompt='/goal-loop Report the answer within 120 seconds.')
        self.assertIn('duration in seconds immediately before --context', entry['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('TOTAL_SECONDS', entry['hookSpecificOutput']['additionalContext'])
        runner = self.f.state/'runner.json'
        self.assertFalse(runner.exists())
        command = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter',
                   str(self.f.project), '120', '--context']
        result = json.loads(subprocess.check_output(command, timeout=15))
        established = json.loads(runner.read_text())
        self.assertEqual(result['host']['deadline_epoch'], int(established['origin']['epoch']+120))
        self.assertEqual(established['origin']['kind'], 'prompt')
        self.native_hook('PreToolUse', tool_name='Read', tool_input={'file_path': 'answer'})
        self.assertEqual(json.loads(runner.read_text()), established)

    def test_release_intake_counts_failed_entry_and_deduplicates_reentry(self):
        with tempfile.TemporaryDirectory() as directory:
            pilot = Path(directory).resolve()
            intake = pilot/'intake'
            intake.mkdir()
            host = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'hook', '--backend', 'claude']
            env = dict(os.environ, CLAUDE_CONFIG_DIR=str(pilot/'config'), GOAL_LOOP_RELEASE_INTAKE=str(intake))
            submitted = '/goal-loop Deliver an original answer'

            def prompt(project, session, turn, text):
                native = pilot/'config/projects/fixture'/(session+'.jsonl')
                payload = dict(hook_event_name='UserPromptSubmit', session_id=session, turn_id=turn,
                               cwd=str(project), prompt=text, transcript_path=str(native))
                return subprocess.run(host, env=env, input=json.dumps(payload), text=True, capture_output=True, timeout=15)

            first = prompt(self.f.project, self.review_session, 'first', submitted)
            self.assertEqual(first.returncode, 0, first.stderr)
            again = prompt(self.f.project, self.review_session, 'first', submitted)
            self.assertEqual(again.returncode, 0, again.stderr)
            status = prompt(self.f.project, self.review_session, 'status', '/goal-loop status')
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertEqual(len(list(intake.glob('submission-*.json'))), 1)
            reissued = prompt(self.f.project, self.review_session, 'new-native-turn', submitted)
            self.assertEqual(reissued.returncode, 0, reissued.stderr)
            self.assertEqual(len(list(intake.glob('submission-*.json'))), 2)

            blocked = pilot/'blocked'
            (blocked/'.goal').mkdir(parents=True)
            (blocked/'.goal/clear-pending.json').touch()
            error = prompt(blocked, '2b1ddc23-9f9e-414c-91ba-283c4f46ec90', 'blocked', submitted)
            self.assertNotEqual(error.returncode, 0)
            self.assertIn('clear-recovery-required', error.stderr)
            self.assertFalse((blocked/'.goal/runner.json').exists())
            receipts = list(intake.glob('submission-*.json'))
            self.assertEqual(len(receipts), 3)
            self.assertTrue(all(submitted not in path.read_text() for path in receipts))
            build = json.loads(receipts[0].read_bytes())['payload']['build_sha256']
            window = pilot/'release.json'
            window.write_text(json.dumps(dict(release_window=dict(build_sha256=build, admissions=[]), runs=[])))
            score = [sys.executable, '-B', str(ROOT/'devtools/evaluate_delivery.py'),
                     'loop-score', str(window), '--intake', str(intake)]
            result = json.loads(subprocess.check_output(score, text=True, timeout=15))
            self.assertEqual((result['submitted'], result['unknown'], result['unknown_deadline_submitted']), (3, 3, 3))
            self.assertFalse(result['release']['ready_for_nine'])
            self.assertEqual(json.loads(subprocess.check_output(score[:-2], env=env, text=True, timeout=15)), result)
            env.pop('GOAL_LOOP_RELEASE_INTAKE')
            profile = pilot/'config'
            profile.mkdir(exist_ok=True)
            (profile/'goal-loop-release-intake.json').write_text(json.dumps(dict(version=1, intake=str(intake))))
            new_submission = prompt(self.f.project, self.review_session, 'configured-intake', submitted)
            self.assertEqual(new_submission.returncode, 0, new_submission.stderr)
            self.assertEqual(len(list(intake.glob('submission-*.json'))), 4)
            by_profile = json.loads(subprocess.check_output([
                *score[:3], 'loop-score', '--plugin', str(ROOT)], env=env, text=True, timeout=15))
            self.assertEqual(by_profile['submitted'], 4)

    def release_task_example(self):
        guide = (ROOT/'devtools/README.md').read_text()
        heading = '### 自然提交的发布评分'
        self.assertIn(heading, guide)
        body = guide[guide.index(heading)+len(heading):]
        boundary = re.search(r'\n#{1,6} ', body)
        section = body[:boundary.start()] if boundary else body
        block = re.search(r'```json\n(.*?)\n```', section, re.S)
        self.assertIsNotNone(block, 'the release-scoring section must include a JSON task example')
        return json.loads(block[1])

    def test_release_registration_binds_a_real_work_item_to_the_native_prompt(self):
        example = self.release_task_example()
        with tempfile.TemporaryDirectory() as directory:
            pilot = Path(directory).resolve()
            intake = pilot/'intake'
            intake.mkdir()
            project = self.f.project.resolve()
            prompt = '/goal-loop Update the existing user-facing answer procedure.'
            (pilot/'prompt.txt').write_text(prompt+'\n')
            (pilot/'task.json').write_text(json.dumps(dict(example, project=str(project)), ensure_ascii=False))
            build = json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT/'scripts/goal_install.py'),
                                                      'fingerprint'], timeout=15))['sha256']
            records = pilot/'release.json'
            records.write_text(json.dumps(dict(release_window=dict(build_sha256=build, admissions=[]), runs=[])))
            scorer = [sys.executable, '-B', str(ROOT/'devtools/evaluate_delivery.py')]
            registration = [*scorer, 'loop-assign', str(records), str(pilot/'task.json'), str(pilot/'prompt.txt'),
                            '--intake', str(intake)]
            assigned = json.loads(subprocess.check_output(registration, timeout=15))
            self.assertEqual(assigned['id'], example['id'])
            command = [*scorer, 'loop-score', str(records), '--intake', str(intake)]
            pending = json.loads(subprocess.check_output(command, timeout=15))
            self.assertEqual((pending['submitted'], pending['next_review']['action']), (0, 'start-assigned-task'))
            self.assertEqual(pending['next_review']['task'], example['id'])

            cfg = pilot/'config'
            env = dict(os.environ, CLAUDE_CONFIG_DIR=str(cfg), GOAL_LOOP_RELEASE_INTAKE=str(intake))
            native = cfg/'projects/fixture'/(self.review_session+'.jsonl')
            payload = dict(hook_event_name='UserPromptSubmit', cwd=str(project), session_id=self.review_session,
                           transcript_path=str(native), prompt=prompt)
            subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'hook', '--backend', 'claude'],
                           env=env, input=json.dumps(payload), text=True, capture_output=True, check=True, timeout=15)
            registered = json.loads(subprocess.check_output(command, timeout=15))
            self.assertEqual((registered['submitted'], registered['unknown']), (1, 1))
            self.assertEqual(registered['release']['submissions_by_source'], dict(natural=0, assigned=1))
            self.assertEqual(registered['release']['pending_assigned_tasks'], [])

    def entry(self, auto=True, seconds=120):
        command=[sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'begin', str(self.f.project),
                 'codex', 'explicit-submit-test-fixture', *([] if seconds is None else [str(seconds)]), '--context']
        result=subprocess.run(command+(['--auto'] if auto else []), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return json.loads(result.stdout)

    def author(self, value, check='python3 check.py'):
        template=value['context']['author_contract']['template']
        template=template.replace('<outcome>', 'deliver answer').replace('<yes/no statement>', 'answer is correct').replace('<command>', check)
        (self.f.state/'goal.md').write_text(template)
        (self.f.project/'check.py').write_text('from pathlib import Path\nraise SystemExit(0 if Path("answer").read_bytes()==b"correct" else 1)\n')
        (self.f.project/'answer').write_bytes(b'correct')
        (self.f.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer\n')

    def stamp(self, view):
        import shlex
        return subprocess.run(shlex.split(view['submissions']['stamp']['command']),
                              input='', capture_output=True, text=True, timeout=20)

    def native_hook(self, event, **fields):
        host = ROOT/'scripts/goal_host.py'
        if event == 'UserPromptSubmit':
            config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude').resolve()
            fields['transcript_path'] = str(config/'projects'/'goal-loop-fixture'/(self.review_session+'.jsonl'))
        payload = dict(hook_event_name=event, session_id=self.review_session, cwd=fields.pop('cwd',str(self.f.project)), **fields)
        result = subprocess.run([sys.executable, '-I', str(host), 'hook', '--backend', 'claude'],
                                input=json.dumps(payload), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return json.loads(result.stdout)

    def begin_review_session(self, request):
        self.native_hook('UserPromptSubmit', prompt='/goal-loop '+request)
        subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter', str(self.f.project)],
                       capture_output=True, check=True, timeout=15)

    def native_review(self, review, report, call, before_return=None, *, interrupt_binding=False, inspect=None,
                      before_ready=None):
        ticket = json.loads(subprocess.check_output(shlex.split(review['prepare_command']), timeout=20))
        agent = dict(prompt=ticket['header'], subagent_type=ticket['role'])
        self.native_hook('PreToolUse', tool_name='Agent', tool_input=agent, tool_use_id=call)
        ready = dict(command=ticket['ready_command'])
        self.native_hook('PreToolUse', tool_name='Bash', tool_input=ready, tool_use_id=call+'-ready', agent_id=call+'-agent')
        if before_ready:
            before_ready(ticket)
        receipt = json.loads(subprocess.check_output(shlex.split(ticket['ready_command']), timeout=15))
        if inspect:
            inspect(ticket, receipt)
        if 'coverage' in review:
            self.assertIn('counterexample', receipt['coverage_row_fields'])
        if 'dispatch_evidence' in receipt:
            self.assertEqual('Include permission clauses in coverage' in receipt['instructions'],
                             'answers' not in report)
            if 'answers' not in report:
                self.assertIn('set artifact to one inspected project-relative file', receipt['instructions'])
        if before_return:
            before_return()
        content = [{'type':'text', 'text':json.dumps(report)},
                   {'type':'text', 'text':f'agentId: {call}-agent (native metadata)\n<usage>tokens: 10</usage>'}]
        event = dict(tool_name='Agent', tool_input=agent, tool_use_id=call,
                     tool_response=dict(agentId=call+'-agent', status='completed', content=content))
        if interrupt_binding:
            spec = importlib.util.spec_from_file_location('interrupted_review', ROOT/'scripts/goal_host.py')
            host = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(host)
            with patch.object(host, 'capture_review', side_effect=OSError('interrupted before binding')):
                host.hook(dict(event, hook_event_name='PostToolUse', session_id=self.review_session,
                               cwd=str(self.f.project)), 'claude')
            outstanding = self.f.view()['submissions']['close']['review']
            return json.loads(subprocess.check_output(shlex.split(outstanding['prepare_command']), timeout=20))
        return self.native_hook('PostToolUse', **event)

    def test_controller_edits_and_stamp_return_mapped_standalone_commands(self):
        self.begin_review_session('Deliver the exact word correct in answer.')
        self.author(dict(context=self.f.view()))

        def post(name, tool, **extra):
            return self.native_hook('PostToolUse', tool_name=name, tool_input=tool, **extra)

        plan = dict(file_path=str(self.f.state/'work-plan.md'))
        self.assertEqual(post('Edit', dict(file_path=str(self.f.project/'answer'))), {})
        self.assertEqual(post('Edit', plan, agent_id='worker'), {})
        output = post('Edit', plan)['hookSpecificOutput']
        stamp = output['additionalContext'].splitlines()[-1]
        self.assertNotIn('permissionDecision', output)
        def current_view():
            return json.loads(subprocess.check_output([sys.executable, '-I', str(SCRIPT), 'show', str(self.f.project)], timeout=15))

        current = current_view()
        self.assertEqual(stamp, current['submissions']['stamp']['command'])
        mapped_stamp = current['actions']['stamp']['command']
        self.assertEqual(post('Bash', dict(command=stamp)), {})
        plan_path = self.f.state/'work-plan.md'
        plan_before = plan_path.read_bytes()
        plan_path.write_bytes(plan_before+b'\n')
        stale = subprocess.run(shlex.split(mapped_stamp)+['--auto'], capture_output=True, text=True, timeout=20)
        self.assertEqual(stale.returncode, 4)
        self.assertIn('stale-context', stale.stderr)
        plan_path.write_bytes(plan_before)
        subprocess.run(shlex.split(mapped_stamp)+['--auto'], capture_output=True, check=True, timeout=20)
        self.assertEqual(post('Bash', dict(command=stamp+' && echo done')), {})
        verify = post('Bash', dict(command=stamp))['hookSpecificOutput']['additionalContext'].splitlines()[-1]
        self.assertEqual(verify, current_view()['verify_current'])
        mapped_verify = post('Bash', dict(command=mapped_stamp))['hookSpecificOutput']['additionalContext'].splitlines()[-1]
        self.assertEqual(mapped_verify, verify)
        self.assertEqual(subprocess.run(shlex.split(verify), capture_output=True, timeout=20).returncode, 0)
        subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), 'pause',
                        '--project', str(self.f.project)], capture_output=True, check=True, timeout=20)
        self.assertEqual(post('Edit', plan), {})

    def test_first_scoped_write_before_the_work_plan_claims_preparation_once(self):
        root = self.f.project.resolve()
        target = root/'brief.md'
        target.write_text('draft')
        self.begin_review_session('Correct brief.md using the original notes. Automatic approval authorized.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_bytes())['payload']['review_transcript']
        args = dict(tool_name='Write',tool_input=dict(file_path=str(target),content='correct'),
                    tool_use_id='draft-write',transcript_path=native)
        self.assertEqual(self.native_hook('PreToolUse', **args),{})
        self.assertEqual(self.f.view()['recovery']['pending_writes'],['draft-write'])
        self.assertIn('deny', str(self.native_hook('PreToolUse',**args)))
        target.write_text('correct')
        self.native_hook('PostToolUse',tool_response={},**args)
        record, = (folder/'turns').glob('edit-*.json')
        row = json.loads(record.read_bytes())['payload']
        self.assertEqual(row['execution_route']['action'],'prepare')
        self.assertEqual(row['step'],row['execution_route']['steps'][0])
        self.assertEqual(list(row['before']),['brief.md'])
        self.assertNotEqual(row['before'],row['after'])
        self.assertTrue(row['ok'])
        self.assertNotIn('pending_writes',self.f.view().get('recovery',{}))
        self.assertFalse(self.f.view()['stamped'])

    def test_planned_native_edit_keeps_its_preparation_step_and_cannot_replay_in_recovery(self):
        self.begin_review_session('Only edit answer. Verify with python3 check.py. Automatic approval authorized.')
        self.author(dict(context=self.f.view()))
        root, state = self.f.project.resolve(), self.f.state
        folder = state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_bytes())['payload']
        def edit(kind, name, inputs, call='early', **result):
            return self.native_hook(kind,tool_name=name,tool_input=inputs,tool_use_id=call,
                                    transcript_path=prompt['native_transcript'],**result)
        files = dict(file_path=str(root/'answer'),old_string='correct',new_string='draft')
        self.assertEqual(edit('PreToolUse','Edit',files),{})
        (root/'answer').write_text('draft')
        waiting = self.f.view()
        self.assertEqual(waiting['execution_route']['action'],'wait')
        self.assertNotIn('stamp',waiting.get('submissions',{}))
        self.assertEqual(waiting['recovery']['pending_writes'], ['early'])
        edit('PostToolUse','Edit',files,tool_response={})
        receipts = list((folder/'turns').glob('edit-*.json'))
        self.assertEqual(len(receipts),1)
        row = json.loads(receipts[0].read_bytes())['payload']
        self.assertEqual(row['tool_use_id'],'early')
        self.assertEqual(row['execution_route']['action'],'prepare')
        self.assertEqual(row['step'],row['execution_route']['steps'][0])
        self.assertNotEqual(row['before'],row['after'])
        self.assertTrue(row['ok'])
        self.assertIn('deny',str(edit('PreToolUse','Edit',files)))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        (state/'evidence/verification-feedback.json').write_text('{unreadable')
        for tool, inputs in [('MultiEdit',dict(file_path='answer')),('Edit',files),
                             ('NotebookEdit',dict(notebook_path='answer')),
                             ('Bash',dict(command="apply_patch <<'PATCH'\n*** Begin Patch\n*** Update File: answer\n@@\n-draft\n+final\n*** End Patch\nPATCH"))]:
            with self.subTest(tool=tool):
                refusal = edit('PreToolUse',tool,inputs,call='new-'+tool)
                self.assertEqual(refusal.get('hookSpecificOutput',{}).get('permissionDecision'),'deny',refusal)
        self.assertEqual((root/'answer').read_text(),'draft')

    def test_write_before_approval_refreshes_stamp_and_stale_error_gives_read_only_map(self):
        self.begin_review_session('Deliver the exact word correct in answer. Verify with python3 check.py.')
        self.author(dict(context=self.f.view()))
        root, state = self.f.project.resolve(), self.f.state
        original = self.f.view()['submissions']['stamp']['command']
        prompt = json.loads(next((state/'evidence/host').glob('prompt-*.json')).read_text())['payload']
        (root/'answer').write_text('changed before stamp')
        post = self.native_hook('PostToolUse', tool_name='Write', tool_use_id='early',
                                transcript_path=prompt['native_transcript'], tool_response={},
                                tool_input={'file_path':str(root/'answer')})
        before = (state/'goal.md').read_bytes()
        stale = subprocess.run(shlex.split(original), capture_output=True, text=True, timeout=25)
        self.assertEqual(stale.returncode, 4)
        self.assertIn('stale-context', stale.stderr)
        refresh = shlex.split(stale.stderr.strip().splitlines()[-1])
        self.assertEqual(refresh, [sys.executable, '-I', str(SCRIPT), 'show', str(root), '--brief'])
        view = json.loads(subprocess.check_output(refresh, timeout=20))
        fresh = post['hookSpecificOutput']['additionalContext'].splitlines()[-1]
        self.assertEqual(view['submissions']['stamp']['command'], fresh)
        self.assertNotIn('--auto', fresh)
        self.assertEqual((state/'goal.md').read_bytes(), before)
        self.assertIn(b'approved: PENDING', before)
        self.assertFalse((state/'evidence/verification-feedback.json').exists())

    def test_native_failure_status_requires_bound_controller(self):
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, CLAUDE_CONFIG_DIR=config):
            self.begin_review_session('Deliver answer in answer.txt.')
            file = Path(config)/'cc-haha/session-collaboration/state.json'
            file.parent.mkdir(parents=True)
            def status(native, owner):
                member = dict(sessionId=self.review_session, rootSessionId=owner, state=native)
                file.write_text(json.dumps(dict(members={self.review_session:member})))
                return json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'),
                    'status', '--project', str(self.f.project)], timeout=15))
            self.assertEqual(status('failed', 'other')['state'], 'active')
            self.assertEqual(status('blocked', self.review_session)['state'], 'active')
            failed = status('failed', self.review_session)
            self.assertEqual(failed['state'], 'needs-resume')
            self.assertIn('resume', failed['next'])
            self.assertEqual(status('running', self.review_session)['state'], 'active')

    def test_interrupted_dispatch_rebinds_without_granting_old_review_or_renewing_budget(self):
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, CLAUDE_CONFIG_DIR=config):
            self.begin_review_session('Deliver the exact word correct in answer.')
            root, state = self.f.project, self.f.state
            self.author(dict(context=self.f.view()))
            (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
            self.assertEqual(self.stamp(self.f.view()).returncode, 0)
            verified = subprocess.run(shlex.split(self.f.view()['verify_current']), capture_output=True)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            old = self.f.view()['submissions']['close']['review']['prepare_command']
            ticket = json.loads(subprocess.check_output(shlex.split(old)))
            before = {name: (state/name).read_bytes() for name in ('runner.json','goal.md','work-plan.md')}
            profile = Path(config)/'cc-haha/session-collaboration/state.json'
            profile.parent.mkdir(parents=True)
            member = dict(sessionId=self.review_session, rootSessionId=self.review_session, state='failed')
            profile.write_text(json.dumps(dict(members={self.review_session: member})))
            def command(action, *extra):
                return json.loads(subprocess.check_output([sys.executable, '-I', ROOT/'scripts/goal_commands.py',
                    action, '--project', root, *extra], timeout=20))
            self.assertEqual(command('status')['state'], 'needs-resume')
            self.assertFalse(command('pause')['cancellation_pending'])
            self.assertEqual(command('status')['state'], 'paused')
            self.review_session = str(uuid.uuid4())
            resumed = command('resume', '--backend', 'claude', '--session', self.review_session)
            self.assertTrue(resumed['resumed'])
            self.assertEqual(resumed['host']['run'], json.loads(before['runner.json'])['run'])
            self.assertEqual(command('status')['state'], 'active')
            self.assertEqual(before, {name: (state/name).read_bytes() for name in before})
            self.assertNotEqual(subprocess.run(shlex.split(ticket['ready_command']), capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run(shlex.split(old), capture_output=True).returncode, 0)
            fresh = self.f.view()['submissions']['close']['review']['prepare_command']
            new = json.loads(subprocess.check_output(shlex.split(fresh)))
            self.assertNotEqual(new['ticket'], ticket['ticket'])

    def test_optional_baseline_preserves_source_and_requires_the_same_native_read(self):
        root = self.f.project.resolve()
        source = root/'input.tsv'
        source.write_text('expected\tcorrect\n')
        notes = root/'notes.txt'
        notes.write_text('first\nsecond\n')
        self.begin_review_session('Use input.tsv and the project notes. Preserve the sources.')
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        native = session['review_transcript']
        def probe(cmd, transcript=native, **kwargs):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=cmd, **kwargs),
                                    transcript_path=transcript, tool_use_id=uuid.uuid4().hex)
        def read(content):
            return self.native_hook('PostToolUse', tool_name='Read', tool_input=dict(file_path=str(notes)),
                                    transcript_path=native, tool_use_id=uuid.uuid4().hex, tool_response=dict(content=content))
        cmd = f'shasum -a 256 {source} && wc -c {source}'
        for invalid in (cmd+'; touch output',cmd.replace('wc -c '+str(source),'wc -c notes.txt')):
            self.assertEqual(probe(invalid), {})
        self.assertEqual(probe(cmd,run_in_background=True), {})
        answer = probe(cmd)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(sha256(source.read_bytes()).hexdigest(),answer)
        self.assertIn(str(source.stat().st_size)+' bytes',answer)
        self.assertIn('entry',answer)
        self.assertEqual(probe(cmd), {})
        query = f'ls -la {root}/.goal && shasum -a 256 {source}'
        self.assertIn(sha256(source.read_bytes()).hexdigest(),probe(query)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(query), {})
        self.assertEqual(probe(query.replace('.goal', 'other')), {})
        self.assertEqual(probe(query+'; touch output'), {})
        other = 'shasum -a 256 '+str(notes)
        self.assertEqual(read('first'), {})
        self.assertEqual(probe(other), {})
        receipt = read(notes.read_text())['hookSpecificOutput']['additionalContext']
        self.assertIn(sha256(notes.read_bytes()).hexdigest(), receipt)
        self.assertIn('2 text lines', receipt)
        self.assertIn('only describes the version read', receipt)
        self.assertEqual(read(notes.read_text()), {})
        dump = '''python3 -I -c "import sys;data=open('notes.txt','rb').read();sys.stdout.write(repr(data))"'''
        self.assertEqual(probe(dump+'; touch output'), {})
        self.assertEqual(probe(dump.replace('rb','wb')), {})
        self.assertEqual(probe(dump.replace('notes.txt','input.tsv')), {})
        reroute = probe(dump)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('2 LF bytes',reroute)
        self.assertIn('final newline True',reroute)
        self.assertEqual(probe(dump), {})
        digest = sha256(notes.read_bytes()).hexdigest()
        proposed = 'case "$(shasum -a 256 notes.txt)" in '+digest+'*) exit 0;; *) exit 1;; esac'
        self.assertEqual(probe(proposed.replace(digest,'a'*64)), {})
        self.assertEqual(probe(proposed+'; touch output'), {})
        self.assertIn('No command ran',probe(proposed)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(proposed), {})
        self.assertEqual(probe(other, 'other'), {})
        notes.write_text('changed')
        self.assertEqual(probe(proposed.replace('notes.txt','./notes.txt')), {})
        self.assertEqual(probe(other), {})
        notes.write_text('first\nsecond\n')
        answer = probe(other)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(sha256(notes.read_bytes()).hexdigest(),answer)
        self.assertIn('Read',answer)
        self.assertNotIn('at entry',answer)
        self.assertEqual(probe(other), {})

    def test_final_digest_compares_the_entry_input_and_latest_observed_output(self):
        root = self.f.project.resolve()
        source = root/'source.tsv'
        source.write_text('original')
        self.begin_review_session('Read source.tsv and deliver the answer. Automatic approval authorized.')
        self.author(dict(context=self.f.view()))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        folder = root/'.goal/evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native, tool_use_id=uuid.uuid4().hex)
        cmd = 'shasum -a 256 source.tsv answer'
        self.assertEqual(probe(cmd),{})
        self.native_hook('PostToolUse',tool_name='Write',tool_input=dict(file_path='answer'),
                         tool_response={}, transcript_path=native, tool_use_id=uuid.uuid4().hex)
        self.f.execute(self.f.view(),'verify')
        output = root/'answer'
        output.write_text('changed')
        self.assertEqual(probe(cmd),{})
        output.write_text('correct')
        self.assertEqual(probe(cmd+'; touch file'),{})
        self.assertEqual(probe(cmd+' check.py'),{})
        source.write_text('unexpected')
        self.assertEqual(probe(cmd),{})
        source.write_text('original')
        reason = probe(cmd)['hookSpecificOutput']['permissionDecisionReason']
        for f in (source,output):
            self.assertIn(sha256(f.read_bytes()).hexdigest(),reason)
        self.assertIn('observed write',reason)
        self.assertIn('entry snapshot',reason)
        self.assertNotIn('draft',reason)
        self.assertEqual(probe(cmd),{})

    def test_authored_checker_routes_to_calibration_without_granting_shell_permissions(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver a checked report. Preserve the source.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        checker = root/'verify_report.py'
        checker.write_text('raise SystemExit(1)\n')
        def notify(transcript):
            return self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path=str(checker)),
                                    tool_response={},transcript_path=transcript,tool_use_id=uuid.uuid4().hex)
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native,tool_use_id=uuid.uuid4().hex)
        self.assertEqual(notify('another'), {})
        self.assertIn('calibration',notify(native)['hookSpecificOutput']['additionalContext'])
        for command in ('which node python3; python3 --version',f'python3 -I {checker} --selftest',
                        f'{sys.executable} -I "{checker}" all'):
            hint = probe(command)['hookSpecificOutput']
            self.assertEqual(hint['permissionDecision'],'deny')
            self.assertIn('approved: PENDING',hint['permissionDecisionReason'])
            self.assertEqual(probe(command), {})
        self.assertFalse((self.f.state/'goal.md').exists())
        self.assertFalse((self.f.state/'evidence/verification-feedback.json').exists())

    def test_repeated_preflight_prompts_a_business_step_and_stays_bounded(self):
        self.begin_review_session('Make the requested change to the project.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native,tool_use_id=uuid.uuid4().hex)
        script = """node -e "const fs=require('fs'); console.log(fs.existsSync('/opt/lib'), require.resolve('example'))" """.strip()
        self.assertEqual(probe(script),{})
        first = probe('which node python3')['hookSpecificOutput']
        second = probe('command -v node')['hookSpecificOutput']
        self.assertNotEqual(first['permissionDecisionReason'],second['permissionDecisionReason'])
        self.assertIn('work-plan.md',second['permissionDecisionReason'])
        for other in (script+' && touch foo', 'node -e "console.log(41+1)"', script+' >other'):
            self.assertEqual(probe(other),{})
        last = probe(script)['hookSpecificOutput']
        self.assertEqual(last['permissionDecision'],'deny')
        self.assertIn('No command ran',last['permissionDecisionReason'])
        self.assertEqual(probe(script),{})
        self.assertEqual(probe('which ruby'),{})

    def test_owned_unregistered_checker_and_private_ledger_return_to_drafting(self):
        root = self.f.project.resolve()
        self.begin_review_session('Make controls accessible on narrow screens.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        script = root/'.goal/checks/accessibility.cjs'
        script.parent.mkdir(exist_ok=True)
        script.write_text('throw Error("this script cannot be run by the hook")')
        notify = self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path=str(script)),
                              tool_response={},transcript_path=native,tool_use_id=uuid.uuid4().hex)
        self.assertIn('calibration', notify['hookSpecificOutput']['additionalContext'])
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native,tool_use_id=uuid.uuid4().hex)
        for cmd in (f'/opt/tools/bin/node {script}', f'cd {folder} && for f in *.json; do echo "$f"; cat "$f"; done'):
            first = probe(cmd)['hookSpecificOutput']
            self.assertEqual(first['permissionDecision'], 'deny')
            self.assertIn('approved: PENDING', first['permissionDecisionReason'])
            self.assertEqual(probe(cmd), {})
        self.assertEqual(probe(f'/opt/tools/bin/node {script} && echo unregistered'), {})
        self.assertEqual(probe(f'cd {root} && cat data.json'), {})

    def test_draft_smoke_replaces_only_the_exact_absolute_authored_check(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver the saved answer. Automatic approval authorized.')
        native = json.loads(next((self.f.state/'evidence/host').glob('session-*.json')).read_text())['payload']['review_transcript']
        checker = root/'.goal/checks/check.py'
        checker.parent.mkdir(exist_ok=True)
        checker.write_text('raise SystemExit(0)\n')
        cmd = shlex.join([sys.executable,'-I',str(checker),'source'])
        self.author(dict(context=self.f.view()), check=cmd)
        def probe(command, transcript=native):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=transcript, tool_use_id=uuid.uuid4().hex)
        self.assertEqual(probe(cmd,'other'), {})
        self.assertEqual(probe(cmd+' && true'), {})
        self.assertEqual(probe(cmd.replace('source','other')), {})
        checker.unlink()
        checker.symlink_to(root/'check.py')
        self.assertEqual(probe(cmd), {})
        checker.unlink()
        checker.write_text('raise SystemExit(0)\n')
        result = probe(cmd)['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'],'deny')
        self.assertIn(' stamp',result['permissionDecisionReason'])
        self.assertEqual(probe(cmd), {})
        self.assertIn('approved: PENDING',(self.f.state/'goal.md').read_text())
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        # The exact same command is a different decision after the draft freezes.
        wrapped = probe(cmd+'; echo "exit=$?"')['hookSpecificOutput']
        self.assertIn('goal_context.py verify', wrapped['permissionDecisionReason'])
        routed = probe(cmd)['hookSpecificOutput']
        self.assertIn('goal_context.py verify', routed['permissionDecisionReason'])
        self.assertEqual(probe(cmd), {})

    def test_background_stamp_still_allows_native_result_observation(self):
        import fcntl
        self.begin_review_session('Deliver the saved answer. Automatic approval authorized.')
        native = json.loads(next((self.f.state/'evidence/host').glob('session-*.json')).read_text())['payload']['review_transcript']
        fd = os.open(self.f.state, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            for event in ('PreToolUse', 'PostToolUse'):
                result = self.native_hook(event, tool_name='TaskOutput', transcript_path=native,
                    tool_input=dict(task_id='stamp', block=True), tool_use_id='wait')
                self.assertEqual(result, {})
            result = self.native_hook('PreToolUse', tool_name='Bash', transcript_path=native,
                tool_input=dict(command='echo change > answer'), tool_use_id='write')
            self.assertEqual(result['hookSpecificOutput']['permissionDecision'], 'deny')
            self.assertIn('TaskOutput', result['hookSpecificOutput']['permissionDecisionReason'])
        finally:
            os.close(fd)

    def test_combined_draft_arguments_need_distinct_exact_registered_checks(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver the answer. Automatic approval authorized.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        checker = root/'.goal/checks/compare.py'
        checker.parent.mkdir(exist_ok=True)
        checker.write_text('raise SystemExit(0)\n')
        cmd = shlex.join([sys.executable,'-I',str(checker),str(root/'answer')])
        self.author(dict(context=self.f.view()),check=cmd+' 240')
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval','\n- AC-2 | second | check: `'+cmd+
                                                        ' 800` | expected: exit=0\n\n## Approval'))
        def probe(command):
            return self.native_hook('PreToolUse',tool_name='Bash',tool_input=dict(command=command),
                                    tool_use_id=uuid.uuid4().hex,transcript_path=native)
        combined = cmd+' 240 800'
        for other in (cmd+' 240 855',cmd+' 800 800',combined+'; touch other',combined+' --update',
                      combined.replace('/answer','/else'),combined+' | head'):
            self.assertEqual(probe(other),{})
        draft = contract.read_bytes()
        hint = probe(combined)['hookSpecificOutput']
        self.assertEqual(hint['permissionDecision'],'deny')
        self.assertIn('separately',hint['permissionDecisionReason'])
        self.assertIn('AC-1, AC-2',hint['permissionDecisionReason'])
        self.assertIn(' stamp',hint['permissionDecisionReason'])
        self.assertEqual(probe(combined),{})
        self.assertEqual(contract.read_bytes(),draft)
        self.assertFalse((root/'.goal/evidence/verification-feedback.json').exists())
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        self.assertEqual(probe(cmd+' 800 240'),{})

    def test_stamped_checker_protected_but_draft_and_restoration_remain_editable(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver the saved answer. Automatic approval authorized.')
        checker = root/'.goal/checks/check.py'
        checker.parent.mkdir(exist_ok=True)
        checker.write_text('raise SystemExit(0)\n')
        self.author(dict(context=self.f.view()), check=shlex.join([sys.executable,'-I',str(checker)]))
        def edit(path, tool='Edit'):
            return self.native_hook('PreToolUse',tool_name=tool,
                                    tool_input=dict(file_path=str(path),old_string='0',new_string='1'))
        self.assertEqual(edit(checker),{})
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        stamped = checker.read_bytes()
        for tool in ('Write','Edit','MultiEdit'):
            decision = edit(checker.relative_to(root),tool)['hookSpecificOutput']
            self.assertEqual(decision['permissionDecision'],'deny')
            self.assertIn('frozen',decision['permissionDecisionReason'])
        self.assertEqual(edit(root/'check.py'),{})
        self.assertEqual(edit(root/'answer'),{})
        self.assertEqual(checker.read_bytes(),stamped)
        checker.write_text('raise SystemExit(1)\n')
        self.assertEqual(edit(checker),{})
        checker.write_bytes(stamped)
        self.assertIn('frozen',edit(checker)['hookSpecificOutput']['permissionDecisionReason'])

    def test_native_isolated_typo_is_returned_to_controller_before_permission(self):
        root = self.f.project.resolve()
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, CLAUDE_CONFIG_DIR=config):
            (Path(config)/'goal-loop-shell.json').write_text(json.dumps(
                dict(version=1, mode='mapped', project=str(root), project_writes_only=True)))
            self.begin_review_session('Write the index. Automatic approval authorized.')
            self.author(dict(context=self.f.view()))
            self.assertEqual(self.stamp(self.f.view()).returncode,0)
            folder = root/'.goal/evidence/host'
            transcript = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
            def write(target):
                return self.native_hook('PreToolUse', tool_name='Write', tool_use_id=uuid.uuid4().hex,
                                        transcript_path=transcript, tool_input=dict(file_path=str(target),content='ok'))
            wrong = root.parent.parent / (root.parent.name+'-typo') / root.name / 'answer'
            refusal = write(wrong)['hookSpecificOutput']
            self.assertEqual(refusal['permissionDecision'],'deny')
            self.assertIn(str(root),refusal['permissionDecisionReason'])
            self.assertNotIn('updatedInput',refusal)
            self.assertEqual(write(root/'answer'),{})
            self.assertFalse(wrong.exists())

    def test_native_cd_keeps_only_the_bound_session_and_actual_relative_write_target(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver answer. Automatic approval authorized.')
        host = root/'.goal/evidence/host'
        native = json.loads(next(host.glob('session-*.json')).read_text())['payload']['review_transcript']
        def tool(cwd, name, target, transcript=native):
            return self.native_hook('PreToolUse', cwd=str(cwd), tool_name=name, tool_input=dict(file_path=str(target)),
                                    transcript_path=transcript, tool_use_id=uuid.uuid4().hex)
        inside = root/'.goal'
        reference = ROOT/'references/packs/instrument.md'
        self.assertEqual(tool(inside,'Read',reference,'unrelated'),{})
        self.assertEqual(tool(inside,'Read',reference)['hookSpecificOutput']['permissionDecision'],'deny')
        self.assertEqual(tool(inside,'Read',reference),{})
        self.author(dict(context=self.f.view()))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        self.assertIn('controller',tool(inside,'Write','state.rec')['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(tool(inside,'Write','check.py'),{})
        child = root/'src'
        child.mkdir()
        self.assertIn('frozen',tool(child,'Edit','../check.py')['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(tool(child,'Edit','check.py'),{})
        (child/'.goal').mkdir()
        self.assertEqual(tool(child,'Edit','../check.py'),{})
        self.assertFalse((child/'.goal/evidence').exists())

    def test_preflight_while_drafting_and_unknown_status_alias(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver answer. Automatic approval authorized.')
        self.author(dict(context=self.f.view()))
        host = root/'.goal/evidence/host'
        native = json.loads(next(host.glob('session-*.json')).read_text())['payload']['review_transcript']
        def probe(cmd):
            return self.native_hook('PreToolUse',tool_name='Bash',tool_input=dict(command=cmd),
                                    tool_use_id=uuid.uuid4().hex, transcript_path=native)
        inventory = 'command -v node; command -v python3; ls /Applications | head -30'
        self.assertIn('PENDING',probe(inventory)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(inventory),{})
        self.assertEqual(probe('python3 check.py'),{})
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        self.assertEqual(probe('command -v python3'),{})
        alias = shlex.join([sys.executable,'-I',str(SCRIPT),'status',str(root)])
        self.assertEqual(probe(alias+' && echo result'),{})
        self.assertEqual(probe(alias.replace(str(root),'/other')), {})
        self.assertIn(' show ',probe(alias)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(alias),{})

    def test_missing_stamp_program_refreshes_only_the_bound_project_command(self):
        self.begin_review_session('Deliver answer.')
        self.author(dict(context=self.f.view()))
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        def probe(cmd):
            return self.native_hook('PreToolUse',tool_name='Bash',tool_input=dict(command=cmd),
                                    tool_use_id=uuid.uuid4().hex, transcript_path=native)
        view = json.loads(subprocess.check_output([sys.executable,'-I',SCRIPT,'show',self.f.project]))
        correct = view['submissions']['stamp']['command']
        mistaken = correct.replace('goal_context.py','goal_ctl.py').replace(view['revision'],'0'*64)
        for command in (correct, mistaken+' && true', mistaken.replace('goal_ctl.py','goal_commands.py'),
                        mistaken.replace(str(self.f.project.resolve()),'/other'),
                        mistaken.replace(str(ROOT),str(self.f.project.resolve()))):
            self.assertEqual(probe(command), {})
        answer = probe(mistaken+' --auto')['hookSpecificOutput']
        self.assertEqual(answer['permissionDecision'],'deny')
        self.assertIn(correct+'\n',answer['permissionDecisionReason'])
        self.assertNotIn(correct+' --auto',answer['permissionDecisionReason'])
        self.assertEqual(probe(mistaken+' --auto'), {})
        self.assertIn('approved: PENDING',(self.f.state/'goal.md').read_text())

    def test_batch_requires_every_command_to_match_the_same_scoped_verifier(self):
        root = self.f.project.resolve()
        self.begin_review_session('Deliver and check the answer.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('session-*.json')).read_text())['payload']['review_transcript']
        def probe(command):
            return self.native_hook('PreToolUse',tool_name='Bash',tool_input=dict(command=command),
                                    tool_use_id=uuid.uuid4().hex,transcript_path=native)
        listing = f'ls -R {ROOT}/references {ROOT}/scripts | head -60'
        self.assertEqual(probe(listing+'; touch output'), {})
        self.assertIn('approved: PENDING',probe(listing)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(listing), {})
        lookup = f'cd {shlex.quote(str(ROOT))} && ls scripts references && grep -rn "check:" scripts/*.py | head -40'
        self.assertEqual(probe(lookup+'; touch output'), {})
        self.assertIn('approved: PENDING',probe(lookup)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe(lookup), {})
        cmd = shlex.join([sys.executable,'-I',str(root/'check.py'),'--case'])
        self.author(dict(context=self.f.view()),check=cmd+' first')
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval', '\n- AC-2 | second | check: `'+cmd+
                                                        ' second` | expected: exit=0\n\n## Approval'))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        batch = cmd+' first; '+cmd+' second'
        for extra in (batch+'; true',batch+' | head',batch.replace('second','unknown')):
            self.assertEqual(probe(extra), {})
        result = probe(batch)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('AC-1, AC-2',result)
        self.assertIn(self.f.view()['verify_current'].removesuffix(' --auto'),result)
        self.assertEqual(probe(batch), {})

    def test_versioned_request_requires_a_measured_initial_snapshot_before_edit(self):
        root = self.f.project.resolve()
        (root/'input.txt').write_text('original')
        (root/'verify.py').write_text('raise SystemExit(1)\n')
        self.begin_review_session('Edit input.txt. Record the original version before any changes. '
                                  'Verify every revision using python3 verify.py before editing the next section.')
        def edit():
            return self.native_hook('PreToolUse',tool_name='Edit',tool_input=dict(file_path=str(root/'input.txt')),
                                    tool_use_id=uuid.uuid4().hex)
        self.assertIn('before editing',edit()['hookSpecificOutput']['permissionDecisionReason'])
        self.author(dict(context=self.f.view()),check='python3 verify.py')
        (self.f.state/'work-plan.md').write_text('- [ ] T1 update | owner=controller | files=input.txt\n')
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        self.assertIn('verify_current',edit()['hookSpecificOutput']['permissionDecisionReason'])
        self.f.execute(self.f.view(),'verify',expected=2)
        self.assertEqual(edit(),{})

    def test_unstamped_inline_probe_offers_smoke_without_authorizing_it(self):
        self.begin_review_session('Return correct in answer. Automatic approval authorized.')
        cmd = 'python3 -BI -c "assert 1"'
        self.author(dict(context=self.f.view()), check=cmd)
        state = self.f.state
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    tool_use_id='probe')
        self.assertEqual(probe(cmd+' && echo more'), {})
        response = probe(cmd)['hookSpecificOutput']
        self.assertEqual(response['permissionDecision'], 'deny')
        mapped = response['permissionDecisionReason'].splitlines()[1]
        self.assertTrue(mapped.endswith(' stamp'))
        self.assertIn('approved: PENDING', (state/'goal.md').read_text())
        self.assertFalse((state/'evidence/verification-feedback.json').exists())
        self.assertEqual(probe(cmd), {})
        result = subprocess.run(shlex.split(mapped)+['--auto'], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('approved: PENDING', (state/'goal.md').read_text())

    def test_inline_probe_and_observed_write_cannot_resurrect_a_stopped_verifier(self):
        from scripts import goal_context as ctx, goal_host as host
        root, state = self.f.project.resolve(), self.f.state
        self.begin_review_session('Return correct in answer. Verify with python3 check.py.')
        cmd = 'python3 -BI -c "assert 1"'
        self.author(dict(context=self.f.view()), check=cmd)
        path = state/'goal.md'
        path.write_text(path.read_text().replace('\n## Approval', '\n- AC-2 | user check | check: `python3 check.py` | expected: exit=0\n\n## Approval'))
        owner = host.active(state/'evidence/host',root)
        original = host.module
        probe = dict(tool_name='Bash', tool_input=dict(command=cmd), transcript_path=owner['review_transcript'])
        edit = dict(tool_name='Edit',tool_input=dict(file_path='answer'), transcript_path=owner['review_transcript'])
        with patch.object(host, 'module', side_effect=lambda name:ctx if name=='goal_context' else original(name)):
            for stamped in (False, True):
                view=ctx.show(root)
                self.assertTrue(host.verification_hint(root,owner,probe))
                for inactive in (None, ctx.feedback.decide(dict(paused=True)), dict(view['execution_route'],steps=[])):
                    stale = dict(view, execution_route=inactive)
                    with patch.object(ctx,'show',return_value=stale):
                        self.assertIsNone(host.verification_hint(root,owner,probe))
                        self.assertIsNone(host.ordinary_handoff(root,owner,edit,'answer'))
                if not stamped:
                    self.assertEqual(self.stamp(self.f.view()).returncode,0)
            self.assertIn(view['verify_current'],str(host.ordinary_handoff(root,owner,edit,'answer')))

    def test_extra_sample_handoff_requires_a_witnessed_current_write_and_allows_retry(self):
        explicit = "echo explicit | python3 answer"
        self.begin_review_session('Write answer. Run python3 check.py. Also run `'+explicit+'`.')
        self.author(dict(context=self.f.view()))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        verify = self.f.view()['verify_current'].removesuffix(' --auto')
        sample = "printf '%s' example | python3 answer"
        def probe(cmd, **kwargs):
            fields = dict(transcript_path=session['review_transcript'], tool_use_id='example',
                          tool_input=dict(command=cmd), tool_name='Bash')
            return self.native_hook('PreToolUse', **dict(fields, **kwargs))
        def saved(call):
            return self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path='answer'),
                                    transcript_path=session['review_transcript'], tool_use_id=call, tool_response={})
        self.assertEqual(probe(sample), {})
        self.assertIn(verify, saved('save-1')['hookSpecificOutput']['additionalContext'])
        self.assertEqual(saved('save-1'), {})
        for command in (explicit, 'python3 check.py', verify, sample+' && echo more',
                        'echo x | python3 other.py', 'python3 -c "print(1)"'):
            self.assertEqual(probe(command), {}, command)
        self.assertEqual(probe(sample, transcript_path='other'), {})
        self.assertEqual(probe(sample, permission_mode='plan'), {})
        (self.f.project/'answer').write_bytes(b'new')
        self.assertEqual(probe(sample), {})
        (self.f.project/'answer').write_bytes(b'correct')
        result = probe(sample)['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn(verify, result['permissionDecisionReason'])
        self.assertFalse((self.f.state/'evidence/verification-feedback.json').exists())
        self.assertEqual(probe(sample), {})
        saved('save-same-data')
        self.assertEqual(probe(sample), {})
        (self.f.project/'answer').write_bytes(b'next')
        saved('save-2')
        self.native_hook('UserPromptSubmit', prompt='Run this supplementary example separately.')
        self.assertEqual(probe(sample), {})

    def test_wrong_verifier_path_only_hints_for_current_project_run_and_standalone_action(self):
        self.begin_review_session('Deliver answer.')
        self.author(dict(context=self.f.view()))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        verify = self.f.view()['verify_current']
        def probe(cmd):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=cmd),
                                    transcript_path=session['review_transcript'], tool_use_id='misplaced')
        misplaced = verify.replace(str(SCRIPT), str(self.f.project/'../missing/goal_context.py'))
        for cmd in (verify, misplaced+'; echo more', misplaced.replace(session['run'], '0'*32),
                    misplaced.replace(' verify ', ' submit ')):
            self.assertEqual(probe(cmd), {})
        result = probe(misplaced)['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn(verify.removesuffix(' --auto'), result['permissionDecisionReason'])
        self.assertEqual(probe(misplaced), {})

    def test_authorization_correction_retains_other_rows_and_requires_its_own_evidence(self):
        root, state = self.f.project.resolve(), self.f.state
        task = 'Deliver the exact word correct in answer.'
        permission = 'Automatic contract approval and independent review are authorized.'
        modes = json.loads((ROOT/'assets/ordinary-advice.json').read_bytes())
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, CLAUDE_CONFIG_DIR=config):
            (Path(config)/'goal-loop-shell.json').write_text(json.dumps(
                dict(version=1, mode='mapped', project=str(root))))
            self.begin_review_session(task+' '+permission)
            self.author(dict(context=self.f.view()))
            (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
            self.assertEqual(self.stamp(self.f.view()).returncode, 0)
            self.f.execute(self.f.view(), 'verify')
            offer = self.f.view()['submissions']['close']['review']
            product = dict(requirement=task, artifact='answer', verdict='PASS', criteria=['AC-1'],
                           observation='The answer file contains correct.', counterexample=None)
            bad = dict(product, requirement=permission, artifact=None, criteria=[],
                       observation='FIRST_REVIEW_SECRET')
            def inspect(ticket, receipt):
                repeat = json.loads(subprocess.check_output(shlex.split(ticket['ready_command']), timeout=15))
                self.assertEqual(receipt, repeat)
                materials = receipt['review_evidence']
                for entry in materials.values():
                    path = root/entry['artifact']
                    self.assertEqual(entry['text'], path.read_text().splitlines()[entry['line']-1])
                    self.assertEqual(entry['sha256'], sha256(path.read_bytes()).hexdigest())
                self.assertEqual(materials['approval']['artifact'], '.goal/goal.md')
                self.assertEqual(materials['dispatch']['artifact'], receipt['dispatch_evidence'])
                if 'Include permission clauses' not in receipt['instructions']:
                    self.assertIn('keep the assigned requirement verbatim', receipt['instructions'])
                self.assertNotIn('FIRST_REVIEW_SECRET', json.dumps(receipt))
            def initial(ticket, receipt):
                self.assertEqual('prompt' not in ticket, bool(modes['review-copy'] or modes['review-handoff']))
                self.assertEqual('review_evidence' in receipt, bool(modes['review-handoff']))
                if modes['review-handoff']:
                    inspect(ticket, receipt)
            self.native_review(offer, dict(coverage=[product, bad]), 'first-proof', inspect=initial)
            after = self.f.view()
            self.assertNotIn('deliver', after['submissions'])
            second = after['submissions']['close']['review']
            corrected = dict(bad, artifact='.goal/goal.md', observation='The approval marker records auto approval.')
            def interrupt_dispatch(ticket):
                from scripts import goal_host
                save = goal_host.save
                def interrupted(path, value):
                    if path.name.startswith('review-dispatch-'):
                        raise OSError('interrupted dispatch publication')
                    return save(path, value)
                with patch.object(goal_host, 'save', side_effect=interrupted):
                    with self.assertRaisesRegex(OSError, 'interrupted dispatch publication'):
                        goal_host.ready(root, ticket['ticket'])
                attempt = state/'evidence/host'/('attempt-'+ticket['ticket'].split(':')[0]+'.json')
                self.assertIn('.goal/goal.md', goal_host.load(attempt)['sources_shown'])
            self.native_review(second, dict(answers=dict(R2=corrected)), 'second-proof', inspect=inspect,
                               before_ready=interrupt_dispatch)
            attempts = [json.loads(p.read_bytes())['payload'] for p in (state/'evidence/host').glob('attempt-*.json')]
            child, = [a for a in attempts if a.get('supplement')]
            self.assertEqual(list(child['supplement_questions']), ['R2'])
            rows = child['review_result']['coverage']
            self.assertEqual([r['observation'] for r in rows], [product['observation'],corrected['observation']])
            self.assertIn('deliver', self.f.view()['submissions'])
            dispatch = state/'evidence/host'/('review-dispatch-'+child['id']+'.json')
            dispatch.write_bytes(dispatch.read_bytes()+b'\n')
            self.assertNotIn('deliver', self.f.view()['submissions'])

    def test_repeated_invalid_supplements_report_the_missing_review(self):
        self.begin_review_session('Deliver the exact word correct in answer. Consult source.txt.')
        root, state = self.f.project, self.f.state
        (root/'source.txt').write_text('first source')
        self.author(dict(context=self.f.view()))
        (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        bad_quote = dict(requirement='a paraphrase', criteria=['AC-1'], verdict='PASS', artifact='answer',
                         observation='The exact saved word is correct.', counterexample=None)
        self.native_review(review, dict(coverage=[bad_quote]), 'parent-review')
        invalid = dict(answers={'R1': dict(kind='resolved', row=bad_quote)})
        def inspect_quote(ticket, receipt):
            self.assertNotIn('review_evidence', receipt)
        for index in range(2):
            review = self.f.view()['submissions']['close']['review']
            response = self.native_review(review, invalid, 'invalid-supplement-'+str(index), inspect=inspect_quote)
            note = response['hookSpecificOutput']['additionalContext']
            if index == 0:
                self.assertIn('prepare-review', note)
        self.assertIn('report-evidence-gap', note)
        self.assertNotIn('next_command', note)
        blocked = self.f.view()
        self.assertEqual(blocked['next'], 'report-evidence-gap')
        self.assertEqual(blocked['evidence_gap']['reason'], 'review-format')
        # The paraphrase fails the row check and leaves BOTH original clauses unreviewed.
        self.assertEqual(blocked['evidence_gap']['questions'], ['C1', 'C2', 'R1'])
        self.assertEqual(len(blocked['evidence_gap']['attempts']), 2)
        self.assertNotIn('close', blocked.get('submissions', {}))
        command = [sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), 'status', '--project', str(root)]
        status = json.loads(subprocess.check_output(command, timeout=20))
        self.assertEqual(status['evidence_gap'], blocked['evidence_gap'])
        stopped = subprocess.run(shlex.split(review['prepare_command']), capture_output=True, text=True, timeout=20)
        self.assertNotEqual(stopped.returncode, 0)
        self.assertIn('missing independent answer for questions C1, C2, R1', stopped.stderr)
        self.assertEqual(len(list((state/'evidence/host').glob('attempt-*.json'))), 3)
        (root/'source.txt').write_text('changed source')
        self.f.execute(self.f.view(), 'verify')
        self.assertIn('prepare_command', self.f.view()['submissions']['close']['review'])

    def test_ordinary_probes_route_to_the_work_already_authorized(self):
        root, state = self.f.project, self.f.state
        self.begin_review_session('Write answer. Edit only answer. Verify with python3 check.py.')
        host = state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']

        def probe(name, **inputs):
            return self.native_hook('PreToolUse', tool_name=name, tool_input=inputs,
                                    transcript_path=session['review_transcript'], tool_use_id=uuid.uuid4().hex)

        docs = str(ROOT/'references/commands.md')
        self.assertIn('approved: PENDING', probe('Read', file_path=docs)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe('Read', file_path=docs), {})
        query = 'grep -n verify_current '+shlex.quote(docs)+' | head -60'
        self.assertIn('approved: PENDING', probe('Bash', command=query)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe('Bash', command=query), {})
        (root/'check_stage.py').write_text('raise SystemExit(1)\n')
        first_check = 'python3 check_stage.py eligibility'
        self.assertIn('approved: PENDING', probe('Bash', command=first_check)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe('Bash', command=first_check), {})
        self.author(dict(context=self.f.view()))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path='answer'),
                         transcript_path=session['review_transcript'], tool_use_id='saved', tool_response={})
        verify = self.f.view()['verify_current'].removesuffix(' --auto')
        for command in ("printf 'first' | python3 answer", "printf 'second' | python3 answer",
                        "python3 -c \"\nfrom pathlib import Path\nprint(Path('answer').read_text())\n\"",
                        "python3 - <<'PY'\nfrom pathlib import Path\nprint(Path('answer').read_text())\nPY"):
            hint = probe('Bash', command=command)['hookSpecificOutput']['permissionDecisionReason']
            self.assertIn(verify, hint)
            self.assertEqual(probe('Bash', command=command), {})
        tail = 'ls -la '+str(state)+' '+str(state)+'/* 2>/dev/null | head -60'
        hint = probe('Bash', command=tail)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(' show ', hint)
        self.assertEqual(probe('Bash', command=tail), {})
        path = str(Path(tempfile.gettempdir())/('supplementary-'+uuid.uuid4().hex+'.py'))
        hint = probe('Write', file_path=path, content='print(1)')['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(verify, hint)
        self.assertFalse(Path(path).exists())
        self.assertEqual(probe('Bash', command='python3 check.py'), {})
        wrapped = 'python3 check.py; echo "EXIT=$?"'
        advice = probe('Bash', command=wrapped)['hookSpecificOutput']['permissionDecisionReason']
        self.assertTrue(advice.splitlines()[-1] == 'python3 check.py')
        self.assertEqual(probe('Bash', command=wrapped), {})
        self.assertFalse((state/'evidence/verification-feedback.json').exists())

    def test_template_and_first_scratch_probe_use_only_a_literal_existing_check(self):
        (self.f.project/'sanity.py').write_text('raise SystemExit(0)\n')
        self.begin_review_session('Implement the request. Verify with python3 -BI sanity.py.')
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_use_id='probe',
                                    transcript_path=session['review_transcript'], tool_input=dict(command=command))
        self.assertEqual(probe('python3 -BI sanity.py'), {})
        scratch = 'which python3; python3 -V; python3 -c "print(1)"'
        self.assertEqual(probe(scratch+'; echo unrelated'), {})
        for command in ('ls .goal', scratch):
            hint = probe(command)['hookSpecificOutput']
            self.assertEqual(hint['permissionDecision'], 'deny')
            self.assertIn('check: `python3 -BI sanity.py`', hint['permissionDecisionReason'])
            self.assertEqual(probe(command), {})
        self.assertFalse((self.f.state/'goal.md').exists())

    def test_only_current_review_with_a_native_check_offers_gate_before_repeating(self):
        root, state = self.f.project, self.f.state
        check = 'python3 check.py'
        request = 'Deliver the exact word correct in answer. Verify with '+check+'.'
        (root/'check.py').write_text('from pathlib import Path\nraise SystemExit(0 if Path("answer").read_bytes()==b"correct" else 1)\n')
        self.begin_review_session(request)
        self.author(dict(context=self.f.view()), check=check)
        (state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        folder = state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        def event(kind, call, command, **extra):
            return self.native_hook(kind, tool_name='Bash', tool_input=dict(command=command),
                                    tool_use_id=call, transcript_path=prompt['native_transcript'], **extra)
        verify = self.f.view()['verify_current']
        event('PreToolUse', 'original', verify)
        output = subprocess.check_output(shlex.split(verify), text=True, timeout=20)
        event('PostToolUse', 'original', verify, tool_response=dict(stdout=output))
        review = self.f.view()['submissions']['close']['review']
        report = dict(coverage=[dict(requirement=request, criteria=['AC-1'], artifact='answer',
                        counterexample=None, verdict='PASS', observation='Read the exact word correct in answer.')])
        self.native_review(review, report, 'passed-review')
        def ready_command():
            view = json.loads(subprocess.check_output([sys.executable, '-I', SCRIPT, 'show', root], timeout=20))
            return view['submissions']['deliver']['ready_command']
        record = next(folder.glob('ordinary-process-*.json'))
        original = record.read_bytes()
        self.assertEqual(event('PreToolUse', 'other', check+' --extra'), {})
        ready = ready_command()
        advised = event('PreToolUse', 'duplicate', check)['hookSpecificOutput']
        self.assertEqual(advised['permissionDecision'], 'deny')
        self.assertIn(ready, advised['permissionDecisionReason'])
        self.assertEqual(original, record.read_bytes())
        self.assertEqual(ready_command(), ready)
        self.assertEqual(event('PreToolUse', 'retry', check), {})
        event('PostToolUseFailure', 'retry', check, tool_response=dict(exitCode=1))
        self.assertNotIn('deliver', self.f.view()['submissions'])

    def test_project_ledger_and_command_help_offer_the_template_once(self):
        self.begin_review_session('Implement the request.')
        ledger = str(self.f.project.resolve()/'.goal')
        listing = 'ls -la '+ledger+'; echo "---"; for f in '+ledger+'/*.md; do echo "== $f"; cat "$f"; done'
        help_cmd = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), 'help'])+' 2>&1 | head -60'
        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_use_id='query', tool_input=dict(command=command))
        for command in (listing.replace('cat "$f"', 'rm "$f"'), listing.replace('/*.md', '/../*.md'),
                        help_cmd+'; echo extra'):
            self.assertEqual(probe(command), {})
        denied = probe(help_cmd.replace(' help ', ' clear '))['hookSpecificOutput']
        self.assertEqual(denied['permissionDecision'], 'deny')
        self.assertIn('user management prompt', denied['permissionDecisionReason'])
        for cmd in (listing, help_cmd):
            guidance = probe(cmd)['hookSpecificOutput']
            self.assertEqual(guidance['permissionDecision'], 'deny')
            self.assertIn('approved: PENDING', guidance['permissionDecisionReason'])
            self.assertEqual(probe(cmd), {})

    def test_inventory_and_pack_offer_draft_without_permission_or_external_execution(self):
        (self.f.project/'check.py').write_text('pass')
        self.begin_review_session('Deliver answer. Verify with python3 check.py.')
        folder = self.f.state/'evidence/host'
        native = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']['native_transcript']
        def probe(tool, args, transcript=native):
            return self.native_hook('PreToolUse', tool_name=tool, tool_input=args,
                                    transcript_path=transcript, tool_use_id=uuid.uuid4().hex)
        command = 'node --version; ls /opt/example/modules 2>/dev/null | head -5; ls /opt/lib/ | head -20'
        for tool, args in [('Bash', dict(command=command)),
                           ('Read', dict(file_path=str(ROOT/'references/packs/instrument.md')))]:
            self.assertEqual(probe(tool, args, 'other'), {})
            decision = probe(tool, args)['hookSpecificOutput']
            self.assertEqual(decision['permissionDecision'], 'deny')
            self.assertIn('approved: PENDING', decision['permissionDecisionReason'])
            self.assertEqual(probe(tool, args), {})
        self.assertFalse((self.f.state/'evidence/verification-feedback.json').exists())

    def test_verified_phase_routes_duplicate_and_extra_sample_to_review_once(self):
        root, state = self.f.project, self.f.state
        check = 'python3 check.py recovery'
        self.begin_review_session('Deliver answer. Verify the saved result.')
        self.author(dict(context=self.f.view()), check=check)
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        folder = state/'evidence/host'
        native = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']['native_transcript']
        def event(kind, command, call, **extra):
            return self.native_hook(kind, tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native, tool_use_id=call, **extra)
        self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path='answer'),
                         transcript_path=native, tool_use_id='save', tool_response={})
        sample = "printf '%s' example | python3 answer"
        def scratch(call):
            return self.native_hook('PreToolUse', tool_name='Write', tool_use_id=call, transcript_path=native,
                                    tool_input=dict(file_path=probe_path, content='print(1)'))
        probe_path = str(Path(tempfile.gettempdir())/(uuid.uuid4().hex+'.py'))
        self.assertIn('verify', scratch('early-file')['hookSpecificOutput']['permissionDecisionReason'])
        self.assertIn('verify', event('PreToolUse', sample, 'early')['hookSpecificOutput']['permissionDecisionReason'])
        (state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        verify = self.f.view()['verify_current']
        event('PreToolUse', verify, 'orig')
        output = subprocess.check_output(shlex.split(verify), text=True, timeout=20)
        event('PostToolUse', verify, 'orig', tool_response=dict(stdout=output))
        def current_review():
            view = json.loads(subprocess.check_output([sys.executable, '-I', SCRIPT, 'show', root], timeout=20))
            return view['submissions']['close']['review']['prepare_command']

        self.assertIn(current_review(), scratch('late-file')['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(scratch('file-retry'), {})
        self.assertFalse(Path(probe_path).exists())
        for idx, cmd in enumerate((check, sample)):
            review = current_review()
            hint = event('PreToolUse', cmd, 'again'+str(idx))['hookSpecificOutput']
            self.assertEqual(hint['permissionDecision'], 'deny')
            self.assertIn(review, hint['permissionDecisionReason'])
            self.assertEqual(current_review(), review)
            self.assertEqual(event('PreToolUse', cmd, 'retry'+str(idx)), {})

    def test_exact_absolute_checker_must_be_inside_the_bound_project(self):
        root, state = self.f.project.resolve(), self.f.state
        self.begin_review_session('Deliver answer. Verify eligibility on the saved version.')
        folder = state/'evidence/host'
        native = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']['native_transcript']
        cmd = 'python3 '+str(root/'check.py')+' eligibility'
        self.author(dict(context=self.f.view()), check=cmd)
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)

        def probe(command):
            return self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command),
                                    transcript_path=native, tool_use_id=uuid.uuid4().hex)
        self.assertEqual(probe('python3 check.py eligibility'), {})
        self.assertEqual(probe(cmd+' && echo done'), {})
        self.assertEqual(probe(cmd.replace(str(root), str(root.parent))), {})
        checker = root/'check.py'
        actual = root/'actual.py'
        checker.rename(actual)
        checker.symlink_to(actual)
        self.assertEqual(probe(cmd), {})
        checker.unlink()
        actual.rename(checker)
        hint = probe(cmd)['hookSpecificOutput']
        self.assertIn(self.f.view()['verify_current'].removesuffix(' --auto'), hint['permissionDecisionReason'])
        self.assertEqual(probe(cmd), {})

    def test_package_search_during_setup_and_model_authored_project_check(self):
        self.begin_review_session('Deliver answer. Verify the result before reporting it.')
        folder = self.f.state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        native = prompt['native_transcript']
        def probe(tool, arguments, transcript=native):
            return self.native_hook('PreToolUse', tool_name=tool, tool_input=arguments,
                                    transcript_path=transcript, tool_use_id=uuid.uuid4().hex)
        lookup = dict(path=str(ROOT), pattern='verify_current')
        self.assertEqual(probe('Grep', dict(lookup, path=str(self.f.project))), {})
        self.assertEqual(probe('Grep', lookup, 'different'), {})
        self.assertIn('approved: PENDING', probe('Grep', lookup)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe('Grep', lookup), {})
        command = dict(command='python3 check.py eligibility')
        self.author(dict(context=self.f.view()), check=command['command'])
        self.assertEqual(probe('Bash', command), {})
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.assertEqual(probe('Bash', command, 'other'), {})
        self.assertEqual(probe('Bash', dict(command, run_in_background=True)), {})
        self.assertEqual(probe('Bash', dict(command='python3 check.py')), {})
        hint = probe('Bash', command)['hookSpecificOutput']
        self.assertEqual(hint['permissionDecision'], 'deny')
        self.assertIn(self.f.view()['verify_current'].removesuffix(' --auto'), hint['permissionDecisionReason'])
        self.assertFalse((self.f.state/'evidence/verification-feedback.json').exists())
        self.assertEqual(probe('Bash', command), {})
        alias = dict(command='python3 ./check.py eligibility')
        self.assertIn(self.f.view()['verify_current'].removesuffix(' --auto'),
                      probe('Bash', alias)['hookSpecificOutput']['permissionDecisionReason'])
        self.assertEqual(probe('Bash', alias), {})
        self.assertEqual(probe('Bash', dict(command='python3 ./check.py other')), {})

    def test_changed_process_evidence_retires_only_an_unlaunched_review(self):
        self.begin_review_session('Write answer. Run python3 check.py.')
        self.author(dict(context=self.f.view()))
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        subprocess.run(shlex.split(self.f.view()['verify_current']), check=True, capture_output=True)
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        def dispatch(ticket, call):
            return self.native_hook('PreToolUse', tool_name='Agent', tool_use_id=call,
                                    tool_input=dict(prompt=ticket['header'], subagent_type=ticket['role']))
        def attempt(ticket):
            return json.loads((host/('attempt-'+ticket['ticket'].split(':')[0]+'.json')).read_text())['payload']
        def observed(command, call):
            event = dict(tool_name='Bash', tool_input=dict(command=command), tool_use_id=call,
                         transcript_path=session['review_transcript'])
            self.native_hook('PreToolUse', **event)
            result = subprocess.run(shlex.split(command), cwd=self.f.project, capture_output=True, check=True)
            self.native_hook('PostToolUse', **event, tool_response=dict(exitCode=result.returncode))
        command = self.f.view()['submissions']['close']['review']['prepare_command']
        first = json.loads(subprocess.check_output(shlex.split(command)))
        observed('python3 check.py', 'direct-return')
        denied = dispatch(first, 'lost')['hookSpecificOutput']
        self.assertEqual(denied['permissionDecision'], 'deny')
        self.assertEqual(attempt(first)['cancellation_basis'], 'review-never-dispatched')
        self.assertIsNone(attempt(first)['call_id'])
        command = denied['permissionDecisionReason'].splitlines()[-1]
        fresh = json.loads(subprocess.check_output(shlex.split(command)))
        self.assertNotEqual(fresh['ticket'], first['ticket'])
        self.assertIn('updatedInput', dispatch(fresh, 'current')['hookSpecificOutput'])
        self.native_hook('PostToolUse', tool_name='Write', tool_use_id='later-write', tool_response={},
                         transcript_path=session['review_transcript'], tool_input=dict(file_path='answer'))
        dispatch(fresh, 'current')
        self.assertEqual(attempt(fresh)['outcome'], 'running')
        self.assertEqual(attempt(fresh)['call_id'], 'current')
        self.native_hook('PreToolUse', tool_name='Bash', tool_use_id='ready', agent_id='reviewer',
                         tool_input=dict(command=fresh['ready_command']))
        ready = json.loads(subprocess.check_output(shlex.split(fresh['ready_command'])))
        evidence = json.loads((self.f.project/ready['dispatch_evidence']).read_text())['payload']
        self.assertEqual((evidence['reviewer'], evidence['call_id']), ('reviewer', 'current'))
        self.assertTrue(ready['stale'])
        self.assertFalse(set(ready) & {'project_texts','frozen_process','assignment'})
        self.assertNotIn('review_result', attempt(fresh))

    def test_requested_frozen_checker_is_reviewable_without_opening_the_ledger(self):
        from scripts import goal_host as host
        root, state = self.f.project.resolve(), self.f.state.resolve()
        name = '.goal/checks/accept.py'
        request = f'Deliver correct in answer. Include the reusable check python3 -I {name}.'
        self.begin_review_session(request)
        self.author(dict(context=self.f.view()), check='python3 -I '+name)
        check = root/name
        check.parent.mkdir(exist_ok=True)
        body = (root/'check.py').read_text()
        check.write_text(body)
        (check.parent/'other.py').write_text('private')
        (state/'work-plan.md').write_text('- [x] T1 public report | owner=controller | files=answer\n')
        stamped = self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        report = dict(coverage=[dict(requirement=request, criteria=['AC-1'], verdict='PASS',
            artifact=name, observation='The script checks the exact answer bytes.', counterexample=None)])
        def inspect(ticket, receipt):
            self.assertEqual(receipt['project_texts'].get(name),
                             dict(sha256=sha256(body.encode()).hexdigest(), text=body))
            self.assertNotIn('other.py', json.dumps(receipt))
            folder = state/'evidence/host'
            _, row = host.get(folder,ticket['ticket'])
            self.assertEqual(row['review_versions'][name], row['sources_shown'][name])
            self.assertIn('project_texts', receipt['instructions'])
            self.assertIn(name, receipt['instructions'])
            self.assertFalse(host.reviewer_path(root, row, check))
            result = self.native_hook('PreToolUse', tool_name='Read', tool_input=dict(file_path=str(check)),
                                      tool_use_id='reread-check', agent_id=row['agent_id'])
            denial = result['hookSpecificOutput']
            self.assertEqual(denial['permissionDecision'], 'deny')
            self.assertIn('project_texts', denial['permissionDecisionReason'])
            self.assertTrue(host.shown_sources_current(root, row, row['sources_shown']))
            for changed in ('Deliver answer.', 'Deliver answer and inspect .goal/checks/other.py.',
                            'Do not use ../.goal/checks/accept.py'):
                other = dict(row, review=dict(row['review'], request=changed))
                self.assertNotIn(name, host.review_sources(root,other))
            check.write_text(body+'# new version\n')
            self.assertFalse(host.shown_sources_current(root, row, row['sources_shown']))
            self.assertNotIn(name, host.review_sources(root,row))
            check.write_text(body)
        self.native_review(review, report, 'checker-review', inspect=inspect)

    def test_unconfirmed_failing_extension_cannot_silently_join_a_supplied_checker(self):
        root, state = self.f.project, self.f.state
        (root/'answer').write_text('wrong')
        (root/'check.py').write_text('from pathlib import Path\nraise SystemExit(0 if Path("answer").read_bytes()==b"correct" else 1)\n')
        self.begin_review_session('Correct answer. Verify with python3 check.py. Automatic approval is authorized.')
        self.author(dict(context=self.f.view()))
        (root/'answer').write_text('wrong')
        path = state/'goal.md'
        extra = "- AC-2 | Additional assertion | check: `python3 -BI -c 'assert open(\"answer\").read()==\"other\"'` | expected: exit=0"
        path.write_text(path.read_text().replace('\n\n## Approval', '\n'+extra+'\n\n## Approval'))
        draft = path.read_bytes()
        refused = self.stamp(self.f.view())
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('AC-2', refused.stderr)
        self.assertIn('initial: fail', refused.stderr)
        self.assertEqual(path.read_bytes(), draft)
        self.assertNotIn('If stamp exits successfully', refused.stdout)
        calibrated = extra.replace('other','correct').replace('| check:', '| initial: fail | check:')
        path.write_text(path.read_text().replace(extra, calibrated))
        approved = self.stamp(self.f.view())
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertIn(calibrated, path.read_text())
        self.assertIn('python3 check.py', path.read_text())

    def test_missing_second_obligation_requires_its_own_evidence_before_delivery(self):
        from scripts import goal_host as host, goal_quality as quality
        product = 'Deliver correct in answer.'
        protect = 'Preserve the labels in slots.csv.'
        (self.f.project/'slots.csv').write_text('labels\n')
        self.begin_review_session(product+' '+protect)
        self.author(dict(context=self.f.view()))
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer, slots.csv\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        first = dict(requirement=product, criteria=['AC-1'], verdict='PASS', artifact='answer',
                     observation='Contains correct.', counterexample=None)
        self.native_review(review, dict(coverage=[first]), 'partial')
        attempt, = host.attempts(self.f.state/'evidence/host')
        scope = attempt['review']
        self.assertIn('Copy each complete passage', scope['brief'])
        self.assertIn(product+'\n'+protect, scope['brief'])
        def status():
            return quality.coverage_status(self.f.project, scope['contract'], scope['artifact'], scope['iteration'])
        self.assertEqual(status()['status'], 'pending')
        self.assertNotIn('review_phrases', scope)
        self.assertNotIn('ready_command', self.f.view()['submissions'].get('deliver', {}))
        self.assertEqual(quality.supplement_items(scope, dict(coverage=[first])), {'C2':dict(requirement=protect)})
        with self.assertRaisesRegex(quality.QualityError, 'missing original wording'):
            quality.coverage_rows(self.f.project, scope, [first])
        second = dict(first, requirement=protect, criteria=[], artifact='slots.csv', observation='The labels are intact.')
        mapping = quality.coverage_rows(self.f.project, scope, [first, second])
        self.assertEqual([r['obligations'] for r in mapping], [[item['ref']] for item in scope['obligations']])
        revision = self.f.view()
        self.assertEqual(revision['execution_route']['target'], scope['obligations'][1]['ref'])
        self.native_review(revision['submissions']['close']['review'], dict(answers=dict(C2=second)), 'remaining')
        self.assertEqual(status()['status'], 'passed')
        approved = self.f.view()
        self.assertEqual(approved['binding']['contract'], revision['binding']['contract'])
        self.assertEqual(approved['iteration_budget'], revision['iteration_budget'])
        self.assertEqual(approved['execution_route']['action'], 'submit')
        result = subprocess.run(shlex.split(approved['submissions']['deliver']['ready_command']),
                                capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout.splitlines()[-1])['completion_verified'])

    def test_explicit_work_plan_has_citable_assignments_that_expire_on_reassignment(self):
        from scripts import goal_host as host, goal_quality as quality
        root, state = self.f.project, self.f.state
        product = 'Deliver correct in answer and preserve slots.csv.'
        instruction = 'Cover both files together in the work plan.'
        (root/'slots.csv').write_text('initial\n')
        self.begin_review_session(product+' '+instruction)
        self.author(dict(context=self.f.view()))
        plan = state/'work-plan.md'
        original = '- [x] T1 PRIVATE_COMMENT | owner=PRIVATE_OWNER | files=answer, slots.csv\n'
        plan.write_text(original)
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        report = dict(coverage=[dict(requirement=product, criteria=['AC-1'], verdict='PASS',
                                     artifact='answer', observation='Contains correct.', counterexample=None)])
        def inspect(ticket, receipt):
            self.assertIn('dispatch', receipt.get('review_evidence', {}), 'missing work plan dispatch evidence')
            source = receipt['review_evidence']['dispatch']
            doc = json.loads(source['text'])['payload']
            self.assertIn('plan_files', doc, 'missing work plan dispatch evidence')
            self.assertEqual(doc['plan_files'], [dict(task='T1', files=['answer','slots.csv'])])
            self.assertEqual((root/source['artifact']).read_text(), source['text'])
            self.assertNotIn('PRIVATE_', source['text'])
            self.assertNotIn('[x]', source['text'])
            self.assertIn('plan_files', receipt['instructions'])
            self.assertFalse(host.reviewer_path(root, dict(id=doc['ticket']), plan))
            report['coverage'].append(dict(requirement=instruction, criteria=[], verdict='PASS',
                                           artifact=source['artifact'], counterexample=None,
                                           observation='T1 lists both files on the frozen dispatch.'))
        self.native_review(review, report, 'plan-inspection', inspect=inspect)
        attempt, = host.attempts(state/'evidence/host')
        scope = attempt['review']
        def coverage():
            return quality.coverage_status(root, scope['contract'], scope['artifact'], scope['iteration'])['status']
        self.assertEqual(coverage(), 'passed')
        plan.write_text(original.replace('PRIVATE_COMMENT', 'rewritten'))
        self.assertEqual(coverage(), 'passed')
        plan.write_text('- [x] T1 one | files=answer\n- [x] T2 two | files=slots.csv\n')
        self.assertEqual(coverage(), 'pending')
        with self.assertRaisesRegex(ValueError, 'work plan'):
            host.validate_review_inputs(root, attempt)

    def test_ordinary_map_survives_host_callbacks_and_orders_work_before_review(self):
        root = self.f.project.resolve()
        (root/'input.tsv').write_text('expected\tcorrect\n')
        request = 'Use input.tsv to deliver correct in answer. Automatic approval authorized.'
        self.begin_review_session(request)
        host = self.f.state/'evidence/host'
        session = json.loads(next(host.glob('session-*.json')).read_text())['payload']
        def event(kind, cmd, call='probe', **kwargs):
            return self.native_hook(kind, tool_name='Bash', tool_input=dict(command=cmd),
                                    transcript_path=session['review_transcript'], tool_use_id=call, **kwargs)

        probe = 'shasum -a 256 input.tsv'
        self.assertEqual(event('PreToolUse', probe+'; echo done'), {})
        initial = (root/'input.tsv').read_bytes()
        (root/'input.tsv').write_text('changed')
        self.assertEqual(event('PreToolUse', probe), {})
        (root/'input.tsv').write_bytes(initial)
        self.author(dict(context=self.f.view()), check='python3 -BI -c "assert 1"')
        action = event('PreToolUse', probe)['hookSpecificOutput']
        self.assertEqual(action['permissionDecision'], 'deny')
        self.assertIn(sha256(initial).hexdigest(), action['permissionDecisionReason'])
        self.assertEqual(event('PreToolUse', probe), {})
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        verify = self.f.view()['verify_current']
        inline = 'python3 -BI -c "assert 1"'
        actual = event('PreToolUse', inline)['hookSpecificOutput']
        self.assertIn(verify.removesuffix(' --auto'), actual['permissionDecisionReason'])
        self.assertEqual(event('PreToolUse', inline), {})

        def run_check(call):
            self.assertEqual(event('PreToolUse', verify, call), {})
            output = subprocess.check_output(shlex.split(verify), text=True)
            event('PostToolUse', verify, call, tool_response=dict(stdout=output))
            return json.loads(output.split('CONTEXT: FEEDBACK ')[1])
        feedback = run_check('before-tick')
        self.assertEqual(feedback['next'], 'finish-work-plan')
        self.assertIn('mandatory runtime checks', feedback['evidence_policy'])
        self.assertNotIn('next_command', feedback)
        self.assertNotIn('submit', feedback)
        plan = self.f.state/'work-plan.md'
        plan.write_text(plan.read_text().replace('[ ]', '[x]'))
        feedback = run_check('after-tick')
        prepare = feedback['submit']['review']['prepare_command']
        self.assertEqual(feedback['next_command'], prepare)
        self.assertEqual(event('PreToolUse', prepare, 'dispatch'), {})
        result = subprocess.run(shlex.split(prepare), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        attempt = json.loads(next(host.glob('attempt-*.json')).read_text())['payload']
        self.assertNotIn('plan_files', attempt['review'])
        frozen = (root/attempt['review_history']).read_text()
        self.assertIn('original-check', frozen)
        self.assertIn('after-tick', frozen)

    def test_partial_authoring_returns_the_other_file_in_either_save_order(self):
        self.begin_review_session('Deliver the exact word correct in answer.')
        initial = self.f.view()
        self.author(dict(context=initial))
        contract = self.f.state/'goal.md'
        plan = self.f.state/'work-plan.md'
        authored = contract.read_text()

        def saved(path):
            reply = self.native_hook('PostToolUse', tool_name='Write', tool_input=dict(file_path=str(path)))
            return reply['hookSpecificOutput']['additionalContext']

        contract.unlink()
        first = saved(plan)
        self.assertIn(str(contract), first)
        self.assertIn(initial['author_contract']['template'], first)
        plan.write_text('')
        contract.write_text(authored)
        second = saved(contract)
        self.assertIn(str(plan), second)
        self.assertIn(initial['author_contract']['task_line'], second)
        self.assertNotIn('goal_context.py submit', first+second)

    def test_repeated_unavailable_review_routes_to_current_evidence_without_dispatch(self):
        requirement = 'Record the initial version before editing the answer.'
        self.begin_review_session(requirement)
        self.author(dict(context=self.f.view()))
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        observation = dict(requirement=requirement, criteria=[], artifact=None, verdict='UNVERIFIABLE',
                           observation='Initial version was not recorded.', counterexample=None)
        self.native_review(review, dict(coverage=[observation]), 'missing-evidence')
        view = self.f.view()
        self.assertEqual(view['next'], 'resolve-original-request-evidence')
        self.assertNotIn('prepare_command', view['submissions']['close']['review'])
        host = self.f.state/'evidence/host'
        tickets = {path.name: path.read_bytes() for path in host.glob('attempt-*.json')}
        self.assertTrue(tickets)
        attempts = []
        for _ in range(2):
            denied = subprocess.run(shlex.split(review['prepare_command']), capture_output=True, text=True)
            self.assertEqual(denied.returncode, 4)
            attempts.append(denied.stdout + denied.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in host.glob('attempt-*.json')}, tickets)
        self.assertEqual(self.f.view()['next'], view['next'])
        for message in attempts:
            self.assertIn('no current independent review to dispatch', message)
            self.assertNotIn('prepare-review', message)
            self.assertNotIn('submit ', message)
            self.assertIn('collect the missing original evidence', message,
                          'unavailable review lost the current recovery instruction')

    def test_original_request_can_block_an_all_green_contract_and_route_to_repair(self):
        requirement = 'Keep the caller’s nonempty string ID exactly as supplied.'
        self.begin_review_session(requirement)
        self.author(dict(context=self.f.view()))
        (self.f.state/'work-plan.md').write_text('- [x] T1 keep IDs | owner=controller | files=events.py\n')
        events = self.f.project/'events.py'
        events.write_text('def keep(i):\n    return i if isinstance(i, str) and i.strip() else None\n')
        (self.f.project/'check.py').write_text('from events import keep\nassert keep("A") == "A"\n')
        stamped = self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)

        first = self.f.execute(self.f.view(), 'verify')
        self.assertIn('GATE: VERIFY AC-1|PASS', first.stdout)
        view = self.f.view()
        self.assertEqual(view['next'], 'review-remaining-criteria-and-close')
        review = view['submissions']['close']['review']
        judge = dict(progress='yes', exit_signal='yes', adversarial='clear', adversarial_note='Checked existing case A.')

        def submit():
            close = self.f.view()['submissions']['close']
            return subprocess.run(shlex.split(close['command']), input=json.dumps(judge), capture_output=True,
                                  text=True, timeout=30)

        premature = submit()
        self.assertNotEqual(premature.returncode, 0, premature.stdout)
        self.assertIn('original-request-review', premature.stderr)
        observations = dict(requirement=requirement.replace('’', "'")+' (including IDs made of spaces)',
                            criteria=[], artifact='events.py', verdict='PASS',
                            counterexample=dict(subject='Keep the literal ID " ".', expected=' ', actual=None),
                            observation='Input " " is nonempty. Expected " ", observed None in the strip() branch.')
        redundant = dict(observations, counterexample=None,
                         observation='The ID A is returned unchanged.')
        captured = self.native_review(review, dict(coverage=[redundant, observations], notes='Common cases pass.'), 'review-bad-ids')
        handoff = json.loads(captured['hookSpecificOutput']['additionalContext'].removeprefix('CONTEXT: REVIEW '))
        self.assertNotIn('next_command', handoff)
        self.assertEqual(handoff['review']['coverage']['observations'][0]['counterexample'], observations['counterexample'])
        self.assertIn('verify', shlex.split(handoff['verify_after_repair']))
        blocked = self.f.view()
        self.assertEqual(blocked['next'], 'repair-original-request')
        self.assertIn('strip()', json.dumps(blocked['submissions']['close']['review']['coverage']))
        self.assertEqual(blocked['submissions']['close']['review']['coverage']['observations'][0]['requirement'], requirement)
        self.assertNotEqual(submit().returncode, 0)

        events.write_text('def keep(i):\n    return i if isinstance(i, str) and i else None\n')
        self.f.execute(self.f.view(), 'verify')
        fresh = self.f.view()
        self.assertEqual(fresh['next'], 'review-remaining-criteria-and-close')
        repaired = dict(observations, counterexample=None,
                        observation='The nonempty literal " " is returned unchanged.')
        def inspect_revision(ticket, receipt):
            from scripts import goal_host
            from devtools.autonomy import episodes

            identity = ticket['ticket'].split(':')[0]
            saved = goal_host.load(self.f.state/'evidence/host'/('attempt-'+identity+'.json'))
            self.assertEqual(saved['review_kind'], 'revision')
            canonical = goal_host.response(saved)
            self.assertEqual(ticket, canonical)
            self.assertIn('counterexample=null', receipt['instructions'])
            # Older invitations were printed before persistence sorted the keys.
            prior = {k: saved['revision_questions'][k] for k in ('receipt','changed','obligations')}
            legacy = goal_host.response(dict(saved, revision_questions=prior))
            self.assertNotEqual(legacy['prompt'], canonical['prompt'])
            self.assertTrue(episodes.legacy_revision_invitation(saved, legacy))
            for change in (dict(prompt=legacy['prompt']+' '), dict(ready_command='skip'),
                           dict(prompt=legacy['prompt'].replace(prior['receipt'], 'changed')),
                           dict(prompt=legacy['prompt'].replace('events.py', 'other.py'))):
                self.assertFalse(episodes.legacy_revision_invitation(saved, dict(legacy, **change)))
            self.assertFalse(episodes.legacy_revision_invitation(dict(saved, review_kind='initial'), legacy))

        self.native_review(fresh['submissions']['close']['review'], dict(coverage=[repaired]), 'review-good-ids',
                           inspect=inspect_revision)
        result = submit()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('"completion_verified": true', result.stdout)
        self.assertEqual(subprocess.check_output([sys.executable, '-B', '-c',
            'from events import keep; print(repr(keep("\tA ")))'], cwd=self.f.project, text=True), "'\\tA '\n")

    def test_ordinary_process_evidence_survives_iteration_and_reopens_on_new_facts(self):
        root, state = self.f.project, self.f.state
        (root/'source.csv').write_bytes(b'original')
        requirement = 'Inspect the first stage before writing the second.'
        self.begin_review_session('Use source.csv and draft.txt. Run `python3 check.py` then run '
                                  '`python3 check.py second`. '+requirement)
        folder = state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        def event(kind, name, call, inputs, **fields):
            extra = dict(transcript_path=prompt['native_transcript'], **fields)
            return self.native_hook(kind, tool_name=name, tool_input=inputs, tool_use_id=call, **extra)
        def check(call, cmd, **extra):
            inputs = dict(command=cmd)
            event('PreToolUse', 'Bash', call, inputs, **extra)
            event('PostToolUse', 'Bash', call, inputs, tool_response={'stdout': 'sensitive business text'}, **extra)
        def process():
            return json.loads(next(folder.glob('ordinary-process-*.json')).read_text())['payload']

        check('stage-a', 'python3 check.py')  # Before stamping, with only the original request available.
        check('stage-a', 'python3 check.py')  # replayed callback pair
        check('worker-check', 'python3 check.py', agent_id='worker')
        check('extra-command', 'python3 check.py && echo unrelated')
        event('PostToolUse', 'Bash', 'unpaired', dict(command='python3 check.py'), tool_response={})
        (root/'draft.txt').write_text('first')
        event('PostToolUse', 'Write', 'save-draft', dict(file_path='draft.txt'), tool_response={'success': True})
        self.author(dict(context=self.f.view()))
        (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        ticket = json.loads(subprocess.check_output(shlex.split(review['prepare_command'])))
        path = folder/('attempt-'+ticket['ticket'].split(':')[0]+'.json')
        attempt = json.loads(path.read_text())['payload']
        frozen = root/attempt['review_history']
        self.assertIn(str(frozen), ticket['prompt'])
        self.assertIn('An unrecorded event may still have occurred', ticket['prompt'])
        raw = frozen.read_bytes()
        self.assertIn(sha256(raw).hexdigest(), frozen.name)
        binding, stage, write = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(binding['initial_files']['source.csv'], sha256(b'original').hexdigest())
        self.assertEqual(stage['before']['draft.txt'], 'missing')
        self.assertEqual(stage['after']['draft.txt'], 'missing')
        self.assertEqual(write['path'], 'draft.txt')
        self.assertLessEqual(stage['at'], write['at'])
        self.assertNotIn(b'sensitive business text', raw)

        observation = dict(requirement=requirement, criteria=[], verdict='UNVERIFIABLE',
                           artifact=attempt['review_history'], observation='Second stage receipt is missing.',
                           counterexample=None)
        journal = state/'evidence/reviewed-progress.txt'
        journal.write_text('First check returned.\n')
        passed = dict(observation, requirement='Use source.csv and draft.txt.', verdict='PASS',
                      artifact=journal.relative_to(root).as_posix(), observation='First pair observed.')
        commands = dict(observation, requirement='Run `python3 check.py` then run `python3 check.py second`.')
        self.native_review(review, dict(coverage=[passed, commands, observation]), 'review-first-stage')
        journal.write_text('First check returned.\nDuplicate observation.\n')
        view = self.f.view()
        self.assertEqual(view['next'], 'resolve-original-request-evidence')
        self.assertNotIn('prepare_command', view['submissions']['close']['review'])
        spec = importlib.util.spec_from_file_location('test_quality', ROOT/'scripts/goal_quality.py')
        quality = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(quality)
        scope = attempt['review']
        def coverage(iteration):
            return quality.coverage_status(root, scope['contract'], scope['artifact'], iteration)['status']
        self.assertEqual(coverage(scope['iteration']+1), 'unverifiable')
        check('stage-b', 'python3 check.py second')
        fresh = self.f.view()['submissions']['close']['review']
        self.assertEqual(fresh['artifact'], review['artifact'])
        self.assertIn('prepare_command', fresh)
        next_ticket = json.loads(subprocess.check_output(shlex.split(fresh['prepare_command'])))
        self.assertNotEqual(ticket['ticket'], next_ticket['ticket'])
        self.assertEqual(frozen.read_bytes(), raw)
        basis = process()['basis']
        check('repeat-b', 'python3 check.py second')
        self.assertEqual(process()['basis'], basis)
        second = json.loads((folder/('attempt-'+next_ticket['ticket'].split(':')[0]+'.json')).read_text())['payload']
        self.native_review(fresh, dict(coverage=[passed, dict(commands, artifact=second['review_history']),
                           dict(observation, artifact=second['review_history'])]), 'same-gap')
        check('third-b', 'python3 check.py second')
        self.assertEqual(coverage(scope['iteration']), 'unverifiable')
        self.assertEqual(coverage(scope['iteration']+1), 'unverifiable')

    def test_default_controller_requires_the_initial_checkpoint_before_suggesting_an_edit(self):
        root, state = self.f.project, self.f.state
        task = 'Repair notice.md. Run python3 check.py before editing and again after the repair.'
        (root/'notice.md').write_text('old')
        (root/'check.py').write_text('assert open("notice.md").read()=="new"\n')
        self.begin_review_session(task)
        author = self.f.view()['author_contract']
        self.assertIn('verify_current', author['first_step'])
        template = author['template']
        (state/'goal.md').write_text(template.replace('<outcome>', task).replace(
            '<yes/no statement>', 'Notice is current').replace('<command>', 'python3 check.py'))
        (state/'work-plan.md').write_text('- [ ] T1 notice | owner=controller | files=notice.md\n')
        contract = (state/'goal.md').read_text()
        (state/'goal.md').write_text(contract.replace('`python3 check.py`', '`true`'))
        missing = self.stamp(self.f.view())
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('python3 check.py', missing.stderr)
        self.assertNotIn('GATE: VERIFY', missing.stdout)
        self.assertIn('approved: PENDING', (state/'goal.md').read_text())
        (state/'goal.md').write_text(contract)
        draft = self.f.view()
        result = self.stamp(draft)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        stamped = self.f.view()
        self.assertEqual(stamped['next'], 'verify-initial-checkpoint')
        self.assertEqual(stamped['objective_view']['action'], 'verify')
        self.assertNotIn('Repair open items', result.stdout)
        self.assertIn('before editing', result.stdout)
        self.assertIn(stamped['verify_current'], result.stdout)
        self.assertNotIn('close', stamped['submissions'])
        after = self.native_hook('PostToolUse', tool_name='Bash', tool_use_id='stamp',
                                 tool_input=dict(command=draft['submissions']['stamp']['command']))
        hint = after['hookSpecificOutput']['additionalContext']
        self.assertIn('before editing', hint)
        self.assertNotIn('Finish the planned work', hint)
        self.assertEqual(hint.splitlines()[-1], stamped['verify_current'])
        self.f.execute(stamped, 'verify', expected=2)
        repair = self.f.view()
        self.assertEqual(repair['next'], 'repair-open-check')
        allowed = self.native_hook('PreToolUse', tool_name='Edit', tool_use_id='revise',
                                   tool_input=dict(file_path=str(root/'notice.md')))
        self.assertNotEqual(allowed.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny')
        (root/'notice.md').write_text('new')
        self.native_hook('PostToolUse',tool_name='Edit',tool_use_id='revise',tool_response={},
                         tool_input=dict(file_path=str(root/'notice.md')))
        self.f.execute(self.f.view(), 'verify')
        self.assertNotEqual(self.f.view()['next'], 'verify-initial-checkpoint')

    def test_witnessed_original_failure_does_not_request_another_pre_edit_checkpoint(self):
        root, state = self.f.project, self.f.state
        task = 'Repair notice.md. Run python3 check.py before editing and after the repair.'
        (root/'notice.md').write_text('old')
        (root/'check.py').write_text('assert open("notice.md").read()=="new"\n')
        self.begin_review_session(task)
        prompt = json.loads(next((state/'evidence/host').glob('prompt-*.json')).read_text())['payload']
        fields = dict(tool_name='Bash', tool_input=dict(command='python3 check.py'), tool_use_id='check',
                      transcript_path=prompt['native_transcript'])
        self.native_hook('PreToolUse', **fields)
        self.native_hook('PostToolUseFailure', error='Exit code 1\nAssertionError', **fields)
        template = self.f.view()['author_contract']['template']
        (state/'goal.md').write_text(template.replace('<outcome>', task).replace(
            '<yes/no statement>', 'Notice is current').replace('<command>', 'python3 check.py'))
        (state/'work-plan.md').write_text('- [ ] T1 notice | owner=controller | files=notice.md\n')
        draft = self.f.view()
        self.assertNotIn('initial_checkpoint', draft['submissions']['stamp'])
        result = self.stamp(draft)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.f.view()['next'], 'implement-or-dispatch')

    def test_preservation_proof_binds_named_lines_and_native_failure_without_return_text(self):
        root, state = self.f.project, self.f.state
        (root/'api.txt').write_text('identifier A\nprivate row\n')
        (root/'other.txt').write_text('not authorized as evidence')
        self.begin_review_session('Use api.txt. Preserve the identifier. Run python3 check.py before editing and after the change.')
        folder = state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        for call, error in [('bad', 'Exit code 1\nprivate failure output'), ('unknown','Interrupted. Exit code 1')]:
            fields = dict(tool_name='Bash', tool_input=dict(command='python3 check.py'), tool_use_id=call,
                          transcript_path=prompt['native_transcript'])
            self.native_hook('PreToolUse', **fields)
            self.native_hook('PostToolUseFailure', error=error, **fields)
        (root/'api.txt').write_text('identifier A\nnew row\n')
        self.author(dict(context=self.f.view()))
        (state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        ticket = json.loads(subprocess.check_output(shlex.split(review['prepare_command'])))
        attempt = json.loads((folder/('attempt-'+ticket['ticket'].split(':')[0]+'.json')).read_text())['payload']
        frozen = (root/attempt['review_history']).read_text()
        binding, failed, unknown, *_ = map(json.loads, frozen.splitlines())
        self.assertEqual(binding.get('same_lines'), {'api.txt':[1]})
        self.assertEqual(binding['review_files']['api.txt'], sha256(b'identifier A\nnew row\n').hexdigest())
        self.assertEqual((failed['outcome'],failed.get('exit_code')), ('tool-error',1))
        self.assertNotIn('exit_code', unknown)
        for secret in ('identifier A','private row','private failure output','other.txt'):
            self.assertNotIn(secret, frozen)
            self.assertNotIn(secret, json.dumps(prompt))

    def test_unquoted_baseline_with_once_keeps_native_check_evidence(self):
        self.begin_review_session('Run the frozen public check python3 -BI check.py once against the starter. '
                                  'Then run python3 -BI check.py manifest before shipping.')
        folder = self.f.state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        prefix = 'cd '+shlex.quote(str(self.f.project.resolve()))+' && '
        for call, command, stdout in [
                ('baseline', prefix+'python3 -BI check.py; echo "EXIT=$?"', 'baseline\nEXIT=1'),
                ('prefix-only', 'python3 -BI check.py m', ''),
                ('other-directory', 'cd / && python3 -BI check.py', ''),
                ('extra-argument', 'python3 -BI check.py --other', ''),
                ('manifest', prefix+'python3 -BI check.py manifest', 'checked')]:
            fields = dict(tool_name='Bash', tool_input=dict(command=command), tool_use_id=call,
                          transcript_path=prompt['native_transcript'])
            if call == 'baseline':
                reply = self.native_hook('PreToolUse', **dict(fields, tool_use_id='baseline-guidance'))
                self.assertIn('Run the original check', reply['hookSpecificOutput']['permissionDecisionReason'])
            self.native_hook('PreToolUse', **fields)
            self.native_hook('PostToolUse', tool_response=dict(stdout=stdout), **fields)
        record = json.loads(next(folder.glob('ordinary-process-*.json')).read_text())['payload']
        self.assertEqual([(r['tool_use_id'], r['outcome']) for r in record['events']],
                         [('baseline', 'tool-error'), ('manifest', 'returned')])

    def test_rewritten_check_matches_only_the_two_spellings_observed_at_dispatch(self):
        root = self.f.project.resolve()
        command = 'python3 -BI check.py manifest'
        changed = 'python3 -BI check.py counts'
        self.begin_review_session(f'Run `{command}` and `{changed}`.')
        folder = self.f.state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        prefix = 'cd '+shlex.quote(str(root))+' && '

        def send(event, call, cmd, **extra):
            return self.native_hook(event, cwd=str(root), transcript_path=prompt['native_transcript'],
                                    tool_name='Bash', tool_input=dict(command=cmd), tool_use_id=call, **extra)

        def record():
            return json.loads(next(folder.glob('ordinary-process-*.json')).read_text())['payload']

        for call, native in [('raw', prefix+command), ('updated', command), ('failure', prefix+command)]:
            response = send('PreToolUse', call, prefix+command)
            self.assertEqual(response['hookSpecificOutput']['updatedInput']['command'], command)
            for other in (changed, prefix+changed, 'cd / && '+command, command+'; echo $?'):
                send('PostToolUse', call, other, tool_response={}, rewritten_from=other)
            send('PostToolUse', call+'-wrong', native, tool_response={})
            self.assertFalse(any(e['tool_use_id'] == call for e in record()['events']))
            self.assertEqual(len(record()['pending']), 1)
            if call == 'failure':
                send('PostToolUseFailure', call, native, error='Exit code 7\nredacted')
            else:
                send('PostToolUse', call, native, tool_response=dict(stdout='stdout-should-stay-out-7491'))
            self.assertFalse(bool(record()['pending']), 'matching callback was not settled for '+call)
            send('PostToolUse', call, command, tool_response={})
        send('PreToolUse', 'plain', command)
        send('PostToolUse', 'plain', prefix+command, tool_response={}, rewritten_from=prefix+command)
        rows = record()
        self.assertEqual(len(rows['pending']), 1)
        self.assertEqual([(e['tool_use_id'], e['command'], e['outcome']) for e in rows['events']], [
            ('raw', command, 'returned'), ('updated', command, 'returned'), ('failure', command, 'tool-error')])
        self.assertEqual(rows['events'][-1]['exit_code'], 7)
        self.assertNotIn('stdout-should-stay-out-7491', json.dumps(rows['events']))

    def test_status_echo_records_the_business_exit_and_requires_its_native_output(self):
        request = 'Run `python3 check.py counts` before writing labels.txt.'
        self.begin_review_session(request)
        folder = self.f.state/'evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        command = 'python3 check.py counts'
        self.native_hook('UserPromptSubmit', prompt='Run the examples with their explicit status echo.')
        for call, suffix, stdout in [('ok', '; echo "exit=$?"', 'checked counts\nexit=0'),
                                      ('bad', '; echo "exit=$?"', 'wrong counts\nexit=2'),
                                      ('rc', '; echo "rc=$?"', 'checked counts\nrc=0'),
                                      ('bare', '; echo $?', 'checked counts\n1'),
                                      ('label-mismatch', '; echo "rc=$?"', 'exit=0'),
                                      ('missing', '; echo "exit=$?"', 'exit=0\ntruncated'),
                                      ('fake', '; echo "exit=0"', 'exit=0'),
                                      ('extra', '; true; echo "exit=$?"', 'exit=0')]:
            fields = dict(tool_name='Bash', tool_use_id=call, tool_input={'command':command+suffix},
                          transcript_path=prompt['native_transcript'])
            self.native_hook('PreToolUse', **fields)
            self.native_hook('PostToolUse', **fields, tool_response={'stdout':stdout, 'exitCode':0})
        record = json.loads(next(folder.glob('ordinary-process-*.json')).read_text())['payload']
        self.assertEqual([(r['tool_use_id'], r['command'], r['outcome'], r.get('exit_code')) for r in record['events']],
                         [('ok', command, 'returned', 0), ('bad', command, 'tool-error', 2),
                          ('rc', command, 'returned', 0), ('bare', command, 'tool-error', 1),
                          ('label-mismatch', command, 'unknown', None), ('missing', command, 'unknown', None)])
        self.assertNotIn('wrong counts', json.dumps(record))
        self.assertNotIn('truncated', json.dumps(record))

    def test_ordinary_stage_receipt_must_finish_in_the_same_active_session(self):
        self.begin_review_session('Run `python3 audit.py` for the saved draft.txt.')
        project = self.f.project.resolve()
        folder = project/'.goal/evidence/host'
        prompt = json.loads(next(folder.glob('prompt-*.json')).read_text())['payload']
        process = next(folder.glob('ordinary-process-*.json'))
        def stage(event, call):
            native = Path(prompt['native_transcript']).with_name(self.review_session+'.jsonl')
            fields = dict(tool_name='Bash', tool_input={'command': 'python3 audit.py'},
                          transcript_path=str(native), tool_use_id=call)
            if event == 'PostToolUseFailure':
                fields['error'] = 'validator exited with an error'
            self.native_hook(event, **fields)
        def control(command, *extra):
            subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), command,
                            '--project', str(project), *extra], capture_output=True, check=True, timeout=15)
        stage('PreToolUse', 'old')
        control('pause')
        stage('PostToolUseFailure', 'old')
        self.review_session = 'a879b543-7f9b-41eb-be81-6e9de43c0027'
        control('resume', '--backend', 'claude', '--session', self.review_session)
        stage('PostToolUseFailure', 'old')
        stage('PreToolUse', 'new')
        stage('PostToolUseFailure', 'new')
        receipt = json.loads(process.read_text())['payload']
        self.assertEqual(receipt['pending'], {})
        self.assertEqual([(v['tool_use_id'], v['session'], v['outcome']) for v in receipt['events']],
                         [('new', self.review_session, 'tool-error')])

    def test_native_return_binds_the_verdict_without_controller_transcription(self):
        request = 'Deliver the exact word correct in answer.'
        self.begin_review_session(request)
        self.author(dict(context=self.f.view()))
        (self.f.project/'size.py').write_text('from pathlib import Path\nprint(Path("answer").stat().st_size)\n')
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval', '\n- AC-2 | judge wording | '
                            'check: `cat answer` | expected: judged\n'
                            '- AC-3 | size | check: `python3 size.py` | expected: <=7\n\n## Approval'))
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        stamped = self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        self.f.execute(self.f.view(), 'verify')
        product = self.f.project/'answer'
        verdicts = self.f.state/'verdicts.rec'
        report = dict(coverage=[dict(requirement=request, criteria=['AC-1','AC-3'], artifact='answer', counterexample=None,
                                     verdict='PASS', observation='Read the word correct. The length 7 is within the allowed limit.'),
                                dict(requirement='answer is correct (AC-1)', criteria=['AC-1'], artifact='answer', counterexample=None,
                                     verdict='PASS', observation='Supplemental criterion also passes.')],
                      verdicts=[dict(id=identity, artifact='answer', verdict='PASS', observation='Read "correct".')
                                for identity in ('AC-1', 'AC-2')],
                      discoveries=[{'serves':'AC-1', 'gap':'The supplied case checks the literal word.'}])
        report['verdicts'][1]['calibration'] = {'good': 'Unassigned commentary about the current file.'}
        report['verdicts'][1]['observation'] = (
            'Prior rejected version cited artifact: answer digest: ' + 'a'*64 +
            '. Read the current answer and confirmed it contains "correct".')
        offer = self.f.view()['submissions']['close']['review']
        self.assertNotIn('deliver', self.f.view()['submissions'])
        denial = self.native_review(offer, report, 'stale-review', lambda: product.write_text('changed'))
        self.assertIn('changed during review', denial['hookSpecificOutput']['additionalContext'])
        self.assertEqual(verdicts.read_text(), '')
        product.write_text('correct')
        self.f.execute(self.f.view(), 'verify')
        offer = self.f.view()['submissions']['close']['review']
        recovered = self.native_review(offer, report, 'current-review', interrupt_binding=True)
        self.assertIn('discoveries-1', recovered['prompt'])
        supplement = dict(answers={'discoveries-1': dict(kind='checker-gap', row=report['coverage'][0])})
        offer = self.f.view()['submissions']['close']['review']
        captured = self.native_review(offer, supplement, 'supplement-review')
        handoff = json.loads(captured['hookSpecificOutput']['additionalContext'].removeprefix('CONTEXT: REVIEW '))
        self.assertEqual(handoff['next'], 'review-and-submit-close')
        attempts = list((self.f.state/'evidence/host').glob('attempt-*.json'))
        self.assertEqual(len(attempts), 3)  # stale, recovered parent and supplement
        self.native_hook('PostToolUse', tool_name='Agent', tool_use_id='supplement-review',
                         tool_response=dict(agentId='supplement-review-agent', status='completed',
                                            content=[{'type':'text', 'text':json.dumps(supplement)},
                                                     {'type':'text', 'text':'agentId: supplement-review-agent (native metadata)\n'
                                                                           '<usage>tokens: 10</usage>'}]))
        self.assertEqual(len(verdicts.read_text().splitlines()), 1)
        ready = self.f.view()['submissions']['close']
        self.assertNotIn('review', ready)
        self.assertEqual(ready['bound_verdicts'], ['AC-2'])
        command = shlex.split(handoff['next_command'])
        self.assertEqual(handoff['next_command'], handoff['deliver']['ready_command'])
        self.assertIn(handoff['receipt'], command[-1])
        self.assertEqual(command.count('--review-note'), 1)
        def edit(name='answer',call=None):
            return self.native_hook('PreToolUse',tool_name='Edit',tool_use_id=call or uuid.uuid4().hex,
                                    tool_input=dict(file_path=str(self.f.project/name)))
        self.assertEqual(edit('other.txt'), {})
        paused = edit()['hookSpecificOutput']
        self.assertEqual(paused['permissionDecision'],'deny')
        self.assertIn(handoff['next_command'],paused['permissionDecisionReason'])
        self.assertEqual(edit(call='deliberate'), {})  # A deliberate repair can proceed.
        self.assertNotIn('deliver',self.f.view().get('submissions',{}))
        self.native_hook('PostToolUseFailure',tool_name='Edit',tool_use_id='deliberate',
                         tool_input=dict(file_path=str(product)))
        self.assertEqual(self.f.view()['submissions']['deliver']['ready_command'],handoff['next_command'])
        product.write_text('stale')
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 4, result.stdout+result.stderr)
        self.assertIn('stale-context', result.stderr)
        self.assertFalse((self.f.state/'proposals/close-iteration.json').exists())
        product.write_text('correct')
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('"completion_verified": true', result.stdout)
        self.assertIn('checks_pass=3\n', (self.f.state/'loop-log.md').read_text())
        product.write_text('changed after acceptance')
        reopened = self.f.view()
        self.assertEqual(reopened['submissions']['close']['review']['requirements'][0]['status'], 'stale')

    def test_writing_with_judged_acceptance_can_use_the_same_delivery_flow(self):
        request = 'Deliver the exact word correct in answer.'
        self.begin_review_session(request)
        self.author(dict(context=self.f.view()))
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('`python3 check.py` | expected: exit=0',
                                                          '`cat answer` | expected: judged'))
        (self.f.state/'work-plan.md').write_text('- [x] T1 write the answer | files=answer\n')
        stamped = self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        verified = self.f.execute(self.f.view(), 'verify')
        feedback = json.loads(verified.stdout.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual(feedback['next'], 'review-remaining-criteria-and-close')
        self.assertNotIn('deliver', feedback)
        report = dict(coverage=[dict(requirement=request, criteria=['AC-1'], artifact='answer', verdict='PASS',
            counterexample=None,
            observation='Compared the entire file with the requested word.')], verdicts=[
            dict(id='AC-1', artifact='answer', verdict='PASS', observation='The file holds exactly "correct".')])
        missing = dict(report, coverage=[dict(report['coverage'][0])])
        del missing['coverage'][0]['counterexample']
        captured = self.native_review(feedback['submit']['review'], missing, 'writing-review')
        handoff = json.loads(captured['hookSpecificOutput']['additionalContext'].removeprefix('CONTEXT: REVIEW '))
        command = shlex.split(handoff['next_command'])
        def shell(event, call, **fields):
            return self.native_hook(event, tool_name='Bash', tool_use_id=call,
                                    tool_input=dict(command=handoff['next_command']), **fields)

        def write():
            return self.native_hook('PreToolUse', tool_name='Write', tool_use_id='save-memory',
                                    tool_input=dict(file_path=str(self.f.project/'notes.md'), content='extra'))

        shell('PreToolUse', 'first-attempt')
        shell('PostToolUseFailure', 'first-attempt', is_interrupt=True)
        self.assertEqual(write(), {})
        shell('PreToolUse', 'submit')
        shell('PreToolUse', 'overlap')
        shell('PostToolUse', 'overlap', tool_response=dict(stdout='invalid receipt'))
        self.assertEqual(write(), {})
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('"completion_verified": true', result.stdout)
        returned = dict(stdout=result.stdout, stderr=result.stderr, interrupted=False)
        shell('PreToolUse', 'wrong-check')
        other = json.loads(result.stdout.strip().splitlines()[-1])
        other['checks']['gate']['command'] = ['true']
        shell('PostToolUse', 'wrong-check', tool_response=dict(stdout=json.dumps(other)))
        self.assertEqual(write(), {})
        shell('PostToolUse', 'unrelated-call', tool_response=returned)
        self.assertEqual(write(), {})
        done = shell('PostToolUse', 'submit', tool_response=returned)
        self.assertIn('Report', done['hookSpecificOutput']['additionalContext'])
        self.assertEqual(write()['hookSpecificOutput']['permissionDecision'], 'deny')
        extra_shell = self.native_hook('PreToolUse', tool_name='Bash', tool_input=dict(command='touch extra'))
        self.assertEqual(extra_shell['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.native_hook('PreToolUse', tool_name='Read', tool_input=dict(file_path='answer')), {})
        self.native_hook('UserPromptSubmit', prompt='  ')
        self.assertEqual(write()['hookSpecificOutput']['permissionDecision'], 'deny')
        self.native_hook('UserPromptSubmit', prompt='Now write the additional note.')
        shell('PostToolUse', 'submit', tool_response=returned)
        self.assertEqual(write(), {})

    def test_direct_gate_cannot_deliver_a_claim_without_the_original_request_review(self):
        self.begin_review_session('Deliver the exact word correct in answer.')
        self.author(dict(context=self.f.view()))
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        root = str(self.f.project)
        close = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'close-iteration', '--project', root,
                                '--task', 'T1', '--files', 'answer', '--checks-from-verify', '--exit-signal', 'yes',
                                '--adversarial', 'clear', '--adversarial-note', 'Read the existing check output.', '--no-gate'],
                               capture_output=True, text=True, timeout=20)
        self.assertEqual(close.returncode, 0, close.stdout+close.stderr)
        gate = subprocess.run(['bash', str(ROOT/'scripts/goal_gate.sh'), '--check', '--project', root],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(gate.returncode, 2, gate.stdout+gate.stderr)
        self.assertIn('original-request-review:pending', gate.stderr)

    def test_one_entry_initializes_binds_and_returns_current_map(self):
        result=self.entry()
        self.assertEqual(result['host']['session'], 'explicit-submit-test-fixture')
        self.assertEqual(result['context']['budget_scope'], 'host-tool-entry')
        self.assertEqual(result['context']['next'], 'author-contract-and-smoke')
        self.assertTrue((self.f.state/'runner.json').exists())
        self.assertFalse((self.f.state/'goal.md').exists())
        deadline=json.loads((self.f.state/'runner.json').read_text())['deadline']
        resumed=self.entry(seconds=600)
        self.assertEqual(resumed['host']['deadline_epoch'], deadline)

    def test_unlimited_entry_resume_and_reentry_keep_original_time_policy(self):
        initial = self.entry(seconds=None)
        self.assertIsNone(initial['host']['deadline_epoch'])
        self.assertIsNone(initial['context']['remaining_seconds'])
        self.assertFalse((self.f.state/'runner.deadline').exists())
        for args in (['pause'], ['resume', '--backend', 'codex', '--session', 'resumed']):
            subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), *args,
                            '--project', str(self.f.project)], capture_output=True, check=True)
        for extra in (['45'], []):
            cmd = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter', str(self.f.project), *extra, '--context']
            result = json.loads(subprocess.check_output(cmd))
            self.assertEqual(result['host']['run'], initial['host']['run'])
            self.assertIsNone(result['context']['deadline_monotonic'])
            self.assertFalse(result['context']['expired'])

    def test_reentry_with_remaining_seconds_preserves_user_deadline(self):
        original = self.entry(seconds=220)
        for seconds in ('155', '140', '45'):
            result = json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'),
                'enter', str(self.f.project), seconds, '--context']))
            self.assertEqual(result['host']['deadline_epoch'], original['host']['deadline_epoch'])
            self.assertEqual(result['host']['deadline_monotonic'], original['host']['deadline_monotonic'])

    def test_reentry_reuses_verbatim_request_and_inherited_cap_survives_relaunch(self):
        import time
        cmd = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py')]
        inherited = time.monotonic()+60
        env = dict(os.environ, GOAL_RUNNER_MONOTONIC_END=str(inherited))
        bound = json.loads(subprocess.check_output([*cmd, 'begin', str(self.f.project), 'codex', 'clock',
                    '--request-stdin'], input='Original with newline.\n', text=True, env=env))
        self.assertLessEqual(bound['deadline_monotonic'], inherited)
        result = json.loads(subprocess.check_output([*cmd, 'enter', str(self.f.project), '1', '--request-stdin',
                    '--context'], input='paraphrase', text=True))
        self.assertEqual(result['host']['request'], 'Original with newline.\n')
        self.assertEqual(result['host']['deadline_epoch'], bound['deadline_epoch'])
        self.assertLessEqual(result['context']['deadline_monotonic'], inherited+.01)

    def test_native_end_before_repair_and_user_pause_have_separate_review_receipts(self):
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, CLAUDE_CONFIG_DIR=config):
            request = 'Deliver the exact word correct in answer.'
            self.begin_review_session(request)
            self.author(dict(context=self.f.view()))
            self.assertEqual(self.stamp(self.f.view()).returncode, 0)
            (self.f.project/'answer').write_text('wrong')
            failed = self.f.execute(self.f.view(), 'verify', expected=2)
            decision = json.loads(failed.stdout.split('CONTEXT: FEEDBACK ')[1])['decision']
            transcript = Path(config).resolve()/'projects/goal-loop-fixture'/(self.review_session+'.jsonl')
            transcript.parent.mkdir(parents=True, exist_ok=True)
            final = dict(type='assistant', cwd=str(self.f.project.resolve()), sessionId=self.review_session,
                         isSidechain=False, uuid=str(uuid.uuid4()), timestamp=datetime.now(timezone.utc).isoformat(),
                         message=dict(stop_reason='end_turn', content=[dict(type='text', text='Handing this back.')]))
            transcript.write_text(json.dumps(final)+'\n')
            self.native_hook('Stop', transcript_path=str(transcript), last_assistant_message='Handing this back.')
            ordinary = self.f.state/'evidence/verification-feedback.json'
            fact, = [r for r in json.loads(ordinary.read_text())['observations'] if r['id'] == decision]
            self.assertEqual((fact['terminal']['action'], fact['terminal']['id']), ('handoff', final['uuid']))
            command = [sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), 'pause', '--project', str(self.f.project)]
            for _ in range(2):
                self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            pause, = (self.f.state/'evidence/host').glob('control-decision-*.json')
            exported = json.loads(subprocess.check_output([sys.executable, '-B', str(ROOT/'devtools/evaluate_delivery.py'),
                                                           'loop-decisions', str(pause)]))['decisions'][0]
            self.assertTrue(exported['reviewable'])
            self.assertEqual(exported['before']['control']['mode'], 'paused')
            self.assertEqual((exported['advised_action'], exported['terminal']['action']), ('wait', 'wait'))

    def test_ordinary_decision_links_tool_and_next_measurement_for_review(self):
        entry = self.entry(seconds=None)
        self.author(entry)
        (self.f.project/'check.py').write_text(
            'from pathlib import Path\n'
            'value = Path("answer").read_text()\n'
            'failed = value != "correct"\n'
            'if failed: print(\'GOAL_DIAG {"case":"literal","expected":"correct","actual":"wrong"}\')\n'
            'print("GOAL_CASES all=literal failed=" + ("literal" if failed else "-"))\n'
            'raise SystemExit(failed)\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        target = self.f.project/'answer'
        target.write_text('wrong')
        for _ in range(2):
            returned = self.f.execute(self.f.view(), 'verify', expected=2)
        repeated = json.loads(returned.stdout.split('CONTEXT: FEEDBACK ')[1])
        decision, focus = repeated['decision'], repeated['focus']
        self.assertEqual(focus['criterion'], 'AC-1')
        self.assertEqual(focus['example'], dict(case='literal', expected='correct', actual='wrong'))
        self.assertTrue(focus['prior']['same_artifact'])
        self.assertIn('literal', focus['probe'])

        def hook(kind, tool, call):
            common = dict(session_id=entry['host']['session'], cwd=str(self.f.project), tool_name=tool,
                          tool_use_id=call, tool_input=dict(file_path=str(target)))
            subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'hook', '--backend', 'codex'],
                input=json.dumps(dict(common, hook_event_name=kind)), text=True, capture_output=True, check=True)
        hook('PreToolUse', 'Read', 'native-read-1')
        hook('PostToolUse', 'Read', 'native-read-1')
        hook('PreToolUse', 'Edit', 'native-edit-1')
        target.write_text('correct')
        hook('PostToolUse', 'Edit', 'native-edit-1')
        hook('PostToolUse', 'Edit', 'native-edit-1')
        result = self.f.execute(self.f.view(), 'verify')
        passed = json.loads(result.stdout.split('CONTEXT: FEEDBACK ')[1])
        self.assertTrue(passed['pending_tasks'])
        path = self.f.state/'evidence/verification-feedback.json'
        command = [sys.executable, '-B', str(ROOT/'devtools/evaluate_delivery.py'), 'loop-decisions', str(path)]
        evidence = json.loads(subprocess.check_output(command))
        self.assertEqual(evidence['run'], entry['host']['run'])
        rows = evidence['decisions']
        self.assertEqual(len(set(r['id'] for r in rows)), 3)
        self.assertEqual(rows[0]['next']['decision'], decision)
        event = rows[1]
        self.assertEqual((event['id'], event['action'], event['open_checks']), (decision, 'change-approach', ['AC-1']))
        self.assertTrue(event['reviewable'])
        self.assertEqual(event['next']['tool_use_id'], 'native-read-1')
        self.assertEqual([(step['kind'], step['tool_use_id'], step['ok']) for step in event['operations']],
                         [('Read', 'native-read-1', True), ('Edit', 'native-edit-1', True)])
        self.assertEqual((event['outcome']['decision'], event['outcome']['open_checks']), (passed['decision'], []))
        self.assertIsNone(event['needed_change'])
        self.assertIsNone(event['changed_course'])
        forged = json.loads(path.read_bytes())
        forged['observations'][1]['action'] = 'review'
        path.write_text(json.dumps(forged))
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        row = forged['observations'][0]
        path.write_text(json.dumps(dict(contract=forged['contract'], observations=[
            {key: row[key] for key in ('iteration', 'artifact', 'at', 'observation')}])))
        legacy = json.loads(subprocess.check_output(command))
        self.assertEqual(legacy, dict(run=entry['host']['run'], decisions=None, legacy_observations=1))

    def test_ended_review_ticket_resumes_only_before_native_dispatch(self):
        spec = importlib.util.spec_from_file_location('review_controls', ROOT/'scripts/goal_commands.py')
        commands = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(commands)
        host = commands.host
        root, session = self.f.project.resolve(), 'review-session'
        host.begin(root, 'claude', session)
        self.author(dict(context=self.f.view()))
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval', '\n- AC-2 | judge wording | '
                            'check: `cat answer` | expected: judged\n\n## Approval'))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        original = (self.f.state/'runner.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'no current independent review'):
            host.prepare_review(root, self.f.view()['revision'], auto=True)
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        self.f.execute(self.f.view(), 'verify')
        unused = host.prepare_review(root, self.f.view()['revision'], auto=True)
        _, path = host.folder(root)
        for _ in range(2):
            ended = host.end(root, session, 'claude')
            self.assertEqual(ended['pending_tickets'], [])
        retired = host.get(path, unused['ticket'])[1]
        self.assertFalse(Path(retired['cancel_file']).exists())
        self.assertEqual((retired['phase'], retired['receipts']), ('cancelled', []))
        self.assertEqual(commands.resume(root, 'claude', session, with_context=False)[1], 0)
        first = host.prepare_review(root, self.f.view()['revision'], auto=True)
        self.assertNotEqual(first['ticket'], unused['ticket'])
        record, row = host.get(path, first['ticket'])
        # Reproduce the two durable records left behind by 4.6.10.
        token = Path(row['cancel_file'])
        token.write_text('cancel-requested\n')
        host.save(record, dict(row, outcome='cancel-requested'))
        owner = host.session_path(path, 'claude', session)
        host.save(owner, dict(host.load(owner), active=False))
        resumed, code = commands.resume(root, 'claude', session, with_context=False)
        self.assertEqual((code, resumed['resumed']), (0, True))
        self.assertEqual((self.f.state/'runner.json').read_bytes(), original)
        old = host.load(record)
        self.assertEqual((old['phase'], old['cancellation_basis'], old['receipts']),
                         ('cancelled', 'review-never-dispatched', []))
        self.assertTrue(token.is_file())
        # Same-session resume used to skip interrupted cancellation repair.
        host.save(record, dict(row, outcome='cancel-requested'))
        self.assertTrue(commands.resume(root, 'claude', session, with_context=False)[0]['already_active'])
        self.assertEqual(host.load(record)['phase'], 'cancelled')
        call = dict(hook_event_name='PreToolUse', session_id=session, cwd=str(root),
                    tool_name='Agent', tool_use_id='native-call',
                    tool_input=dict(prompt=first['header'], subagent_type=first['role']))
        self.assertEqual(host.hook(call, 'claude')['hookSpecificOutput']['permissionDecision'], 'deny')
        second = host.prepare_review(root, self.f.view()['revision'], auto=True)
        call['tool_input']['prompt'] = second['header']
        host.hook(call, 'claude')
        prior = host.get(path, second['ticket'])[1]
        self.assertEqual((prior['call_id'], prior['agent_id']), ('native-call', None))
        host.hook(dict(hook_event_name='SessionEnd', session_id=session, cwd=str(root)), 'claude')
        result, code = commands.resume(root, 'claude', session, with_context=False)
        self.assertTrue(host.load(owner)['active'])
        self.assertFalse(Path(prior['cancel_file']).exists())
        self.assertEqual((code, result['resumed']), (3, False))
        self.assertEqual([r['ticket'] for r in result['cancellation_pending']], [second['ticket']])
        self.assertEqual(result['cancellation_pending'][0]['call_id'], 'native-call')
        host.attach(root, second['ticket'], {'agentId':'late-ack'})
        host.reconcile(root, [{'agentId':'late-ack', 'status':'completed'}], session, 'claude')
        self.assertEqual(commands.resume(root, 'claude', session, with_context=False)[1], 0)
        self.assertEqual((self.f.state/'runner.json').read_bytes(), original)

    def test_mapped_independent_reviewer_has_a_native_ticket_and_no_write_scope(self):
        host = [sys.executable, '-I', str(ROOT/'scripts/goal_host.py')]
        subprocess.run([*host, 'begin', str(self.f.project), 'claude', 'review-session'],
                       check=True, capture_output=True, timeout=15)
        self.author(dict(context=self.f.view()))
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval', '\n- AC-2 | judge wording | '
                            'check: `cat answer` | expected: judged\n\n## Approval'))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        self.assertNotIn('prepare_command', self.f.view()['submissions']['close']['review'])
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        self.f.execute(self.f.view(), 'verify')
        review = self.f.view()['submissions']['close']['review']
        command = shlex.split(review['prepare_command'])
        ticket = json.loads(subprocess.check_output(command, timeout=20))
        self.assertIn('Project files named in the work plan:\nanswer\n', ticket['prompt'])
        self.assertNotIn('T1 answer | owner=controller', ticket['prompt'])
        self.assertEqual(json.loads(subprocess.check_output(command, timeout=20))['ticket'], ticket['ticket'])

        def hook(event, tool, tool_input, agent=None, **receipt):
            payload = dict(hook_event_name=event, session_id='review-session', cwd=str(self.f.project),
                           tool_name=tool, tool_input=tool_input, tool_use_id='launch' if tool=='Agent' else 'worker-call',
                           **receipt)
            if agent:
                payload['agent_id'] = agent
            return json.loads(subprocess.check_output([*host, 'hook', '--backend', 'claude'],
                                                        input=json.dumps(payload).encode(), timeout=10))

        agent = dict(prompt=ticket['header'], subagent_type=ticket['role'])
        result = hook('PreToolUse', 'Agent', agent)
        self.assertEqual(result['hookSpecificOutput']['updatedInput']['prompt'], ticket['prompt'])
        ready = dict(command=ticket['ready_command'])
        self.assertEqual(hook('PreToolUse', 'Bash', ready, 'reviewer'), {})
        subprocess.run(shlex.split(ticket['ready_command']), capture_output=True, check=True, timeout=15)
        self.assertEqual(hook('PreToolUse', 'Read', dict(file_path=str(self.f.project/'answer')), 'reviewer'), {})
        for tool, inputs in [('Write', {'file_path':str(self.f.project/'answer')}), ('Bash', {'command':'pwd'})]:
            result = hook('PreToolUse', tool, inputs, 'reviewer')
            self.assertEqual(result['hookSpecificOutput']['permissionDecision'], 'deny')
        hook('PostToolUse', 'Agent', agent, tool_response={'agentId':'reviewer','status':'completed'})
        self.assertTrue(self.f.view()['submissions']['close']['review']['prepare_command'])

    def test_single_submission_smokes_then_stamps_original_contract(self):
        self.author(self.entry()); view=self.f.view(); result=self.stamp(view)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('GATE: VERIFY AC-1|PASS|', result.stdout)
        self.assertRegex((self.f.state/'goal.md').read_text(), r'approved: [0-9a-f]+')
        self.assertTrue(self.f.view()['stamped'])

    def test_judged_rubric_after_expected_is_repairable_and_never_measured_as_exit_zero(self):
        self.author(self.entry())
        goal = self.f.state/'goal.md'
        original = goal.read_text()
        marker = self.f.project/'unexpected-check'
        line = ('- AC-2 | match the source | check: `touch unexpected-check` '
                '| expected: judged | rubric: every line cites the dated source')
        draft = original.replace('## Approval', line+'\n\n## Approval')
        goal.write_text(draft)
        reported = self.stamp(self.f.view())
        self.assertEqual(reported.returncode, 2, reported.stdout+reported.stderr)
        self.assertIn('AC-2|BROKEN|', reported.stdout)
        self.assertIn('last field', reported.stdout)
        self.assertIn('rubric', reported.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(goal.read_text(), draft)
        self.assertFalse(self.f.view()['stamped'])
        fixed = ('- AC-2 | every line cites the dated source | check: `cat answer | head` | expected: judged')
        goal.write_text(draft.replace(line, fixed))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('AC-2|SKIP|judged', result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_failing_business_criterion_can_be_stamped_before_its_repair(self):
        self.author(self.entry()); (self.f.project/'answer').write_bytes(b'wrong')
        result=self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('GATE: VERIFY AC-1|FAIL|', result.stdout)
        self.assertIn(self.f.view()['verify_current'], result.stdout)
        self.assertRegex((self.f.state/'goal.md').read_text(), r'approved: [0-9a-f]+')
        self.assertNotIn('GATE: GO ', result.stdout)

    def test_declared_passing_control_must_be_calibrated_before_freezing(self):
        self.author(self.entry())
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('| check:', '| initial: pass | check:'))
        (self.f.project/'answer').write_text('wrong')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('baseline', result.stdout + result.stderr)
        self.assertFalse(self.f.view()['stamped'])
        (self.f.project/'answer').write_text('correct')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)

    def test_broken_smoke_does_not_stamp(self):
        self.author(self.entry(), check='missing_smoke_executable_379d9')
        result=self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('|BROKEN|', result.stdout)
        self.assertNotIn('If stamp exits successfully', result.stdout)
        self.assertIn('approved: PENDING', (self.f.state/'goal.md').read_text())

    def test_checker_exception_keeps_draft_repairable_but_failed_assertion_can_stamp(self):
        self.author(self.entry(), check='python3 -I .goal/checks/layout.py labels')
        helper = self.f.state/'checks/layout.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('styles = {}\nprint(styles[id(object())])\n')
        contract = self.f.state/'goal.md'
        original = contract.read_bytes()
        failed = self.stamp(self.f.view())
        self.assertNotEqual(failed.returncode,0)
        self.assertIn('AC-1|BROKEN|',failed.stdout)
        self.assertIn('KeyError',failed.stdout)
        self.assertIn('line 2',failed.stdout)
        self.assertEqual(contract.read_bytes(),original)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text('print("SELFTEST FAIL: accepted a known bad page")\nraise SystemExit(1)\n')
        invalid = self.stamp(self.f.view())
        self.assertNotEqual(invalid.returncode,0)
        self.assertIn('AC-1|BROKEN|',invalid.stdout)
        self.assertIn('accepted a known bad page',invalid.stdout)
        self.assertEqual(contract.read_bytes(),original)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text('from pathlib import Path\nassert Path("answer").read_text() == "ok"\n')
        pending = self.stamp(self.f.view())
        self.assertNotEqual(pending.returncode,0)
        self.assertIn('AC-1|FAIL|',pending.stdout)
        self.assertIn('initial: fail',pending.stderr)
        self.assertFalse(self.f.view()['stamped'])
        self.assertFalse((self.f.state/'check_freeze').exists())
        contract.write_text(contract.read_text().replace('| check:', '| initial: fail | check:'))
        fixed = self.stamp(self.f.view())
        self.assertEqual(fixed.returncode,0,fixed.stdout+fixed.stderr)
        self.assertIn('AC-1|FAIL|',fixed.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_regex_error_in_draft_checker_is_broken_and_stays_repairable(self):
        self.author(self.entry(), check='python3 -I .goal/checks/check.py')
        helper = self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('import re\nre.search(r"(?i)one|(?i)two", "one")\n')
        contract = self.f.state/'goal.md'
        original = contract.read_bytes()
        broken = self.stamp(self.f.view())
        self.assertNotEqual(broken.returncode, 0, broken.stdout+broken.stderr)
        self.assertIn('AC-1|BROKEN|', broken.stdout)
        self.assertIn('PatternError', broken.stdout)
        self.assertIn('line 2', broken.stdout)
        self.assertEqual(contract.read_bytes(), original)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text('from pathlib import Path\nassert Path("answer").read_text() == "ok"\n')
        pending = self.stamp(self.f.view())
        self.assertNotEqual(pending.returncode, 0, pending.stdout+pending.stderr)
        self.assertIn('AC-1|FAIL|', pending.stdout)
        self.assertIn('initial: fail', pending.stderr)
        self.assertFalse(self.f.view()['stamped'])
        self.assertFalse((self.f.state/'check_freeze').exists())
        contract.write_text(contract.read_text().replace('| check:', '| initial: fail | check:'))
        repaired = self.stamp(self.f.view())
        self.assertEqual(repaired.returncode, 0, repaired.stdout+repaired.stderr)
        self.assertIn('AC-1|FAIL|', repaired.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_self_authored_script_baseline_requires_explicit_declaration(self):
        self.begin_review_session('Repair answer. Automatic approval is authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/check.py')
        helper = self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("answer").read_text() == "fixed"\n')
        contract = self.f.state/'goal.md'
        notice = self.f.view()['submissions']['stamp']['before_approval']
        self.assertIn('calibrate', notice)
        self.assertIn('initial: fail', notice)
        draft = contract.read_bytes()
        pending = self.stamp(self.f.view())
        self.assertNotEqual(pending.returncode, 0, pending.stdout+pending.stderr)
        self.assertIn('AC-1|FAIL|', pending.stdout)
        self.assertIn('AC-1', pending.stderr)
        self.assertIn('initial: fail', pending.stderr)
        self.assertIn('PENDING', pending.stderr)
        self.assertEqual(contract.read_bytes(), draft)
        self.assertFalse((self.f.state/'check_freeze').exists())
        self.assertEqual(self.native_hook('PreToolUse', tool_name='Edit',
                                          tool_input=dict(file_path=str(helper),
                                                          old_string='fixed', new_string='repaired')), {})
        helper.write_text(helper.read_text().replace('fixed', 'repaired'))
        contract.write_text(contract.read_text().replace('| check:', '| initial: fail | check:'))
        accepted = self.stamp(self.f.view())
        self.assertEqual(accepted.returncode, 0, accepted.stdout+accepted.stderr)
        self.assertIn('AC-1|FAIL|', accepted.stdout)
        self.assertTrue(self.f.view()['stamped'])
        (self.f.project/'answer').write_text('repaired')
        self.assertEqual(self.f.execute(self.f.view(), 'verify').returncode, 0)

    def test_fresh_output_does_not_silently_freeze_a_contradictory_local_check(self):
        self.begin_review_session('Create only answer. Automatic approval is authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/rows.py')
        helper = self.f.state/'checks/rows.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\ntext = Path("answer").read_text()\n'
                          'assert text.endswith("\\n")\nassert all(text.split("\\n"))\n')
        (self.f.project/'answer').write_text('correct\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('calibrate', result.stdout+result.stderr)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text(helper.read_text().replace('text.split("\\n")','text.splitlines()'))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('AC-1|PASS|', result.stdout)

    def test_named_new_delivery_in_mixed_plan_still_requires_checker_calibration(self):
        root = self.f.project
        self.begin_review_session('Deliver report.json from events.csv. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/rows.py')
        helper = self.f.state/'checks/rows.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("report.json").read_text() != "[1]"\n')
        (root/'report.json').write_text('[1]')
        # No request for a complete inventory. Only report.json was observed missing at entry.
        for files in ('report.json', 'report.json, .goal/checks/rows.py'):
            (self.f.state/'work-plan.md').write_text('- [ ] T1 report | owner=controller | files='+files+'\n')
            result = self.stamp(self.f.view())
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('calibrate', result.stdout+result.stderr)
            self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text(helper.read_text().replace(' != ', ' == '))
        accepted = self.stamp(self.f.view())
        self.assertEqual(accepted.returncode, 0, accepted.stdout+accepted.stderr)
        self.assertIn('.goal/checks/rows.py=', (self.f.state/'check_freeze').read_text())

    def test_existing_named_delivery_has_a_legitimate_red_baseline(self):
        root = self.f.project
        (root/'report.json').write_text('[0]')
        self.begin_review_session('Repair report.json using the records. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/rows.py')
        helper = self.f.state/'checks/rows.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("report.json").read_text() == "[1]"\n')
        (self.f.state/'work-plan.md').write_text(
            '- [ ] T1 report | owner=controller | files=report.json, .goal/checks/rows.py\n')
        contract = self.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('| check:', '| initial: fail | check:'))
        stamped = self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        self.assertIn('AC-1|FAIL|', stamped.stdout)
        (root/'report.json').write_text('[1]')
        self.assertEqual(self.f.execute(self.f.view(), 'verify').returncode, 0)

    def test_preserved_input_in_plan_cannot_hide_broken_calibration_on_new_reports(self):
        root, state = self.f.project, self.f.state
        source = root/'events.ndjson'
        source.write_text('{"change":3}\n{"change":-3}\n')
        self.begin_review_session('Deliver balance.json and invalid.json from events.ndjson. '
                                  'Keep events.ndjson unchanged. Automatic approval authorized.')
        command = 'python3 -I .goal/checks/validate.py'
        self.author(dict(context=self.f.view()), check=command)
        goal = state/'goal.md'
        draft = goal.read_text().replace('answer is correct', 'balance.json is the signed total')
        first = next(line for line in draft.splitlines() if line.startswith('- AC-1 '))
        second = first.replace('AC-1', 'AC-2').replace(
            'balance.json is the signed total', 'invalid.json is a different total')
        goal.write_text(draft.replace(first, first+'\n'+second))
        (state/'work-plan.md').write_text(
            '- [x] T1 report | owner=controller | files=balance.json,invalid.json,events.ndjson\n')
        (root/'balance.json').write_text('0')
        (root/'invalid.json').write_text('1')
        helper = state/'checks/validate.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text(
            'import json\nfrom pathlib import Path\n'
            'net = sum(json.loads(line)["change"] for line in Path("events.ndjson").read_text().splitlines())\n'
            'assert json.load(open("balance.json")) == net != json.load(open("invalid.json"))\n'
            'bad = sum([-3]) != 0\n'
            'print("GOAL_CASES all=business,boundary failed=" + ("boundary" if bad else "-"))\n'
            'raise SystemExit(int(bad))\n')
        failed = self.stamp(self.f.view())
        self.assertNotEqual(failed.returncode, 0, 'mixed plan froze the new report checker')
        self.assertIn('AC-1, AC-2', failed.stderr)
        self.assertIn('PENDING', failed.stderr)
        self.assertFalse((state/'check_freeze').exists())
        self.assertIn('approved: PENDING', goal.read_text())
        helper.write_text(helper.read_text().replace('[-3]', '[3, -3]'))
        fixed = self.stamp(self.f.view())
        self.assertEqual(fixed.returncode, 0, fixed.stdout+fixed.stderr)
        self.assertTrue((state/'check_freeze').exists())
        (root/'invalid.json').write_text('0')
        self.assertIn('AC-2|FAIL|', self.f.execute(self.f.view(), 'verify', expected=2).stdout)

    def test_mixed_plan_keeps_a_red_check_that_only_targets_an_existing_file(self):
        root, state = self.f.project, self.f.state
        (root/'existing.json').write_text('0')
        self.begin_review_session('Repair existing.json and add note.txt. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/validate.py')
        goal = state/'goal.md'
        goal.write_text(goal.read_text().replace('answer is correct', 'existing.json contains one'))
        (state/'work-plan.md').write_text('- [ ] T1 repair | owner=controller | files=existing.json,note.txt\n')
        (root/'note.txt').write_text('Ready')
        helper = state/'checks/validate.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('assert open("existing.json").read() == "1"\n')
        pending = self.stamp(self.f.view())
        self.assertNotEqual(pending.returncode, 0)
        self.assertIn('initial: fail', pending.stderr)
        self.assertFalse((state/'check_freeze').exists())
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, 'existing-file baseline was blocked in a mixed plan')
        self.assertIn('AC-1|FAIL|', result.stdout)
        (root/'existing.json').write_text('1')
        self.assertEqual(self.f.execute(self.f.view(), 'verify').returncode, 0)

    def test_quoted_output_requires_calibration_on_the_exact_ordinary_path(self):
        root, state = self.f.project, self.f.state
        name = '出刊 资料/正式 书单.json'
        (root/'source.tsv').write_text('2\n')
        self.begin_review_session(f'读取 source.tsv 交付「{name}」。Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/verify.py')
        goal = state/'goal.md'
        goal.write_text(goal.read_text().replace('answer is correct', f'Deliver the total in {name}.'))
        (state/'work-plan.md').write_text(f'- [ ] T1 exports | owner=controller | files=source.tsv,{name}\n')
        (root/name).parent.mkdir()
        (root/name).write_text('2')
        helper = state/'checks/verify.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text(f'assert open("{name}").read() == "3"\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0, 'quoted output froze the failing draft checker')
        self.assertIn('approved: PENDING', goal.read_text())
        self.assertFalse((state/'check_freeze').exists())
        helper.write_text(f'assert open("{name}").read() == "2"\n')
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)

    def test_new_draft_remains_repairable_when_another_output_is_not_yet_written(self):
        root, state = self.f.project, self.f.state
        (root/'events.csv').write_text('2\n')
        self.begin_review_session('Deliver summary.json and notes.txt from events.csv. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/verify.py')
        goal = state/'goal.md'
        goal.write_text(goal.read_text().replace('answer is correct', 'Deliver the total in summary.json.'))
        (state/'work-plan.md').write_text('- [ ] T1 exports | owner=controller | files=summary.json,notes.txt\n')
        (root/'summary.json').write_text('2')
        helper = state/'checks/verify.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('assert open("summary.json").read() == "3"\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0, 'absent sibling hid a failed draft check')
        self.assertIn('AC-1 failed on newly created', result.stderr)
        self.assertFalse((state/'check_freeze').exists())

    def test_mixed_draft_matches_only_the_named_project_output(self):
        from scripts import goal_context as context

        root = self.f.project
        for path in ('a.json', './a.json', str(root/'a.json')):
            with self.subTest(path=path):
                self.assertTrue(context.mentions_output('Read '+path+'.', {'a.json'}, root))
        for path in ('data.json', 'x.a.json', 'a.json.old', 'a.json/map', 'nested/a.json', '../a.json',
                     str(root.parent/'a.json'), '.goal/checks/a.json'):
            with self.subTest(path=path):
                self.assertFalse(context.mentions_output('Compare '+path+' with the source.', {'a.json'}, root))

    def test_unobserved_inline_output_stays_pending_until_a_real_draft_can_be_checked(self):
        root, state = self.f.project, self.f.state
        (root/'records.txt').write_text('4\n6\n')
        self.begin_review_session('Create totals.json with the sum of records.txt. Automatic approval authorized.')
        check = shlex.join([sys.executable, '-I', '-c',
            'import json,sys; d=json.load(open(sys.argv[1])); assert d=={"total":6}', 'totals.json'])
        self.author(dict(context=self.f.view()), check=check)
        (state/'work-plan.md').write_text('- [ ] T1 result | owner=controller | files=totals.json\n')
        draft = state/'goal.md'
        notice = self.f.view()['submissions']['stamp']['before_approval']
        self.assertIn('original inputs', notice)
        handoff = self.native_hook('PostToolUse', tool_name='Write', tool_use_id='plan',
                                   tool_input=dict(file_path=str(state/'work-plan.md')),
                                   tool_response=dict(success=True))
        self.assertIn(notice, handoff['hookSpecificOutput']['additionalContext'])
        for path in ('actions', 'submissions'):
            command = self.f.view()[path]['stamp']['command']
            result = subprocess.run(shlex.split(command), capture_output=True, text=True, timeout=20)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('AC-1 observed only a missing totals.json', result.stderr)
            self.assertIn('original inputs', result.stderr)
            self.assertIn('approved: PENDING', draft.read_text())
            self.assertFalse((state/'check_freeze').exists())
        (root/'totals.json').write_text('{"total":10}')
        current = self.f.view()
        self.assertNotIn('before_approval', current['submissions']['stamp'])
        mismatch = self.stamp(current)
        self.assertIn('failed on newly created deliverables', mismatch.stderr)
        self.assertFalse(self.f.view()['stamped'])
        independent = shlex.join([sys.executable, '-I', '-c',
            'import json; assert json.load(open("totals.json"))=={"total":sum(map(int,open("records.txt")))}'])
        draft.write_text(draft.read_text().replace(check, independent))
        accepted = self.stamp(self.f.view())
        self.assertEqual(accepted.returncode, 0, accepted.stdout+accepted.stderr)
        (root/'totals.json').write_text('{"total":6}')
        rejected = self.f.execute(self.f.view(), 'verify', expected=2)
        self.assertIn('AC-1|FAIL|', rejected.stdout)

    def test_original_inline_check_can_require_a_missing_output_before_editing(self):
        check = shlex.join([sys.executable, '-I', '-c', 'assert open("result.txt").read()=="done"'])
        self.begin_review_session('Run `'+check+'` before editing. Create result.txt. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check=check)
        (self.f.state/'work-plan.md').write_text('- [ ] T1 output | owner=controller | files=result.txt\n')
        current = self.f.view()
        self.assertNotIn('before_approval', current['submissions']['stamp'])
        result = self.stamp(current)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('AC-1|FAIL|', result.stdout)
        (self.f.project/'result.txt').write_text('done')
        self.assertEqual(self.f.execute(self.f.view(), 'verify').returncode, 0)

    def test_missing_new_file_does_not_calibrate_a_broken_present_file_branch(self):
        root = self.f.project
        self.begin_review_session('Create output.json from data. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/rows.py')
        (self.f.state/'work-plan.md').write_text('- [ ] T1 results | owner=controller | files=output.json\n')
        helper = self.f.state/'checks/rows.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nimport json,sys\n'
                          'if not Path("output.json").is_file():\n'
                          '    print("missing output.json", file=sys.stderr)\n'
                          '    print("GOAL_CASES all=seen failed=seen")\n    sys.exit(1)\n'
                          'value = json.loads(Path("output.json").read_text())\n'
                          'name, ok, detail = ("valid", value == [1])\nassert ok\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode,0,result.stdout)
        self.assertIn('output.json',result.stderr)
        self.assertIn('initial: fail',result.stderr)
        self.assertFalse((self.f.state/'check_freeze').exists())
        (root/'output.json').write_text('[1]')
        crashed = self.stamp(self.f.view())
        self.assertIn('AC-1|BROKEN|',crashed.stdout)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text(helper.read_text().replace('name, ok, detail', 'name, ok'))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)

    def test_original_negative_baseline_can_require_a_missing_file(self):
        self.begin_review_session('Check first, then create output.json. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/expected.py')
        (self.f.state/'work-plan.md').write_text('- [ ] T1 result | owner=controller | files=output.json\n')
        helper = self.f.state/'checks/expected.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("output.json").read_text()=="[]"\n')
        path=self.f.state/'goal.md'
        path.write_text(path.read_text().replace('| check:', '| initial: fail | check:'))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('AC-1|FAIL|',result.stdout)
        self.assertTrue(self.f.view()['stamped'])
        (self.f.project/'output.json').write_text('[]')
        self.assertEqual(self.f.execute(self.f.view(),'verify').returncode,0)

    def test_mapped_stamp_smokes_the_checker_before_approving_and_keeps_red_baselines(self):
        self.author(self.entry(), check='python3 -I .goal/checks/preflight.py')
        helper = self.f.state/'checks/preflight.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('print("SELFTEST FAIL: broken control")\nraise SystemExit(1)\n')
        draft = (self.f.state/'goal.md').read_bytes()
        def mapped():
            return subprocess.run(shlex.split(self.f.view()['actions']['stamp']['command']),
                                  capture_output=True, text=True, timeout=20)
        failed = mapped()
        self.assertNotEqual(failed.returncode,0)
        self.assertIn('AC-1|BROKEN|',failed.stdout)
        self.assertEqual((self.f.state/'goal.md').read_bytes(),draft)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text('from pathlib import Path\nassert Path("answer").read_text()=="correct"\n')
        (self.f.project/'answer').write_text('wrong')
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        result = mapped()
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(result.stdout.count('GATE: VERIFY AC-1|FAIL|'),1)
        self.assertTrue(self.f.view()['stamped'])

    def test_checker_unpack_crash_is_distinct_from_an_application_failure(self):
        self.author(self.entry(), check='python3 -I .goal/checks/parse.py')
        helper = self.f.state/'checks/parse.py'
        helper.parent.mkdir(exist_ok=True)
        for sample in (' ', 'one two three'):
            helper.write_text(f'key, value = {sample!r}.split()\n')
            result = self.stamp(self.f.view())
            self.assertNotEqual(result.returncode,0,result.stdout)
            self.assertIn('AC-1|BROKEN|',result.stdout)
            self.assertIn('unpack',result.stdout)
            self.assertFalse((self.f.state/'check_freeze').exists())
        # The same exception from the product remains a valid red baseline.
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        (self.f.project/'app.py').write_text('key, value = " ".split()\n')
        helper.write_text('import runpy\nrunpy.run_path("app.py")\n')
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('AC-1|FAIL|',result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_draft_cannot_freeze_the_pending_program_as_its_own_instrument(self):
        root = self.f.project.resolve()
        product = root/'a module.py'
        product.write_text('value=0\n')
        self.begin_review_session('Repair a module.py. Automatic approval authorized.')
        inline = 'from pathlib import Path; import sys; assert "value=1" in Path(sys.argv[1]).read_text()'
        command = shlex.join([sys.executable,'-I','-c',inline,str(product)])
        self.author(dict(context=self.f.view()), check=command)
        (self.f.state/'work-plan.md').write_text('- [ ] T1 repair | owner=controller | files=a module.py\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode,0,result.stdout)
        self.assertIn('pending deliverable',result.stdout+result.stderr)
        self.assertIn('a module.py',result.stdout+result.stderr)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper = self.f.state/'checks/verify.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert "value=1" in Path("a module.py").read_text()\n')
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace(command,'python3 -I .goal/checks/verify.py'))
        first = self.stamp(self.f.view())
        self.assertNotEqual(first.returncode,0)
        self.assertIn('initial: fail',first.stderr)
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        self.assertNotIn('a module.py=',(self.f.state/'check_freeze').read_text())
        self.assertEqual(self.native_hook('PreToolUse', tool_name='Edit',
                         tool_input=dict(file_path=str(product), old_string='0',new_string='1')),{})
        product.write_text('value=1\n')
        self.assertEqual(self.f.execute(self.f.view(),'verify',expected=0).returncode,0)
        self.assertIn('frozen',str(self.native_hook('PreToolUse',tool_name='Edit',
                      tool_input=dict(file_path=str(helper),old_string='1',new_string='0'))))

    def test_checker_looking_for_project_input_inside_ledger_stays_repairable(self):
        root = self.f.project.resolve()
        (root/'notices.csv').write_text('hello\n')
        self.begin_review_session('Use notices.csv to deliver answer. Automatic approval authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/read.py')
        helper = self.f.state/'checks/read.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nroot = Path(__file__).resolve().parent.parent\n'
                          'assert (root/"notices.csv").read_text()=="hello\\n"\n')
        result = self.stamp(self.f.view())
        self.assertNotEqual(result.returncode,0,result.stdout)
        self.assertIn('AC-1|BROKEN|',result.stdout)
        self.assertIn('project root',result.stdout)
        self.assertFalse((self.f.state/'check_freeze').exists())
        helper.write_text(helper.read_text().replace('Path(__file__).resolve().parent.parent','Path.cwd()'))
        self.assertEqual(self.stamp(self.f.view()).returncode,0)
        for name in ('notices.csv','answer'):
            action = self.native_hook('PreToolUse',tool_name='Write',
                         tool_input=dict(file_path=str(self.f.state/name),content='fake'))
            self.assertIn('project root',str(action))
        self.assertEqual(self.native_hook('PreToolUse',tool_name='Write',
                         tool_input=dict(file_path=str(self.f.state/'checks/other.py'),content='pass')),{})

    def test_an_open_check_task_still_freezes_the_internal_checker(self):
        self.begin_review_session('Prepare answer and check the records. Automatic approval authorized.')
        self.author(dict(context=self.f.view()),check='python3 -I .goal/checks/check_index.py')
        helper = self.f.state/'checks/check_index.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("answer").read_text()=="correct"\n')
        plan = self.f.state/'work-plan.md'
        plan.write_text(plan.read_text()+'- [ ] T2 Acceptance check | owner=controller | files=.goal/checks/check_index.py\n')
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('.goal/checks/check_index.py=', (self.f.state/'check_freeze').read_text())
        self.assertIn('frozen',str(self.native_hook('PreToolUse',tool_name='Edit',
                      tool_input=dict(file_path=str(helper),old_string='correct',new_string='fake'))))

    def test_javascript_checker_crash_is_not_a_product_failure(self):
        import shutil
        if not shutil.which('node'):
            self.skipTest('node unavailable')
        self.author(self.entry(), check='node .goal/checks/check.cjs')
        helper = self.f.state/'checks/check.cjs'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text("console.log(undefined.values)\n")
        result = self.stamp(self.f.view())
        self.assertIn('AC-1|BROKEN|', result.stdout)
        self.assertIn('TypeError', result.stdout)
        self.assertFalse(self.f.view()['stamped'])
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        helper.write_text("const assert = require('node:assert'); assert(false, 'product failed')\n")
        result = self.stamp(self.f.view())
        self.assertIn('AC-1|FAIL|', result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_probe_protocol_rejects_missing_evidence_even_on_exit_zero(self):
        self.author(self.entry(), check='python3 -I .goal/checks/check.py')
        helper = self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        for marker in ('SELFTEST FAIL: accepted invalid input', 'GOAL_EVIDENCE_MISSING: no reader',
                       'GOAL_PERMISSION_REQUIRED: inaccessible source'):
            helper.write_text(f'print({marker!r})\n')
            result = self.stamp(self.f.view())
            self.assertIn('AC-1|BROKEN|', result.stdout)
            self.assertIn(marker, result.stdout)
            self.assertFalse(self.f.view()['stamped'])

    def test_expected_exit_rejects_case_report_before_check_or_approval(self):
        self.author(self.entry(), check='python3 -I .goal/checks/check.py')
        helper=self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('print("SHOULD_NOT_RUN")\nraise SystemExit(1)\n')
        goal=self.f.state/'goal.md'
        draft=goal.read_text()
        goal.write_text(draft.replace('expected: exit=0','expected: exit=0 GOAL_CASES all=tap failed=-'))
        result=self.stamp(self.f.view())
        self.assertIn('AC-1|BROKEN|',result.stdout)
        self.assertIn('stdout',result.stdout)
        self.assertNotIn('integer expression',result.stderr)
        self.assertNotIn('SHOULD_NOT_RUN',result.stdout)
        direct=subprocess.run(['bash',str(ROOT/'scripts/goal_ctl.sh'),'stamp','--project',str(self.f.project),'--auto'],
                              capture_output=True,text=True)
        self.assertNotEqual(direct.returncode,0)
        self.assertIn('AC-1',direct.stderr)
        self.assertFalse(self.f.view()['stamped'])
        goal.write_text(draft.replace('| check:', '| initial: fail | check:'))
        helper.write_text('print("GOAL_CASES all=tap failed=tap")\nraise SystemExit(1)\n')
        result=self.stamp(self.f.view())
        self.assertIn('AC-1|FAIL|',result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_empty_or_inconsistent_named_cases_cannot_freeze_a_false_pass(self):
        self.author(self.entry(), check='python3 -I .goal/checks/check.py')
        helper = self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        for report in ('all= failed=-', 'all=one failed=one', 'all=one,one failed=-', 'all=x failed=y'):
            helper.write_text(f'print("GOAL_CASES {report}")\n')
            result = self.stamp(self.f.view())
            self.assertIn('AC-1|BROKEN|', result.stdout)
            self.assertIn('GOAL_CASES', result.stdout)
            self.assertFalse(self.f.view()['stamped'])
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        helper.write_text('print("GOAL_CASES all=x,y failed=y")\nraise SystemExit(1)\n')
        result = self.stamp(self.f.view())
        self.assertIn('AC-1|FAIL|', result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_current_missing_evidence_retires_old_pass_and_can_be_remeasured(self):
        self.author(self.entry(), check='python3 -I .goal/checks/check.py')
        helper = self.f.state/'checks/check.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text("import os\nif os.getenv('TEST_NO_ACCESS'): print('GOAL_PERMISSION_REQUIRED: reader unavailable')\n")
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        before = self.f.view()
        verify = shlex.split(before['verify_current'])
        subprocess.run(verify, check=True, capture_output=True)
        denied = subprocess.run(verify, capture_output=True, text=True, env=dict(os.environ, TEST_NO_ACCESS="1"))
        self.assertNotEqual(denied.returncode, 0)
        handoff = json.loads(denied.stdout.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual(handoff['execution_route']['reason_code'], 'missing-permission')
        self.assertEqual(handoff['measurement_issues'], {'AC-1':'permission'})
        view = self.f.view()
        self.assertEqual(view['next'], 'resolve-check-evidence')
        self.assertEqual(view['execution_route']['reason_code'], 'missing-permission')
        self.assertNotIn('deliver', view.get('submissions', {}))
        self.assertEqual(view['verify_current'], before['verify_current'])
        subprocess.run(verify, check=True, capture_output=True)
        self.assertNotIn('measurement_issues', self.f.view()['loop_feedback'])
        self.assertEqual(self.f.view()['next'], 'review-and-submit-close')

    def test_application_exception_is_not_a_checker_crash(self):
        self.author(self.entry(), check='python3 .goal/checks/integration.py')
        helper = self.f.state/'checks/integration.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('import runpy\nrunpy.run_path("app.py")\n')
        (self.f.project/'app.py').write_text('print({}["required"])\n')
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('AC-1|FAIL|',result.stdout)
        self.assertIn('KeyError',result.stdout)

    def test_application_regex_error_is_not_a_checker_crash(self):
        self.author(self.entry(), check='python3 .goal/checks/integration.py')
        helper = self.f.state/'checks/integration.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('import runpy\nrunpy.run_path("app.py")\n')
        (self.f.project/'app.py').write_text('import re\nre.search(r"(?i)one|(?i)two", "one")\n')
        goal = self.f.state/'goal.md'
        goal.write_text(goal.read_text().replace('| check:', '| initial: fail | check:'))
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('AC-1|FAIL|', result.stdout)
        self.assertIn('PatternError', result.stdout)

    def test_isolated_inline_import_fails_before_approval_and_preserves_the_cause(self):
        module = self.f.project/'invoice_math.py'
        module.write_text('net = 7\n')
        inline = 'python3 -BI -c "import inspect, invoice_math; assert invoice_math.net == 7; # '+'x'*250+'"'
        self.author(self.entry(), check=inline)
        contract = self.f.state/'goal.md'
        draft = contract.read_bytes()
        broken = self.stamp(self.f.view())
        self.assertIn("ModuleNotFoundError: No module named 'invoice_math'", broken.stdout)
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn('AC-1', broken.stderr)
        self.assertIn('runpy.run_path', broken.stderr)
        self.assertEqual(contract.read_bytes(), draft)
        fixed = """python3 -BI -c "import runpy; assert runpy.run_path('invoice_math.py')['net'] == 7" """
        contract.write_text(contract.read_text().replace(inline, fixed.strip()))
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)

    def test_missing_internal_checker_is_not_stamped_until_written_and_calibrated(self):
        root, state = self.f.project, self.f.state
        self.begin_review_session('Repair answer. Automatic approval is authorized.')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/verify.py')
        (state/'work-plan.md').write_text(
            '- [ ] T1 answer | owner=controller | files=answer,.goal/checks/verify.py\n')
        view = self.f.view()
        issue = view['submissions']['stamp']['repair_before_stamp']
        self.assertIn('.goal/checks/verify.py', issue)
        self.assertIn('PENDING', issue)
        self.assertFalse((state/'check_freeze').exists())
        draft = (state/'goal.md').read_bytes()
        refused = self.stamp(view)
        self.assertNotEqual(refused.returncode, 0, refused.stdout+refused.stderr)
        self.assertIn('.goal/checks/verify.py', refused.stderr)
        self.assertEqual((state/'goal.md').read_bytes(), draft)
        self.assertFalse((state/'check_freeze').exists())
        helper = state/'checks/verify.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("answer").read_bytes() == b"correct"\n')
        current = self.f.view()
        self.assertNotIn('repair_before_stamp', current['submissions']['stamp'])
        stamped = self.stamp(current)
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        self.assertIn('.goal/checks/verify.py=', (state/'check_freeze').read_text())
        self.assertEqual(self.f.execute(self.f.view(), 'verify').returncode, 0)

    def test_direct_stamp_refuses_missing_internal_checker(self):
        root, state = self.f.project, self.f.state
        first = self.f.view()
        self.assertEqual(first['next'], 'initialize-ledger')
        self.f.execute(first, 'init')
        self.author(dict(context=self.f.view()), check='python3 -I .goal/checks/verify.py')
        (state/'work-plan.md').write_text(
            '- [ ] T1 answer | owner=controller | files=answer,.goal/checks/verify.py\n')
        draft = (state/'goal.md').read_bytes()
        command = ['bash', str(ROOT/'scripts/goal_ctl.sh'), 'stamp', '--project', str(root)]
        refused = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertNotEqual(refused.returncode, 0, refused.stdout+refused.stderr)
        self.assertIn('.goal/checks/verify.py', refused.stderr)
        self.assertIn('PENDING', refused.stderr)
        self.assertEqual((state/'goal.md').read_bytes(), draft)
        self.assertFalse((state/'check_freeze').exists())
        helper = state/'checks/verify.py'
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('from pathlib import Path\nassert Path("answer").read_bytes() == b"correct"\n')
        accepted = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(accepted.returncode, 0, accepted.stdout+accepted.stderr)
        self.assertIn('.goal/checks/verify.py=', (state/'check_freeze').read_text())

    def test_isolated_business_assertion_and_missing_deliverable_can_still_be_repaired(self):
        self.author(self.entry(), check='python3 -BI -c "import runpy; runpy.run_path(\'later.py\')"')
        result = self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('FileNotFoundError', result.stdout)
        self.assertTrue(self.f.view()['stamped'])

    def test_split_draft_check_prompts_repair_before_advertising_stamp(self):
        self.begin_review_session('Deliver the exact word correct in answer.')
        inline = "python3 -I -c 'from pathlib import Path\nassert Path(\"answer\").read_text()==\"correct\"'"
        self.author(dict(context=self.f.view()), check=inline)
        state = self.f.state
        contract = state/'goal.md'
        original = contract.read_bytes()
        issue = self.f.view()['submissions']['stamp']['repair_before_stamp']
        self.assertIn('AC-1', issue)
        self.assertIn('.goal/checks/', issue)
        for path in (contract, state/'work-plan.md'):
            notice = self.native_hook('PostToolUse', tool_name='Edit',
                                      tool_input=dict(file_path=str(path)))['hookSpecificOutput']
            self.assertNotIn('permissionDecision', notice)
            self.assertEqual(notice['additionalContext'], issue)
            self.assertNotIn('goal_context.py', issue)
        self.assertEqual(contract.read_bytes(), original)
        self.assertFalse((state/'check_freeze').exists())
        contract.write_text(contract.read_text().replace("Path\nassert", "Path; assert"))
        view = json.loads(subprocess.check_output([sys.executable, '-I', str(SCRIPT), 'show',
                                                  str(self.f.project)], timeout=15))
        current = view['submissions']['stamp']
        self.assertNotIn('repair_before_stamp', current)
        notice = self.native_hook('PostToolUse', tool_name='Edit', tool_input=dict(file_path=str(contract)))
        self.assertEqual(notice['hookSpecificOutput']['additionalContext'].splitlines()[-1], current['command'])

    def test_multiline_smoke_identifies_a_frozen_script_repair(self):
        assertion = 'from pathlib import Path\nassert Path("answer").read_bytes() == b"correct"'
        inline = "python3 -c '"+assertion+"'"
        self.author(self.entry(), check=inline)
        contract = self.f.state/'goal.md'
        broken = self.stamp(self.f.view())
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn('AC-1|BROKEN|', broken.stdout)
        self.assertIn('check: `python3 .goal/checks/AC-1.py`', broken.stdout)
        self.assertIn('approved: PENDING', contract.read_text())
        helper = self.f.state/'checks/AC-1.py'
        helper.parent.mkdir()
        helper.write_text(assertion+'\n')
        contract.write_text(contract.read_text().replace(inline, 'python3 .goal/checks/AC-1.py'))
        repaired = self.stamp(self.f.view())
        self.assertEqual(repaired.returncode, 0, repaired.stdout+repaired.stderr)
        self.assertIn('.goal/checks/AC-1.py=', (self.f.state/'check_freeze').read_text())
        (self.f.project/'answer').write_bytes(b'wrong')
        checked = self.f.execute(self.f.view(), 'verify', expected=2)
        self.assertEqual(checked.returncode, 2)
        self.assertIn('AC-1|FAIL|', checked.stdout)

    def test_mutating_smoke_does_not_stamp(self):
        self.author(self.entry())
        (self.f.project/'check.py').write_text('from pathlib import Path\nPath("answer").write_bytes(b"changed")\n')
        result=self.stamp(self.f.view())
        self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
        self.assertIn('check-mutated-tree', result.stdout+result.stderr)
        self.assertIn('approved: PENDING', (self.f.state/'goal.md').read_text())

    def test_entry_preserves_manual_approval_marker_without_auto_flag(self):
        entered=self.entry(auto=False); self.author(entered)
        result=subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'context', '--project', str(self.f.project)],
                              capture_output=True, text=True, timeout=15)
        view=json.loads(result.stdout)
        self.assertNotIn('--auto', view['submissions']['stamp']['command'])
        self.assertIn('approved: PENDING', (self.f.state/'goal.md').read_text())
        manual=self.stamp(view)
        self.assertEqual(manual.returncode, 0, manual.stdout+manual.stderr)
        approved=next(line for line in (self.f.state/'goal.md').read_text().splitlines() if line.startswith('approved:'))
        self.assertNotIn(' auto', approved)

    def test_numeric_contract_keeps_explicit_observed_counts(self):
        self.author(self.entry(), check='printf 1')
        path=self.f.state/'goal.md'
        path.write_text(path.read_text().replace('expected: exit=0', 'probe: `true` | expected: >=1'))
        stamped=self.stamp(self.f.view())
        self.assertEqual(stamped.returncode, 0, stamped.stdout+stamped.stderr)
        (self.f.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        view=self.f.view()
        self.assertIsNone(view['close_input']['measured_template'])
        self.assertIn('checks_pass', view['submissions']['close']['template'])
        request=dict(progress='yes', exit_signal='yes', adversarial='clear',
                     adversarial_note='Actual printf check returned1; reviewed fixed numeric expectation and probe.',
                     checks_pass=1, checks_fail=0, checks_unverifiable=0)
        result=subprocess.run([sys.executable, '-I', str(SCRIPT), 'submit', str(self.f.project),
                               view['revision'], 'close', '--auto', '--input', '-'],
                              input=json.dumps(request), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('"completion_verified": true', result.stdout)

    def test_enter_from_real_shaped_prompt_keeps_earliest_origin(self):
        host_spec=importlib.util.spec_from_file_location('submit_host_fixture', ROOT/'scripts/goal_host.py')
        host=importlib.util.module_from_spec(host_spec); host_spec.loader.exec_module(host)
        hook = host.hook(dict(hook_event_name='UserPromptSubmit', session_id='explicit-prompt-fixture',
                              cwd=str(self.f.project), prompt='/goal-loop deliver answer'), 'codex')
        command = shlex.join([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter',
                              str(self.f.project.resolve()), '--context'])
        self.assertIn(command, hook['hookSpecificOutput']['additionalContext'])
        result=subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'enter',
                               str(self.f.project), '120', '--context'], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        value=json.loads(result.stdout)
        self.assertEqual(value['host']['session'], 'explicit-prompt-fixture')
        self.assertEqual(value['context']['budget_scope'], 'host-prompt-entry')

    def test_entry_reports_context_store_errors_through_normal_host_error_path(self):
        from unittest import mock
        host_spec=importlib.util.spec_from_file_location('submit_host_error_fixture', ROOT/'scripts/goal_host.py')
        host=importlib.util.module_from_spec(host_spec); host_spec.loader.exec_module(host)
        context=host.module('goal_context')
        argv=['goal_host.py', 'begin', str(self.f.project), 'codex', 'explicit-error-fixture', '120', '--context']
        load = host.module
        with mock.patch.object(sys, 'argv', argv), \
             mock.patch.object(host, 'module', side_effect=lambda name: context if name == 'goal_context' else load(name)), \
             mock.patch.object(context, 'show', side_effect=context.store.StoreError('ledger-view-mismatch')):
            with self.assertRaisesRegex(ValueError, 'ledger-view-mismatch'):
                host.main()


if __name__ == '__main__': unittest.main()
