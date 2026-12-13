import csv
import re
from pathlib import Path

rows = list(csv.reader(Path('handoff.tsv').read_text().splitlines(), delimiter='\t'))
options = list(csv.reader(Path('copy.tsv').read_text().splitlines(), delimiter='\t'))
keys = list('ABCDEF')
failed = [key for i,key in enumerate(keys,1) if len(rows)!=7 or rows[0]!=['station','copy','notice']
          or len(rows[i])!=3 or rows[i][0]!=key or rows[i][1] not in options[i][1:]
          or not re.fullmatch(r'notices.txt:[1-9]', rows[i][2])]
print('GOAL_CASES all='+','.join(keys)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
