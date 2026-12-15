"""Native host transports. Selected models are never treated as actual responses."""

import json
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def dispatch_evidence(record, *, must_report=False):
    """Return the actual route used for a verified action, never a configured default."""
    native = record.get("native_receipt") or {}
    if not all(native.get(k) for k in ("instance", "session", "turn", "events")):
        return None
    requested, selected = record.get("requested_model"), record.get("resolved_model")
    if (
        record.get("reroutes")
        or record.get("rerouted_model")
        or selected
        and requested
        and requested != selected
    ):
        raise ValueError("unapproved selection or reroute")
    models = record.get("reported_models") or record.get("observed_models") or []
    if selected and models and set(models) != {selected}:
        raise ValueError("conflicting model reports")
    if not (requested and selected) or must_report and not models:
        return None
    return (record.get("host"), selected)


def usage_models(path, thread, turn, project):
    """Read only explicit per-response host accounting, never session defaults."""
    if not path:
        return []
    rollout = Path(path)
    if not rollout.is_file() or rollout.is_symlink() or not rollout.name.endswith("-" + thread + ".jsonl"):
        return []
    models = []
    bound = complete = False
    with rollout.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                break
            row = json.loads(line)
            data = row.get("payload") or {}
            if row["type"] == "session_meta":
                if bound or data.get("id") != thread or data.get("parent_thread_id"):
                    return []
                bound = True
            if data.get("turn_id") != turn:
                continue
            if row["type"] == "turn_context" and data.get("cwd") != str(project):
                return []
            if row["type"] == "token_usage_record":
                if (
                    not bound
                    or complete
                    or (data.get("thread_id"), data.get("session_id"), data.get("root_turn_id"))
                    != (thread, thread, turn)
                ):
                    return []
                if isinstance(data.get("model"), str) and data["model"] and data.get("response_id"):
                    models.append(data["model"])
            if row["type"] == "event_msg" and data.get("type") == "task_complete":
                complete = True
    return sorted(set(models)) if bound and complete else []


class Codex:
    def __init__(self, project, journal, *, env=None, stderr=None, config=()):
        self.project = str(project.resolve(strict=True))
        self.log = journal.open("x", encoding="utf8")
        self.log_path = journal
        self.process = subprocess.Popen(
            ["codex", *config, "app-server"],
            cwd=project,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
            stderr=stderr,
        )
        self.seq = 0
        self.events = []

    def send(self, **msg):
        self.process.stdin.write(json.dumps(msg) + "\n")
        self.process.stdin.flush()

    def receive(self):
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("app-server disconnected")
        msg = json.loads(line)
        if "method" in msg and "id" in msg:
            self.send(id=msg["id"], error=dict(code=-32601, message="no unattended approval"))
        if "method" in msg:
            self.log.write(line)
            self.log.flush()
        return msg

    def call(self, method, **params):
        self.seq += 1
        self.send(id=self.seq, method=method, params=params)
        while True:
            msg = self.receive()
            if msg.get("id") == self.seq and "method" not in msg:
                if "error" in msg:
                    raise RuntimeError(msg["error"]["message"])
                return msg["result"]
            self.events.append(msg)

    def probe(self):
        self.call("initialize", clientInfo=dict(name="goal_loop_driver", version="1"))
        self.send(method="initialized")
        return self.call("hooks/list", cwds=[self.project])

    def start(
        self, model, provider=None, *, instructions=None, writable=False, persistent=False, resume=None
    ):
        params = dict(model=model, modelProvider=provider, cwd=self.project, approvalPolicy="never")
        if writable is not None:  # A preflighted named profile carries the complete read/write policy.
            params["sandbox"] = "workspace-write" if writable else "read-only"
        if instructions:
            params["developerInstructions"] = instructions
        if resume:
            result = self.call("thread/resume", threadId=resume, **params)
            if result["thread"]["id"] != resume:
                raise ValueError("wrong resumed thread")
        else:
            result = self.call("thread/start", ephemeral=not persistent, **params)
        self.thread = result["thread"]["id"]
        self.started = result
        return dict(
            thread=self.thread,
            selected=result["model"],
            provider=result.get("modelProvider"),
            transcript=result["thread"].get("path"),
        )

    def dispatch(self, text, model, *, effort=None, operation=None):
        options = {}
        if effort:
            options["effort"] = effort
        if operation:
            options["clientUserMessageId"] = operation
        turn = self.call(
            "turn/start", threadId=self.thread, model=model, input=[dict(type="text", text=text)], **options
        )["turn"]
        return turn["id"]

    def interrupt(self, turn):
        return self.call("turn/interrupt", threadId=self.thread, turnId=turn)

    def observe(self, turn, *, cancelled=None):
        done = threading.Event()

        def monitor():
            while not done.wait(0.25):
                if cancelled():
                    # A separate request ID keeps the receive loop the sole
                    # owner of events and responses. Wait for the real terminal.
                    self.send(id=-1, method="turn/interrupt", params=dict(threadId=self.thread, turnId=turn))
                    return

        watcher = threading.Thread(target=monitor, daemon=True) if cancelled else None
        if watcher:
            watcher.start()
        try:
            return self._observe(turn)
        finally:
            done.set()
            if watcher:
                watcher.join()

    def _observe(self, turn):
        answers = []
        tools, reroutes, approvals = [], [], []
        while True:
            row = self.events.pop(0) if self.events else self.receive()
            data = row.get("params", {})
            if data.get("threadId") != self.thread:
                continue
            if row.get("method") == "model/rerouted" and data.get("turnId") == turn:
                reroutes.append({k: data.get(k) for k in ("fromModel", "toModel", "reason")})
            if "id" in row and data.get("turnId") == turn:
                approvals.append(row["method"])
            if row.get("method") == "item/completed" and data.get("turnId") == turn:
                item = data["item"]
                if item["type"] == "agentMessage":
                    answers.append(item)
                if item["type"] in ("commandExecution", "fileChange", "collabAgentToolCall", "mcpToolCall"):
                    tools.append(item)
            if row.get("method") == "turn/completed" and data["turn"]["id"] == turn:
                return dict(
                    turn=turn,
                    status=data["turn"]["status"],
                    answers=answers,
                    tools=tools,
                    reroutes=reroutes,
                    approvals=approvals,
                    error=data["turn"].get("error"),
                    observed=[a["model"] for a in answers if a.get("model")],
                )

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait()
        self.process.stdout.close()
        self.log.close()


def cc_command(case, output, model, ordinary=True):
    return [
        sys.executable,
        "-B",
        str(ROOT / "devtools/cc_haha_live_task.py"),
        "run",
        str(case),
        str(output),
        "--model",
        model,
    ] + (["--ordinary"] if ordinary else [])


def verify_hooks(listed, package):
    """Match the installed plugin, not any hook with a similar command."""
    expected = {
        "preToolUse",
        "postToolUse",
        "sessionEnd",
        "userPromptSubmit",
        "subagentStop",
        "stop",
        "interrupt",
    }
    rows = [h for h in listed if h.get("pluginId") == "goal-loop@goal-loop-local"]
    if len(rows) != len(expected) or {h["eventName"] for h in rows} != expected:
        raise ValueError("missing plugin hooks")
    for row in rows:
        if (
            not row["enabled"]
            or row.get("trustStatus") != "trusted"
            or not Path(row["sourcePath"]).resolve().is_relative_to(package.resolve())
        ):
            raise ValueError("blocked-trust")
    return {h["eventName"]: h["currentHash"] for h in rows}


def continuation(origin, links, terminal, bindings):
    """Verify links against the protected driver's recorded native deliveries."""
    turn = origin["turn"]
    seen = {turn}
    for link in links:
        if (
            link["from"] != turn
            or link["to"] in seen
            or not link["ticket"]
            or bindings.get(link["operation_id"]) != link
            or link["reason"] != "worker-returned"
            or any(link[k] != origin[k] for k in ("session", "run", "request_sha", "binding_id"))
        ):
            raise ValueError("unverified continuation")
        turn = link["to"]
        seen.add(turn)
    if terminal["turn"] != turn or terminal["status"] != "completed" or not terminal["answers"]:
        raise ValueError("incomplete turn")
    return dict(turn=turn, continuations=len(links))
