"""Optional native submission to an enrolled continuous objective. No imports from the development tree."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing

CONTROL = {
    "stop this campaign": "stopped",
    "停止这项持续委托": "stopped",
    "停止持续委托": "stopped",
    "pause this campaign": "paused",
    "暂停这项持续委托": "paused",
    "resume this campaign": "running",
    "恢复这项持续委托": "running",
}


def key(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def address(home, project):
    return home / "bindings" / key(str(project))


def directory(backend):
    if selected := os.environ.get("GOAL_AUTONOMY_HOME"):
        return Path(selected)
    config = (
        Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        if backend == "claude"
        else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    )
    option = config / "goal-loop-campaigns.json"
    if not option.exists():
        return None
    if option.is_symlink() or not option.is_file():
        raise ValueError("invalid campaign profile")
    value = json.loads(option.read_bytes())
    if value.get("version") != 1:
        raise ValueError("unknown campaign profile")
    return Path(value["home"])


def live(root):
    if not (root / "owner.lock").is_file() or (root / "owner.lock").is_symlink():
        return False
    with (root / "owner.lock").open("rb") as descriptor:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def respond(message):
    return dict(decision="block", reason=message, systemMessage=message)


def accept(home, project, entry, request, backend, session, turn, control):
    descriptor = json.loads(entry.read_bytes())
    campaign = descriptor["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", campaign):
        raise ValueError("invalid campaign identity")
    root = home / campaign
    db = root / "history.sqlite"
    for path in (home, entry.parent.parent, entry.parent, entry, root, db):
        if (
            path.resolve(strict=True) != path
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o022
        ):
            raise ValueError("unsafe campaign registration")
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=2)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw, desired = connection.execute("SELECT config,desired FROM campaign").fetchone()
        config = json.loads(raw)
        authority = config["resolved"]["authority"]
        if (
            descriptor["config_sha"] != key(raw)
            or config["id"] != campaign
            or authority["project"] != str(project)
            or backend not in authority["entry_hosts"]
            or entry.stem != config["resolved"]["request_sha"]
        ):
            raise ValueError("campaign scope mismatch")
        submission = key(json.dumps([backend, session, turn or "", key(request)], ensure_ascii=False))
        if control:
            if not connection.execute(
                "SELECT 1 FROM submission WHERE backend=? AND session=? AND action=?",
                (backend, session, "start"),
            ).fetchone():
                return
            action = control
            if desired in ("stopped", "finished") and action != desired:
                raise ValueError("terminal campaign")
        else:
            if config["objective"] != request:
                raise ValueError("objective changed")
            action = "start"
        inserted = connection.execute(
            "INSERT OR IGNORE INTO submission VALUES (?,?,?,?,?,?)",
            (submission, backend, session, turn, action, key(request)),
        ).rowcount
        if inserted:
            target = ("running" if desired == "ready" else desired) if action == "start" else action
            if target != desired:
                connection.execute("UPDATE campaign SET desired=?,revision=revision+1", (target,))
            connection.execute(
                "INSERT INTO event(kind,detail) VALUES (?,?)",
                ("native-" + action, json.dumps(dict(key=submission, backend=backend))),
            )
            desired = target
        connection.commit()
    alive = live(root)
    state = "accepted" if desired == "running" and alive else desired
    extra = (
        " Supervisor offline. Reconcile via resume --id " + campaign + "."
        if not alive and desired == "running"
        else ""
    )
    return respond(
        "Goal Loop campaign " + campaign + " " + state + ". Registration is not delivery. "
        "Use python3 -m devtools.autonomy status --id " + campaign + " or stop --id " + campaign + "." + extra
    )


def route(project, text, backend, session, payload, *, explicit=True):
    """Only an exact pre-enrolled request or uniquely owned control can divert ordinary entry."""
    if (
        not text
        or not session
        or payload.get("agent_id")
        or not project.is_absolute()
        or (project / ".goal").exists()
        or (project / ".goal").is_symlink()
    ):
        return
    control = CONTROL.get(text.strip().casefold())
    if not control and not explicit:
        return
    try:
        home = directory(backend)
        if home is None:
            return
        if not home.is_absolute() or home.is_relative_to(project) or project.is_relative_to(home):
            return
        folder = address(home, project)
        if not folder.exists():
            return
        entries = list(folder.glob("*.json")) if control else [folder / (key(text) + ".json")]
        if control and len(entries) != 1:
            return respond("Select the campaign explicitly with --id.")
        (entry,) = entries
        if not entry.is_file() and not entry.is_symlink():
            return
        turn = payload.get("turn_id") or payload.get("prompt_id")
        if not turn and control:
            # Do not merge later user controls with an earlier request of identical wording.
            turn = os.urandom(16).hex()
        return accept(home, project, entry, text, backend, session, turn, control)
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error) as exc:
        return respond("Campaign registration unavailable. Check status before retrying. " + str(exc))
