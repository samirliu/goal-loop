"""Replay Stop during a native worker delivery. The controller and Stop event are fixtures."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import uuid

from devtools import trial_route
from devtools.autonomy.broker import Broker, require, read
from devtools.autonomy.candidate import identity
from devtools.autonomy.engineering import create
from devtools.autonomy.continuous import sha

REQUEST = (
    "Repair the depot totals in summary.csv from cargo.csv. Sum only accepted pallets by depot. "
    "Use header depot,pallets with LF after every row. Sort by depot code, preserve leading zeroes. "
    "Preserve the input. Automated approval and review are authorized."
)
CARGO = "depot,shipment,status,pallets\n07,11,accepted,11\n02,14,accepted,3\n07,15,void,1\n07,18,accepted,4\n02,19,accepted,8\n"
EXPECTED = "depot,pallets\n02,11\n07,15\n"
JOBS = dict(
    implementation=dict(inputs=["cargo.csv"], write="summary.csv", instruction=REQUEST, must_report=True)
)


def routing():
    return dict(
        schema_version=1,
        profiles=dict(flash=trial_route.worker()),
        nodes=dict(implementation=dict(profile="flash", pinned=True)),
    )


def command(text, expected=0):
    row = subprocess.run(shlex.split(text), text=True, capture_output=True)
    require(row.returncode == expected, "Unexpected command result " + row.stderr[-380:] + row.stdout[-320:])
    return row.stdout


def prepare_depot(workspace):
    (workspace / "cargo.csv").write_text(CARGO)
    (workspace / "summary.csv").write_text("depot,pallets\n02,11\n07,16\n")
    (workspace / "verify.py").write_text(
        "from pathlib import Path\nimport csv\n"
        "totals={}\nfor r in csv.DictReader(open('cargo.csv')):\n"
        " if r['status']=='accepted': totals[r['depot']]=totals.get(r['depot'],0)+int(r['pallets'])\n"
        "expected='depot,pallets\\n'+''.join(k+','+str(v)+'\\n' for k,v in sorted(totals.items()))\n"
        "raise SystemExit(Path('summary.csv').read_bytes()!=expected.encode())\n"
    )


def trial(out, runtime, *, executor=None):
    os.umask(0o077)
    runtime = runtime.resolve(strict=True)
    out = out.resolve()
    require(not out.is_relative_to(runtime), "separate workspace required")
    out.mkdir(mode=0o700, parents=True)
    workspace = out / "project"
    workspace.mkdir()
    session = "repair-" + uuid.uuid4().hex
    build = identity(runtime)
    policy = routing()
    plan = dict(
        build=build,
        request=REQUEST,
        source_sha=sha(CARGO.encode()),
        expected_sha=sha(EXPECTED.encode()),
        metric="redundant Stop advice during pending work",
        guards=[
            "current worker returns",
            "original Gate",
            "original input unchanged",
            "actual current totals",
            "exactly one dispatch",
        ],
        policy=policy,
        jobs=JOBS,
    )
    create(out / "plan.json", plan)
    prepare_depot(workspace)
    driver = Broker(
        workspace,
        out / "driver",
        session,
        "claude",
        policy,
        {"flash": dict(available=True)},
        JOBS,
        runtime=runtime,
        executor=executor,
        protect=[out / "plan.json"],
        precheck=lambda p, n, _: (p / n).read_bytes() == EXPECTED.encode(),
    )
    host = driver.host
    state = workspace / ".goal"

    def view():
        return driver.ctx.show(workspace, True)

    host.begin(workspace, "claude", session, request=REQUEST)
    (state / "goal.md").write_text(
        view()["author_contract"]["template"]
        .replace("<outcome>", REQUEST)
        .replace("<yes/no statement>", "Correct accepted pallet totals, exact order and bytes")
        .replace("<command>", "python3 verify.py")
    )
    task = "T1 summarize | owner=controller | files=summary.csv\n"
    (state / "work-plan.md").write_text("- [ ] " + task)
    command(view()["submissions"]["stamp"]["command"])
    (state / "work-plan.md").write_text("- [x] " + task)
    first = view()
    failed = command(first["actions"]["verify"]["command"], 2)
    close = first["close_input"]["template"]
    close.update(
        checks_pass=0,
        checks_fail=1,
        checks_unverifiable=0,
        progress="yes",
        exit_signal="no",
        adversarial="clear",
        adversarial_note="The initial total for depot 07 wrongly includes one void pallet. " + failed[:130],
    )
    proposal = Path(first["close_input"]["path"])
    proposal.parent.mkdir(exist_ok=True)
    create(proposal, close)
    payload = dict(session_id=session, cwd=str(workspace))
    before = host.hook(
        dict(
            payload,
            hook_event_name="PreToolUse",
            tool_name="Bash",
            tool_input=dict(command=view()["actions"]["close"]["command"]),
        ),
        "claude",
    )
    require(not before, "unexpected blocked close")
    command(view()["actions"]["close"]["command"], 2)
    (state / "work-plan.md").write_text(
        "- [x] " + task + "- [ ] T2 exclude void cargo | owner=controller | files=summary.csv\n"
    )
    with driver:
        current = view()
        require("delegate_command" in current, "no eligible repair: " + current["next"])
        issued = json.loads(command(current["delegate_command"]))
        require(issued["status"] == "pending", "no observed wait")
        waiting = view()
        require(
            waiting["objective_view"]["ticket"] == issued["ticket"]
            and "collect_command" in waiting
            and not waiting["submissions"]
            and not waiting.get("delegate_command"),
            "conflicting actions",
        )
        ticket = issued["ticket"]
        row = host.load(state / "evidence/host" / ("attempt-" + ticket + ".json"))
        require(
            row["phase"] == "delegated" and row["delegated"]["status"] == "sending" and not row["agent_id"],
            "no pending external call",
        )
        response = host.hook(
            dict(payload, hook_event_name="Stop", last_assistant_message="Round booked."), "claude"
        )
        conflict = response.get("decision") == "block" and "Continue the authorized repair" in response.get(
            "reason", ""
        )
        require(not response or conflict, "unclassified Stop decision")
        create(
            out / "stop.json",
            dict(
                response=response,
                conflict=conflict,
                phase=row["phase"],
                ticket=ticket,
                owner=row["delegated"]["owner"],
                operation=row["delegated"]["operation"],
            ),
        )
        print("Stop replay: conflict=", conflict, flush=True)
        receipt = json.loads(command(view()["collect_command"]))
        if receipt["status"] == "failed":
            # Reject a lost worker even if its private proposal is correct.
            records = [read(p) for p in driver.state.glob("*/*-receipt.json")]
            result = dict(
                build=build,
                run=driver.run,
                session=session,
                controller="fixture",
                native_worker=executor is None,
                stop_conflicts=int(conflict),
                worker_dispatches=len(records),
                gate=None,
                independent=False,
                records=records,
                failure=receipt["result"]["reason"],
            )
            create(out / "result.json", result)
            return result
        require(receipt["status"] == "returned", "worker failed: " + str(receipt)[:350])
        (state / "work-plan.md").write_text(
            (state / "work-plan.md").read_text().replace("- [ ] T2", "- [x] T2")
        )
        command(view()["verify_current"])
        current = view()
        require("deliver" in current["submissions"], "delivery requires " + current["next"])
        command(
            current["submissions"]["deliver"]["command"]
            + " --review-note "
            + shlex.quote(
                "Recomputed totals on accepted records. Depot 02 is 11, depot 07 is 15. Source retained."
            )
        )
        gate = driver.ctx.receipt(workspace)["completion_verified"]
        records = [read(p) for p in driver.state.glob("*/*-receipt.json")]
        require(
            len(records) == 1
            and records[0]["attribution"] == "reported"
            and records[0]["operation_id"] == row["delegated"]["operation"],
            "missing or duplicate native execution",
        )
        independent = (workspace / "summary.csv").read_bytes() == EXPECTED.encode() and (
            workspace / "cargo.csv"
        ).read_bytes() == CARGO.encode()
        require(gate and independent and identity(runtime) == build, "protected delivery failed")
        result = dict(
            build=build,
            run=driver.run,
            session=session,
            controller="fixture",
            native_worker=executor is None,
            stop_conflicts=int(conflict),
            worker_dispatches=len(records),
            gate=gate,
            independent=independent,
            records=records,
        )
        create(out / "result.json", result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    print(json.dumps(trial(args.out, args.runtime)))
