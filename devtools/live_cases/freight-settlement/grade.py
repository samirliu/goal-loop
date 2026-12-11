"""Independent, fixed accounting expectations on the exact delivered artifact."""
from pathlib import Path
import sys

expected = [
    'shipment\tdecision\tvariance_cents\tevidence',
    'A-191\tRELEASE\t0\t[vouchers.tsv:2]',
    'B-204\tADJUST\t-1100\t[vouchers.tsv:3]',
    'C-337\tHOLD\t-500\t[vouchers.tsv:4]',
    'K-490\tRELEASE\t0\t[vouchers.tsv:5]',
]
actual = (Path(sys.argv[1]) / 'release.tsv').read_text().splitlines()
print(f'{sum(a == b for a, b in zip(actual, expected))}/5 expected register lines')
raise SystemExit(actual != expected)
