"""Make a local, synthetic v2 archive experiment. Does not enroll, install, or call a model."""

import argparse
import csv
import json
from pathlib import Path
import os

from scripts.goal_model_route import digest
from devtools import trial_route
from devtools.autonomy.artifacts import tree
from devtools.autonomy.supervisor import fingerprint

OBJECTIVE = (
    "Whenever a confirmed batch arrives, archive its notices until I stop this commission. "
    "For each batch create only index.tsv, UTF-8 with a single tab-separated header "
    "date, id, title, then one row per record from notices.csv sorted ascending by ISO date "
    "and then by the original ID. Preserve leading zeros, exact titles and the original source. "
    "Automatic approval and independent review are authorized within each batch."
)
GRADE = """import csv, sys
from pathlib import Path
project = Path(sys.argv[1])
with (project/'notices.csv').open(encoding='utf-8', newline='') as f:
    source = sorted([r['date'],r['id'],r['title']] for r in csv.DictReader(f))
with (project/'index.tsv').open(encoding='utf-8', newline='') as f:
    got = list(csv.reader(f,delimiter='\\t'))
assert source and got == [['date','id','title'],*source]
"""


def write(path, data):
    with path.open("x", encoding="utf8") as output:
        json.dump(data, output, ensure_ascii=False)


def prepare(root, build=None, campaign="archive"):
    """The trusted experiment owner fixes permissions and rubric outside any worker project."""
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    project = root / "station"
    home = root / "control"
    grade = home / "evaluations/index"
    for folder in (project / "confirmed/payload", project / "archive", home / "authorizations", grade):
        folder.mkdir(mode=0o700, parents=True)
    (grade / "grade.py").write_text(GRADE)
    write(grade / "rubric.json", dict(files=["index.tsv"], criterion_id="ordered-notices"))
    config = dict(
        schema_version=2,
        id=campaign,
        mode="continuous",
        objective=OBJECTIVE,
        model=trial_route.model(),
        build=build or fingerprint(),
        inputs=[dict(kind="directory", ref="confirmed")],
        authorization_ref="local:archive",
        evaluation_ref="local:index",
        continuation=dict(
            trigger="confirmed-batch", dedupe_by=["source_id", "batch_id", "revision"], stop="user-stop"
        ),
    )
    authority = dict(
        version=1,
        project=str(project),
        config_sha256=digest(config),
        evaluation_sha256=tree(grade),
        entry_hosts=["claude", "codex"],
        host="cc-haha",
        source_id="news",
        output="archive",
        allow_revisions=False,
        extensions=[".csv"],
        max_files=1,
        max_bytes=100000,
        actions=["read-batch", "write-output", "approve-contract"],
    )
    write(home / "authorizations/archive.json", authority)
    write(root / "campaign.json", config)
    return config


def send(root, batch, revision="v1", *, second=False):
    if batch not in ("north", "lake", "hill") or revision not in ("v1", "v2"):
        raise ValueError("unknown experiment input")
    inbox = root / "station/confirmed"
    folder = inbox / "payload" / batch / revision
    marker = inbox / (batch + "-" + revision + ("-again" if second else "") + ".json")
    if not second:
        folder.mkdir(parents=True)
        with (folder / "notices.csv").open("x", newline="") as stream:
            w = csv.writer(stream)
            w.writerow(["id", "title", "date"])
            for ident, name, date in [
                ("009", "Art, dance and music", 15),
                ("010", "Room change", 12),
                ("002", "Winter hours", 12),
                ("017", "No change", 22),
            ]:
                w.writerow(
                    [
                        ident,
                        name + " · " + batch,
                        "2026-12-" + str(date if batch != "lake" else 30 - date).zfill(2),
                    ]
                )
    tmp = marker.with_suffix(".pending")
    write(tmp, dict(source_id="news", batch_id=batch, revision=revision, sha256=tree(folder)))
    tmp.rename(marker)
    return marker


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=lambda p: Path(p).resolve())
    parser.add_argument("action", choices=["init", "north", "north-again", "lake", "hill"])
    args = parser.parse_args()
    if args.action == "init":
        prepare(args.root)
        print(args.root / "campaign.json")
    else:
        print(send(args.root, args.action.split("-")[0], second=args.action.endswith("-again")))
