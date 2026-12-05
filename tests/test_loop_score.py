import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location('metrics', Path(__file__).resolve().parents[1]/'devtools/delivery_metrics.py')
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def run_row(name, **fields):
    row = dict(run=name, receipt='receipts/'+name, delivered_on_time=True, accepted=True,
               completion_claimed=True, interventions=0, wall_seconds=10, tokens=20)
    return dict(row, **fields)


class LoopScore(unittest.TestCase):
    def test_default_window_follows_installed_bytes_and_never_borrows_another_build(self):
        devtools = Path(metrics.__file__).parent
        spec = importlib.util.spec_from_file_location('release_evaluator', devtools/'evaluate_delivery.py')
        evaluator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluator)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            plugin, archive = root/'installed', root/'archive'
            (plugin/'assets').mkdir(parents=True)
            archive.mkdir()
            (plugin/'assets/install-files.json').write_text('["entry"]')
            (plugin/'entry').write_text('build A')
            path, window = evaluator.current_window(plugin, archive=archive)
            self.assertIsNone(path)
            saved = archive/'loop-feedback-old.json'
            saved.write_text(json.dumps(window))
            self.assertEqual(evaluator.current_window(plugin, archive=archive), (saved, window))
            (plugin/'entry').write_text('build B')
            path, fresh = evaluator.current_window(plugin, archive=archive)
            self.assertIsNone(path)
            self.assertNotEqual(fresh['release_window']['build_sha256'], window['release_window']['build_sha256'])
            self.assertEqual(metrics.release_score(fresh)['submitted'], 0)

    def test_referenced_independent_file_is_read_again_and_must_match_the_artifact(self):
        artifact = 'v2-'+'1'*64
        identity = dict(run='subject', build_sha256='2'*64, request_sha256='3'*64)
        outcome = dict(identity, accepted=True, accepted_artifact=artifact, acceptance_receipt='proof.json#review')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            records, proof = root/'window.json', root/'proof.json'
            def verdict():
                return metrics.acceptance_verdict({}, records, outcome, artifact, ['native.json#1'])
            self.assertIsNone(verdict())
            for saved_artifact, passed, expected in [(artifact, False, False), (artifact, True, True), ('old', True, None)]:
                proof.write_text(json.dumps(dict(review=dict(identity, artifact=saved_artifact, passed=passed))))
                self.assertIs(verdict(), expected)
            proof.write_text('{')
            self.assertIsNone(verdict())
            proof.unlink()
            self.assertIsNone(verdict())

    def test_review_packet_withholds_later_operations_and_advice_until_expectation(self):
        def event(name, at):
            return dict(id=name, at=at, source='tool', action='diagnose', trend='regressed', files={'out': 'version'},
                        checks=['AC-1'], generation='g', observation=[], next={'kind': 'Read'},
                        operations=[dict(kind='Read', path='subsequent-file')], outcome={'trend': 'advanced'})
        target = event('current', 20)
        old = dict(event('old-generation', 10), generation='past')
        record = dict(run='run', contract='frozen', objective='repair', decisions=[
            old, event('prior', 10), target, event('future', 30)])
        before = metrics.review_packet(record, 'native.json', 'current')
        self.assertEqual([d['id'] for d in before['previous']], ['prior'])
        self.assertNotIn('future', str(before))
        self.assertNotIn('subsequent-file', str(before))
        self.assertNotIn('diagnose', str(before))
        expected = dict(decision='current', basis=before['basis'], needed_change=True, reason='conflict')
        after = metrics.review_packet(record, 'native.json', 'current', expected)
        self.assertEqual((after['operations'], after['expectation']), (target['operations'], expected))
        with self.assertRaisesRegex(ValueError, 'expected judgment'):
            metrics.review_packet(record, 'native.json', 'current', dict(expected, decision='prior'))

    def test_review_sample_balances_advice_and_splits_wrong_advice_from_execution(self):
        def event(key, action):
            return dict(id=key, action=action, receipt='trace#'+key, reviewable=True,
                        changed_course=None, needed_change=None)
        decisions = [event('a', 'diagnose'), event('b', 'repair')]
        rows = [run_row('first', decisions=decisions), run_row('second', decisions=decisions)]
        sample = metrics.loop_score(rows)['decision_sample']
        self.assertEqual([d['advice'] for d in sample], ['change', 'continue'])
        labels = [dict(d, needed_change=True, changed_course=False,
                       review_basis=dict(expected_action='inspect inconsistent results', observed_action='reran check'))
                  for d in sample]
        scored = metrics.loop_score(metrics.apply_decision_labels(rows, labels))
        advice = scored['drift']['advice']
        self.assertEqual((advice['judged'], advice['wrong'], advice['correct_with_observed_action'],
                          advice['correct_but_not_followed']), (2, 1, 1, 1))
        self.assertEqual(scored['drift']['missed_change'], 2)
        with self.assertRaisesRegex(ValueError, 'native evidence'):
            metrics.apply_decision_labels(rows, [dict(labels[0], basis='different receipt')])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            metrics.apply_decision_labels(rows, [labels[0], labels[0]])
        with self.assertRaisesRegex(ValueError, 'corrective tool'):
            metrics.apply_decision_labels(rows, [dict(labels[0], changed_course=True, corrective_tool='invented')])

    def test_reward_requires_delivery_and_acceptance_even_with_zero_touches(self):
        rows = [run_row('qualified'), run_row('rejected', accepted=False), run_row('pending', accepted=None)]
        score = metrics.loop_score(rows)
        self.assertEqual([(r['reward'], r['false_completion']) for r in score['delivery_outcomes']],
                         [(1, False), (0, True), (None, None)])
        self.assertEqual((score['submitted'], score['zero_touch_qualified']), (3, 1))

    def test_nine_point_window_requires_natural_admissions_and_independent_current_results(self):
        build = 'a'*64
        request = 'b'*64
        artifact = 'v2-'+'c'*64
        families = ('code', 'writing', 'data')
        admitted = [dict(run='goal-'+str(i), receipt='intake#'+str(i), source='natural',
                         task_family=families[i % 3], submitted_at=i*60, request_sha256=request,
                         build_sha256=build, deadline_mode='unlimited') for i in range(20)]
        outcomes = [dict(run=row['run'], request_sha256=request, build_sha256=build, interventions=0,
                         delivered=True, completion_claimed=True, accepted=True,
                         native_receipt='native#'+row['run'], acceptance_receipt='#'+row['run'],
                         artifact=artifact, accepted_artifact=artifact, terminal_at=row['submitted_at']+45)
                    for row in admitted[:18]]
        outcomes += [dict(run=row['run'], request_sha256=request, build_sha256=build, interventions=0,
                          delivered=False, completion_claimed=False, native_receipt='native#'+row['run'])
                     for row in admitted[18:]]
        window = dict(release_window=dict(build_sha256=build, admissions=admitted), runs=outcomes)
        for row in outcomes[:18]:
            window[row['run']] = {key: row[key] for key in ('run', 'request_sha256', 'build_sha256', 'artifact')}
            window[row['run']]['passed'] = True
        score = metrics.release_score(window)
        self.assertEqual((score['submitted'], score['zero_touch_qualified']), (20, 18))
        self.assertTrue(score['release']['ready_for_nine'])

        missing = metrics.release_score(dict(window, runs=outcomes[:17]))
        self.assertEqual((missing['submitted'], missing['qualified'], missing['unknown']), (20, 17, 3))
        self.assertFalse(missing['release']['ready_for_nine'])
        self.assertEqual(len(missing['release']['unreviewed_completion']), 3)

        wrong_artifact = dict(outcomes[0], accepted_artifact='v2-'+'d'*64)
        self.assertFalse(metrics.release_score(dict(window, runs=[wrong_artifact, *outcomes[1:]]))
                         ['release']['ready_for_nine'])

        duplicate_terminal = dict(outcomes[0], native_receipt=outcomes[1]['native_receipt'])
        with self.assertRaisesRegex(ValueError, 'shared by multiple release submissions'):
            metrics.release_score(dict(window, runs=[duplicate_terminal, *outcomes[1:]]))
        false_completion = dict(outcomes[0], accepted=False)
        window[outcomes[0]['run']]['passed'] = False
        failed = metrics.release_score(dict(window, runs=[false_completion, *outcomes[1:]]))
        self.assertEqual(failed['false_completions'], [outcomes[0]['run']])
        self.assertFalse(failed['release']['ready_for_nine'])
        window['release_window']['admissions'][0] = dict(admitted[0], source='replay')
        with self.assertRaisesRegex(ValueError, 'natural submission'):
            metrics.release_score(window)

    def test_live_release_score_requires_native_proof_and_keeps_archived_results(self):
        build, request = 'a'*64, 'b'*64
        artifact = 'v2-'+'c'*64
        admission = dict(run='goal-1', receipt='intake#1', source='natural', task_family='code',
                         deadline_mode='unlimited', build_sha256=build, request_sha256=request,
                         submitted_at=10)
        outcome = dict(run='goal-1', request_sha256=request, build_sha256=build, interventions=0,
                       delivered=True, completion_claimed=True, accepted=True,
                       acceptance_receipt='#judgment', artifact=artifact, accepted_artifact=artifact,
                       native_receipt='native#goal-1', terminal_at=30)
        proof = dict(run='goal-1', native_receipt='native#goal-1', terminal_at=30, artifact=artifact)
        live = dict(release_window=dict(build_sha256=build, admissions=[admission]), runs=[outcome],
                    observed_native_terminals=[proof], judgment=dict(run='goal-1', request_sha256=request,
                    build_sha256=build, artifact=artifact, passed=True))
        score = metrics.release_score(live)
        self.assertEqual((score['submitted'], score['qualified'], score['zero_touch_qualified']), (1, 1, 1))
        self.assertEqual(score['release']['native_proof_mode'], 'live')

        for wrong in (None, {'passed': 'true'}, dict(live['judgment'], run='another'),
                      dict(live['judgment'], artifact='v2-'+'d'*64), dict(live['judgment'], request_sha256='e'*64)):
            unknown = metrics.release_score(dict(live, judgment=wrong, runs=[dict(outcome, accepted=False)]))
            self.assertEqual((unknown['failed'], unknown['unknown']), (0, 1))
        missing = dict(live)
        del missing['judgment']
        self.assertIsNone(metrics.release_score(missing)['delivery_outcomes'][0]['reward'])
        unproved = metrics.release_score(dict(live, observed_native_terminals=[]))
        self.assertEqual((unproved['submitted'], unproved['qualified'], unproved['zero_touch_qualified'],
                          unproved['unknown']), (1, 0, 0, 1))
        self.assertEqual(unproved['release']['missing_native_terminals'], ['goal-1'])

        rejected = metrics.release_score(dict(live, observed_native_terminals=[], judgment=dict(live['judgment'], passed=False),
                                             runs=[dict(outcome, accepted=False)]))
        self.assertEqual(rejected['failed'], 1)

        same_receipt = dict(outcome, accepted=False, acceptance_receipt=outcome['native_receipt'])
        unreviewed = metrics.release_score(dict(live, observed_native_terminals=[], runs=[same_receipt]))
        self.assertEqual((unreviewed['failed'], unreviewed['unknown']), (0, 1))
        same_source = dict(outcome, acceptance_receipt='native#another-anchor')
        self.assertIsNone(metrics.release_score(dict(live, runs=[same_source]))['delivery_outcomes'][0]['reward'])

        archived = metrics.release_score(dict(release_window=dict(build_sha256=build, admissions=[admission]),
                                              runs=[outcome], judgment=live['judgment']))
        self.assertEqual((archived['submitted'], archived['qualified'], archived['zero_touch_qualified']), (1, 1, 1))
        self.assertEqual(archived['release']['native_proof_mode'], 'archived')

    def test_assigned_real_task_schedules_before_submission_and_cannot_be_backdated_or_reused(self):
        build, request = 'a'*64, 'b'*64
        task = dict(id='documentation', project='/work/docs', work_ref='User requested delivery of documentation',
                    request_sha256=request, registered_at=9, task_family='writing', deadline_mode='unlimited',
                    acceptance=['The revised procedure preserves the original acceptance conditions.'])
        release = dict(build_sha256=build, admissions=[], assigned_tasks=[task])
        score = metrics.release_score(dict(release_window=release))
        self.assertEqual(score['next_review'], dict(action='start-assigned-task', task='documentation', run=None))

        order = dict(run='first', receipt='native#first', submitted_at=10, build_sha256=build, source='assigned',
                     assigned_task='documentation', project=task['project'], request_sha256=request,
                     task_family='writing', deadline_mode='unlimited')
        release['admissions'] = [order]
        score = metrics.release_score(dict(release_window=release))
        self.assertEqual(score['submitted'], 1)
        self.assertEqual(score['release']['submissions_by_source'], dict(natural=0, assigned=1))
        self.assertFalse(score['release']['pending_assigned_tasks'])

        for changed in [dict(order, submitted_at=8), dict(order, request_sha256='c'*64)]:
            release['admissions'] = [changed]
            with self.assertRaisesRegex(ValueError, 'registered before submission'):
                metrics.release_score(dict(release_window=release))
        release['admissions'] = [order, dict(order, run='second', receipt='native#second', submitted_at=11)]
        with self.assertRaisesRegex(ValueError, 'registered before submission'):
            metrics.release_score(dict(release_window=release))

    def test_unlimited_delivery_is_qualified_separately_from_timeliness(self):
        rows = [run_row('short', delivered_on_time=False), run_row('open', deadline_mode='unlimited',
                delivered_on_time=None, delivered=True)]
        score = metrics.loop_score(rows)
        self.assertEqual(score['qualified_rate_bounds'], [.5, .5])
        self.assertEqual(score['timed'], dict(submitted=1, qualified=0, unknown=0, qualified_rate_bounds=[0, 0]))
        self.assertEqual(score['unlimited_submitted'], 1)
        self.assertIsNone(metrics.loop_score(rows[1:])['timed']['qualified_rate_bounds'])

    def test_correction_latency_requires_evidenced_action_and_independent_judgment(self):
        event = dict(id='a', receipt='log/a', at=30, next=dict(at=32.5), needed_change=True, changed_course=True)
        other = dict(event, id='b', needed_change=None)
        missed = dict(event, id='c', changed_course=False)
        score = metrics.loop_score([run_row('trial', decisions=[event, other, missed])])
        self.assertEqual(score['drift']['correction_latency_seconds'], dict(measured=1, missing=1, median=2.5))

    def test_correction_latency_uses_the_reviewed_action_instead_of_the_first_follow_up(self):
        read = dict(kind='Read', tool_use_id='read', at=31, ok=True)
        edit = dict(kind='Edit', tool_use_id='edit', at=40, ok=True)
        event = dict(id='a', receipt='log/a', at=30, next=read, operations=[read, edit],
                     needed_change=True, changed_course=True)
        missing = metrics.loop_score([run_row('trial', decisions=[event])])['drift']
        self.assertEqual(missing['correction_latency_seconds'], dict(measured=0, missing=1, median=None))
        event['corrective_tool'] = 'edit'
        measured = metrics.loop_score([run_row('trial', decisions=[event])])['drift']
        self.assertEqual(measured['correction_latency_seconds'], dict(measured=1, missing=0, median=10))

    def test_repeated_decision_counts_the_delay_from_the_first_grounded_change(self):
        base = dict(files={'answer': [2, 'same-digest']}, failed_cases={'AC-1': ['repeat']},
                    passed=[], needed_change=True)
        first = dict(base, id='first', receipt='log/first', at=10, changed_course=False,
                     next={'kind': 'check', 'decision': 'second', 'at': 11})
        second = dict(base, id='second', receipt='log/second', at=13, changed_course=True,
                      next={'kind': 'Edit', 'at': 19})
        score = metrics.loop_score([run_row('trial', decisions=[first, second])])['drift']
        self.assertEqual((score['missed_change'], score['true_change']), (1, 1))
        self.assertEqual(score['correction_latency_seconds'], dict(measured=1, missing=0, median=9))

        unrelated = dict(second, failed_cases={'AC-1': ['new']})
        separate = metrics.loop_score([run_row('trial', decisions=[first, unrelated])])['drift']
        self.assertEqual(separate['correction_latency_seconds'], dict(measured=1, missing=1, median=6))

    def test_unknown_outcome_in_denominator_and_partial_costs_stay_visible(self):
        score = metrics.loop_score([run_row('known'), run_row('unconfirmed', delivered_on_time=None,
            completion_claimed=None, wall_seconds=None, interventions=None)])
        self.assertEqual((score['qualified'], score['unknown'], score['failed']), (1, 1, 0))
        self.assertEqual(score['qualified_rate_bounds'], [.5, 1])
        self.assertEqual(score['zero_touch_rate_bounds'], [.5, 1])
        self.assertEqual(score['costs']['wall_seconds'], dict(observed=1, missing=1, known_sum=10, per_qualified=None))
        self.assertIsNone(score['costs']['tokens']['per_qualified'])
        self.assertEqual(score['next_review']['action'], 'resolve-missing-outcome')

    def test_false_delivery_has_priority_and_failed_runs_still_spend_tokens(self):
        score = metrics.loop_score([run_row('handed', interventions=1), run_row('incorrect', accepted=False),
                                    run_row('late', delivered_on_time=False)])
        self.assertEqual(score['false_completions'], ['incorrect'])
        self.assertEqual(score['next_review'], dict(action='review-false-completion', run='incorrect', basis='receipts/incorrect'))
        self.assertEqual(score['costs']['tokens']['per_qualified'], 60)
        self.assertEqual(score['zero_touch_rate_bounds'], [0, 0])
        self.assertEqual(score['qualified_rate_bounds'], [1/3, 1/3])
        review = dict(score['next_review'], outcome='expected', receipt='original/inspection')
        with self.assertRaisesRegex(ValueError, 'false completion'):
            metrics.loop_score([run_row('incorrect', accepted=False)], [review])

    def test_uncertain_claim_is_reported_independently_of_a_known_missed_deadline(self):
        score = metrics.loop_score([run_row('late', delivered_on_time=False, accepted=None)])
        self.assertEqual((score['failed'], score['unknown']), (1, 0))
        self.assertEqual(score['unknown_false_completions'], ['late'])
        self.assertIsNone(score['costs']['wall_seconds']['per_qualified'])

    def test_replay_must_resolve_and_independently_pass_the_previously_failed_requirement(self):
        same_request, other_request = 'a'*64, 'b'*64
        old = run_row('false-completion', accepted=False, request_sha256=same_request,
                      checks={'literal-id': {'passed': False, 'input': [' '], 'expected': 2},
                              'empty-input': {'passed': True}})
        qualifying = run_row('fixed-ids', request_sha256=same_request,
                             checks={'literal-id': {'passed': True, 'input': [' '], 'expected': 2}})
        other = run_row('other-goal', request_sha256=other_request, checks=qualifying['checks'])
        partial = run_row('same-goal-without-counterexample', request_sha256=same_request,
                          checks={'empty-input': {'passed': True}})
        weakened = run_row('weakened-threshold', request_sha256=same_request,
                           checks={'literal-id': {'passed': True, 'input': [' '], 'expected': 1}})
        rows = [old, qualifying, other, partial, weakened]
        finding = metrics.loop_score(rows)['next_review']
        for receipt in ('missing-replay.json#none', old['receipt'], other['receipt'], partial['receipt'], weakened['receipt']):
            with self.subTest(receipt=receipt):
                review = dict(finding, outcome='fixed-in-replay', receipt=receipt)
                score = metrics.loop_score(rows, [review])
                self.assertEqual(score['next_review'], finding)
                self.assertEqual(score['reviewed'], 0)
        verified = dict(finding, outcome='fixed-in-replay', receipt=qualifying['receipt'])
        score = metrics.loop_score(rows, [verified])
        self.assertEqual(score['false_completions'], [old['run']])
        self.assertEqual(score['reviewed'], 1)
        self.assertEqual(score['next_review']['action'], 'inspect-missed-delivery')

    def test_change_decisions_use_separate_denominators_and_unknown_labels(self):
        labels = [(True, True), (False, True), (True, False), (False, False), (False, False), (True, None)]
        events = [dict(id=str(i), receipt='decisions/'+str(i), changed_course=actual, needed_change=needed)
                  for i, (actual, needed) in enumerate(labels)]
        score = metrics.loop_score([run_row('trace', decisions=events), run_row('unobserved')])
        self.assertEqual(score['drift']['false_alarm_rate'], 1/3)
        self.assertEqual(score['drift']['miss_rate'], 1/2)
        self.assertEqual(score['drift']['continue_denominator'], 3)
        self.assertEqual(score['drift']['change_denominator'], 2)
        self.assertEqual(score['drift']['unknown_decisions'], 1)
        self.assertEqual(score['drift']['missing_runs'], 1)
        self.assertEqual(score['next_review']['action'], 'inspect-missed-change')
        self.assertIsNone(metrics.loop_score([run_row('unobserved')])['drift']['miss_rate'])

    def test_evidence_with_an_observed_next_action_gets_individual_review(self):
        stalled = dict(id='stalled', receipt='trace/stalled', changed_course=None, needed_change=None,
                       reviewable=True, trend='no-new-pass')
        advancing = dict(id='advancing', receipt='trace/advancing', changed_course=None, needed_change=None,
                         reviewable=True, trend='advanced')
        unknown = dict(id='unobserved', receipt='trace/unknown', changed_course=None, needed_change=None)
        rows = [run_row('one-run', decisions=[stalled, advancing, unknown])]
        score = metrics.loop_score(rows)
        self.assertEqual(score['drift']['unlabelled_reviewable'], 2)
        self.assertIsNone(score['drift']['false_alarm_rate'])
        self.assertEqual(score['next_review'], dict(action='label-unreviewed-decision', run='one-run',
                                                   basis='trace/advancing', decision='advancing'))
        self.assertEqual(metrics.loop_score(rows, [dict(score['next_review'], outcome='inconclusive',
            receipt='review/advancing')])['next_review']['decision'], 'stalled')
        advancing.update(changed_course=False, needed_change=False)
        score = metrics.loop_score(rows)
        self.assertEqual(score['drift']['true_continue'], 1)
        self.assertEqual(score['drift']['false_alarm_rate'], 0)
        self.assertEqual(score['drift']['continue_denominator'], 1)
        self.assertEqual(score['next_review']['decision'], 'stalled')

    def test_duplicates_are_rejected_and_empty_window_waits(self):
        with self.assertRaisesRegex(ValueError, 'duplicate run'):
            metrics.loop_score([run_row('same'), run_row('same')])
        score = metrics.loop_score([])
        self.assertIsNone(score['qualified_rate_bounds'])
        self.assertEqual(score['next_review']['action'], 'await-evidence')

    def test_review_closes_one_decision_even_when_two_share_the_same_receipt(self):
        events = [dict(id=identifier, receipt='trace/event-log', changed_course=False, needed_change=True)
                  for identifier in ('first', 'second')]
        rows = [run_row('one-run', decisions=events)]
        first = metrics.loop_score(rows)['next_review']
        self.assertEqual(first, dict(action='inspect-missed-change', run='one-run',
                                     basis='trace/event-log', decision='first'))
        review = dict(first, outcome='expected', receipt='trace/first-review')
        result = metrics.loop_score(rows, [review])
        self.assertEqual(result['drift']['missed_change'], 2)
        self.assertEqual(result['next_review'], dict(first, decision='second'))
        other = dict(result['next_review'], outcome='expected', receipt='trace/second-review')
        self.assertEqual(metrics.loop_score(rows, [review, other])['next_review'],
                         dict(action='await-evidence', run=None))

    def test_reviewed_failure_does_not_reopen_or_disappear_from_outcomes(self):
        rows = [run_row('restart', interventions=1)]
        review = dict(metrics.loop_score(rows)['next_review'], outcome='inconclusive', receipt='original/recovery-event')
        score = metrics.loop_score(rows, [review])
        self.assertEqual(score['next_review'], dict(action='await-evidence', run=None))
        self.assertEqual(score['costs']['interventions']['known_sum'], 1)
        self.assertEqual(metrics.loop_score(rows+[run_row('new', interventions=1)], [review])['next_review']['run'], 'new')
        self.assertEqual(metrics.loop_score([dict(rows[0], receipt='new-observation')], [review])['next_review']['run'], 'restart')
        with self.assertRaises(ValueError):
            metrics.loop_score(rows, [dict(review, receipt='')])
