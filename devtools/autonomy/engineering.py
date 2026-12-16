"""One evidence-driven improvement proposal, using the ordinary plugin as developer.

Each reproducer and scoring program is supplied by the trusted experiment owner.
A development Gate alone cannot authorize activation, promotion or another generation.
"""

from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from scripts.goal_model_route import digest
from devtools import trial_route
from .artifacts import development_digest, freeze_sources, tree
from .continuous import sha
from .evaluate import select
from .hosts import ROOT, cc_command
from .supervisor import fingerprint, read


class UnresolvedCall(ValueError):
    """A previous call has no reliable return. Do not spend another request."""


@dataclass(frozen=True)
class Probe:
    kind: str
    criterion: str
    phase: str
    defect: str
    check: str
    assertion: str
    evidence: tuple
    target: str = ""
    hypothesis: str = ""
    public: Path | None = None
    private: str = ""
    context: tuple = ()
    prerequisites: tuple = ()


def create(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def difference(source, candidate, target):
    return "".join(
        difflib.unified_diff(
            source.read_text().splitlines(True),
            candidate.read_text().splitlines(True),
            "a/" + target,
            "b/" + target,
        )
    )


def replay(project, probe, folder, name):
    """The registered program reads the proposed file as data. It never imports it."""
    program = project / probe.public.name
    if program.is_symlink() or not program.is_file() or program.read_bytes() != probe.public.read_bytes():
        raise ValueError("registered check changed")
    result = subprocess.run([sys.executable, "-BI", str(program)], cwd=project, capture_output=True)
    log = folder / (name + ".log")
    log.write_bytes(result.stdout + result.stderr)
    return dict(
        exit=result.returncode,
        output_sha=sha(log.read_bytes()),
        input_sha=sha((project / probe.target).read_bytes()),
    )


def consumed(archives):
    """Consume only the selected loss and its original evidence, never an entire run."""
    closed = set()
    for folder in archives:
        ledger = read(folder / "opportunities.json")
        decision = read(folder / "decision.json")
        if not ledger["selected"]:
            continue
        # Selection can precede permission to develop. A waiting decision
        # has no frozen development plan and cannot close the selected loss.
        if (
            decision.get("status") == "waiting"
            and decision.get("activated") is False
            and decision.get("parent") == ledger["parent"]
            and "frozen" not in decision
            and not (folder / "freeze.json").exists()
        ):
            continue
        plan = read(folder / "freeze.json")
        if (
            digest(plan) != decision["frozen"]
            or plan.get("opportunities") != digest(ledger)
            or plan["parent"] != ledger["parent"]
            or plan["criterion"] != ledger["selected"][1]
        ):
            raise ValueError("unbound development history")
        for row in ledger["observations"]:
            key = tuple(row[k] for k in ("kind", "criterion", "phase", "condition", "defect"))
            if row["reproduced"] and key == tuple(ledger["selected"]):
                closed.add((key, row["evidence"]))
    return closed


def counterexample(code, output, signal):
    """Never count a signal echoed by the traceback, a skipped test or setup failure."""
    return bool(
        signal
        and code == 1
        and re.search(r"(?m)^Ran 1 test in ", output)
        and output.rstrip().endswith("FAILED (failures=1)")
        and any(line.startswith("AssertionError:") and signal in line for line in output.splitlines())
    )


def tests_passed(code, output, count):
    return (
        code == 0
        and count > 0
        and bool(re.search(rf"(?m)^Ran {count} tests? in ", output))
        and output.rstrip().endswith("\nOK")
    )


def replay_args(name):
    """Dispatch only registered owner code. Observations may supply data, never commands."""
    if name.startswith("action."):
        from .actions import ACTIONS

        condition = name.removeprefix("action.")
        if condition not in ACTIONS:
            raise ValueError("unregistered intervention")
        return ["-m", "devtools.self_cases.action_loss", condition]
    if match := re.fullmatch(r"channel\.(browser|recompute|source)\.([a-z][a-z0-9]{0,14})", name):
        return ["-m", "devtools.self_cases.channel_loss", *match.groups()]
    if not re.fullmatch(r"tests\.test_\w+\.\w+\.test_\w+", name):
        raise ValueError("need a registered local test")
    return ["-m", "unittest", name]


def registered_test(root, name, folder):
    done = subprocess.run(
        [sys.executable, "-B", *replay_args(name)],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    log = folder / (name + ".log")
    log.write_text(done.stdout)
    passed = tests_passed(done.returncode, done.stdout, 1)
    return done, dict(test=name, passed=passed, log_sha=sha(log.read_bytes()))


def measure(root, probe, folder):
    """An assertion failure establishes the reported loss. Harness errors never do."""
    if not probe.assertion:
        raise ValueError("need an explicit failure signal")
    done, result = registered_test(root, probe.check, folder)
    reproduced = counterexample(done.returncode, done.stdout, probe.assertion)
    if not reproduced and not result["passed"]:
        raise ValueError("inconclusive reproducer " + probe.check)
    return dict(reproduced=reproduced, log_sha=result["log_sha"], test=probe.check)


def qualify(probes, folder, build, closed):
    rows = []
    for probe in probes:
        if not probe.evidence:
            continue
        result = measure(ROOT, probe, folder)
        for submission, evidence in dict.fromkeys(probe.evidence):
            rows.append(
                dict(
                    kind=probe.kind,
                    criterion=probe.criterion,
                    phase=probe.phase,
                    condition=build,
                    defect=probe.defect,
                    submission=submission,
                    evidence=evidence,
                    **result,
                )
            )
    # Retain higher priority losses without a write scope for diagnosis.
    # They must not starve a separately authorized repair on every wake-up.
    writable = {
        (p.kind, p.criterion, p.phase, build, p.defect) for p in probes if p.target and p.private and p.public
    }
    eligible = [
        r
        for r in rows
        if tuple(r[k] for k in ("kind", "criterion", "phase", "condition", "defect")) in writable
    ]
    chosen = select(eligible, closed) or select(rows, closed)
    create(
        folder / "opportunities.json",
        dict(parent=build, observations=rows, selected=chosen),
    )
    return next(
        (p for p in probes if (p.kind, p.criterion, p.phase, build, p.defect) == chosen),
        None,
    )


def develop(
    out, objective, probes, *, model=None, closed=(), guards=(), evaluation=None, private=(), episodes=None
):
    os.umask(0o077)
    if model is None:
        model = trial_route.model()
    out = Path(out).resolve()
    if out.is_relative_to(ROOT) or not objective.strip():
        raise ValueError("independent development workspace and objective required")
    out.mkdir(parents=True, mode=0o700)
    build = fingerprint()
    if episodes is not None:
        create(out / "episodes.json", episodes)
    probe = qualify(tuple(probes), out, build, closed)
    if not probe or not probe.target or not probe.private or not probe.public:
        create(
            out / "decision.json",
            dict(
                status="waiting",
                reason="selected loss needs an approved target and both checks"
                if probe
                else "no reproduced, authorized and measurable change",
                criterion=probe.criterion if probe else None,
                activated=False,
                parent=build,
            ),
        )
        return
    source = ROOT / probe.target
    from . import actions

    advice = (probe.target == actions.TARGET and probe.defect in actions.ACTIONS
              and probe.check == "action." + probe.defect)
    if (
        source.resolve() != source
        or not source.is_relative_to(ROOT)
        or not source.is_file()
        or not (advice or re.fullmatch(r"scripts/goal_\w+\.py", probe.target))
    ):
        raise ValueError("unapproved source")
    # Verify the owner-side driver on the untouched parent. A broken or
    # skipped prerequisite must not spend a native call or consume this loss.
    prerequisites = [registered_test(ROOT, name, out)[1] for name in probe.prerequisites]
    if not all(row["passed"] for row in prerequisites):
        create(
            out / "decision.json",
            dict(
                status="waiting",
                reason="parent did not pass the registered development prerequisites",
                criterion=probe.criterion,
                prerequisites=prerequisites,
                activated=False,
                parent=build,
            ),
        )
        return
    case = out / "development"
    project = case / "project"
    dest = project / probe.target
    dest.parent.mkdir(parents=True)
    shutil.copyfile(source, dest)
    for name in probe.context:
        src = ROOT / name
        if not re.fullmatch(r"scripts/goal_\w+\.py", name) or src.resolve() != src or name == probe.target:
            raise ValueError("unapproved context")
        shutil.copyfile(src, project / name)
    check = probe.public.name
    if not re.fullmatch(r"check_\w+\.py", check):
        raise ValueError("invalid public control")
    shutil.copyfile(probe.public, project / check)
    (case / "grade.py").write_text(probe.private)
    command = "python3 -BI " + check
    # The owner retains the continuous commission and the authority for all checks
    # beyond this finite repair. A developer cannot attest to cross-run efficiency.
    phase = (
        "Repair the reproduced defect in "
        + probe.target
        + ". "
        + probe.criterion
        + ". "
        + probe.hypothesis
        + " Verify with "
        + command
        + ". Only "
        + probe.target
        + " may be changed."
        + (" Read-only project references: " + ", ".join(probe.context) + "." if probe.context else "")
        + " Automatic contract approval and independent review of this repair are authorized."
    )
    create(
        case / "task.json",
        dict(
            objective=phase,
            files=[probe.target],
            checks=[
                dict(
                    name=probe.criterion,
                    argv=["PYTHON", "-BI", check],
                    inputs=[check, *probe.context],
                    covers=[phase],
                )
            ],
        ),
    )
    baseline = replay(project, probe, out, "before")
    if baseline["exit"] != 1 or "GOAL_CASES " not in (out / "before.log").read_text():
        raise ValueError("public control did not expose the selected defect")
    validation = freeze_sources(ROOT, out, guards)
    definition = dict(
        parent=build,
        request=objective,
        dispatch=phase,
        criterion=probe.criterion,
        opportunities=digest(read(out / "opportunities.json")),
        prerequisites=prerequisites,
        validation=validation,
        baseline=baseline,
        test=probe.check,
        check=check,
        context=list(probe.context),
        target=probe.target,
        source=sha(source.read_bytes()),
        hypothesis=probe.hypothesis,
        source_manifest=tree(case),
        model=model,
        trial_route=trial_route.binding(model),
        authority=["develop-copy", "independent-evaluation"],
        primary="reproduced failure count",
        required=0,
        failure_signal=probe.assertion,
        guards=[
            "negative replay",
            "positive replay",
            "original Gate",
            "independent grade",
            "scope unchanged",
            "ordinary end-to-end",
            "full compatibility",
        ],
    )
    if evaluation is not None:
        definition["evaluation"] = evaluation
    if episodes is not None:
        definition["episodes"] = digest(episodes)
    create(out / "freeze.json", definition)
    print("frozen", build, probe.check, flush=True)
    if fingerprint() != build or development_digest(ROOT) != validation["digest"]:
        raise ValueError("development version changed before dispatch")
    with (out / "developer.log").open("xb") as log:
        result = subprocess.run(
            [*cc_command(case, out / "run", model), "--mapped-shell"],
            stdout=log,
            stderr=log,
            cwd=ROOT,
            env=dict(
                os.environ,
                GOAL_DEVELOPMENT_SCOPE=str(out),
                GOAL_BLIND_INPUTS=json.dumps(list(map(str, private))),
                **({"GOAL_IMPROVEMENT_CONTROL": str(out.parent)} if evaluation is not None else {}),
            ),
        )
    if evaluation is not None and (out / "run/cancelled.json").is_file():
        raise InterruptedError("development stopped; retained original operation")
    if evaluation is not None and (
        result.returncode not in (0, 1) or not (out / "run/result.json").is_file()
    ):
        raise UnresolvedCall("unresolved development; no redispatch")
    receipt = read(out / "run/result.json")
    candidate = out / "run/project" / probe.target
    if (
        build != fingerprint()
        or development_digest(ROOT) != validation["digest"]
        or sha(source.read_bytes()) != definition["source"]
        or tree(case) != definition["source_manifest"]
        or candidate.is_symlink()
        or candidate.resolve() != candidate
    ):
        raise ValueError("unexpected source or authority change")
    patch = difference(source, candidate, probe.target)
    (out / "proposal.diff").write_text(patch)
    after = replay(out / "run/project", probe, out, "after")
    unchanged = all(
        (project / name).read_bytes() == (out / "run/project" / name).read_bytes() for name in probe.context
    )
    qualified = bool(
        patch
        and after["exit"] == 0
        and unchanged
        and result.returncode == 0
        and receipt["build"] == build
        and receipt["original_gate"]
        and receipt["independent_pass"]
        and receipt["qualified"]
        and receipt["graded_delivery_bytes"]
        and receipt["native_build_verified"]
        and receipt["files"][probe.target] == sha(candidate.read_bytes())
        and receipt["main_models"] == [model]
        and receipt.get("trial_route") == definition["trial_route"]
        and receipt["extra_interventions"] == 0
        and receipt["permission_requests"] == 0
        and receipt["user_submissions"] == 1
    )
    decision = dict(
        status="independent-replay-required" if qualified else "retain-parent",
        frozen=digest(definition),
        parent=build,
        proposal_sha=sha(patch.encode()),
        target=probe.target,
        original_gate=receipt["original_gate"],
        independent=receipt["independent_pass"],
        qualified=qualified,
        activated=False,
        session=receipt["session"],
        control_run=receipt["control_run"],
        submission=receipt["submission"],
        interventions=receipt["extra_interventions"],
        permission_requests=receipt["permission_requests"],
        native_state=receipt["state"],
        failure_kind=receipt.get("failure_kind"),
        observed_seconds=receipt.get("observed_seconds"),
        seconds=receipt["seconds"],
        cost=None,
        after=after,
    )
    create(out / "decision.json", decision)
    print(json.dumps(decision))
    return decision
