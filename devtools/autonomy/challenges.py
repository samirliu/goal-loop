"""Independent, generated behavior checks for the isolated repair owner.

The developer sees the incident and the editable region. The owner derives inputs
and expected observations from the affected public contract, never from the patch.
"""
from itertools import product
import json

from scripts.goal_model_route import digest

from . import candidate


def examples(spec):
    """Vary one behavior and its neighbors together. No historical test name is required."""
    targets = {tuple(region[:2]) for region in spec["edit"]}
    rows = []

    def add(interface, expected, **inputs):
        rows.append(dict(interface=interface, expected=expected, inputs=inputs))

    if any(len(d) == 4 and d[1] == "find_or_prepare_review" and d[2].strip().startswith("review = view.")
           for d in spec["edit"]):
        for step, status, outcome in (("repair-original-request", "failed", "repair"),
                                      ("resolve-original-request-evidence", "unverifiable", "evidence")):
            for flag in ("active", "paused", "exhausted", "expired", "waiting",
                         "delegate_command", "collect_command", "mismatched"):
                add("review-recovery", outcome if flag == "active" else "denied",
                    step=step, status=status, flag=flag)
        add("review-recovery", "denied", step="review-and-submit-close", status="passed", flag="active")
    if targets & {("scripts/goal_review_history.py", name) for name in ("initial", "entry", "request_names")}:
        # A multiword filename, a command argument and an invalid literal do
        # not have the same boundary, even with identical final components.
        for directory, ext in product(("", "round one/"), ("tsv", "md")):
            name = directory + "go Result." + ext
            for left, right in (('"','"'), ('「','」'), ('“','”')):
                add("entry", [name], request="Deliver " + left + name + right)
                add("entry", [], request="Ignore " + left + "../" + name + " old" + right)
            arg = ("daily/" if directory else "") + "current." + ext
            for program in ("./collect", "node"):
                add("entry", [arg], request=f"Run `{program} {arg}`")
    if ("scripts/goal_quality.py", "requested_plan_files") in targets:
        # Inserting an invalid item never changes a valid sibling.
        for name, invalid in product(("count.txt", "out/Item list.md"),
                                     ("../notes.txt", "not a file", "odd\x00 name.csv", ".private", "a//b.csv")):
            for pair in ([name, invalid], [invalid, name]):
                add("assignments", [dict(task="T3", files=[name])], files=pair, product=name, requested=True)
            add("assignments", None, files=[invalid, name], product=name, requested=False)
    if ("scripts/goal_context.py", "check_new_output_baseline") in targets:
        # A failed check on a newly written product needs calibration,
        # independent of order and of unfinished siblings. An intentional
        # red baseline and a repair to an existing product must stay legal.
        for subject, sibling, reverse, red in product(
                ("new", "existing"), ("none", "pending", "existing"), (True, False), (True, False)):
            add("draft", "pending" if subject == "new" and not red else "allow",
                subject=subject, sibling=sibling, reverse=reverse, red=red)
    if ("scripts/goal_evidence.py", "options") in targets and "field" in spec:
        field = spec["field"]
        other = ".qother" if field["suffix"] != ".qother" else ".qother2"
        for suffix, method in ((field["suffix"], field["method"]), (".csv", "recompute"),
                               (".md", "source"), (".html", "browser"), (other, "direct")):
            for name in ("plain" + suffix, "logs/revision 2" + suffix.upper()):
                add("advice", method, name=name)
        add("advice", "direct", name="log" + field["suffix"] + other)
    return rows


def assess(source, scratch, spec, *, parent=None):
    """Reconstruct each observation inside native isolation. Score only in the owner."""
    rows = examples(spec)
    if not rows:
        return None
    inputs = [{k: r[k] for k in ("interface", "inputs")} for r in rows]
    identity = digest(rows)
    if parent and parent["inputs_sha"] != identity:
        raise ValueError("different counterexamples")
    run = candidate.isolated(source, scratch,
                             ["-m", "devtools.self_cases.challenge_inputs", json.dumps(inputs)])
    if run.returncode:
        raise ValueError("independent examples did not finish")
    observed = json.loads(run.stdout)
    if not isinstance(observed, list) or len(observed) != len(rows):
        raise ValueError("missing independent observations")
    failed = [i for i, (row, answer) in enumerate(zip(rows, observed))
              if digest(row["expected"]) != digest(answer)]
    return dict(inputs_sha=identity, observations_sha=digest(observed), count=len(rows),
                passed=not failed, failed=failed,
                regressions=sorted(set(failed) - set(parent["failed"])) if parent else None)
