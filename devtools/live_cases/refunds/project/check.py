from pathlib import Path
from runpy import run_path

total = run_path(str(Path(__file__).with_name('totals.py')))['net_cents']
assert total([]) == 0
assert total([('C1', 'charge', 1200), ('R1', 'refund', 200), ('R1', 'refund', 200)]) == 1000
assert total([('A', 'charge', 1200), ('A', 'charge', 1200), ('B', 'charge', 1200)]) == 2400
assert total([('R2', 'refund', 50)]) == -50
print('Net totals verified')
