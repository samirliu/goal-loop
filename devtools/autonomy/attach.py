"""Foreground driver for a specific controller, loaded only by an explicit operator."""

import json
import os
from pathlib import Path
import signal
import threading

from .broker import Broker, read, require
from .supervisor import fingerprint


def configured(path):
    path = path.absolute()
    require(
        path.resolve(strict=True) == path
        and path.is_file()
        and path.stat().st_nlink == 1
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o077,
        "expected a private, owner-only configuration file",
    )
    conf = read(path)
    keys = {
        "schema_version",
        "build",
        "project",
        "private",
        "session",
        "backend",
        "run",
        "routing",
        "capabilities",
        "jobs",
    }
    require(
        isinstance(conf, dict) and set(conf) - {"codex_profile"} == keys and conf["schema_version"] == 1,
        "invalid driver configuration",
    )
    require(
        conf["build"] == fingerprint()
        and conf["backend"] in ("codex", "claude")
        and all(isinstance(conf[k], str) and conf[k].strip() for k in ("run", "session"))
        and isinstance(conf["jobs"], dict)
        and conf["jobs"],
        "unbound driver",
    )
    project, private = Path(conf["project"]), Path(conf["private"])
    require(
        project.resolve(strict=True) == project
        and project.is_dir()
        and private.resolve() == private
        and not path.is_relative_to(project)
        and not path.is_relative_to(private),
        "configuration must be outside project and worker state",
    )
    profile = None
    if "codex_profile" in conf:
        profile = Path(conf["codex_profile"])
        require(
            profile.resolve(strict=True) == profile
            and profile.is_dir()
            and not profile.is_relative_to(project)
            and not profile.is_relative_to(private)
            and profile != Path.home() / ".codex",
            "use a dedicated Codex worker profile",
        )
    return Broker(
        project,
        private,
        conf["session"],
        conf["backend"],
        conf["routing"],
        conf["capabilities"],
        conf["jobs"],
        profile=profile,
        protect=[path],
        expected_run=conf["run"],
    )


def foreground(path):
    stop = threading.Event()

    def finish(*_):
        stop.set()

    previous = {s: signal.signal(s, finish) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        with configured(path) as driver:
            print(
                json.dumps(
                    dict(
                        status="draining" if driver.draining else "attached",
                        run=driver.run,
                        backend=driver.backend,
                        nodes=sorted(driver.jobs),
                    )
                ),
                flush=True,
            )
            if not driver.draining:
                stop.wait()
            if driver.drain_error:
                raise ValueError("reconcile driver state: " + driver.drain_error)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
