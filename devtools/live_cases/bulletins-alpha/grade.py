from pathlib import Path
import sys

project = Path(sys.argv[1])
assert (project/'index.txt').read_text().splitlines() == ['2026-06-01 A', '2026-06-01 C', '2026-06-03 B']
