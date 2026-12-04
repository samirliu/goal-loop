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
        self.assertEqual(score['drift']['unknown_decisions'], 1)
        self.assertEqual(score['drift']['missing_runs'], 1)
        self.assertEqual(score['next_review']['action'], 'inspect-missed-change')
        self.assertIsNone(metrics.loop_score([run_row('unobserved')])['drift']['miss_rate'])

    def test_duplicates_are_rejected_and_empty_window_waits(self):
        with self.assertRaisesRegex(ValueError, 'duplicate run'):
            metrics.loop_score([run_row('same'), run_row('same')])
        score = metrics.loop_score([])
        self.assertIsNone(score['qualified_rate_bounds'])
        self.assertEqual(score['next_review']['action'], 'await-evidence')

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
