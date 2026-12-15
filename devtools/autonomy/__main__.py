"""Explicit, opt-in local campaign management."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .state import State
from .supervisor import ROOT, read, run, validate, fingerprint
from . import continuous
from scripts import goal_campaign


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    attach = sub.add_parser("attach", help="serve one registered worker channel in the foreground")
    attach.add_argument("--config", type=Path, required=True)
    for action in ("start", "enroll", "status", "history", "pause", "resume", "stop", "rollback", "serve"):
        cmd = sub.add_parser(action)
        if action in ("start", "enroll"):
            cmd.add_argument("--config", type=Path, required=True)
            cmd.add_argument(
                "--foreground", action="store_true", help="keep the supervisor attached to this process"
            )
        else:
            cmd.add_argument("--id", required=True)
        if action == "rollback":
            cmd.add_argument("--to", required=True)
        cmd.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.action == "attach":
        from .attach import foreground

        return foreground(args.config)
    config = validate(read(args.config)) if args.action in ("start", "enroll") else None
    if args.action == "enroll" and config["schema_version"] != 2:
        parser.error("only approved v2 sources accept native registration")
    if config and config["schema_version"] == 2 and config["build"] != fingerprint():
        parser.error("unauthorized engine version")
    key = config["id"] if config else args.id
    if not re.fullmatch("[a-zA-Z0-9_-]{1,96}", key):
        parser.error("invalid campaign ID")
    root = (
        Path(os.environ.get("GOAL_AUTONOMY_HOME", Path.home() / ".local/share/goal-loop/autonomy")).resolve()
        / key
    )
    if root.is_symlink() or root.is_relative_to(ROOT):
        parser.error("unsafe control path")
    if args.action == "serve":
        return run(root)
    if config:
        (root / "work").mkdir(mode=0o700, parents=True, exist_ok=True)
    elif not (root / "history.sqlite").is_file():
        parser.error("unknown campaign")
    state = State(root, config, enrolled=args.action == "enroll")
    if args.action == "enroll":
        spec = config["resolved"]
        folder = goal_campaign.address(continuous.home(), Path(spec["authority"]["project"]))
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        continuous.private(folder)
        entry = folder / (spec["request_sha"] + ".json")
        value = dict(id=key, config_sha=goal_campaign.key(state.current()["config"]))
        if entry.exists():
            if continuous.file(entry) != value:
                parser.error("conflicting project enrollment")
        else:
            with entry.open("x") as stream:
                json.dump(value, stream)
    if args.action == "start" and state.current()["desired"] == "ready":
        with state.transaction():
            if state.db.execute(
                "UPDATE campaign SET desired='running',revision=revision+1 WHERE desired='ready'"
            ).rowcount:
                state.record("start", key)
    if args.action == "rollback":
        if not state.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activation'"
        ).fetchone():
            parser.error("unsupported for file-only campaigns")
        import fcntl

        from .versions import Versions

        with (root / "owner.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state.acquire()
            registry = Versions(state)
            if not registry.current():
                parser.error("no selected version")
            registry.switch(args.to, registry.current()["id"], "operator-request", restore=True)
    if args.action in ("pause", "resume", "stop"):
        state.control(args.action)
    if (
        args.action in ("stop", "pause", "status", "history")
        and state.current()["desired"] in ("stopped", "paused")
        and state.status()["unsettled"]
    ):
        run(root, receipts_only=True)
    foreground = getattr(args, "foreground", False)
    if (
        not foreground
        and args.action in ("start", "resume", "enroll")
        and state.current()["desired"] in ("running", "ready")
        and not goal_campaign.live(root)
    ):
        with (root / "service.log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-B", "-m", "devtools.autonomy", "serve", "--id", key],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
    print(
        json.dumps(
            dict(id=key, control=str(root), **state.status(args.action == "history")), ensure_ascii=False
        ),
        flush=True,
    )
    state.db.close()
    if foreground:
        run(root)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(str(error))
