"""Bound handoff for an explicitly attached driver. No model or subprocess launch here."""

import json
import os
from pathlib import Path
import shlex
import socket
import stat
import sys
import uuid

HERE = Path(__file__).resolve().parent
TERMINAL = ("returned", "cancelled", "failed")


def owner(session):
    return session.get("binding_id") or "/".join(session[k] for k in ("backend", "session", "run"))


def tickets(host, root, session):
    return [
        a
        for a in host.attempts(root / ".goal/evidence/host")
        if a.get("delegated") and a["run"] == session["run"]
    ]


def bind(host, root, binding, session):
    # A new terminal or pending ticket invalidates the old command, even if
    # nothing in the product changed. The pre-ticket basis fences adoption.
    rows = tickets(host, root, session)
    # Keep all receipts in the map revision. A passive Stop on this exact
    # controller does not change the business decision behind a live ticket.
    # Block, SessionEnd, new owner and all artifact/control changes still fence it.
    own = {"evidence/host/attempt-" + a["id"] + ".json" for a in rows}
    for key in binding["execution"]["host"]:
        if key.startswith("evidence/host/event-"):
            event = host.load(root / ".goal" / key)
            if (
                event.get("event") == "Stop"
                and event.get("decision") == "allow"
                and event.get("agent_id") is None
                and key == "evidence/host/event-" + event["receipt_sha256"] + ".json"
                and all(event.get(k) == session.get(k) for k in ("session", "backend", "binding_id"))
            ):
                own.add(key)
    host_files = {k: v for k, v in binding["execution"]["host"].items() if k not in own}
    stable = dict(binding, execution=dict(binding["execution"], host=host_files))
    stable.pop("auto", None)
    basis = host.store._hash(host.store._encode(stable))
    binding["delegated"] = dict(
        basis=basis, tickets=[[r["id"], r["phase"], r["outcome"], r["receipts"]] for r in rows]
    )
    return rows


def operation(host, value, node):
    b = value["binding"]
    return host.store._hash(host.store._encode([b["verification_scope"], b["delegated"]["basis"], node]))


def availability(host, value, session, rows):
    """Report capabilities and the ledger facts. Only the controller selects a step."""
    model = value["objective_view"].get("route", {})
    driver = session.get("delegation", {}).get("driver", {})
    node = model.get("node")
    live = [row for row in rows if row["phase"] not in TERMINAL]
    host.require(len(live) <= 1, "ambiguous delegated tickets")
    bound = bool(driver and owner(session) == driver.get("owner"))
    facts = dict(model=model, driver=bool(driver), bound=bound, capable=node in driver.get("nodes", ()))
    if live:
        ticket = live[0]
        d = ticket["delegated"]
        facts.update(bound=bound and d["owner"] == owner(session),
                     live=dict(id=ticket["id"], nonce=ticket["nonce"], target=d.get("target"), decision_id=d.get("decision_id")))
    elif node and driver:
        op = operation(host, value, node)
        rows = [r for r in rows if r.get("cancellation_basis") != "delegation-never-dispatched"]
        previous = next((r for r in rows if r["delegated"]["operation"] == op), None)
        if node == "implementation" and not (value.get("loop_feedback") or {}).get("observations"):
            first = [r for r in rows if r["delegated"]["plan"]["node"] == node]
            facts["returned_unchecked"] = any(
                r["phase"] == "returned" and r["delegated"]["result"].get("requires_verification") for r in first
            )
            if first:
                previous = first[-1]
        if previous:
            facts.update(duplicate=True, previous_result=previous["delegated"].get("result"))
    return facts


def attach(feedback, root, value, commands, availability):
    """Render a constrained step without modifying the selected obligation or intent."""
    decision = value["execution_route"]
    reason = decision["reason_code"]
    entry = value["objective_view"]
    entry.update(action=decision["action"], target=decision["target"])
    if decision.get("ticket"):
        entry.update(ticket=decision["ticket"])
        entry.pop("route", None)
    if availability.get("duplicate"):
        entry["last_delegation"] = availability.get("previous_result")
    if reason == "worker-returned":
        entry.pop("route", None)
        value.update(next="verify-worker-result", submissions={})
        if progress := value.get("loop_feedback"):
            progress.update(execution_route=decision, action=decision["action"])
            progress.pop("instruction", None)
        for key in set(commands) - {"verify", "status"}:
            commands.pop(key, None)
            value["actions"].pop(key, None)
        return
    auto = ["--auto"] if value["binding"].get("auto") else []
    prefix = [sys.executable, "-I", str(HERE / "goal_context.py")]
    args = [str(root), value["revision"]]
    if feedback.projected(value, "collect"):
        live = availability["live"]
        value["collect_command"] = shlex.join(prefix + ["collect", *args, live["id"] + ":" + live["nonce"], *auto])
    elif feedback.projected(value, "delegate"):
        value["delegate_command"] = shlex.join(prefix + ["delegate", *args, *auto])
    elif entry.get("route"):
        entry["route"].update(disposition="wait", reason=reason)
    commands.clear()
    for key in ("next_command", "verify_current", "author_contract", "close_input", "instruction", "execution",
                "loop_feedback", "improvement", "review", "controller", "session_end", "settle_command",
                "implementation", "execution_input", "begin_wave"):
        value.pop(key, None)
    value.update(next=reason, actions={}, submissions={})


def reserve(host, root, folder, session, view, limits):
    route = view["objective_view"]["route"]
    plan = view["execution_route"]
    feedback = host.module("goal_feedback")
    host.require(feedback.projected(view, "delegate") and plan.get("model_plan") == feedback.decision_digest(route)
                 and plan["target"] == view["objective_view"]["target"], "invalid delegation decision")
    identity, nonce = uuid.uuid4().hex, uuid.uuid4().hex
    op = operation(host, view, route["node"])
    current = [r for r in host.attempts(folder) if r["run"] == session["run"]]
    host.require(
        all(r["phase"] in TERMINAL and (r.get("delegated", {}).get("operation") != op
            or r.get("cancellation_basis") == "delegation-never-dispatched") for r in current),
        "live or duplicate operation",
    )
    deadline, cap, budget = limits
    delegation = dict(
        status="reserved",
        target=plan["target"],
        decision_id=plan["decision_id"],
        effect_id=plan["steps"][0]["effect_id"],
        intent=plan["intent"],
        operation=op,
        owner=owner(session),
        revision=view["revision"],
        basis=view["binding"]["delegated"]["basis"],
        plan=route,
        auto=view["binding"]["auto"],
    )
    span = host.trace.Trace(
        root,
        "executor",
        "external-" + route["node"],
        ["delegate", identity],
        host=host.host_fields(session, "reserved", files=[], input_sha256=op),
    )
    row = dict(
        version=1,
        id=identity,
        nonce=nonce,
        project=str(root),
        wave=None,
        task=None,
        files=[],
        backend=session["backend"],
        session=session["session"],
        run=session["run"],
        call_id=None,
        agent_id=None,
        parent_agent_id=None,
        phase="delegated",
        outcome="running",
        ready=None,
        receipts=[],
        boot=host.budget.boot_identity(),
        before_sha256=None,
        after_sha256=None,
        deadline_epoch=deadline,
        deadline_monotonic=cap,
        budget_identity=budget,
        trace=span.identity,
        delegated=delegation,
        cancel_file=str(folder / ("cancel-" + identity + "-" + nonce)),
    )
    host.save(folder / ("attempt-" + identity + ".json"), row)
    return identity + ":" + nonce


def exchange(address, action, ticket):
    channel = Path(address)
    info = channel.lstat()
    if (
        not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or channel.resolve() != channel
    ):
        raise ValueError("untrusted delegation channel")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.connect(str(channel))
        stream.sendall(json.dumps(dict(action=action, ticket=ticket)).encode() + b"\n")
        with stream.makefile("rb") as incoming:
            result = json.loads(incoming.readline(131072))
    if result.get("ticket") != ticket.split(":")[0] or "error" in result:
        raise ValueError(result.get("error", "invalid driver response"))
    return result


def invoke(context, project, action, revision, ticket, auto):
    host = context.controller_host()
    with host.locked(project) as (root, folder):
        session = host.active(folder, root)
        host.require(session.get("delegation"), "no driver attached")
        driver = session["delegation"]["driver"]
        host.require(owner(session) == driver["owner"], "driver binding changed")
        limits = host.limits(root, with_identity=True)
        with context.access(root, write=True, verify=False) as (_, state, fd):
            view, _ = context.compile_view(root, state, fd, auto)
            context.require_current_action(root, view, revision, action)
            host.require(context.feedback.projected(view, action), "unavailable delegation step")
            if action == "delegate":
                host.require(not ticket and view.get("delegate_command"), "not a dispatchable decision")
                ticket = reserve(host, root, folder, session, view, limits)
            else:
                host.require(view.get("collect_command"), "no worker to collect")
                _, row = host.get(folder, ticket, external=True)
                host.require(
                    row.get("delegated")
                    and row["phase"] == "delegated"
                    and row["id"] == view["objective_view"]["ticket"],
                    "wrong delegated ticket",
                )
    result = exchange(driver["address"], action, ticket)
    if result.get("status") == "pending":
        current = context.show(root, auto)
        if (context.feedback.projected(current, "collect") and current.get("collect_command")
                and current["objective_view"].get("ticket") == result["ticket"]):
            result.update(
                collect_command=current["collect_command"],
                instruction="Run collect_command once to subscribe to this ticket. Do not poll or edit.",
            )
    elif result.get("status") == "returned" and result.get("result", {}).get("requires_verification"):
        current = context.show(root, auto)
        if (context.feedback.selected(current, "verify") and current["execution_route"]["reason_code"] == "worker-returned"
                and current.get("verify_current")):
            result.update(
                verify_current=current["verify_current"],
                instruction="The worker file is staged. Run verify_current before deciding what remains.",
            )
    return result
