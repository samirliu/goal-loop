from pathlib import Path
import csv
import json

keys = ['stock','demand','allocation']
failed = []
for key, count, total in [('stock',4,18),('demand',4,24)]:
    value = json.loads(Path(key+'.json').read_text())
    if len(value)!=count or sum(value.values())!=total:
        failed.append(key)
rows = list(csv.reader(Path('allocation.csv').read_text().splitlines()))
if len(rows)!=6 or rows[0]!=['sku','ship','backlog','remaining'] or sum(int(r[1]) for r in rows[1:])!=14:
    failed.append('allocation')
print('GOAL_CASES all='+','.join(keys)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
