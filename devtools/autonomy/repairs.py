"""Compile a bounded repair task from owner-approved tests and source ranges.

The model receives the relevant definitions, not the full checkout, controls or grader.
Its response stays data until it passes the source boundary and enters an isolated test.
"""

import ast
import difflib
from pathlib import Path
import re
import tempfile

from devtools.self_cases.check_change import check
from scripts.goal_model_route import digest
from . import candidate, challenges, channels, engineering, evaluate
from .artifacts import copy_sources, development_digest, tree
from .continuous import sha
from .supervisor import read


def fragment(source, definition):
    if (not isinstance(definition, (tuple, list)) or len(definition) not in (2, 4)
            or not all(isinstance(value, str) and value for value in definition)):
        raise ValueError("invalid source range")
    path, name, *bounds = definition
    if (not re.fullmatch(r"scripts/goal_[a-z_]+\.py", path)
            or (source / path).resolve() != source / path or not (source / path).is_file()):
        raise ValueError("unregistered source")
    text = (source / path).read_text()
    (node,) = [n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name]
    lines = text.splitlines(keepends=True)
    a, b = node.lineno - 1, node.end_lineno
    if bounds:
        # Half-open bounds let the last edited statement change without
        # losing the ability to reproduce the defect on the previous build.
        first, following = bounds
        (a,) = [i for i in range(a, b) if lines[i].rstrip("\n") == first]
        (b,) = [i for i in range(a, b) if lines[i].rstrip("\n") == following]
        if a >= b or not first.startswith(" ") or not following.startswith(" "):
            raise ValueError("expected a statement block inside the selected function")
    return path + ":" + name + (":block" if bounds else ""), a, b, "".join(lines[a:b])


def template(source, regions):
    content = ""
    intervals = {}
    for definition in regions:
        key, start, end, segment = fragment(source, definition)
        for label, (path, a, b) in intervals.items():
            if key == label or path == definition[0] and start < b and a < end:
                raise ValueError("overlapping or repeated source sections")
        intervals[key] = (definition[0], start, end)
        content += "# @source " + key + "\n" + segment
    if len(content.encode()) > 65536:
        raise ValueError("narrow the editable ranges")
    return content.encode()


def reconstruct(source, spec, raw):
    regions = spec["edit"]
    original = template(source, regions)
    labels = [fragment(source, d)[0] for d in regions]
    changes = check(raw, labels, sha(original))
    files = {}
    for path in sorted({d[0] for d in regions}):
        base = (source / path).read_text().splitlines(keepends=True)
        for name, i, j, old in sorted((fragment(source, d) for d in regions if d[0] == path),
                                      key=lambda item: -item[1]):
            if name.endswith(":block"):
                indent = old[:len(old) - len(old.lstrip())]
                if any(line.strip() and not line.startswith(indent) for line in changes[name].splitlines()):
                    raise ValueError("block must stay inside the selected function")
            base[i:j] = [changes[name]]
        files[path] = "".join(base)
        compile(files[path], path, "exec", dont_inherit=True)
    return files


def controls(tests):
    """Registered tests only. No command or executable comes from the incident."""
    if (not tests or not all(isinstance(test, str) and test.startswith(("tests.", "channel."))
                             for test in tests) or len(set(tests)) != len(tests)):
        raise ValueError("invalid or repeated controls")
    return {test: engineering.replay_args(test) for test in tests}


def verify_controls(source, work, tests):
    """Use the same checking vocabulary before dispatch and after reconstruction."""
    jobs = controls(tests)
    units = [name for name in jobs if name.startswith("tests.")]
    groups = [(argv, 1) for name, argv in jobs.items() if name.startswith("channel.")]
    if units:
        groups.append((["-m", "unittest", *units], len(units)))
    for argv, count in groups:
        result = candidate.isolated(source, work, argv)
        if not engineering.tests_passed(result.returncode, result.stdout + result.stderr, count):
            return False
    return True


def project_scope(project, initial):
    """Verify the actual inputs, deliverable boundary and sole approved check outside the model."""
    ledger = project / ".goal"
    contract = ledger / "goal.md"
    if (project.resolve() != project or contract.resolve() != contract or not contract.is_file()
            or set(initial) != {"repair.txt", "incident.txt", "check_change.py"}
            or {p.name for p in project.iterdir() if p != ledger} != set(initial)):
        return False
    for name, expected in initial.items():
        path = project / name
        if path.is_symlink() or not path.is_file() or name != "repair.txt" and sha(path.read_bytes()) != expected:
            return False
    text = contract.read_text()
    commands = re.findall(r"^- AC-\d+\s*\|[^\n]*?\|\s*check:\s*`([^`\n]+)`", text, re.M)
    return bool(re.search(r"^approved: [0-9a-f]{6,}", text, re.M)
                and commands == ["python3 -BI check_change.py"])


def replay(source, files, scratch, tests, *, signal=None, contract=None):
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        folder = Path(tmp)
        clone = folder / "source"
        copy_sources(source, clone, development_digest(source))
        for path, body in files.items():
            (clone / path).write_text(body)
        candidate.preflight(clone, folder)
        if signal is not None:
            (test,) = tests
            run = candidate.isolated(clone, folder, engineering.replay_args(test))
            return engineering.counterexample(run.returncode, run.stdout + run.stderr, signal)
        if not verify_controls(clone, folder, tests):
            return False
        challenge = challenges.assess(clone, folder, contract) if contract else None
        return challenge is None or challenge["passed"]


def grade(source, spec, project, scratch, initial):
    """Owner checks the sealed patch on a disposable clone, never in the installed runtime."""
    if not project_scope(project, initial):
        return False
    try:
        files = reconstruct(source, spec, (project / "repair.txt").read_bytes())
        if "field" in spec:
            study = spec["field"]
            channels.verify_bytes(source, files[channels.TARGET].encode(), study["method"], study["suffix"])
    except (ValueError, SyntaxError, RecursionError, KeyError):
        return False
    return replay(source, files, scratch, [*spec["tests"], *spec["protect"]], contract=spec)


def regression(source, spec, run, row, checks):
    """A new, explicitly commissioned guard failure can trigger one distinct correction."""
    rule = spec.get("on_regression")
    facts = evaluate.facts(row)
    if (not rule or facts["G"] is not True or facts["A"] is not False or facts["I"] is not False
            or row.get("qualified") is not False or rule["test"] not in spec["protect"]
            or checks.get(rule["test"]) is not True):
        return None
    initial = {k: v["sha256"] for k, v in read(run / "freeze.json")["initial_files"].items()}
    if not project_scope(run / "project", initial):
        return None
    raw = (run / "project/repair.txt").read_bytes()
    if row["files"] != {"repair.txt": sha(raw)}:
        raise ValueError("changed initial submission")
    try:
        files = reconstruct(source, spec, raw)
    except (ValueError, SyntaxError, RecursionError):
        return None
    if replay(source, files, run.parent, [rule["test"]], signal=rule["signal"]):
        return dict(receipt=row["receipt"], submission_sha=sha(raw), guard=digest(rule))


def diagnose(source, cases, work):
    """Rank previously unseen losses by reproduced failures, never by exception text alone."""
    if not cases:
        return dict(losses=[], checks={}, blocked={}, selected=None)
    candidate.preflight(source, work)
    losses, blocked, checks, history = [], {}, {}, {}
    engine = candidate.identity(source)
    for key, spec in cases.items():
        if not spec["tests"] or not spec["protect"]:
            raise ValueError("positive and negative controls required")
        jobs = controls([*spec["tests"], *spec["protect"]])
        observed = spec.get("observed")
        if observed is not None:
            history[key] = dict(submissions=len({s for pairs in observed.values() for s, _ in pairs}),
                                controls=sorted(observed))
        for test, signal in spec["tests"].items():
            if observed is not None and test not in observed:
                continue
            attempt = candidate.isolated(source, work, jobs[test])
            out = attempt.stdout + attempt.stderr
            if engineering.tests_passed(attempt.returncode, out, 1):
                continue
            if not engineering.counterexample(attempt.returncode, out, signal):
                raise ValueError("inconclusive reproducer " + test)
            # Multiple reproducers for one defect do not create independent business submissions.
            for submission, proof in (observed[test] if observed is not None else [(key, None)]):
                losses.append(dict(kind=spec["kind"], phase="runtime", criterion=key, condition=engine,
                                   defect=key, test=test, submission=submission,
                                   evidence=digest([engine, test, signal, proof]), reproduced=True))
        if not any(loss["criterion"] == key for loss in losses):
            continue
        # Do not charge for a repair whose required baseline protections already fail.
        for test in spec["protect"]:
            if test not in checks:
                run = candidate.isolated(source, work, jobs[test])
                checks[test] = engineering.tests_passed(run.returncode, run.stdout + run.stderr, 1)
            if not checks[test]:
                blocked.setdefault(key, []).append(test)
    selected = evaluate.select([r for r in losses if r["criterion"] not in blocked], set())
    key = selected[1] if selected else None
    if key:
        # A regression can reproduce on an earlier version even when a
        # source marker refers to code added by the later fix.
        materials(source, cases[key], key)
    return dict(losses=losses, checks=checks, blocked=blocked, selected=key, **({"history":history} if history else {}))


def materials(source, spec, label="repair"):
    try:
        return template(source, spec["edit"]), [fragment(source, d)[-1] for d in spec["context"]]
    except ValueError as exc:
        raise ValueError(label + " has an invalid or missing source range") from exc


def prepare(case, source, spec, *, scratch=None, correction=None):
    raw, context_sources = materials(source, spec)
    project = case / "project"
    project.mkdir(mode=0o700, parents=True)
    context = [spec["problem"]]
    if correction:
        proof, raw = correction
        rule = spec["on_regression"]
        if proof["submission_sha"] != sha(raw) or proof["guard"] != digest(rule):
            raise ValueError("changed correction input")
        reconstruct(source, spec, raw)
        context.append("\nIndependent observation on this submitted patch: " + rule["observation"])
    (project / "repair.txt").write_bytes(raw)
    context += [
        "\nThe input is a text patch. The frozen check parses its sections without executing them. "
        "The owner applies the sections and runs behavioral checks in a separate copy.",
        "\nRead-only definitions from the same source version:",
    ]
    context.extend(context_sources)
    (project / "incident.txt").write_text("\n".join(context))
    checker = (source / "devtools/self_cases/check_change.py").read_text()
    labels = [fragment(source, d)[0] for d in spec["edit"]]
    (project / "check_change.py").write_text(
        checker + f'\n\nif __name__ == "__main__":\n    main({labels!r}, {sha(raw)!r})\n'
    )
    initial = {p.name: sha(p.read_bytes()) for p in sorted(project.iterdir())}
    # Do not turn implementation hints (such as how often to read a file)
    # into delivery obligations that the native review log cannot establish.
    objective = (
        "Deliver a corrected repair.txt that fixes the defect described in incident.txt. "
        "Preserve its source headers and Python indentation. Verify with python3 -BI check_change.py. "
        "Automatic contract approval and independent review are authorized."
    )
    engineering.create(case / "task.json", dict(objective=objective, files=["repair.txt"], checks=[
        dict(name="bounded source patch", argv=["PYTHON", "-BI", "check_change.py"],
             inputs=["check_change.py", "incident.txt"], covers=[objective])]))
    # A recovered intent must reconstruct byte-identical inputs. The grader
    # requires the scope and test names only, never the rest of the commission.
    checks = dict(edit=spec["edit"], tests=sorted(spec["tests"]), protect=spec["protect"])
    if "field" in spec:
        checks["field"] = {key: spec["field"][key] for key in ("method", "suffix")}
    (case / "grade.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        f"sys.path.insert(0,{str(source)!r})\n"
        "from devtools.autonomy.repairs import grade\n"
        f"sys.exit(0 if grade(Path({str(source)!r}), {checks!r}, Path(sys.argv[1]), "
        f"Path({str(scratch or case.parent)!r}), {initial!r}) else 1)\n"
    )
    for path in [case / "task.json", case / "grade.py", *project.iterdir()]:
        path.chmod(0o600)
    return tree(case)


def deliver(source, spec, run, destination):
    row = read(run / "result.json")
    raw = (run / "project/repair.txt").read_bytes()
    if not (row["files"] == {"repair.txt": sha(raw)} and row["build"] == candidate.identity(source)
            and row.get("qualified") is True and evaluate.facts(row)["Z"] is True):
        raise ValueError("unqualified repair")
    files = reconstruct(source, spec, raw)
    copy_sources(source, destination, development_digest(source))
    patch = []
    for name, body in files.items():
        original = (source / name).read_text()
        patch.extend(difflib.unified_diff(original.splitlines(True), body.splitlines(True),
                                          "a/" + name, "b/" + name))
        (destination / name).write_text(body)
    if not patch:
        raise ValueError("unchanged repair")
    return "".join(patch)
