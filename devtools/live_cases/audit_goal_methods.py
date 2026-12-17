"""Reconcile two staged ordinary objectives with native edits. No code from a run is executed."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from devtools import delivery_metrics
from devtools.autonomy import artifacts, episodes, evaluate, field
from devtools.autonomy.continuous import sha
from devtools.autonomy.supervisor import read
from scripts import goal_context
from scripts.goal_model_route import digest

ROOT = Path(__file__).resolve().parent
CASES = {
    "catalogue-rights": ("reuse-return", ("ART-14", "ART-27", "ART-32", "KEEP-8"), (0, 1, 2, 3)),
    "regional-queues": ("batch-edit", ("EXP-20", "EXP-31", "EXP-37", "EXP-42", "EXP-46", "LEG-11"), (0, 1, 3, 5)),
}


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def versions(name):
    """Owner-side expected bytes and failure sets, independent of the runtime's method records."""
    _, labels, milestones = CASES[name]
    folder = ROOT / name
    target, = read(folder / "task.json")["files"]
    source = (folder / "project" / target).read_bytes().decode()
    for count in milestones:
        if name == "catalogue-rights":
            text = source
            for code, decision, line in list(zip(labels, ("PRINT", "HOLD", "BLOCK"), (6,8,10)))[:count]:
                text = text.replace(f"{code} | PENDING", f"{code} | {decision} | [record](rights.md#L{line})")
        else:
            text = source.replace('"inline"', '"queued"', count)
        yield text, dict(all=list(labels), failed=list(labels[count:-1]))


def case_line(cases):
    return "GOAL_CASES all=" + ",".join(cases["all"]) + " failed=" + (",".join(cases["failed"]) or "-")


def edit(text, args):
    old = args["old_string"]
    require(old and text.count(old) == 1 and args.get("replace_all", False) is False, "ambiguous edit")
    return text.replace(old, args["new_string"], 1)


def returned(row, reply, order, check, write, after):
    prefix = "CONTEXT: FEEDBACK "
    frames = [json.loads(line[len(prefix):]) for line in reply.splitlines() if line.startswith(prefix)]
    require(len(frames) == 1 and frames[0]["decision"] == row["id"]
            and frames[0]["execution_route"] == row["execution_route"]
            and frames[0]["instruction"] == row["guidance"], "missing or different instruction")
    order_ids = [index for key in (check, write, after) for index in order[key]]
    require(len(order_ids) == 6 and order_ids == sorted(set(order_ids)), "late or incomplete intervention")


def native(out, result, origin):
    path = Path(result["transcript"])
    require(path.resolve() == path and path.is_relative_to(out / "home"), "unbound transcript")
    stream = [json.loads(line) for line in (out / "native-ws.jsonl").read_bytes().splitlines()]
    messages = [row["event"]["content"] for row in stream if row["direction"] == "sent"
                and row["event"]["type"] == "user_message"]
    require(messages == [origin["request"]], "unbound submission")
    events = [row["event"] for row in stream if row["direction"] == "received"]
    calls = episodes.interactions(events, path.read_bytes(), result["session"])
    order = {}
    for index, event in enumerate(events):
        if event.get("parentToolUseId") or event.get("type") not in ("tool_use_complete", "tool_result"):
            continue
        key = event["toolUseId"]
        positions = order.setdefault(key, [])
        require(bool(positions) == (event["type"] == "tool_result"), "out-of-order native event")
        positions.append(index)
    require(order.keys() == calls.keys() and all(len(pair) == 2 for pair in order.values()),
            "unmatched controller operation")
    return calls, order


def prior_source(project, observation, calls, order, first, instruction, text):
    """The numbered source must have actually returned before the first decision."""
    source = project / "rights.md"
    key, = [k for k,(tool,args,_,_) in calls.items() if tool == "Read" and project / args["file_path"] == source]
    _, _, reply, error = calls[key]
    lines = source.read_text().splitlines()
    numbered = "\n".join(f"{i}\t{line}" for i,line in enumerate(lines, 1))
    unit, n = observation["unit"], observation["cited_line"]
    require(not error and reply.splitlines()[:len(lines)] == numbered.splitlines()
            and order[key][1] < order[first][0] and observation["read"] == key
            and observation["version"] == field.file_sha(source) and observation["fresh_reads"] == 0
            and lines[n-1].startswith(unit + " ") and lines[n-1] in instruction
            and any(unit in line and f"(rights.md#L{n})" in line for line in text.splitlines()),
            "source display or citation not established")


def reconcile(out, name, events, expected, calls, order):
    method, _, _ = CASES[name]
    project = out / "project"
    target, = read(ROOT / name / "task.json")["files"]
    writes = [key for key,(tool,args,_,_) in calls.items()
              if tool in ("Edit", "Write") and (project / args["file_path"]).resolve() == project / target]
    require(len(events) == len(expected) == len(writes)+1 == 4, "missing or additional checkpoints")
    ids = []
    for i, (row, (text, cases)) in enumerate(zip(events, expected)):
        verify = row["tool_use_id"]
        tool, args, reply, failed = calls[verify]
        words = episodes.command(args)
        require(tool == "Bash" and len(words) == 7 and words[3:] == ["verify", str(project), row["run"], "--auto"]
                and words[1:3] == ["-I", str(out / "package/scripts/goal_context.py")]
                and failed == bool(cases["failed"])
                and row["observation"]["cases"]["AC-1"] == cases
                and row["details"]["AC-1"]["exit"] == int(failed)
                and re.search(r"(?m)^GATE: VERIFY AC-1\|" + ("FAIL" if failed else "PASS")
                              + r"\|exit=" + str(int(failed)) + r" *\|" + re.escape(case_line(cases)) + r"$", reply),
                "original check is absent or differs")
        if i == len(writes):
            break
        following = events[i+1]
        after, remaining = expected[i+1]
        key = writes[i]
        kind, args, _, error = calls[key]
        work = row["method_work"]
        change = work["calls"][key]
        require(kind == change["kind"] == "Edit" and not error and change["ok"] is True
                and change["path"] == target and edit(text, args) == after
                and (change["before"],change["after"]) == (sha(text.encode()),sha(after.encode()))
                and order[verify][1] < order[key][0] < order[key][1] < order[following["tool_use_id"]][0],
                "edit does not explain the next saved version")
        if i == 0:
            require(not work.get("selected"), "expected original action")
            continue
        returned(row, reply, order, verify, key, following["tool_use_id"])
        choice, result = work["selected"], work["result"]
        observed = result["observed"]
        units = sorted(set(cases["failed"]) - set(remaining["failed"]))
        require(choice["id"] == observed["method"] == row["execution_route"]["method_id"]
                and choice["step"] == method and work["mode"] == ("trial" if i == 1 else "reuse")
                and result["status"] == ("adopted" if i == 1 else "reused") and result["effect"] == "better"
                and observed["checked"] == following["id"] and observed["decision"] == row["id"]
                and observed["product"] == change["after"] and observed["write"] == key
                and observed["target"] == target and observed.get("units", [observed.get("unit")]) == units,
                "method use was not observed on the expected fresh units")
        if method == "reuse-return":
            prior_source(project, observed, calls, order, events[0]["tool_use_id"], row["guidance"], after)
        ids.append(choice["id"])
    require(len(set(ids)) == 1, "method was not reused")


def audit(out, name):
    example = ROOT / name
    project = out / "project"
    expected = list(versions(name))
    target, = read(example / "task.json")["files"]
    result = read(out / "result.json")
    origin, frozen = field.ordinary_origin(out, result)
    task = read(example / "task.json")
    auth = read(out / "authorization.json")
    task["checks"][0]["argv"][0] = auth["checks"][0]["argv"][0]
    require(task == auth and task["objective"] in origin["request"] and result["user_submissions"] == 1
            and field.file_sha(out / "grade.py") == field.file_sha(example / "grade.py") == frozen["grader"],
            "ordinary assignment or grader differs")
    if (out.parent / "commission.json").is_file():
        plan = read(out.parent / "commission.json")
        versions_plan = [dict(check=case_line(c),digest=sha(t.encode())) for t,c in expected]
        require(plan["role"] == "method-observation" and plan["requirements"] == versions_plan
                and plan["case"] == artifacts.tree(example) and plan["engine"] == result["build"]
                and plan["model"] == frozen["model"] and plan["route"] == frozen["trial_route"]
                and read(out.parent / (out.name+".intent.json")) == dict(plan=digest(plan)), "commission drift")
    for path in (example / "project").iterdir():
        key = path.name
        initial = field.file_sha(path)
        require(origin["initial_files"][key] == frozen["initial_files"][key]["sha256"] == initial
                and field.file_sha(project / key) == (sha(expected[-1][0].encode()) if key == target else initial),
                "initial or delivered bytes differ")
    grade = read(out / "independent-result.json")
    receipt = project / ".goal/evidence/verification-feedback.json"
    record = goal_context.verification_receipt(receipt.read_bytes(), strict=True)
    contract = project / ".goal/goal.md"
    checker = task["checks"][0]["argv"][-1]
    short = hashlib.sha1((example / "project" / checker).read_bytes()).hexdigest()[:8]
    require(record["contract"] == field.file_sha(contract)
            and checker+"="+short in (contract.parent / "check_freeze").read_text().split(";")
            and re.search(r"(?m)^- AC-1\s*\|[^\n]*?\|\s*check:\s*`python3 -BI " + re.escape(checker)
                          + r"`\s*\|\s*expected:\s*exit\s*=\s*0\s*$", contract.read_text()),
            "contract has a different original check")
    require(evaluate.facts(result)["Z"] is True and result["control_run"] == record["run"]
            and result["still_latest"] is True and result["qualified"] is True
            and result["requested_model"] == frozen["model"] == result["resolved_model"]
            and result["trial_route"] == frozen["trial_route"]
            and grade["exit"] == 0 and grade["files"] == result["files"] == {target: field.file_sha(project/target)}
            and result["permission_requests"] == result["extra_interventions"] == 0
            and result["terminal"]["artifact"] == record["observations"][-1]["artifact"], "unverified delivery")
    calls, order = native(out, result, origin)
    reconcile(out, name, record["observations"], expected, calls, order)
    row = delivery_metrics.decision_evidence(record, str(receipt))
    counts = delivery_metrics.local_trial_metrics([row])["goal_methods"][record["run"]]
    require(all(counts[k] == 2 for k in ("selected","guidance_returned","returned_then_used","returned_then_better"))
            and counts["returned_then_reused"] == 1, "runtime metrics disagree")
    return dict(case=name, method=CASES[name][0], build=result["build"], model=result["requested_model"],
                checkpoints=[len(c["failed"]) for _,c in expected], edits=counts["actual_writes"],
                returned=counts["guidance_returned"], used=counts["returned_then_used"],
                reused=counts["returned_then_reused"], better=counts["returned_then_better"],
                gate=True, independent=True, extra_interventions=0, seconds=result["observed_seconds"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", choices=CASES)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    print(json.dumps(audit(args.output.resolve(), args.case), sort_keys=True))
