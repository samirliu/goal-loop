"""The frozen product comparison retains missing pairs and spent work."""
import importlib.util
from pathlib import Path
import unittest


SPEC = importlib.util.spec_from_file_location('delivery_metrics', Path(__file__).resolve().parents[1]/'devtools/delivery_metrics.py')
metrics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(metrics)
POLICY_SPEC = importlib.util.spec_from_file_location('policy_learning', Path(__file__).resolve().parents[1]/'scripts/goal_policy_learning.py')
learning = importlib.util.module_from_spec(POLICY_SPEC)
POLICY_SPEC.loader.exec_module(learning)
adapter = learning.evidence.host


class ProductScore(unittest.TestCase):
    def windows(self):
        groups, records = [], []
        for index in range(18):
            group = dict(source=f'group-{index}', family=metrics.RSI_FAMILIES[index//6], primary='final',
                         order=['plugin', 'native'] if index%2 else ['native', 'plugin'])
            groups.append(group)
            observed = {'source': group['source']}
            for arm in metrics.RSI_ARMS:
                started = 300*index+group['order'].index(arm)*140
                observed[arm] = dict(setup_seconds=0, learning_worker_seconds=0, attempts=[
                    dict(id='final', submitted_epoch=started, qualified=True, receipt='observer-result',
                         wall_seconds=75 if arm=='plugin' else 100, interventions=0, worker_seconds=50)])
            records.append(observed)
        return groups, records

    def test_points_exact_sign_and_family_guard(self):
        groups, observations = self.windows()
        score = metrics.rsi_product_cohort(groups, observations)
        self.assertEqual(score['means'], dict(plugin=85, native=65))
        self.assertEqual(score['sign_p'], 1/2**18)
        self.assertTrue(score['decision'])
        observations[0]['plugin']['attempts'][0]['qualified'] = False
        score = metrics.rsi_product_cohort(groups, observations)
        self.assertGreater(score['mean_margin'], 5)
        self.assertLess(score['sign_p'], .05)
        self.assertFalse(score['decision'])

    def test_incomplete_gate_keeps_known_setup_and_failed_attempt_worker_cost(self):
        groups, observations = self.windows()
        arm = observations[0]['plugin']
        arm.update(setup_seconds=12, learning_worker_seconds=40)
        arm['attempts'] += [dict(id='earlier-failure', worker_seconds=30, qualified=False, receipt='deadline'),
                            dict(id='unfinished-observation', worker_seconds=40, qualified=None)]
        score = metrics.rsi_product_cohort(groups, observations)
        self.assertIsNone(score['decision'])
        self.assertIsNone(score['sign_p'])
        self.assertEqual(score['groups'][0]['missing'], ['plugin'])
        self.assertEqual(score['costs']['plugin']['known_worker_seconds'], 18*50+110)
        self.assertEqual(score['costs']['plugin']['known_setup_seconds'], 12)
        arm['attempts'][-1].update(qualified=True, receipt='recovered-native-result')
        score = metrics.rsi_product_cohort(groups, observations)
        self.assertEqual(score['groups'][0]['arms']['plugin']['wall_seconds'], 79)
        self.assertAlmostEqual(score['groups'][0]['arms']['plugin']['worker_seconds'], 50+40/3)
        self.assertAlmostEqual(score['costs']['plugin']['worker_seconds_per_qualified'], (18*50+110)/19)

    def test_thresholds_and_confirmed_deadline_failure(self):
        faster = dict(qualified=True, wall_seconds=37, interventions=0, worker_seconds=45)
        slower = dict(qualified=True, wall_seconds=41, interventions=1, worker_seconds=50)
        self.assertEqual(metrics.rsi_pair(faster, slower), (90, 60))
        self.assertEqual(metrics.rsi_pair(faster, dict(slower, qualified=False)), (100, 0))
        self.assertEqual(metrics.rsi_pair(dict(faster, qualified=False), dict(slower, qualified=False)), (0, 0))

    def test_cost_gate_requires_equal_quality_and_no_material_secondary_loss(self):
        def run(index, role, wall):
            return dict(passed=True, seconds=wall, grant={'settings': {'effort': 'medium'}},
                        delivery_cost=dict(interventions=0, worker_seconds=50, receipt=f'{index}-{role}'))

        pairs = [(run(index, 'parent', 100), run(index, 'candidate', 80), False) for index in range(8)]
        result = learning.cost_qualification('wall_seconds', pairs, pilot=False)
        self.assertTrue(result['passed'])
        self.assertEqual(result['sign_p'], 1/2**8)
        self.assertTrue(learning.cost_qualification('wall_seconds', pairs[:2], pilot=True)['passed'])
        pairs[-1][1]['seconds'] = 98
        self.assertTrue(learning.cost_qualification('wall_seconds', pairs, pilot=False)['passed'])
        self.assertFalse(learning.cost_qualification('wall_seconds', pairs[-2:], pilot=True)['passed'])
        pairs[0][1]['passed'] = False
        self.assertFalse(learning.cost_qualification('wall_seconds', pairs, pilot=False)['passed'])
        pairs[0][1]['passed'] = True
        pairs[0][1]['delivery_cost']['interventions'] = 1
        result = learning.cost_qualification('wall_seconds', pairs, pilot=False)
        self.assertFalse(result['passed'])
        self.assertEqual(result['secondary_losses'], ['interventions'])
        pairs[0][1]['delivery_cost']['receipt'] = pairs[0][0]['delivery_cost']['receipt']
        with self.assertRaisesRegex(ValueError, 'receipt reused'):
            learning.cost_qualification('wall_seconds', pairs, pilot=False)

    def test_registered_policy_read_uses_one_matching_tool_result(self):
        root = Path('/tmp/work').resolve()
        ticket = dict(binding=dict(project=str(root), carrier=dict(tool_use_id='read-1', file=str(root/'cli.py'))),
                      frame={'bundle': {'items': ['Keep empty input distinct from missing input.']}, 'ticket': 'test-ticket'})
        block = dict(type='tool_use', id='read-1', name='Read', input={'file_path': '/tmp/work/cli.py'})
        self.assertTrue(adapter.read_launch(block, ticket))
        self.assertFalse(adapter.read_launch(dict(block, input={'file_path': '/tmp/other/cli.py'}), ticket))
        tool_result = dict(type='tool_result', tool_use_id='read-1', content='artifact text')
        emitted = '<system-reminder>\nPostToolUse:Read hook additional context: '+adapter.read_policy_text(ticket['frame'])+'\n</system-reminder>'
        frame = dict(type='text', text=emitted)

        def request(*blocks):
            return {'messages': [dict(role='user', content=list(blocks))]}

        self.assertTrue(adapter.executor_slot(request(tool_result, frame), 'read-1', ticket))
        self.assertFalse(adapter.executor_slot(request(tool_result), 'read-1', ticket))
        self.assertFalse(adapter.executor_slot(request(tool_result, frame, frame), 'read-1', ticket))
        self.assertFalse(adapter.executor_slot(request(dict(tool_result, tool_use_id='read-2'), frame), 'read-1', ticket))
        history = request(dict(tool_result, tool_use_id='old-read'), dict(frame, text=emitted.replace('test-ticket', 'old-ticket')))
        history['messages'].extend(request(tool_result, frame)['messages'])
        self.assertTrue(adapter.executor_slot(history, 'read-1', ticket))


if __name__ == '__main__':
    unittest.main()
