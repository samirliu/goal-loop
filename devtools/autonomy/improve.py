"""Run a finite, restartable improvement commission outside the installation.

No daily pointer or production files are writable. Interventions affect only
ordinary advice or its presentation. Only an operator-approved panel may contain
grading programs. Exported histories supply data, never code or model prompts.
"""

import fcntl
import os
from pathlib import Path
import subprocess

from scripts.goal_model_route import digest
from devtools import trial_route

from . import actions, candidate, channels, engineering, episodes, field, promotion
from .artifacts import development_digest, tree, development_files
from .engineering import UnresolvedCall, create
from .evaluate import facts, metrics, timing_summary
from .hosts import ROOT, cc_command
from .supervisor import read


class WaitingQuota(UnresolvedCall):
    """A known provider limit. Do not repeat the operation or switch routes."""


def check_stop(work):
    if (work / "STOP").exists() or (work / "STOP").is_symlink():
        raise InterruptedError("stopped before next request")


def hold_reason(state, permissions, interventions, failure=None):
    if state == "native-error":
        return "native failure: " + (
            failure if failure in {"quota", "unsupported", "transient", "output-limit"} else "unknown"
        )
    if permissions or interventions or state == "needs-intervention":
        return "requires intervention"
    if state != "completed":
        return "no verified native completion"


def raise_hold(key, reason):
    error = WaitingQuota if reason == "native failure: quota" else UnresolvedCall
    raise error(f"{key}: {reason}")


def fixed(path, data):
    if path.is_symlink():
        raise ValueError("redirected record")
    if path.exists():
        if read(path) != data:
            raise ValueError("changed frozen record " + path.name)
    else:
        create(path, data)
    return data


def field_run(work, case, key, source, build, model, expected, *, plan_sha=None, efficiency=False,
              repair=False, review_model=None, recursive_field=False):
    """Persist intent before a paid call. A lost return cannot grant another call."""
    out = work / key
    operation = work / (key + ".intent.json")
    held = work / (key + ".hold.json")
    intent = dict(key=key, build=build, case=expected, model=model, driver=development_digest(source))
    route = trial_route.binding(model)
    if route:
        intent["trial_route"] = route
    if plan_sha:
        intent["plan_sha"] = plan_sha
    if efficiency:
        intent["measurement"] = "qualified-delivery-seconds"
    if repair:
        intent["role"] = "repair"
    if recursive_field:
        if repair or efficiency:
            raise ValueError("mixed field roles")
        intent["role"] = "recursive-field"
    if review_model:
        intent["review_model"] = review_model
    if tree(case) != expected or candidate.identity(source) != build:
        raise ValueError("trial identity changed")
    if not repair and (preserved := field.preserved_files(case)):
        intent["preserved_files"] = preserved
    if held.exists() or held.is_symlink():
        if held.is_symlink() or not operation.is_file() or read(held)["intent"] != digest(intent):
            raise ValueError("unbound pending call")
        fixed(operation, intent)
        pending = read(held)
        if "result" in pending:
            result_path = out / "result.json"
            if (result_path.resolve() != result_path or not result_path.is_file()
                    or pending["result"] != digest(read(result_path))):
                raise UnresolvedCall(key + ": held result missing or changed")
        raise_hold(key, pending["reason"])
    if operation.exists():
        fixed(operation, intent)
        if not (out / "result.json").is_file():
            raise UnresolvedCall("unresolved native call " + key)
    else:
        if out.exists() or out.is_symlink():
            raise ValueError("unexpected native workspace")
        check_stop(work)
        # Match the live driver's ownership precondition before consuming
        # an intent. A later missing receipt must still forbid redispatch.
        owner = work / "commission.json"
        if (work.resolve() != work or out.parent != work or owner.is_symlink() or not owner.is_file()
                or os.environ.get("GOAL_DEVELOPMENT_SCOPE")):
            raise ValueError("unbound improvement owner")
        create(operation, intent)
        command = cc_command(case, out, model)
        # The owner binds the approved build before the host sees any input.
        command[2] = str(source / "devtools/cc_haha_live_task.py")
        if review_model:
            command.extend(["--review-model", review_model])
        with (work / (key + ".log")).open("xb") as stream:
            done = subprocess.run(
                [*command, "--mapped-shell"],
                cwd=source,
                stdout=stream,
                stderr=stream,
                env=dict(os.environ, GOAL_FIELD_SCOPE=str(work), GOAL_IMPROVEMENT_CONTROL=str(work)),
            )
        if (out / "cancelled.json").is_file():
            raise InterruptedError("stopped native call " + key)
        if done.returncode not in (0, 1):
            reason = "abnormal native exit"
            fixed(held, dict(intent=digest(intent), exit=done.returncode, reason=reason))
            raise UnresolvedCall(key + ": " + reason)
        if not (out / "result.json").is_file():
            raise UnresolvedCall("missing native result " + key)
    if development_digest(source) != intent["driver"] or tree(case) != expected:
        raise ValueError("mutable case or evaluator")
    fixed(operation, intent)
    result = read(out / "result.json")
    hold = hold_reason(
        result["state"],
        result["permission_requests"],
        result["extra_interventions"],
        result.get("failure_kind"),
    )
    if hold and not ((repair or recursive_field) and field.confirmed_nondelivery(out, result, repair=repair)):
        fixed(held, dict(intent=digest(intent), result=digest(result), reason=hold))
        raise_hold(key, hold)
    receipt = field.observe(case, out, build, model, efficiency=efficiency, repair=repair, review_model=review_model,
                            preserved=intent.get("preserved_files", ()))
    if receipt.get("trial_route") != route:
        raise ValueError("changed provider or response identity")
    if plan_sha:
        receipt["plan_sha"] = intent["plan_sha"]
    return fixed(work / (key + ".receipt.json"), receipt)


def bind_versions(parent, child, method, suffix, proof):
    """Reconstruct the entire allowed diff before *each* invocation of a candidate package."""
    if not (
        proof["validation_frozen"] is True
        and proof["E0"] is True
        and proof["E1"] is True
        and proof["activated"] is False
        and proof["parent"] == candidate.identity(parent)
        and candidate.identity(child) == proof["candidate"]
        and proof["parent"] != proof["candidate"]
        and development_digest(parent) == development_digest(ROOT)
    ):
        raise ValueError("invalid validation or version")
    # Reject extra modules, hidden startup files, symlinks, mode changes and modified drivers.
    # tree() also rejects unexpected filesystem object types.
    inventory = {k for k, _ in development_files(ROOT)}
    target = actions.TARGET if suffix is None else channels.TARGET
    for root in (parent, child):
        tree(root)
        if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} != inventory:
            raise ValueError("unexpected candidate file")
    for name in inventory:
        a, b = parent / name, child / name
        if a.stat().st_mode != b.stat().st_mode or (
            name != target and a.read_bytes() != b.read_bytes()
        ):
            raise ValueError("unauthorized candidate change")
    if suffix is None:
        return actions.verify_scope(parent, child, method)
    return channels.verify_scope(parent, child, method, suffix)


def qualified_baseline(plan, rows):
    """An isolated correctness adoption requires an affected Q failure to turn into a pass."""
    if (plan.get("stop_on_qualified_parent") is not True or plan["kind"] != "correctness"
            or plan["primary"] != "Z" or "use" in plan or not plan["guards"]
            or set(rows) != {"parent", "candidate"} or rows["candidate"]):
        return False
    affected = [key for key in plan["cases"] if key not in plan["guards"]]
    if len(affected) != 1 or list(rows["parent"]) != affected:
        return False
    key, = affected
    row = rows["parent"][key]
    return (row.get("qualified") is True and facts(row)["Z"] is True
            and row.get("plan_sha") == plan["sha"] and row.get("input_sha") == plan["inputs"][key]
            and row.get("engine_sha") == plan["parent"])


def compare(plan, rows, proofs):
    """Method correctness and paired delivery gains have different denominators."""
    keys = plan["cases"]
    before, after = rows["parent"], rows["candidate"]
    if any(set(side) != set(keys) for side in (before, after)):
        if qualified_baseline(plan, rows):
            return dict(E2=None, decision="unproven", reason="sole affected parent already qualified",
                        not_run={label: [key for key in keys if key not in side] for label, side in rows.items()})
        return dict(E2=None, decision="unproven", reason="missing registered comparisons")
    route = plan["route_sha"]
    sessions = set()
    used = set()
    manifests = []
    matched = {}
    compared = []
    if set(rows) != {"parent", "candidate"}:
        raise ValueError("unrecognized version")
    for label, side in (("parent", before), ("candidate", after)):
        sample = side[keys[0]]
        manifests.append(
            dict(
                engine_sha=plan[label],
                route_sha=route,
                package_sha={"cc-haha": sample["package_sha"]},
                adapter_sha={"cc-haha": sample["adapter_sha"]},
            )
        )
        checked = {}
        for key, row in side.items():
            if not (
                row["engine_sha"] == plan[label]
                and row.get("plan_sha") == plan["sha"]
                and row["input_sha"] == plan["inputs"][key]
                and row["session"] not in sessions
                and row["control_run"] not in used
                and row["requested_model"] == row["resolved_model"] == plan["model"]
                and row.get("trial_route") == plan.get("trial_route")
                and row["native_receipt"]["session"] == row["session"]
                and row["host"] == "cc-haha"
                and row["entry_mode"] == "ordinary"
                and row["package_sha"] == sample["package_sha"]
                and row["adapter_sha"] == sample["adapter_sha"]
            ):
                raise ValueError("changed input, model, receipt or package")
            sessions.add(row["session"])
            used.add(row["control_run"])
            checked[key] = dict(row, route_sha=route, build=row["package_sha"], verified=True)
        compared.append(checked)
    if manifests[0]["adapter_sha"] != manifests[1]["adapter_sha"]:
        raise ValueError("host entry changed")
    if plan["kind"] == "efficiency":
        return efficiency_decision(plan, compared, manifests, proofs)
    for key in keys:
        old, new = before[key], after[key]
        guard = key in plan["guards"]
        expected = plan["method"]
        observable = all(r["channel"] and r["advice_calls"] for r in (old, new))
        matched[key] = (
            (old["channel"] == (expected if guard else "direct") and new["channel"] == expected)
            if observable
            else None
        )
        compared[1][key]["triggered"] = bool(not guard and matched[key])
    healthy = all(facts(row)["Z"] is True and row["qualified"] is True for row in after.values())
    complete = all(x is not None for x in matched.values())
    e2 = healthy and all(matched.values()) if complete else None
    assessment = promotion.assessment(plan, *compared, *manifests, dict(proofs, E2=e2))
    if any(
        facts(before[k])["Q"] and facts(after[k])["Q"] is False or k in plan["guards"] and matched[k] is False
        for k in keys
    ):
        assessment = dict(decision="reject", reason="protected regression")
    if e2 and assessment["decision"] == "unproven" and all(facts(r)["Z"] for r in before.values()):
        assessment["reason"] = "advice improved but all paired parent deliveries already succeeded"
    return dict(E2=e2, matched=matched, **assessment)


def efficiency_decision(plan, compared, manifests, proofs):
    before, after = compared
    keys = plan["cases"]
    if (plan["primary"] != "seconds" or plan.get("minimum_gain_percent") != 10
            or plan.get("denominator") != "qualified-deliveries" or plan.get("protect") != ["I", "Q", "Z"]
            or not plan.get("alternate_order") or not plan["guards"]):
        raise ValueError("changed efficiency criterion")
    matched = {k: actions.witness(plan["method"], before[k], after[k]) for k in keys}
    affected = set(keys) - set(plan["guards"])
    e2 = (any(matched[k] for k in affected) if None not in matched.values() else None)
    extra = {}
    citation_regression = False
    if plan["method"] == "review-handoff":
        if plan.get("handoff_guards") != actions.HANDOFF_GUARDS:
            raise ValueError("changed handoff guard")
        old, new = [actions.review_counts(rows) for rows in compared]
        extra["review_counts"] = dict(parent=old, candidate=new)
        if not old or not new or new["inline"] != new["initial"]:
            e2 = None
        else:
            citation_regression = new["missing_pass_file"] > old["missing_pass_file"]
            if e2 is True:
                e2 = new["extra_evidence_reads"] < old["extra_evidence_reads"]
    for k in keys:
        after[k]["triggered"] = k in affected and matched[k] is True
    stats = [metrics(list(side.values()), len(keys)) for side in compared]
    paired = {k: dict(parent=before[k]["seconds"], candidate=after[k]["seconds"],
                      parent_q=facts(before[k])["Q"], candidate_q=facts(after[k])["Q"]) for k in keys}
    decision = promotion.assessment(plan, *compared, *manifests, dict(proofs, E2=e2))
    if citation_regression:
        decision = dict(decision="reject", reason="more supplements for unsupported PASS citations")
    if any(facts(before[k])[metric] is True and facts(after[k])[metric] is False
           for k in plan["guards"] for metric in plan["protect"]):
        decision = dict(decision="reject", reason="protected regression")
    elif e2 is not True and decision["decision"] == "unproven":
        decision["reason"] = "unverified change in the selected action"
    return dict(E2=e2, matched=matched, paired=paired, metrics=dict(parent=stats[0], candidate=stats[1]),
                timing=timing_summary(paired, *stats), **extra, **decision)


def evaluation(plan, panel, method, suffix, proof):
    if plan.get("kind") == "efficiency":
        cases = actions.protocol(panel, plan["retired"])
        if cases != plan["protocol"] or method not in actions.ACTIONS or suffix is not None:
            raise ValueError("changed measurement or intervention")
    else:
        group = channels.panels_for(panel, method, suffix)
        cases = dict(**group, kind="correctness", primary="Z") if group else None
    if not cases:
        raise ValueError("missing protected cases")
    data = dict(
        **cases,
        shared=False,
        must_report=True,
        inputs={k: panel[k]["input_sha"] for k in cases["cases"]},
        model=plan["model"],
        route_sha=plan["route_sha"],
        method=method,
        suffix=suffix,
        trial_route=plan.get("trial_route"),
        parent=proof["parent"],
        candidate=proof["candidate"],
        commission=digest(plan),
    )
    return dict(data, sha=digest(data))


def assess(work, panel_path, plan, trial, index):
    stage = work / f"check-{index}"
    frozen = read(trial / "freeze.json")
    decision = read(trial / "decision.json")
    efficiency = plan.get("kind") == "efficiency"
    capability = actions if efficiency else channels
    if (
        frozen.get("evaluation") != digest(plan)
        or frozen["target"] != capability.TARGET
        or frozen["model"] != plan["model"]
        or frozen.get("trial_route") != plan.get("trial_route")
        or frozen["parent"] != plan["parent"]
        or not decision["qualified"]
        or decision["activated"]
    ):
        raise ValueError("unbound assessment")
    if efficiency:
        method = frozen["test"].removeprefix("action.")
        if method not in actions.ACTIONS or frozen["test"] != "action." + method:
            raise ValueError("unregistered action")
        suffix = None
    else:
        _, method, extension = frozen["test"].split(".")
        suffix = "." + extension
    if not stage.exists():
        proof = candidate.validate(ROOT, trial, stage, capability.GUARDS)
    elif not (stage / "verdict.json").exists():
        raise UnresolvedCall("incomplete protected replay; no redispatch")
    else:
        try:
            current, returned, archive = candidate.development_inputs(ROOT, trial, capability.GUARDS)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise UnresolvedCall("development evidence missing or changed; no redispatch") from error
        if archive is None or current != frozen or returned != decision:
            raise UnresolvedCall("inconsistent development return; no redispatch")
        proof = read(stage / "verdict.json")
    if not proof or not proof.get("E0") or not proof.get("E1"):
        return dict(decision="reject", reason="build or protected replay failed", activated=False)
    parent, child = stage / "parent", stage / "candidate"
    version = read(stage / "plan.json")
    if (
        not decision["original_gate"]
        or not decision["independent"]
        or version["tests"] != [frozen["test"], *capability.GUARDS]
        or [(p["scope"], p["case"], p["exit"]) for p in proof["proofs"]]
        != [
            ("parent", "counterexample", 1),
            ("candidate", "build", 0),
            ("candidate", "counterexample", 0),
            ("candidate", "neighbors", 0),
        ]
        or version["signature"] != decision["proposal_sha"]
        or version["candidate"] != proof["candidate"]
        or version["source"] != tree(parent)
        or version["parent"] != plan["parent"]
        or field.file_sha(child / capability.TARGET) != decision["after"]["input_sha"]
        or any(field.file_sha(stage / p["log"]) != p["sha"] for p in proof["proofs"])
    ):
        raise ValueError("validation drift")
    field_plan = fixed(stage / "field.json", evaluation(plan, plan["panel"], method, suffix, proof))
    rows = {"parent": {}, "candidate": {}}
    for position, key in enumerate(field_plan["cases"]):
        # Balance invocation order within a pair. Never substitute another case.
        for label in ["parent", "candidate"] if position % 2 == 0 else ["candidate", "parent"]:
            scope = bind_versions(parent, child, method, suffix, proof)
            print("ordinary", index, label, key, flush=True)
            rows[label][key] = field_run(
                work,
                panel_path / key,
                f"run-{index}-{label}-{key}",
                stage / label,
                proof[label],
                plan["model"],
                field_plan["inputs"][key],
                plan_sha=field_plan["sha"],
                efficiency=efficiency,
            )
    bind_versions(parent, child, method, suffix, proof)
    judged = compare(
        field_plan,
        rows,
        dict(
            E0=proof["E0"],
            E1=proof["E1"],
            development_gate=decision["original_gate"],
            independent=decision["independent"],
            isolation=proof["validation_frozen"],
            trust=bool(scope),
        ),
    )
    return dict(
        **judged,
        parent=proof["parent"],
        candidate=proof["candidate"],
        scope=scope,
        original_gate=decision["original_gate"],
        independent=decision["independent"],
        E0=True,
        E1=True,
        E3=None,
        E3_required=False,
        activated=False,
        plan=field_plan["sha"],
        rows=rows,
    )


def exports(path, panel):
    """An explicit owner index lets independent projects keep their original absolute bindings."""
    if not path or not path.is_file():
        return {}
    registered = read(path)
    if not isinstance(registered, dict) or set(registered) != {k for k,v in panel.items() if v["role"] == "discover"}:
        raise ValueError("incomplete discovery index")
    for value in registered.values():
        source = Path(value)
        if not source.is_dir() or source.resolve() != source:
            raise ValueError("redirected discovery run")
    return registered


def execute(work, panel_path, objective, model, limit, observations=None, *, prior=(), efficiency=False):
    """One owner, one original panel, no backfill. Reopening the same work path reconciles receipts."""
    import tempfile

    os.umask(0o077)
    work = work.resolve()
    panel_path = panel_path.resolve(strict=True)
    prior = [path.resolve(strict=True) for path in prior]
    if (
        work.is_relative_to(ROOT)
        or ROOT.is_relative_to(work)
        or panel_path.is_relative_to(work)
        or work.is_relative_to(panel_path)
        or any(work.is_relative_to(path) or path.is_relative_to(work) for path in prior)
        or not objective.strip()
        or limit is not None
        and (type(limit) is not int or limit < 1)
    ):
        raise ValueError("separate private work and panel directories required")
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
    if work.stat().st_mode & 0o077 or (work / "owner.lock").is_symlink():
        raise ValueError("private experiment owner required")
    with (work / "owner.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        panel = channels.freeze_panel(panel_path, efficiency=efficiency)
        index_paths = exports(observations, panel)
        retired = channels.retired_cases(panel, prior)
        capability = actions if efficiency else channels
        protocol = actions.protocol(panel, retired) if efficiency else None
        available, skipped, reserved = set(), {}, {}
        for key, row in panel.items():
            if efficiency or row["role"] != "discover":
                continue
            signature = channels.signature(row)
            group = channels.panels_for(panel, *signature)
            if not group:
                skipped[key] = dict(reason="missing-independent-panel", method=row["method"])
            elif key in retired["cases"] or set(group["cases"]).intersection(retired["cases"]):
                skipped[key] = dict(reason="exposed-panel", method=row["method"])
            else:
                for case in group["cases"]:
                    if reserved.setdefault(case, signature) != signature:
                        raise ValueError("held-out case shared across repairs")
                available.add(signature)
        # Exhausting a panel can never authorize another sample or another
        # attempt at the same hypothesis. An empty panel records a wait.
        if efficiency:
            if limit not in (None, 1):
                raise ValueError("one intervention per unexposed efficiency panel")
            limit = 1
        elif limit is None:
            limit = max(1, len(available))
        source = candidate.identity(ROOT)
        route = trial_route.binding(model)
        original = digest(dict(host="cc-haha", entry="ordinary", shell="mapped", model=model, trial_route=route))
        plan = fixed(
            work / "commission.json",
            dict(
                schema_version=1,
                objective=objective,
                parent=source,
                control=development_digest(ROOT),
                source="experiment",
                authority=["develop-copy", "isolated-evaluation"],
                target=capability.TARGET,
                method="observed ordinary decision" if efficiency else "observed evidence channel",
                primary="seconds" if efficiency else "Z",
                **(dict(protocol=protocol, kind="efficiency") if efficiency else {}),
                limit=limit,
                model=model,
                trial_route=route,
                route_sha=original,
                guards=list(capability.GUARDS),
                panel=panel,
                retired=retired,
                observations=str(observations) if observations else None,
                **({"exports": index_paths} if index_paths else {}),
                selection=("one observed decision on two independent deliveries, one presentation rule"
                           if efficiency else "matched discovery and blinded pair, one additive advisory suffix per change"),
                activation=False,
            ),
        )
        check_stop(work)
        rows = {}
        for k, definition in panel.items():
            if definition["role"] != "discover" or k in skipped:
                continue
            if observations is None:
                rows[k] = field_run(
                    work, panel_path / k, "baseline-" + k, ROOT, source, model, definition["input_sha"],
                    **({"efficiency": True} if efficiency else {}),
                )
            else:
                # An older verified run can nominate work. Only a new counterexample
                # on this parent can dispatch it; it cannot replace a paired live run.
                sources = ([Path(index_paths[k])] if index_paths else
                           [observations / label for label in (k, "baseline-" + k)])
                matches = [path for path in sources if path.is_dir() and path.resolve() == path]
                if len(matches) != 1:
                    raise ValueError("missing or ambiguous discovery export")
                source_run = matches[0]
                historical_build = read(source_run / "freeze.json")["build"]
                rows[k] = field.observe(panel_path / k, source_run, historical_build, model, efficiency=efficiency)
            if rows[k].get("trial_route") != route:
                raise ValueError("discovery route differs from commission")
        if len({r["session"] for r in rows.values()}) != len(rows):
            raise ValueError("duplicate observations")
        fixed(work / "baseline.json", rows)
        losses = None
        if efficiency:
            losses = episodes.ledger(item for row in rows.values() for item in row["episode"]["losses"])
            fixed(work / "episodes.json", losses)
        with tempfile.TemporaryDirectory(dir=work) as temp:
            probes, notes = capability.discover(panel, rows, Path(temp) / "probes")
            fixed(work / "diagnosis.json", {**notes, **skipped})
            previous = [trial for root in prior for trial in sorted(root.glob("development-*"))
                        if efficiency and (trial / "decision.json").is_file() and (trial / "episodes.json").is_file()]
            decisions = []
            for index in range(1, limit + 1):
                if (development_digest(ROOT) != plan["control"]
                        or channels.freeze_panel(panel_path, efficiency=efficiency) != panel
                        or index_paths != exports(observations, panel)):
                    raise ValueError("changed owner, source or panel")
                trial = work / f"development-{index}"
                if not trial.exists():
                    check_stop(work)
                    engineering.develop(
                        trial,
                        objective,
                        probes,
                        model=model,
                        closed=engineering.consumed(previous),
                        guards=capability.GUARDS,
                        evaluation=digest(plan),
                        episodes=losses,
                        private=[panel_path, *prior, *index_paths.values()] + ([observations] if observations else []),
                    )
                elif not (trial / "decision.json").exists():
                    raise UnresolvedCall("unresolved development; no redispatch")
                decision = read(trial / "decision.json")
                if decision["status"] == "waiting":
                    decisions.append(decision)
                    break
                previous.append(trial)
                engineering.consumed(previous)
                if decision["qualified"]:
                    outcome = assess(work, panel_path, plan, trial, index)
                else:
                    hold = hold_reason(
                        decision["native_state"],
                        decision["permission_requests"],
                        decision["interventions"],
                        decision.get("failure_kind"),
                    )
                    outcome = dict(
                        decision="waiting" if hold else "retain-parent",
                        reason=hold or "development not qualified",
                        activated=False,
                    )
                fixed(work / f"assessment-{index}.json", outcome)
                if outcome["decision"] == "waiting":
                    raise_hold(trial.name, outcome["reason"])
                decisions.append({k: v for k, v in outcome.items() if k != "rows"})
                if outcome["decision"] in ("eligible", "reject"):
                    break
        if (development_digest(ROOT) != plan["control"]
                or channels.freeze_panel(panel_path, efficiency=efficiency) != panel
                or index_paths != exports(observations, panel)):
            raise ValueError("source or panel changed")
        return fixed(
            work / "result.json",
            dict(
                parent=source,
                commission=digest(plan),
                decisions=decisions,
                activated=False,
                source="experiment",
            ),
        )
