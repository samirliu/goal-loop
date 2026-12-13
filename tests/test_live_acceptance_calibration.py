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
