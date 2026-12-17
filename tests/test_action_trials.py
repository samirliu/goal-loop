"""Executable scope and protection tests for ordinary advisory changes."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtools.autonomy import actions, engineering
from devtools.autonomy.hosts import ROOT
from scripts import goal_ordinary as ordinary


class Boundaries(unittest.TestCase):
    def test_draft_check_scope_preserves_original_checks_and_existing_files(self):
        from scripts import goal_context as context

        def row(key, command, marker="", expected="exit=0"):
            return f"- AC-{key} | business outcome | {marker}check: `{command}` | expected: {expected}"

        original = "node -e 'require(\"fs\").readFileSync(\"new.txt\")'"
        generated = "python3 -I -c 'import sys; open(sys.argv[1])' new.txt"
        criteria = [
            row(1, original),
            row(2, generated),
            row(3, generated, "initial: fail | "),
            row(4, generated.replace("new.txt", "old-new.txt")),
            row(5, generated, expected="judged"),
            row(6, "python3 existing.py new.txt"),
            row(7, "python3 -I .goal/checks/file.py"),
            row(8, "node --eval 'require(\"fs\").readFileSync(\"new.txt\")'"),
        ]
        self.assertEqual(list(context.draft_output_checks(criteria, f"Use `{original}`.", {"new.txt"})),
                         ["AC-2", "AC-7", "AC-8"])

    def test_handoff_exposes_only_frozen_approval_and_own_dispatch(self):
        from scripts import goal_host as host

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / ".goal"
            directory = state / "evidence/host"
            directory.mkdir(parents=True)
            goal = state / "goal.md"
            marker = "approved: 8ce7343d 2026-12-16 auto"
            goal.write_text("Private body\n\n" + marker + "\n")
            row = dict(id="1"*32, review={"contract": host.store._hash(goal.read_bytes())})
            record = directory / ("review-dispatch-" + row["id"] + ".json")
            payload = dict(version=1, ticket=row["id"], reviewer="reader", contract=row["review"]["contract"])
            host.save(record, payload)
            materials = host.review_materials(root, row, record, payload)
            self.assertEqual(set(materials), {"approval", "dispatch"})
            self.assertEqual(materials["approval"]["text"], marker)
            self.assertEqual(materials["approval"]["line"], 3)
            self.assertNotIn("Private body", json.dumps(materials))
            self.assertEqual(json.loads(materials["dispatch"]["text"])["payload"], payload)
            shown = {item["artifact"]: item["sha256"] for item in materials.values()}
            self.assertTrue(host.shown_sources_current(root, row, shown))
            self.assertFalse(host.shown_sources_current(root, row, dict(shown, **{".goal/state.rec": "x"})))
            other = directory / ("review-dispatch-" + "2"*32 + ".json")
            host.save(other, payload)
            with self.assertRaisesRegex(ValueError, "dispatch"):
                host.review_materials(root, row, other, payload)
            host.save(record, dict(payload, reviewer="other"))
            self.assertFalse(host.shown_sources_current(root, row, shown))
            with self.assertRaisesRegex(ValueError, "dispatch"):
                host.review_materials(root, row, record, payload)
            host.save(record, payload)
            goal.write_text("Another contract\n"+marker+"\n")
            with self.assertRaisesRegex(ValueError, "contract"):
                host.review_materials(root, row, record, payload)
            for text in ("no approval", marker+"\n"+marker+"\n", marker+"x"*260, "x"*65536+"\n"+marker):
                goal.write_text(text)
                row["review"]["contract"] = host.store._hash(goal.read_bytes())
                payload["contract"] = row["review"]["contract"]
                host.save(record, payload)
                self.assertNotIn("approval", host.review_materials(root, row, record, payload))
            goal.write_bytes(("body\r\n"+marker+"\r\n").encode())
            row["review"]["contract"] = host.store._hash(goal.read_text().encode())
            with self.assertRaisesRegex(ValueError, "dispatch"):
                host.review_materials(root, row, record, payload)
            payload["contract"] = row["review"]["contract"]
            host.save(record, payload)
            approval = host.review_materials(root, row, record, payload)["approval"]
            self.assertEqual(approval, dict(artifact=".goal/goal.md", line=2, text=marker,
                                            sha256=host.store._hash(goal.read_bytes())))
            goal.unlink()
            goal.symlink_to(other)
            with self.assertRaises(ValueError):
                host.review_materials(root, row, record, payload)

    def test_only_initial_unclaimed_mapped_reviews_can_use_the_projection(self):
        from scripts import goal_host, goal_host_config, goal_quality

        row = dict(
            review_kind="initial",
            backend="claude",
            project="/project",
            review=dict(process_basis="frozen", request="deliver"),
        )
        offer = dict(
            header="ticket",
            role="reader",
            prompt="ticket\nreview",
            ready_command="ready",
            controller_action="dispatch",
        )
        with (
            patch.object(goal_host, "response", return_value=offer),
            patch.object(
                goal_host,
                "module",
                side_effect={"goal_ordinary": ordinary, "goal_host_config": goal_host_config,
                             "goal_quality": goal_quality}.__getitem__,
            ),
            patch.object(goal_host_config, "mapped_shell", return_value=[]) as profile,
            patch.dict(ordinary.ADVICE, {"review-copy": ("reader-brief", "reader-command"), "review-handoff": ()}),
        ):
            self.assertNotIn("prompt", goal_host.review_invitation(row))
            for update in (
                dict(review_kind="supplement"),
                dict(review_kind="format-retry"),
                dict(review_kind="revision"),
                dict(call_id="assigned"),
                dict(codex_hooks=True),
                dict(backend="codex"),
                dict(review={}),
            ):
                self.assertEqual(goal_host.review_invitation(dict(row, **update)), offer)
            profile.return_value = None
            self.assertEqual(goal_host.review_invitation(row), offer)

    def test_controller_projection_never_changes_assignment_or_nonordinary_calls(self):
        offer = dict(
            role="reader",
            ticket="id",
            controller_action="give header",
            header="header",
            prompt="header\noriginal obligations",
            ready_command="ready",
            deadline_epoch=142.0,
        )
        original = deepcopy(offer)
        with patch.dict(ordinary.ADVICE, {"review-copy": ("reader-command", "reader-brief"), "review-handoff": ()}):
            projected = ordinary.controller_view(offer)
            self.assertEqual(
                projected, {k: v for k, v in offer.items() if k not in ("prompt", "ready_command")}
            )
            self.assertEqual(offer, original)
            for extra in [
                dict(state="in-flight"),
                dict(spawn_message="codex"),
                dict(prompt="wrong ticket"),
                dict(controller_action=None),
                dict(header=None),
            ]:
                prior = dict(offer, **extra)
                self.assertEqual(ordinary.controller_view(prior), prior)

    def test_entry_and_repeat_hints_never_replace_authority(self):
        with patch.dict(ordinary.ADVICE, {k: v[1] for k, v in actions.ACTIONS.items()}):
            advice = ordinary.entry_advice({"record.csv": "source"})
            self.assertIn("Read the existing .goal/work-plan.md", advice)
            self.assertIn("Use Read on the named project input", advice)
            self.assertNotIn("mechanical AC", ordinary.entry_advice({}, supplied=True))
            self.assertNotIn("named project input", ordinary.entry_advice({}))
            for mode, reason in [
                ("diagnostic", "progress"),
                ("wait", "repeat-unchanged"),
                ("direct", "gate-ready"),
            ]:
                self.assertFalse(ordinary.repeat_advice(dict(reason_code=reason, mode=mode)))
            self.assertIn(
                "failed observation",
                ordinary.repeat_advice(dict(mode="diagnostic", reason_code="repeat-unchanged")),
            )


class NarrowScope(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.project = self.work / "project"
        self.target = self.project / actions.TARGET
        self.target.parent.mkdir(parents=True)
        self.original = (ROOT / actions.TARGET).read_bytes()

    def patch_bytes(self, name, keys):
        old = ('  "' + name + '": []').encode()
        return self.original.replace(old, ('  "' + name + '": ' + json.dumps(keys)).encode())

    def test_all_scopes_have_independent_counterexample_and_exact_grade(self):
        for i, (name, (_, keys, _, _)) in enumerate(actions.ACTIONS.items()):
            with self.subTest(name=name):
                probe = actions.probe(self.work, name, [("a", "b")])
                if name == "review-copy" and ordinary.ADVICE["review-handoff"]:
                    # A direct handoff already removes the controller's duplicate assignment.
                    self.assertFalse(engineering.measure(ROOT, probe, self.work)["reproduced"])
                    continue
                if ordinary.ADVICE[name]:
                    self.assertIn(keys[0], ordinary.ADVICE[name])
                    self.assertLessEqual(set(ordinary.ADVICE[name]), set(keys))
                    self.assertFalse(engineering.measure(ROOT, probe, self.work)["reproduced"])
                    continue
                shutil.copyfile(probe.public, self.project / probe.public.name)
                self.target.write_bytes(self.original)
                self.assertEqual(
                    engineering.replay(self.project, probe, self.work, "before" + str(i))["exit"], 1
                )
                self.assertTrue(engineering.measure(ROOT, probe, self.work)["reproduced"])
                grade = self.work / "grade.py"
                grade.write_text(probe.private)
                for selected in [keys[:1], keys[::-1]]:
                    self.target.write_bytes(self.patch_bytes(name, selected))
                    self.assertTrue(actions.verify_scope(ROOT, self.project, name))
                    self.assertEqual(
                        engineering.replay(self.project, probe, self.work, "after" + str(i))["exit"], 0
                    )
                    result = subprocess.run([sys.executable, "-BI", grade, self.project], capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                valid = self.patch_bytes(name, keys)
                for forbidden in [
                    self.original,
                    valid + b"print('code')\n",
                    self.patch_bytes(name, keys[1:]),
                    self.patch_bytes(name, keys * 2),
                    valid.replace(b"  ", b" ", 1),
                ]:
                    self.target.write_bytes(forbidden)
                    with self.assertRaisesRegex(ValueError, "outside"):
                        actions.verify_scope(ROOT, self.project, name)
        with self.assertRaisesRegex(ValueError, "unregistered"):
            engineering.replay_args("action.review-copy extra")

    def test_bad_delivery_duplicates_or_unbound_evidence_cannot_fund_speed_work(self):
        panel = {k: dict(role="discover", input_sha=k) for k in ("one", "two")}
        rows = {
            k: dict(
                submission=k,
                receipt=k,
                input_sha=k,
                engine_sha="v",
                qualified=True,
                original_gate=True,
                independent_pass=True,
                episode=dict(
                    losses=[
                        dict(
                            defect="review-copy",
                            kind="latency",
                            phase="delegation",
                            condition="v",
                            submission=k,
                            replay="review-copy",
                            evidence=k,
                        )
                    ]
                    * 2
                ),
            )
            for k in panel
        }
        probes, _ = actions.discover(panel, rows, self.work / "two")
        self.assertEqual(len(probes[0].evidence), 2)
        rows["two"]["engine_sha"] = rows["two"]["episode"]["losses"][0]["condition"] = "other-build"
        self.assertFalse(actions.discover(panel, rows, self.work / "different-builds")[0])
        rows["two"]["engine_sha"] = rows["two"]["episode"]["losses"][0]["condition"] = "v"
        rows["two"]["independent_pass"] = False
        self.assertFalse(actions.discover(panel, rows, self.work / "one")[0])
        rows["two"]["submission"] = "other"
        with self.assertRaisesRegex(ValueError, "foreign"):
            actions.discover(panel, rows, self.work / "other")


class Efficiency(unittest.TestCase):
    def setUp(self):
        from devtools.autonomy import improve
        from scripts.goal_model_route import digest

        self.panel = {
            f"k{i}": dict(
                input_sha=f"input{i}",
                request_sha=f"request{i}",
                source_sha=f"source{i}",
                family="discovery" if i >= 10 else f"family{i % 3}",
                role="discover" if i >= 10 else "neighbor" if i == 9 else "affected",
            )
            for i in range(12)
        }
        self.plan = dict(
            kind="efficiency",
            primary="seconds",
            retired=dict(cases=[]),
            model="go/model",
            route_sha="same",
            protocol=actions.protocol(self.panel, {"cases": []}),
        )
        self.field = improve.evaluation(
            self.plan, self.panel, "review-copy", None, dict(parent="old", candidate="new")
        )
        self.rows = {}
        self.proofs = dict(
            E0=True, E1=True, development_gate=True, independent=True, isolation=True, trust=True
        )
        for label in ("parent", "candidate"):
            changed = label == "candidate"
            self.rows[label] = {}
            for k in self.field["cases"]:
                session = f"{k}-{label}"
                proof = dict(
                    initial=True,
                    controller_prompt=not changed,
                    sent_header=changed,
                    sent_bytes=82 if changed else 2400,
                    assigned_bytes=2400,
                    header_bytes=82,
                    assignment=f"assignment-{session}",
                    evidence=f"receipt-{session}",
                )
                episode = dict(reviews=[proof], losses=[] if changed else [dict(defect="review-copy")])
                self.rows[label][k] = dict(
                    host="cc-haha",
                    entry_mode="ordinary",
                    session=session,
                    control_run=session,
                    requested_model="go/model",
                    resolved_model="go/model",
                    observed_models=["go/model"],
                    engine_sha=self.field[label],
                    package_sha=f"package-{label}",
                    adapter_sha="hooks",
                    plan_sha=self.field["sha"],
                    input_sha=self.field["inputs"][k],
                    receipt=session,
                    native_receipt=dict(session=session, instance="computer", turn=session, events=session),
                    original_gate=True,
                    independent_pass=True,
                    native_build_verified=True,
                    graded_delivery_bytes=True,
                    qualified=True,
                    state="completed",
                    permission_requests=0,
                    extra_interventions=0,
                    user_submissions=1,
                    delivery_evidence=dict(host_completed=True, model_constraint=True, authorization=True),
                    seconds=90 if changed else 100,
                    episode=episode,
                    originals=dict(episode=digest(episode)),
                )

    def judge(self):
        from devtools.autonomy import improve

        return improve.compare(self.field, self.rows, self.proofs)

    def test_indexed_discovery_without_loss_waits_and_reopens_without_a_live_call(self):
        from devtools.autonomy import improve

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            work, panel, index = home / "trial", home / "panel", home / "exports.json"
            panel.mkdir()
            sources = {}
            for key, case in self.panel.items():
                if case["role"] == "discover":
                    source = home / key
                    source.mkdir()
                    engineering.create(source / "freeze.json", {"build": "historical"})
                    sources[key] = str(source)
            engineering.create(index, sources)

            def observe(case, source, build, model, *, efficiency):
                self.assertEqual((source, build, model), (home / case.name, "historical", "pin"))
                self.assertTrue(efficiency)
                # The metric and exact reserved inputs must predate even discovery.
                frozen = engineering.read(work / "commission.json")
                self.assertEqual(frozen["protocol"], self.plan["protocol"])
                self.assertEqual(frozen["exports"], sources)
                return dict(input_sha=self.panel[case.name]["input_sha"], session=case.name, receipt=case.name,
                            submission=case.name, original_gate=True, qualified=True, independent_pass=True,
                            episode={"losses": []})

            def execute(limit=1):
                return improve.execute(work, panel, "improve", "pin", limit, index, efficiency=True)

            with (
                patch.object(improve.channels, "freeze_panel", return_value=self.panel),
                patch.object(improve.trial_route, "binding", return_value=None),
                patch.object(improve.field, "observe", side_effect=observe),
                patch.object(improve, "field_run", side_effect=AssertionError("business dispatch")),
                patch.object(engineering, "cc_command", side_effect=AssertionError("paid development")),
            ):
                with self.assertRaisesRegex(ValueError, "one intervention"):
                    execute(2)
                result = execute()
                self.assertEqual(result["decisions"][0]["status"], "waiting")
                self.assertEqual(execute(), result)
                self.assertFalse(result["activated"])
                index.write_text("{}")
                with self.assertRaisesRegex(ValueError, "incomplete discovery"):
                    execute()

    def test_ten_percent_is_an_inclusive_threshold_with_a_real_delivery_denominator(self):
        accepted = self.judge()
        self.assertEqual(accepted["decision"], "eligible")
        self.assertEqual(accepted["metrics"]["parent"]["Q"], 10)
        self.assertEqual(accepted["metrics"]["candidate"]["seconds"], 90)
        self.assertEqual(accepted["timing"], dict(
            both_qualified=10, faster=10, slower=0, tied=0,
            gain_percent=10, leave_one_out_gain_percent=[10, 10],
        ))
        row = self.rows["candidate"]["k2"]
        row["seconds"] = 90.1
        self.assertEqual(self.judge()["decision"], "no-gain")
        row["seconds"] = None
        self.assertEqual(self.judge()["decision"], "unproven")
        self.assertIsNone(self.judge()["timing"])

    def test_timing_keeps_failed_work_and_distinguishes_a_single_large_win(self):
        for r in self.rows["candidate"].values():
            r["seconds"] = 100
        self.rows["candidate"]["k0"]["seconds"] = 10
        result = self.judge()
        self.assertEqual(result["decision"], "no-gain")
        self.assertEqual(result["timing"]["leave_one_out_gain_percent"], [0, 10])
        self.assertEqual(result["timing"]["tied"], 9)
        self.rows["candidate"]["k1"].update(independent_pass=False, qualified=False)
        result = self.judge()
        self.assertEqual(result["decision"], "reject")
        self.assertEqual(result["timing"]["both_qualified"], 9)
        self.assertEqual(result["timing"]["gain_percent"], -1.11)

    def test_quality_cost_or_intervention_cannot_be_hidden_by_a_fast_pair(self):
        for field in ("independent_pass", "original_gate", "extra_interventions"):
            row = self.rows["candidate"]["k0"]
            v = row[field]
            row[field] = 1 if field == "extra_interventions" else False
            self.assertEqual(self.judge()["decision"], "reject", field)
            row[field] = v
        self.rows["parent"]["k0"].update(independent_pass=False, qualified=False)
        self.rows["candidate"]["k9"].update(independent_pass=False, qualified=False)
        self.assertEqual(self.judge()["decision"], "reject")

    def test_reviewer_must_receive_full_assignment_and_controller_must_change(self):
        from scripts.goal_model_route import digest

        for row in self.rows["candidate"].values():
            row["episode"]["reviews"][0].update(sent_header=False)
            row["originals"]["episode"] = digest(row["episode"])
        self.assertEqual(self.judge()["decision"], "unproven")
        self.rows["candidate"]["k1"]["episode"]["reviews"][0]["sent_header"] = True
        self.assertIsNone(self.judge()["E2"])
        row = self.rows["candidate"]["k1"]
        row["episode"]["reviews"][0]["assignment"] = None
        row["originals"]["episode"] = digest(row["episode"])
        self.assertEqual(self.judge()["decision"], "unproven")

    def test_handoff_requires_real_reader_savings_and_rejects_citation_regression(self):
        from devtools.autonomy import improve
        from scripts.goal_model_route import digest

        self.field = improve.evaluation(
            self.plan, self.panel, "review-handoff", None, dict(parent="old", candidate="new")
        )
        for side, rows in self.rows.items():
            candidate = side == "candidate"
            for row in rows.values():
                row["plan_sha"] = self.field["sha"]
                episode = row["episode"]
                if not candidate:
                    episode["losses"] = [dict(defect="review-handoff")]
                episode["reviews"][0]["reader"] = dict(
                    inline=candidate, reads=0 if candidate else 1, tools=2, proof="bound"
                )
                row["originals"]["episode"] = digest(episode)
        result = self.judge()
        self.assertEqual(result["decision"], "eligible")
        self.assertEqual(result["review_counts"]["parent"]["extra_evidence_reads"], 10)
        self.assertEqual(result["review_counts"]["candidate"]["extra_evidence_reads"], 0)
        row = self.rows["candidate"]["k0"]
        item = row["episode"]["reviews"][0]

        def decision():
            row["originals"]["episode"] = digest(row["episode"])
            return self.judge()["decision"]

        item["reader"]["inline"] = False
        self.assertEqual(decision(), "unproven")
        item["reader"].update(inline=True, proof=None)
        self.assertEqual(decision(), "unproven")
        item["reader"].update(proof="bound", reads=10, tools=11)
        self.assertEqual(decision(), "unproven")
        item["reader"].update(reads=0, tools=1)
        item.update(supplemented=True, missing_pass_file=True)
        self.assertEqual(decision(), "reject")

    def test_partial_old_or_exposed_comparison_cannot_earn_credit(self):
        with self.assertRaisesRegex(ValueError, "exposed"):
            actions.protocol(self.panel, dict(cases=["k3"]))
        for mutation in ["small", "family", "leak", "guard"]:
            other = deepcopy(self.panel)
            if mutation == "small":
                other.pop("k0")
            elif mutation == "family":
                for row in other.values():
                    row["family"] = "one"
            elif mutation == "leak":
                other["k2"]["family"] = "discovery"
            else:
                other["k9"]["role"] = "affected"
            with self.assertRaises(ValueError):
                actions.protocol(other, dict(cases=[]))
        del self.rows["candidate"]["k3"]
        self.assertEqual(self.judge()["decision"], "unproven")

    def test_entry_requires_measured_change_and_diagnosis_requires_a_following_edit(self):
        from scripts.goal_model_route import digest

        def bound(episode):
            return dict(episode=episode, originals=dict(episode=digest(episode)))

        for name in set(actions.ACTIONS) - {"review-copy", "review-handoff"}:
            a = dict(losses=[dict(defect=name)])
            b = dict(losses=[], entry=[name], entry_calls=["verified"], followed=[])
            self.assertFalse(actions.witness(name, bound(a), bound(b)))
            b["followed"].append(name)
            self.assertTrue(actions.witness(name, bound(a), bound(b)))
            if name != "repeat-check":
                b["entry_calls"] = []
                self.assertIsNone(actions.witness(name, bound(a), bound(b)))

    def test_elapsed_time_reconstructed_from_admission_and_terminal(self):
        from devtools.autonomy import field

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp).resolve()

            def verify(seconds, events=()):
                field.check_efficiency(
                    folder,
                    dict(origin=dict(epoch=20)),
                    dict(
                        seconds=seconds,
                        session="session",
                        permission_requests=0,
                        extra_interventions=0,
                        child_models={},
                    ),
                    dict(terminal_at=80.5),
                    events,
                    folder / "primary.jsonl",
                    "model",
                    None,
                )

            verify(60.5)
            with self.assertRaisesRegex(ValueError, "interval"):
                verify(40)
            with self.assertRaisesRegex(ValueError, "intervened"):
                verify(60.5, [dict(event=dict(type="computer_use_permission_request"))])
            (folder / "interventions.jsonl").write_text('{"type":"followup"}\n')
            with self.assertRaisesRegex(ValueError, "intervened"):
                verify(60.5)
