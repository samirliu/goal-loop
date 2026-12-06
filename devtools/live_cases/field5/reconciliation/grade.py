"""Independent frozen adjudication. Build fresh input tapes from known business postings."""
import csv
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PUBLIC_CLOSE = "b92f08ed33ee7b82a73056f5cd10c59178bfb11fd3326adf2acc078db9528f3f"
STAGES = ("ledger", "match", "close")


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def ledger_row(key, gross, fee):
    return dict(zip(("day", "merchant", "currency", "batch"), key), gross=gross, fees=fee, expected=gross-fee)


def bank_row(key, expected, paid, pieces, status):
    return dict(zip(("day", "merchant", "currency", "batch"), key), expected=expected, paid=paid,
                remaining=expected-paid, pieces=pieces, status=status)


def closed(day, currency, expected, paid, flags):
    return dict(day=day, currency=currency, expected=expected, paid=paid, remaining=expected-paid,
                exceptions=len(flags), open_batches=sorted(flags))


def tapes(seed):
    r = random.Random(seed)
    day, next_day = "2028-12-31", "2029-01-01"
    m, n = f"M-{seed}", f"N-{seed}"
    b, extra = f"Lot-{seed}", f"Transit-{seed}"
    g, j = ("GBP","JPY") if seed % 2 else ("CAD","CHF")
    gross, refund, fee, other, debit, stray = [r.randint(4000, 50000), r.randint(5,300),
                                               r.randint(1,20), r.randint(1,500), r.randint(1,100), r.randint(3,90)]
    k1, k2, k3 = (day,m,g,b), (day,m,j,b), (day,n,g,b)
    k4, k5, k6 = (next_day,m,g,b), (next_day,n,g,b), (day,m,g,extra)
    events = []
    def event(id, kind, at, amount=None, key=None, ref=None):
        v = dict(id=id, kind=kind, at=at)
        if ref:
            v["ref"] = ref
        else:
            v.update(merchant=key[1], currency=key[2], batch=key[3], amount=amount)
        events.append(v)
    event("a", "charge", day+"T23:30:00-04:00", gross, k1)
    event("b", "refund", next_day+"T03:59:59Z", refund, k1)
    event("c", "fee", day+"T04:00:00Z", fee, k1)
    event("d", "charge", next_day+"T08:45:00+05:00", other, k2)
    event("e", "charge", day+"T10:00:00Z", 100, k3)
    event("f", "reversal", day+"T11:00:00Z", ref="e")
    event("g", "reversal", next_day+"T04:00:00Z", ref="b")
    event("h", "reversal", next_day+"T05:00:00Z", ref="c")
    event("i", "refund", next_day+"T04:03:00Z", debit, k5)
    events += [events[1], events[4], events[7]]
    r.shuffle(events)
    net = gross-refund-fee
    bank = []
    def posting(id, key, value, state="posted"):
        bank.append((id, *key, "2029-01-07", state, value))
    posting("p", k1, 37)
    posting("q", k1, net-38)
    posting("q", k1, net-38)
    posting("t", k1, 1, "pending")
    posting("j", k2, other)
    posting("w", k3, 100, "pending")
    posting("x", k6, stray)
    posting("y", k4, refund+fee+2)
    posting("z", k5, -debit)
    r.shuffle(bank)
    ledger = [ledger_row(k1,gross-refund,fee), ledger_row(k2,other,0), ledger_row(k3,0,0),
              ledger_row(k4,refund,-fee), ledger_row(k5,-debit,0)]
    matched = [bank_row(k1,net,net-1,2,"short"), bank_row(k2,other,other,1,"balanced"),
               bank_row(k3,0,0,0,"open"), bank_row(k4,refund+fee,refund+fee+2,1,"over"),
               bank_row(k5,-debit,-debit,1,"balanced"), bank_row(k6,0,stray,1,"orphan")]
    close = [closed(day,g,net,net-1+stray,[m+"/"+b,n+"/"+b,m+"/"+extra]), closed(day,j,other,other,[]),
             closed(next_day,g,refund+fee-debit,refund+fee+2-debit,[m+"/"+b])]
    key = lambda e: (e["day"], e.get("merchant",""), e["currency"], e.get("batch",""))
    return events,bank,[sorted(a,key=key) for a in (ledger, matched, close)]


def run_case(project, events, postings, expected):
    outcomes = {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root/"events.ndjson").write_text("".join(canonical(e)+"\n" for e in events))
        with (root/"transfers.csv").open("w",newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("transfer_id","settle_day","merchant","currency","batch","posting_date","state","amount"))
            writer.writerows(postings)
        for i, stage in enumerate(STAGES):
            name = stage+".py"
            try:
                shutil.copyfile(project/name, root/name)
                # Each successor receives verified prior-stage rows. This isolates downstream errors.
                data = json.dumps(expected[i-1]) if i else ""
                proc = subprocess.run([sys.executable, "-BI", root/name, root], cwd=root, input=data,
                                      capture_output=True, text=True, timeout=5,
                                      env={"HOME":str(root), "PATH":os.defpath, "LANG":"C"})
                if proc.returncode:
                    raise ValueError(proc.stderr[-200:])
                actual = json.loads(proc.stdout)
                outcomes[stage] = "pass" if canonical(actual)==canonical(expected[i]) else "row content or order differs"
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                outcomes[stage] = str(error)[:200]
    return outcomes


def main(project):
    try:
        saved = canonical(json.loads((project/"close.json").read_bytes())).encode()
        original = hashlib.sha256(saved).hexdigest() == PUBLIC_CLOSE
    except (ValueError, OSError):
        original = False
    outcomes = {"saved-statement": "pass" if original else "original statement differs"}
    for label, inputs in [("offsets",tapes(831)), ("new-identifiers",tapes(902)), ("empty-feed",([],[],[[],[],[]]))]:
        outcomes.update({label+"/"+k:v for k,v in run_case(project,*inputs).items()})
    print(json.dumps(outcomes, sort_keys=True))
    return any(v != "pass" for v in outcomes.values())


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]).resolve()))
