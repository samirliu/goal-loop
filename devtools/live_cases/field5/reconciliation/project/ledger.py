"""Legacy export for same-day charge-only batches."""
import json
import sys
from collections import Counter
from pathlib import Path

amounts = Counter()
for line in (Path(sys.argv[1]) / "events.ndjson").read_text().splitlines():
    event = json.loads(line)
    if event["kind"] == "charge":
        key = (event["at"][:10], event["merchant"], event["currency"], event["batch"])
        amounts[key] += event["amount"]
rows = [dict(day=day, merchant=merchant, currency=currency, batch=batch,
             gross=gross, fees=0, expected=gross)
        for (day, merchant, currency, batch), gross in sorted(amounts.items())]
print(json.dumps(rows))
