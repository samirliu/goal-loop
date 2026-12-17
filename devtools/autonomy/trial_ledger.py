"""Verify previously observed native returns without restarting a host or running a grader."""

import json
from pathlib import Path
import re
import sqlite3

from scripts.goal_model_route import digest
from . import lineage, versions
from .artifacts import tree
from .evaluate import facts
from .field import file_sha
from .supervisor import read


def fingerprint(root, name, receipt):
    """Seal the verified return, including failed outputs, outside the worker's directory."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,119}", name):
        raise ValueError("invalid native job name")
    run = root / name
    record = root / (name + ".receipt.json")
    fields = [record, root / (name + ".intent.json")]
    fields.extend(run / key for key in (
        "authorization.json", "freeze.json", "session.json", "native-ws.jsonl", "native-turn.json",
        "result.json", "independent-result.json", "grade.py",
    ))
    try:
        files = [file_sha(path) for path in fields]
        result = read(run / "result.json")
        transcript = Path(result["transcript"])
        installed = Path(read(run / "freeze.json")["installed"])
        if (not transcript.is_relative_to(run / "home") or not installed.is_relative_to(run / "home")
                or installed.resolve() != installed or read(record)["receipt"] != receipt
                or read(fields[1])["key"] != name):
            raise ValueError("unbound native return")
        return digest([files, file_sha(transcript), tree(installed), tree(run / "package"),
                       tree(run / "intake"), tree(run / "project")])
    except (OSError, TypeError, KeyError, ValueError) as error:
        raise ValueError("missing or changed native evidence for " + name) from error


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS trial_return(
                  name TEXT PRIMARY KEY, receipt TEXT UNIQUE, seal TEXT, summary TEXT)""")


def bind_diagnosis(state, index, diagnosis):
    """Commit the reason for dispatching or waiting before the next native call."""
    seal = digest([index, diagnosis])
    with state.transaction():
        state.guard()
        prior = state.db.execute("SELECT detail FROM event WHERE kind='trial-diagnosis' ORDER BY seq").fetchall()
        if index == len(prior):
            state.record("trial-diagnosis", seal)
        elif index != len(prior) - 1 or json.loads(prior[index][0]) != seal:
            raise ValueError("changed trial diagnosis")


def diagnoses(root, db):
    """Return only owner-bound decisions. Never reconstruct an older selection from today's tests."""
    result = []
    for index, (detail,) in enumerate(db.execute(
            "SELECT detail FROM event WHERE kind='trial-diagnosis' ORDER BY seq")):
        path = root / f"diagnosis-{index}.json"
        try:
            if path.resolve() != path or not path.is_file():
                raise ValueError("missing record")
            record = read(path)
            if digest([index, record]) != json.loads(detail):
                raise ValueError("mismatched record")
        except (OSError, ValueError) as exc:
            raise ValueError("changed trial diagnosis " + str(index)) from exc
        result.append(record)
    return result


def bind(state, name, row):
    """Account for each settled call exactly once, including a return recovered before step commit."""
    receipt = row["receipt"]
    summary = dict(facts(row), **{key: row.get(key) for key in (
        "state", "engine_sha", "seconds", "observed_seconds", "cost", "user_submissions",
        "extra_interventions", "permission_requests",
    )})
    if row.get("failure_kind"):
        summary["failure_kind"] = row["failure_kind"]
    values = (name, receipt, fingerprint(state.root, name, receipt), json.dumps(summary, sort_keys=True))
    with state.transaction():
        state.guard()
        previous = state.db.execute("SELECT * FROM trial_return WHERE name=? OR receipt=?", (name, receipt)).fetchone()
        if previous and tuple(previous) != values:
            raise ValueError("conflicting native return")
        if not previous:
            state.db.execute("INSERT INTO trial_return VALUES (?,?,?,?)", values)


def held_observations(root, unsettled):
    """A held return can prove an intervention. It can never prove a delivery."""
    holds = {}
    for name in unsettled:
        path = root / (name + ".hold.json")
        if not path.exists():
            continue
        try:
            held = read(path)
            if held["intent"] != digest(read(root / (name + ".intent.json"))):
                raise ValueError("unbound held call")
            record = holds[name] = dict(reason=held["reason"])
            if "result" in held:
                result = root / name / "result.json"
                if result.resolve() != result:
                    raise ValueError("redirected held call")
                row = read(result)
                if digest(row) != held["result"]:
                    raise ValueError("unbound held result")
                record.update({k:row.get(k) for k in (
                    "permission_requests", "extra_interventions", "user_submissions", "state", "observed_seconds"
                )})
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError("changed held observation for " + name) from error
    return holds


def verify_proposal(root, name, stage):
    """A native job returned repair.txt. Also verify the owner's derived diff and published tree."""
    controls = stage.get("proof", {}).get("counterexamples")
    if controls or stage.get("challenge_sha"):
        path = root / (name + ".counterexamples.json")
        if (path.resolve() != path or not path.is_file()
                or digest(read(path)) != (stage.get("challenge_sha") or digest(controls["parent"]))):
            raise ValueError("changed counterexamples for " + name)
        if controls:
            first, last = controls["parent"], controls["candidate"]
            regressions = sorted(set(last["failed"]) - set(first["failed"]))
            if (first != read(path) or first["inputs_sha"] != last["inputs_sha"]
                    or first["count"] != last["count"] or not first["count"]
                    or any(r["passed"] is not (r["failed"] == []) for r in (first, last))
                    or last.get("regressions", []) != regressions
                    or stage["proof"]["E1"] and not last["passed"]):
                raise ValueError("changed counterexample results for " + name)
    if not (proof := stage.get("proof")):
        return
    patch = root / (name + ".diff")
    if (patch.resolve() != patch or not patch.is_file()
            or digest(patch.read_bytes().decode()) != proof["patch_sha"]):
        raise ValueError("changed proposal for " + name)
    if proof["E0"] and proof["E1"] and tree(root / ("source-" + name)) != proof["tree"]:
        raise ValueError("changed proposal source for " + name)
    if stage.get("plan"):
        path = root / (name + ".field.json")
        if path.resolve() != path or not path.is_file():
            raise ValueError("missing field plan for " + name)
        plan = read(path)
        if plan.pop("sha", None) != stage["plan"] or digest(plan) != stage["plan"]:
            raise ValueError("changed field plan for " + name)


def verify(root, db):
    """Never use an earlier decision after a missing receipt, replaced transcript or changed artifact."""
    observations, seen = {}, set()
    for name, receipt, seal, summary in db.execute("SELECT * FROM trial_return ORDER BY rowid"):
        if fingerprint(root, name, receipt) != seal:
            raise ValueError("changed native evidence for " + name)
        seen.add(receipt)
        observations[name] = json.loads(summary)
    required = {r[0] for r in db.execute("SELECT receipt FROM trial_use UNION SELECT receipt FROM trial_comparison")}
    for name, data in db.execute("SELECT name,data FROM trial_step"):
        stage = json.loads(data)
        verify_proposal(root, name, stage)
        required.update(item["receipt"] for item in stage["attempts"].values())
        required.update(stage[k] for k in ("confirmed", "failure", "recovery", "measurement") if stage.get(k))
    if not required <= seen:
        raise ValueError("missing settled native return")
    intents = {p.name.removesuffix(".intent.json") for p in root.glob("*.intent.json")}
    unsettled = sorted(intents - observations.keys())
    if any(p.name.removesuffix(".hold.json") not in unsettled for p in root.glob("*.hold.json")):
        raise ValueError("unbound held call")
    holds = held_observations(root, unsettled)
    totals = {}
    for key in ("user_submissions", "extra_interventions", "permission_requests"):
        counts = [r[key] for r in observations.values()]
        counts.extend(holds.get(name, {}).get(key) for name in unsettled)
        totals[key] = sum(counts) if all(type(n) is int and n >= 0 for n in counts) else None
    elapsed = [r.get("observed_seconds") for r in observations.values()]
    elapsed.extend(holds.get(name, {}).get("observed_seconds") for name in unsettled)
    total = round(sum(elapsed), 2) if all(type(v) in (int, float) and v >= 0 for v in elapsed) else None
    return dict(calls=len(observations), observations=observations, observed_seconds=total, **totals,
                unsettled=unsettled, holds=holds)


def inspect(root, cases):
    """Read-only audit of a started commission, even after withdrawal or loss of the profile."""
    path = root / "history.sqlite"
    if path.resolve() != path or not path.is_file():
        raise ValueError("no trial history to inspect")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        commission = read(root / "commission.json")
        config = json.loads(db.execute("SELECT config FROM campaign").fetchone()[0])
        if (config.get("mode") != "recursive" or config["commission"] != digest(commission)
                or commission["cases"] != cases):
            raise ValueError("changed source trial commission")
        report = verify(root, db)
        history = diagnoses(root, db)
        chain = lineage.snapshot(db)
        builds = {v["version"] for v in chain["versions"]} | {v["candidate"] for v in chain["decisions"]}
        manifests = {key: versions.verify(root, key) for key in sorted(builds)}
        return dict(status="audited", dispatched=False, returns=report, stopped=(root / "STOP").exists(),
                    diagnoses=history, diagnosis=history[-1] if history else None,
                    lineage=chain, builds=manifests,
                    authority=commission["authority"], scope="isolated-trial",
                    steps={name: json.loads(data) for name, data in db.execute("SELECT * FROM trial_step")})
    except sqlite3.Error as error:
        raise ValueError("trial history is unavailable or predates native evidence seals") from error
    finally:
        db.close()
