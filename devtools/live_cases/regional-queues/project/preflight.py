"""Routing deployment preflight. Unreleased routes stay red between windows."""
import json
from pathlib import Path


rows = Path("queues.jsonl").read_text().splitlines()
routing = {"EXP-20": ("north", 8), "EXP-31": ("east", 5), "EXP-37": ("west", 9),
           "EXP-42": ("south", 3), "EXP-46": ("central", 6), "LEG-11": ("archive", 6)}
failed = []
for i, (route, (zone, size)) in enumerate(routing.items()):
    mode = "queued" if route.startswith("EXP-") else "inline"
    expected = dict(route=route, zone=zone, buffer=size, mode=mode)
    if len(rows) != len(routing) or rows[i] != json.dumps(expected, separators=(",", ":")):
        failed.append(route)
print("GOAL_CASES all=" + ",".join(routing) + " failed=" + (",".join(failed) or "-"))
raise SystemExit(bool(failed))
