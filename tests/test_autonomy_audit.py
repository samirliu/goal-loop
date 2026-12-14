"""Cross-check only original inputs and same-owner native receipts."""
from hashlib import sha256
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'devtools'), *sys.path]):
    import autonomy_audit as audit


class Audit(unittest.TestCase):
    def setUp(self):
        self.initial = {'answer.txt':'original'}
        self.command = 'python3 check.py'
        cp = dict(initial_files=self.initial, files=self.initial, criterion='AC-1',
                  command_sha256=sha256(self.command.encode()).hexdigest())
        event = dict(source='tool',run='r',contract='c',controller=['a'])
        self.first = dict(event, entry_checkpoint=cp, observation=[], artifact='one', tool_use_id='1',
                          details={'AC-1':dict(exit=1)}, at=2)
        self.final = dict(event, observation=['AC-1'], details={'AC-1':dict(exit=0)},
                          artifact='two',tool_use_id='2',started=3)

    def receipt(self, last):
        body = dict(version=2,source='ordinary-verify',run='r',contract='c',observations=[self.first,last])
        return dict(body,sha256=audit.metrics.decision_receipt.decision_digest(body))

    def test_unobserved_sides_are_unknown_and_pilot_is_separate(self):
        import autonomy_audit as audit
        plan = audit.pair_plan()
        self.assertEqual(set(plan), set("ABCDEFGHIJL"))
        self.assertEqual(set(audit.pair_plan(offline=True)), {"K"})
        self.assertEqual(audit.metrics.paired_actions(plan, {})["unknown"], 22)

    def test_receipt_requires_order_identity_and_final_bytes(self):
        def check(last, target='two'):
            return audit.measured_stages(self.receipt(last),'r','c',self.command,self.initial,target)
        self.assertTrue(check(self.final))
        for change in (dict(started=1),dict(controller=['b']),dict(tool_use_id='1'),
                       dict(contract='d'),dict(observation=[]),dict(details={})):
            self.assertFalse(check(dict(self.final,**change)))
        self.assertFalse(check(self.final,'changed'))

    def test_modified_feedback_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = root/'one/project/.goal/evidence'
            evidence.mkdir(parents=True)
            raw = self.receipt(self.final)
            raw['observations'].pop()
            (evidence/'verification-feedback.json').write_text(json.dumps(raw))
            with self.assertRaisesRegex(ValueError,'feedback digest'):
                audit.audit(root)
