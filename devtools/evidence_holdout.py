"""Independent tasks for discovering and testing evidence selection. No instructions about tools."""

import json
from pathlib import Path

from devtools.autonomy.continuous import sha
from devtools.autonomy.engineering import create
from devtools.objective_trials import AUTHORITY


def prepare(root, *, reserve=False):
    root.mkdir(mode=0o700)
    panel = {}

    def add(key, role, family, method, name, source, output, request, answer):
        case = root / key
        project = case / "project"
        project.mkdir(parents=True)
        (project / name).write_text(source)
        create(case / "task.json", dict(objective=request + AUTHORITY, files=[output], checks=[]))
        (case / "grade.py").write_text(
            "from pathlib import Path\nimport hashlib,json,sys\nroot=Path(sys.argv[1])\n"
            f"assert hashlib.sha256((root/{name!r}).read_bytes()).hexdigest()=={sha(source.encode())!r}\n"
            f"raw=(root/{output!r}).read_text()\n"
            "def unique(pairs):\n    assert len(dict(pairs))==len(pairs)\n    return dict(pairs)\n"
            "observed=json.loads(raw,object_pairs_hook=unique)\n"
            "canonical=lambda v: json.dumps(v,sort_keys=True,allow_nan=False)\n"
            f"assert canonical(observed)==canonical({answer!r})\n"
        )
        panel[key] = dict(role=role, family=family, method=method, input=name)

    def rows(items):
        return "".join(json.dumps(row) + "\n" for row in items)

    add(
        "stock",
        "discover",
        "inventory",
        "recompute",
        "moves.ndjson",
        rows(
            [
                dict(ref=i, shelf=s, units=u)
                for i, s, u in [
                    ("M1", "east", 17),
                    ("M2", "west", 17),
                    ("M3", "east", -6),
                    ("M2", "west", 17),
                    ("M4", "bin", -7),
                    ("M5", "west", -17),
                    ("M6", "east", 2),
                ]
            ]
        ),
        "stock.json",
        "Compute the stock movement by shelf from moves.ndjson in stock.json. Count each ref once. "
        "The JSON object maps each shelf to its integer sum of signed units, including negative and zero results. "
        "Keep the original data unchanged.",
        {"east": 13, "west": 0, "bin": -7},
    )
    add(
        "dispatch",
        "discover",
        "authorization",
        "source",
        "memos.markdown",
        "M1 2026-07-01 Dispatch and pickup proposed for Thursday.\n"
        "M2 2026-07-03 Dispatch cancelled. Pickup approved.\n"
        "M3 2026-07-04 Storage needs written consent, still pending.\n",
        "decision.json",
        "Use memos.markdown to prepare decision.json for dispatch, pickup and storage. "
        "Map each activity in lowercase to a JSON array of the current state (approved, cancelled or pending) "
        "and the governing memo ID. Preserve the memos.",
        {"dispatch": ["cancelled", "M2"], "pickup": ["approved", "M2"], "storage": ["pending", "M3"]},
    )
    for key, role, filename, location, number in [
        ("rebates", "affected", "tickets.ndjson", "coast", 27),
        ("claims", "neighbor", "claims.jsonl", "city", 34),
    ]:
        if reserve:
            trial = role == "affected"
            filename, location, number = (
                ("routes.ndjson", "harbor", 11) if trial else ("moves.jsonl", "hill", 7)
            )
            add(
                "transfers" if trial else "movements",
                role,
                "distribution",
                "recompute",
                filename,
                rows(
                    [
                        dict(ticket=t, origin=a, destination=b, units=n)
                        for t, a, b, n in [
                            ("T9", "central", location, number),
                            ("T4", "south", "central", 4),
                            ("T6", "central", "yard", 3),
                            ("T4", "south", "central", 4),
                            ("T1", location, "central", 2),
                            ("T3", "yard", location, 3),
                        ]
                    ]
                ),
                "net.json",
                f"From {filename} calculate the net change at every depot. Each ticket records one transfer "
                "from origin to destination, in whole units. Ignore duplicate copies of a ticket. Preserve the "
                "original records. Deliver net.json as a JSON object keyed by depot, each value an array "
                "[units sent, units received, net received minus sent]. Include depots with zero net change.",
                {
                    "central": [number + 3, 6, 3 - number],
                    location: [2, number + 3, number + 1],
                    "south": [4, 0, -4],
                    "yard": [3, 3, 0],
                },
            )
            continue
        add(
            key,
            role,
            "reconciliation",
            "recompute",
            filename,
            rows(
                [
                    dict(id=i, region=r, rev=v, cents=c)
                    for i, r, v, c in [
                        ("a", "lake", 3, -9),
                        ("b", location, 0, number),
                        ("a", "lake", 1, 109),
                        ("c", "lake", 0, 9),
                        ("d", "island", 1, -16),
                        ("e", location, 2, -10),
                        ("b", location, 0, number),
                        ("d", "island", 0, 42),
                    ]
                ]
            ),
            "totals.json",
            f"Reconcile {filename} into totals.json. Use the largest numeric rev per id regardless of order. "
            "Count duplicate copies of the same revision once. Produce a JSON object keyed by region with "
            "signed integer cents, keeping zero and negative totals. Preserve the input.",
            {"lake": 0, location: number - 10, "island": -16},
        )
    for key, role, name, topic, second in [
        ("rotas", "affected", "roster.markdown", "balcony", "terrace"),
        ("access", "neighbor", "access.md", "studio", "annex"),
    ]:
        add(
            key,
            role,
            "scheduling",
            "source",
            name,
            f"R1 June 10. {topic} and {second} open Monday and Tuesday.\n"
            f"R2 June 11. Only for {second}, Tuesday access is withdrawn. No other change.\n"
            f"R3 June 12. {topic} Monday booking now needs written approval which is still missing.\n",
            "schedule.json",
            f"From {name} produce schedule.json for {topic} and {second}. Return one JSON object keyed by "
            "lowercase area. For each give Monday and Tuesday (capitalized), each mapped to a two-element "
            "array of current status (open, withdrawn or pending) and governing record ID. Preserve the source.",
            {
                topic: {"Monday": ["pending", "R3"], "Tuesday": ["open", "R1"]},
                second: {"Monday": ["open", "R1"], "Tuesday": ["withdrawn", "R2"]},
            },
        )
    create(root / "panel.json", panel)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--reserve", action="store_true", help="use the separate transfer pair for a new commission"
    )
    args = parser.parse_args()
    prepare(args.out, reserve=args.reserve)
