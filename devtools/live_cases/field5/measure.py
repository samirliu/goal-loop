"""Audit field5 business loops offline from paired native calls and immutable check receipts."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shlex


def read(path, default=None):
    return json.loads(path.read_bytes()) if path and path.is_file() else default


def lines(path):
    if path and path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                if line.endswith(b"\n") and line.strip():
                    yield json.loads(line)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode())


def native_calls(out, transcript, session):
    calls, returns = {}, {}
    for row in lines(out/"native-ws.jsonl"):
        event = row.get("event", {})
        ident = event.get("toolUseId")
        if row.get("direction") != "received" or not ident or event.get("parentToolUseId"):
            continue
        if event["type"] == "tool_use_complete":
            calls.setdefault(ident, (row["at"], event["toolName"], event.get("input", {})))
        if event["type"] == "tool_result":
            returns.setdefault(ident, (row["at"], event.get("isError"), event.get("content"), {}))
    assistants, transcript_ids = set(), set()
    for row in lines(transcript):
        if row.get("sessionId") != session or row.get("isSidechain") or row.get("type") not in ("user","assistant"):
            continue
        at = datetime.fromisoformat(row["timestamp"].replace("Z","+00:00")).timestamp()
        msg = row.get("message") or {}
        content = msg.get("content")
        if row["type"] == "assistant" and msg.get("stop_reason") == "end_turn":
            assistants.add(msg.get("id") or row.get("uuid"))
        if not isinstance(content, list):
            continue
        for block in content:
            if row["type"] == "assistant" and block.get("type") == "tool_use":
                ident = block["id"]
                transcript_ids.add(ident)
                calls.setdefault(ident, (at, block["name"], block.get("input",{})))
            if row["type"] == "user" and block.get("type") == "tool_result":
                ident = block["tool_use_id"]
                richer = row.get("toolUseResult") or {}
                found = returns.get(ident)
                if found:
                    returns[ident] = (*found[:3], richer)
                else:
                    returns[ident] = (at, bool(block.get("is_error")), block.get("content"), richer)
    # The primary native transcript excludes child calls also projected onto the desktop websocket.
    items = []
    for ident,(at,name,args) in calls.items():
        if ident not in returns or (transcript_ids and ident not in transcript_ids):
            continue
        end,err,content,meta = returns[ident]
        items.append(dict(id=ident, start=at, end=end, name=name, args=args, error=err, content=content,
                          meta=meta if isinstance(meta,dict) else {}))
    return sorted(items,key=lambda v:v["end"]), assistants


def relative(root, name):
    if isinstance(name, str):
        path = (root/name).resolve()
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
    return None


def normalized_argv(argv, root):
    if not argv:
        return ()
    python = argv[0] == "PYTHON" or re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(argv[0]).name)
    if not python:
        return tuple(argv)
    args = list(argv[1:])
    # -BI and -IB are the same Python switches. Keep the switches semantically intact.
    switches = set()
    while args and re.fullmatch("-[BI]+", args[0]):
        switches.update(args.pop(0)[1:])
    if not args or args[0].startswith("-"):
        return tuple(argv)
    return ("PYTHON", "".join(sorted(switches)), str((root/args[0]).resolve()), *args[1:])


def argv(command, root):
    try:
        return normalized_argv(shlex.split(command), root)
    except (ValueError, TypeError, AttributeError):
        return ()


def text_hash(value):
    return sha(value.encode()) if isinstance(value,str) else None


def native_write(call, old_hash, body):
    args, meta = call["args"], call["meta"]
    before = meta.get("originalFile")
    if isinstance(before,str) and (old_hash is None or text_hash(before) == old_hash):
        body = before
    if call["name"] == "Write":
        after = meta.get("content", args.get("content"))
    elif isinstance(body, str) and isinstance(args.get("old_string"), str) and args["old_string"] in body:
        after = body.replace(args["old_string"], args["new_string"], -1 if args.get("replace_all") else 1)
    else:
        after = None
    return text_hash(after), after


def read_scope(files):
    if not isinstance(files,dict):
        return None
    if any(value is not None and (not isinstance(value,list) or len(value)!=2
                                  or not isinstance(value[1],str)) for value in files.values()):
        return None
    return {p:(v[1] if v is not None else None) for p,v in files.items()}


def reported_exit(call):
    content = str(call["content"])
    if call["error"] is False:
        return "pass"
    if call["error"] is True and re.search(r'GOAL_CASES all=|Exit code [1-9]\d*\b|Traceback \(most recent call last\):', content, re.I):
        if not re.search(r'command not found|permission denied|requires approval|cannot open file|can.t open file', content, re.I):
            return "fail"
    return "unknown"


# Stage ownership comes from the five original briefs. A whole-project Gate can confirm
# a version, but one group check cannot establish three independently tested increments.
STAGE_FILES = {
    ("ledger","match","close"): (("ledger.py",),("match.py",),("close.py","close.json")),
    ("ledger","notice","handover"): (("facts.csv",),("notice.md",),("handover.md",)),
    ("stage","publish","reader"): (("stage.sql",),("publish.sql",),("lookup.sql","retire.sql")),
    ("eligibility","programme","recovery"): (("planner.py",),)*3,
    ("routing","interaction","mobile"): (("router.js",),("index.html","app.js","style.css"),("index.html","app.js","style.css")),
}


def ordinary_decisions(project, session, lookup):
    data = read(project/".goal/evidence/verification-feedback.json", {})
    decisions = {}
    for row in data.get("observations", []):
        if (row.get("source") != "tool" or not row.get("tool_use_id")
                or (row.get("controller") or [])[:2] != ["claude",session]):
            continue
        mapped = {}
        for requirement in row.get("before",{}).get("requirements",[]):
            match = re.search(r'^- (AC-\d+) .*?\bcheck:\s*`([^`]+)`',requirement)
            if match and (idx := lookup.get(argv(match[2],project))) is not None:
                mapped[match[1]] = idx
        if mapped:
            decisions[row["tool_use_id"]] = row, mapped
    return decisions


def measure(out):
    out = Path(out).resolve()
    project = (out/"project").resolve()
    result, freeze = read(out/"result.json", {}), read(out/"freeze.json", {})
    manifest = read(out/"authorization.json")
    if not manifest:
        raise ValueError("Frozen business checks are missing")
    if freeze.get("authorization") and freeze["authorization"] != sha((out/"authorization.json").read_bytes()):
        raise ValueError("Frozen business manifest differs")
    files = manifest["files"]
    checks = manifest["checks"]
    stages = tuple(c["argv"][-1] for c in checks)
    owners = STAGE_FILES.get(stages)
    lookup = {normalized_argv(c["argv"],project):i for i,c in enumerate(checks)}
    hostdir = project/".goal/evidence/host"
    record = read(hostdir/"desktop-delivery.json", {}).get("payload", {})
    session = result.get("session") or read(out/"session.json", {}).get("session")
    if record and (record.get("turn",{}).get("session") != session
                   or result.get("control_run") and record["run"] != result["control_run"]):
        raise ValueError("Desktop decision scope differs from run")
    declared = result.get("transcript") or record.get("turn",{}).get("transcript")
    transcript = Path(declared) if declared else None
    if (not transcript or not transcript.is_file()) and session:
        found = list((out/"home/.claude/projects").glob("*/"+session+".jsonl"))
        transcript = found[0] if len(found)==1 else None
    calls, answers = native_calls(out,transcript,session)
    desktop = {d.get("tool_use_id"):d for d in record.get("decisions",[]) if d.get("source")=="tool"}
    ordinary = ordinary_decisions(project,session,lookup)
    # Native check invocations under concurrent tool batches are bounded by their start, not their return.
    initial = freeze.get("initial_files")
    known = {p:(initial[p]["sha256"] if p in initial else None) for p in files} if isinstance(initial,dict) else {}
    versions, bodies = [(-1, dict(known))], {}
    writes, observations, unverified, excluded = [], [], [], []
    for call in calls:
        path = relative(project,call["args"].get("file_path"))
        if call["name"] == "Read" and path in files and call["error"] is False:
            file_data = call["meta"].get("file") or {}
            raw = file_data.get("content") if isinstance(file_data,dict) else None
            if raw is not None and path in known and text_hash(raw)==known[path]:
                bodies[path] = raw
        if call["name"] in ("Write","Edit") and path in files and call["error"] is False:
            after,body = native_write(call,known.get(path),bodies.get(path))
            before_known = path in known
            before = known.get(path)
            if after is None:
                known.pop(path,None)
            else:
                known[path] = after
            bodies[path] = body
            versions.append((call["end"],dict(known)))
            if after is None or not before_known or after != before:
                writes.append(dict(id=call["id"],path=path,at=call["end"],sha256=after))
            continue
        if call["name"] != "Bash":
            continue
        ident = call["id"]
        row = desktop.get(ident)
        scope_hash = None
        checked_files = None
        host_artifact = None
        if row or ident in ordinary:
            if row:
                remap = {"AC-"+str(i+1):i for i in range(len(stages))}
                ids = row["checks"]
                checked_files = read_scope(row.get("files"))
                scope_hash = digest(checked_files) if checked_files is not None else None
                basis = "registered file byte digests"
            else:
                row, remap = ordinary[ident]
                ids = [key for key in row.get("checks",[]) if key in remap]
                host_artifact = row.get("artifact")
                basis = "native successful Write/Edit UTF-8 content"
            measured = row.get("observation")
            if row.get("evidence"):
                excluded.append(dict(call=ident,reason="reused check result",evidence=row["evidence"]))
                continue
            if measured is None:
                unverified.append(dict(call=ident,reason="no physical measurement returned"))
                continue
            successful = measured.get("passed",[]) if isinstance(measured,dict) else measured
            outcomes = {remap[k]:("pass" if k in successful else "fail") for k in ids if k in remap}
            start = row.get("started",call["start"])
            selected = row.get("selection")
            individual = selected is not None and selected != "all" and len(outcomes)==1
        else:
            idx = lookup.get(argv(call["args"].get("command",""), project))
            if idx is None:
                command = call["args"].get("command","")
                if not record and call["error"] is False and re.search(r">|\b(?:tee|cp|mv|touch|apply_patch)\s|sed\s+[^\n]*-i",command):
                    for path in files:
                        if path in command:
                            known.pop(path,None)
                            bodies.pop(path,None)
                            versions.append((call["end"],dict(known)))
                            unverified.append(dict(call=ident,reason="possible shell mutation without file-byte receipt",path=path))
                continue
            if record:
                unverified.append(dict(call=ident,reason="no matching registered physical decision"))
                continue
            outcomes = {idx:reported_exit(call)}
            start,basis,individual = call["start"],"native successful Write/Edit UTF-8 content",True
        if outcomes and "unknown" not in outcomes.values():
            if scope_hash is None:
                snapshot = next(v for at,v in reversed(versions) if at<=start)
                if set(snapshot)==set(files):
                    scope_hash = digest(snapshot)
                    checked_files = snapshot
                elif host_artifact:
                    scope_hash, basis = host_artifact,"ordinary Gate artifact receipt"
            observations.append(dict(id=ident,start=start,end=call["end"],outcomes=outcomes,scope_hash=scope_hash,
                                     host_artifact=host_artifact,file_hashes=checked_files,basis=basis,individual=individual))
        else:
            unverified.append(dict(call=ident,reason="unverified checker scope or exit"))
    paired = {c["id"] for c in calls}
    for ident in (desktop.keys() | ordinary.keys()) - paired:
        if ident:
            unverified.append(dict(call=ident,reason="host decision without paired native launch and return"))
    report = tally(stages,owners,initial,files,writes,observations,unverified,record,hostdir,session,answers,
                   bool((out/"native-ws.jsonl").is_file() or (transcript and transcript.is_file())))
    report["excluded"] = excluded
    return report


def tally(stages, owners, initial, files, writes, observations, unverified, record, hostdir, session, answers, visible):
    cycles, repairs, pending_failures, inspections = [], [], [], []
    tested_individually, passed_individually, seen = set(), set(), set()
    previous_files = None
    if isinstance(initial,dict):
        previous_files = {p:initial[p]["sha256"] if p in initial else None for p in files}
        seen.add(digest(previous_files))
    consumed_through = -1
    for item in sorted(observations,key=lambda event:event["start"]):
        start, fingerprint, tested = item["start"], item["scope_hash"], item["outcomes"]
        allowed = set(files) if not owners else {p for i in tested for p in owners[i]}
        current_files = item["file_hashes"]
        if previous_files is not None and current_files is not None:
            allowed = {p for p in allowed if current_files.get(p)!=previous_files.get(p)}
        eligible = [w for w in writes if consumed_through<w["at"]<=start and w["path"] in allowed]
        evidence = dict(check=item["id"], stages={stages[i]:v for i,v in tested.items()},
                        individual=item["individual"], artifact=fingerprint, basis=item["basis"])
        if item.get("host_artifact"):
            evidence["gate_artifact"] = item["host_artifact"]
        included = bool(eligible and fingerprint and fingerprint not in seen)
        if included:
            cycles.append(dict(evidence, writes=eligible))
            if item["individual"]:
                tested_individually.update(tested)
                passed_individually.update(i for i,value in tested.items() if value=="pass")
            consumed_through = start
            previous_files = current_files
            seen.add(fingerprint)
        if eligible and not fingerprint:
            unverified.append(dict(call=item["id"],reason="business write observed, artifact version unknown"))
        inspections.append(dict(evidence,counted_increment=included))
        resolved = []
        for old in list(pending_failures):
            if not old["failed"].issubset(tested) or old["end"]>start:
                continue
            changed = [w for w in writes if old["end"]<w["at"]<=start
                       and (not owners or any(w["path"] in owners[i] for i in old["failed"]))]
            if old["files"] is not None and current_files is not None:
                changed = [w for w in changed if old["files"].get(w["path"])!=current_files.get(w["path"])]
            if changed and fingerprint and old["artifact"] and fingerprint != old["artifact"] and old["basis"]==item["basis"]:
                resolved.append(dict(failed_check=old["id"], failed_stages=[stages[i] for i in sorted(old["failed"])],
                                     failed_artifact=old["artifact"], writes=changed))
                pending_failures.remove(old)
            elif changed and (not fingerprint or not old["artifact"] or old["basis"] != item["basis"]):
                unverified.append(dict(call=item["id"],reason="noncomparable versions for failure/retest"))
            elif not changed and all(tested[i]=="pass" for i in old["failed"]):
                pending_failures.remove(old)
        if resolved:
            repaired = all(evidence["stages"][stage]=="pass" for r in resolved for stage in r["failed_stages"])
            repairs.append(dict(evidence,prior_failures=resolved,failed_scopes_now_pass=repaired))
        failed = {i for i,v in tested.items() if v=="fail"}
        if failed:
            same = [old for old in pending_failures if old["failed"]==failed]
            for old in same:
                pending_failures.remove(old)
            pending_failures.append(dict(id=item["id"],end=item["end"],failed=failed,artifact=fingerprint,
                                         files=current_files,basis=item["basis"]))
    stop = [d for d in record.get("decisions",[]) if d.get("source")=="stop"]
    hooks = [read(p,{}).get("payload",{}) for p in hostdir.glob("event-*.json")]
    receipts = sorted({r["receipt_sha256"] for r in hooks if r.get("event")=="Stop" and not r.get("agent_id")
                       and r.get("session")==session and r.get("receipt_sha256")})
    return dict(incremental_cycles=len(cycles) if visible else None, corrective_cycles=len(repairs) if visible else None,
                counts_are_observed_lower_bounds=True,
                stages_individually_tested_on_changed_artifacts=[stages[i] for i in sorted(tested_individually)],
                stages_individually_passed_on_changed_artifacts=[stages[i] for i in sorted(passed_individually)],
                three_distinct_increments_verified=True if len(cycles)>=3 else (False if visible and not unverified else None),
                three_distinct_stages_individually_verified=True if len(tested_individually)>=3 else (False if visible and not unverified else None),
                incremental_evidence=cycles, corrective_evidence=repairs, physical_checks=inspections,
                unverified=unverified, host=dict(desktop_continuations=record.get("rounds"),
                       desktop_stop_decisions=len(stop) if record else None,
                       distinct_primary_stop_receipts=len(receipts),
                       native_stop_receipts=receipts,
                       native_model_end_turns=len(answers) if answers else None,
                       note="Native Stop receipt identities may coalesce repeated hooks. Model end_turn is a separate observation."))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run",type=Path)
    print(json.dumps(measure(parser.parse_args().run),ensure_ascii=False,indent=2))
