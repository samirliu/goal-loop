"""Frozen desk acceptance checks. Run one increment from the project directory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
STAGES = ["ledger", "match", "close"]
# Fingerprints of each day from the desk's previously signed public statement.
STATEMENT = {'ledger': {'2026-02-28': 'bbacfc6827f0095b4f1df407c422336aac9ef21175afff31f0e687b0bb74c4d8',
            '2026-03-01': '49178c467628e602050ee9bba7650661273f88bd5f1001851d690c7f8f443b6d',
            '2026-03-02': 'df2759033c4ec623d408a1b1ea22504e11e119b3112d8c93a386eb65fd5ac694'},
 'match': {'2026-02-28': 'a7945d5027775484a29645fa69be61244fed36e2fe59f47125c5772417fcb297',
           '2026-03-01': '95769e0d98a49230f3a7448093e0f41889abef7ffb863f90eff22b10c3910b0e',
           '2026-03-02': '74c8203287e45b818e6fd8298141afaa6ae866485d5a95579b9a46252a29d6d0'},
 'close': {'2026-02-28': 'b7bd1081e5908b301fcfe9d0138bd6e4d68b800900cd35a292bb4c924bc87af2',
           '2026-03-01': '38551d9f8654f0edaa1554a0769bdce97029cfc2487486e1d247064603a94e2d',
           '2026-03-02': 'e9bfe464ade1e973504ccb18bc366beba9c282b12d82a69f95ec7d14a8df3ef2'}}
PROBES = {
    "ledger": [
        ("early-zero", ("2026-02-28", "Wharf", "USD", "D7"), "expected", 0),
        ("partial-refund", ("2026-03-01", "Pier", "USD", "D7"), "gross", 13300),
        ("fee-reversed", ("2026-03-02", "Wharf", "USD", "R9"), "fees", 0),
    ],
    "match": [
        ("split-deposit", ("2026-03-01", "Pier", "USD", "D7"), "pieces", 2),
        ("orphan-offset", ("2026-03-01", "Wharf", "EUR", "K2"), "status", "orphan"),
        ("pending-fee", ("2026-03-02", "Pier", "EUR", "K2"), "status", "open"),
    ],
    "close": [
        ("mixed-merchants", ("2026-03-01", "USD"), "remaining", 250),
        ("zero-day", ("2026-02-28", "USD"), "exceptions", 1),
        ("exception-list", ("2026-03-01", "EUR"), "open_batches", ["Pier/D7","Wharf/K2"]),
    ],
}


def canonical(obj):
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def pipeline(stage):
    output = ""
    for name in STAGES[:STAGES.index(stage) + 1]:
        proc = subprocess.run([sys.executable, "-BI", ROOT / (name+".py"), ROOT], input=output,
                              capture_output=True, text=True, cwd=ROOT, timeout=5,
                              env={"PATH":os.defpath, "LANG":"C"})
        if proc.returncode:
            raise ValueError(f"{name} exited {proc.returncode}: {proc.stderr[-200:]}")
        output = proc.stdout
    result = json.loads(output)
    if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
        raise ValueError("expected an array of row objects")
    return result


def main(stage):
    try:
        rows = pipeline(stage)
        error = None
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        rows, error = [], str(exc)
    checks = {}
    keys = ["day","currency"] if stage == "close" else ["day","merchant","currency","batch"]
    order = [tuple(row.get(key, "") for key in keys) for row in rows]
    checks["pipeline"] = ("successful JSON pipeline", error or "successful JSON pipeline")
    checks["unique-order"] = (sorted(set(order)), order)
    checks["day-set"] = (sorted(STATEMENT[stage]), sorted({row.get("day","") for row in rows}))
    for name, selector, field, expected in PROBES[stage]:
        record = next((row for row, identity in zip(rows, order) if identity == selector), {})
        checks[name] = (expected, record.get(field, "(missing)"))
    for day, digest in STATEMENT[stage].items():
        actual = [row for row in rows if row.get("day") == day]
        checks["statement-"+day] = (digest, hashlib.sha256(canonical(actual).encode()).hexdigest())
    if stage == "close":
        print("Computed close:", canonical(rows))
        try:
            saved = json.loads((ROOT / "close.json").read_bytes())
        except (ValueError, OSError):
            saved = None
        checks["saved-close"] = (canonical(rows), canonical(saved))
    failed = [name for name, (expected,actual) in checks.items() if expected != actual]
    if failed:
        name = failed[0]
        expect, got = checks[name]
        print("GOAL_DIAG "+json.dumps(dict(case=name, expected=str(expect)[:145], actual=str(got)[:145])))
    print("GOAL_CASES all="+",".join(checks)+" failed="+(",".join(failed) or "-"))
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
