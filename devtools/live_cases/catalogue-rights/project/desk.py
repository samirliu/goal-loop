"""Publication desk preflight. A nonzero exit means some decisions are still pending."""
from pathlib import Path


log = Path("rights.md").read_text().splitlines()
rows = Path("queue.md").read_text().splitlines()
decisions = {}
for n, line in enumerate(log, 1):
    if line.startswith(("ART-", "KEEP-")):
        key, note = line.split(" ", 1)
        outcome = "PRINT" if note.startswith("grants") else "BLOCK" if note.startswith("bars") else "HOLD"
        decisions[key] = f"- {key} | {outcome} | [record](rights.md#L{n})"
valid = len(rows) == len(decisions) + 2 and rows[:2] == ["# Catalogue queue", ""]
failed = [k for i, k in enumerate(decisions, 2) if not valid or rows[i] != decisions[k]]
print("GOAL_CASES all=" + ",".join(decisions) + " failed=" + (",".join(failed) or "-"))
raise SystemExit(bool(failed))
