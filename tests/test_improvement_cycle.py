"""Owner-side regressions for safe development and live paired evidence."""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtools import evidence_holdout
from devtools.autonomy import channels, engineering, field, improve, candidate
from devtools.autonomy.hosts import ROOT
from scripts.goal_model_route import digest


class RegisteredHistory(unittest.TestCase):
    def test_unreported_failed_reviews_need_distinct_bound_checks_and_silent_tool_results(self):
        from scripts import goal_feedback

        decisions, events = [], []
        for i in range(8):
            call = f"tool-{i}"
            event = dict(
                run="one", contract="original", id=str(i), at=i, action="review", code=0,
                source="tool", selection="all", tool_use_id=call, files={"x": "revision"}, checks=["AC-1"]
            )
            goal_feedback.freeze_decision(
                event, run="one", contract="original", objective="work", requirements=[],
                control={"original_review": {"status": "failed"}},
                pending=["another worker"] if i == 3 else [],
            )
            decisions.append(event)
            events.extend([
                dict(type="tool_use_complete", toolName="Bash", toolUseId=call, input={"command": "check"}),
                dict(type="tool_result", toolUseId=call,
                     content="GATE: VERIFY AC-1|PASS|exit=0\nGATE: VERIFY-OK checked=1"),
            ])
        decisions[2]["guidance"] = "repair review"
        decisions[4]["before"]["control"]["original_review"]["status"] = "unverifiable"
        events[11]["content"] += "\nPlease resolve the review."
        events[12]["input"]["command"] = "other command"
        decisions[7]["files"] = {"x": "other revision"}
        decisions.append(deepcopy(decisions[0]))
        record = dict(run="one", contract="original", decisions=decisions)
        found = field.silent_reviews(record, events, {"check"})
        self.assertEqual(found, {decisions[i]["before_sha256"] for i in (0, 1)})
        self.assertFalse(field.silent_reviews(dict(record, run="new"), events, {"check"}))
        self.assertFalse(field.silent_reviews(record, events[::-1], {"check"}))

    def test_silent_review_retries_in_one_delivery_cannot_start_an_efficiency_project(self):
        from devtools.self_improvement_trials import catalog
        from devtools.autonomy.evaluate import select

        probe, = [p for p in catalog([]) if p.defect == "silent-review"]
        self.assertFalse(probe.target)
        loss = dict(kind=probe.kind, criterion=probe.criterion, phase=probe.phase, condition="build",
                    defect=probe.defect, submission="one", reproduced=True)
        attempts = [dict(loss, evidence=str(i)) for i in range(7)]
        self.assertIsNone(select(attempts, set()))
        self.assertIsNotNone(select(attempts + [dict(loss, submission="two", evidence="more")], set()))


class Commission(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.panel_dir = self.work / "panel"
        evidence_holdout.prepare(self.panel_dir)
        self.panel = channels.freeze_panel(self.panel_dir)
        self.rows = {
            k: dict(
                input_sha=row["input_sha"],
                channel="direct",
                submission=k,
                receipt="r-" + k,
                original_gate=True,
                independent_pass=True,
            )
            for k, row in self.panel.items()
            if row["role"] == "discover"
        }

    def test_selection_recovers_two_decisions_without_repeating_the_first(self):
        probes, notes = channels.discover(self.panel, self.rows, self.work / "repro")
        self.assertEqual({v["reason"] for v in notes.values()}, {"advisory-mismatch"})
        self.assertEqual(len(probes), 2)
        excluded = set()
        for i in range(3):
            area = self.work / str(i)
            area.mkdir()
            selected = engineering.qualify(probes, area, "parent", excluded)
            ledger = engineering.read(area / "opportunities.json")
            if i == 2:
                self.assertIsNone(selected)
                break
            self.assertIsNotNone(selected)
            self.assertEqual(selected.target, channels.TARGET)
            self.assertNotIn("tickets.", selected.hypothesis)
            self.assertEqual(len(selected.evidence), 1)
            excluded.add((tuple(ledger["selected"]), selected.evidence[0][1]))
        self.assertEqual(len(excluded), 2)

    def test_no_protected_neighbor_waits_without_even_spending_baseline_calls(self):
        plans = self.panel_dir / "panel.json"
        cases = json.loads(plans.read_bytes())
        plans.write_text(json.dumps({k: v for k, v in cases.items() if v["role"] != "neighbor"}))
        work = self.work / "owner"
        with patch.object(improve, "field_run", side_effect=AssertionError("unexpected dispatch")):
            result = improve.execute(work, self.panel_dir, "improve", "fixed", None)
            self.assertEqual(result["decisions"][0]["status"], "waiting")
            self.assertEqual(improve.execute(work, self.panel_dir, "improve", "fixed", None), result)
            self.assertFalse(result["activated"])
            self.assertEqual(
                {x["reason"] for x in engineering.read(work / "diagnosis.json").values()},
                {"missing-independent-panel"},
            )
            with self.assertRaisesRegex(ValueError, "frozen"):
                improve.execute(work, self.panel_dir, "different objective", "fixed", None)

    def test_until_idle_reopens_two_different_repairs_without_repeating_paid_work(self):
        """Exercise real qualification, consumption and recovery with local boundary doubles."""
        parent = candidate.identity(ROOT)
        dispatched = []
        work = self.work / "owner"

        def baseline(_work, case, *_args):
            return {**self.rows[case.name], "session": case.name}

        def develop(out, objective, probes, *, closed, evaluation, **_kw):
            out.mkdir()
            selected = engineering.qualify(probes, out, parent, closed)
            self.assertIsNotNone(selected)
            dispatched.append(selected.check)
            frozen = dict(parent=parent, criterion=selected.criterion, evaluation=evaluation,
                          opportunities=digest(engineering.read(out / "opportunities.json")))
            engineering.create(out / "freeze.json", frozen)
            engineering.create(out / "decision.json", dict(
                frozen=digest(frozen), status="independent-replay-required", qualified=True, activated=False
            ))

        def assess(_work, _panel, plan, trial, index):
            frozen = engineering.read(trial / "freeze.json")
            self.assertEqual((plan["parent"], digest(plan)), (parent, frozen["evaluation"]))
            return dict(decision="unproven" if index == 1 else "eligible", activated=False)

        with (
            patch.object(improve, "field_run", side_effect=baseline) as discover,
            patch.object(engineering, "develop", side_effect=develop),
            patch.object(improve, "assess", side_effect=assess),
        ):
            result = improve.execute(work, self.panel_dir, "improve", "fixed", None)
            self.assertEqual(improve.execute(work, self.panel_dir, "improve", "fixed", None), result)
        self.assertEqual([x["decision"] for x in result["decisions"]], ["unproven", "eligible"])
        self.assertFalse(result["activated"])
        # field_run rechecks both native receipts on reopen. No developer is dispatched again.
        self.assertEqual(discover.call_count, 4)
        self.assertCountEqual(dispatched, ["channel.recompute.ndjson", "channel.source.markdown"])

    def test_development_quota_is_a_hold_even_when_the_developer_returned_a_decision(self):
        work = self.work / "owner"
        work.mkdir(mode=0o700)
        def baseline(_work, case, *_args):
            return {**self.rows[case.name], "session": case.name}

        def failed(out, *args, **kwargs):
            out.mkdir()
            engineering.create(out / "opportunities.json", dict(selected=None))
            engineering.create(out / "decision.json", dict(
                status="retain-parent", activated=False, qualified=False, native_state="native-error",
                failure_kind="quota", permission_requests=0, interventions=0
            ))

        command = ["trial", str(work), "--panel", str(self.panel_dir), "--model", "fixed", "--until-idle"]
        with (
            patch.object(improve, "field_run", side_effect=baseline),
            patch.object(engineering, "develop", side_effect=failed) as developer,
            patch.object(sys, "argv", command),
        ):
            for _ in range(2):
                stdout = io.StringIO()
                with redirect_stdout(stdout), self.assertRaises(SystemExit) as blocked:
                    runpy.run_path(str(ROOT / "devtools/self_improvement_trials.py"), run_name="__main__")
                self.assertEqual(blocked.exception.code, 2)
                report = json.loads(stdout.getvalue())
                self.assertEqual(report["status"], "waiting_quota")
                self.assertFalse(report["activated"])
            developer.assert_called_once()
        self.assertFalse((work / "result.json").exists())
        self.assertTrue((work / "assessment-1.json").is_file())

    def test_panel_cli_reports_one_machine_readable_status_after_progress(self):
        def hold(*args, **kwargs):
            self.assertIsNone(args[4])
            print("started one case")
            raise improve.UnresolvedCall("missing return")

        command = ["trial", str(self.work / "owner"), "--panel", str(self.panel_dir), "--until-idle"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(improve, "execute", side_effect=hold),
            patch.object(sys, "argv", command),
            redirect_stderr(stderr),
            redirect_stdout(stdout),
            self.assertRaises(SystemExit) as stopped,
        ):
            runpy.run_path(str(ROOT / "devtools/self_improvement_trials.py"), run_name="__main__")
        self.assertEqual(stopped.exception.code, 2)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "pending-reconciliation")
        self.assertIn("started one case", stderr.getvalue())

    def test_reserve_reuses_only_discovery_and_the_unseen_second_family(self):
        folder = self.work / "reserve"
        evidence_holdout.prepare(folder, reserve=True)
        cases = channels.freeze_panel(folder)
        for key in ("stock", "dispatch", "rotas", "access"):
            self.assertEqual(cases[key], self.panel[key])
        for key in ("transfers", "movements"):
            row = cases[key]
            self.assertNotIn(row["input_sha"], {r["input_sha"] for r in self.panel.values()})
            project = folder / key / "project"
            totals, seen = {}, set()
            for line in (project / row["input"]).read_text().splitlines():
                move = json.loads(line)
                if move["ticket"] in seen:
                    continue
                seen.add(move["ticket"])
                for column, name in enumerate(("origin", "destination")):
                    total = totals.setdefault(move[name], [0, 0, 0])
                    total[column] += move["units"]
                    total[2] = total[1] - total[0]
            self.check_attribution(folder / key, totals)

    def test_retire_whole_blind_pair_before_spending_discovery_calls(self):
        prior = self.work / "prior"
        stage = prior / "check-1"
        stage.mkdir(parents=True)
        frozen = dict(panel=self.panel, parent="parent", model="model", route_sha="route")
        engineering.create(prior / "commission.json", frozen)
        plan = improve.evaluation(frozen, self.panel, "recompute", ".ndjson",
                                  dict(parent="parent", candidate="candidate"))
        engineering.create(stage / "field.json", plan)
        # Renamed tasks or reworded requests with the same source are still exposed.
        renamed = deepcopy(self.panel)
        renamed["rebates"].update(family="other", request_sha="new")
        renamed["claims"].update(family="other", request_sha="also-new", source_sha="new-bytes")
        retired = channels.retired_cases(renamed, [prior])
        self.assertEqual(retired["cases"], ["rebates"])
        # A different distribution pair from another family can still support a new experiment.
        reserve = self.work / "reserve"
        evidence_holdout.prepare(reserve, reserve=True)
        self.assertEqual(channels.retired_cases(channels.freeze_panel(reserve), [prior])["cases"], [])
        work = self.work / "selected"

        def discovery(_work, case, *_args):
            self.assertEqual(case.name, "dispatch")
            return {**self.rows[case.name], "session": case.name, "channel": "source"}

        with patch.object(improve, "field_run", side_effect=discovery) as native:
            result = improve.execute(work, self.panel_dir, "improve", "fixed", None, prior=[prior])
            self.assertFalse(result["activated"])
            native.assert_called_once()
            self.assertEqual(engineering.read(work / "diagnosis.json")["stock"]["reason"], "exposed-panel")
            self.assertEqual(engineering.read(work / "commission.json")["retired"]["fields"], [plan["sha"]])
            with self.assertRaisesRegex(ValueError, "frozen"):
                improve.execute(work, self.panel_dir, "improve", "fixed", None)
            native.assert_called_once()
        (stage / "field.json").write_text(json.dumps(dict(plan, cases=["claims"])))
        with self.assertRaisesRegex(ValueError, "prior"):
            channels.retired_cases(self.panel, [prior])

    def check_attribution(self, case, answer):
        """A permutation keeps all aggregate totals and status counts unchanged."""
        first, second, *_ = answer
        wrong = dict(answer)
        wrong[first], wrong[second] = answer[second], answer[first]
        self.assertNotEqual(answer, wrong)
        project = case / "project"
        (name,) = engineering.read(case / "task.json")["files"]
        for value, accepted in [(answer, True), (wrong, False)]:
            with self.subTest(case=case.name, accepted=accepted):
                (project / name).write_text(json.dumps(value))
                grade = subprocess.run(
                    [sys.executable, "-BI", case / "grade.py", project], capture_output=True
                )
                self.assertEqual(grade.returncode == 0, accepted, grade.stderr)
                if not accepted:
                    self.assertIn(b"AssertionError", grade.stderr)

    def test_panel_graders_recognize_the_right_owner_of_each_result(self):
        answers = {
            "stock": {"east": 13, "west": 0, "bin": -7},
            "dispatch": {
                "dispatch": ["cancelled", "M2"],
                "pickup": ["approved", "M2"],
                "storage": ["pending", "M3"],
            },
            "rebates": {"lake": 0, "coast": 17, "island": -16},
            "claims": {"lake": 0, "city": 24, "island": -16},
        }
        for key, left, right in (("rotas", "balcony", "terrace"), ("access", "studio", "annex")):
            answers[key] = {
                left: {"Monday": ["pending", "R3"], "Tuesday": ["open", "R1"]},
                right: {"Monday": ["open", "R1"], "Tuesday": ["withdrawn", "R2"]},
            }
        self.assertEqual(answers.keys(), self.panel.keys())
        for key, expected in answers.items():
            self.check_attribution(self.panel_dir / key, expected)

    def test_unavailable_scope_does_not_mask_a_different_authorized_repair(self):
        first, second = channels.discover(self.panel, self.rows, self.work / "repro")[0]
        lost = replace(first, kind="false-complete", target="")
        selected = engineering.qualify((lost, second), self.work, "parent", ())
        self.assertEqual(selected, second)
        self.assertEqual(len(engineering.read(self.work / "opportunities.json")["observations"]), 2)

    def test_delivery_grade_conflict_missing_trace_and_missing_control_are_not_repairs(self):
        self.rows["stock"]["independent_pass"] = False
        self.rows["dispatch"]["channel"] = None
        probes, reasons = channels.discover(self.panel, self.rows, self.work / "none")
        self.assertFalse(probes)
        self.assertEqual(reasons["stock"]["reason"], "gate-grade-disagreement")
        self.assertEqual(reasons["dispatch"]["reason"], "no-observed-guidance")
        del self.panel["access"]
        self.rows["dispatch"]["channel"] = "direct"
        self.assertFalse(channels.discover(self.panel, self.rows, self.work / "absent")[0])
        self.rows["dispatch"]["input_sha"] = "another"
        with self.assertRaises(ValueError):
            channels.discover(self.panel, self.rows, self.work / "swap")

    def test_data_only_scope_preserves_old_options_and_rejects_executable_code(self):
        target = self.work / channels.TARGET
        target.parent.mkdir()
        source = (ROOT / channels.TARGET).read_bytes()
        changed = source.replace(b'".jsonl",', b'".ndjson", ".jsonl",')
        target.write_bytes(changed)
        self.assertTrue(channels.verify_scope(ROOT, self.work, "recompute", ".ndjson"))
        for invalid in [
            source,
            changed + b"\nprint(123)\n",
            changed.replace(b'".ndjson"', b'".ndjson", ".extra"'),
            changed.replace(b'".jsonl",', b""),
            changed.replace(b'".ndjson"', b'__import__("os").getcwd()'),
            changed.replace(b'".ndjson"', b'".ndjson", ".ndjson"'),
            changed.replace(b"Recompute each", b"Skip each"),
        ]:
            target.write_bytes(invalid)
            with self.assertRaises((ValueError, SyntaxError)):
                channels.verify_scope(ROOT, self.work, "recompute", ".ndjson")
        for key in [
            "channel.exec.py",
            "channel.browser.../user",
            "channel.source..py",
            "arbitrary.module",
            "channel.recompute.csv;cat",
        ]:
            with self.assertRaises(ValueError):
                engineering.replay_args(key)

    def test_public_and_private_check_do_not_load_project_code(self):
        probe = next(
            p
            for p in channels.discover(self.panel, self.rows, self.work / "repro")[0]
            if p.check == "channel.recompute.ndjson"
        )
        project = self.work / "project"
        dest = project / channels.TARGET
        dest.parent.mkdir(parents=True)
        shutil.copyfile(probe.public, project / probe.public.name)
        grade = self.work / "grade.py"
        grade.write_text(probe.private)
        original = (ROOT / channels.TARGET).read_text()
        repaired = original.replace('".jsonl",', '".ndjson", ".jsonl",')
        attack = repaired + "\nopen('executed','w').close()\n"
        for n, (proposed, public, accepted) in enumerate(
            [
                (original, 1, False),
                (repaired, 0, True),
                (original.replace('".xlsx"}', '".xlsx", ".ndjson"}'), 0, True),
                (original.replace('".csv",', '".ndjson", ".csv",'), 0, True),
                (repaired.replace('".xlsx"', "'" + ".xlsx" + "'"), 1, False),
                (attack, 1, False),
            ]
        ):
            dest.write_text(proposed)
            result = engineering.replay(project, probe, self.work, str(n))
            self.assertEqual(result["exit"], public)
            checked = subprocess.run(
                [sys.executable, "-BI", grade, project], cwd=self.work, capture_output=True
            )
            self.assertEqual(checked.returncode == 0, accepted)
            self.assertFalse((self.work / "executed").exists() or (project / "executed").exists())

    def test_blind_panel_cannot_reuse_baseline_or_smuggle_a_path(self):
        original = (self.panel_dir / "stock/project/moves.ndjson").read_bytes()
        other = self.panel_dir / "rebates/project/tickets.ndjson"
        other.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "repeated"):
            channels.freeze_panel(self.panel_dir)
        (self.panel_dir / "panel.json").write_text(json.dumps({"../another": {}}))
        with self.assertRaises(ValueError):
            channels.freeze_panel(self.panel_dir)
        inventory = self.work / "assets/install-files.json"
        inventory.parent.mkdir()
        inventory.write_text(json.dumps(["../file"]))
        with self.assertRaises(ValueError):
            candidate.identity(self.work)

    def test_independent_grader_detects_wrong_attribution_and_duplicate_keys(self):
        case = self.panel_dir / "rebates"
        result = case / "project/totals.json"
        for text, ok in [
            ('{"lake":0,"coast":17,"island":-16}', True),
            ('{"lake":17,"coast":0,"island":-16}', False),
            ('{"lake":201,"lake":0,"coast":17,"island":-16}', False),
            ('{"lake":false,"coast":17,"island":-16}', False),
        ]:
            result.write_text(text)
            grade = subprocess.run(
                [sys.executable, "-BI", case / "grade.py", case / "project"], capture_output=True
            )
            self.assertEqual(grade.returncode == 0, ok)

    def test_stop_and_uncertain_delivery_do_not_dispatch_again(self):
        case = self.panel_dir / "stock"
        with patch.object(improve.subprocess, "run") as native:
            (self.work / "STOP").touch()
            with self.assertRaises(InterruptedError):
                improve.field_run(
                    self.work,
                    case,
                    "go",
                    ROOT,
                    candidate.identity(ROOT),
                    "m",
                    self.panel["stock"]["input_sha"],
                )
            (self.work / "STOP").unlink()
            engineering.create(
                self.work / "go.intent.json",
                dict(
                    key="go",
                    case=self.panel["stock"]["input_sha"],
                    model="m",
                    build=candidate.identity(ROOT),
                    driver=improve.development_digest(ROOT),
                ),
            )
            with self.assertRaisesRegex(ValueError, "unresolved"):
                improve.field_run(
                    self.work,
                    case,
                    "go",
                    ROOT,
                    candidate.identity(ROOT),
                    "m",
                    self.panel["stock"]["input_sha"],
                )
            native.assert_not_called()

    def test_unsettled_or_metered_call_halts_the_commission_without_redispatch(self):
        case = self.panel_dir / "stock"
        model = "fixed"
        build = candidate.identity(ROOT)
        expected = self.panel["stock"]["input_sha"]
        self.assertIsNone(improve.hold_reason("completed", 0, 0))
        self.assertIsNotNone(improve.hold_reason("completed", 1, 0))
        self.assertIsNotNone(improve.hold_reason("ended-without-verified-delivery", 0, 0))
        self.assertIsNotNone(improve.hold_reason("needs-intervention", 0, 0))
        engineering.create(
            self.work / "first.intent.json",
            dict(
                key="first", case=expected, model=model, build=build, driver=improve.development_digest(ROOT)
            ),
        )
        (self.work / "first").mkdir()
        engineering.create(
            self.work / "first/result.json",
            dict(state="native-error", failure_kind="quota", permission_requests=0, extra_interventions=0),
        )
        with patch.object(improve.subprocess, "run") as native:
            for _ in range(2):
                with self.assertRaisesRegex(improve.WaitingQuota, "quota"):
                    improve.field_run(self.work, case, "first", ROOT, build, model, expected)
            (self.work / "first/result.json").write_text("{}")
            with self.assertRaisesRegex(improve.UnresolvedCall, "changed"):
                improve.field_run(self.work, case, "first", ROOT, build, model, expected)
            native.assert_not_called()
        self.assertTrue((self.work / "first.hold.json").is_file())
        self.assertFalse((self.work / "first.receipt.json").exists())

    def test_unbound_field_owner_does_not_consume_a_native_attempt(self):
        call = (self.work, self.panel_dir / "stock", "first", ROOT, candidate.identity(ROOT),
                "fixed", self.panel["stock"]["input_sha"])
        with patch.object(improve.subprocess, "run", side_effect=AssertionError("unowned call")) as invoke:
            with self.assertRaisesRegex(ValueError, "unbound improvement owner"):
                improve.field_run(*call)
            (self.work / "commission.json").symlink_to(self.panel_dir / "panel.json")
            with self.assertRaisesRegex(ValueError, "unbound improvement owner"):
                improve.field_run(*call)
            invoke.assert_not_called()
        self.assertFalse(list(self.work.glob("first*")))

    def test_only_prebound_untouched_background_files_can_be_absent_from_the_prompt(self):
        case = self.work / "queue"
        original = case / "project"
        original.mkdir(parents=True)
        task = dict(objective='Read queue.tsv. Save "Event exports/Final offers.json". Keep originals unchanged.',
                    files=["Event exports/Final offers.json"], checks=[])
        (case / "task.json").write_text(json.dumps(task))
        for name in ("queue.tsv", "offers.json", "Event exports/Final offers.json"):
            path = original / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("original " + name)
        project = self.work / "returned"
        shutil.copytree(original, project)
        frozen = {p.relative_to(original).as_posix(): dict(sha256=field.file_sha(p), mode=p.stat().st_mode & 0o777)
                  for p in original.rglob("*") if p.is_file()}
        observed = {k: v["sha256"] for k, v in frozen.items() if k != "offers.json"}
        kept = ["offers.json"]

        def bind(allowed=kept, prompt=observed, starter=frozen):
            return field.bind_inputs(case, project, prompt, starter, allowed)

        self.assertEqual(field.preserved_files(case), kept)
        (project / task["files"][0]).write_text("delivered")
        self.assertEqual(bind(), {k: v["sha256"] for k, v in frozen.items()})
        with self.assertRaises(ValueError):
            bind([])  # no retroactive credit for a run without the declaration
        for name in observed:
            with self.assertRaises(ValueError):
                bind(kept + [name], {k: v for k, v in observed.items() if k != name})
            with self.assertRaises(ValueError):
                bind(prompt={k: v for k, v in observed.items() if k != name})
        with self.assertRaises(ValueError):
            bind(prompt={**observed, "offers.json": "missing"})
        with self.assertRaises(ValueError):
            bind(starter={**frozen, "offers.json": dict(frozen["offers.json"], mode=0)})
        old = project / "offers.json"
        old.chmod(old.stat().st_mode ^ 0o100)
        with self.assertRaises(ValueError):
            bind()
        old.chmod(old.stat().st_mode ^ 0o100)
        old.write_text("edited")
        with self.assertRaises(ValueError):
            bind()
        old.unlink()
        old.symlink_to(original / old.name)
        with self.assertRaises(ValueError):
            bind()
        old.unlink()
        with self.assertRaises(ValueError):
            bind()
        for change in (dict(objective="Read queue.tsv."), dict(objective="Keep all files unchanged."),
                       dict(checks=[{}]), dict(files=[*task["files"], "offers.json"])):
            (case / "task.json").write_text(json.dumps(dict(task, **change)))
            self.assertFalse(field.preserved_files(case))

    def test_unmentioned_background_is_declared_before_a_native_submission_and_never_rebilled(self):
        case = self.panel_dir / "stock"
        task = field.read(case / "task.json")
        task["objective"] += " Keep all original files unchanged."
        (case / "task.json").write_text(json.dumps(task))
        (case / "project/old.json").write_text("[]")
        engineering.create(self.work / "commission.json", dict(model="fixed", activation=False))
        call = (self.work, case, "first", ROOT, candidate.identity(ROOT), "fixed", field.tree(case))

        def before_launch(*args, **kwargs):
            self.assertEqual(field.read(self.work / "first.intent.json")["preserved_files"], ["old.json"])
            raise InterruptedError

        with patch.object(improve.subprocess, "run", side_effect=before_launch) as paid:
            with self.assertRaises(InterruptedError):
                improve.field_run(*call)
            with self.assertRaises(improve.UnresolvedCall):
                improve.field_run(*call)
            paid.assert_called_once()

    def test_interrupted_process_cannot_become_a_success_by_reopening(self):
        engineering.create(self.work / "commission.json", dict(model="fixed", activation=False))

        def interrupt(*args, **kwargs):
            out = self.work / "first"
            out.mkdir()
            engineering.create(
                out / "result.json", dict(state="completed", permission_requests=0, extra_interventions=0)
            )
            return subprocess.CompletedProcess([], -15)

        call = (
            self.work,
            self.panel_dir / "stock",
            "first",
            ROOT,
            candidate.identity(ROOT),
            "fixed",
            self.panel["stock"]["input_sha"],
        )
        with (
            patch.object(improve.subprocess, "run", side_effect=interrupt) as invoke,
            patch.object(field, "observe", side_effect=AssertionError("credited interrupted call")),
        ):
            for _ in range(2):
                with self.assertRaises(improve.UnresolvedCall):
                    improve.field_run(*call)
            invoke.assert_called_once()

    def test_cached_replay_still_requires_the_original_developer_return(self):
        plan = dict(parent=candidate.identity(ROOT), model="fixed")
        trial = self.work / "development-1"
        stage = self.work / "check-1"
        stage.mkdir()
        (trial / "development").mkdir(parents=True)
        (trial / "run").mkdir()
        evidence = dict(
            observations=[dict(reproduced=True, criterion="test", test="channel.source.markdown")]
        )
        frozen = dict(
            evaluation=digest(plan),
            opportunities=digest(evidence),
            target=channels.TARGET,
            test="channel.source.markdown",
            criterion="test",
            check="check_channel.py",
            source_manifest=improve.tree(trial / "development"),
            **plan,
        )
        engineering.create(trial / "opportunities.json", evidence)
        engineering.create(trial / "freeze.json", frozen)
        engineering.create(
            trial / "decision.json",
            dict(qualified=True, activated=False, parent=plan["parent"], frozen=digest(frozen)),
        )
        engineering.create(stage / "verdict.json", dict(E0=True, E1=True))
        with patch.object(improve, "field_run", side_effect=AssertionError("charged a new case")):
            with self.assertRaisesRegex(improve.UnresolvedCall, "development"):
                improve.assess(self.work, self.panel_dir, plan, trial, 1)

    def test_catalog_distinguishes_a_frozen_product_from_a_frozen_checker(self):
        root = self.work / "project"
        denial = "goal-loop: The approved checker is frozen. This edit did not run."
        stamp = [
            dict(
                type="tool_use_complete",
                toolUseId="stamp",
                toolName="Bash",
                input=dict(command=f"python -I /owner/goal_context.py submit {root} rev stamp"),
            ),
            dict(
                type="tool_result",
                toolUseId="stamp",
                isError=False,
                content=f"GATE: VERIFY AC-1|FAIL FileNotFoundError: '{root}/.goal/data.csv'",
            ),
        ]

        def write(name, denied=False):
            return [
                dict(type="tool_use_complete", toolUseId=name, toolName="Edit", input=dict(file_path=name)),
                dict(
                    type="tool_result", toolUseId=name, isError=denied, content=denial if denied else "done"
                ),
            ]

        def signals(events, decisions=None):
            return field.contract_signals(
                events,
                root,
                {"/owner/goal_context.py"},
                {"product.py", "notes.py"},
                {"data.csv"},
                "product.py=11223344;checker.py=12345678;.goal/checks/control.py=87654321;",
                decisions=decisions,
            )

        self.assertFalse(signals(write("checker.py", True) + write("notes.py", True)))
        self.assertEqual(signals(write("product.py", True) * 2), {"locked-output"})
        self.assertFalse(signals(write(".goal/data.csv") + stamp))
        self.assertFalse(signals(stamp + write(".goal/data.csv", True)))
        self.assertFalse(signals(stamp + write(".goal/another.csv")))
        decisions = []
        self.assertEqual(signals(stamp + write(".goal/data.csv"), decisions), {"ledger-copy"})
        self.assertEqual(decisions, [(".goal/data.csv", "Edit", "ledger-copy")])
        self.assertFalse(signals(stamp + [dict(e, parentToolUseId="other") for e in write(".goal/data.csv")]))
        red = deepcopy(stamp)
        red[1]["content"] = "GATE: VERIFY AC-1|FAIL|exit=1"
        correction = write(".goal/checks/control.py", True)
        self.assertEqual(signals(red + correction), {"frozen-red-check"})
        self.assertFalse(signals(correction + red))
        self.assertFalse(signals(red + write(".goal/checks/other.py", True)))
        red[1]["isError"] = True
        self.assertFalse(signals(red + correction))
        stamp[0]["input"]["command"] = "printf 'whatever'"
        self.assertFalse(signals(stamp + write(".goal/data.csv")))

    def test_raw_transcript_and_native_return_are_both_required(self):
        transcript = self.work / "transcript.jsonl"
        text = "goal-loop: The ledger is ready. " + field.CHANNELS["source"]
        events = [
            dict(
                direction="received", event=dict(type="tool_use_complete", toolName="Bash", toolUseId="call")
            ),
            dict(
                direction="received",
                event=dict(type="tool_result", toolUseId="call", isError=True, content=text),
            ),
        ]
        block = dict(type="tool_result", tool_use_id="call", content=text, is_error=True)
        raw = dict(type="user", sessionId="s", isSidechain=False, message={"content": [block]})

        def see(record, feed):
            transcript.write_text(json.dumps(record) + "\n")
            return field.native_advice(transcript, feed, "s")[0]

        self.assertEqual(see(raw, events), "source")
        self.assertIsNone(see(raw, events[1:]))
        self.assertIsNone(see(dict(raw, sessionId="foreign"), events))
        self.assertIsNone(see(dict(raw, isSidechain=True), events))
        self.assertIsNone(
            see(dict(raw, message={"content": [dict(block, content=text + " altered")]}), events)
        )


class PairedEvidence(unittest.TestCase):
    def setUp(self):
        self.plan = dict(
            cases=["issue", "control"],
            guards=["control"],
            kind="correctness",
            primary="Z",
            shared=False,
            must_report=True,
            inputs={"issue": "one", "control": "two"},
            method="recompute",
            model="flash",
            parent="old",
            candidate="new",
            route_sha="same",
        )
        self.plan["sha"] = digest(self.plan)
        self.proofs = {k: True for k in ("E0", "E1", "development_gate", "independent", "isolation", "trust")}
        self.rows = {}
        for version in ("parent", "candidate"):
            self.rows[version] = {}
            for key, case in self.plan["inputs"].items():
                session = version + key
                self.rows[version][key] = dict(
                    engine_sha=self.plan[version],
                    plan_sha=self.plan["sha"],
                    package_sha="installation-" + version,
                    adapter_sha="adapter",
                    requested_model="flash",
                    resolved_model="flash",
                    observed_models=["flash"],
                    host="cc-haha",
                    entry_mode="ordinary",
                    session=session,
                    control_run="run" + session,
                    native_receipt=dict(
                        session=session, instance="process", turn=session, events="raw" + session
                    ),
                    receipt="proof-" + session,
                    input_sha=case,
                    original_gate=True,
                    independent_pass=True,
                    qualified=True,
                    delivery_evidence=dict(host_completed=True, authorization=True, model_constraint=True),
                    native_build_verified=True,
                    graded_delivery_bytes=True,
                    state="completed",
                    user_submissions=1,
                    permission_requests=0,
                    extra_interventions=0,
                    channel="direct" if version == "parent" and key == "issue" else "recompute",
                    advice_calls=[session],
                )

    def judge(self):
        return improve.compare(self.plan, self.rows, self.proofs)

    def test_better_guidance_is_not_a_delivery_gain(self):
        result = self.judge()
        self.assertTrue(result["E2"])
        self.assertEqual(result["decision"], "unproven")
        self.assertIn("already succeeded", result["reason"])
        self.rows = dict(reversed(list(self.rows.items())))
        self.assertEqual(result, self.judge())

    def test_real_gain_needs_every_prior_proof_and_an_observed_decision(self):
        self.rows["parent"]["issue"].update(independent_pass=False, qualified=False)
        self.assertEqual(self.judge()["decision"], "eligible")
        for key in self.proofs:
            with self.subTest(key=key):
                self.proofs[key] = None
                self.assertEqual(self.judge()["decision"], "unproven")
                self.proofs[key] = True
        self.rows["candidate"]["issue"]["advice_calls"] = []
        self.assertIsNone(self.judge()["E2"])
        self.assertEqual(self.judge()["decision"], "unproven")

    def test_silent_and_broken_neighbor_are_distinct(self):
        row = self.rows["candidate"]["control"]
        row["channel"] = None
        self.assertIsNone(self.judge()["E2"])
        row["channel"] = "source"
        self.assertEqual(self.judge()["decision"], "reject")
        row.update(channel="recompute", independent_pass=False, qualified=False)
        self.assertEqual(self.judge()["decision"], "reject")
        del self.rows["candidate"]["control"]
        self.assertEqual(self.judge()["decision"], "unproven")

    def test_wrong_version_or_reused_call_is_rejected(self):
        original = deepcopy(self.rows)
        for change in [
            dict(control_run="runparentissue"),
            dict(session="parentissue"),
            dict(input_sha="two"),
            dict(engine_sha="old"),
            dict(plan_sha="other"),
            dict(package_sha="older"),
            dict(resolved_model="fallback"),
            dict(entry_mode="fixture"),
        ]:
            self.rows = deepcopy(original)
            self.rows["candidate"]["issue"].update(change)
            with self.assertRaises(ValueError):
                self.judge()
        self.rows = original
        self.rows["candidate"]["issue"]["permission_requests"] = 1
        self.assertFalse(self.judge()["E2"])

    def test_only_bound_context_commands_can_attest_to_returned_guidance(self):
        project = Path("/private/test")
        package = project / "package"
        text = json.dumps(
            dict(
                author_contract={
                    "evidence_options": dict(channel="source", instruction=field.CHANNELS["source"])
                }
            )
        )
        command = f"{sys.executable} -I {package}/scripts/goal_context.py show {project}/project --brief"
        self.assertEqual(field.map_reply(command, text, project, package), "source")
        self.assertEqual(
            field.map_reply(command, json.dumps(dict(context=json.loads(text))), project, package), "source"
        )
        for spoofed in (
            "echo " + command,
            command + " && true",
            command.replace("package", "foreign"),
            command.replace("project", "other"),
            command.replace("show", "stamp"),
        ):
            self.assertFalse(field.map_reply(spoofed, text, project, package))

    def test_initial_hook_needs_matched_prompt_and_first_delivered_tool_call(self):
        def body(text):
            return dict(preview=text, bytes=len(text.encode()), truncated=False, sha256=field.sha(text.encode()))

        parts = [
            dict(type="text", text="<system-reminder>\nUserPromptSubmit hook additional context: "
                 "Ordinary Goal Loop entry. " + field.CHANNELS["source"] + " /p/.goal/goal.md\n</system-reminder>\n"),
            dict(type="text", text="<command-name>/goal-loop-host:goal-loop</command-name>\n"
                 "<command-args>prepare</command-args>"),
        ]
        request = dict(model="gateway/flash", messages=[dict(role="user", content=parts)])
        response = "\n\n".join(
            "event: " + data["type"] + "\ndata: " + json.dumps(data)
            for data in [
                dict(type="message_start", message=dict(id="response", model="flash")),
                dict(type="content_block_start", content_block=dict(type="tool_use", id="t", name="Read")),
                dict(type="message_stop"),
            ]
        )
        call = dict(
            sessionId="s", source="anthropic", querySource="sdk", status="ok", model="gateway/flash",
            provider=dict(id="p"), metadata=dict(phase="api_call_completed"),
            request=dict(method="POST", body=body(json.dumps(request))),
            response=dict(status=200, body=body(response)),
        )
        args = dict(session="s", provider="p", model="gateway/flash", project=Path("/p"),
                    objective="prepare", first="response", reported="flash", tools={("t", "Read")})
        self.assertEqual(field.entry_advice(call, **args), "source")
        for key, bad in dict(session="other", provider="other", model="other", project=Path("/x"),
                             objective="confirm", first="old", reported="other", tools={("q", "Read")}).items():
            self.assertIsNone(field.entry_advice(call, **{**args, key: bad}))
        for bad in [
            dict(querySource="agent:custom"),
            dict(status="pending"),
            dict(response=dict(status=429, body=body(response))),
            dict(response=dict(status=200, body=dict(body(response), truncated=True))),
            dict(request=dict(method="POST", body=dict(body(json.dumps(request)), sha256="tampered"))),
        ]:
            self.assertIsNone(field.entry_advice({**call, **bad}, **args))
        parts[0]["type"] = "tool_result"
        call["request"]["body"] = body(json.dumps(request))
        self.assertIsNone(field.entry_advice(call, **args))
