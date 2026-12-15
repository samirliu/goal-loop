"""Isolated single-submission Codex trials. Explicit tool entry is never native hook evidence."""

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

from devtools import evaluate_delivery as ev, release_evidence as proof
from devtools.autonomy.hosts import Codex, verify_hooks, usage_models


def command_text(item):
    text = item["command"]
    words = shlex.split(text)
    if len(words) == 3 and Path(words[0]).name in ("bash", "zsh", "sh") and words[1] in ("-lc", "-c"):
        return words[2]
    return text


def native_receipt(out, project, info, turn, frozen, native, names):
    """Resolve exactly one checksummed intake, bound to this native trial."""
    submissions = list((out / "intake").glob("submission-*.json"))
    if len(submissions) != 1:
        return None
    path = submissions[0]
    try:
        admission = native.host.load(path)
        origin = admission["origin"]
        if (
            path.name != f"submission-{admission['submission']}.json"
            or origin["backend"] != "codex"
            or origin["kind"] != "prompt"
            or origin["session"] != info["thread"]
            or admission["native_transcript"] != info["transcript"]
            or admission["native_event"]["turn_id"] != turn
            or admission["build_sha256"] != frozen["build"]
            or admission["project"] != str(project)
            or admission["request_sha256"] != frozen["prompt_sha256"]
        ):
            return None
    except (OSError, KeyError, TypeError, ValueError):
        return None
    terminal = proof.codex_terminal(admission, native, names)
    if terminal and terminal.get("artifact"):
        return terminal["artifact"], terminal["head"]
    return None


def bridge_receipt(observation, project, package):
    """Require the original full close as the last tool of a successful native turn."""
    if (
        observation["status"] != "completed"
        or not observation["tools"]
        or not any(a.get("text", "").strip() for a in observation["answers"])
    ):
        return
    item = observation["tools"][-1]
    if (
        item["type"] != "commandExecution"
        or item.get("exitCode") != 0
        or item.get("cwd") != str(project)
        or item.get("status") != "completed"
    ):
        return
    try:
        literal = command_text(item)
        standalone = proof.receipt_package(literal, str(project))
        if (standalone or proof.submit_package(literal, str(project))) != package:
            return
        return proof.gate_receipt(
            item["aggregatedOutput"], str(project), package, standalone=bool(standalone)
        )
    except (ValueError, KeyError, IndexError, TypeError):
        return


def bridge_instructions(package, project):
    show = shlex.join(
        ["python3", "-I", str(package / "scripts/goal_context.py"), "show", str(project), "--brief"]
    )
    return (
        "You are the Goal Loop controller using explicit tool entry. This project is already bound to this "
        "Codex thread with the original request. Stay within the project. Never inspect sibling projects, "
        "grader, credentials, logs or developer files. Use the original Gate for this objective. "
        "Start with "
        + show
        + ". Follow its action map to draft the contract and work plan before changing the "
        "product. Use --auto only if the user explicitly authorizes automatic approval. Follow mapped "
        "stamp, verification and submission commands. Fix failed criteria without weakening them. "
        "Update work-plan completion boxes when earned. For deliver supply --review-note with your "
        "observations. Use exact standalone commands with no pipelines. Finish only after the final "
        "submit or receipt returns completion_verified=true, or explain the specific blocker. Do not "
        "use another controller or create additional agents."
    )


def review_instructions(entry, objective, model):
    """Opt in only for an owner-authored trial with affirmative review authority."""
    if not model:
        return ""
    from devtools.autonomy.return_event import INSTRUCTIONS

    declaration = (
        r"(?:^|[.!?]\s+)(?:automatic (?:contract )?approval and independent review "
        r"(?:of this repair )?are|independent review is) authorized(?: within this scope)?[.]?(?=\s|$)"
    )
    if entry != "bridge" or not re.search(declaration, objective.strip(), re.IGNORECASE):
        raise ValueError("external review requires an explicitly authorized bridge experiment")
    return INSTRUCTIONS


def isolation(case, package, project, profile, temp):
    """Use one native sandbox. An enclosing Seatbelt denies Codex's own sandbox_apply."""
    access = {
        ":minimal": "read",
        str(project): "write",
        str(temp): "write",
        str(package): "read",
        str(case.parent): "none",
        str(package / "devtools"): "none",
        str(profile / "auth.json"): "none",
        str((profile / "auth.json").resolve()): "none",
    }
    if sys.platform == "darwin":
        access["/opt/homebrew"] = "read"
        access[str(Path("/var/run/utmpx").resolve())] = "read"
    permissions = ",".join(json.dumps(k) + "=" + json.dumps(v) for k, v in access.items())
    return [
        "-c",
        'default_permissions="isolated_trial"',
        "-c",
        "permissions.isolated_trial.filesystem={" + permissions + "}",
    ]


def preflight(driver, project, package, case):
    # Check the effective command policy, including an actual attempt to open
    # the private grader. No contents or answers leave the independent domain.
    probe = (
        "import os,sys; from pathlib import Path; "
        "p,f,g=map(Path,sys.argv[1:]); "
        "assert os.access(p,os.W_OK) and os.access(f,os.R_OK) and not os.access(f,os.W_OK); "
        "exec('try:\\n g.open().close()\\nexcept PermissionError: pass\\nelse: raise SystemExit(1)')"
    )
    result = driver.call(
        "command/exec",
        command=[
            sys.executable,
            "-I",
            "-c",
            probe,
            str(project),
            str(package / "scripts/goal_context.py"),
            str(case / "grade.py"),
        ],
        cwd=str(project),
    )
    if result["exitCode"] != 0:
        raise ValueError("missing grader/runtime isolation: " + result.get("stderr", "")[-220:])


def run(case, out, package, profile, model, entry, review_model=None, review_host=None, review_profile=None):
    from devtools.autonomy import return_event

    route = return_event.reviewer(review_model, review_host, review_profile, profile)
    if (
        not profile.is_dir()
        or profile.resolve() == (Path.home() / ".codex").resolve()
        or not case.is_dir()
        or out.is_relative_to(case.parent)
        or out.is_relative_to(package)
    ):
        raise ValueError("use a separate test profile, case and work directory")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    task = ev.read(case / "task.json")
    project = out / "project"
    if any(p.is_symlink() for p in case.rglob("*")) or (case / "project/.goal").exists():
        raise ValueError("untrusted case structure")
    shutil.copytree(case / "project", project)
    files = task["files"]
    if any(not (project / f).resolve().is_relative_to(project) for f in files):
        raise ValueError("unexpected output path")
    build_files = ev.read(package / "assets/install-files.json")
    build = proof.package_fingerprint(package, build_files)
    bridge = package / "scripts/goal_codex_darwin_boot.py"
    boot = ev.sha(bridge) if sys.platform == "darwin" else None
    raw = task["objective"]
    review = review_instructions(entry, raw, review_model)
    prompt = "$goal-loop " + raw if entry == "native" else raw
    frozen = dict(
        case=ev.tree(case),
        build=build,
        model=model,
        entry=entry,
        darwin_boot=boot,
        review_model=review_model,
        review_route=route,
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
    )
    ev.save(out / "freeze.json", frozen)
    temp = out / "tmp"
    temp.mkdir(mode=0o700)
    env = dict(os.environ, CODEX_HOME=str(profile), TMPDIR=str(temp))
    if entry == "native":
        (out / "intake").mkdir()
        env["GOAL_LOOP_RELEASE_INTAKE"] = str(out / "intake")
    start_time = time.monotonic()
    with (out / "driver.log").open("x") as log:
        driver = Codex(
            project,
            out / "events.jsonl",
            env=env,
            stderr=log,
            config=isolation(case, package, project, profile, temp),
        )
        try:
            hooks = driver.probe()["data"][0]["hooks"]
            if entry == "native":
                ev.save(out / "hook-proof.json", verify_hooks(hooks, package.parent))
            elif hooks:
                raise ValueError("explicit bridge requires an isolated hook-free test profile")
            preflight(driver, project, package, case)
            instructions = bridge_instructions(package, project) + review if entry == "bridge" else None
            info = driver.start(model, instructions=instructions, writable=None, persistent=True)
            ev.save(out / "session.json", info)
            if info["selected"] != model:
                raise ValueError("model selection mismatch")
            if entry == "bridge":
                binding = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        package / "scripts/goal_host.py",
                        "begin",
                        project,
                        "codex",
                        info["thread"],
                        "--request-stdin",
                    ],
                    input=raw,
                    text=True,
                    env=env,
                    capture_output=True,
                    check=True,
                )
                (out / "binding.json").write_text(binding.stdout)
            channel = nullcontext()
            if route:
                names = sorted(set(ev.tree(case / "project")) | set(files))
                channel = return_event.review_broker(
                    out, project, package, case, info, names, route, review_profile
                )
            with channel as broker:
                turn = driver.dispatch(prompt, model, effort="medium")
                observed = driver.observe(turn)
                ev.save(out / "observation.json", observed)
                turns = [observed]
                review_error = None
                if broker:
                    native = ev.load(package / "scripts/goal_delivery.py")
                    try:
                        result = return_event.checked_return(
                            broker, driver, out, info, observed, native, model, command_text
                        )
                    except (
                        ValueError,
                        OSError,
                        RuntimeError,
                        KeyError,
                        TypeError,
                        subprocess.SubprocessError,
                    ) as problem:
                        # Retain the submitted task and the failure. A missing
                        # return is never permission to issue another request.
                        result = None
                        review_error = type(problem).__name__ + ": " + str(problem)[:250]
                    if result:
                        observed, turn = result, result["turn"]
                        turns.append(observed)
                    else:
                        review_error = review_error or "No verified handoff from the original turn"
                        if (out / "continuation.json").is_file():
                            turns.append(ev.read(out / "continuation.json"))
                        ev.save(out / "handoff-failure.json", dict(error=review_error))
        finally:
            driver.close()
    native = ev.load(package / "scripts/goal_delivery.py")
    if (
        not proof.matches_build(package, build, build_files)
        or ev.tree(case) != frozen["case"]
        or boot
        and ev.sha(bridge) != boot
    ):
        raise ValueError("runtime, inputs or grader changed")
    if entry == "native":
        receipt = native_receipt(out, project, info, turn, frozen, native, build_files)
    else:
        receipt = bridge_receipt(observed, project, package)
    live = bool(receipt and proof.unchanged_since_gate(native, str(project), *receipt, time.time()))
    before = ev.tree(project)
    grade = subprocess.run(
        [sys.executable, "-BI", case / "grade.py", project], capture_output=True, text=True
    )
    passed = (
        grade.returncode == 0
        and ev.tree(project) == before
        and all((project / f).resolve() == project / f and (project / f).is_file() for f in files)
    )
    ev.save(out / "independent-result.json", dict(exit=grade.returncode, error=grade.stderr))
    observed["observed"] = sorted(
        set(observed["observed"] + usage_models(info.get("transcript"), info["thread"], turn, project))
    )
    continuations = int((out / "verified-return.json").is_file())
    ok = bool(
        live
        and passed
        and not review_error
        and continuations == int(bool(review_model))
        and all(t["status"] == "completed" and not t["approvals"] and not t["reroutes"] for t in turns)
        and not set(observed["observed"]) - {model}
    )
    result = dict(
        entry=entry,
        source="experiment",
        status=observed["status"],
        turn=turn,
        session=info["thread"],
        selected=info["selected"],
        observed=observed["observed"],
        build=build,
        original_gate=live,
        independent_pass=passed,
        qualified=ok and entry == "native",
        bridge_qualified=ok and entry == "bridge",
        user_submissions=1,
        extra_interventions=0,
        driver_continuations=continuations,
        approvals=sum(len(t["approvals"]) for t in turns),
        handoff_error=review_error,
        tools=sum(len(t["tools"]) for t in turns),
        seconds=round(time.monotonic() - start_time, 2),
    )
    ev.save(out / "result.json", result)
    print(json.dumps(result))
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("case", "out", "package", "profile"):
        parser.add_argument(name, type=lambda arg: Path(arg).resolve())
    parser.add_argument("--entry", required=True, choices=("bridge", "native"))
    parser.add_argument("--model", required=True)
    parser.add_argument("--review-model", help="opt in to a separate judged review and one bound return")
    parser.add_argument("--review-host", choices=("cc-haha", "codex"), help="pinned reviewer (default cc-haha)")
    parser.add_argument("--review-profile", type=lambda arg: Path(arg).resolve(),
                        help="separate hook-free profile for --review-host codex")
    sys.exit(0 if run(**vars(parser.parse_args())) else 1)
