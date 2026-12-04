import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('metrics', Path(__file__).resolve().parents[1]/'devtools/delivery_metrics.py')
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def run_row(name, **fields):
    row = dict(run=name, receipt='receipts/'+name, delivered_on_time=True, accepted=True,
               completion_claimed=True, interventions=0, wall_seconds=10, tokens=20)
    return dict(row, **fields)


class LoopScore(unittest.TestCase):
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
        review = dict(first, outcome='fixed-in-replay', receipt='trace/first-review')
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
