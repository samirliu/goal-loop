"""A repair, regression, evidence gap and actual recovery need different actions."""
import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('feedback', Path(__file__).resolve().parents[1]/'scripts/goal_feedback.py')
feedback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(feedback)


class LoopFeedback(unittest.TestCase):
    ids = ['AC-1', 'AC-2', 'AC-3']

    def test_external_wait_keeps_its_cause_across_refresh_without_overriding_control(self):
        waiting = dict(action='wait',external_pending={'AC-2':'ticket'},open_checks=[])
        for extra, cause in [({},'external'), (dict(in_flight=True),'pending'),
                             (dict(permission=True),'pending'), (dict(paused=True),'control'),
                             (dict(external_pending={}), 'pending')]:
            result = feedback.route(dict(waiting, **extra))
            self.assertEqual((result['action'],result['reason_code']),('wait',cause))

    def test_one_route_preserves_authority_and_never_runs_an_optimization_over_a_handoff(self):
        base = dict(action='repair',trend='advanced',open_checks=['AC-1'],id='f1')
        crew = dict(choice='crew',eligible=True)
        method = dict(mode='trial',selected=dict(id='M1'))
        for fields,action,mode in [
            ({},'repair','trial'),
            (dict(paused=True,ready=True),'wait','direct'),
            (dict(in_flight=True,ready=True),'wait','direct'),
            (dict(external_pending=True,open_checks=[]),'wait','direct'),
            (dict(ready=True,open_checks=[]),'submit','direct'),
            (dict(needs_review=True,open_checks=[]),'review','direct'),
            (dict(trend='regressed',regressed_checks=['AC-2']),'repair','direct'),
            (dict(action='change-approach',trend='no-new-pass'),'change-approach','diagnostic'),
            (dict(action='diagnose',trend='no-new-pass'),'diagnose','diagnostic'),
            (dict(action='report-gap'),'report-gap','direct')]:
            result=feedback.route(dict(base,**fields),method,crew)
            self.assertEqual((result['action'],result['mode']),(action,mode))
            self.assertEqual(result.get('method_id'),'M1' if mode=='trial' else None)
            self.assertIn('f1',result['basis_refs'])
        self.assertEqual(feedback.route(base,None,crew)['mode'],'crew')
        self.assertEqual(feedback.route(dict(base,serial=True),None,crew)['mode'],'direct')

    def test_stalled_diagnostic_and_receipt_are_replayable_without_leaking_advice(self):
        event=dict(id='d',at=10,checks=['AC-1'],action='change-approach',trend='no-new-pass',
                   open_checks=['AC-1'],observation=[],focus=dict(criterion='AC-1',case='X',prior=dict(decision='a',same_artifact=True)))
        feedback.freeze_decision(event, run='a',contract='c',objective='repair',requirements=['AC-1'])
        self.assertNotIn('action',event['before']['routing_inputs'])
        saved=event['before_sha256']
        plan=feedback.apply_route(event)
        self.assertIn('X',event['guidance'])
        self.assertEqual(plan['reason_code'],'repeat-unchanged')
        self.assertEqual(feedback.decision_digest(event['before']),saved)

    def test_only_a_complete_clean_verifier_batch_can_measure_progress(self):
        failures = 'GATE: NO-GO reason=verify-failures:fail=1 broken=0'
        row = 'GATE: VERIFY AC-1|FAIL|exit=1\n'
        self.assertEqual(feedback.observation(['AC-1'], row + failures, 2), [])
        for output in (row, row+row+failures, row+failures+'\nGATE: ERROR mutated',
                       row.replace('AC-1', 'AC-2')+failures, row+failures.replace('fail=1', 'fail=2'),
                       row.replace('|FAIL|', '|BROKEN|')+failures):
            self.assertIsNone(feedback.observation(['AC-1'], output))
        self.assertIsNone(feedback.observation(['AC-1'], row + failures, 0))
        self.assertIsNone(feedback.observation(self.ids, row + failures, 2))

    def test_changed_case_population_cannot_prove_stall(self):
        def failed_with(names):
            return dict(passed=[], cases={'AC-1': dict(all=names, failed=names[:1])})

        self.assertEqual(feedback.evaluate(['AC-1'], [
            failed_with(['a', 'b']), failed_with(['a', 'b'])])['action'], 'change-approach')
        decision = feedback.evaluate(['AC-1'], [failed_with(['a', 'b']), failed_with(['c', 'd'])])
        self.assertEqual((decision['action'], decision['trend'], decision['comparisons']),
                         ('repair', 'incomparable', 0))

    def test_partial_progress_restores_a_repair_budget_but_oscillation_does_not(self):
        rows = [[], [], ['AC-1'], ['AC-2'], ['AC-1'], ['AC-2']]
        decisions = [feedback.evaluate(self.ids, rows[:i]) for i in range(1, len(rows)+1)]
        self.assertEqual([r['action'] for r in decisions],
                         ['repair', 'change-approach', 'repair', 'change-approach', 'diagnose', 'report-gap'])
        self.assertEqual(decisions[3]['regressed_checks'], ['AC-1'])
        self.assertEqual(decisions[-1]['advances'], 1)
        self.assertEqual(decisions[-1]['regressions'], 3)
        self.assertEqual(decisions[-1]['after_change'], dict(measured=2, advanced=1, unknown=0))
        recovered = feedback.evaluate(self.ids, rows+[self.ids])
        self.assertEqual((recovered['action'], recovered['no_gain_streak']), ('review', 0))

    def test_missing_observations_break_the_streak_without_implying_success(self):
        rows = [[], [], None]
        missing = feedback.evaluate(self.ids, rows)
        self.assertEqual((missing['action'], missing['measured'], missing['open_checks']), ('observe', 2, None))
        self.assertEqual(missing['after_change']['unknown'], 1)
        resumed = feedback.evaluate(self.ids, rows+[[]])
        self.assertEqual((resumed['action'], resumed['comparisons']), ('repair', 1))

    def test_failures_shrinking_in_a_fixed_suite_are_progress_while_still_red(self):
        ids = ['AC-1']
        cases = 'a,b,c,d,e,f,g,h'

        def observe(failing, inventory=cases):
            detail = f'GATE: VERIFY AC-1|FAIL|exit=1|GOAL_CASES all={inventory} failed={failing}\n'
            return feedback.observation(ids, detail + 'GATE: NO-GO reason=verify-failures:fail=1 broken=0', 2)

        initial = observe(cases)
        shrunk = [initial, observe('a,b,c,d'), observe('a,b'), observe('a')]
        progress = feedback.evaluate(ids, shrunk)
        self.assertEqual((progress['advances'], progress['action'], progress['open_checks']), (3, 'repair', ids))
        self.assertEqual(feedback.evaluate(ids, [initial]*4)['action'], 'report-gap')
        regressed = feedback.evaluate(ids, shrunk + [observe('b')])
        self.assertEqual((regressed['trend'], regressed['regressed_checks']), ('regressed', ids))
        rebound = feedback.evaluate(ids, shrunk + [observe('a,b'), observe('a')])
        self.assertEqual((rebound['advances'], rebound['action']), (3, 'diagnose'))
        changed_suite = feedback.evaluate(ids, [initial, observe('a', 'a,b')])
        self.assertEqual(changed_suite['advances'], 0)

    def test_checkpoint_matches_replay_after_a_gap_and_retains_best_sources(self):
        ids = ['AC-1']
        names = list('abcdefgh')
        rows = [None if n is None else dict(passed=[], cases={'AC-1': dict(all=names, failed=names[:n])})
                for n in (4, None, 8, 7, 6, 8, 6, 5, 3)]
        checkpoint = None
        trends = []
        for i, row in enumerate(rows):
            ids_seen = [str(n) for n in range(i+1)]
            full = feedback.evaluate(ids, rows[:i+1], capture=True, receipts=ids_seen)
            warm = feedback.evaluate(ids, [row], checkpoint=checkpoint, capture=True, receipts=[str(i)])
            self.assertEqual(warm, full)
            checkpoint = warm['checkpoint']
            self.assertEqual(feedback.evaluate(ids, [], checkpoint=checkpoint, capture=True), full)
            trends.append(full['trend'])
        self.assertEqual(trends[2:], ['baseline','recovering','recovering','regressed','no-new-pass','recovering','advanced'])
        key = feedback.decision_digest([ids[0], names])
        self.assertEqual(checkpoint['sources']['best'][key], '8')
        self.assertEqual(checkpoint['sources']['segment']['boundary'], '1')

    def test_mixed_and_optimization_contracts_keep_their_domain_judgment(self):
        line = '- AC-1 | complete | check: `check` | expected: exit=0'
        self.assertEqual(feedback.exit_checks(line), ['AC-1'])
        for extra in ('\n- AC-2 | useful | expected: judged', '\nexit: forge', '\nobjective: maximize AC-1',
                      '\n'+line, '\n- AC-2 | result | external: `remote` | expected: exit=0'):
            self.assertEqual(feedback.exit_checks(line+extra), [])

    def test_mixed_observation_projects_only_after_the_full_batch_is_validated(self):
        body = ('GATE: VERIFY AC-1|PASS|exit=0\n'
                'GATE: VERIFY AC-2|SKIP|judged\n'
                'GATE: EXTERNAL AC-2|DEFERRED|external: waiting\n'
                'GATE: VERIFY AC-3|PASS|observed=1 expect=<=2\n')
        terminal = 'GATE: VERIFY-OK checked=3 pending=1 (external sources not settled - claim is NOT ready)'
        def measure(output):
            return feedback.observation(['AC-1', 'AC-3'], output, 0, contract_ids=self.ids)

        self.assertEqual(measure(body+terminal), dict(
            passed=['AC-1', 'AC-3'], metrics={'AC-3': {'observed': '1', 'operator': '<=', 'threshold': '2'}}))
        self.assertIsNone(measure(body+terminal.replace('checked=3', 'checked=2')))
        self.assertIsNone(measure(body+'GATE: NO-GO reason=check-mutated-tree'))
        self.assertIsNone(measure(body.replace('GATE: VERIFY AC-2|SKIP|judged\n', '')+terminal))

    def test_signed_floors_record_regression_and_reaching_an_old_value_is_not_new_progress(self):
        def sample(amount):
            return feedback.observation(['AC-1'], f'GATE: VERIFY AC-1|FAIL|observed={amount} expect=>=-2\n'
                'GATE: NO-GO reason=verify-failures:fail=1 broken=0', 2)

        rows = [sample(amount) for amount in ('-9', '-3.5', '-6', '-3.5')]
        result = feedback.evaluate(['AC-1'], rows)
        self.assertEqual((result['advances'], result['regressions'], result['action']), (1, 1, 'diagnose'))
        self.assertEqual(result['failing_metrics']['AC-1'], dict(observed='-3.5', operator='>=', threshold='-2'))
