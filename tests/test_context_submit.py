"""Submit real judgments against one observed version, without a refresh hop."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/'scripts/goal_context.py'
spec = importlib.util.spec_from_file_location('submit_context_fixture', ROOT/'tests/test_context_actions.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class ContextSubmit(unittest.TestCase):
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
        self.assertEqual(set(entry['template']), set(self.judgment()))
        self.assertTrue(all(value is None for value in entry['template'].values()))

    def test_passing_check_hands_current_submit_command_to_the_controller(self):
        output = self.f.execute(self.f.view(), 'verify').stdout
        offer = json.loads(output.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual(offer['next'], 'review-and-submit-close')
        self.assertEqual(self.f.view()['next'], offer['next'])
        self.assertEqual(offer['other_checks'], [])
        self.assertEqual(set(offer['submit']['fields']), set(self.judgment()))
        result = subprocess.run(shlex.split(offer['submit']['command']), input=json.dumps(self.judgment()),
                                text=True, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(self.receipt(result)['completion_verified'])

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
        for key, value in [('receipt', 'no'), ('operation_id', 'another-id'), ('checks_source', None)]:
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
            result = self.submit(self.f.view(), dict(progress='yes', exit_signal='no'))
            self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
            view = self.f.view()
            self.assertEqual(view['next'], next_step)
            self.assertEqual(view['loop_feedback']['open_checks'], ['AC-1'])
            self.assertEqual(view['loop_feedback']['no_gain_streak'], index)
        (self.f.project/'answer').write_text('correct')
        changed = self.f.view()
        self.assertFalse(changed['loop_feedback']['artifact_current'])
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
    def setUp(self):
        self.f=fixtures.ContextActions(); self.f.setUp(); self.addCleanup(self.f.doCleanups)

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

    def test_ordinary_decision_links_tool_and_next_measurement_for_review(self):
        entry = self.entry(seconds=None)
        self.author(entry)
        self.assertEqual(self.stamp(self.f.view()).returncode, 0)
        target = self.f.project/'answer'
        target.write_text('wrong')
        for _ in range(2):
            returned = self.f.execute(self.f.view(), 'verify', expected=2)
        decision = json.loads(returned.stdout.split('CONTEXT: FEEDBACK ')[1])['decision']
        common = dict(session_id=entry['host']['session'], cwd=str(self.f.project), tool_name='Edit',
                      tool_use_id='native-edit-1', tool_input=dict(file_path=str(target)))
        def hook(kind, **fields):
            subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'hook', '--backend', 'codex'],
                input=json.dumps(dict(common, hook_event_name=kind, **fields)), text=True, capture_output=True, check=True)
        hook('PreToolUse')
        target.write_text('correct')
        hook('PostToolUse')
        hook('PostToolUse')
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
        self.assertEqual((event['next']['kind'], event['next']['tool_use_id']), ('Edit', 'native-edit-1'))
        self.assertTrue(event['next']['ok'])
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

    def test_single_submission_smokes_then_stamps_original_contract(self):
        self.author(self.entry()); view=self.f.view(); result=self.stamp(view)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('GATE: VERIFY AC-1|PASS|', result.stdout)
        self.assertRegex((self.f.state/'goal.md').read_text(), r'approved: [0-9a-f]+')
        self.assertTrue(self.f.view()['stamped'])

    def test_failing_business_criterion_can_be_stamped_before_its_repair(self):
        self.author(self.entry()); (self.f.project/'answer').write_bytes(b'wrong')
        result=self.stamp(self.f.view())
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('GATE: VERIFY AC-1|FAIL|', result.stdout)
        self.assertRegex((self.f.state/'goal.md').read_text(), r'approved: [0-9a-f]+')
        self.assertNotIn('GATE: GO ', result.stdout)

    def test_broken_smoke_does_not_stamp(self):
        self.author(self.entry(), check='missing_smoke_executable_379d9')
        result=self.stamp(self.f.view())
        self.assertNotEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('|BROKEN|', result.stdout)
        self.assertIn('approved: PENDING', (self.f.state/'goal.md').read_text())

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
        host.hook(dict(hook_event_name='UserPromptSubmit', session_id='explicit-prompt-fixture',
                       cwd=str(self.f.project), prompt='/goal-loop deliver answer'), 'codex')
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
        with mock.patch.object(sys, 'argv', argv), mock.patch.object(host, 'module', return_value=context), \
             mock.patch.object(context, 'show', side_effect=context.store.StoreError('ledger-view-mismatch')):
            with self.assertRaisesRegex(ValueError, 'ledger-view-mismatch'):
                host.main()


if __name__ == '__main__': unittest.main()
