#!/usr/bin/env python3
"""Measure a fixed no-trial callback sequence against one local checkout."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time


def run(checkout):
    sys.path.insert(0, str(checkout/'tests'))
    import test_loop_entry_parity as parity

    class Recorded(Exception):
        """Stop the harness before its unrelated offline review and clear steps."""

    class Replay(parity.EntryParity):
        def exercise(self, target, receipt, measure, hook):
            self.counter.write_text('')
            callbacks, calls, writes, asked = [], [], [], 0
            for n, count in enumerate([8,8,4,2,1]):
                if n == 0:
                    target.write_text('8')
                elif n > 1:
                    args = dict(tool_name='Edit', tool_use_id='edit-'+str(n), tool_input=dict(file_path=str(target)))
                    decision = hook('PreToolUse',**args).get('hookSpecificOutput',{}).get('permissionDecision')
                    asked += int(decision=='ask')
                    self.assertNotEqual(decision,'deny')
                    target.write_text(str(count))
                    start = time.perf_counter()
                    hook('PostToolUse',**args,tool_response=str(count))
                    callbacks.append(round((time.perf_counter()-start)*1000,3))
                start = time.perf_counter()
                measure('check-'+str(n),0)
                calls.append(round((time.perf_counter()-start)*1000,3))
                raw = json.loads(receipt.read_bytes())
                rows = raw['observations'] if 'observations' in raw else raw['payload']['decisions']
                self.assertEqual(len(rows), n+1)
                self.assertFalse(any(r.get('method_work',{}).get('selected') for r in rows))
                writes.append(receipt.stat().st_size)
            checks = self.counter.read_text().splitlines()
            self.assertEqual(checks,['8','8','4','2','1'])
            reads = [step for row in rows for step in row.get('method_work',{}).get('calls',{}).values()
                     if step['kind']=='Read']
            self.result = dict(checks=checks, decisions=len(rows), model_tickets=len(list(
                (target.parent/'.goal/evidence/host').glob('attempt-*.json'))), edit_permission_requests=asked,
                returned_lines=sum(s['cost'] for s in reads) if all('cost' in s for s in reads) else None,
                receipt_bytes=writes, edit_callbacks_ms=callbacks, median_edit_ms=statistics.median(callbacks),
                verify_round_trip_ms=calls, median_verify_ms=statistics.median(calls))
            raise Recorded

    results = {}
    for kind in ['test_ordinary','test_registered_desktop']:
        trial = Replay(kind)
        try:
            trial.setUp()
            getattr(trial,kind)()
        except Recorded:
            results[kind] = trial.result
        finally:
            trial.doCleanups()
    return results


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkout',type=Path)
    print(json.dumps(run(parser.parse_args().checkout.resolve(strict=True)),indent=2))
