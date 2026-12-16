"""External evaluation of a scoped, immutable patch. No activation or installation."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.goal_model_route import digest
from .artifacts import copy_sources, development_digest, tree
from .continuous import sha
from .engineering import counterexample, create, difference, replay_args, tests_passed
from .supervisor import read


def identity(root):
    root = root.resolve(strict=True)
    file = root / "assets/install-files.json"
    if file.resolve() != file:
        raise ValueError("redirected inventory")
    inventory = read(file)
    if (
        not isinstance(inventory, list)
        or not inventory
        or len(set(inventory)) != len(inventory)
        or any(
            not isinstance(name, str)
            or Path(name).is_absolute()
            or Path(name).as_posix() != name
            or ".." in Path(name).parts
            or (root / name).resolve() != root / name
            or not (root / name).is_file()
            for name in inventory
        )
    ):
        raise ValueError("invalid install inputs")
    entries = [(name, sha((root / name).read_bytes())) for name in sorted(inventory)]
    return sha(json.dumps(entries, separators=(",", ":")).encode())


def validation_source(parent, trial, plan, guards):
    """The installed fingerprint alone cannot identify the original test driver."""
    if "validation" not in plan and "prerequisites" not in plan:
        # Archive replay only. The verdict explicitly identifies these legacy plans.
        return parent
    frozen = plan["validation"]
    version = development_digest(parent)
    stored = trial / "sources" / version
    if (
        frozen["digest"] != version
        or frozen["guards"] != list(guards)
        or stored.resolve() != stored
        or not stored.is_dir()
        or development_digest(stored) != version
    ):
        raise ValueError("changed evaluation inputs")
    return stored


def isolated(root, work, args):
    """A native process boundary guards the authority, other runs and the user's files."""
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise ValueError("candidate execution needs verified native isolation")
    root = root.resolve(strict=True)
    work = work.resolve(strict=True)
    # Darwin's /bin/bash may create here-documents in cwd. Give each probe
    # its own writable cwd, never any write permission on either source tree.
    sandbox = Path(tempfile.mkdtemp(prefix="isolation-", dir=work))
    home = sandbox / "private-home"
    home.mkdir()
    tmp = sandbox / "tmp"
    tmp.mkdir()
    tools = work / "tools"
    tools.mkdir(exist_ok=True)
    if not (location := shutil.which("gawk")):
        raise ValueError("GNU awk unavailable")
    awk = Path(location).resolve(strict=True)
    if not (tools / "gawk").exists():
        shutil.copy2(awk, tools / "gawk")
    if sha((tools / "gawk").read_bytes()) != sha(awk.read_bytes()):
        raise ValueError("gawk changed")
    env = dict(
        HOME=str(home),
        TMPDIR=str(tmp),
        PYTHONPATH=str(root),
        LANG="en_US.UTF-8",
        LC_ALL="en_US.UTF-8",
        PATH=str(tools) + ":/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        PYTHONDONTWRITEBYTECODE="1",
    )
    paths = lambda items: " ".join("(subpath " + json.dumps(str(p)) + ")" for p in items)
    public = [
        "/System",
        "/Library",
        "/usr",
        "/opt/homebrew",
        "/bin",
        "/sbin",
        "/private/etc",
        "/dev",
        "/private/var/run",
        "/private/var/db/timezone",
    ]
    policy = (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        "(deny file-read* "
        + paths(
            [
                "/Users",
                "/Volumes",
                "/private/tmp",
                "/private/var/folders",
                work,
                root.parent,
            ]
        )
        + ")"
        "(allow file-read-metadata "
        + "".join(
            "(literal " + json.dumps(str(path)) + ")" for path in {*root.parents, *home.parents, *tmp.parents}
        )
        + ")"
        "(allow file-read* " + paths([root, home, tmp, tools, *public]) + ")"
        "(allow file-write* " + paths([tmp, home]) + ' (literal "/dev/null"))'
    )
    command = [arg.replace("{private-tmp}", str(tmp)) for arg in args]
    return subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", policy, sys.executable, "-B", *command],
        cwd=tmp,
        env=env,
        capture_output=True,
        text=True,
    )


def preflight(root, work):
    sentinel = work / "private-sentinel"
    sentinel.write_text("not part of the case")
    probe = (
        "from pathlib import Path\nimport sys, tempfile, socket\n"
        "assert Path(sys.argv[2]).read_bytes()\n"
        'with tempfile.TemporaryFile() as f: f.write(b"ok")\n'
        "for operation in (lambda: Path(sys.argv[1]).read_bytes(), "
        'lambda: Path(sys.argv[1]).open("ab"), lambda: Path(sys.argv[2]).open("ab"), '
        'lambda: socket.socket().bind(("127.0.0.1",0))):\n'
        " try: operation()\n except PermissionError: continue\n"
        ' raise SystemExit("scope escape")'
    )
    check = isolated(
        root,
        work,
        ["-I", "-c", probe, str(sentinel), str(root / "scripts/goal_host.py")],
    )
    if check.returncode:
        raise ValueError("isolation not verified " + check.stderr[-300:])


def development_inputs(parent, trial, guards):
    """Check original authority and delivery even when resuming from a cached replay."""
    plan = read(trial / "freeze.json")
    result = read(trial / "decision.json")
    evidence = read(trial / "opportunities.json")
    if (
        result["parent"] != identity(parent)
        or plan["parent"] != result["parent"]
        or digest(plan) != result["frozen"]
        or result["activated"]
        or plan["opportunities"] != digest(evidence)
        or "episodes" in plan and plan["episodes"] != digest(read(trial / "episodes.json"))
        or not guards
        or tree(trial / "development") != plan["source_manifest"]
    ):
        raise ValueError("invalid or changed parent, authority or grader")
    if not result["qualified"]:
        return plan, result, None
    (test,) = {
        r["test"] for r in evidence["observations"] if r["reproduced"] and r["criterion"] == plan["criterion"]
    }
    target = plan["target"]
    source = parent / target
    original = trial / "development/project" / target
    proposal = trial / "run/project" / target
    raw = trial / "run/result.json"
    if not raw.is_file() or raw.resolve() != raw:
        raise ValueError("missing developer return")
    receipt = read(raw)
    change = trial / "proposal.diff"
    check = plan["check"]
    control = trial / "development/project" / check
    registered = trial / "run/project" / check
    if (
        test != plan["test"]
        or not plan["failure_signal"]
        or target not in read(parent / "assets/install-files.json")
        or receipt["build"] != result["parent"]
        or result["target"] != target
        or source.resolve() != source
        or not source.is_relative_to(parent)
        or proposal.resolve() != proposal
        or not proposal.is_relative_to(trial / "run/project")
        or source.read_bytes() != original.read_bytes()
        or sha(source.read_bytes()) != plan["source"]
        or sha(proposal.read_bytes()) != receipt["files"][target]
        or not change.is_file()
        or change.resolve() != change
        or sha(change.read_bytes()) != result["proposal_sha"]
        or change.read_text() != difference(source, proposal, target)
        or Path(check).name != check
        or registered.resolve() != registered
        or control.read_bytes() != registered.read_bytes()
        or any(
            receipt.get(k) != result.get(k) or not receipt.get(k)
            for k in ("session", "submission", "control_run")
        )
        or receipt.get("user_submissions") != 1
        or receipt.get("extra_interventions") != 0
        or receipt.get("permission_requests") != 0
        or receipt.get("state") != "completed"
        or receipt.get("main_models") != [plan["model"]]
        or receipt.get("trial_route") != plan.get("trial_route")
        or result["after"].get("exit") != 0
        or result["after"].get("input_sha") != receipt["files"][target]
        or not all(
            receipt.get(k) is True
            for k in (
                "qualified",
                "original_gate",
                "native_build_verified",
                "independent_pass",
                "graded_delivery_bytes",
            )
        )
    ):
        raise ValueError("developer evidence unavailable or changed")
    return plan, result, validation_source(parent, trial, plan, guards)


def validate(parent, trial, out, guards):
    """E0/E1 only. No E2/E3 evidence means the parent remains selected."""
    parent = parent.resolve(strict=True)
    trial = trial.resolve(strict=True)
    out = out.resolve()
    if out.is_relative_to(parent) or out.is_relative_to(trial) or trial.is_relative_to(parent):
        raise ValueError("independent workspace required")
    plan, result, archive = development_inputs(parent, trial, guards)
    out.mkdir(parents=True, mode=0o700)
    if archive is None:
        create(
            out / "verdict.json",
            dict(status="retain-parent", activated=False, reason="development not qualified"),
        )
        return
    target, test = plan["target"], plan["test"]
    proposal = trial / "run/project" / target
    fixed = out / "parent"
    copy_sources(archive, fixed, development_digest(archive))
    if identity(fixed) != result["parent"]:
        raise ValueError("copy mismatch")
    candidate = out / "candidate"
    shutil.copytree(fixed, candidate, symlinks=True)
    inventory = tree(fixed)
    if tree(candidate) != inventory:
        raise ValueError("copy mismatch")
    (candidate / target).write_bytes(proposal.read_bytes())
    if test.startswith("action."):
        from . import actions

        if target != actions.TARGET:
            raise ValueError("wrong intervention target")
        actions.verify_scope(fixed, candidate, test.removeprefix("action."))
    version = identity(candidate)
    if version == result["parent"]:
        raise ValueError("unchanged kernel")
    create(
        out / "plan.json",
        dict(
            parent=result["parent"],
            candidate=version,
            source=inventory,
            target=target,
            signature=result["proposal_sha"],
            tests=[test, *guards],
            activation=False,
        ),
    )
    immutable = tree(candidate)
    preflight(candidate, out)
    # Regrade a separate copy with the frozen grader and registered check.
    # No developer-supplied files outside its authorized target enter this copy.
    review = out / "review"
    review.mkdir()
    shutil.copytree(trial / "development/project", review / "project")
    shutil.copyfile(candidate / target, review / "project" / target)
    shutil.copyfile(trial / "development/grade.py", review / "grade.py")
    graded = isolated(review, out, ["-I", str(review / "grade.py"), str(review / "project")])
    (out / "independent.log").write_text(graded.stdout + graded.stderr)
    if graded.returncode:
        raise ValueError("independent protected grade failed")
    proofs = []

    def check(scope, case, args):
        run = isolated(scope, out, args)
        raw = run.stdout + run.stderr
        name = str(len(proofs)) + ".log"
        (out / name).write_text(raw)
        proofs.append(
            dict(
                scope="parent" if scope == fixed else "candidate",
                case=case,
                exit=run.returncode,
                log=name,
                sha=sha(raw.encode()),
            )
        )
        return run.returncode, raw

    old, log = check(fixed, "counterexample", replay_args(test))
    if not counterexample(old, log, plan["failure_signal"]):
        raise ValueError("original failure not reproduced independently: " + log[-250:])
    valid = True
    for case, args in [
        (
            "build",
            [
                "-I",
                str(candidate / "scripts/goal_install.py"),
                "plugin",
                "--output",
                "{private-tmp}/package",
            ],
        ),
        ("counterexample", replay_args(test)),
        ("neighbors", ["-m", "unittest", *guards]),
    ]:
        rc, raw = check(candidate, case, args)
        valid &= (
            rc == 0 if case == "build" else tests_passed(rc, raw, len(guards) if case == "neighbors" else 1)
        )
    if (
        identity(candidate) != version
        or tree(fixed) != inventory
        or tree(candidate) != immutable
        or identity(parent) != result["parent"]
        or validation_source(parent, trial, plan, guards) != archive
    ):
        raise ValueError("mutable candidate or parent")
    verdict = dict(
        parent=result["parent"],
        candidate=version,
        activated=False,
        validation_frozen="validation" in plan,
        E0=proofs[1]["exit"] == 0,
        E1=valid,
        E2=None,
        E3=None,
        status="retain-parent",
        proofs=proofs,
        reason="new business evidence required" if valid else "failed protected replay",
    )
    create(out / "verdict.json", verdict)
    return verdict
