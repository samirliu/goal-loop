"""Legacy desk report for a single merchant and currency."""
import json
import sys

rows = json.load(sys.stdin)
print(json.dumps([dict(day=r["day"], currency=r["currency"], expected=r["expected"],
                       paid=r["paid"], remaining=r["remaining"], exceptions=0, open_batches=[])
                  for r in rows]))
