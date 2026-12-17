"""Consume only emitted maps through the real controller, recovery and Gate."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('context_commit_fault', ROOT/'tests/test_close_commit.py')
faults = importlib.util.module_from_spec(spec); spec.loader.exec_module(faults)


class ContextActions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='goal-context-actions-')
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.state = self.project/'.goal'

    def view(self):
        result = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'context', '--project', str(self.project), '--auto'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return json.loads(result.stdout)

    def execute(self, view, action, expected=0, env=None):
        command = view['actions'][action]['command']
        self.assertIsNotNone(command, view['actions'][action])
        result = subprocess.run(shlex.split(command), capture_output=True, text=True, env=env, timeout=20)
        if expected is not None:
            self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result

    def initialize(self, *, checker=None, answer=b'correct', extra_checks=''):
        first = self.view()
        self.assertEqual(first['next'], 'initialize-ledger')
        self.execute(first, 'init')
        initial = self.view()
        self.assertEqual(initial['next'], 'author-contract-and-smoke')
        self.assertFalse((self.state/'goal.md').exists())
        contract = initial['author_contract']['template'].replace('<outcome>', 'deliver the answer').replace(
            '<yes/no statement>', 'answer matches the independent expectation').replace('<command>', 'python3 check.py')
        (self.state/'goal.md').write_text(contract.replace('\n## Approval', extra_checks+'\n## Approval'))
        default_checker = 'from pathlib import Path\nraise SystemExit(0 if Path("answer").read_bytes()==b"correct" else 1)\n'
        (self.project/'check.py').write_text(default_checker if checker is None else checker)
        (self.project/'answer').write_bytes(answer)
        (self.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer\n')
        authored = self.view()
        self.execute(authored, 'verify')
        self.execute(self.view(), 'stamp')

    def test_same_artifact_new_measurement_invalidates_its_old_command_not_an_unrelated_read(self):
        self.initialize()
        (self.project/'answer').write_bytes(b'wrong')
        self.execute(self.view(), 'verify', 2)
        old = self.view()
        self.assertEqual(self.view()['revision'], old['revision'])
        self.execute(old, 'verify', 2)
        current = self.view()
        self.assertEqual(old['execution_route']['artifact'], current['execution_route']['artifact'])
        self.assertNotEqual(old['revision'], current['revision'])
        self.assertIn('stale-context', self.execute(old, 'verify', 4).stderr)

    def test_unknown_or_corrupt_feedback_is_preserved_and_cannot_mint_business_steps(self):
        self.initialize()
        path = self.state/'evidence/verification-feedback.json'
        for raw in (b'{oops', b'{"source":"future","version":9,"observations":[]}'):
            path.write_bytes(raw)
            view = self.view()
            self.assertEqual(view['execution_route']['action'], 'wait')
            self.assertNotIn('verify_current', view)
            self.assertNotIn('verify',view['actions'])
            self.execute(view, 'status')
            self.assertEqual(path.read_bytes(), raw)

    def test_context_without_auto_preserves_unapproved_initial_entry(self):
        for flags in ([], ['--brief']):
            result = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'context',
                                     '--project', str(self.project), *flags],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            view = json.loads(result.stdout)
            self.assertEqual(view['next'], 'initialize-ledger')
            self.assertNotIn('--auto', view['actions']['init']['command'])

    def test_first_action_and_stale_observation_have_distinct_decisions(self):
        prepare = self.view()['execution_route']
        self.assertEqual(prepare['action'], 'prepare')
        self.initialize()
        first = self.view()
        self.assertEqual(first['execution_route']['action'], 'implement')
        self.assertEqual(first['execution_route']['target'], 'AC-1')
        self.assertEqual(first['execution_route'], self.view()['execution_route'])
        self.execute(first, 'verify')
        (self.project/'answer').write_text('wrong')
        stale = self.view()
        self.assertEqual(stale['execution_route']['action'], 'verify')
        self.assertNotIn('next_command', stale)
        self.assertNotIn('deliver', stale.get('submissions', {}))
        self.execute(stale, 'verify', expected=2)
        current = self.view()['execution_route']
        self.assertEqual((current['action'], current['target']), ('repair', 'AC-1'))

    def test_verify_routes_repeated_failure_before_the_first_close(self):
        self.initialize()
        (self.project/'answer').write_bytes(b'wrong')
        view = self.view()
        first = self.execute(view, 'verify', expected=2)
        self.assertIn('GATE: VERIFY AC-1|FAIL|', first.stdout)
        self.assertEqual(self.view()['loop_feedback']['observations'], 1)
        second = self.execute(self.view(), 'verify', expected=2)
        self.assertIn('change-approach-on-open-check', second.stdout)
        current = self.view()
        self.assertEqual(current['next'], 'change-approach-on-open-check')
        self.assertEqual(current['loop_feedback']['observations'], 2)
        self.assertEqual(current['iteration'], '0')

    def test_pending_external_result_preserves_an_independent_local_repair(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        queries = Path(directory.name)/'status-queries'
        (self.project/'status.py').write_text(
            'import sys\nfrom pathlib import Path\n'
            f'with Path({str(queries)!r}).open("a") as log: print(sys.argv[1], file=log)\n'
            'raise SystemExit(75)\n')
        extra = ('- AC-2 | registered response | check: `true` | external: `python3 status.py ticket-47` | '
                 'window: 600 | expected: exit=0\n')
        self.initialize(extra_checks=extra)
        (self.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        (self.project/'answer').write_text('wrong')
        failed = self.execute(self.view(), 'verify', expected=2)
        fixing = json.loads(failed.stdout.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual((fixing['action'], fixing['open_checks']), ('repair', ['AC-1']))
        (self.project/'answer').write_text('correct')
        checked = self.execute(self.view(), 'verify')
        pending = json.loads(checked.stdout.split('CONTEXT: FEEDBACK ')[1])
        self.assertEqual(pending['next'], 'wait-for-external-result')
        self.assertIn('AC-2', pending['external_pending'])
        self.assertNotIn('deliver', pending)
        lookups = queries.read_text().splitlines()
        self.assertTrue(lookups)
        self.assertEqual(set(lookups), {'ticket-47'})
        self.execute(self.view(), 'verify')
        self.assertEqual(queries.read_text().splitlines(), lookups)

    def test_overlapping_verify_waits_for_the_one_running_checker(self):
        # The counter is outside the scoped artifact and protected ledger.
        with tempfile.TemporaryDirectory() as directory:
            count = Path(directory)/'calls'
            checker = (f'from pathlib import Path\nimport time\np=Path({str(count)!r})\n'
                       'p.open("a").write("one\\n")\ntime.sleep(.45)\n')
            self.initialize(checker=checker)
            count.unlink(missing_ok=True)
            command = shlex.split(self.view()['verify_current'])
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as active:
                for _ in range(400):
                    if count.exists() or active.poll() is not None:
                        break
                    time.sleep(.01)
                concurrent = subprocess.run(command, capture_output=True, text=True)
                output, error = active.communicate(timeout=15)
            self.assertEqual(active.returncode, 0, output+error)
            self.assertEqual((concurrent.returncode, count.read_text().splitlines()), (75, ['one']))
            self.assertIn('in flight', concurrent.stdout)

    def test_verify_tracks_local_progress_and_keeps_judged_criteria_in_a_mixed_contract(self):
        checker = ('from pathlib import Path\n'
                   'cases = list("abcdefgh")\n'
                   'failed = cases[:int(Path("answer").read_text())]\n'
                   'print("GOAL_CASES all=" + ",".join(cases) + " failed=" + (",".join(failed) or "-"))\n'
                   'raise SystemExit(bool(failed))\n')
        extra = ('- AC-2 | metric floor | check: `printf "1\\n"` | expected: <=2\n'
                 '- AC-3 | review the wording | check: `cat answer` | expected: judged\n')
        self.initialize(checker=checker, answer=b'0', extra_checks=extra)
        for count in (8, 8, 4):
            (self.project/'answer').write_text(str(count))
            reply = self.execute(self.view(), 'verify', expected=2)
            self.assertIn('GATE: VERIFY AC-2|PASS|', reply.stdout)
            self.assertIn('GATE: VERIFY AC-3|SKIP|judged', reply.stdout)
        current = self.view()
        view = current['loop_feedback']
        self.assertEqual((view['trend'], view['open_checks'], view['other_checks']), ('advanced', ['AC-1'], ['AC-3']))
        self.assertEqual(view['failing_cases'], {'AC-1': list('abcd')})
        self.assertEqual(current['next'], 'repair-open-check')
        self.assertIn('checks_unverifiable', current['submissions']['close']['template'])
        (self.project/'answer').write_bytes(b'0')
        self.assertFalse(self.view()['loop_feedback']['artifact_current'])
        result = self.execute(self.view(), 'verify')
        final = self.view()
        self.assertEqual(final['loop_feedback']['other_checks'], ['AC-3'])
        self.assertEqual(final['next'], 'review-remaining-criteria-and-close')
        handoff = json.loads(result.stdout.split('CONTEXT: FEEDBACK ')[1])
        review = handoff['submit']['review']
        self.assertEqual(review['iteration'], 1)
        self.assertTrue(review['requirements'][0]['criterion'].startswith('- AC-3 '))
        self.assertIn('independent verdict', review['requirements'][0]['action'])
        self.assertFalse(final['claim_current'])

    def test_current_review_goes_to_the_original_gate_and_changed_artifact_needs_fresh_review(self):
        self.initialize(checker='from pathlib import Path\nassert Path("answer").read_text().startswith("answer")\n',
                        answer=b'answer one',
                        extra_checks='- AC-2 | verify the phrasing | check: `cat answer` | expected: judged\n')
        (self.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')

        def verify():
            result = self.execute(self.view(), 'verify')
            return json.loads(result.stdout.split('CONTEXT: FEEDBACK ')[1])

        def bind(review):
            digest = hashlib.sha256((self.project/'answer').read_bytes()).hexdigest()
            row = review['bind']['rows']['AC-2'].replace('<PASS or FAIL>', 'PASS').replace(
                '<observation>', 'Read answer and confirmed its phrasing.').replace(
                '<project-relative file>', 'answer').replace('<sha256>', digest)
            reply = subprocess.run(shlex.split(review['bind']['command']), input=row+'\n',
                                   capture_output=True, text=True, timeout=20)
            self.assertEqual(reply.returncode, 0, reply.stderr)

        review = verify()['submit']['review']
        self.assertEqual(review['requirements'][0]['status'], 'missing')
        bind(review)
        self.assertEqual(self.view()['next'], 'review-and-submit-close')
        self.assertNotIn('review', verify()['submit'])

        (self.project/'answer').write_text('answer two')
        review = verify()['submit']['review']
        self.assertEqual(review['requirements'][0]['status'], 'stale')
        bind(review)
        ready = verify()
        self.assertEqual(ready['next'], 'review-and-submit-close')
        reply = subprocess.run(shlex.split(ready['submit']['command']), input=json.dumps(dict(
            checks_pass=2, checks_fail=0, checks_unverifiable=0, progress='yes', exit_signal='yes',
            adversarial='clear', adversarial_note='Verified the complete answer against the goal.')),
            capture_output=True, text=True, timeout=30)
        self.assertEqual(reply.returncode, 0, reply.stdout+reply.stderr)
        self.assertTrue(json.loads(reply.stdout.splitlines()[-1])['completion_verified'])

    def test_a_shrinking_metric_gap_allows_repair_while_a_flat_gap_stalls(self):
        self.initialize(checker='from pathlib import Path\nassert Path("answer").read_text().isdigit()\n',
                        answer=b'0',
                        extra_checks='- AC-2 | At most one unmatched item | check: `cat answer` | expected: <=1\n')
        observed = []
        for value in (12, 8, 4, 2, 2, 2, 2, 1):
            (self.project/'answer').write_text(str(value))
            result = self.execute(self.view(), 'verify', expected=0 if value == 1 else 2)
            report = json.loads(result.stdout.split('CONTEXT: FEEDBACK ')[1])
            observed.append(report['action'])
            if value > 1:
                self.assertEqual(report['open_checks'], ['AC-2'])
        self.assertEqual(observed, ['repair']*4 + ['change-approach', 'diagnose', 'report-gap', 'account'])
        self.assertTrue(self.view()['pending'])
        self.assertNotIn('deliver', self.view()['submissions'])

    def request(self, *, claim='yes', correct=True, expected_step='close-unbooked-wave'):
        (self.project/'answer').write_bytes(b'correct' if correct else b'wrong')
        (self.state/'work-plan.md').write_text('- [x] T1 answer | owner=controller | files=answer\n')
        view = self.view()
        self.assertEqual(view['next'], expected_step)
        self.assertEqual(view['execution_route']['action'],'verify')
        self.assertIsNone(view['actions']['close']['command'])
        self.assertIsNone(view['close_input']['template']['checks_pass'])
        self.assertIsNone(view['close_input']['template']['adversarial'])
        check = self.execute(view, 'verify', expected=0 if correct else 2)
        request = view['close_input']['template']
        request.update(checks_pass=1 if correct else 0, checks_fail=0 if correct else 1, checks_unverifiable=0,
                       progress='yes', exit_signal=claim, adversarial='clear',
                       adversarial_note='Independent exact-byte check: '+check.stdout.strip())
        path = Path(view['close_input']['path']); path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(request))
        return self.view(), request

    def test_single_task_from_empty_project_through_fresh_final_receipt(self):
        self.initialize()
        view, request = self.request()
        before = {str(p): p.read_bytes() for p in self.state.rglob('*') if p.is_file()}
        repeated = self.view()
        self.assertEqual(view['revision'], repeated['revision'])
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.state.rglob('*') if p.is_file()})
        result = self.execute(view, 'close')
        self.assertIn('GATE: GO ', result.stdout)
        final = self.view()
        self.assertEqual(final['next'], 'verify-gate-and-deliver')
        self.assertNotIn('close', final['actions'])
        replay = self.execute(final, 'retry-close')
        self.assertIn('CTL: REPLAY operation='+request['operation_id'], replay.stdout)
        self.assertNotIn('GATE: GO ', replay.stdout)
        receipt = json.loads(self.execute(self.view(), 'receipt').stdout)
        self.assertTrue(receipt['completion_verified'])
        self.assertEqual({k: v['result'] for k, v in receipt['checks'].items()}, {'audit': 0, 'gate': 0})

    def test_claims_without_evidence_or_with_bad_product_cannot_go(self):
        self.initialize()
        view, request = self.request(correct=False)
        # Even dishonest submitted counts cannot bypass the real named check.
        request.update(checks_pass=999, checks_fail=0)
        Path(view['close_input']['path']).write_text(json.dumps(request))
        from scripts import goal_context as ctx
        current = self.view()
        self.assertNotIn('close', current['actions'])
        with self.assertRaisesRegex(ValueError,'unavailable'):
            ctx.run(self.project, current['revision'], 'close', True)
        self.assertIn('iteration=0\n',(self.state/'state.rec').read_text())
        # The underlying manual controller still has to reject dishonest
        # counts even when no mapped business step is available.
        _, args = ctx.close_input(self.project, self.state, ctx.store.verify_views(self.state),
                                  dict(iteration=0), (self.state/'goal.md').read_text(),
                                  (self.state/'work-plan.md').read_text())
        result = subprocess.run(['bash',str(ROOT/'scripts/goal_ctl.sh'),*args],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode,2,result.stdout+result.stderr)
        self.assertNotIn('GATE: GO ', result.stdout)
        self.assertIn('open-FAIL:AC-1', result.stderr)
        final = self.view()
        self.execute(final, 'receipt', expected=2)

    def test_changed_product_request_and_evidence_reject_old_actions(self):
        self.initialize()
        view, request = self.request()
        (self.project/'answer').write_bytes(b'changed')
        self.assertIn('stale-context', self.execute(view, 'close', expected=4).stderr)
        (self.project/'answer').write_bytes(b'correct')
        fresh = self.view()
        request['adversarial_note'] += ' changed after map'
        Path(fresh['close_input']['path']).write_text(json.dumps(request))
        self.assertIn('stale-context', self.execute(fresh, 'close', expected=4).stderr)
        self.execute(self.view(), 'close')
        final = self.view()
        (self.state/'evidence/raw/1.txt').write_text('invented PASS')
        self.assertIn('ledger-view-mismatch', self.execute(final, 'receipt', expected=4).stderr)

    def recover_case(self, point, committed):
        self.initialize()
        view, request = self.request(claim='yes' if committed else 'no')
        env = faults.CloseCommit.fault_env(self, point)
        # Installing the fault instrument changes the artifact inventory.
        view = self.view()
        interrupted = self.execute(view, 'close', expected=None, env=env)
        self.assertNotEqual(interrupted.returncode, 0)
        recovery = self.view()
        self.assertEqual(recovery['next'], 'recover-ledger')
        self.assertEqual(set(recovery['actions']), {'recover'})
        self.assertEqual(recovery['recovery']['operation_id'], request['operation_id'])
        original = recovery['recovery']['original_arguments']
        self.assertIn(request['adversarial_note'], original)
        self.execute(view, 'close', expected=4)
        self.execute(recovery, 'recover')
        recovered = self.view()
        if committed:
            result = self.execute(recovered, 'retry-close')
            self.assertIn('CTL: REPLAY', result.stdout)
            self.assertEqual(recovered['actions']['retry-close']['parameters']['original_arguments'], original)
            self.assertIn('iteration=1\n', (self.state/'state.rec').read_text())
        else:
            self.assertEqual(recovered['close_input']['values'], request)
            # An unclaimed close returns the original NO-GO, but books once.
            self.execute(recovered, 'close', expected=2)
            self.assertIn('iteration=1\n', (self.state/'state.rec').read_text())

    def test_interruption_before_commit_recovers_original_request(self):
        self.recover_case('generation-published', False)

    def test_interruption_after_commit_replays_original_id_and_arguments(self):
        self.recover_case('pointer-published', True)

    def test_expiry_cannot_consume_an_old_work_or_close_map(self):
        self.initialize()
        view, _ = self.request()
        env = dict(os.environ, GOAL_RUNNER_MONOTONIC_END='1')
        self.assertIn('time-budget-exhausted', self.execute(view, 'close', expected=4, env=env).stderr)
        result = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'context', '--project', str(self.project), '--auto'],
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0, 'an expired inherited cap granted a fresh settlement')

    def test_reusable_graph_maps_auto_without_running_planner_on_show(self):
        self.initialize()
        proposals=self.state/'proposals'
        proposals.mkdir(exist_ok=True)
        graph=dict(version=2,context={},capacity=2,inputs=[],instruments=[],
                   jobs=[dict(id='T'+str(i),files=[name],inputs=[],deps=[],check=['true'])
                         for i,name in enumerate(('answer','second'),1)],final_check=['true'])
        (proposals/'crew.json').write_text(json.dumps(graph))
        view=self.view()
        self.assertEqual(view['execution_input']['template']['mode'],'auto')
        self.assertEqual(view['execution_input']['ready_jobs'],['T1','T2'])
        self.assertFalse(list((self.state/'evidence/crew').glob('*.json')))
        wave=self.execute(view,'begin-wave').stdout.strip()
        evidence=json.loads((self.state/'evidence/crew'/(wave+'.json')).read_bytes())['payload']
        self.assertEqual(evidence['mode'],'inline')
        self.assertEqual(evidence['routing_evidence']['reason'],'worker-permission-unknown')

    def test_automatic_wave_binds_the_selected_obligation_separately_from_jobs_and_rechecks_authority(self):
        (self.project/'second').write_text('ok')
        check = '- AC-2 | second outcome | check: `grep -qx ok second` | expected: exit=0\n'
        self.initialize(extra_checks=check)
        (self.state/'work-plan.md').write_text('- [ ] T1 AC-1 | owner=controller | files=answer\n'
                                               '- [ ] T2 AC-2 | owner=controller | files=second\n')
        (self.project/'second').write_text('missing')
        proposals = self.state/'proposals'
        proposals.mkdir(exist_ok=True)
        graph = dict(version=2,context={},capacity=2,inputs=[],instruments=[],final_check=['true'],
                     jobs=[dict(id='T'+str(i), files=[name], inputs=[], deps=[], check=['true'])
                           for i,name in enumerate(('answer','second'),1)])
        path = proposals/'crew.json'
        path.write_text(json.dumps(graph))
        self.execute(self.view(), 'verify', 2)
        view = self.view()
        self.assertEqual(view['execution_route']['target'], 'AC-2')
        wave = self.execute(view, 'begin-wave').stdout.strip()
        value = json.loads((self.state/'evidence/crew'/(wave+'.json')).read_bytes())['payload']
        route = value['execution_route']
        self.assertEqual(route['target'], 'AC-2')
        self.assertEqual(route['origin_decision'], view['execution_route']['decision_id'])
        self.assertEqual(route['units']['T2']['criteria'], ['AC-2'])
        self.assertEqual(route['units']['T1']['files'], ['answer'])
        self.assertNotEqual(route['units']['T1']['effect_id'], route['units']['T2']['effect_id'])
        self.assertNotIn('begin-wave', self.view()['actions'])
        self.assertIn('stale-context', self.execute(view, 'begin-wave', expected=4).stderr)
        graph['jobs'][1]['deps'] = ['T1']
        graph['jobs'][1]['inputs'] = ['answer']
        path.write_text(json.dumps(graph))
        result = subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_crew.py'), 'event', '--project',
            str(self.project),'--wave',wave,'--task','T2','--event','dispatch'],capture_output=True,text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('stale automatic plan', result.stderr)
        untouched = json.loads((self.state/'evidence/crew'/(wave+'.json')).read_bytes())['payload']
        self.assertIsNone(untouched['jobs']['T2']['dispatch'])

    def test_recorded_wave_maps_plan_begin_prepare_and_missing_native_receipt(self):
        self.initialize()
        entered = subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'begin',
                                  str(self.project), 'codex', 'explicit-test-fixture', '120'],
                                 capture_output=True, text=True, timeout=10)
        self.assertEqual(entered.returncode, 0, entered.stdout+entered.stderr)
        proposals = self.state/'proposals'; proposals.mkdir(exist_ok=True)
        graph = dict(version=1, context={'test': 'action-binding'}, capacity=1, inputs=[], instruments=[],
                     jobs=[dict(id='T1', files=['answer'], deps=[], check=[sys.executable, 'check.py'])],
                     final_check=[sys.executable, 'check.py'])
        (proposals/'crew.json').write_text(json.dumps(graph))
        view = self.view()
        self.assertIsNone(view['actions']['begin-wave']['command'])
        self.assertEqual(json.loads(self.execute(view, 'plan').stdout)['choice'], 'serial')
        request = view['execution_input']['template']; request['mode'] = 'inline'
        Path(view['execution_input']['path']).write_text(json.dumps(request))
        starting = self.view()
        wave = self.execute(starting, 'begin-wave').stdout.strip()
        prepared_view = self.view()
        self.assertEqual(prepared_view['actions']['prepare-T1']['parameters']['wave'], wave)
        self.assertIn('explicit-test-fixture', prepared_view['actions']['prepare-T1']['executes'])
        prepared = json.loads(self.execute(prepared_view, 'prepare-T1').stdout)
        ticket = prepared['ticket']
        next_view = self.view()
        self.assertEqual(next_view['actions']['attach-T1']['parameters']['ticket'], ticket)
        self.assertIsNone(next_view['actions']['attach-T1']['command'], 'missing native evidence was guessed')
        self.assertIn('stale-context', self.execute(starting, 'begin-wave', expected=4).stderr)
        agent = '/root/context-test-fixture/T1'
        launch, terminal = proposals/'launch.json', proposals/'terminal.json'
        launch.write_text(json.dumps({'task_name':agent}))
        request['receipts'] = {'T1':{'launch':str(launch)}}
        Path(view['execution_input']['path']).write_text(json.dumps(request))
        attach = self.view()
        launch.write_text(json.dumps({'task_name':'/root/changed-fixture/T1'}))
        self.assertIn('stale-context', self.execute(attach, 'attach-T1', expected=4).stderr)
        launch.write_text(json.dumps({'task_name':agent}))
        self.execute(self.view(), 'attach-T1')
        ready = subprocess.run(shlex.split(prepared['ready_command']), capture_output=True, text=True, timeout=10)
        self.assertEqual(ready.returncode, 0, ready.stdout+ready.stderr)
        terminal.write_text(json.dumps({'agents':[{'agent_name':agent, 'agent_status':{'completed':'controlled test receipt'}}]}))
        request['receipts']['T1']['terminal'] = str(terminal)
        Path(view['execution_input']['path']).write_text(json.dumps(request))
        self.execute(self.view(), 'reconcile-T1')
        self.execute(self.view(), 'validate-T1')
        self.execute(self.view(), 'adopt-T1')
        self.execute(self.view(), 'finish-wave')
        self.assertEqual(self.view()['next'], 'close-unbooked-wave')
        self.assertNotIn('begin-wave', self.view()['actions'])

    def test_host_adoption_keeps_only_local_preflight_as_history_never_as_authority(self):
        self.initialize()
        self.request()
        path = self.state/'evidence/verification-feedback.json'
        previous = path.read_bytes()
        result = subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'begin',
                                 str(self.project), 'codex', 'first-host-after-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        initial = self.view()
        self.assertNotEqual(initial['execution_route']['run'], json.loads(previous)['run'])
        self.assertNotIn('deliver',initial['submissions'])
        self.execute(initial, 'verify')
        self.assertEqual([p.read_bytes() for p in path.parent.glob('verification-before-host-*.json')], [previous])
        receipt = json.loads(path.read_bytes())
        self.assertEqual(receipt['run'], initial['execution_route']['run'])
        self.assertEqual(len(receipt['observations']),1)
        path.write_bytes(previous)
        foreign = self.view()
        self.assertIn('recovery',foreign)
        self.assertNotIn('verify',foreign['actions'])
        self.assertEqual(path.read_bytes(),previous)

    def test_expired_map_can_settle_passing_work_without_dispatch_or_new_budget(self):
        self.initialize()
        self.request()
        result = subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'), 'begin',
                                 str(self.project), 'codex', 'expiry-test-fixture', '1'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        deadline = json.loads((self.state/'runner.json').read_text())['deadline']
        time.sleep(1.1)
        view = self.view()
        self.assertTrue(view['expired'])
        self.assertFalse({'plan', 'begin-wave', 'prepare-T1', 'stamp'} & set(view['actions']))
        # Charge deterministic map preparation without slowing the original
        # controller's later batches. Mapping must preserve their envelopes,
        # rather than inventing a stricter aggregate close deadline.
        bindir = self.state/'map-probe'; bindir.mkdir()
        marker = self.state/'evidence/map-digest-delayed'
        shim = bindir/'python3'
        shim.write_text('#!/bin/bash\ncase "${2:-}" in */goal_tree_digest.py)\n'
                        ' if [ ! -e "$MAP_DELAY_MARKER" ]; then touch "$MAP_DELAY_MARKER"; sleep 1; fi ;;\nesac\n'
                        'exec '+shlex.quote(sys.executable)+' "$@"\n')
        shim.chmod(0o755)
        env = dict(os.environ, PATH=str(bindir)+os.pathsep+os.environ['PATH'], MAP_DELAY_MARKER=str(marker))
        self.execute(view, 'close', env=env)
        self.assertTrue(marker.exists(), 'controlled map preparation never ran')
        self.assertEqual(json.loads((self.state/'runner.json').read_text())['deadline'], deadline)
        receipt = json.loads(self.execute(self.view(), 'receipt').stdout)
        self.assertTrue(receipt['completion_verified'])


class BriefContextActions(ContextActions):
    """The smaller presentation must support the same real lifecycle and attacks."""

    def view(self):
        result = subprocess.run(['bash', str(ROOT/'scripts/goal_ctl.sh'), 'context', '--project',
                                 str(self.project), '--auto', '--brief'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return json.loads(result.stdout)

    def test_presentation_reduces_repetition_without_changing_bound_actions(self):
        self.initialize()
        brief, _ = self.request()
        full = ContextActions.view(self)
        self.assertEqual(brief['revision'], full['revision'])
        self.assertEqual(brief['actions'], full['actions'])
        self.assertNotIn('binding', brief)
        self.assertIn('binding', full)
        self.assertEqual(brief['close_input']['missing'], full['close_input']['missing'])
        self.assertEqual(brief['close_input']['template'], full['close_input']['template'])
        self.assertLess(len(json.dumps(brief)), len(json.dumps(full)))


if __name__ == '__main__':
    unittest.main()
