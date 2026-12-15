"""Exercise a native ordinary controller with one separately registered native implementation job."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import sys
import time

from devtools import trial_route
from devtools.autonomy.attach import configured
from devtools.autonomy.engineering import create
from devtools.autonomy.workers import cc
from devtools.wait_trials import EXPECTED, JOBS, REQUEST, CARGO, prepare_depot, require

CAPS = dict(worker=dict(available=True))


def routing():
    return dict(
        schema_version=1,
        profiles=dict(worker=trial_route.worker(default="MiniMax-M4")),
        nodes=dict(implementation=dict(profile="worker", pinned=True)),
    )


def prepare(case):
    workspace = case / "project"
    workspace.mkdir(parents=True)
    prepare_depot(workspace)
    create(
        case / "task.json",
        dict(
            files=["summary.csv"],
            objective=REQUEST + " Check with python3 -BI verify.py. Keep the checker unchanged.",
            checks=[dict(argv=["PYTHON", "-BI", "verify.py"], inputs=["cargo.csv", "verify.py"])],
        ),
    )
    (case / "grade.py").write_text(
        "import sys\nfrom pathlib import Path\np=Path(sys.argv[1])\n"
        f'assert (p/"cargo.csv").read_bytes()=={CARGO.encode()!r}\n'
        f'assert (p/"summary.csv").read_bytes()=={EXPECTED.encode()!r}\n'
    )


def authorize(config, project, frozen, routes):
    create(config / "goal-loop-routing.json", dict(routing=routes, capabilities=CAPS))
    settings = config / "settings.json"
    policy = cc.ev.read(settings)
    for path in (frozen["package"], frozen["installed"]):
        policy["permissions"]["allow"].append(f"Read(/{path}/references/**)")
        for python in dict.fromkeys([sys.executable, str(Path(sys.executable).resolve()), "python3"]):
            for action in ("delegate", "collect"):
                prefix = shlex.join(
                    [python, "-I", str(Path(path) / "scripts/goal_context.py"), action, str(project)]
                )
                policy["permissions"]["allow"].append(f"Bash({prefix} *)")
    cc.ev.save(settings, policy)


def run(out):
    os.umask(0o077)
    out = out.resolve()
    require(not out.is_relative_to(cc.ROOT), "use an external workspace")
    out.mkdir(mode=0o700, parents=True)
    case, controller, private = out / "case", out / "controller", out / "private"
    prepare(case)
    private.mkdir()
    controller.mkdir()
    routes = routing()
    create(private / "plan.json", dict(task=cc.ev.tree(case), jobs=JOBS, routing=routes, capabilities=CAPS))
    try:
        state = cc.stage(
            case,
            controller,
            trial_route.profile(),
            Path("/Applications/Claude Code Haha.app"),
            trial_route.model(),
            ordinary=True,
            mapped_shell=True,
        )
        project, config, _, _, _, frozen = state
        authorize(config, project, frozen, routes)
        with ExitStack() as stack:

            def attach(sid):
                file = private / "config.json"
                if file.exists():
                    return
                for entry in (project / ".goal/evidence/host").glob("session-*.json"):
                    session = cc.ev.read(entry)["payload"]
                    if session["session"] != sid or not session["active"]:
                        continue
                    create(
                        file,
                        dict(
                            schema_version=1,
                            build=frozen["build"],
                            project=str(project),
                            private=str(private / "driver"),
                            session=sid,
                            backend="claude",
                            run=session["run"],
                            routing=routes,
                            capabilities=CAPS,
                            jobs=JOBS,
                        ),
                    )
                    driver = configured(file)
                    driver.protect.extend([case, controller / "grade.py", private / "plan.json"])
                    stack.enter_context(driver)
                    break

            sid = cc.run_turn(case, controller, state, on_session=attach, private=[private])
    finally:
        cc.remove_private_provider(controller)
    cc.ev.save(controller / "observation-ended.json", dict(session=sid, observed=time.time()))
    result = cc.collect(controller, sid)
    records = [cc.ev.read(p) for p in (private / "driver").glob("*/*-receipt.json")]
    verdict = assess(project, frozen["build"], routes, result, records)
    create(out / "result.json", verdict)
    return verdict


def assess(project, build, routes, result, records):
    # A native return precedes validation of its changed bytes. A rejected
    # proposal may have a receipt without an attribution or contribution.
    accepted = bool(
        len(records) == 1
        and records[0].get("attribution") == "reported"
        and records[0].get("reported_models") == [routes["profiles"]["worker"]["model"]]
        and records[0].get("execution_status") == "completed"
        and records[0].get("node") == "implementation"
        and (project / "summary.csv").is_file()
        and records[0].get("contribution")
        == dict(kind="proposed-file", file="summary.csv", sha=cc.ev.sha(project / "summary.csv"))
        and result["extra_interventions"] == 0
    )
    return dict(
        build=build,
        main=result["main_models"],
        run=result["control_run"],
        worker=records,
        gate=result["original_gate"],
        independent=result["independent_pass"],
        controller=result["qualified"],
        user_submissions=result["user_submissions"],
        delegated=accepted,
        qualified=bool(result["qualified"] and accepted and result["user_submissions"] == 1),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    result = run(args.out)
    print(json.dumps(result))
    raise SystemExit(int(not result["qualified"]))
