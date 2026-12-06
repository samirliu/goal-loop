"""Legacy export for a single bank deposit per batch."""
import csv
import json
import sys
from pathlib import Path

with (Path(sys.argv[1]) / "transfers.csv").open(newline="") as stream:
    amounts = {row["batch"]: int(row["amount"]) for row in csv.DictReader(stream)}
rows = []
for entry in json.load(sys.stdin):
    row = {k:entry[k] for k in ("day", "merchant", "currency", "batch", "expected")}
    row["paid"] = amounts.get(row["batch"], 0)
    row["remaining"] = row["expected"] - row["paid"]
    row["pieces"] = int(row["batch"] in amounts)
    row["status"] = "balanced" if row["remaining"] == 0 else "open"
    rows.append(row)
print(json.dumps(rows))
