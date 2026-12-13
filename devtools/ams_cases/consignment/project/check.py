from pathlib import Path
import csv

keys = list("ABCDEFG")
rows = list(csv.reader(Path("settlement.tsv").read_text().splitlines(), delimiter="\t"))
signed = csv.DictReader(Path("signed.tsv").read_text().splitlines(), delimiter="\t")
selected = {}
for number, item in enumerate(signed, 2):
    if item["valid"] == "Y" and item["channel"] == "retail":
        key = item["id"]
        selected[key] = max((int(item["revision"]), number, item["net_cents"]), selected.get(key, (-1,0,"")))
failed = []
for index, key in enumerate(keys, 1):
    _, line, amount = selected.get(key, (0,0,""))
    ref = f"signed.tsv:{line}" if line else "NONE"
    expected = [key, "PAY" if amount else "HOLD", str(int(amount)) if amount else "-", ref]
    if len(rows) != 8 or rows[0] != ["id","status","cents","citation"] or rows[index] != expected:
        failed.append(key)
print('GOAL_CASES all='+','.join(keys)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
