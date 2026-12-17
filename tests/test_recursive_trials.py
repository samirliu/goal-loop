"""Regression tests for the isolated, opt-in development lineage."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtools.autonomy import versions
from devtools.autonomy.state import State
from scripts.goal_model_route import digest


class TrialLineage(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.route = digest("fixed")
        self.base = versions.stage(self.root, self.route)
        self.route_info = dict(provider="test", model="dev")
        self.state = State(self.root, dict(id="trial", continuation={}, mode="recursive", bootstrap=self.base,
                                          route=self.route_info, authority=["isolated-adoption", "rollback"],
                                          commission=digest("frozen")))
        self.addCleanup(self.state.db.close)
        self.state.acquire()
        self.registry = versions.Versions(self.state)

    def test_a_free_form_reason_cannot_authorize_a_recursive_switch(self):
        with self.assertRaises(ValueError):
            self.registry.switch(self.base, None, "bootstrap")

    def test_audit_rechecks_settled_calls_and_lists_pending_calls_without_reopening_them(self):
        from devtools.autonomy import trial_ledger as ledger
        from devtools.autonomy.lineage import Lineage

        Lineage(self.state)
        self.state.db.execute("CREATE TABLE trial_step(name TEXT PRIMARY KEY, data TEXT)")
        ledger.initialize(self.state.db)
        root, key = self.root, "repair-log"
        (root / "diagnosis-0.json").write_text('{"selected": "unverified"}')
        self.assertEqual(ledger.diagnoses(root, self.state.db), [])
        run = root / key
        for path in ("home/installed", "intake", "project", "package"):
            (run / path).mkdir(parents=True)
        row = dict(receipt=digest("native"), state="completed", permission_requests=0, observed_seconds=12.75,
                   user_submissions=1, extra_interventions=0, independent_pass=False)
        (root / (key+".receipt.json")).write_text(json.dumps(row))
        (root / (key+".intent.json")).write_text(json.dumps(dict(key=key)))
        (run / "result.json").write_text(json.dumps(dict(transcript=str(run / "home/raw.jsonl"))))
        (run / "freeze.json").write_text(json.dumps(dict(installed=str(run / "home/installed"))))
        names = ("session.json", "authorization.json", "native-ws.jsonl", "native-turn.json", "grade.py",
                 "independent-result.json", "home/raw.jsonl", "project/report", "home/installed/runtime",
                 "package/runtime", "intake/submission")
        for name in names:
            (run / name).write_text(name)
        ledger.bind(self.state, key, row)
        ledger.bind(self.state, key, row)
        (root / "confirmation.intent.json").write_text("{}")
        before = ledger.verify(root, self.state.db)
        self.assertEqual((before["calls"], before["unsettled"]), (1, ["confirmation"]))
        self.assertFalse(before["observations"][key]["I"])
        self.assertIsNone(before["permission_requests"])
        self.assertIsNone(before["extra_interventions"])
        self.assertIsNone(before["observed_seconds"])
        for name in names:
            with self.subTest(name=name):
                p = run / name
                p.write_text("changed")
                with self.assertRaisesRegex(ValueError, "changed native"):
                    ledger.verify(root, self.state.db)
                p.write_text(name)
        self.assertEqual(ledger.verify(root, self.state.db), before)
        held = root / "confirmation"
        held.mkdir()
        result = dict(permission_requests=1, extra_interventions=0, user_submissions=1,
                      state="needs-intervention", observed_seconds=82, qualified=False)
        (held / "result.json").write_text(json.dumps(result))
        (root/"confirmation.hold.json").write_text(json.dumps(dict(
            reason="requires intervention", intent=digest({}), result=digest(result))))
        report = ledger.verify(root, self.state.db)
        self.assertEqual(report["permission_requests"], 1)
        self.assertEqual(report["extra_interventions"], 0)
        self.assertEqual(report["user_submissions"], 2)
        self.assertEqual(report["unsettled"], ["confirmation"])
        self.assertEqual(report["holds"]["confirmation"]["observed_seconds"], 82)
        self.assertEqual(report["observed_seconds"], 94.75)
        self.assertNotIn("confirmation", report["observations"])
        (held/"result.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "changed held"):
            ledger.verify(root, self.state.db)
        (held/"result.json").write_text(json.dumps(result))
        self.state.db.execute("INSERT INTO trial_step VALUES (?,?)",
                              (key, json.dumps(dict(attempts={key: {"receipt": row["receipt"]}}))))
        self.state.db.execute("DELETE FROM trial_return")
        with self.assertRaisesRegex(ValueError, "missing settled"):
            ledger.verify(root, self.state.db)

    def test_read_only_audit_checks_the_derived_patch_source_and_comparison_plan(self):
        from devtools.autonomy import trial_ledger as ledger
        patch, folder = self.root / "demo.diff", self.root / "source-demo"
        folder.mkdir()
        output = folder / "runtime.py"
        patch.write_text("+example\n")
        output.write_text("example\n")
        plan = self.root / "demo.field.json"
        identity = digest(dict(cases=["one"]))
        plan.write_text(json.dumps(dict(cases=["one"], sha=identity)))
        stage = dict(proof=dict(patch_sha=digest(patch.read_text()), tree=ledger.tree(folder), E0=True, E1=True),
                     plan=identity)
        ledger.verify_proposal(self.root, "demo", stage)
        controls = self.root / "demo.counterexamples.json"
        parent = dict(count=3, inputs_sha=digest(["a","b","c"]), passed=False, failed=[1])
        controls.write_text(json.dumps(parent))
        stage["proof"]["counterexamples"] = dict(parent=parent, candidate=dict(parent, passed=True, failed=[]))
        ledger.verify_proposal(self.root, "demo", stage)
        candidate = stage["proof"]["counterexamples"]["candidate"]
        for mismatch in (dict(failed=[1]), dict(regressions=[2]), dict(passed=False)):
            original = candidate.copy()
            candidate.update(mismatch)
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(ValueError, "changed"):
                ledger.verify_proposal(self.root, "demo", stage)
            candidate.clear()
            candidate.update(original)
        for file in (patch, output, plan, controls):
            original = file.read_bytes()
            file.write_text("{}")
            with self.subTest(file=file.name), self.assertRaisesRegex(ValueError, "changed"):
                ledger.verify_proposal(self.root, "demo", stage)
            file.write_bytes(original)

    def test_identical_build_resumes_across_shell_umasks_and_keeps_legacy_metadata(self):
        manifest = self.root / "builds" / self.base / "manifest.json"
        saved = os.umask(0o077)
        try:
            manifest.chmod(0o644)  # older builds inherited this from the caller
            self.assertEqual(versions.stage(self.root, self.route), self.base)
            self.assertEqual(manifest.stat().st_mode & 0o777, 0o644)
            os.umask(0o022)
            route = digest("second")
            new = versions.stage(self.root, route)
            self.assertEqual((self.root / "builds" / new / "manifest.json").stat().st_mode & 0o777, 0o600)
            os.umask(0o077)
            self.assertEqual(versions.stage(self.root, route), new)
        finally:
            os.umask(saved)

    def test_replayed_control_revision_or_an_unhealthy_parent_cannot_activate(self):
        from devtools.autonomy.lineage import Lineage

        flow = Lineage(self.state)
        flow.bootstrap(self.base)
        pointer = flow.pointer()
        self.assertEqual(pointer["healthy"], False)
        self.state.control("pause")
        self.state.control("resume")
        with self.assertRaisesRegex(ValueError, "revision"):
            flow.guard(pointer)
        with self.assertRaisesRegex(ValueError, "healthy"):
            flow.guard(flow.pointer(), healthy=True)
        with self.assertRaisesRegex(ValueError, "unverified"):
            flow.confirm(flow.pointer(), self.root / "builds" / self.base / "cc-haha", {})
        self.assertFalse(flow.pointer()["healthy"])

    def test_stale_identity_and_unobserved_pointer_do_not_count_as_use(self):
        from devtools.autonomy.lineage import Lineage

        flow = Lineage(self.state)
        flow.bootstrap(self.base)
        loaded = self.root / "builds" / self.base / "cc-haha"
        manifest = versions.verify(self.root, self.base)
        receipt = dict(engine_sha=manifest["engine_sha"], route_sha=self.route, trial_route=self.route_info,
                       adapter_sha=manifest["adapter_sha"]["cc-haha"],
                       requested_model="dev", resolved_model="dev", observed_models=["dev"],
                       package_sha=manifest["package_sha"]["cc-haha"], host="cc-haha",
                       session="s", control_run="r", submission="t", receipt="evidence",
                       native_receipt=dict(instance="a", session="s", turn="b", events="c"),
                       verified=True, action="baseline", independent_pass=True, original_gate=True,
                       qualified=True, native_build_verified=True, graded_delivery_bytes=True,
                       state="completed", user_submissions=1, extra_interventions=0, permission_requests=0)
        for changed in (dict(engine_sha="other"), dict(adapter_sha="other"), dict(native_receipt={}), dict(qualified=False),
                        dict(extra_interventions=1), dict(action=None), dict(verified=False),
                        dict(submission=""), dict(route_sha=digest("other")), dict(package_sha="")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                flow.confirm(flow.pointer(), loaded, dict(receipt, **changed))
        for role in ("continuation", "restored", "confirmation", "development"):
            with self.assertRaises(ValueError):
                flow.confirm(flow.pointer(), loaded, receipt, role=role)
        flow.confirm(flow.pointer(), loaded, receipt)
        self.assertTrue(flow.pointer()["healthy"])
        self.assertEqual(flow.report()["self_uses"], 0)
        with self.assertRaises(ValueError):
            flow.confirm(flow.pointer(), loaded, dict(receipt, action="other"))


class SourceRepair(unittest.TestCase):
    def setUp(self):
        from devtools.autonomy import recursive
        from devtools.autonomy.hosts import ROOT

        self.root = ROOT
        cases = recursive.configuration(ROOT / "devtools/self_cases/native_checks.json")
        self.spec = cases["native-checks"]
        self.session = cases["session-overlap"]
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name).resolve()

    def test_source_region_patch_never_replaces_the_authority_or_original_version(self):
        from devtools.autonomy import repairs
        from devtools.self_cases.check_change import parts

        original = repairs.template(self.root, self.spec["edit"])
        self.assertEqual(len(parts(original.decode())), 3)
        self.assertLess(len(original), 9000)
        self.assertIn(b"observed_write = observe_process_event(", original)
        self.assertNotIn(self.spec["edit"][0][-1].encode(), original)
        target = self.root / "scripts/goal_review_history.py"
        before = target.read_bytes()
        changed = original.replace(b"Native callback only.", b"Native callback only, with observation.")
        patched = repairs.reconstruct(self.root, self.spec, changed)
        self.assertEqual(patched["scripts/goal_host.py"], (self.root / "scripts/goal_host.py").read_text())
        self.assertEqual(patched["scripts/goal_review_history.py"].encode(),
                         before.replace(b"Native callback only.", b"Native callback only, with observation."))
        self.assertEqual(target.read_bytes(), before)
        for bad in (original, b"prefix\n" + changed, changed.replace(b"def observation", b"def another"),
                    changed + b"\nprint('extra')\n", changed.replace(b"# @source", b"# missing", 1),
                    changed.replace(b"    normalized_action = None", b"    return None\n\nmisplaced = True")):
            with self.assertRaises(ValueError):
                repairs.reconstruct(self.root, self.spec, bad)
        with self.assertRaises(ValueError):
            repairs.fragment(self.root, ["devtools/autonomy/repairs.py", "diagnose"])
        with self.assertRaises(ValueError):
            repairs.fragment(self.root, ["scripts/../devtools/autonomy/versions.py", "stage"])

    def test_source_selection_is_evidence_bound_and_never_runs_an_owner_supplied_command(self):
        from unittest.mock import patch
        from subprocess import CompletedProcess
        from devtools.autonomy import repairs
        spec = dict(self.spec, tests={"tests.test_a.A.test_return": "mismatch"},
                    protect=["tests.test_a.A.test_sanity"])
        red = CompletedProcess([], 1, "AssertionError: mismatch\nRan 1 test in 1s\nFAILED (failures=1)\n", "")
        green = CompletedProcess([], 0, "", "Ran 1 test in 1s\n\nOK\n")
        with (patch.object(repairs.candidate, "preflight"),
              patch.object(repairs.candidate, "isolated", side_effect=[green, red, green, red]) as launch):
            result = repairs.diagnose(self.root, dict(repaired=spec, ordinary=spec, serious=dict(
                spec, kind="false-complete")), self.work)
            self.assertEqual(result["selected"], "serious")
            self.assertEqual([i["criterion"] for i in result["losses"]], ["ordinary", "serious"])
            self.assertEqual(launch.call_args.args[-1], ["-m", "unittest", "tests.test_a.A.test_return"])
            with self.assertRaises(ValueError):
                repairs.diagnose(self.root, dict(invalid=dict(spec, tests={"bash run": "bad"})), self.work)
            self.assertEqual(launch.call_count, 4)
        with (patch.object(repairs.candidate, "preflight"),
              patch.object(repairs.candidate, "isolated", side_effect=[red, red])):
            result = repairs.diagnose(self.root, dict(blocked=spec), self.work)
            self.assertIsNone(result["selected"])
            self.assertEqual(result["blocked"], {"blocked": spec["protect"]})
        for output in ("AssertionError: mismatch", "Ran 1 test in 1s\nOK (skipped=1)\n",
                       "ERROR: setup mismatch\nRan 1 test in 2s\nFAILED (errors=1)"):
            with (patch.object(repairs.candidate, "preflight"),
                  patch.object(repairs.candidate, "isolated", return_value=CompletedProcess([], 1, output, "")),
                  self.assertRaises(ValueError)):
                repairs.diagnose(self.root, dict(bad=spec), self.work)

    def test_private_tests_are_outside_the_small_developer_copy(self):
        from devtools.autonomy import repairs
        from scripts import goal_ordinary
        import subprocess
        import sys

        area = self.work / "case"
        first = repairs.prepare(area, self.root, self.spec)
        reordered = dict(self.spec, tests=dict(reversed(self.spec["tests"].items())))
        self.assertEqual(repairs.prepare(self.work / "recovered", self.root, reordered), first)
        self.assertNotIn(next(iter(self.spec["tests"].values())), (area / "grade.py").read_text())
        project = area / "project"
        self.assertEqual({p.name for p in project.iterdir()}, {"repair.txt", "incident.txt", "check_change.py"})
        for p in project.iterdir():
            self.assertNotIn("tests.test_", p.read_text())
        self.assertNotIn(str(self.root), (area / "task.json").read_text())
        request = json.loads((area / "task.json").read_text())["objective"]
        self.assertNotIn("Read both once", request)
        self.assertNotIn("Use small edits", request)
        check_file = project / "check_change.py"
        initial = {check_file.name: repairs.sha(check_file.read_bytes())}
        self.assertTrue(goal_ordinary.single_check(request, initial, "python3 -BI check_change.py"))
        def check():
            return subprocess.run([sys.executable, "-BI", "check_change.py"], cwd=project,
                                  capture_output=True, text=True)
        self.assertEqual(check().returncode, 1)
        change = project / "repair.txt"
        change.write_text(change.read_text().replace("Native callback only.", "New docstring."))
        self.assertEqual(check().returncode, 0)  # syntax is intentionally not the grade
        change.write_text(change.read_text() + "\nraise RuntimeError()\n")
        self.assertEqual(check().returncode, 1)

    def test_identical_repair_has_a_stable_digest_across_shell_umasks(self):
        from devtools.autonomy import repairs

        saved = os.umask(0o022)
        try:
            original = repairs.prepare(self.work / "first", self.root, self.session)
            os.umask(0o077)
            self.assertEqual(repairs.prepare(self.work / "next", self.root, self.session), original)
        finally:
            os.umask(saved)

    def test_repair_scope_is_measured_from_frozen_files_and_the_approved_check(self):
        from devtools.autonomy import repairs
        import shutil

        case = self.work / "case"
        repairs.prepare(case, self.root, self.spec)
        project = self.work / "proposal"
        shutil.copytree(case / "project", project)
        initial = {p.name: repairs.sha(p.read_bytes()) for p in project.iterdir()}
        self.assertFalse(repairs.project_scope(project, initial))
        (project / ".goal").mkdir()
        contract = project / ".goal/goal.md"
        approved = "- AC-1 | patch | check: `python3 -BI check_change.py` | expected: exit=0\napproved: 0123abcd\n"
        contract.write_text(approved)
        (project / "repair.txt").write_text("proposal")
        self.assertTrue(repairs.project_scope(project, initial))
        for text in (approved.replace("0123abcd", "PENDING"), approved.replace("check_change.py", "repair.txt"),
                     approved + "- AC-2 | other | check: `python3 other.py` | expected: exit=0\n"):
            contract.write_text(text)
            self.assertFalse(repairs.project_scope(project, initial))
        contract.write_text(approved)
        for name in ("extra.txt", "incident.txt", "check_change.py"):
            (project / name).write_text("changed")
            self.assertFalse(repairs.project_scope(project, initial))
            if name in initial:
                shutil.copy2(case / "project" / name, project / name)
            else:
                (project / name).unlink()

    def test_body_oracle_does_not_alone_authorize_shared_source_activation(self):
        from devtools.autonomy import recursive

        plan = self.work / "plan.json"
        for extra in (dict(field=dict(panel="missing", method="source", suffix=".abc", confirm="a", restore="b")),
                      dict(tests={}), dict(protect=[]), dict(program="arbitrary")):
            plan.write_text(json.dumps(dict(version=1, cases=dict(target=dict(self.spec, **extra)))))
            with self.assertRaises(ValueError):
                recursive.configuration(plan)

    def test_field_repair_can_correct_one_protected_failure_but_not_expand_its_scope(self):
        from devtools.autonomy import channels, recursive, repairs
        from devtools.autonomy.continuous import sha

        plan = self.work / "plan.json"
        guard = "channel.recompute.csv"
        spec = dict(kind="delivery", problem="Preserve CSV.", edit=[[channels.TARGET, "options"]],
                    context=[], tests={"channel.recompute.ndjson": "EVIDENCE_CHANNEL_MISMATCH"},
                    protect=[guard], on_regression=dict(test=guard, signal="EVIDENCE_CHANNEL_MISMATCH",
                                                       observation="CSV no longer gets recalculation."),
                    field=dict(panel=".", method="recompute", suffix=".ndjson",
                               confirm="new", restore="old"))
        panel = {k: dict(role=role, family="deposits", method="recompute", input=k+ext,
                         request_sha=digest([k, "request"]), source_sha=digest(k))
                 for k, role, ext in [("work", "affected", ".ndjson"), ("neighbor", "neighbor", ".csv"),
                                      ("new", "discover", ".ndjson"), ("old", "discover", ".tsv")]}
        plan.write_text(json.dumps(dict(version=1, cases={"formats": spec})))
        with patch.object(channels, "freeze_panel", return_value=panel):
            case = recursive.configuration(plan)["formats"]
        materials = self.work / "materials"
        repairs.prepare(materials, self.root, case)
        grader = (materials / "grade.py").read_text()
        self.assertIn(".ndjson", grader)
        self.assertNotIn("deposits", grader)
        project = materials / "project"
        initial = {p.name: sha(p.read_bytes()) for p in project.iterdir()}
        (project / ".goal").mkdir()
        (project / ".goal/goal.md").write_text(
            "approved: 123abc\n- AC-1 | task | check: `python3 -BI check_change.py` | expected: exit=0\n")
        proposal = project / "repair.txt"
        raw = proposal.read_text().replace('".csv",', '".csv", ".ndjson",', 1)
        with patch.object(repairs, "replay", return_value=True) as replay:
            proposal.write_text(raw)
            self.assertTrue(repairs.grade(self.root, case, project, self.work, initial))
            proposal.write_text(raw.replace('".ndjson",', '".ndjson", ".extras",', 1))
            self.assertFalse(repairs.grade(self.root, case, project, self.work, initial))
            self.assertEqual(replay.call_count, 1)

    def test_frozen_repair_reaches_the_host_once_and_resume_sees_the_same_unqualified_result(self):
        from devtools.autonomy import recursive

        route = dict(provider="local", model="dev")
        plan = self.root / "devtools/self_cases/native_checks.json"
        job = self.work / "trial"
        diagnosis = dict(selected="native-checks", losses=[], blocked={}, checks={})
        empty = dict(selected=None, losses=[], blocked={}, checks={})

        def attempt(out, case, key, source, engine, model, checksum, **kwargs):
            self.assertEqual(source, out / "base")
            self.assertEqual(model, "dev")
            self.assertEqual(recursive.candidate.identity(source), engine)
            self.assertTrue(kwargs["repair"])
            self.assertEqual(case, out / "cases" / "native-checks")
            self.assertEqual(recursive.tree(case), checksum)
            self.assertEqual((case / "project/repair.txt").read_bytes(),
                             recursive.repairs.template(source, self.spec["edit"]))
            return dict(qualified=False, independent_pass=False, original_gate=True, receipt="red")

        with (patch.object(recursive.trial_route, "binding", return_value=route),
              patch.object(recursive.ledger, "fingerprint", return_value="simulated"),
              patch.object(recursive.repairs, "diagnose", side_effect=[diagnosis, diagnosis, empty, empty]),
              patch.object(recursive.improve, "field_run", side_effect=attempt) as launch):
            self.assertEqual(recursive.run(job, plan, "dev", audit_only=True)["status"], "audited")
            launch.assert_not_called()
            result = recursive.run(job, plan, "dev")
            self.assertEqual(result["steps"]["native-checks"]["decision"], "retain-parent")
            self.assertEqual(result["lineage"]["self_uses"], 0)
            resumed = recursive.run(job, plan, "dev")
            self.assertEqual(resumed["steps"], result["steps"])
            launch.assert_called_once()
            db = (job / "history.sqlite").read_bytes()
            with patch.object(recursive.trial_route, "binding", side_effect=AssertionError("live profile")):
                inspected = recursive.run(job, plan, "offline", audit_only=True)
            self.assertEqual(inspected["status"], "audited")
            self.assertEqual(inspected["returns"]["calls"], 1)
            self.assertEqual(inspected["diagnoses"], [diagnosis, empty])
            self.assertEqual(inspected["diagnosis"], result["diagnosis"])
            self.assertEqual(inspected["lineage"], resumed["lineage"])
            self.assertIsNone(inspected["lineage"]["last_healthy"])
            self.assertEqual(set(inspected["builds"]), {resumed["lineage"]["current"]["version"]})
            self.assertFalse(inspected["dispatched"])
            self.assertEqual((job / "history.sqlite").read_bytes(), db)
            first = job / "diagnosis-0.json"
            original = first.read_bytes()
            first.write_text(json.dumps(empty))
            with self.assertRaisesRegex(ValueError, "changed trial diagnosis"):
                recursive.run(job, plan, "offline", audit_only=True)
            with self.assertRaisesRegex(ValueError, "changed trial diagnosis"):
                recursive.run(job, plan, "dev")
            first.write_bytes(original)
            with (patch.object(recursive.ledger, "fingerprint", return_value="different"),
                  self.assertRaisesRegex(ValueError, "changed native")):
                recursive.run(job, plan, "dev")
            launch.assert_called_once()
            with self.assertRaisesRegex(ValueError, "changed frozen record"):
                recursive.run(job, plan, "dev", adopt=True)
            (job / "STOP").touch()
            with self.assertRaises(InterruptedError):
                recursive.run(job, plan, "dev")
            (job / "diagnosis-1.json").unlink()
            with self.assertRaisesRegex(ValueError, "changed trial diagnosis"):
                recursive.run(job, plan, "offline", audit_only=True)
            launch.assert_called_once()

    def test_fresh_audit_has_no_host_profile_no_activation_and_no_paid_call(self):
        from devtools.autonomy import recursive

        plan = self.root / "devtools/self_cases/native_checks.json"
        job = self.work / "audit"
        empty = dict(selected=None, losses=[], blocked={}, checks={})
        with (patch.object(recursive.trial_route, "binding") as route,
              patch.object(recursive.improve, "field_run") as paid,
              patch.object(recursive.repairs, "diagnose", return_value=empty)):
            result = recursive.run(job, plan, "no-account", audit_only=True)
            self.assertEqual(result["status"], "audited")
            self.assertEqual(result["diagnoses"], [empty])
            route.assert_not_called()
            paid.assert_not_called()
            self.assertFalse((job / "history.sqlite").exists())
            self.assertFalse((job / "builds").exists())
            self.assertFalse((job / "commission.json").exists())

    def test_history_can_only_narrow_a_plan_to_registered_observed_failures(self):
        from dataclasses import replace
        from subprocess import CompletedProcess
        from devtools.autonomy import recursive, repairs
        from devtools.self_cases.check_change import check, parts
        from devtools.self_improvement_trials import catalog

        plan = self.root / "devtools/self_cases/ordinary_losses.json"
        probe, = [p for p in catalog([]) if p.defect == "unverifiable-work-plan"]
        event = (digest("first"), digest("observed"))
        second = (digest("second"), digest("independent"))
        observed = replace(probe, evidence=(event, second, event))
        approved = recursive.configuration(plan, probes=[observed])
        self.assertEqual(approved["mixed-draft"]["observed"], {})
        selected = approved["review-plan"]
        self.assertEqual(selected["observed"], {probe.check: [list(pair) for pair in sorted([event, second])]})
        for name, spec in approved.items():
            raw, _ = repairs.materials(self.root, spec, name)
            check(raw, list(parts(raw.decode())), "unmodified-baseline")
        for changes in (dict(check="tests.test_a.A.test_return"), dict(kind="intervention"),
                        dict(assertion="foreign failure"), dict(evidence=())):
            cases = recursive.configuration(plan, probes=[replace(observed, **changes)])
            self.assertFalse(any(c["observed"] for c in cases.values()))
        with self.assertRaisesRegex(ValueError, "cannot authorize activation"):
            recursive.run(self.work / "run", plan, "dev", adopt=True, probes=[observed])
        red = CompletedProcess([], 1, "AssertionError: "+probe.assertion+"\nRan 1 test in 1s\nFAILED (failures=1)\n", "")
        green = CompletedProcess([], 0, "Ran 1 test in 1s\n\nOK\n", "")
        with (patch.object(repairs.candidate, "preflight"),
              patch.object(repairs.candidate, "isolated", side_effect=[red]+[green]*len(selected["protect"])) as run):
            diagnosis = repairs.diagnose(self.root, approved, self.work)
        self.assertEqual(diagnosis["selected"], "review-plan")
        self.assertEqual({r["submission"] for r in diagnosis["losses"]}, {event[0], second[0]})
        self.assertEqual([call.args[2][-1] for call in run.call_args_list], [probe.check, *selected["protect"]])
        for entries, expected in (([observed], 1), ([], 0)):
            with (patch.object(repairs.candidate, "preflight"),
                  patch.object(repairs.candidate, "isolated", return_value=green) as run,
                  patch.object(recursive.improve, "field_run", side_effect=AssertionError("unexpected dispatch"))):
                result = recursive.run(self.work / ("audit"+str(expected)), plan, "dev", audit_only=True, probes=entries)
                self.assertIsNone(result["diagnosis"]["selected"])
                self.assertEqual(run.call_count, expected)

    def test_diagnosis_does_not_offer_an_unlocatable_source_change(self):
        from subprocess import CompletedProcess
        from devtools.autonomy import repairs

        error = "AssertionError: mismatch\nRan 1 test in 1s\nFAILED (failures=1)\n"
        red = CompletedProcess([], 1, error, "")
        green = CompletedProcess([], 0, "Ran 1 test in 1s\n\nOK\n", "")
        missing = ["scripts/goal_host.py", "hook", "    normalized_action = None", "    obsolete = True"]
        for broken in (dict(edit=[missing]), dict(context=[missing])):
            spec = dict(self.spec, tests={"tests.test_a.A.test_return": "mismatch"},
                        protect=["tests.test_a.A.test_control"], **broken)
            with (self.subTest(broken=broken), patch.object(repairs.candidate, "preflight"),
                  patch.object(repairs.candidate, "isolated", side_effect=[red, green]),
                  self.assertRaisesRegex(ValueError, "source range")):
                repairs.diagnose(self.root, {"lost": spec}, self.work)

    def test_output_limit_retires_one_repair_and_resume_does_not_resubmit_it(self):
        from devtools.autonomy import recursive

        route = dict(provider="local", model="dev")
        plan = self.root / "devtools/self_cases/native_checks.json"
        root = self.work / "trial"
        jobs = []

        def diagnosis(source, remaining, work):
            key = next((k for k in ("native-checks", "session-overlap") if k in remaining), None)
            return dict(selected=key, losses=[], blocked={}, checks={})

        def task(work, case, name, *args, **kwargs):
            jobs.append(name)
            row = dict(qualified=False, independent_pass=True, original_gate=None, receipt=name,
                       permission_requests=0, extra_interventions=0, user_submissions=1, observed_seconds=30,
                       native_build_verified=True, graded_delivery_bytes=False)
            if len(jobs) == 1:
                return dict(row, state="native-error", failure_kind="output-limit")
            return dict(row, state="ended-without-verified-delivery")

        with (patch.object(recursive.trial_route, "binding", return_value=route),
              patch.object(recursive.ledger, "fingerprint", return_value="simulated"),
              patch.object(recursive.repairs, "diagnose", side_effect=diagnosis),
              patch.object(recursive.improve, "field_run", side_effect=task)):
            started = recursive.run(root, plan, "dev")
            resumed = recursive.run(root, plan, "dev")
            audit = recursive.run(root, plan, "offline", audit_only=True)
        self.assertEqual(jobs, ["repair-native-checks", "repair-session-overlap"])
        self.assertEqual(started["status"], "idle")
        self.assertEqual(started["steps"], resumed["steps"])
        self.assertEqual(started["diagnoses"], audit["diagnoses"])
        self.assertEqual([r["selected"] for r in audit["diagnoses"]], ["native-checks", "session-overlap", None])
        step = audit["steps"]["native-checks"]
        self.assertEqual(step["reason"], "native failure: output-limit")
        self.assertEqual(step["decision"], "retain-parent")
        self.assertEqual((step["development"]["I"], step["development"]["Q"]), (1, 0))
        self.assertNotIn("proof", step)
        self.assertEqual(audit["returns"]["observed_seconds"], 60)
        self.assertEqual(audit["returns"]["observations"][jobs[0]]["failure_kind"], "output-limit")
        self.assertFalse(audit["returns"]["unsettled"])

    def test_confirmed_nondelivery_cannot_earn_credit_or_hold_unrelated_repairs(self):
        from devtools.autonomy import field

        root = self.work
        (root / "project/.goal/evidence/host").mkdir(parents=True)
        turn = dict(session="s", requestedModel="dev", appliedModel="dev", taskSent=True,
                    sawTerminal=True, reason="native-message-complete")
        row = dict(session="s", state="ended-without-verified-delivery", requested_model="dev",
                   extra_interventions=0, permission_requests=0, user_submissions=1, qualified=False,
                   native_build_verified=True, original_gate=None, independent_pass=True,
                   delivery_evidence=dict(model_constraint=True, authorization=True))
        events = [dict(direction="received", event=dict(type=t, toolUseId="one"))
                  for t in ("tool_use_complete", "tool_result", "message_complete")]

        def ended(data=row, native=turn, journal=events, **kwargs):
            (root / "native-turn.json").write_text(json.dumps(native))
            (root / "native-ws.jsonl").write_text("".join(json.dumps(e)+"\n" for e in journal))
            return field.confirmed_nondelivery(root, data, **kwargs)

        self.assertTrue(ended())
        for change in (dict(session="other"), dict(sawTerminal=False), dict(taskSent=False),
                       dict(appliedModel="other"), dict(reason="websocket-closed")):
            self.assertFalse(ended(native=dict(turn, **change)))
        for change in (dict(qualified=True), dict(permission_requests=1), dict(extra_interventions=1),
                       dict(native_build_verified=False), dict(state="native-error"), dict(original_gate=True)):
            self.assertFalse(ended(dict(row, **change)))
        self.assertFalse(ended(journal=events[:-1]))
        self.assertFalse(ended(journal=events[::2]))
        with patch.object(field.goal_host, "attempts", return_value=[dict(phase="prepared")]):
            self.assertFalse(ended())

        # The native host emitted the output error *and* a final message after
        # returning all 14 tools. The draft passed the blind grade but had no Gate.
        limited = dict(row, state="native-error", failure_kind="output-limit", graded_delivery_bytes=False)
        failed = dict(turn, reason="native-error-complete")
        error = dict(direction="received", event=dict(type="error", code="max_output_tokens"))
        finished = [*events[:-1], error, events[-1]]
        self.assertFalse(ended(limited, failed, finished))  # not a business comparison
        self.assertTrue(ended(limited, failed, finished, repair=True))
        self.assertFalse(ended(limited, turn, finished, repair=True))
        for change in (dict(failure_kind="quota"), dict(failure_kind="unknown"), dict(qualified=True),
                       dict(pending_permissions=["p"]), dict(permission_responses=1),
                       dict(graded_delivery_bytes=True), dict(original_gate=True)):
            self.assertFalse(ended(dict(limited, **change), failed, finished, repair=True))
        for bad in (events, finished[:-1], finished + [error], [events[0], error, events[-1]],
                    [events[0], error, *events[1:]], [*finished[:-1], error, finished[-1]],
                    events[:2]+[dict(error, event=dict(error["event"], message="quota exceeded")), events[-1]],
                    events[:2]+[dict(error, event=dict(type="error", code="other")), events[-1]],
                    [dict(error, event=dict(type="permission_request")), *finished],
                    [dict(error, event=dict(type="permission_requests_snapshot", toolRequestIds=["p"])), *finished]):
            self.assertFalse(ended(limited, failed, bad, repair=True))
        with patch.object(field.goal_host, "attempts", return_value=[dict(phase="running")]):
            self.assertFalse(ended(limited, failed, finished, repair=True))

    def test_closed_field_failure_can_withdraw_a_trial_but_never_becomes_a_gate_receipt(self):
        from devtools.autonomy import candidate, improve, repairs
        from devtools.autonomy.artifacts import development_digest
        from devtools.autonomy.evaluate import facts

        case = self.work / "case"
        checksum = repairs.prepare(case, self.root, self.spec)
        out = self.work / "confirm"
        out.mkdir()
        build = candidate.identity(self.root)
        intent = dict(key="confirm", build=build, case=checksum, model="test",
                      driver=development_digest(self.root), role="recursive-field")
        (self.work / "confirm.intent.json").write_text(json.dumps(intent))
        failure = dict(state="ended-without-verified-delivery", qualified=False,
                       original_gate=None, permission_requests=0, extra_interventions=0, user_submissions=1)
        (out / "result.json").write_text(json.dumps(failure))
        with (patch.object(improve.trial_route, "binding", return_value=None),
              patch.object(improve.field, "confirmed_nondelivery", return_value=True) as checked,
              patch.object(improve.field, "observe", return_value=dict(failure, receipt="negative")) as observe,
              patch.object(improve.subprocess, "run") as paid):
            call = self.work, case, "confirm", self.root, build, "test", checksum
            result = improve.field_run(*call, recursive_field=True)
            self.assertFalse(facts(result)["Z"])
            self.assertIsNone(result["original_gate"])
            checked.assert_called_once_with(out, failure, repair=False)
            observe.assert_called_once()
            checked.return_value = False
            with self.assertRaises(improve.UnresolvedCall):
                improve.field_run(*call, recursive_field=True)
            self.assertTrue((self.work / "confirm.hold.json").exists())
            paid.assert_not_called()

    def test_registered_channel_probes_and_unit_tests_both_have_to_pass(self):
        from devtools.autonomy import repairs
        from subprocess import CompletedProcess
        tests = ["channel.recompute.ndjson", "tests.test_a.A.test_ordinary"]
        red = CompletedProcess([], 1, "", "Ran 1 test in 1s\nFAILED (failures=1)")
        green = CompletedProcess([], 0, "", "Ran 1 test in 1s\n\nOK\n")
        with patch.object(repairs.candidate, "isolated", side_effect=[green, green]) as run:
            self.assertTrue(repairs.verify_controls(self.root, self.work, tests))
            self.assertCountEqual([c.args[-1] for c in run.call_args_list],
                                  [["-m", "devtools.self_cases.channel_loss", "recompute", "ndjson"],
                                   ["-m", "unittest", "tests.test_a.A.test_ordinary"]])
        for results in ([green, red], [red, green]):
            with patch.object(repairs.candidate, "isolated", side_effect=results):
                self.assertFalse(repairs.verify_controls(self.root, self.work, tests))
        for bad in ([], ["channel.fake.x"], tests + ["echo"], tests * 2):
            with self.assertRaises(ValueError):
                repairs.verify_controls(self.root, self.work, bad)

    def test_only_a_reproduced_prerequisite_can_enable_actual_next_development(self):
        from devtools.autonomy import recursive

        channel = "channel.recompute.ndjson"
        preceding = dict(losses=[dict(criterion="first", submission=channel, reproduced=True)],
                         blocked={"next": [channel], "unrelated": ["some-other-test"],
                                  "mixed": [channel, "other"], "unknown": [channel]})
        enabled = recursive.enabled_work(preceding, "first")
        self.assertEqual(enabled, {"next": [channel], "unknown": [channel]})
        pointer = dict(id=3, version="installed", healthy=True)
        after = dict(selected="next", blocked={}, checks={channel: True})
        stage = dict(phase="done", activation=3, plan="p", confirmed="receipt", enabled=enabled,
                     candidate=dict(version="installed"), active=dict(version="installed"))
        action = recursive.contribution(pointer, {"first": stage}, after)
        self.assertEqual(action["prerequisites"], [channel])
        self.assertEqual(action["selected"], "next")
        for changes in (dict(phase="confirming"), dict(activation=2), dict(confirmed=None),
                        dict(active=dict(version="other")), dict(candidate={}), dict(enabled={})):
            self.assertIsNone(recursive.contribution(pointer, {"first": dict(stage, **changes)}, after))
        for changes in (dict(selected="unrelated"), dict(blocked={"next": ["other"]}),
                        dict(checks={channel: False}), dict(checks={})):
            self.assertIsNone(recursive.contribution(pointer, {"first": stage}, dict(after, **changes)))

    def test_new_protected_failure_can_fund_one_bound_correction_without_leaking_test_data(self):
        from subprocess import CompletedProcess
        from devtools.autonomy import repairs, recursive

        guard = "tests.test_review_supplements.PreservationEvidence.test_legacy_call_id_is_not_a_scoped_id"
        rule = dict(test=guard, signal="mistaken for a scoped check",
                    observation="An old tool id was consumed by a different session.")
        spec = dict(self.session, on_regression=rule)
        plan = self.work / "plan.json"
        plan.write_text(json.dumps(dict(version=1, cases={"repair":spec})))
        self.assertEqual(recursive.configuration(plan)["repair"]["on_regression"], rule)
        plan.write_text(json.dumps(dict(version=1, cases={"repair":dict(
            spec, on_regression=dict(rule, test="not-an-approved-guard"))})))
        with self.assertRaises(ValueError):
            recursive.configuration(plan)
        job = self.work / "initial"
        repairs.prepare(job, self.root, spec)
        output = job / "project/repair.txt"
        initial = {p.name: repairs.sha(p.read_bytes()) for p in output.parent.iterdir()}
        (job / "freeze.json").write_text(json.dumps(dict(initial_files={
            k:dict(sha256=v) for k,v in initial.items()})))
        (output.parent / ".goal").mkdir()
        (output.parent / ".goal/goal.md").write_text(
            "- AC-1 | patch | check: `python3 -BI check_change.py` | expected: exit=0\napproved: 12345678\n")
        raw = output.read_bytes().replace(b"Native callback only.", b"Earlier repair.")
        output.write_bytes(raw)
        row = dict(original_gate=True, native_build_verified=True, graded_delivery_bytes=True, qualified=False,
                   independent_pass=False, state="completed", permission_requests=0, extra_interventions=0,
                   user_submissions=1, receipt="earlier", files={"repair.txt":repairs.sha(raw)})
        error = "AssertionError: mistaken for a scoped check hidden text\nRan 1 test in 1s\nFAILED (failures=1)"
        with (patch.object(repairs.candidate, "preflight"),
              patch.object(repairs.candidate, "isolated", return_value=CompletedProcess([], 1, error, "")) as run):
            for change in (dict(original_gate=None), dict(permission_requests=1), dict(independent_pass=True),
                           dict(graded_delivery_bytes=False), dict(state="native-error")):
                self.assertIsNone(repairs.regression(self.root, spec, job, dict(row, **change), {guard:True}))
            self.assertIsNone(repairs.regression(self.root, spec, job, row, {guard:False}))
            run.assert_not_called()
            proof = repairs.regression(self.root, spec, job, row, {guard:True})
            self.assertEqual(proof["receipt"], "earlier")
            self.assertNotIn("hidden text", str(proof))
            revised = self.work / "revision"
            repairs.prepare(revised, self.root, spec, correction=(proof, raw))
            self.assertEqual((revised / "project/repair.txt").read_bytes(), raw)
            incident = (revised / "project/incident.txt").read_text()
            self.assertIn(rule["observation"], incident)
            for private in (guard, rule["signal"], "hidden text"):
                self.assertNotIn(private, incident)
            with self.assertRaises(ValueError):
                repairs.prepare(self.work / "bad", self.root, spec, correction=(proof, raw+b" "))
            run.return_value = CompletedProcess([], 1, error.replace("mistaken", "other"), "")
            self.assertIsNone(repairs.regression(self.root, spec, job, row, {guard:True}))

    def test_correction_retains_both_attempts_and_resume_does_not_dispatch_again(self):
        from devtools.autonomy import recursive, repairs

        route = dict(provider="local", model="dev")
        guard = self.session["on_regression"]["test"]
        plan = self.root / "devtools/self_cases/native_checks.json"
        job = self.work / "trial"
        diagnosis = dict(selected="session-overlap", losses=[], blocked={}, checks={guard: True})
        empty = dict(selected=None, losses=[], blocked={}, checks={})
        proposal = repairs.template(self.root, self.session["edit"]).replace(b"Native callback only.", b"First attempt.")

        def send(root, case, key, source, engine, model, checksum, **kwargs):
            run = root / key
            if key == "repair-session-overlap":
                (run / "project").mkdir(parents=True)
                (run / "project/repair.txt").write_bytes(proposal)
            else:
                self.assertEqual(key, "correct-session-overlap")
                self.assertEqual((case / "project/repair.txt").read_bytes(), proposal)
            return dict(receipt=key, original_gate=True, independent_pass=False, qualified=False,
                        state="completed", native_build_verified=True, graded_delivery_bytes=True,
                        seconds=12, user_submissions=1, permission_requests=0, extra_interventions=0)

        feedback = dict(receipt="repair-session-overlap", submission_sha=repairs.sha(proposal),
                        guard=digest(self.session["on_regression"]))
        with (patch.object(recursive.trial_route, "binding", return_value=route),
              patch.object(recursive.ledger, "fingerprint", return_value="simulated"),
              patch.object(repairs, "diagnose", side_effect=[diagnosis, empty, empty]),
              patch.object(repairs, "regression", return_value=feedback) as reproduce,
              patch.object(recursive.improve, "field_run", side_effect=send) as launch):
            initial = recursive.run(job, plan, "dev")
            stage = initial["steps"]["session-overlap"]
            self.assertEqual(stage["development"]["N"], 2)
            self.assertEqual(stage["development"]["Z"], 0)
            self.assertEqual(stage["decision"], "retain-parent")
            self.assertEqual(sum(item["seconds"] for item in stage["attempts"].values()), 24)
            self.assertEqual(set(stage["attempts"]), {"repair-session-overlap", "correct-session-overlap"})
            self.assertEqual(initial["returns"]["calls"], 2)
            self.assertEqual(initial["returns"]["extra_interventions"], 0)
            self.assertEqual(recursive.run(job, plan, "dev")["steps"], initial["steps"])
            self.assertEqual(launch.call_count, 2)
            reproduce.assert_called_once()


class PromotionSequence(unittest.TestCase):
    """Use real packages and SQLite. Native rows here are test fixtures, not live outcomes."""

    def setUp(self):
        from devtools.autonomy.artifacts import copy_sources, development_digest
        from devtools.autonomy.hosts import ROOT
        from devtools.autonomy.lineage import Lineage

        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.route = dict(provider="example", model="dev")
        self.route_sha = digest(self.route)
        self.base = versions.stage(self.root, self.route_sha)
        self.state = State(self.root, dict(
            id="test", continuation={}, mode="recursive", bootstrap=self.base, route=self.route,
            authority=["isolated-adoption", "rollback"], commission=digest("registered")))
        self.addCleanup(self.state.db.close)
        self.state.acquire()
        self.flow = Lineage(self.state)
        self.flow.bootstrap(self.base)
        self.confirm("first", "baseline")
        self.source = self.root / "trusted"
        copy_sources(ROOT, self.source, development_digest(ROOT))

    def alter(self, suffix):
        target = self.source / "scripts/goal_evidence.py"
        target.write_text(target.read_text().replace('".csv",', f'".csv", "{suffix}",', 1))
        return versions._stage(self.root, self.route_sha, self.source)

    def receipt(self, version, session):
        m = versions.verify(self.root, version)
        return dict(engine_sha=m["engine_sha"], route_sha=self.route_sha, trial_route=self.route,
                    requested_model="dev", resolved_model="dev", observed_models=["dev"],
                    package_sha=m["package_sha"]["cc-haha"], adapter_sha=m["adapter_sha"]["cc-haha"],
                    host="cc-haha", entry_mode="ordinary", session=session, control_run=session + "-run",
                    submission=session + "-item", receipt=session + "-original",
                    native_receipt=dict(instance="app", session=session, turn="turn", events=session),
                    verified=True, action="baseline", independent_pass=True, original_gate=True,
                    qualified=True, native_build_verified=True, graded_delivery_bytes=True,
                    state="completed", user_submissions=1, extra_interventions=0, permission_requests=0)

    def confirm(self, name, role, *, changed=False, mismatch=None):
        pointer = self.flow.pointer()
        path = self.root / "builds" / pointer["version"] / "cc-haha"
        row = self.receipt(pointer["version"], name)
        if role in ("confirmation", "restored"):
            row.update(channel="recompute", advice_calls=[name + "-call"])
            row["action"] = dict(channel=row["channel"], calls=row["advice_calls"])
        if changed:
            plan = self.state.db.execute("SELECT plan FROM trial_verdict WHERE activation=?",
                                        (pointer["origin"],)).fetchone()[0]
            effect = self.flow.predecessor(pointer["origin"])
            row["action"] = dict(selected=name, patch=digest(name))
            row["applied_change"] = dict(activation=pointer["id"], plan=plan, selected=name,
                                         prerequisites=["channel." + effect["method"] + effect["suffix"]],
                                         diagnosis=digest(name))
            row["applied_change"].update(mismatch or {})
        self.flow.confirm(pointer, path, row, role=role)
        if role in ("baseline", "development", "continuation"):
            self.development = row["receipt"]

    def assess(self, name, child, *, gain=True, regression=False, drift=False, exercise=None,
               suffix=".ndjson", guard=".csv", omit_observation=False, failed_control=False,
               previous_channel="direct"):
        current = self.flow.pointer()
        rows = {"parent": {}, "candidate": {}}
        plan = dict(cases=["business", "protected"], guards=["protected"], kind="correctness",
                    primary="Z", shared=False, must_report=True, method="recompute", model="dev",
                    scope=digest("one reviewed change"), development=self.development,
                    route_sha=self.route_sha, trial_route=self.route, commission=digest("registered"),
                    inputs={"business": name + "-input", "protected": name + "-guard"},
                    suffix=suffix, guard_suffixes={"protected": guard})
        if exercise:
            previous = self.state.db.execute(
                "SELECT plan, version FROM trial_verdict v JOIN activation a ON a.id=v.parent WHERE v.activation=?",
                (current["origin"],)).fetchone()
            plan["use"] = dict(activation=current["id"], plan=previous["plan"], selected=exercise,
                               patch=digest(exercise), diagnosis=digest(exercise),
                               prerequisites=["channel.recompute" + guard], previous=previous["version"],
                               before={"protected": previous_channel})
        for which, version in (("parent", current["version"]), ("candidate", child)):
            plan[which] = versions.verify(self.root, version)["engine_sha"]
        plan["sha"] = digest(plan)
        for which, version in (("parent", current["version"]), ("candidate", child)):
            for item in plan["cases"]:
                r = self.receipt(version, name + which + item)
                wrong = which == "parent" and item == "business"
                r.update(channel="direct" if wrong else "recompute", advice_calls=[item],
                         plan_sha=plan["sha"], input_sha=plan["inputs"][item])
                if gain and wrong or regression and which == "candidate" and item == "protected":
                    r.update(qualified=False, independent_pass=False)
                if which == "parent" and item == "protected":
                    if omit_observation:
                        r.update(advice_calls=[])
                    if failed_control:
                        r.update(qualified=False, independent_pass=False)
                rows[which][item] = r
        if drift:
            rows["candidate"]["business"]["package_sha"] = "wrong"
        proof = dict(E0=True, E1=True, development_gate=True, independent=True,
                     isolation=True, trust=True, scope=digest("one reviewed change"))
        return self.flow.decide(current, child, plan, rows, proof)

    def test_adoption_stops_at_a_saturated_baseline_without_discarding_planned_cases(self):
        from devtools.autonomy import recursive, improve, channels, candidate
        from devtools.autonomy.hosts import ROOT

        child = self.alter(".ndjson")
        panel = {k: dict(method="recompute", input="new" + ext, input_sha=digest(k))
                 for k, ext in (("work", ".ndjson"), ("near", ".csv"))}
        spec = dict(field=dict(folder=str(self.root), cases=panel, method="recompute", suffix=".ndjson",
                               group=dict(cases=["work", "near"], guards=["near"])))
        config = dict(route=self.route, route_sha=self.route_sha, commission=digest("registered"),
                      authority=["isolated-adoption"])
        proof = dict(E0=True, E1=True, patch_sha=digest("patch"), engine=candidate.identity(self.source),
                     tree=recursive.tree(self.source))
        parent = dict(engine=candidate.identity(ROOT), version=self.base)
        calls = []

        def task(flow, name, source, arm, job, config):
            calls.append(name)
            row = self.receipt(arm["version"], name)
            row.update(channel="direct" if name.endswith("parent-work") else "recompute",
                       advice_calls=[name], plan_sha=job["plan"], input_sha=job["sha"])
            return row

        def run(key):
            calls.clear()
            with (patch.object(channels, "freeze_panel", return_value=panel), patch.object(recursive, "_task", task)):
                return recursive._trial(self.flow, ROOT, self.source, config, key, spec, proof,
                                        parent, self.receipt(self.base, "first"), None)

        trial, plan, rows, proofs = run("limited")
        self.assertEqual(calls, ["compare-limited-parent-work"])
        self.assertEqual(trial["version"], child)
        self.assertTrue(json.loads((self.root / "limited.field.json").read_text())["stop_on_qualified_parent"])
        result = improve.compare(plan, rows, proofs)
        self.assertEqual(result["decision"], "unproven")
        self.assertIsNone(result["E2"])
        self.assertEqual(result["not_run"], {"parent": ["near"], "candidate": ["work", "near"]})
        self.assertEqual(len(plan["cases"]), 2)
        decision = self.flow.decide(self.flow.pointer(), child, plan, rows, proofs)
        self.assertEqual(decision["decision"], result["decision"])
        self.assertIsNone(decision["activation"])
        self.assertEqual(self.flow.pointer()["version"], self.base)
        for change in (dict(qualified=False), dict(independent_pass=False), dict(extra_interventions=None),
                       dict(permission_requests=1), dict(native_build_verified=None), dict(plan_sha="wrong"),
                       dict(input_sha="wrong"), dict(engine_sha="wrong"), dict(original_gate=None)):
            modified = {"parent": {"work": dict(rows["parent"]["work"], **change)}, "candidate": {}}
            self.assertFalse(improve.qualified_baseline(plan, modified))
        for change in (dict(cases=["work", "second", "near"]), dict(kind="efficiency"), dict(use={"plan": "p"}),
                       dict(stop_on_qualified_parent=False)):
            self.assertFalse(improve.qualified_baseline(dict(plan, **change), rows))
        config["authority"] = []
        _, full, all_rows, check = run("measure")
        self.assertEqual(len(calls), 4)
        self.assertNotIn("not_run", improve.compare(full, all_rows, check))

    def test_two_provisional_packages_rejection_and_recovery(self):
        from devtools.autonomy.lineage import Lineage

        first = self.alter(".ndjson")
        self.assertEqual(self.assess("one", first)["decision"], "eligible")
        self.assertFalse(self.flow.current()["healthy"])
        with self.assertRaises(ValueError):
            self.confirm("ordinary", "continuation")
        with self.assertRaises(ValueError):
            self.confirm("onecandidatebusiness", "confirmation")
        with self.assertRaises(ValueError):
            self.confirm("premature", "development", changed=True)
        self.confirm("visible1", "confirmation")
        with self.assertRaises(ValueError):
            self.confirm("installation-only", "development")
        with self.assertRaises(ValueError):
            self.confirm("declared-only", "development", changed=True)
        self.confirm("development1", "continuation", changed=True)
        second = self.alter(".tab")
        result = self.assess("two", second, exercise="development1", guard=".ndjson", suffix=".tab")
        self.assertEqual(result["decision"], "eligible")
        self.assertEqual(result["consumption"]["receipt"], "twoparentprotected-original")
        self.confirm("visible2", "confirmation")
        self.confirm("development2", "continuation", changed=True)
        stale = self.flow.pointer()
        self.state.acquire()
        self.flow = Lineage(self.state)
        with self.assertRaises(ValueError):
            self.flow.guard(stale)
        third = self.alter(".psv")
        self.assertEqual(self.assess("three", third, regression=True, exercise="development2",
                                     guard=".tab", suffix=".psv")["decision"], "reject")
        self.assertEqual(self.flow.pointer()["version"], second)
        self.confirm("after-rejection", "continuation")
        self.flow.rollback(self.flow.pointer(), {"test": "post-adoption regression"})
        self.assertFalse(self.flow.current()["healthy"])
        self.assertEqual(self.flow.pointer()["version"], first)
        self.confirm("fresh-restore", "restored")
        report = self.flow.report()
        self.assertEqual((report["self_uses"], len(report["rollbacks"])), (2, 1))
        self.assertTrue(report["current"]["healthy"])

    def test_prerequisite_without_a_fresh_successful_matching_parent_action_cannot_chain(self):
        self.assess("initial", self.alter(".ndjson"))
        self.confirm("verified", "confirmation")
        self.confirm("followup", "continuation", changed=True)
        child = self.alter(".psv")
        for key, extra in [("unrelated", dict(guard=".csv")), ("unobserved", dict(omit_observation=True)),
                           ("failed", dict(failed_control=True)), ("wrong", dict(exercise="different-work")),
                           ("same", dict(previous_channel="recompute"))]:
            params = dict(guard=".ndjson", exercise="followup", suffix=".psv")
            outcome = self.assess(key, child, **(params | extra))
            self.assertIsNone(outcome.get("consumption"))
            self.assertIsNone(outcome["activation"])
        self.assertEqual(self.flow.report()["self_uses"], 0)

    def test_guard_cannot_replace_the_developers_bound_prerequisite_or_diagnosis(self):
        self.assess("initial", self.alter(".tab"), suffix=".tab")
        self.confirm("verified", "confirmation")
        child = self.alter(".psv")
        for i, changed in enumerate((dict(prerequisites=["channel.recompute.ndjson"]),
                                     dict(diagnosis=digest("other")), dict(plan="other"),
                                     dict(activation=1), dict(selected="other"))):
            name = f"next-{i}"
            self.confirm(name, "continuation", changed=True, mismatch=changed)
            with self.subTest(changed=changed):
                outcome = self.assess(name, child, guard=".tab", suffix=".psv", exercise=name)
                self.assertIsNone(outcome.get("consumption"))
                self.assertIsNone(outcome["activation"])
        self.assertEqual(self.flow.report()["self_uses"], 0)

    def test_installed_build_is_not_an_observed_change_and_roles_are_not_proof(self):
        child = self.alter(".tab")
        self.assess("initial", child, suffix=".tab")
        pointer = self.flow.pointer()
        package = self.root / "builds" / child / "cc-haha"
        row = self.receipt(child, "candidate")
        row.update(channel="recompute", advice_calls=["call"], action=dict(channel="recompute", calls=["call"]))
        for change in (dict(advice_calls=[]), dict(channel="direct"),
                       dict(action=dict(channel="recompute", calls=["different"]))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.flow.confirm(pointer, package, dict(row, **change), role="confirmation")
            self.assertFalse(self.flow.pointer()["healthy"])
        with self.assertRaises(ValueError):
            self.flow.confirm(pointer, self.root / "builds" / self.base / "cc-haha", row, role="confirmation")
        self.flow.confirm(pointer, package, row, role="confirmation")
        self.confirm("unused", "continuation")
        self.state.db.execute("UPDATE trial_use SET role='development' WHERE receipt=?", (self.development,))
        self.assertEqual(self.flow.report()["self_uses"], 0)

    def test_a_restored_version_still_needs_its_own_new_contribution_and_counts_only_once(self):
        first = self.alter(".ndjson")
        origin = self.assess("initial", first)["activation"]
        module = self.source / "scripts/goal_evidence.py"
        original = module.read_bytes()
        self.confirm("healthy", "confirmation")
        self.confirm("next", "continuation", changed=True)
        second = self.alter(".tab")
        self.assess("tested", second, guard=".ndjson", suffix=".tab", exercise="next")
        self.flow.rollback(self.flow.pointer(), {"reason": "confirmation failed"})
        self.confirm("reloaded", "restored")
        module.write_bytes(original)
        other = self.alter(".psv")
        self.confirm("unrelated", "continuation")
        outcome = self.assess("another", other, guard=".ndjson", suffix=".psv")
        self.assertIsNone(outcome["activation"])
        self.assertIn("contribution", outcome["hold"])
        self.assertEqual(self.flow.pointer()["origin"], origin)
        self.assertNotEqual(self.flow.pointer()["id"], origin)
        self.confirm("fresh", "continuation", changed=True)
        with self.assertRaisesRegex(ValueError, "withdrawn version"):
            self.assess("quarantined", second, guard=".ndjson", suffix=".tab", exercise="fresh")
        outcome = self.assess("verified", other, guard=".ndjson", suffix=".psv", exercise="fresh")
        self.assertIsNotNone(outcome["activation"])
        self.assertEqual(self.flow.report()["self_uses"], 1)

    def test_unproven_gain_or_stop_preserves_healthy_source(self):
        version = self.alter(".ndjson")
        self.assertEqual(self.assess("neutral", version, gain=False)["decision"], "unproven")
        with self.assertRaises(ValueError):
            self.assess("neutral", version)
        with self.assertRaises(ValueError):
            self.assess("drift", version, drift=True)
        (self.root / "STOP").touch()
        with self.assertRaises(InterruptedError):
            self.assess("after", version)
        self.assertEqual(self.flow.pointer()["version"], self.base)

    def test_confirmation_and_unrelated_success_cannot_chain_another_activation(self):
        first = self.alter(".ndjson")
        self.assess("initial", first)
        self.confirm("verified", "confirmation")
        self.confirm("independent", "continuation")
        outcome = self.assess("different", self.alter(".psv"))
        self.assertEqual(outcome["decision"], "eligible")
        self.assertIsNone(outcome["activation"])
        self.assertIn("development", outcome["hold"])
        self.assertEqual(self.flow.pointer()["version"], first)
        self.assertEqual(self.flow.report()["self_uses"], 0)

    def test_failed_confirmation_requires_a_fresh_reload_of_the_original_build(self):
        from devtools.autonomy import recursive
        from devtools.autonomy.engineering import UnresolvedCall

        first = self.alter(".ndjson")
        assessment = self.assess("adoption", first)
        stage = dict(phase="confirming", plan=assessment["plan"], activation=assessment["activation"],
                     parent=dict(source="initial", version=self.base), candidate=dict(source="new", version=first))
        study = dict(folder=str(self.root), confirm="new-format", restore="existing-format",
                     cases={name: dict(input_sha=digest(name), method="recompute")
                            for name in ("new-format", "existing-format")})
        self.state.db.execute("CREATE TABLE trial_step(name TEXT PRIMARY KEY, data TEXT)")

        def next_step(current):
            return recursive._intervention(self.flow, "example", current, {"field": study},
                                           {"route_sha": self.route_sha})

        with patch.object(recursive, "_task", side_effect=UnresolvedCall("unknown")):
            with self.assertRaises(UnresolvedCall):
                next_step(stage)
        self.assertEqual(self.flow.pointer()["version"], first)
        failed = dict(self.receipt(first, "after-switch"), channel="recompute", advice_calls=["observed"],
                      qualified=False, independent_pass=False)
        with patch.object(recursive, "_task", return_value=failed) as send:
            rollback = next_step(stage)
            self.assertEqual(send.call_args.args[2], self.root / "new")
        self.assertEqual((rollback["phase"], rollback["decision"]), ("restoring", "rolled-back"))
        self.assertEqual(rollback["withdrawn_activation"], stage["activation"])
        self.assertFalse(self.flow.pointer()["healthy"])
        self.assertEqual(self.flow.pointer()["version"], self.base)
        restored = dict(self.receipt(self.base, "fresh-reload"), channel="recompute", advice_calls=["loaded"])
        folder = self.root / "restore-example"
        folder.mkdir()
        (folder / "freeze.json").write_text(json.dumps({
            "installed": str(self.root / "builds" / self.base / "cc-haha")}))
        with patch.object(recursive, "_task", return_value=restored) as send:
            current = next_step(rollback)
            self.assertEqual(send.call_args.args[2], self.root / "initial")
        self.assertEqual(current["active"], stage["parent"])
        self.assertEqual(current["phase"], "done")
        self.assertTrue(self.flow.pointer()["healthy"])
        self.assertEqual(self.flow.report()["self_uses"], 0)
