"""One owner for a finite, restartable sequence of isolated source repairs.

A repair to shared behavior leaves a patch for review. Only a previously supported,
fully reconstructed advisory change can be admitted to another live stage.
"""

import fcntl
import json
from pathlib import Path
import re
import tempfile

from scripts.goal_model_route import digest
from devtools import trial_route
from . import candidate, challenges, channels, improve, repairs, versions
from . import trial_ledger as ledger
from .artifacts import copy_sources, development_digest, publish, tree
from .evaluate import facts, metrics
from .hosts import ROOT
from .lineage import Lineage
from .state import State
from .supervisor import read


def configuration(path, *, probes=None):
    data = read(path)
    if (not isinstance(data, dict) or set(data) != {"version", "cases"} or data["version"] != 1
            or not isinstance(data["cases"], dict) or not data["cases"]):
        raise ValueError("expected a versioned repair plan")
    cases = data["cases"]
    seen, exposed = set(), set()
    for key, spec in cases.items():
        if not re.fullmatch("[a-z][a-z0-9-]{0,40}", key):
            raise ValueError("invalid repair ID")
        fields = {"problem", "kind", "edit", "context", "tests", "protect"}
        if (not isinstance(spec, dict) or not fields <= set(spec) <= fields | {"field", "on_regression"}
                or not isinstance(spec["problem"], str) or not spec["problem"].strip()
                or spec["kind"] not in ("delivery", "false-complete", "intervention", "corruption", "routing")
                or not isinstance(spec["tests"], dict) or not spec["tests"]
                or not isinstance(spec["protect"], list) or not spec["protect"]
                or not isinstance(spec["edit"], list) or not spec["edit"] or not isinstance(spec["context"], list)
                or not all(isinstance(s, str) and s for s in spec["tests"].values())
                or set(spec["tests"]).intersection(seen)):
            raise ValueError("invalid or repeated repair controls")
        repairs.controls([*spec["tests"], *spec["protect"]])
        seen.update(spec["tests"])
        if probes is not None:
            if "field" in spec:
                raise ValueError("historical nominations are for source proposals only")
            # A historical export supplies no commands or text to the developer.
            # Freeze only matches between the trusted registry and this owner's plan.
            spec["observed"] = {
                p.check: [list(pair) for pair in sorted(set(p.evidence))]
                for p in probes if p.evidence and p.kind == spec["kind"]
                and spec["tests"].get(p.check) == p.assertion
            }
        if "on_regression" in spec:
            rule = spec["on_regression"]
            if (not isinstance(rule, dict) or set(rule) != {"test", "signal", "observation"}
                    or not all(isinstance(v, str) and v.strip() for v in rule.values())
                    or rule["test"] not in spec["protect"]):
                raise ValueError("correction needs one previously protected public symptom")
        if "field" not in spec:
            continue
        study = spec["field"]
        if (not isinstance(study, dict) or set(study) != {"panel", "method", "suffix", "confirm", "restore"}
                or not all(isinstance(s, str) and s for s in study.values())
                or spec["kind"] == "routing" or spec["edit"] != [[channels.TARGET, "options"]]):
            raise ValueError("shared source repairs are never activated")
        expected = "channel." + study["method"] + study["suffix"]
        if spec["tests"] != {expected: "EVIDENCE_CHANNEL_MISMATCH"}:
            raise ValueError("an isolated adoption needs the registered channel reproducer")
        spec["protect"] = list(dict.fromkeys([*spec["protect"], *channels.GUARDS]))
        folder = (path.parent / study["panel"]).resolve(strict=True)
        panel = channels.freeze_panel(folder)
        group = channels.panels_for(panel, study["method"], study["suffix"])
        if not group:
            raise ValueError("missing affected and neighboring tasks")
        for key2 in (study["confirm"], study["restore"]):
            if key2 not in panel or panel[key2]["role"] != "discover":
                raise ValueError("fresh confirmation and restoration tasks required")
        if (channels.signature(panel[study["confirm"]]) != (study["method"], study["suffix"])
                or panel[study["restore"]]["method"] != study["method"]
                or channels.signature(panel[study["restore"]])[1] == study["suffix"]):
            raise ValueError("confirmation must exercise the intervention")
        for row in panel.values():
            identities = {(k, row[k]) for k in ("request_sha", "source_sha")}
            if identities & exposed:
                raise ValueError("business sample reused")
            exposed.update(identities)
        study.update(folder=str(folder), cases=panel, group=group)
    return cases


def checkpoint(source, run, trial):
    """Check every fresh copy against the trusted parent. No extra file ever enters a package."""
    if tree(source) != trial["tree"] or candidate.identity(source) != trial["engine"]:
        raise ValueError("changed source tree")
    info = versions.verify(run, trial["version"])
    if info["engine_sha"] != trial["engine"]:
        raise ValueError("unbound source version")
    return info


def _publish_copy(source, target):
    checksum = development_digest(source)
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            clone = Path(tmp) / "clean"
            copy_sources(source, clone, checksum)
            publish(clone, target, tree(clone))
    if development_digest(target) != checksum:
        raise ValueError("changed development source")


def _task(flow, key, parent, trial, row, config, *, repair=False):
    work = flow.state.root
    improve.check_stop(work)
    flow.check_available(trial["version"])
    checkpoint(parent, work, trial)
    route = config["route"]
    if trial_route.binding(route["model"]) != route:
        raise ValueError("trial route changed before dispatch")
    result = improve.field_run(work, row["case"], key, parent, trial["engine"], route["model"],
                               row["sha"], plan_sha=row["plan"], repair=repair,
                               review_model=config.get("review_model"), recursive_field=not repair)
    ledger.bind(flow.state, key, result)
    return result


def _observation(flow, key, row, config, role, seen, *, applied=None):
    """Count the active arm, never a candidate's earlier comparison session."""
    registered = read(flow.state.root / key / "freeze.json")
    info = dict(row, verified=True, route_sha=config["route_sha"], action=seen, applied_change=applied)
    flow.confirm(flow.pointer(), Path(registered["installed"]), info, role=role)


def _source_job(flow, key, parent, trial, spec, config, *, correction=None):
    work = flow.state.root
    case = work / ("corrections" if correction else "cases") / key
    case.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        materials = Path(tmp) / "job"
        # The external grader needs a stable scratch parent as well as stable source bytes.
        checksum = repairs.prepare(materials, parent, spec, scratch=work, correction=correction)
        publish(materials, case, checksum)
    plan = digest([config["commission"], key, trial, checksum, correction[0] if correction else None])
    name = ("correct-" if correction else "repair-") + key
    return _task(flow, name, parent, trial, dict(case=case, sha=checksum, plan=plan), config, repair=True)


def _check_source(parent, spec, run, work, key, *, baseline=None):
    """Independent owner replay reconstructs the original proposal, even on resume."""
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        src = Path(tmp) / "proposal"
        patch = repairs.deliver(parent, spec, run, src)
        output = work / (key + ".diff")
        if not output.exists():
            with output.open("x") as f:
                f.write(patch)
        if output.is_symlink() or output.read_text() != patch:
            raise ValueError("proposal changed")
        candidate.preflight(src, Path(tmp))
        build = candidate.isolated(src, Path(tmp), [
            "-I", str(src / "scripts/goal_install.py"), "plugin", "--output", "{private-tmp}/package",
        ])
        tests = [*spec["tests"], *spec["protect"]]
        result = dict(E0=build.returncode == 0, E1=repairs.verify_controls(src, Path(tmp), tests),
                      patch_sha=digest(patch), engine=candidate.identity(src), tree=tree(src))
        if baseline is not None:
            check = challenges.assess(src, Path(tmp), spec, parent=baseline)
            result["counterexamples"] = dict(parent=baseline, candidate=check)
            result["E1"] &= check["passed"]
        if not result["E0"] or not result["E1"]:
            return result
        publish(src, work / ("source-" + key), result["tree"])
        return result


def _previous_channels(flow, folder, panel, guards):
    """An extension alone cannot prove a change. The request itself may select the same method."""
    work = flow.state.root
    previous = flow.predecessor(flow.pointer()["origin"])["previous"]
    versions.verify(work, previous)
    package = work / "builds" / previous / "cc-haha"
    inputs = {k: [read(folder / k / "task.json")["objective"], {panel[k]["input"]: panel[k]["source_sha"]}]
              for k in guards}
    probe = (
        "from pathlib import Path\nimport json,sys\nfrom scripts.goal_evidence import options\n"
        "print(json.dumps({k:options(Path.cwd(),request,files)['channel'] "
        "for k,(request,files) in json.loads(sys.argv[1]).items()}))"
    )
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        candidate.preflight(package, Path(tmp))
        observed = candidate.isolated(package, Path(tmp), ["-c", probe, json.dumps(inputs, sort_keys=True)])
    if observed.returncode:
        raise ValueError("unavailable predecessor action")
    before = json.loads(observed.stdout)
    if set(before) != set(guards) or not all(method in channels.CHANNELS for method in before.values()):
        raise ValueError("incomplete predecessor action")
    return dict(previous=previous, before=before)


def _trial(flow, parent, child, config, key, spec, proof, initial, row, applied):
    """Only byte-reconstructible changes get a field run. A proposal cannot authorize itself."""
    work, study = flow.state.root, spec["field"]
    panel = study["cases"]
    folder = Path(study["folder"])
    if channels.freeze_panel(folder) != panel:
        raise ValueError("business inputs changed")
    method, suffix = study["method"], study["suffix"]
    scope = channels.verify_scope(parent, child, method, suffix)
    if tree(child) != proof["tree"]:
        raise ValueError("candidate changed before field work")
    trial = dict(engine=proof["engine"], tree=proof["tree"],
                 version=versions._stage(work, config["route_sha"], child))
    group = study["group"]
    plan = dict(**group, kind="correctness", primary="Z", shared=False, must_report=True,
                inputs={k: panel[k]["input_sha"] for k in group["cases"]}, method=method, suffix=suffix,
                guard_suffixes={k: channels.signature(panel[k])[1] for k in group["guards"]},
                model=config["route"]["model"], trial_route=config["route"], route_sha=config["route_sha"],
                commission=config["commission"], parent=initial["engine"], candidate=trial["engine"],
                development=row["receipt"], scope=scope)
    if applied:
        plan["use"] = dict(applied, patch=proof["patch_sha"],
                           **_previous_channels(flow, folder, panel, group["guards"]))
    elif ("isolated-adoption" in config["authority"] and len(group["cases"]) == len(group["guards"]) + 1):
        # Freeze before the first comparison. A full measurement or a test of
        # the previous change's contribution must still run its entire panel.
        plan["stop_on_qualified_parent"] = True
    plan["sha"] = digest(plan)
    improve.fixed(work / (key + ".field.json"), plan)
    rows = {"parent": {}, "candidate": {}}
    checks = dict(E0=proof["E0"], E1=proof["E1"], development_gate=row["original_gate"],
                  independent=row["independent_pass"], trust=True, isolation=True, scope=scope)
    for pos, item in enumerate(group["cases"]):
        order = ("candidate", "parent") if pos % 2 else ("parent", "candidate")
        for label in order:
            src, arm = (child, trial) if label == "candidate" else (parent, initial)
            job = dict(case=folder / item, sha=plan["inputs"][item], plan=plan["sha"])
            rows[label][item] = _task(flow, f"compare-{key}-{label}-{item}", src, arm, job, config)
            if improve.qualified_baseline(plan, rows):
                return trial, plan, rows, checks
    return trial, plan, rows, checks


def _intervention(flow, key, stage, spec, config):
    """Post-switch work uses a new task. A replay of the comparison cannot confirm an install."""
    state, pointer = flow.state, flow.pointer()
    work, study = state.root, spec["field"]
    restoring = stage["phase"] == "restoring"
    case_id = study["restore" if restoring else "confirm"]
    name = ("restore-" if restoring else "confirm-") + key
    active = stage["parent" if restoring else "candidate"]
    if pointer["version"] != active["version"] or pointer["id"] != stage["activation"]:
        raise ValueError("changed provisional version")
    job = dict(case=Path(study["folder"]) / case_id, sha=study["cases"][case_id]["input_sha"],
               plan=digest([stage["plan"], stage["activation"], case_id]))
    row = _task(flow, name, work / active["source"], active, job, config)
    verified = bool(row["advice_calls"] and row["channel"] == study["cases"][case_id]["method"]
                    and facts(row)["Z"] is True and row.get("qualified") is True)
    with state.transaction():
        flow.guard(pointer)
        if verified:
            _observation(flow, name, row, config, "restored" if restoring else "confirmation",
                         dict(channel=row["channel"], calls=row["advice_calls"]))
            return _save(state, key, dict(stage, phase="done", active=active, confirmed=row["receipt"]))
        if restoring:
            return _save(state, key, dict(stage, phase="blocked-recovery", recovery=row["receipt"]))
        restored = flow.rollback(pointer, dict(failed_confirmation=row["receipt"]))
        return _save(state, key, dict(stage, phase="restoring", activation=restored, failure=row["receipt"],
                                      withdrawn_activation=pointer["id"], decision="rolled-back"))


def _save(state, key, value):
    state.guard()
    state.db.execute(
        "INSERT INTO trial_step(name,data) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET data=excluded.data",
        (key, json.dumps(value, sort_keys=True)),
    )
    return value


def enabled_work(diagnosis, key):
    """Keep only work that was actually blocked by this reproduced loss."""
    reproduced = {loss.get("test", loss["submission"]) for loss in diagnosis["losses"]
                  if loss["criterion"] == key and loss["reproduced"]}
    return {name: failed for name, failed in diagnosis["blocked"].items()
            if failed and set(failed) <= reproduced}


def contribution(pointer, steps, diagnosis):
    """Why could this version dispatch a repair that its predecessor could not?"""
    key = diagnosis["selected"]
    if not pointer["healthy"] or key in diagnosis["blocked"]:
        return None
    for stage in steps.values():
        required = stage.get("enabled", {}).get(key)
        if (required and stage["phase"] == "done" and stage.get("confirmed")
                and stage.get("activation") == pointer.get("origin", pointer["id"])
                and stage.get("candidate") and stage["candidate"] == stage.get("active")
                and stage["active"]["version"] == pointer["version"]
                and all(diagnosis["checks"].get(name) is True for name in required)):
            return dict(activation=pointer["id"], plan=stage["plan"], selected=key,
                        prerequisites=required, diagnosis=digest(diagnosis))
    return None


def _execute(flow, config, cases):
    work, state = flow.state.root, flow.state
    state.db.execute("CREATE TABLE IF NOT EXISTS trial_step(name TEXT PRIMARY KEY, data TEXT)")
    ledger.initialize(state.db)
    ledger.verify(work, state.db)
    ledger.diagnoses(work, state.db)
    current = config["base"]
    steps = {}
    for item in state.db.execute("SELECT * FROM trial_step ORDER BY rowid"):
        key, stage = item["name"], json.loads(item["data"])
        if stage["parent"] != current:
            raise ValueError("unexpected parent chain")
        steps[key] = stage
        if stage["phase"] == "done":
            current = stage.get("active", current)
    while True:
        improve.check_stop(work)
        pointer = flow.pointer()
        pending = next((k for k, r in steps.items() if r["phase"] != "done"), None)
        if pending:
            if steps[pending]["phase"] == "blocked-recovery":
                return dict(status=steps[pending]["phase"], steps=steps)
            stage = _intervention(flow, pending, steps[pending], cases[pending], config)
            current = stage.get("active", current)
            steps[pending] = stage
            continue
        if current["version"] != pointer["version"]:
            raise ValueError("active version disagrees with source chain")
        source = work / current["source"]
        checkpoint(source, work, current)
        remaining = {k: v for k, v in cases.items() if k not in steps}
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            diagnosis = repairs.diagnose(source, remaining, Path(tmp))
        if not steps and (work / "audit.json").exists():
            improve.fixed(work / "audit.json", dict(source=development_digest(source), cases=digest(cases),
                                                    diagnosis=diagnosis))
        improve.fixed(work / f"diagnosis-{len(steps)}.json", diagnosis)
        ledger.bind_diagnosis(state, len(steps), diagnosis)
        key = diagnosis["selected"]
        if not key:
            return dict(status="idle", diagnosis=diagnosis, steps=steps)
        spec = cases[key]
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            baseline = challenges.assess(source, Path(tmp), spec)
        if baseline is not None:
            improve.fixed(work / (key + ".counterexamples.json"), baseline)
        controls = {"challenge_sha": digest(baseline)} if baseline else {}
        flow.guard(pointer)
        row = _source_job(flow, key, source, current, spec, config)
        flow.guard(pointer)
        job = "repair-" + key
        attempts = {job: row}
        feedback = repairs.regression(source, spec, work / job, row, diagnosis["checks"])
        record = work / (key + ".regression.json")
        if feedback:
            improve.fixed(record, feedback)
            raw = (work / job / "project/repair.txt").read_bytes()
            flow.guard(pointer)
            row = _source_job(flow, key, source, current, spec, config, correction=(feedback, raw))
            flow.guard(pointer)
            job = "correct-" + key
            if row["receipt"] == feedback["receipt"]:
                raise ValueError("repeated initial receipt")
            attempts[job] = row
        elif record.exists() or (work / f"correct-{key}.intent.json").exists():
            raise ValueError("correction no longer supported by the registered regression")
        # Never let the second outcome erase the first attempt or its cost.
        records = {name: dict(facts(r), receipt=r["receipt"], state=r.get("state"), failure_kind=r.get("failure_kind"),
                              seconds=r.get("seconds"), observed_seconds=r.get("observed_seconds"), cost=r.get("cost"))
                   for name, r in attempts.items()}
        stage = dict(**controls, phase="done", parent=current, receipt=row["receipt"], decision="retain-parent",
                     regression=feedback, attempts=records, development=metrics(list(attempts.values()), len(attempts)),
                     original_gate=row["original_gate"], independent=row["independent_pass"],
                     zero_intervention=facts(row)["Z"], activated=False,
                     native_state=row.get("state"), interventions=row.get("extra_interventions"),
                     permissions=row.get("permission_requests"),
                     seconds=row.get("seconds"), cost=row.get("cost"))
        if not row["qualified"] or facts(row)["Z"] is not True:
            with state.transaction():
                flow.guard(pointer)
                reason = ("native failure: output-limit" if row.get("failure_kind") == "output-limit"
                          else "unqualified development")
                steps[key] = _save(state, key, dict(stage, reason=reason))
            continue
        proof = _check_source(source, spec, work / job, work, key, baseline=baseline)
        stage.update(proof=proof)
        applied = contribution(pointer, steps, diagnosis)
        if (proof["E0"] and proof["E1"] and "field" in spec):
            child = work / ("source-" + key)
            trial, plan, rows, checks = _trial(flow, source, child, config, key, spec, proof, current, row, applied)
            trial["source"] = child.name
            evaluated = improve.compare(plan, rows, checks)
            stage.update(candidate=trial, plan=plan["sha"], E2=evaluated["E2"], decision=evaluated["decision"],
                         enabled=enabled_work(diagnosis, key), evaluation=evaluated)
        else:
            stage.update(reason="protected tests failed" if not proof["E1"] or not proof["E0"]
                         else "source proposal only; independent field evidence and review required")
        with state.transaction():
            flow.guard(pointer)
            original = current == config["base"] and not pointer["healthy"]
            if proof["E0"] and proof["E1"]:
                role = "baseline" if original else "continuation"
                stage.update(role=role, prerequisite=applied)
                _observation(flow, job, row, config, role,
                             dict(selected=key, patch=proof["patch_sha"]), applied=applied)
            if "candidate" in stage and "isolated-adoption" in config["authority"]:
                outcome = flow.decide(flow.pointer(), trial["version"], plan, rows, checks)
                if outcome["decision"] != stage["decision"]:
                    raise ValueError("independent assessments disagree")
                if outcome.get("consumption"):
                    stage.update(role="development", applied_change=outcome["consumption"])
                if outcome["activation"]:
                    stage.update(activated=True, phase="confirming", activation=outcome["activation"])
                elif outcome.get("hold"):
                    stage["reason"] = outcome["hold"]
            steps[key] = _save(state, key, stage)


def run(work, path, model, *, adopt=False, audit_only=False, review_model=None, probes=None):
    """One foreground invocation. An immutable plan authorizes only its own private work directory."""
    work = Path(work).expanduser().absolute()
    path = Path(path).expanduser().absolute()
    if (work.resolve() != work or path.resolve() != path or work.is_relative_to(ROOT)
            or ROOT.is_relative_to(work) or path.is_relative_to(work)):
        raise ValueError("separate private work directory required")
    if probes is not None and adopt:
        raise ValueError("historical nominations cannot authorize activation")
    cases = configuration(path, probes=probes)
    authority = ["develop-copy", "isolated-evaluation"]
    if any("on_regression" in case for case in cases.values()):
        authority.append("correct-new-regression")
    if adopt:
        authority.extend(["isolated-adoption", "rollback"])
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    if work.stat().st_mode & 0o077 or any(p.is_symlink() for p in work.iterdir()):
        raise ValueError("private trial storage required")
    if audit_only and (work / "commission.json").exists():
        return ledger.inspect(work, cases)
    with (work / "owner.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another owner is already running this trial") from exc
        improve.check_stop(work)
        if audit_only:
            if (work / "commission.json").exists():
                return ledger.inspect(work, cases)
            # A fresh diagnostic never needs a profile, a package or an activation.
            checksum = development_digest(ROOT)
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                diagnosis = repairs.diagnose(ROOT, cases, Path(tmp))
            if checksum != development_digest(ROOT) or configuration(path, probes=probes) != cases:
                raise ValueError("changed audit inputs")
            improve.fixed(work / "audit.json", dict(source=checksum, cases=digest(cases), diagnosis=diagnosis))
            return dict(status="audited", diagnosis=diagnosis, diagnoses=[diagnosis], dispatched=False, steps={})
        route = trial_route.binding(model)
        if not route:
            raise ValueError("a named, pinned trial route is required")
        if review_model and (trial_route.binding(review_model) or {}).get("provider") != route["provider"]:
            raise ValueError("reviewer must be available in the same isolated profile")
        frozen = improve.fixed(work / "commission.json", dict(
            version=1, control=development_digest(ROOT), authority=authority, cases=cases,
            route=route, review_model=review_model, parent=candidate.identity(ROOT)))
        route_sha = digest([route, review_model])
        initial = work / "base"
        _publish_copy(ROOT, initial)
        version = versions.stage(work, route_sha)
        config = dict(mode="recursive", id=work.name, bootstrap=version, authority=authority,
                      route=route, review_model=review_model, continuation={}, route_sha=route_sha,
                      base=dict(source="base", version=version, engine=frozen["parent"], tree=tree(initial)),
                      commission=digest(frozen))
        state = State(work, config)
        try:
            state.acquire()
            flow = Lineage(state)
            if not flow.current():
                flow.bootstrap(version)
            result = _execute(flow, config, cases)
            if development_digest(ROOT) != frozen["control"] or configuration(path, probes=probes) != cases:
                raise ValueError("changed control or cases")
            return dict(result, lineage=flow.report(), authority=authority, scope="isolated-trial",
                        diagnoses=ledger.diagnoses(work, state.db),
                        returns=ledger.verify(work, state.db))
        finally:
            state.db.close()
