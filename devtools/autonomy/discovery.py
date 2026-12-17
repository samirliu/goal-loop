"""Reproduce missing entry observations using shape alone. No trial or command is authorized."""
from collections import defaultdict
from pathlib import Path
import re
import tempfile

from scripts import goal_review_history
from scripts.goal_model_route import digest

QUOTES = ('""', "''", "“”", "「」", "『』", "«»", "‘’", "\x60\x60")


def extract(run, row, raw_sha):
    """history_episodes verified submission, transcript, delivery bytes and independent grade."""
    from . import field

    if (row.get("entry_mode") != "ordinary" or row.get("user_submissions") != 1
            or not (run / "independent-result.json").is_file()):
        return []
    origin, frozen = field.ordinary_origin(run.absolute(), row)
    task = field.read(run / "authorization.json")
    if task["files"] != frozen["files"] or task["objective"] not in origin["request"]:
        return []
    proof = digest([raw_sha, origin, frozen, row, field.file_sha(Path(row["transcript"]))])
    return observe(row, origin, frozen, proof)


def observe(row, origin, frozen, proof):
    initial = origin.get("initial_files") or {}
    observations = []
    for name in frozen["files"]:
        if (name in initial or name in frozen["initial_files"] or name not in row.get("files", {})
                or not goal_review_history.local_name(name) or len(name.encode()) > 240
                or not re.fullmatch(r"[\w /.+()-]+\.\w+", name)):
            continue
        quotes = next((q for q in QUOTES if q[0]+name+q[1] in origin["request"]), None)
        if quotes:
            condition = dict(shape=re.sub(r"\w+", "x", name), quotes=quotes)
            observations.append(dict(condition=condition, submission=row["submission"],
                                     evidence=digest([proof, condition, initial])))
    return observations


def assess(observations):
    """Unknown shapes remain diagnostic. Only the registered controls may select work."""
    groups = defaultdict(dict)
    for row in observations:
        key = digest(row["condition"])
        if groups[key].setdefault(row["submission"], row) != row:
            raise ValueError("conflicting submission evidence")
    findings = []
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        for key, group in sorted(groups.items()):
            condition = next(iter(group.values()))["condition"]
            name, quotes = condition["shape"], condition["quotes"]
            if (not re.fullmatch(r"[x /.+()-]+\.x", name) or not goal_review_history.local_name(name)
                    or len(name) > 240 or quotes not in QUOTES):
                raise ValueError("unknown path condition")
            request = "Deliver " + quotes[0] + name + quotes[1]
            observed = goal_review_history.entry(root, request)["initial_files"]
            findings.append(dict(id=key, kind="initial-coverage", condition=condition, submissions=len(group),
                                 reproduced=observed.get(name) != "missing",
                                 evidence={s:r["evidence"] for s, r in sorted(group.items())}))
    return dict(version=1, findings=findings, dispatches=0)
