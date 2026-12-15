"""Check panel integrity separately from native delivery results."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'devtools'))
import business_panel as panel

SOLUTIONS = {
    'outage': '''active = set()
for start, end in x:
    active.update(range(start, end))
result = len(active)''',
    'provision': '''units, weights = x
parts = [divmod(units*w, sum(weights)) for w in weights]
result = [part[0] for part in parts]
for i in sorted(range(len(parts)), key=lambda i: -parts[i][1])[:units-sum(result)]:
    result[i] += 1''',
    'watermark': '''latest = {}
for device, revision, value in x:
    if device not in latest or revision >= latest[device][0]:
        latest[device] = revision, value
result = {k: v for k, (_, v) in latest.items() if v is not None}''',
    'reorder': '''result = {}
for sku, (stock, inbound, committed, target, pack) in x.items():
    gap = target - stock - inbound + committed
    if gap > 0:
        result[sku] = (gap+pack-1)//pack*pack''',
    'cashflow': '''import itertools
daily = list(itertools.accumulate(x, initial=0))
result = [-min(daily), daily.index(min(daily))]''',
    'shifts': '''result = max((sum(a <= t < b for a,b in x) for t,_ in x), default=0)''',
    'consent': '''flags = {(customer, channel): flag for customer, channel, flag in x}
result = sorted(c for c, k in flags if k == 'sms' and flags[c,k] and flags.get((c,'email')))''',
    'reminders': '''from datetime import date, timedelta
result = []
for iso in x:
    d = date.fromisoformat(iso)+timedelta(days=1)
    while d.weekday() > 4:
        d += timedelta(days=1)
    result.append(d.isoformat())''',
}


class BusinessPanel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/'panel'
        panel.prepare(self.root)
        self.plan = panel.live.ev.read(self.root/'plan.json')

    def test_binding_requires_a_real_terminal_and_explicit_pair(self):
        base=dict(case='a',entry='ordinary',build='1',model='flash',fixture='d',permission='a',
                  qualified=True,extra=0,seconds=17,control_run='one',arm='baseline',pair='p')
        current=dict(base,seconds=13,arm='trial',control_run='two')
        self.assertEqual(panel.paired_result(base,current)['net_seconds'],4)
        for invalid in (dict(qualified=False),dict(control_run='one'),dict(fixture='x'),dict(model='other'),
                        dict(pair=None),dict(seconds=None),dict(arm='baseline')):
            self.assertIsNone(panel.paired_result(base,dict(current,**invalid))['net_seconds'])
        report=panel.summary(self.root,self.plan)
        self.assertEqual(report['measures']['zero_touch_rate'],dict(n=0,total=20,unknown=20,rate=0))
        self.assertFalse(panel.terminal_verified(dict(qualified=True, original_gate=True)))

    def test_new_commissioning_fixtures_do_not_change_the_frozen_cohort(self):
        names = {row['case'] for row in self.plan['jobs']}
        self.assertEqual(len(names), 20)
        self.assertEqual(names, {Path(item).name for item in panel.PANEL}|set(panel.OPERATIONS))
        self.assertFalse(names.intersection({'cash-audit','guide-entrances','bulletins-alpha','bulletins-beta'}))

    def test_public_only_solution_fails_held_out_examples(self):
        self.assertEqual(set(SOLUTIONS), set(panel.OPERATIONS))
        for name, solution in SOLUTIONS.items():
            with self.subTest(name=name):
                case = self.root/'cases'/name
                project = case/'project'
                program = project/'operation.py'
                def check(script, *args):
                    return subprocess.run([sys.executable, '-BI', script, *args], cwd=project, capture_output=True)
                self.assertNotEqual(check('check.py').returncode, 0)
                expected = panel.OPERATIONS[name][1][0][1]
                program.write_text('print('+repr(json.dumps(expected))+')')
                self.assertEqual(check('check.py').returncode, 0)
                self.assertNotEqual(check(case/'grade.py', project).returncode, 0)
                program.write_text('import json, sys\nx = json.load(sys.stdin)\n'+solution+'\nprint(json.dumps(result))\n')
                for run in [check('check.py'), check(case/'grade.py', project)]:
                    self.assertEqual(run.returncode, 0, run.stderr)

    def test_experiments_start_empty_and_each_registered_task_can_be_authorized(self):
        report = panel.summary(self.root, self.plan)
        self.assertEqual((report['planned'], report['qualified'], report['zero_touch']), (20,0,0))
        self.assertEqual(sum(r['entry'] == 'ordinary' for r in report['rows']), 12)
        native = panel.live.ev.load(ROOT/'scripts/goal_delivery.py')
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.root/'home/.claude')):
            for row in report['rows']:
                if row['entry'] != 'registered':
                    continue
                case = self.root/'cases'/row['case']
                task = panel.live.ev.read(case/'task.json')
                for command in task['checks']:
                    command['argv'][0] = sys.executable
                native.authorize(case/'project', task)

    def test_no_speed_or_zero_touch_claim_from_partial_results(self):
        rows = panel.summary(self.root, self.plan)['rows']
        for row in rows:
            if row['case'] == 'release-summary':
                row.update(state='completed', qualified=True, zero_touch=True, close_seconds=63)
        observed = panel.measures(rows)
        self.assertIsNone(observed['zero_touch_90'])
        self.assertIsNone(observed['close_40_percent_faster'])
        for row in rows:
            row.update(state='completed', qualified=True, zero_touch=True, close_seconds=140)
        self.assertFalse(panel.measures(rows)['close_40_percent_faster'])
        for row in rows[:2]:
            row['zero_touch'] = False
        self.assertTrue(panel.measures(rows)['zero_touch_90'])
        rows[2]['zero_touch'] = False
        self.assertFalse(panel.measures(rows)['zero_touch_90'])

    def test_intervention_diagnostics_do_not_give_delivery_credit_for_a_good_artifact(self):
        jobs = [j for j in self.plan['jobs'] if j['entry']=='ordinary']
        live = panel.live
        for job in jobs[:2]:
            case = self.root/'cases'/job['case']
            out = self.root/'runs'/job['case']
            out.mkdir(parents=True)
            prompt = '/goal-loop-host:goal-loop '+live.ev.read(case/'task.json')['objective']
            live.ev.save(out/'freeze.json', dict(build=self.plan['build'], entry_mode='ordinary',
                         initial_files=live.ev.tree(case/'project'), grader=live.ev.sha(case/'grade.py'),
                         prompt_sha256=panel.hashlib.sha256(prompt.encode()).hexdigest()))
            live.ev.save(out/'result.json', dict(build=self.plan['build'], state='needs-intervention',
                         source='experiment', native_build_verified=True, entry_mode='ordinary',
                         main_models=[self.plan['model']], user_submissions=1, independent_pass=True,
                         original_gate=None, qualified=False, permission_requests=1, extra_interventions=0))
        (case/'grade.py').write_text('raise SystemExit(0)')
        report = panel.summary(self.root, self.plan)
        metrics = report['measures']['by_entry']['ordinary']
        self.assertEqual((metrics['permission_requests'], metrics['extra_interventions']), (2, 0))
        self.assertEqual((metrics['independently_passed'], metrics['passed_without_gate']), (1, 1))
        self.assertEqual((report['qualified'], report['zero_touch']), (0, 0))
        self.assertIsNone(report['measures']['zero_touch_90'])

    def test_changed_inputs_do_not_launch_and_native_error_stops_next_submission(self):
        job = self.plan['jobs'][0]
        case = self.root/'cases'/job['case']
        out = self.root/'runs'/job['case']
        original = (case/'grade.py').read_bytes()
        (case/'grade.py').write_bytes(original+b'\n')
        with patch.object(panel.live, 'fingerprint', return_value=self.plan['build']), \
             patch.object(panel.subprocess, 'run') as invoke:
            with self.assertRaisesRegex(ValueError, 'frozen inputs'):
                panel.run(self.root, self.plan)
            invoke.assert_not_called()
            (case/'grade.py').write_bytes(original)
            def unavailable(*args, **kwargs):
                out.mkdir(parents=True)
                panel.live.ev.save(out/'result.json', dict(state='native-error'))
            invoke.side_effect = unavailable
            panel.run(self.root, self.plan)
            invoke.assert_called_once()
        report = panel.summary(self.root, self.plan)
        self.assertEqual(report['qualified'], 0)
        self.assertEqual(sum(r['state'] == 'not-started' for r in report['rows']), 19)
