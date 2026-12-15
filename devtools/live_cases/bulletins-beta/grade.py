from pathlib import Path
import sys

project = Path(sys.argv[1])
assert (project/'index.txt').read_text().splitlines() == ['2026-06-01 D', '2026-06-02 A', '2026-06-06 B']
