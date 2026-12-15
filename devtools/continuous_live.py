"""Exercise an isolated C commission through the real desktop. Uses two paid batch sessions."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

from devtools import continuous_trials as fixture
from devtools.autonomy.state import State
from devtools.autonomy.hosts import Codex, ROOT
from scripts import goal_campaign

sys.path.insert(0, str(ROOT / "devtools"))
import cc_haha_live_task as cc


def register(demo, config):
    case = demo / "registration"
    (case / "project").mkdir(parents=True)
    fixture.write(case / "task.json", dict(objective=config["objective"], checks=[], files=[]))
    (case / "grade.py").write_text("raise SystemExit(1)\n")
    out = demo / "entry"
    out.mkdir()
    registration = cc.stage(
        case,
        out,
        cc.trial_route.profile(),
        Path("/Applications/Claude Code Haha.app"),
        config["model"],
        ordinary=True,
    )
    project = demo / "station"
    turn = cc.ev.read(out / "turn-request.json")
    cc.ev.save(out / "turn-request.json", dict(turn, cwd=str(project)))
    profile = registration[1]
    cc.ev.save(profile / "goal-loop-campaigns.json", dict(version=1, home=str(demo / "control")))
    sid = cc.run_turn(case, out, (project, *registration[1:]))
    if (project / ".goal").exists():
        raise ValueError("native submission initialized an ordinary run")
    return sid


def bridge_control(driver, project, text):
    """Command-first bridge, with a live thread identity. Never simulate a native hook."""
    session = driver.call("thread/read", threadId=driver.thread, includeTurns=False)["thread"]
    if session["id"] != driver.thread or Path(session["cwd"]).resolve() != project:
        raise ValueError("controller changed")
    result = goal_campaign.route(project, text, "codex", driver.thread, {})
    if not result or result.get("decision") != "block" or (project / ".goal").exists():
        raise ValueError("command was not consumed by the enrolled campaign")
    return result["reason"]


def exercise(demo, *, stop_in_flight=False, codex_profile=None):
    os.umask(0o077)
    config = fixture.prepare(demo)
    home = demo / "control"
    root = home / config["id"]
    os.environ["GOAL_AUTONOMY_HOME"] = str(home)
    command = [sys.executable, "-B", "-m", "devtools.autonomy"]
    log = (demo / "service.log").open("x")
    owner = subprocess.Popen(
        command + ["enroll", "--config", str(demo / "campaign.json"), "--foreground"], stdout=log, stderr=log
    )
    state = bridge = None

    def stop():
        if bridge is None:
            subprocess.run(command + ["stop", "--id", config["id"]], stdout=log, stderr=log, check=True)
        elif "stopped" not in bridge_control(bridge, demo / "station", "stop this campaign"):
            raise ValueError("no controller stop receipt")

    def wait_for(check):
        while not check():
            if owner.poll() is not None:
                raise ValueError("supervisor ended before observation")
            if state and state.current()["desired"] != "running":
                raise ValueError("campaign blocked " + str(state.status().get("blocked")))
            time.sleep(0.4)

    try:
        wait_for(lambda: goal_campaign.live(root))
        if codex_profile:
            profile = codex_profile.resolve(strict=True)
            if profile == Path.home() / ".codex" or not profile.is_dir() or profile.is_relative_to(demo):
                raise ValueError("use an isolated Codex test profile")
            bridge = Codex(
                demo / "station",
                demo / "control-events.jsonl",
                env=dict(os.environ, CODEX_HOME=str(profile)),
                stderr=log,
            )
            if bridge.probe()["data"][0]["hooks"]:
                raise ValueError("an explicit bridge needs a hook-free test profile")
            info = bridge.start("gpt-6.3-astra", persistent=True)
            sid = info["thread"]
            reason = bridge_control(bridge, demo / "station", config["objective"])
            if "accepted" not in reason:
                raise ValueError("no accepted registration")
            fixture.write(
                demo / "control-entry.json",
                dict(
                    entry="bridge",
                    thread=sid,
                    build=config["build"],
                    objective_sha=goal_campaign.key(config["objective"]),
                    native_hooks=False,
                ),
            )
        else:
            sid = register(demo, config)
        state = State(root)
        receipt = state.db.execute("SELECT * FROM submission").fetchone()
        if (
            not receipt
            or receipt["session"] != sid
            or state.current()["desired"] != "running"
            or receipt["backend"] != ("codex" if bridge else "claude")
        ):
            raise ValueError("missing campaign admission")
        print("registered", sid, flush=True)
        assert not state.status()["operations"]
        first = fixture.send(demo, "north")
        duplicate = fixture.send(demo, "north", second=True)
        if stop_in_flight:
            wait_for(lambda: len(state.status()["operations"]) == 1)
            op = state.status()["operations"][0]["id"]
            path = root / "work" / op[:16]
            wait_for(
                lambda: any(
                    r["direction"] == "sent" and r["event"]["type"] == "user_message"
                    for r in cc.journal(path / "native-ws.jsonl")
                )
            )
            stop()
            owner.wait(timeout=30)
            status = state.status(history=True)
            (canceled,) = status["operations"]
            assert status["desired"] == "stopped" and not status["unsettled"]
            assert canceled["receipt"]["state"] == "cancelled" and canceled["receipt"]["operation"] == op
            assert not list((demo / "station/archive").iterdir()) and status["metrics"]["Q"] == 0
            assert sum(h["kind"] == "sending" for h in status["history"]) == 1
            fixture.write(demo / "result.json", status)
            print("active native worker stopped and reconciled; no publication")
            return

        def terminal(batch):
            rows = state.status()["operations"]
            for row in rows:
                if row["trigger"] == "news/" + batch + "/v1":
                    if row["state"] == "failed":
                        raise ValueError("host or independent failure for " + batch)
                    return row["state"] == "fulfilled"
            return False

        wait_for(lambda: terminal("north"))
        assert len(state.status()["operations"]) == 1
        print("north published once", flush=True)
        first.unlink()
        duplicate.unlink()
        marker = fixture.send(demo, "lake")
        wait_for(lambda: len(state.status()["operations"]) == 2)
        second = state.status()["operations"][-1]["id"]
        path = root / "work" / second[:16]
        wait_for(
            lambda: any(
                r["direction"] == "sent" and r["event"]["type"] == "user_message"
                for r in cc.journal(path / "native-ws.jsonl")
            )
        )
        marker.unlink()
        # Kill only the supervisor started here, never the live native worker.
        owner.kill()
        owner.wait()
        owner = subprocess.Popen(command + ["serve", "--id", config["id"]], stdout=log, stderr=log)
        print("supervisor restarted after native accepted lake, notification removed", flush=True)
        wait_for(lambda: terminal("lake"))
        before = state.status()
        time.sleep(2.2)
        assert before == state.status()
        stop()
        owner.wait(timeout=10)
        fixture.send(demo, "hill")
        subprocess.run(command + ["serve", "--id", config["id"]], stdout=log, stderr=log, check=True)
        status = state.status(history=True)
        rows = status["operations"]
        assert status["desired"] == "stopped" and not status["unsettled"] and len(rows) == 2
        assert (
            len({r["receipt"]["session"] for r in rows})
            == len({r["receipt"]["control_run"] for r in rows})
            == 2
        )
        assert sum(h["kind"] == "sending" for h in status["history"]) == 2
        assert len(list((demo / "station/archive").glob("*/*/index.tsv"))) == 2
        assert status["metrics"]["Z"] == 2
        if bridge:
            assert (
                state.db.execute(
                    "SELECT count(*) FROM submission WHERE session=? AND action='stopped'", (sid,)
                ).fetchone()[0]
                == 1
            )
            assert not any(
                e.get("method") in ("turn/started", "turn/completed")
                for e in cc.journal(demo / "control-events.jsonl")
            )
        fixture.write(demo / "result.json", status)
        print("idle, stop and no hill dispatch verified", status["metrics"])
    finally:
        if state:
            state.db.close()
        if bridge:
            bridge.close()
        if owner.poll() is None:
            subprocess.run(command + ["stop", "--id", config["id"]], stdout=log, stderr=log)
            owner.wait(timeout=30)
        log.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=lambda p: Path(p).resolve())
    parser.add_argument("--stop-in-flight", action="store_true")
    parser.add_argument(
        "--codex-bridge-profile",
        type=Path,
        help="use explicit Codex control. Batch workers still use cc-haha",
    )
    args = parser.parse_args()
    exercise(args.out, stop_in_flight=args.stop_in_flight, codex_profile=args.codex_bridge_profile)
