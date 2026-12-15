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


def attach(host, root, value, commands, session, rows):
    config = session.get("delegation", {})
    driver = config.get("driver", {})
    entry = value["objective_view"]
    route = entry.get("route", {})
    live = [a for a in rows if a["phase"] not in TERMINAL]
    host.require(len(live) <= 1, "ambiguous delegated tickets")
    if (
        value["paused"]
        or value["expired"]
        or value.get("claim_current")
        or value["iteration_budget"]["exhausted"]
    ):
        return
    auto = ["--auto"] if value["binding"].get("auto") else []
    prefix = [sys.executable, "-I", str(HERE / "goal_context.py")]
    args = [str(root), value["revision"]]
    stale = not driver or owner(session) != driver.get("owner")
    if live:
        ticket = live[0]
        stale |= ticket["delegated"]["owner"] != owner(session)
        if not stale:
            value["collect_command"] = shlex.join(
                prefix + ["collect", *args, ticket["id"] + ":" + ticket["nonce"], *auto]
            )
        reason = "driver-rebind-required" if stale else "wait-for-worker"
        entry.pop("route", None)
        entry.update(ticket=ticket["id"], action="wait")
    elif route.get("disposition") == "wait":
        reason = route["reason"]
    elif route.get("disposition") == "dispatch":
        op = operation(host, value, route["node"]) if driver else None
        previous = next((r for r in rows if r["delegated"]["operation"] == op), None)
        if (
            route["node"] == "implementation"
            and value["next"] == "implement-or-dispatch"
            and not (value.get("loop_feedback") or {}).get("observations")
        ):
            # Applying the first file changes the artifact and thus the
            # operation id. It is not a second implementation opportunity.
            first = [r for r in rows if r["delegated"]["plan"]["node"] == "implementation"]
            if first and any(
                r["phase"] == "returned" and r["delegated"]["result"].get("requires_verification")
                for r in first
            ):
                entry.pop("route", None)
                entry["action"] = "verify"
                value.update(
                    next="verify-worker-result",
                    submissions={},
                    execution_route=dict(action="verify", reason_code="worker-returned"),
                )
                for key in set(commands) - {"verify", "status"}:
                    commands.pop(key, None)
                    value["actions"].pop(key, None)
                return
            if first:
                previous = first[-1]
        if previous:
            entry["last_delegation"] = previous["delegated"].get("result")
            reason = "inspect-worker-result"
        elif not driver:
            reason = "driver-required"
        elif stale or route["node"] not in driver["nodes"]:
            reason = "driver-rebind-required" if stale else "route-unavailable"
        else:
            value["delegate_command"] = shlex.join(prefix + ["delegate", *args, *auto])
            reason = "delegate"
    else:
        return
    # Only the current command is actionable. Do not leave a second path via
    # the non-brief map, an old submit, or a bare "verify current" command.
    commands.clear()
    for key in (
        "next_command",
        "verify_current",
        "author_contract",
        "close_input",
        "instruction",
        "execution",
        "loop_feedback",
        "improvement",
        "review",
        "controller",
        "session_end",
        "settle_command",
        "implementation",
        "execution_input",
        "begin_wave",
    ):
        value.pop(key, None)
    value.update(
        next=reason,
        actions={},
        submissions={},
        execution_route=dict(
            action="dispatch" if reason == "delegate" else "wait",
            reason_code=reason,
            target=entry.get("ticket"),
        ),
    )
    if reason != "delegate":
        entry["action"] = "wait"
        if route:
            route.update(disposition="wait", reason=reason)


def reserve(host, root, folder, session, view, limits):
    route = view["objective_view"]["route"]
    identity, nonce = uuid.uuid4().hex, uuid.uuid4().hex
    op = operation(host, view, route["node"])
    current = [r for r in host.attempts(folder) if r["run"] == session["run"]]
    host.require(
        all(r["phase"] in TERMINAL and r.get("delegated", {}).get("operation") != op for r in current),
        "live or duplicate operation",
    )
    deadline, cap, budget = limits
    delegation = dict(
        status="reserved",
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
        if current.get("collect_command") and current["objective_view"].get("ticket") == result["ticket"]:
            result.update(
                collect_command=current["collect_command"],
                instruction="Run collect_command once to subscribe to this ticket. Do not poll or edit.",
            )
    elif result.get("status") == "returned" and result.get("result", {}).get("requires_verification"):
        current = context.show(root, auto)
        if current.get("next") == "verify-worker-result" and current.get("verify_current"):
            result.update(
                verify_current=current["verify_current"],
                instruction="The worker file is staged. Run verify_current before deciding what remains.",
            )
    return result
