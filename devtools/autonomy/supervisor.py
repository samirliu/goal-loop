"""Run preauthorized, immutable business cases outside the development tree."""

import errno
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts.goal_model_route import validate as validate_routes
from scripts.goal_ordinary import forbids_ledger

from .artifacts import tree
from .evaluate import facts
from .hosts import ROOT, cc_command
from .state import State
from . import continuous


def read(path):
    return json.loads(path.read_bytes())


def validate(config):
    if config.get("schema_version") == 2:
        approved = continuous.validate(config)
        if "routing" in approved:
            validate_routes(approved["routing"])
            for name, rule in approved["routing"]["nodes"].items():
                profile = approved["routing"]["profiles"][rule["profile"]]
                field = {"implementation": "model", "independent_review": "review_model"}.get(name)
                if (
                    not field
                    or profile["host"] != "cc-haha"
                    or profile["model"] != approved.get(field)
                    or rule.get("escalate")
                    or rule.get("fallback")
                    or "effort" in profile
                ):
                    raise ValueError("unsupported continuous route")
        return approved
    if config["schema_version"] != 1 or config["mode"] != "continuous" or not config["objective"].strip():
        raise ValueError("invalid campaign")
    if not config.get("authorization_ref") or not config.get("evaluation_ref"):
        raise ValueError("explicit authority and independent evaluation required")
    if forbids_ledger(config["objective"]):
        raise ValueError("read-only objective conflicts with the writable experiment")
    if config["continuation"]["trigger"] not in ("approved-case", "confirmed-batch"):
        raise ValueError("unregistered trigger")
    cap = config["continuation"].get("max_inputs")
    if cap is not None and (type(cap) != int or cap < 1):
        raise ValueError("invalid max_inputs")
    if config["continuation"]["trigger"] == "confirmed-batch":
        inbox = Path(config["continuation"]["inbox"])
        if not inbox.is_absolute() or not inbox.is_dir():
            raise ValueError("absolute inbox required")
    keys = set()
    for case in config["inputs"]:
        if (
            not re.fullmatch("[a-zA-Z0-9_-]{1,96}", case["key"])
            or case["key"] in keys
            or not re.fullmatch("[a-f0-9]{64}", case["sha"])
        ):
            raise ValueError("invalid or duplicate input")
        keys.add(case["key"])
    if not keys or cap and cap > len(keys):
        raise ValueError("insufficient approved inputs")
    if "routing" in config:
        policy = config["routing"]
        validate_routes(policy)
        nodes = policy["nodes"]
        if set(nodes) - {"implementation", "independent_review"}:
            raise ValueError("unsupported driver node")
        for name, rule in nodes.items():
            profile = policy["profiles"][rule["profile"]]
            if (
                profile["host"] != "cc-haha"
                or "effort" in profile
                or "escalate" in rule
                or "fallback" in rule
            ):
                raise ValueError("unsupported cc-haha role")
            field = "model" if name == "implementation" else "review_model"
            if config.get(field, profile["model"]) != profile["model"]:
                raise ValueError("conflicting model selection")
            config[field] = profile["model"]
    if not config.get("model") or not config.get("build") or "limits" in config:
        raise ValueError("unsupported campaign policy")
    return config


def fingerprint():
    return json.loads(
        subprocess.check_output([sys.executable, "-BI", str(ROOT / "scripts/goal_install.py"), "fingerprint"])
    )["sha256"]


def commission(state, op):
    row = state.db.execute("SELECT trigger,input FROM operation WHERE id=?", (op,)).fetchone()
    request = {
        "operation": op,
        "campaign": state.config["id"],
        "objective": state.config["objective"],
        "trigger": row["trigger"],
        "input_sha": row["input"],
        "build": state.config["build"],
    }
    return (
        continuous.commission(state, op, request) if state.config.get("schema_version", 1) == 2 else request
    )


def settle(state, op, output):
    cancelled = output / "cancelled.json"
    if state.config.get("schema_version") == 2 and cancelled.exists():
        receipt = read(cancelled)
        if (
            cancelled.is_symlink()
            or receipt.get("operation") != op
            or state.dispatch_current(op)
            or receipt.get("state") != "cancelled"
            or receipt.get("qualified") is not False
        ):
            raise ValueError("invalid cancellation")
        state.transition(op, "failed", receipt)
        return True
    file = output / "result.json"
    if not file.exists():
        return False
    result = read(file)
    freeze = read(output / "freeze.json")
    if (
        result["session"] != read(output / "session.json")["session"]
        or result["build"] != state.config["build"]
    ):
        raise ValueError("foreign receipt")
    if (
        freeze["build"] != result["build"]
        or freeze["model"] != state.config["model"]
        or freeze.get("review_model") != state.config.get("review_model")
    ):
        raise ValueError("frozen route mismatch")
    request = commission(state, op)
    expected = "/goal-loop-host:goal-loop " + request["objective"]
    if (
        freeze.get("commission") != request
        or freeze.get("prompt_sha256") != hashlib.sha256(expected.encode()).hexdigest()
    ):
        raise ValueError("unbound campaign request")
    qualified = facts(result)["Q"] is True
    if state.config.get("schema_version", 1) == 2:
        # Earlier tickets had only the strict host score. Newly issued
        # tickets cannot fall back to it when a required fact is missing.
        version = continuous.saved(state, op).get("dispatch_version", 1)
        if "delivery_evidence" in result or version >= 2:
            evidence = dict(result.get("delivery_evidence") or {})
            if version >= 3:
                boundary = output / "batch-boundary.json"
                if not boundary.exists():
                    if evidence.get("authorization") is not False:
                        evidence["authorization"] = None
                elif continuous.file(boundary) != continuous.batch_boundary(request):
                    evidence["authorization"] = False
            model = freeze["model"]
            if (
                result.get("requested_model") not in (None, model)
                or result.get("resolved_model") not in (None, model)
                or result.get("observed_models") not in (None, [], [model])
            ):
                evidence["model_constraint"] = False
            elif result.get("resolved_model") is None and evidence.get("model_constraint") is True:
                evidence["model_constraint"] = None
            result["delivery_evidence"] = evidence
            qualified = facts(result)["Z"] is True
        if (
            not result.get("control_run")
            or result.get("user_submissions") != 1
            or freeze.get("shell") != "mapped"
            or result.get("extra_interventions") != 0
        ):
            qualified = False
        with state.transaction():
            if qualified and state.dispatch_current(op):
                result["publication"] = continuous.publish_batch(state, op, output, result)
            elif qualified:
                qualified = False
                desired = state.current()["desired"]
                result["withheld"] = desired if desired != "running" else "control-revision-changed"
            if not qualified:
                result = dict(result, host_qualified=result.get("qualified"), qualified=False)
            state.transition(op, "fulfilled" if qualified else "failed", result)
        return True
    state.transition(op, "fulfilled" if qualified else "failed", result)
    return True


def write_once(path, text):
    """Publish only a complete request or ownership record, without replacing a prior one."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)


def workspace(state, op, *, create=False):
    # Keep command paths short. The full operation ID remains authoritative.
    legacy = state.root / "work" / op
    output = legacy if legacy.exists() else state.root / "work" / op[:16]
    if output.is_symlink():
        raise ValueError("unsafe operation directory")
    binding = output.with_suffix(".owner")
    if output != legacy:
        if binding.is_symlink():
            raise ValueError("unsafe workspace binding")
        if binding.exists():
            if binding.read_text() != op:
                raise ValueError("workspace collision")
        elif output.exists() or not create:
            raise ValueError("unowned operation directory")
        else:
            write_once(binding, op)
    return output


def process(state, case):
    op = state.admit(case["key"], case["sha"])
    row = state.db.execute("SELECT * FROM operation WHERE id=?", (op,)).fetchone()
    output = workspace(state, op, create=row["state"] == "reserved")
    if row["state"] == "reconciling":
        return settle(state, op, output)
    if row["state"] != "reserved":
        return True
    source = Path(case["ref"]).resolve(strict=True)
    campaign = state.config.get("schema_version", 1) == 2
    if campaign:
        snapshot = continuous.saved(state, op)["snapshot"]
        if source != state.root / "snapshots" / snapshot or tree(source) != snapshot:
            raise ValueError("changed batch snapshot")
    elif source.parent != ROOT / "devtools/live_cases" or tree(source) != case["sha"]:
        raise ValueError("unapproved case or changed input")
    if fingerprint() != state.config["build"]:
        raise ValueError("runtime changed")
    validate(state.config)
    request = output.with_suffix(".request.json")
    data = commission(state, op)
    if request.exists():
        if request.is_symlink() or read(request) != data:
            raise ValueError("campaign request conflict")
    else:
        write_once(request, json.dumps(data, ensure_ascii=False))
    command = cc_command(source, output, state.config["model"])
    command += ["--commission", str(request)]
    if campaign:
        command.append("--mapped-shell")
    if state.config.get("review_model"):
        command += ["--review-model", state.config["review_model"]]
    env = dict(os.environ, GOAL_CAMPAIGN_CONTROL=str(state.root))
    with (state.root / (op + ".log")).open("ab") as log:
        state.transition(op, "sending")
        try:
            child = subprocess.Popen(
                command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env
            )
        except OSError as error:
            # Synchronous exec refusals have no external worker. An ambiguous
            # transport failure or crash retains the sending fence for recovery.
            if (
                error.errno in (errno.ENOENT, errno.ENOEXEC, errno.EACCES, errno.E2BIG)
                and not output.exists()
            ):
                state.launch_refused(op, error.errno)
            raise
        try:
            state.transition(op, "in_flight", {"pid": child.pid})
            while child.poll() is None:
                if campaign and not state.dispatch_current(op):
                    # The isolated driver closes its own service and records the outcome.
                    child.wait()
                    break
                if state.current()["desired"] != "running":
                    break
                state.guard()
                time.sleep(0.25)
        finally:
            if child.poll() is None:
                # Let run_turn close its separately grouped native server.
                try:
                    child.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass
                child.wait()
    if settle(state, op, output):
        return True
    state.transition(op, "reconciling")
    return False


def run(root, *, receipts_only=False):
    with (root / "owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = State(root)
        try:
            if receipts_only and state.current()["desired"] == "running":
                return
            state.acquire()
            continuation = state.config["continuation"]
            watch = continuation["trigger"] == "confirmed-batch"
            while True:
                if state.current()["desired"] == "ready" and not receipts_only:
                    time.sleep(0.5)
                    continue
                # Notifications authorize admission once. They are neither
                # leases nor receipts. Resolve issued work before new triggers.
                pending = state.db.execute(
                    "SELECT * FROM operation WHERE state IN ('reconciling','reserved') ORDER BY rowid"
                ).fetchall()
                waiting = False
                for ticket in pending:
                    if ticket["state"] == "reconciling":
                        op = ticket["id"]
                        if not settle(state, op, workspace(state, op)):
                            waiting = True
                if (
                    not receipts_only
                    and state.config.get("schema_version", 1) == 2
                    and state.current()["desired"] == "paused"
                ):
                    time.sleep(0.5)
                    continue
                if receipts_only or state.current()["desired"] != "running":
                    return
                if waiting:
                    time.sleep(1)
                    continue
                for ticket in pending:
                    if ticket["state"] == "reserved":
                        case = continuous.case_for(state, ticket)
                        if not process(state, case):
                            break
                if pending:
                    continue
                if state.config.get("schema_version", 1) == 2:
                    inbox = Path(state.config["resolved"]["inbox"])
                    if not inbox.is_dir() or inbox.resolve() != inbox:
                        raise ValueError("confirmed source unavailable")
                    for marker in sorted(inbox.glob("*.json")):
                        if state.current()["desired"] != "running":
                            return
                        try:
                            op = continuous.admit_event(state, marker)
                        except FileNotFoundError:
                            if marker.exists() or marker.is_symlink():
                                raise
                            continue
                        if (
                            state.db.execute("SELECT state FROM operation WHERE id=?", (op,)).fetchone()[0]
                            == "reserved"
                        ):
                            break
                    else:
                        time.sleep(1)
                    continue
                done = {
                    row[0]
                    for row in state.db.execute(
                        "SELECT trigger FROM operation WHERE state IN ('fulfilled','failed')"
                    )
                }
                for case in state.config["inputs"]:
                    if state.current()["desired"] != "running":
                        return
                    if watch:
                        marker = Path(continuation["inbox"]) / (case["key"] + ".json")
                        if not marker.exists():
                            continue
                        if marker.is_symlink() or read(marker) != {
                            "key": case["key"],
                            "sha": case["sha"],
                        }:
                            raise ValueError("conflicting input confirmation")
                    if case["key"] not in done and not process(state, case):
                        break
                else:
                    if not watch or state.current()["desired"] != "running":
                        return
                    time.sleep(1)
        except Exception as error:
            if state.config.get("schema_version") == 2 and state.current()["desired"] == "running":
                state.control("pause")
            state.record("blocked", str(error))
            raise
        finally:
            state.db.close()
