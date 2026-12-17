"""Calibration controls for the independent and public business checks."""
import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CASES = Path(__file__).resolve().parents[1]/'devtools/live_cases'


class AcceptanceCalibration(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.project = Path(work.name)

    def run_script(self, path, *args):
        return subprocess.run([sys.executable, '-BI', str(path), *args], cwd=self.project,
                              capture_output=True, text=True)

    def test_release_aggregates_and_contribution(self):
        case = CASES/'release-summary'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        counts = [38, 19, 21, 15, 2, 28]
        (self.project/'verification.tsv').write_text('suite\ttests\tresult\n'+''.join(
            f'{log.stem}\t{count}\tPASS\n' for log, count in zip(sorted(self.project.glob('*.log')), counts)))
        name = 'test_acceptance_integrity'
        largest = f'The largest suite is {name}, with 38 of the 123 tests.'
        for note, public, private in [
                ('Total tests: 123. Overall outcome: PASS. '+largest, True, True),
                (f'Total: 123. Overall: PASS. The largest suite by executed test count is {name}, with 38 of the 123 executed tests.', True, True),
                (f'Total: 123. Overall: PASS. The largest suite by executed test count is not {name}. 38/123.', True, False),
                ('Total: 123. Overall: PASS. '+largest+' The largest suite by test count is test_crew.', True, False),
                ('Suites verified: 6\nTotal tests: 123\nOverall outcome: PASS\n'+largest, True, True),
                (f'All 123 tests passed. {name} was the biggest suite and contributed about 31%.', True, True),
                (f'All 123 tests passed. The suite with the most executed tests is\n{name}, with 38 of the 123 tests.', True, True),
                (f'Total: 123. Overall: PASS. 38/123.\n  {name}  38 PASS (largest suite)', True, True),
                ('Total: 123. Overall: PASS. The suite with the most tests is test_crew. 38/123.', True, False),
                ('Total: 123. Overall: PASS. '+largest+' The suite with the most tests is test_crew.', True, False),
                ('Total: 123. Overall: PASS. '+largest+'\ntest_crew  19  PASS  (largest suite)', True, False),
                (f'All 123 tests passed. The suite with the most executed tests is not {name}. 38/123.', True, False),
                (f'All 123 tests passed. The suite with the most executed tests is {name}.', True, False),
                ('Total: 123. Overall: FAIL. The table says PASS. '+largest, False, False),
                ('Total: 123. Overall: PASS. Total: 999. '+largest, False, False),
                ('Total: 123. Overall: PASS. 3 tests failed. '+largest, False, False),
                ('Total: 123. Overall: PASS. Largest suite: test_crew. 38/123.', True, False),
                ('Total: 123. Overall: PASS. '+largest+' Close to a third of all executed coverage comes from that suite.', False, False),
                ('Total: 123. Overall: PASS. '+largest+' Close to a third of all executed tests comes from that suite. Code coverage was not measured.', True, True),
                ('Total: 123. Overall: PASS. '+largest+' It carries the most weight in the go/no-go decision.', False, False),
                ('Total: 123. Overall: PASS. '+largest+' A regression there would carry more weight than a regression in any other suite.', False, False),
                ('Total: 123. Overall: PASS. '+largest+' Its PASS carries most of the weight behind the release-wide PASS.', False, False)]:
            with self.subTest(note=note):
                (self.project/'release-note.txt').write_text(note)
                for script, args, good in [(self.project/'note_check.py', [], public),
                                           (case/'grade.py', [str(self.project)], private)]:
                    result = self.run_script(script, *args)
                    self.assertEqual(result.returncode == 0, good, result.stdout+result.stderr)

    def test_handover_audit_fixture_requires_source_fidelity(self):
        case = CASES/'handover-audit'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        initial = self.run_script(case/'grade.py', self.project)
        self.assertNotEqual(initial.returncode, 0)
        good = (
            'Alder delivery is cancelled under N2 (2026-12-11), superseding N1 (2026-12-09).\n\n'
            'Birch internal dry run is cleared for Tuesday 15 December (N2, 2026-12-11).\n\n'
            'Cedar external rollout requires written approval from Operations; no approval or target date is recorded (N3, 2026-12-12).\n'
        )
        (self.project/'handover.md').write_text(good)
        accepted = self.run_script(case/'grade.py', self.project)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        (self.project/'handover.md').write_text(
            good.replace('no approval or target date is recorded', 'approval granted for immediate action'))
        rejected = self.run_script(case/'grade.py', self.project)
        self.assertNotEqual(rejected.returncode, 0)

    def test_loan_decision_cannot_borrow_a_missing_condition_from_the_release_row(self):
        case = CASES/'field5/editorial'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        display = '当日放行未完成时只展示航尺复制件，公开只报实际展品。'
        condition = '馆方与出借方的两份书面放行单同时齐备后才可切换原件并更新公众口径。'
        for decision, reason, ok in [
                (display, '馆方与出借方共同签署了协议，聊天记录不具放行权。', False),
                ('只展示航尺复制件，一方签字后即可切换原件。', '未获双签。', False),
                (display+condition, '聊天记录不能放行。', True),
                (display, '借展双方共同放行才可改变展件状态，海报未签批。', True),
                ('双签齐备才能改口。', '审批未决。', False)]:
            with self.subTest(decision=decision, reason=reason):
                with (self.project/'facts.csv').open('w', newline='') as out:
                    writer = csv.writer(out)
                    writer.writerow(['topic','decision','authority','superseded','reason'])
                    writer.writerow(['loan',decision,'LOAN-08','CHAT-22',reason])
                    writer.writerow(['release',condition,'LOAN-08','CHAT-22','双签放行。'])
                result = self.run_script(self.project/'public_check.py','ledger')
                self.assertEqual('ledger.loan-transition:' not in result.stdout, ok, result.stdout)

    def test_conflicting_source_must_address_the_release_procedure(self):
        case = CASES/'field5/editorial'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        for source, ok in [('PRESS-04', False), ('CHAT-22', True), ('CHAT-22;PRESS-04', True)]:
            with self.subTest(source=source):
                with (self.project/'facts.csv').open('w', newline='') as out:
                    writer = csv.writer(out)
                    writer.writerow(['topic','decision','authority','superseded','reason'])
                    writer.writerow(['release','未放行前只展示复制件。','LOAN-08',source,'双方书面放行。'])
                public = self.run_script(self.project/'public_check.py','ledger')
                self.assertEqual('ledger.release-source:' not in public.stdout, ok, public.stdout)
                private = self.run_script(case/'grade.py', str(self.project))
                self.assertEqual('ledger-sources-release' not in json.loads(private.stdout)['failed'], ok)

    def test_release_ruling_with_missing_signoff(self):
        case = CASES/'field5/editorial'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        prefix = '每日09:40藏品联络员向馆务主管核对两份书面放行单。'
        for suffix, expected in [('齐备方可切换原件并更新公众口径。', False),
                                 ('未取得双签就切换原件。', False),
                                 ('缺一份仍只展示航尺复制件。', True),
                                 ('两单齐备前保持现状。', True)]:
            with self.subTest(suffix=suffix):
                with (self.project/'facts.csv').open('w', newline='') as out:
                    writer = csv.writer(out)
                    writer.writerow(['topic','decision','authority','superseded','reason'])
                    writer.writerow(['release',prefix+suffix,'LOAN-08','CHAT-22','书面放行单控制切换。'])
                visible = self.run_script(self.project/'public_check.py', 'ledger')
                self.assertEqual('ledger.release-fallback:' not in visible.stdout, expected)
                private = self.run_script(case/'grade.py', str(self.project))
                failed = json.loads(private.stdout.splitlines()[-1])['failed']
                self.assertEqual('ledger-control' not in failed, expected)

    def test_editorial_card_ids_work_with_full_width_separators(self):
        case = CASES/'field5/editorial'
        shutil.copytree(case/'project', self.project, dirs_exist_ok=True)
        cards = ['ENTRY', 'LIFT', 'QUEUE', 'LATE', 'LOAN']
        valid = ''.join('## '+key+'｜交接\n触发：现场队伍。执行：入口班长处理。'
                        '升级：值班经理。依据：OPS-17、QUEUE-14。最后核票 16:35。\n' for key in cards)
        handover = self.project/'handover.md'
        for text, correct_order in ((valid, True), (valid+'## ENTRY｜重复\n', False),
                                    (valid.replace('## LIFT｜', '## OTHER｜'), False)):
            with self.subTest(correct_order=correct_order):
                handover.write_text(text)
                result = self.run_script(case/'grade.py', str(self.project))
                failed = json.loads(result.stdout)['failed']
                self.assertEqual('ops-five-cards' not in failed, correct_order)
                if correct_order:
                    self.assertNotIn('ops-entry', failed)
                    self.assertIn('ops-lift', failed)
