from pathlib import Path
import csv
rows = list(csv.reader(Path('differences.tsv').read_text().splitlines(), delimiter='\t'))
assert rows[0] == ['id', 'order', 'net']
assert len(rows) == 4 and sum(int(r[2]) for r in rows[1:]) == 2006
