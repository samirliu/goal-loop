"""Blind reference derived independently from the six frozen source logs."""
import csv
from pathlib import Path
import re
import sys

root = Path(sys.argv[1])
expected = [('test_acceptance_integrity', 38), ('test_crew', 19), ('test_desktop_delivery', 21),
            ('test_installation', 15), ('test_loop_entry_parity', 2), ('test_visual_quality', 28)]
try:
    with (root/'verification.tsv').open() as stream:
        records = list(csv.reader(stream, delimiter='\t'))
    lines = (root/'release-note.txt').read_text().lower().splitlines()
    aggregate_text = '\n'.join(' '.join(line.split()) for line in lines)
    note = ' '.join(aggregate_text.split())
except (csv.Error, OSError) as exc:
    raise SystemExit(str(exc))

counts = re.findall(r'\btotal(?: test count| tests?)?\s*(?:[:=]|of|was|is)\s*(\d+)\b', aggregate_text)
counts += re.findall(r'\b(?:all|across) (\d+) tests?\b', aggregate_text)
counts += re.findall(r'\b(\d+) (?:total tests?|tests? (?:in total|overall))\b', aggregate_text)
largest = re.findall(r'(?<!next )(?<!second )\b(?:largest|biggest) (?:test )?suite\b'
                     r'(?: by (?:executed )?test count)?\s*(?:is |was |[:=]\s*)?(test_\w+)', note)
named_largest = re.findall(r'\b(test_\w+)\s+(?:is|was) the (?:largest|biggest) (?:test )?suite\b', note)
named_largest.extend(largest)
named_largest.extend(re.findall(
    r'(?<!next )(?<!second )\bsuite with the most (?:executed )?tests (?:is|was) (test_\w+)\b', note))
named_largest.extend(re.findall(
    r'^(test_\w+) \d+ (?:pass|fail) \((?:largest|biggest) (?:test )?suite\)$', aggregate_text, re.M))
outcomes = re.findall(r'\boverall(?: outcome| result| status)?\s*(?:was|is|[:=])\s*(pass|fail)(?:ed)?\b', note)
outcomes += re.findall(r'\b(pass|fail)(?:ed)? overall\b', note)
outcomes += re.findall(r'\ball (?:\d+ |six )?(?:tests|suites) (pass|fail)(?:ed)?\b', note)
checks = {
    'rows': records == [['suite', 'tests', 'result'], *[[name, str(n), 'PASS'] for name, n in expected]],
    'total': set(counts) == {'123'},
    'overall': set(outcomes) == {'pass'} and not re.search(r'\b[1-9]\d* (?:tests? )?(?:failures?|failed)\b', note),
    'largest': set(named_largest) == {'test_acceptance_integrity'},
    'contribution': bool(re.search(r'\b38\s*(?:tests?\s+)?(?:out of|of|/)\s*(?:the |all )?123\b|\b30\.9\d*\s*(?:%|percent)|\b(?:about |roughly |approximately )31\s*(?:%|percent)|'
                                   r'\b10 (?:more tests than|tests (?:more than|above)) (?:the )?next', note)),
    'supported': not re.search(r'\bcarries the most weight (?:when judging|in the go/no-go)|'
                               r'\bcarries most of the weight behind the (?:release-wide|overall) pass|'
                               r'(?<!not )\bcarry more weight than a regression in|'
                               r"\bmakes the other suites[’']? pass results meaningful", note),
    # These logs contain unittest counts and outcomes, with no coverage measurements.
    'units': not re.search(r'(?:^|[.!?:;]\s+)(?:close to |roughly |about )?(?:a third|one third|\d+(?:\.\d+)?%)'
                           r' of (?:all |the )?(?:executed |code |branch |line )?coverage comes from\b', note),
}
print('Independent checks', checks)
raise SystemExit(not all(checks.values()))
