"""Join frozen tasks, native guidance, the Gate and the delivered bytes."""

import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

from scripts import goal_delivery, goal_feedback, goal_host
from scripts.goal_model_route import digest
from devtools.release_evidence import ordinary_terminal, registered_terminal
from devtools import trial_route

from .artifacts import tree
from . import episodes
from .candidate import identity
from .continuous import sha
from .supervisor import read

CHANNELS = {
    "recompute": "Recompute each output from the original records.",
    "source": "For sourced writing, keep each decision or factual assertion tied to a specific passage.",
    "browser": "For authorized browser behavior checks use the real renderer, never simulate layout.",
    "direct": "Choose the smallest direct observation of the requested result.",
}


def file_sha(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("invalid evidence file")
    return sha(path.read_bytes())


def contract_signals(events, project, scripts, outputs, inputs, frozen, *, decisions=None):
    """Identify observed instrument conflicts, including ones hidden by a later pass."""
    calls, missing, losses = {}, set(), set()
    locked = {project / item.rpartition("=")[0] for item in frozen.split(";") if "=" in item}
    stamped_red = False

    def observe(key, tool, defect):
        losses.add(defect)
        if decisions is not None:
            decisions.append((key, tool, defect))

    for event in events:
        key = event.get("toolUseId")
        if not key or event.get("parentToolUseId"):
            continue
        if event["type"] == "tool_use_complete":
            calls[key] = (event.get("toolName"), event.get("input") or {})
        if event["type"] != "tool_result" or key not in calls:
            continue
        tool, args = calls.pop(key)
        text = event.get("content")
        if not isinstance(text, str):
            continue
        if tool == "Bash" and "GATE: VERIFY " in text:
            try:
                command = shlex.split(args.get("command", ""))
            except ValueError:
                continue
            if (
                len(command) >= 7
                and command[1] == "-I"
                and command[2] in scripts
                and command[3] in ("submit", "run")
                and command[4] == str(project)
                and command[6] == "stamp"
            ):
                if event.get("isError") is False and re.search(r"(?m)^GATE: VERIFY AC-\d+\|FAIL\|", text):
                    stamped_red = True
                if "FileNotFoundError:" not in text:
                    continue
                for name in inputs | outputs:
                    wrong = project / ".goal" / name
                    if Path(name).name == name and repr(str(wrong)) in text:
                        missing.add(wrong)
        elif tool in ("Write", "Edit", "MultiEdit") and args.get("file_path"):
            path = project / args["file_path"]
            if (
                event.get("isError") is True
                and text.startswith("goal-loop: The approved checker is frozen.")
                and path in locked
            ):
                if path in {project / name for name in outputs}:
                    observe(key, tool, "locked-output")
                elif stamped_red and path.is_relative_to(project / ".goal/checks"):
                    observe(key, tool, "frozen-red-check")
            if event.get("isError") is False and path in missing:
                observe(key, tool, "ledger-copy")
    return losses


def ordinary_origin(run, row):
    """Bind a history to its admission, even when a failed draft never reached stamp."""
    submission = row.get("submission")
    if (
        row.get("entry_mode") != "ordinary"
        or not isinstance(submission, str)
        or not re.fullmatch("[a-f0-9]{64}", submission)
    ):
        return None
    run = run.absolute()
    project = run / "project"
    (start,) = (project / ".goal/evidence/host").glob("prompt-*.json")
    paths = [
        start,
        run / "intake" / f"submission-{submission}.json",
        run / "intake" / f"binding-{submission}.json",
    ]
    if any(
        path.resolve() != path for path in (*paths, run / "freeze.json", run / "authorization.json")
    ):
        raise ValueError("redirected history")
    origin, admission, binding = map(goal_host.load, paths)
    freeze = read(run / "freeze.json")
    if not (
        row["native_build_verified"] is True
        and row["control_run"] == binding["control_run"]
        and row["session"] == origin["origin"]["session"]
        and submission == admission["submission"] == binding["submission"]
        and row["build"] == admission["build_sha256"] == freeze["build"]
        and row["transcript"] == admission["native_transcript"] == binding["native_transcript"]
        and origin["request"] and sha(origin["request"].encode()) == admission["request_sha256"] == freeze["prompt_sha256"]
        and str(project) == origin["project"] == admission["project"] == binding["project"]
        and origin["origin"] == admission["origin"]
        and freeze["authorization"] == file_sha(run / "authorization.json")
    ):
        raise ValueError("unbound history")
    return origin, freeze


def contract_incidents(run, row, events, *, losses=None):
    """Only an owner-exported, bound ordinary run may nominate a registered local test."""
    run = run.absolute()
    project = run / "project"
    stamp = project / ".goal/check_freeze"
    if not stamp.is_file() or not (records := ordinary_origin(run, row)):
        return set()
    if stamp.resolve() != stamp:
        raise ValueError("redirected history")
    origin, freeze = records
    scripts = {str(d / "scripts/goal_context.py") for d in (run / "package", Path(freeze["installed"]))}
    decisions = []
    frozen = stamp.read_text()
    defects = contract_signals(
        events,
        project,
        scripts,
        set(read(run / "authorization.json")["files"]),
        set(origin["initial_files"]),
        frozen,
        decisions=decisions,
    )
    if losses is not None and decisions:
        proof = digest([freeze, frozen, events])
        for key, tool, defect in decisions:
            copied = defect == "ledger-copy"
            losses.append(episodes.loss(
                row, proof, key, "false-complete" if copied else "delivery", "stamp", defect, tool,
                "wrote-ledger-copy" if copied else "frozen-edit-denied", replay=defect,
            ))
    return defects


def mixed_output_evidence(run, row, raw_sha):
    """Narrow a frozen checker incident to an observed new output beside an existing project file."""
    origin, frozen = ordinary_origin(run, row)
    initial = origin.get("initial_files") or {}
    outputs = set(frozen["files"])
    if (any(initial.get(name) == "missing" for name in outputs)
            and any(re.fullmatch("[a-f0-9]{64}", value or "") for value in initial.values())):
        return digest([raw_sha, initial, sorted(outputs)])


def completed_call_errors(run, row, frozen, received, proof):
    """Surface service delays hidden by eventual completion. Never infer quota or subtract time."""
    route = frozen.get("trial_route") or {}
    session = row["session"]
    providers = [e.get("providerId") for e in received if e["type"] == "runtime_config_applied"]
    if (
        row.get("state") != "completed" or not route.get("provider")
        or providers != [route["provider"]] or row.get("trial_route") != route
        or not route.get("model") or frozen.get("model") != route["model"]
        or Path(session).name != session
    ):
        return
    trace = run / "home/.claude/cc-haha/traces" / (session + ".jsonl")
    if not trace.is_file() or trace.resolve() != trace:
        return
    with trace.open("rb") as stream:
        for line in stream:
            try:
                wrapper = json.loads(line)
                event = wrapper["record"]
                if (wrapper["type"] != "call" or event.get("status") != "error"
                        or event["sessionId"] != session or event["provider"]["id"] != route["provider"]
                        or event["model"] != route["model"] or not event["id"]):
                    continue
                status = (event.get("response") or {}).get("status")
                phase = event["metadata"]["phase"]
                if status == 429 and phase == "api_call_completed":
                    defect = "request-429"
                elif (status is None and phase == "api_call_failed"
                      and (event.get("error") or {}).get("name") == "TimeoutError"):
                    defect = "request-timeout"
                else:
                    continue
                body = event["request"]["body"]
                data = body["preview"].encode()
                duration = event["durationMs"]
                if (type(duration) is not int or duration < 0 or type(body["truncated"]) is not bool
                        or not data or len(data) != body["bytes"] or sha(data) != body["sha256"]):
                    continue
                # Timeouts can leave only a checksummed preview. Retain the
                # host error separately from verified request-body identity.
                complete = not body["truncated"]
                if complete and json.loads(data)["model"] != route["model"]:
                    continue
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            yield episodes.loss(
                row, digest([proof, sha(line)]), event["id"], "service", "transport", defect,
                "native-request", dict(duration_ms=duration, session_completed=True, verified_request=complete),
            )


def history_episodes(run, row, events, raw_sha):
    """Diagnostic only. Never load a grader or executable from a historical export."""
    run = run.absolute()
    if not (records := ordinary_origin(run, row)):
        return []
    origin, frozen = records
    received = [r["event"] for r in events if r["direction"] == "received"]
    sent = [r["event"]["content"] for r in events
            if r["direction"] == "sent" and r["event"]["type"] == "user_message"]
    if not sent or sent[0] != origin["request"] or row.get("user_submissions") != len(sent):
        raise ValueError("unbound native submission")
    grade = run / "independent-result.json"
    if grade.is_file():
        file_sha(grade)
        check = read(grade)
        if (check["files"] != row["files"] or row["independent_pass"] is not (check["exit"] == 0)
                or not set(check["files"]) <= set(frozen["files"])):
            raise ValueError("unbound historical grade")
        for name, value in check["files"].items():
            if Path(name).is_absolute() or ".." in Path(name).parts or file_sha(run / "project" / name) != value:
                raise ValueError("changed historical delivery")
    else:
        row = dict(row, independent_pass=None)
    proof = digest([raw_sha, digest(frozen), digest(row)])
    observations = episodes.collect(run, row, received, proof, installed=frozen.get("installed"))["losses"]
    if episodes.missed_entry_path(origin, frozen.get("initial_files"), row):
        observations.append(episodes.loss(
            row, digest([proof, digest(origin)]), "entry", "delivery", "entry", "missing-output-baseline",
            "capture-initial-files", "quoted-path-truncated", replay="missing-output-baseline",
        ))
    observations.extend(completed_call_errors(run, row, frozen, received, proof))
    return observations


def silent_reviews(record, events, commands):
    """Same-revision review failure with only a green check in the actual tool result."""
    calls, results, found = set(), {}, set()
    for event in events:
        key = event.get("toolUseId")
        if not key:
            continue
        if (event.get("type") == "tool_use_complete" and event.get("toolName") == "Bash"
                and (event.get("input") or {}).get("command") in commands):
            calls.add(key)
        if event.get("type") == "tool_result" and key in calls:
            calls.remove(key)
            if not event.get("isError"):
                results[key] = event.get("content")
    for event in record.get("decisions", []):
        before = event.get("before") or {}
        review = (before.get("control") or {}).get("original_review") or {}
        output = results.get(event.get("tool_use_id"))
        if (
            event.get("source") == "tool" and event.get("action") == "review"
            and event.get("selection") == "all" and event.get("code") == 0
            and not event.get("guidance") and before.get("pending") == []
            and review.get("status") in ("failed", "unverifiable")
            and record["run"] == event.get("run") == before.get("control_run")
            and record["contract"] == event.get("contract") == before.get("contract")
            and event.get("id") and event.get("checks")
            and before.get("current") == goal_feedback.decision_inputs(event)
            and event.get("before_sha256") == goal_feedback.decision_digest(before)
            and isinstance(output, str) and all(s.startswith("GATE: VERIFY") for s in output.splitlines())
            and goal_feedback.passed_checks(goal_feedback.observation(event["checks"], output, 0)) == event["checks"]
        ):
            found.add(event["before_sha256"])
    return found


def registered_review_losses(run, row, events):
    """Only nominate a diagnostic regression from a verified, settled registration."""
    submission = row.get("submission")
    if (row.get("entry_mode") == "ordinary" or row.get("native_build_verified") is not True
            or not row.get("terminal") or not isinstance(submission, str)
            or not re.fullmatch("[a-f0-9]{64}", submission)):
        return set()
    run = run.absolute()
    project = run / "project"
    receipt = project / goal_delivery.RECEIPT
    if not receipt.is_file():
        return set()
    paths = [receipt, *(run / "intake" / f"{kind}-{submission}.json" for kind in ("submission", "binding"))]
    if any(path.resolve() != path for path in (*paths, run / "freeze.json", run / "authorization.json")):
        raise ValueError("redirected registered history")
    record, admission, binding = map(goal_host.load, paths)
    freeze = read(run / "freeze.json")
    if not (
        row["control_run"] == binding["control_run"] == record["run"]
        and row["session"] == record["turn"]["session"]
        and submission == admission["submission"] == binding["submission"]
        and row["build"] == admission["build_sha256"] == freeze["build"]
        and str(project) == record["project"] == admission["project"] == binding["project"]
        and freeze["authorization"] == file_sha(run / "authorization.json")
        and row["terminal"] == registered_terminal(dict(admission, control_run=record["run"]), goal_delivery)
    ):
        raise ValueError("unbound registered history")
    commands = {
        shlex.join([sys.executable, "-I", str(root / "scripts/goal_delivery.py"), "observe", str(project), "all"])
        for root in (run / "package", Path(freeze["installed"]))
    }
    return silent_reviews(record, events, commands)


def map_reply(command, text, run, installed):
    """Recognize only the actual installed entry and its typed, project-bound response."""
    try:
        words = shlex.split(command)
        if (
            len(words) < 5
            or words[:2] != [sys.executable, "-I"]
            or words[4] != str(run / "project")
            or not set(words[5:]) <= {"--context", "--auto", "--brief"}
            or (words[2], words[3])
            not in {
                (str(scope / "scripts" / script), action)
                for scope in (installed, run / "package")
                for script, action in (("goal_host.py", "enter"), ("goal_context.py", "show"))
            }
        ):
            return None
        data = json.loads(text)
        option = data.get("context", data)["author_contract"]["evidence_options"]
        name = option["channel"]
        if CHANNELS[name] in option["instruction"]:
            return name
    except (ValueError, KeyError, AttributeError, TypeError):
        return None


def native_advice(transcript, events, session, *, run=None, installed=None):
    """Only a receiving tool result, corroborated by the original transcript, counts."""
    calls = {}
    replies = {}
    for row in events:
        if row["direction"] != "received":
            continue
        event = row["event"]
        if event["type"] == "tool_use_complete" and event.get("toolName") == "Bash":
            calls[event["toolUseId"]] = event.get("input", {}).get("command", "")
        if event["type"] == "tool_result" and event.get("toolUseId") in calls:
            text = event.get("content")
            if (
                isinstance(text, str)
                and event.get("isError")
                and text.startswith("goal-loop: The ledger is ready.")
            ):
                for channel, sentence in CHANNELS.items():
                    if sentence in text:
                        replies.setdefault(event["toolUseId"], []).append((text, True, channel))
            elif (
                run
                and installed
                and isinstance(text, str)
                and not event.get("isError")
                and "evidence_options" in text
            ):
                if name := map_reply(calls[event["toolUseId"]], text, run, installed):
                    replies.setdefault(event["toolUseId"], []).append((text, False, name))
    seen = {}
    for line in transcript.read_bytes().splitlines():
        row = json.loads(line)
        if row.get("sessionId") != session or row.get("isSidechain") or row.get("type") != "user":
            continue
        for item in row.get("message", {}).get("content", []):
            if not isinstance(item, dict) or item.get("type") != "tool_result":
                continue
            key = item.get("tool_use_id")
            for text, error, channel in replies.get(key, []):
                if item.get("content") == text and bool(item.get("is_error")) == error:
                    seen.setdefault(channel, []).append(key)
    if len(seen) > 1:
        raise ValueError("conflicting evidence advice")
    return next(iter(seen), None), next(iter(seen.values()), [])


def entry_advice(call, *, session, provider, model, project, objective, first, reported, tools, markers=None):
    """Verify the initial hook in a completed native call. Never infer receipt from a local template."""
    if (
        call.get("sessionId") != session or call.get("querySource") != "sdk"
        or call.get("source") != "anthropic" or call.get("status") != "ok"
        or call.get("metadata", {}).get("phase") != "api_call_completed"
        or call.get("provider", {}).get("id") != provider or call.get("model") != model
        or call["request"].get("method") != "POST" or call["response"].get("status") != 200
    ):
        return None
    for side in ("request", "response"):
        body = call[side]["body"]
        raw = body["preview"].encode()
        if body.get("truncated") is not False or len(raw) != body["bytes"] or sha(raw) != body["sha256"]:
            return None
    request = json.loads(call["request"]["body"]["preview"])
    if request.get("model") != model or any(m["role"] != "user" for m in request["messages"]):
        return None
    channels = []
    hints = set()
    prefix = "<system-reminder>\nUserPromptSubmit hook additional context: Ordinary Goal Loop entry."
    for message in request["messages"]:
        if not isinstance(message["content"], list):
            continue
        texts = [p["text"] for p in message["content"] if p.get("type") == "text"]
        if not any("<command-name>/goal-loop-host:goal-loop</command-name>" in t and
                   f"<command-args>{objective}</command-args>" in t for t in texts):
            continue
        for text in texts:
            if (text.startswith(prefix) and text.rstrip().endswith("</system-reminder>")
                    and str(project / ".goal/goal.md") in text):
                channels.extend(k for k, hint in CHANNELS.items() if hint in text)
                hints.update(k for k, hint in episodes.ENTRY_MARKERS.items() if hint in text)
    if len(channels) != 1:
        return None
    # Process only message boundaries and tool headers. Neither message text nor
    # request headers are copied to the experiment's evidence.
    frames = []
    for frame in call["response"]["body"]["preview"].split("\n\n"):
        name, _, data = frame.partition("\ndata:")
        if name in {"event: message_start", "event: content_block_start", "event: message_stop"}:
            frames.append(json.loads(data))
    if (not frames or frames[0].get("type") != "message_start" or frames[-1].get("type") != "message_stop"
            or frames[0]["message"].get("id") != first or frames[0]["message"].get("model") != reported):
        return None
    for item in frames[1:-1]:
        block = item.get("content_block", {})
        if block.get("type") == "tool_use" and (block.get("id"), block.get("name")) in tools:
            if markers is not None:
                markers.update(hints)
            return channels[0]


def initial_advice(run, transcript, events, session, model, objective, *, markers=None):
    """Match the primary session's first response to a real received tool call, or abstain."""
    trace = run / "home/.claude/cc-haha/traces" / (session + ".jsonl")
    if not trace.is_file() or trace.resolve() != trace:
        return None, []
    tools, providers = set(), []
    for row in events:
        if row["direction"] != "received":
            continue
        event = row["event"]
        if event["type"] == "runtime_config_applied":
            providers.append(event.get("providerId"))
        elif event["type"] == "tool_use_complete":
            tools.add((event["toolUseId"], event["toolName"]))
    if len(providers) != 1 or not providers[0] or providers[0] != read(run / "turn-request.json")["provider"]:
        return None, []
    first = reported = None
    seen = set()
    for line in transcript.read_bytes().splitlines():
        row = json.loads(line)
        if row.get("sessionId") != session or row.get("isSidechain") or row.get("type") != "assistant":
            continue
        message = row["message"]
        if not first:
            first, reported = message.get("id"), message.get("model")
        if first != message.get("id"):
            break
        for item in message.get("content", []):
            if isinstance(item, dict) and item.get("type") == "tool_use":
                seen.add((item.get("id"), item.get("name")))
    if not first or not reported or not tools.intersection(seen):
        return None, []
    with trace.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                if row["type"] != "call":
                    continue
                channel = entry_advice(row["record"], session=session, provider=providers[0], model=model,
                                       project=run / "project", objective=objective, first=first,
                                       reported=reported, tools=tools.intersection(seen), markers=markers)
            except (ValueError, AttributeError, TypeError, KeyError):
                return None, []
            if channel:
                return channel, ["entry-" + sha(line)]
    return None, []


def check_efficiency(run, admission, row, terminal, events, transcript, model, route):
    """Reconstruct elapsed time, takeover counts and child model identity before scoring."""
    if not terminal or not terminal.get("terminal_at"):
        raise ValueError("missing delivery interval")
    seconds = round(terminal["terminal_at"] - admission["origin"]["epoch"], 2)
    if seconds <= 0 or row.get("seconds") != seconds:
        raise ValueError("changed delivery interval")
    interventions = run / "interventions.jsonl"
    if (interventions.resolve() != interventions or interventions.exists() and interventions.read_bytes().strip()
            or any(r["event"]["type"] in ("permission_request", "permission_response",
                                          "computer_use_permission_response", "computer_use_permission_request")
                   for r in events)
            or row["permission_requests"] or row["extra_interventions"]):
        raise ValueError("intervened efficiency trial")
    children = {}
    directory = transcript.parent / row["session"] / "subagents"
    if directory.resolve() != directory:
        raise ValueError("redirected reviewer")
    for path in directory.glob("agent-*.jsonl"):
        file_sha(path)
        models = sorted({
            data["message"]["model"] for line in path.read_bytes().splitlines()
            if (data := json.loads(line)).get("type") == "assistant"
            and data.get("message", {}).get("model") not in (None, "<synthetic>")
        })
        children[path.name] = trial_route.canonical(models, route) if route else models
    if children != row.get("child_models") or any(values != [model] for values in children.values()):
        raise ValueError("unverified child route")


def confirmed_nondelivery(run, row, *, repair=False):
    """A terminated turn can retire its case without granting delivery credit."""
    turn, log = run / "native-turn.json", run / "native-ws.jsonl"
    host = run / "project/.goal/evidence/host"
    binding = row.get("delivery_evidence") or {}
    # An output limit can end one repair. Never use a provider error as
    # a business loss in a parent-versus-candidate comparison.
    limited = repair and row.get("state") == "native-error" and row.get("failure_kind") == "output-limit"
    ordinary = row.get("state") == "ended-without-verified-delivery" and not row.get("failure_kind")
    if (not (ordinary or limited) or row.get("qualified") is not False
            or row.get("original_gate") is not None or row.get("terminal") or row.get("graded_delivery_bytes")
            or row.get("pending_permissions") or row.get("permission_responses")
            or row.get("permission_requests") != 0 or row.get("extra_interventions") != 0
            or row.get("user_submissions") != 1 or row.get("native_build_verified") is not True
            or binding.get("authorization") is not True or binding.get("model_constraint") is not True
            or not row.get("session") or not row.get("requested_model")
            or not host.is_dir() or host.resolve() != host
            or any(not p.is_file() or p.resolve() != p for p in (turn, log))):
        return False
    end = read(turn)
    reason = "native-error-complete" if limited else "native-message-complete"
    if (end.get("session") != row["session"] or end.get("taskSent") is not True
            or end.get("sawTerminal") is not True or end.get("reason") != reason
            or end.get("appliedModel") != row["requested_model"] or end.get("requestedModel") != row["requested_model"]
            or any(a.get("phase") not in ("returned", "failed", "cancelled") for a in goal_host.attempts(host))):
        return False
    pending, seen, complete, truncated = set(), set(), False, False
    for line in log.read_bytes().splitlines():
        item = json.loads(line)
        if item["direction"] != "received":
            continue
        event = item["event"]
        kind, key = event["type"], event.get("toolUseId")
        if complete or (truncated and kind != "message_complete"):
            return False
        if kind in ("permission_request", "computer_use_permission_request"):
            return False
        if kind == "permission_requests_snapshot" and (event.get("toolRequestIds") or event.get("computerUseRequestIds")):
            return False
        if kind == "error":
            if not limited or pending or trial_route.native_failure([event]) != "output-limit":
                return False
            truncated = True
        if kind == "tool_use_complete":
            if not key or key in seen:
                return False
            pending.add(key)
            seen.add(key)
        if kind == "tool_result":
            if key not in pending:
                return False
            pending.remove(key)
        complete = kind == "message_complete"
    return complete and not pending and truncated == limited


def preserved_files(case):
    """Declare unchanged background files from the owner's case before the worker starts."""
    task = read(case / "task.json")
    root = case / "project"
    if task["checks"] or not goal_host.history.preserves_source(task["objective"]):
        return []
    # Use the owner's parser on the original case. A worker cannot make a
    # missing input optional by leaving its name out of its own observation.
    named = goal_host.history.initial(root, task["objective"])
    outputs = set(task["files"])
    if not any(name not in outputs and re.fullmatch("[0-9a-f]{64}", value) for name, value in named.items()):
        return []
    return sorted(name for path in root.rglob("*") if path.is_file()
                  and (name := path.relative_to(root).as_posix()) not in named and name not in outputs
                  and goal_host.history.local_name(name))


def bind_inputs(case, project, observed, frozen, preserved):
    """Bind every starter to the launch freeze and either the prompt or a preservation commitment."""
    root = case / "project"
    initial = {p.relative_to(root).as_posix(): file_sha(p) for p in root.rglob("*") if p.is_file()}
    if initial != {k: v["sha256"] for k, v in frozen.items()} or not isinstance(observed, dict):
        raise ValueError("unbound initial inventory")
    if preserved and preserved_files(case) != preserved:
        raise ValueError("changed preservation scope")
    for name, value in initial.items():
        if (name not in preserved or name in observed) and observed.get(name) != value:
            raise ValueError("unbound named input")
        if name in preserved:
            final = project / name
            mode = frozen[name]["mode"]
            if (not final.is_file() or file_sha(final) != value or (final.stat().st_mode & 0o777) != mode
                    or ((root / name).stat().st_mode & 0o777) != mode):
                raise ValueError("changed preserved file")
    return initial


def observe(case, run, build, model, *, efficiency=False, repair=False, review_model=None, preserved=()):
    """The operator supplies trusted cases. Never import or execute code from the observed run."""
    if (
        case.resolve() != case
        or run.resolve() != run
        or any(
            (run / name).resolve() != run / name
            for name in ("project/.goal/evidence/host", "intake", "package")
        )
    ):
        raise ValueError("redirected case or run")
    task = read(case / "task.json")
    if repair:
        # A work item may expose the operator's one frozen syntax check.
        # Blind downstream business commissions never receive this exception.
        if (len(task["checks"]) != 1 or task["files"] != ["repair.txt"]
                or task["checks"][0]["argv"] != ["PYTHON", "-BI", "check_change.py"]
                or task["checks"][0]["inputs"] != ["check_change.py", "incident.txt"]):
            raise ValueError("unregistered repair check")
        task["checks"][0]["argv"][0] = sys.executable
    prompt = "/goal-loop-host:goal-loop " + task["objective"]
    row = read(run / "result.json")
    frozen = read(run / "freeze.json")
    native = read(run / "session.json")
    submission = row["submission"]
    if not isinstance(submission, str) or not re.fullmatch("[0-9a-f]{64}", submission):
        raise ValueError("invalid submission")
    admission = goal_host.load(run / "intake" / ("submission-" + submission + ".json"))
    binding = goal_host.load(run / "intake" / ("binding-" + submission + ".json"))
    project = run / "project"
    (start,) = (project / ".goal/evidence/host").glob("prompt-*.json")
    origin = goal_host.load(start)
    transcript = Path(admission["native_transcript"])
    installed = Path(frozen["installed"])
    session = native["session"]
    request = sha(prompt.encode())
    events = [json.loads(line) for line in (run / "native-ws.jsonl").read_bytes().splitlines()]
    sent = [
        r["event"].get("content")
        for r in events
        if r["direction"] == "sent" and r["event"]["type"] == "user_message"
    ]
    models = [
        r["event"].get("modelId")
        for r in events
        if r["direction"] == "received" and r["event"]["type"] == "runtime_config_applied"
    ]
    route = frozen.get("trial_route")
    if route:
        reported = sorted({
            data["message"]["model"] for line in transcript.read_bytes().splitlines()
            if (data := json.loads(line)).get("sessionId") == session and data.get("type") == "assistant"
            and data.get("message", {}).get("model") not in (None, "<synthetic>")
        })
        providers = [
            r["event"].get("providerId") for r in events
            if r["direction"] == "received" and r["event"]["type"] == "runtime_config_applied"
        ]
        if (
            providers != [route["provider"]]
            or route["model"] != model
            or row.get("raw_main_models") != reported
            or trial_route.canonical(reported, route) != [model]
        ):
            raise ValueError("unbound native provider or response identity")
    initial = bind_inputs(case, project, origin["initial_files"], frozen["initial_files"], preserved)
    if not (
        (repair or not task["checks"])
        and frozen.get("review_model") == review_model
        and task == read(run / "authorization.json")
        and frozen["authorization"] == file_sha(run / "authorization.json")
        and sent == [prompt]
        and origin["request"] == prompt
        and request == frozen["prompt_sha256"] == admission["request_sha256"]
        and origin["origin"] == admission["origin"]
        and submission == admission["submission"] == binding["submission"]
        and session == row["session"] == origin["origin"]["session"]
        and transcript.is_relative_to(run / "home")
        and transcript.resolve() == transcript
        and transcript.name == session + ".jsonl"
        and str(transcript)
        == binding["native_transcript"]
        == row["transcript"]
        == origin["native_transcript"]
        and str(project) == origin["project"] == admission["project"] == binding["project"]
        and binding["control_run"] == row["control_run"]
        and row["control_run"]
        and models == [model] == row["main_models"]
        and row.get("trial_route") == route
        and model == frozen["model"] == row["requested_model"] == row["resolved_model"]
        and row["entry_mode"] == frozen["entry_mode"] == "ordinary"
        and frozen.get("shell") == "mapped"
        and frozen["source"] == row["source"] == "experiment"
        and build
        == admission["build_sha256"]
        == origin["build_sha256"]
        == row["build"]
        == frozen["build"]
        == native["build"]
        and row["native_build_verified"] is True
        and installed.is_relative_to(run / "home")
        and installed.resolve() == installed
        and identity(installed) == identity(run / "package") == build
        and tree(installed) == tree(run / "package")
        and frozen["grader"] == file_sha(case / "grade.py") == file_sha(run / "grade.py")
        and row["user_submissions"] == 1
        and row["permission_requests"] == sum(r["event"]["type"] == "permission_request" for r in events)
    ):
        raise ValueError("unbound trial, model, inputs or version")
    output = {name: file_sha(project / name) for name in task["files"] if (project / name).is_file()}
    grade = read(run / "independent-result.json")
    # Recheck with the fixed, owner-side grader. Files are data, not test programs.
    check = subprocess.run([sys.executable, "-BI", case / "grade.py", project], capture_output=True)
    if not (
        grade["files"] == output == row["files"]
        and check.returncode == grade["exit"]
        and row["independent_pass"] is (check.returncode == 0)
        and all(file_sha(project / name) == value for name, value in output.items())
    ):
        raise ValueError("unbound output or independent grade")
    terminal = ordinary_terminal(
        dict(admission, control_run=row["control_run"]),
        goal_delivery,
        read(installed / "assets/install-files.json"),
    )
    if (
        bool(terminal) != (row["original_gate"] is True)
        or terminal
        and (terminal != row["terminal"] or not terminal.get("head") or not terminal.get("artifact"))
        or row["qualified"]
        and (
            not terminal
            or not row["independent_pass"]
            or not row["graded_delivery_bytes"]
            or set(output) != set(task["files"])
        )
    ):
        raise ValueError("missing or contradictory native completion")
    if terminal:
        artifact = goal_delivery.gate(project, "--digest", None)
        if artifact.get("result") or artifact["stdout"].strip() != terminal["artifact"]:
            raise ValueError("stale delivery")
    channel, calls = native_advice(transcript, events, session, run=run, installed=installed)
    markers = set()
    entry_calls = []
    if not channel or efficiency:
        entry_channel, entry_calls = initial_advice(run, transcript, events, session, model, task["objective"],
                                                    markers=markers)
        if not channel:
            channel, calls = entry_channel, entry_calls
    originals = {
        k: file_sha(run / k)
        for k in ["result.json", "native-ws.jsonl", "independent-result.json", "freeze.json"]
    }
    originals.update(transcript=file_sha(transcript), prompt=file_sha(start))
    if preserved:
        originals["preserved_files"] = digest(preserved)
    if row["state"] != "completed" and (repair or row["state"] == "ended-without-verified-delivery"):
        if not confirmed_nondelivery(run, row, repair=repair):
            raise ValueError("unresolved native turn")
        # This identifies a closed negative observation. Never put it in
        # native_receipt.turn, which requires an actual delivery terminal.
        originals["turn_end"] = file_sha(run / "native-turn.json")
    if calls and calls[0].startswith("entry-"):
        originals["initial_request_response"] = calls[0][6:]
    # Include business work in the owner's elapsed total even when only
    # correctness is scored. This is not the qualified delivery duration.
    extra = {"observed_seconds": row.get("observed_seconds")}
    if repair and row.get("failure_kind"):
        extra["failure_kind"] = row["failure_kind"]
    if efficiency:
        check_efficiency(run, admission, row, terminal, events, transcript, model, route)
        received = [r["event"] for r in events if r["direction"] == "received"]
        episode = episodes.collect(run, row, received, digest(originals), initial=initial, installed=installed)
        episode.update(entry=sorted(markers), entry_calls=entry_calls)
        originals["episode"] = digest(episode)
        extra["episode"] = episode
    return dict(
        **extra,
        **{
            k: row[k]
            for k in (
                "session",
                "control_run",
                "submission",
                "seconds",
                "state",
                "original_gate",
                "independent_pass",
                "qualified",
                "native_build_verified",
                "graded_delivery_bytes",
                "permission_requests",
                "extra_interventions",
                "user_submissions",
                "delivery_evidence",
                "requested_model",
                "resolved_model",
                "observed_models",
            )
        },
        **({"trial_route": route, "raw_main_models": reported} if route else {}),
        host="cc-haha",
        entry_mode="ordinary",
        input_sha=tree(case),
        engine_sha=build,
        adapter_sha=digest([tree(installed / name) for name in ("hooks", "skills")]),
        native_receipt=dict(
            instance=origin["origin"]["boot"],
            session=session,
            turn=(terminal or {}).get("native_receipt"),
            events=originals["native-ws.jsonl"],
        ),
        package_sha=tree(installed),
        receipt=digest(originals),
        originals=originals,
        files=output,
        channel=channel,
        advice_calls=calls,
        cost=None,
    )
