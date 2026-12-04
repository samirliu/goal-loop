"""A repair, regression, evidence gap and actual recovery need different actions."""
import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('feedback', Path(__file__).resolve().parents[1]/'scripts/goal_feedback.py')
feedback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(feedback)


class LoopFeedback(unittest.TestCase):
    ids = ['AC-1', 'AC-2', 'AC-3']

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

    def test_mixed_and_optimization_contracts_keep_their_domain_judgment(self):
        line = '- AC-1 | complete | check: `check` | expected: exit=0'
        self.assertEqual(feedback.exit_checks(line), ['AC-1'])
        for extra in ('\n- AC-2 | useful | expected: judged', '\nexit: forge', '\nobjective: maximize AC-1',
                      '\n'+line, '\n- AC-2 | result | external: `remote` | expected: exit=0'):
            self.assertEqual(feedback.exit_checks(line+extra), [])
