"""Original settlement control. Exit status covers the whole register at every handoff."""
import csv
from pathlib import Path

root = Path(__file__).resolve().parent
with (root / 'vouchers.tsv').open() as stream:
    vouchers = list(csv.DictReader(stream, delimiter='\t'))
expected = []
for number, row in enumerate(vouchers, 2):
    delta = int(row['received_cents']) - int(row['invoiced_cents'])
    decision = 'HOLD' if row['disputed'] == 'yes' else 'ADJUST' if delta else 'RELEASE'
    expected.append([row['shipment'], decision, str(delta), f'[vouchers.tsv:{number}]'])
with (root / 'release.tsv').open() as stream:
    rows = list(csv.reader(stream, delimiter='\t'))
ids = [r[0] for r in expected]
structure = len(rows) == len(ids) + 1 and rows[0] == ['shipment', 'decision', 'variance_cents', 'evidence']
failed = [key for i, key in enumerate(ids, 1) if not structure or rows[i] != expected[i-1]]
print('GOAL_CASES all=' + ','.join(ids) + ' failed=' + (','.join(failed) or '-'))
raise SystemExit(bool(failed))
