"""One authorized worker return to the original Codex controller, with durable deduplication."""

import hashlib
import json
from pathlib import Path
import shlex
import subprocess

from devtools import evaluate_delivery as ev, release_evidence as proof
from devtools import trial_route
from .broker import Broker, require
from .engineering import create
from .hosts import continuation, usage_models

INSTRUCTIONS = (
    " Independent review is configured for this trial. Before stamping the contract, retain all "
    "deterministic checks and include one criterion marked `expected: judged` for an independent "
    "comparison of the actual deliverable with the original request and primary inputs. Specify the "
    "concrete obligations and use a read-only evidence command showing the relevant files. Add no "
    "new product requirements. When the map shows delegate_command for independent_review, the protected driver owns that "
    "handoff. End the current turn after a standalone goal_context.py show --brief (include the "
    "project path), state the pending review, and wait. Do not run a worker, invent a verdict, "
    "or submit an unreviewed claim. The driver can continue the same thread on a bound return."
)


def reviewer(model, host, profile, controller):
    """Freeze a single explicit route. A missing or failed route never selects another vendor."""
    if not model:
        if host is not None or profile is not None:
            raise ValueError("review host or profile requires a review model")
        return None
    if host in (None, "cc-haha") and profile is None:
        route = trial_route.binding(model)
        return dict(host="cc-haha", model=model, provider=route["provider"] if route else "minimax")
    if host != "codex" or not profile or not profile.is_dir():
        raise ValueError("only a Codex reviewer takes a separate review profile")
    worker = profile.resolve()
    for private in (controller.resolve(), (Path.home() / ".codex").resolve()):
        if worker.is_relative_to(private) or private.is_relative_to(worker):
            raise ValueError("review profile overlaps a controller or default profile")
    return dict(host="codex", model=model, provider="openai", effort="medium")


def review_broker(out, project, package, case, info, names, route, profile=None):
    policy = dict(
        schema_version=1,
        profiles=dict(reviewer=route),
        nodes=dict(independent_review=dict(profile="reviewer", fresh_context=True, pinned=True)),
    )
    jobs = dict(
        independent_review=dict(
            inputs=names,
            must_report=True,
            instruction="Independently verify the deliverable against its primary sources and assigned criteria. "
            "Give one concise, specific observation per criterion. Cite the decisive source passages.",
        )
    )
    return Broker(
        project,
        out / "worker",
        info["thread"],
        "codex",
        policy,
        dict(reviewer=dict(available=True, features=["fresh_context"])),
        jobs,
        runtime=package,
        profile=profile,
        protect=[case.parent, out / "intake", out / "binding.json", out / "events.jsonl"],
    )


def authentic(path, native, origin, expected, project):
    """A completed turn is insufficient if another user message or interruption intervened."""
    rows = list(proof.codex_rows(path, native))
    turns = []
    messages = []
    preamble = False
    for row in rows:
        data = row["data"]
        require(
            row["session"] == origin["session"] and Path(row["cwd"]).resolve() == project,
            "changed controller",
        )
        if data["type"] == "message" and data.get("role") == "user":
            parts = data.get("content", [])
            require(
                parts and all(p.get("type") == "input_text" for p in parts), "unexpected controller input"
            )
            text = "".join(p["text"] for p in parts)
            if (
                not messages
                and not preamble
                and row["uuid"] == origin["turn"]
                and len(parts) == 1
                and text.startswith("<environment_context>")
                and text.strip().endswith("</environment_context>")
            ):
                preamble = True
                continue
            messages.append((row["uuid"], hashlib.sha256(text.encode()).hexdigest()))
        if data["type"] == "turn_aborted":
            raise ValueError("interrupted controller")
        if data["type"] == "task_complete":
            turns.append(row["uuid"])
    require(messages == expected and turns == [t for t, _ in expected], "unexpected or incomplete turn chain")
    # codex_rows intentionally skips a turn with no response items yet.
    started = []
    with Path(path).open("rb") as log:
        for line in log:
            record = json.loads(line)
            if record["type"] == "event_msg" and record["payload"].get("type") == "task_started":
                started.append(record["payload"].get("turn_id"))
    require(started == turns, "new controller turn is active")


def require_review(result):
    payload = result.get("result") or {}
    status = result.get("status")
    reason = payload.get("reason", "")
    if status == "failed" and reason.startswith("native worker: "):
        kind = reason.removeprefix("native worker: ")
        if kind in {"permission", "quota", "unsupported", "transient", "cancelled", "unknown"}:
            raise ValueError("independent review worker: " + kind)
    require(status == "returned" and payload.get("judgments"), "missing bound review")


def checked_return(broker, driver, out, info, observed, native, model, command_text):
    from .broker import read

    tools = observed["tools"]
    if not tools or tools[-1].get("type") != "commandExecution" or tools[-1].get("exitCode") != 0:
        return
    tool = tools[-1]
    words = shlex.split(command_text(tool))
    if len(words) < 5 or words[1:5] != [
        "-I",
        str(broker.runtime / "scripts/goal_context.py"),
        "show",
        str(broker.root),
    ]:
        return
    shown = json.loads(tool["aggregatedOutput"])
    if not shown.get("delegate_command"):
        return
    require(
        observed["status"] == "completed"
        and observed["answers"]
        and not observed["approvals"]
        and not observed["reroutes"]
        and driver.thread == info["thread"]
        and usage_models(info["transcript"], info["thread"], observed["turn"], broker.root) == [model],
        "unverified returning controller",
    )
    binding = read(out / "binding.json")
    origin = dict(
        session=info["thread"],
        run=broker.run,
        request_sha=read(out / "freeze.json")["prompt_sha256"],
        binding_id=ev.sha(out / "binding.json"),
        turn=observed["turn"],
    )
    require(
        binding["session"] == info["thread"]
        and binding["run"] == broker.run
        and hashlib.sha256(binding["request"].encode()).hexdigest() == origin["request_sha"],
        "unbound origin",
    )
    expected = [(origin["turn"], origin["request_sha"])]
    authentic(info["transcript"], native, origin, expected, broker.root)
    auto = "--auto" in words
    view = broker.ctx.show(broker.root, auto)
    require(
        view.get("delegate_command") == shown["delegate_command"]
        and view["objective_view"]["route"]["node"] == "independent_review",
        "review changed",
    )
    op = broker.client.operation(broker.host, view, "independent_review")
    create(out / "dispatch-intent.json", dict(origin=origin, operation_id=op, revision=view["revision"]))

    def send(command):
        return json.loads(subprocess.check_output(shlex.split(command), text=True))

    result = send(view["delegate_command"])
    if result["status"] == "pending":
        mapped = broker.ctx.show(broker.root, auto)
        require(mapped["objective_view"]["ticket"] == result["ticket"], "foreign pending ticket")
        result = send(mapped["collect_command"])
    require_review(result)
    ticket = result["ticket"]
    with broker.host.locked(broker.root) as (_, folder):
        row = broker.host.load(folder / ("attempt-" + ticket + ".json"))
        session = broker.owned(folder, row)
        broker.host.limits(broker.root)
        require(
            session["active"]
            and broker.run == row["run"]
            and row["phase"] == "returned"
            and row["delegated"]["operation"] == op
            and row["delegated"]["result"] == result["result"]
            and row["receipts"]
            and not Path(row["cancel_file"]).exists(),
            "stale or interrupted ticket",
        )
        require(
            broker.ctx.show(broker.root, auto)["binding"]["artifact"] == view["binding"]["artifact"],
            "artifact changed after review",
        )
        authentic(info["transcript"], native, origin, expected, broker.root)
        text = (
            "Bound independent worker ticket "
            + ticket
            + " returned. Resume this same objective from the fresh "
            "map. Inspect all bound judgments. Only if the original evidence and checks permit, use the "
            "original delivery Gate. Do not start another objective or submit another delegation."
        )
        witness = dict(
            origin=origin,
            operation=op,
            ticket=ticket,
            receipt=row["receipts"][-1],
            text_sha=hashlib.sha256(text.encode()).hexdigest(),
        )
        # This is the point of no resend. If the native handle is lost, reconcile rather than asking again.
        create(out / "return-intent.json", witness)
    turn = driver.dispatch(text, model, effort="medium", operation=op)
    link = {
        **origin,
        "from": origin["turn"],
        "to": turn,
        "reason": "worker-returned",
        "ticket": ticket,
        "operation_id": op,
    }
    create(out / "return-link.json", link)
    current = driver.observe(turn)
    create(out / "continuation.json", current)
    authentic(info["transcript"], native, origin, expected + [(turn, witness["text_sha"])], broker.root)
    evidence = continuation(origin, [link], current, {op: read(out / "return-link.json")})
    require(
        usage_models(info["transcript"], info["thread"], turn, broker.root) == [model],
        "unattributed continuation",
    )
    create(out / "verified-return.json", evidence)
    return current
