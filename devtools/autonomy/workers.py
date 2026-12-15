"""Isolated native workers. Receipts distinguish route selection from model reporting."""

import json
import os
from pathlib import Path
import shlex
import sys
import time

from scripts.goal_model_route import digest
from .hosts import Codex, ROOT, usage_models

if str(ROOT / "devtools") not in sys.path:
    sys.path.insert(0, str(ROOT / "devtools"))
import cc_haha_live_task as cc


classified = cc.provider_failure


def cc_observation(out, sid, provider, prompt, route=None):
    """Only successful calls and their matching returns establish reads and changes."""
    project = out / "project"
    rows = cc.journal(out / "native-ws.jsonl")
    events = [r["event"] for r in rows if r["direction"] == "received"]
    sent = [
        r["event"]["content"]
        for r in rows
        if r["direction"] == "sent" and r["event"]["type"] == "user_message"
    ]
    applied = [e for e in events if e["type"] == "runtime_config_applied"]
    if (
        sent != [prompt]
        or len(applied) != 1
        or applied[0]["providerId"] != provider
        or not any(e["type"] == "connected" and e["sessionId"] == sid for e in events)
    ):
        raise ValueError("unbound desktop dispatch")
    model = applied[0]["modelId"]
    if route and (route["model"] != model or route["provider"] != provider):
        raise ValueError("unrequested worker provider or model")
    paths = list((out / "home/.claude/projects").glob("*/" + sid + ".jsonl"))
    transcript = cc.journal(paths[0]) if len(paths) == 1 else []
    messages = [
        r["message"]
        for r in transcript
        if r.get("type") == "assistant"
        and r.get("sessionId") == sid
        and r.get("cwd") == str(project)
        and not r.get("isSidechain")
    ]
    models = sorted({r["model"] for r in messages if r.get("model") not in (None, "<synthetic>")})
    replies = [p.get("text", "") for m in messages for p in m.get("content", []) if p.get("type") == "text"]
    results = {e["toolUseId"]: e for e in events if e["type"] == "tool_result"}
    reads, changes, tools = set(), set(), []
    for event in events:
        if event["type"] != "tool_use_complete":
            continue
        name, call = event["toolName"], event["toolUseId"]
        ret = results.get(call)
        if not ret or ret.get("isError") is not False:
            continue
        tools.append((name, call))
        if name in ("Read", "Edit", "Write"):
            target = event["input"]["file_path"]
            path = (project / target).resolve()
            if not path.is_relative_to(project) or path.is_symlink():
                raise ValueError("unapproved worker file")
            (reads if name == "Read" else changes).add(path.relative_to(project).as_posix())
    turn = cc.ev.read(out / "native-turn.json") if (out / "native-turn.json").is_file() else {}
    complete = [e for e in events if e["type"] == "message_complete"]
    status = (
        "cancelled"
        if (out / "interrupt.json").exists()
        else "quota"
        if cc.plan_hold(turn, sid, events)
        else "permission"
        if any(e["type"] in ("permission_request", "computer_use_permission_request") for e in events)
        else "completed"
        if (
            turn.get("session") == sid
            and turn.get("sawTerminal")
            and turn.get("taskSent")
            and turn.get("reason") == "native-message-complete"
            and replies
            and len(complete) == 1
        )
        else cc.native_failure(events)
        if cc.failed_native_turn(turn, sid)
        else "unknown"
    )
    return dict(
        status=status,
        selected=model,
        observed=cc.trial_route.canonical(models, route),
        reroutes=[],
        answer=replies[-1] if replies else "",
        tools=tools,
        reads=sorted(reads),
        writes=sorted(changes),
        usage=complete[-1].get("usage") if complete else None,
        native=dict(
            **({"trial_route": route, "raw_models": models} if route else {}),
            instance=str(out.name),
            session=sid,
            turn=messages[-1].get("id") if messages else None,
            transcript=cc.ev.sha(paths[0]) if len(paths) == 1 else None,
            events=cc.ev.sha(out / "native-ws.jsonl"),
        ),
    )


def desktop(out, spec, prompt, protected, writable, cancelled):
    project = out / "project"
    config = out / "home/.claude"
    route = cc.trial_route.binding(spec["model"])
    env, binaries, sidecar, pid = cc.provider_environment(
        config,
        cc.trial_route.profile(),
        Path("/Applications/Claude Code Haha.app"),
        spec["model"],
        reference=spec["provider"],
    )
    cc.verify_provider(route, pid, env)
    # No slash command, parent plugin, prior discussion or sibling work is installed.
    deny = ["Bash", "Agent", "Task", "WebFetch", "WebSearch", "NotebookEdit"]
    if not writable:
        deny += ["Write", "Edit", "Glob", "TaskCreate", "TaskUpdate"]
    frozen = dict(plain_worker=True, read_only=not writable, build=None)
    permissions = dict(defaultMode=cc.session_permission_mode(frozen), deny=deny)
    cc.ev.save(config / "settings.json", dict(permissions=permissions))
    cc.ev.save(
        out / "turn-request.json",
        dict(cwd=str(project), prompt=prompt, model=spec["model"], provider=pid, permissions="native", trial_route=route,
             haltOnPlanLimit=True),
    )
    policy = (
        "(version 1) (allow default) "
        "(deny file-read* file-write* (subpath " + json.dumps(str(out.parent)) + ")) "
        "(allow file-read* file-write* (subpath " + json.dumps(str(out)) + ")) "
        "(allow file-read-metadata (literal " + json.dumps(str(out.parent)) + ")) "
    )
    for path in [*protected, ROOT, Path.home() / ".codex", Path.home() / ".claude"]:
        if out.is_relative_to(path):
            raise ValueError("isolate worker from parent and controller")
        policy += "(deny file-read* file-write* (subpath " + json.dumps(str(path)) + ")) "
    if not writable:
        policy += "(deny file-write* (subpath " + json.dumps(str(project)) + ")) "
    policy += "(deny file-write* (literal " + json.dumps(str(config / "settings.json")) + ")) "
    sid = cc.native_turn(out, (project, config, env, binaries, sidecar, frozen), policy, cancelled=cancelled)
    return cc_observation(out, sid, pid, prompt, route)


def codex(out, spec, prompt, protected, writable, cancelled, profile):
    from devtools.codex_live_task import command_text

    if not profile or not profile.is_dir() or profile.resolve() == Path.home() / ".codex":
        raise ValueError("separate Codex worker profile required")
    project = out / "project"
    temp = out / "tmp"
    temp.mkdir()
    paths = {
        ":minimal": "read",
        str(project): "write" if writable else "read",
        str(temp): "write",
        str((profile / "auth.json").resolve()): "none",
        str(profile / "auth.json"): "none",
        **{str(p): "none" for p in [*protected, ROOT]},
    }
    if sys.platform == "darwin":
        # The native command sandbox launches the Homebrew Codex helper.
        paths["/opt/homebrew"] = "read"
    config = [
        "-c",
        'default_permissions="isolated_worker"',
        "-c",
        "permissions.isolated_worker.filesystem={"
        + ",".join(json.dumps(k) + "=" + json.dumps(v) for k, v in paths.items())
        + "}",
    ]
    env = dict(os.environ, CODEX_HOME=str(profile), TMPDIR=str(temp))
    with (out / "transport.log").open("x") as log:
        driver = Codex(project, out / "events.jsonl", env=env, stderr=log, config=config)
        try:
            if driver.probe()["data"][0]["hooks"]:
                raise ValueError("isolated worker requires hook-free profile")
            probe = driver.call(
                "command/exec",
                command=[
                    sys.executable,
                    "-I",
                    "-c",
                    'import os,sys; assert os.access(".",os.W_OK)==(sys.argv[1]=="write"); '
                    "assert not any(os.access(f,os.R_OK) for f in sys.argv[2:])",
                    paths[str(project)],
                    str(ROOT / "scripts/goal_host.py"),
                    str(profile / "auth.json"),
                    *[str(path) for path in protected],
                ],
                cwd=str(project),
            )
            if probe.get("exitCode") != 0:
                raise ValueError("worker isolation not enforced")
            info = driver.start(spec["model"], spec["provider"], writable=None, persistent=True)
            if info["selected"] != spec["model"] or info["provider"] != spec["provider"]:
                raise ValueError("unrequested worker route")
            if cancelled():
                raise ValueError("cancelled before turn")
            turn = driver.dispatch(prompt, spec["model"], effort=spec.get("effort"), operation=out.name)
            cc.ev.save(out / "session.json", dict(**info, turn=turn))
            data = driver.observe(turn, cancelled=cancelled)
        finally:
            driver.close()
    reads = set()
    writes = set()
    for tool in data["tools"]:
        if (
            tool["type"] == "commandExecution"
            and tool.get("exitCode") == 0
            and tool.get("cwd") == str(project)
        ):
            cmd = command_text(tool)
            args = shlex.split(cmd)
            if args and args[0] in ("cat", "/bin/cat") and len(args) > 1:
                for path in args[1:]:
                    file = (project / path).resolve()
                    if file.is_relative_to(project) and file.is_file() and file.stat().st_size:
                        if file.read_text() in tool.get("aggregatedOutput", ""):
                            reads.add(file.relative_to(project).as_posix())
        if tool["type"] == "fileChange" and tool.get("status") == "completed":
            for change in tool["changes"]:
                writes.add((project / change["path"]).resolve().relative_to(project).as_posix())
    status = (
        "permission"
        if data["approvals"]
        else "completed"
        if data["status"] == "completed" and data["answers"]
        else classified(str(data.get("error")))
    )
    events = cc.journal(out / "events.jsonl")
    usage = [
        r["params"].get("tokenUsage")
        for r in events
        if r["method"] == "thread/tokenUsage/updated" and r["params"].get("turnId") == turn
    ]
    reported = usage_models(info.get("transcript"), info["thread"], turn, project)
    return dict(
        status=status,
        selected=info["selected"],
        observed=sorted(set(data["observed"] + reported)),
        reroutes=data["reroutes"],
        reads=sorted(reads),
        writes=sorted(writes),
        tools=[(t["type"], t["id"]) for t in data["tools"]],
        usage=usage[-1] if usage else None,
        answer=data["answers"][-1]["text"] if data["answers"] else "",
        native=dict(
            instance=out.name, session=info["thread"], turn=turn, events=cc.ev.sha(out / "events.jsonl")
        ),
    )


def execute(out, spec, prompt, protected, *, writable=False, cancelled=lambda: False, profile=None):
    if not (out / "project").is_dir() or cancelled():
        raise ValueError("unavailable isolated worker")
    started = time.monotonic()
    if spec["host"] == "cc-haha":
        try:
            result = desktop(out, spec, prompt, protected, writable, cancelled)
        finally:
            cc.remove_private_provider(out)
    elif spec["host"] == "codex":
        result = codex(out, spec, prompt, protected, writable, cancelled, profile)
    else:
        raise ValueError("unsupported adapter")
    result.update(duration=time.monotonic() - started, prompt_sha=digest(prompt))
    if cancelled():
        result["status"] = "cancelled"
    cc.ev.save(out / "terminal.json", result)
    return result
