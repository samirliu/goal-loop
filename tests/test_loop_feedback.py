"""A repair, regression, evidence gap and actual recovery need different actions."""
import importlib.util
import json
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('feedback', Path(__file__).resolve().parents[1]/'scripts/goal_feedback.py')
feedback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(feedback)


class LoopFeedback(unittest.TestCase):
    ids = ['AC-1', 'AC-2', 'AC-3']

    def test_expired_controller_can_only_settle_existing_unbooked_work(self):
        facts = dict(expired=True, approved=True, unbooked_tasks=True, run='r', contract='c', artifact='a')
        self.assertTrue(feedback.permits(feedback.decide(facts),'settle'))
        for changed in (dict(unbooked_tasks=False), dict(current=False), dict(open_checks=['AC-1']),
                        dict(in_flight=True), dict(permission=True), dict(recovering=True),
                        dict(paused=True), dict(exhausted=True), dict(pending_tasks=True), dict(needs_review=True)):
            self.assertEqual(feedback.decide(dict(facts,**changed))['steps'], [])

    def test_same_counterexample_changes_direction_only_for_a_measured_comparison(self):
        history = []
        def observed(**change):
            comparison = dict(factor='resource order', **{'from':'late','to':'early'}, **change)
            example = dict(case='position', expected='0', actual='32', contrast=comparison)
            line = ('GATE: VERIFY AC-1|FAIL|exit=1|GOAL_DIAG '+json.dumps(example)
                    +'|GOAL_CASES all=position failed=position\nGATE: NO-GO reason=verify-failures:fail=1 broken=0')
            ids = ['AC-1']
            checks = feedback.observation(ids,line,2)
            raw = feedback.verifier_details(line,checks,ids)
            recent = feedback.evaluate(ids,[checks,checks])
            row = dict(recent, checks=ids, details=raw, observation=checks, id=str(len(history)), at=len(history),
                       focus=feedback.repair_focus(recent,raw),run='run',contract='c',artifact='same')
            feedback.freeze_decision(row,run='run',contract='c',objective='Keep the position stable.',
                                     requirements=['AC-1'],previous=history)
            plan = feedback.apply_route(row)
            history.append(row)
            self.assertEqual(plan['target'],'AC-1')
            self.assertEqual(plan['expected_observation']['case'],'position')
            self.assertEqual(plan['expected_observation']['expected'],'0')
            self.assertFalse(feedback.permits(plan,'submit'))
            return plan, row.get('guidance','')
        plan, hint = observed()
        self.assertEqual(plan['action'],'diagnose')
        self.assertIn('resource order',hint)
        self.assertIn('late',hint)
        self.assertIn('early',hint)
        self.assertEqual(observed()[0]['action'],'change-approach')
        plan, hint = observed(result='32')
        self.assertEqual(plan['action'],'change-approach')
        self.assertIn('unchanged',hint)
        self.assertIn('0',plan['basis_refs'])
        self.assertIsNone(feedback.direction_hint(plan,history[0]['focus']))
        plan, hint = observed(result='0')
        self.assertEqual(plan['action'],'repair')
        self.assertIn('resource order',hint)
        self.assertIn('0',plan['basis_refs'])
        self.assertEqual(observed(result='0')[0]['action'],'change-approach')
        self.assertNotIn('alignment', observed(related=True)[0])

    def test_the_gate_requires_current_observations_not_an_incoming_action(self):
        facts = dict(approved=True, contract='c', run='r', artifact='art', checks=self.ids,
                     observation=self.ids, current=True, open_checks=[], id='v', ready=True, action='submit')
        for changes, expected in [
            ({}, 'submit'), (dict(needs_review=True), 'review'),
            (dict(observation=self.ids[:1], open_checks=self.ids[1:]), 'repair'),
            (dict(observation=None), 'verify'), (dict(current=False), 'verify'),
            (dict(open_checks=['AC-2']), 'verify'), (dict(uncovered=['quote:2']), 'review'),
            (dict(regressed_checks=['AC-1']), 'repair'), (dict(control_revoked=True), 'wait'),
            (dict(recovering=True), 'wait'), (dict(in_flight=True), 'wait')]:
            with self.subTest(changes=changes):
                route = feedback.decide(dict(facts, **changes))
                self.assertEqual(route['action'], expected)
                self.assertEqual(feedback.permits(route, 'submit'), expected == 'submit')
                self.assertEqual(feedback.decide(dict(facts, **changes, next='delegate', ready=False,
                                                      action='repair')), route)
        self.assertFalse(feedback.permits(feedback.route(dict(ready=True, action='submit')), 'submit'))

    def test_first_work_baseline_and_stale_are_distinct(self):
        def choose(**kw):
            return feedback.decide(dict(dict(checks=self.ids, approved=True, work_available=True), **kw))
        self.assertEqual(choose(approved=False)['action'], 'prepare')
        self.assertEqual(choose(baseline_required=True)['reason_code'], 'required-initial')
        self.assertEqual(choose()['action'], 'implement')
        self.assertEqual(choose(current=False)['action'], 'verify')
        self.assertNotEqual(choose(generation=2)['revision'], choose(generation=3)['revision'])
        self.assertEqual(choose(generation=2), choose(generation=2, heartbeat=9))

    def test_limits_dependency_and_evidence_select_one_obligation_before_the_method(self):
        example = dict(case='x', expected='ok', actual='missing')
        facts = dict(approved=True, checks=self.ids, open_checks=list(reversed(self.ids)),
                     details={'AC-2':dict(example=example)}, progressing=['AC-3'])
        for change, target in [({}, 'AC-2'), (dict(details={}), 'AC-3'),
                               (dict(details={}, progressing=[]), 'AC-1'),
                               (dict(dependencies={'AC-2':['AC-1']}), 'AC-1'),
                               (dict(regressed_checks=['AC-3']), 'AC-3'),
                               (dict(external_pending={'AC-1':'tick'}, independent_checks=['AC-3']), 'AC-3')]:
            decided = feedback.decide(dict(facts, **change))
            self.assertEqual(decided['target'], target)
            self.assertEqual(decided['expected_observation']['criterion'], target)
            self.assertEqual(decided, feedback.decide(dict(facts, **change, open_checks=self.ids)))
        for limit in ('paused', 'control_revoked', 'expired', 'exhausted'):
            decision = feedback.decide(dict(facts, external_pending={'AC-1':'tick'},
                                            independent_checks=['AC-2'], **{limit: True}))
            self.assertFalse(decision['steps'])
        self.assertEqual(feedback.decide(dict(facts, external_pending={'AC-1':'tick'}))['action'], 'wait')
        for constraint in ('permission','in_flight','external_pending'):
            limited = dict(facts, independent_checks=['AC-3'], regressed_checks=['AC-1'],
                           **{constraint:True})
            self.assertEqual(feedback.decide(limited)['target'], 'AC-3')
            limited.update(independent_checks=['AC-2','AC-3'], regressed_checks=['AC-3'])
            self.assertEqual(feedback.decide(limited)['target'], 'AC-3')

    def test_a_measured_improvement_can_hold_the_focus_but_not_override_a_dependency(self):
        ids = self.ids[:2]
        def sample(n):
            return dict(passed=[], cases={'AC-2':dict(all=['a', 'b', 'c'], failed=['a', 'b', 'c'][:n])})
        result = feedback.evaluate(ids, [sample(3), sample(2)])
        self.assertEqual(result['progressing'], ['AC-2'])
        self.assertEqual(feedback.repair_focus(result, {})['criterion'], 'AC-2')
        result.update(dependencies={'AC-2':['AC-1']})
        self.assertEqual(feedback.repair_focus(result, {})['criterion'], 'AC-1')
        self.assertEqual(feedback.decide(result)['target'], 'AC-1')

    def test_a_repeated_original_quote_is_not_an_answer_for_two_distinct_spans(self):
        from scripts import goal_quality as quality
        request = 'Preserve the note. Preserve the note.'
        original = dict(text=request, sha256=feedback.decision_digest(request), source='original')
        obligations = quality.obligations(original, request)
        scope = dict(request=request, obligations=obligations)
        quote = ['Preserve the note.']
        self.assertEqual(list(quality.obligation_gaps(scope, quote)), [(2,obligations[1]['ref'],quote[0])])
        self.assertEqual(list(quality.obligation_gaps(scope, quote*2)), [])
        self.assertEqual(list(quality.obligation_gaps(scope, [request])), [])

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
        scope = dict(criterion='AC-1', checks=feedback.decision_digest(None), population=feedback.decision_digest(None))
        proposal = dict(id='M1', version='input', scope=scope)
        method = dict(mode='trial',criterion='AC-1',selected=proposal,binding=feedback.decision_digest(proposal))
        for fields,action,mode in [
            ({},'repair','trial'),
            (dict(paused=True,ready=True),'wait','direct'),
            (dict(in_flight=True,ready=True),'wait','direct'),
            (dict(external_pending=True,open_checks=[]),'wait','direct'),
            (dict(ready=True,open_checks=[],approved=True,run='r',contract='c',artifact='v',
                  current=True,checks=['AC-1'],observation=['AC-1']),'submit','direct'),
            (dict(needs_review=True,open_checks=[]),'review','direct'),
            (dict(trend='regressed',regressed_checks=['AC-2']),'repair','direct'),
            (dict(no_gain_streak=1,trend='no-new-pass'),'change-approach','diagnostic'),
            (dict(no_gain_streak=2,trend='no-new-pass'),'diagnose','diagnostic'),
            (dict(no_gain_streak=3),'report-gap','direct')]:
            result=feedback.route(dict(base,**fields),method,crew)
            self.assertEqual((result['action'],result['mode']),(action,mode))
            self.assertEqual(result.get('method_id'),'M1' if mode=='trial' else None)
            self.assertIn('f1',result['basis_refs'])
        self.assertEqual(feedback.route(base,None,crew)['mode'],'crew')
        self.assertEqual(feedback.route(dict(base,serial=True),None,crew)['mode'],'direct')
        other = dict(base, open_checks=['AC-1','AC-2'], focus=dict(criterion='AC-2', example=dict(case='X')))
        self.assertNotIn('method_id', feedback.route(other, method))
        self.assertNotIn('method_id', feedback.route(base, dict(method,criterion='AC-2')))
        self.assertNotIn('method_id', feedback.route(base, dict(method,selected=dict(id='M1'))))

    def test_stalled_diagnostic_and_receipt_are_replayable_without_leaking_advice(self):
        event=dict(id='d',at=10,checks=['AC-1'],no_gain_streak=1,action='change-approach',trend='no-new-pass',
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

    def test_changed_metric_or_input_restarts_the_segment_without_buying_progress(self):
        def sample(value, **changes):
            report = dict(dict(observed=str(value), operator='<=', threshold='1', unit='s'), **changes)
            return dict(passed=[], metrics={'AC-1': report})
        ids = ['AC-1']
        start = [sample(4), sample(4)]
        for changed in (sample(3, threshold='2'), sample(3, operator='<'), sample(3, unit='ms'),
                        dict(sample(3), inputs=['new']), dict(sample(3), environment='cold'),
                        dict(sample(3), criterion='rev2'), []):
            with self.subTest(row=changed):
                event = feedback.evaluate(ids, start + [changed], capture=True)
                self.assertEqual((event['trend'], event['comparisons'], event['no_gain_streak'],
                                  event['progressing']), ('incomparable', 1, 0, []))
                self.assertEqual(event['after_change'], dict(measured=0, advanced=0, unknown=1))
                resumed = feedback.evaluate(ids, [changed], checkpoint=event['checkpoint'], capture=True)
                self.assertEqual(resumed, feedback.evaluate(ids, start + [changed, changed], capture=True))
                self.assertEqual(resumed['no_gain_streak'], 1)
        restored = feedback.evaluate(ids, start + [sample(8, unit='ms'), sample(7, unit='ms'),
                                                    sample(9), sample(4)])
        self.assertEqual((restored['advances'], restored['trend']), (1, 'recovering'))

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
