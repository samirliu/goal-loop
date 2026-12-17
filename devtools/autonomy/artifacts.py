"""Content identities for isolated workspaces and immutable packages."""

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

from scripts.goal_model_route import digest


def development_files(root):
    """Only the install inventory and the evaluator inputs belong in a trial."""
    inventory = root / "assets/install-files.json"
    if inventory.resolve() != inventory:
        raise ValueError("redirected inventory")
    names = set(json.loads(inventory.read_bytes()))
    names.add("assets/install-files.json")
    for folder in ("adapters", "tests", "devtools"):
        for path in (root / folder).rglob("*"):
            rel = path.relative_to(root)
            if not any(p.startswith(".") or p == "__pycache__" for p in rel.parts) and path.is_file():
                names.add(rel.as_posix())
    for name in sorted(names):
        src = root / name
        if (
            not src.is_relative_to(root)
            or Path(name).is_absolute()
            or src.resolve() != src
            or not src.is_file()
            or src.suffix == ".pyc"
        ):
            raise ValueError("invalid parent file")
        yield name, src


def development_digest(root):
    return digest(
        [
            (name, path.stat().st_mode, hashlib.sha256(path.read_bytes()).hexdigest())
            for name, path in development_files(root)
        ]
    )


def copy_sources(root, target, expected):
    directories = set()
    for name, src in development_files(root):
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        directories.update(p for p in Path(name).parents if p != Path("."))
    # Builders that copy an entire subtree (notably the Codex skills) preserve
    # directory modes. A private trial umask must not change the adapter identity.
    # Keep the top-level trial workspace private.
    for rel in sorted(directories, key=lambda p: -len(p.parts)):
        shutil.copymode(root / rel, target / rel)
    if development_digest(target) != expected:
        raise ValueError("development source changed during copy")


def freeze_sources(root, trial, guards):
    """Preserve the source, owner-side worker, supervisor, and protected tests together."""
    version = development_digest(root)
    copy_sources(root, trial / "sources" / version, version)
    return dict(digest=version, guards=list(guards))


def tree(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected real directory")
    entries = []
    for path in sorted(root.rglob("*")):
        mode = path.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            raise ValueError("unsafe object")
        entries.append(
            (
                path.relative_to(root).as_posix(),
                mode,
                hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(mode) else None,
            )
        )
    return digest(entries)


def snapshot(source, target, expected):
    if tree(source) != expected:
        raise ValueError("source changed")
    shutil.copytree(source, target, symlinks=True)
    if tree(target) != expected:
        raise ValueError("snapshot changed")


def publish(source, destination, expected):
    """Single writer, replay after rename is safe. Never replace a different result."""
    if destination.exists():
        if tree(destination) != expected:
            raise ValueError("publication conflict")
        return
    stage = destination.with_name(".pending-" + expected)
    if not stage.exists():
        snapshot(source, stage, expected)
    if tree(stage) != expected or destination.is_symlink():
        raise ValueError("staging conflict")
    os.rename(stage, destination)
