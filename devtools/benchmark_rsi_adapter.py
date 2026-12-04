#!/usr/bin/env python3
"""Measure paired latency and request counts with a fixed adapter fixture."""
import argparse
import json
import math
from pathlib import Path
import random
import subprocess


def p95(values):
    return sorted(values)[math.ceil(len(values)*.95)-1]


def measure(rows):
    def milliseconds(seconds):
        return round(1000*p95(seconds), 1)

    def delta(metric):
        return milliseconds([row['policy'][metric]-row['baseline'][metric] for row in rows])

    return dict(pairs=len(rows), all_call_deltas_zero=all(row['policy']['postCount'] == row['baseline']['postCount']
                for row in rows), entry_delta_p95_ms=delta('goalEntrySeconds'),
                submission_delta_p95_ms=delta('submitToBusinessSeconds'),
                submission_ms={arm: milliseconds([row[arm]['submitToBusinessSeconds'] for row in rows])
                               for arm in ('baseline', 'policy')})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pairs', type=int, default=30)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or args.pairs < 1:
        parser.error('provide a fixture command and at least one pair')
    args.output.mkdir(parents=True, exist_ok=True)
    picker = random.Random(450)
    summary = {}
    with (args.output/'sdk-performance.jsonl').open('x') as ledger:
        for temperature in ('cold', 'warm'):
            rows = []
            for pair in range(args.pairs):
                order = ['baseline', 'policy']
                picker.shuffle(order)
                results = {}
                for arm in order:
                    stdout = subprocess.check_output([*command, arm, temperature], timeout=35)
                    results[arm] = json.loads(stdout)
                rows.append(results)
                row = dict(temperature=temperature, pair=pair, order=order, arms=results)
                ledger.write(json.dumps(row)+'\n')
                ledger.flush()
            summary[temperature] = measure(rows)
    (args.output/'sdk-performance-summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
