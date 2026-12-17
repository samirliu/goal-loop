"""Isolated build store. Never run a candidate's installer in the supervisor."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.goal_model_route import digest

from .artifacts import publish, tree
from .hosts import ROOT


def package_binding(folder):
    """Read identities from both actual payloads, without importing either one."""
    from .candidate import identity

    packages = {"cc-haha": folder / "cc-haha", "codex": folder / "market/plugins/goal-loop"}
    hashes = {key: tree(path) for key, path in packages.items()}
    engine = identity(packages["cc-haha"])
    if identity(packages["codex"] / "runtime") != engine:
        raise ValueError("host engine mismatch")
    adapters = {
        key: digest([tree(package / name) for name in ("hooks", "skills")])
        for key, package in packages.items()
    }
    return dict(package_sha=hashes, engine_sha=engine, adapter_sha=adapters)


def stage(root, route_sha):
    """Package the trusted checkout only. Candidates need an isolated build worker."""
    return _stage(root, route_sha, ROOT)


def _stage(root, route_sha, source):
    """Internal. Only the owner may supply a previously verified source snapshot."""
    root = Path(root)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        payload = Path(tmp)
        for command, destination in [
            ("scripts/goal_install.py", "cc-haha"),
            ("adapters/codex/build.py", "market"),
        ]:
            args = [sys.executable, "-BI", str(source / command)]
            if destination == "cc-haha":
                args.append("plugin")
            subprocess.run(
                [*args, "--output", payload / destination],
                check=True,
                capture_output=True,
                umask=0o077 if destination == "cc-haha" else 0o022,
            )
        data = dict(package_binding(payload), route_sha=route_sha)
        identity = digest(data)
        dest = root / "builds" / identity
        dest.parent.mkdir(exist_ok=True)
        manifest = payload / "manifest.json"
        manifest.write_text(json.dumps(data, sort_keys=True))
        # The outer manifest used to inherit the caller's umask. Preserve
        # old metadata on replay without changing the stored build or any
        # package mode. Publication still compares the entire tree.
        previous = dest / manifest.name
        mode = (previous.lstat().st_mode & 0o666) if previous.is_file() else 0o600
        manifest.chmod(mode)
        publish(payload, dest, tree(payload))
        return identity


def verify(root, identity):
    if (
        not isinstance(identity, str)
        or len(identity) != 64
        or not all(c in "0123456789abcdef" for c in identity)
    ):
        raise ValueError("invalid version")
    folder = root / "builds" / identity
    tree(folder)
    manifest = json.loads((folder / "manifest.json").read_bytes())
    if digest(manifest) != identity:
        raise ValueError("build mismatch")
    expected = package_binding(folder)
    if "engine_sha" not in manifest and "adapter_sha" not in manifest:
        # Existing isolated registries keep their read-only legacy identity.
        expected = {"package_sha": expected["package_sha"]}
    if any(manifest.get(k) != v for k, v in expected.items()):
        raise ValueError("build mismatch")
    return manifest


class Versions:
    """Registry of local trial versions; activation alone cannot prove actual use."""

    def __init__(self, state):
        self.state = state
        state.db.execute("""CREATE TABLE IF NOT EXISTS activation(
            id INTEGER PRIMARY KEY, version TEXT, parent INTEGER, healthy INTEGER, evidence TEXT)""")

    def current(self):
        return self.state.db.execute("SELECT * FROM activation ORDER BY id DESC LIMIT 1").fetchone()

    def switch(self, version, parent, evidence, *, restore=False):
        if self.state.config.get("mode") == "recursive":
            raise ValueError("recursive trials require an independently evaluated transition")
        return self._switch(version, parent, evidence, restore=restore)

    def _switch(self, version, parent, evidence, *, restore=False):
        verify(self.state.root, version)
        with self.state.transaction():
            self.state.guard()
            active = self.current()
            if (active and active["id"]) != parent:
                raise ValueError("stale parent")
            if restore:
                cursor = active
                while cursor and cursor["parent"]:
                    cursor = self.state.db.execute(
                        "SELECT * FROM activation WHERE id=?", (cursor["parent"],)
                    ).fetchone()
                    if cursor["version"] == version and cursor["healthy"]:
                        break
                else:
                    raise ValueError("no healthy ancestor")
                self.state.db.execute("UPDATE activation SET healthy=0 WHERE id=?", (parent,))
                parent = cursor["id"]
            elif active and (not active["healthy"] or active["version"] == version):
                raise ValueError("observe current version first")
            if not evidence:
                raise ValueError("missing independent decision")
            self.state.db.execute(
                "INSERT INTO activation(version,parent,healthy,evidence) VALUES (?,?,0,?)",
                (version, parent, evidence),
            )
            self.state.record("rollback" if restore else "activate", version)
            return self.current()["id"]

    def observe(self, activation, host, loaded, route_sha, receipt):
        if self.state.config.get("mode") == "recursive":
            raise ValueError("recursive trials require a bound native observation")
        self._observe(activation, host, loaded, route_sha, receipt)

    def _observe(self, activation, host, loaded, route_sha, receipt):
        with self.state.transaction():
            self.state.guard()
            active = self.current()
            if not active or activation != active["id"] or not receipt:
                raise ValueError("unbound observation")
            manifest = verify(self.state.root, active["version"])
            if manifest["route_sha"] != route_sha or tree(loaded) != manifest["package_sha"][host]:
                raise ValueError("wrong active package or route")
            self.state.db.execute("UPDATE activation SET healthy=1 WHERE id=?", (activation,))
            self.state.record("observed", [activation, host, receipt])
