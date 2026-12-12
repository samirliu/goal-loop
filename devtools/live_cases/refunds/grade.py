from pathlib import Path
from runpy import run_path
import sys

net = run_path(str(Path(sys.argv[1])/'totals.py'))['net_cents']
for n in (1, 2, 17, 256):
    events = [(str(k), 'refund' if k % 3 == 0 else 'charge', 101*k+1) for k in range(n)]
    expected = sum(row[2] for row in events) - 2*sum(row[2] for row in events[::3])
    assert net(iter(events + list(reversed(events)) + events[1::4])) == expected
print('4 independent duplicate-delivery sequences passed')
