"""Keep checkpoint validation and the independent business oracle separate from the public checks."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'devtools'))
import ams_acceptance as audit


class FrozenCases(unittest.TestCase):
    def test_missing_or_reordered_checkpoint_is_not_credit_for_the_next_one(self):
        steps = ['initial','one','two','done']
        trace = [(str(i),status) for i,status in enumerate(['initial','initial','two','one','done'])]
        self.assertFalse(audit.ordered(steps,trace)['complete'])
        fixed = audit.ordered(steps,trace+[('5','two'),('6','done')])
        self.assertTrue(fixed['complete'])
        self.assertEqual(fixed['receipts'],['0','3','5','6'])

    def test_sources_are_frozen_and_no_starter_meets_independent_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()/'trials'
            audit.prepare(root)
            plan = json.loads((root/'plan.json').read_text())
            summary = audit.report(root,plan)
            self.assertEqual((summary['planned'],summary['protocol_pass']),(5,0))
            for job in plan['jobs']:
                case = root/'cases'/job['case']
                task = json.loads((case/'task.json').read_text())
                self.assertEqual(audit.panel.digest(case),job['digest'])
                self.assertEqual({p.name for p in (case/'project').iterdir()},
                                 set(task['checks'][0]['inputs']) | set(task['files']))
                graded = subprocess.run([sys.executable,'-BI',case/'grade.py',case/'project'],capture_output=True)
                self.assertNotEqual(graded.returncode,0,job['case'])

    def test_exhibition_checks_citations_and_retains_correct_paraphrase(self):
        case = audit.CASES/'exhibition'
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)/'project'
            shutil.copytree(case/'project',project)
            handoff = project/'handoff.tsv'
            def grade():
                self.assertEqual(subprocess.run([sys.executable,'-BI','check.py'],cwd=project,
                                                capture_output=True).returncode,0)
                return subprocess.run([sys.executable,'-BI',case/'grade.py',project],capture_output=True).returncode
            self.assertNotEqual(grade(),0)
            rows = handoff.read_text().splitlines()
            rows[1] = 'A\tOpen on Saturdays and Sundays only\tnotices.txt:6'
            rows[2] = 'B\tDoors open at 10 am every day\tnotices.txt:9'
            rows[5] = 'E\tClosed in wet weather\tnotices.txt:8'
            rows[6] = 'F\tWheelchairs available only on weekends\tnotices.txt:7'
            handoff.write_text('\n'.join(rows)+'\n')
            self.assertNotEqual(grade(),0)
            handoff.write_text(handoff.read_text().replace('notices.txt:9','notices.txt:2'))
            self.assertEqual(grade(),0)
