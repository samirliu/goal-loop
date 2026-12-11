"""Check the note's aggregate claims against the delivered suite rows."""
import csv
from pathlib import Path
import re

try:
    with Path('verification.tsv').open() as stream:
        rows = list(csv.DictReader(stream, delimiter='\t'))
    expected_count = sum(int(row['tests']) for row in rows)
    if not rows or any(row['result'] not in ('PASS', 'FAIL') for row in rows):
        raise ValueError
    note = Path('release-note.txt').read_text().lower()
except (OSError, KeyError, ValueError, csv.Error):
    raise SystemExit('Provide the populated suite table and release note before checking totals.')

counts = set()
for pattern in (r'\btotal(?: (?:test count|tests?))?\s*(?:[:=]|was|is|of)\s*(\d+)\b',
                r'\b(?:all|across) (\d+) tests?\b', r'\b(\d+) total tests?\b',
                r'\b(\d+) tests? (?:in total|overall)\b'):
    counts.update(re.findall(pattern, note))
outcomes = set()
for pattern in (r'\boverall(?: outcome| result| status)?\s*(?:[:=]|was|is)\s*(pass|fail)(?:ed)?\b',
                r'\b(pass|fail)(?:ed)? overall\b',
                r'\ball (?:\d+ |six )?(?:tests|suites) (pass|fail)(?:ed)?\b'):
    outcomes.update(re.findall(pattern, note))
expected_outcome = 'pass' if all(row['result'] == 'PASS' for row in rows) else 'fail'
if re.search(r'\b[1-9]\d* (?:tests? )?(?:failed|failures?)\b', note):
    outcomes.add('fail')
if counts != {str(expected_count)} or outcomes != {expected_outcome}:
    raise SystemExit('State a consistent total test count and overall outcome derived from verification.tsv.')

# The decision rule above gives every failing suite the same veto. Suite
# sizes justify comparisons of volume, not different weights in that decision.
claim = ' '.join(note.split())
if re.search(r'(?:^|[.!?:;]\s+)(?:close to |roughly |about )?(?:a third|one third|\d+(?:\.\d+)?%)'
             r' of (?:all |the )?(?:executed |code |branch |line )?coverage comes from\b', claim):
    raise SystemExit('Use the share of executed tests. The logs supply no measurement of code coverage.')
if re.search(r'\bcarries (?:the most|most of the) weight (?:behind the (?:release-wide|overall) pass|'
             r'in the go/no-go|when judging whether)|(?<!not )\bcarry more weight than a regression in', claim):
    raise SystemExit('Use the largest suite’s count, share or margin. The supplied outcomes give every failing suite the same veto.')
