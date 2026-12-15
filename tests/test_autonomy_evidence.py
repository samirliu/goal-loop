"""Delivery, model attribution, and eligibility use different evidence."""

import unittest
import tempfile
import os
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy
from types import SimpleNamespace

from devtools.autonomy import artifacts, candidate, engineering, evaluate, promotion
from scripts.goal_model_route import digest


def delivery(**changes):
    row = dict(
        state="completed",
        qualified=False,
        original_gate=True,
        independent_pass=True,
        native_build_verified=True,
        graded_delivery_bytes=True,
        permission_requests=0,
        extra_interventions=0,
        user_submissions=1,
        seconds=1,
        delivery_evidence=dict(host_completed=True, authorization=True, model_constraint=True),
    )
    return dict(row, **changes)


class Measurement(unittest.TestCase):
    def test_no_model_field_is_not_a_business_failure(self):
        row = delivery()
        result = evaluate.metrics([row], 1)
        self.assertEqual(
            [result[k] for k in ("G", "I", "A", "Q", "Z", "strict_qualified")], [1, 1, 0, 1, 1, 0]
        )
        self.assertFalse(row["qualified"])
        self.assertEqual(evaluate.metrics([delivery(delivery_evidence=None)], 1)["Q"], 0)
        for key in ("host_completed", "authorization", "model_constraint"):
            for value in (False, None):
                other = deepcopy(row)
                other["delivery_evidence"][key] = value
                result = evaluate.metrics([other], 1)
                self.assertEqual((result["Q"], result["unknown"]), (0, int(value is None)))
        self.assertEqual(evaluate.metrics([delivery(withheld="paused")], 1)["Q"], 0)

    def test_cost_coverage_and_intervention_bounds(self):
        rows = [delivery(permission_requests=1, extra_interventions=2), delivery(extra_interventions=None)]
        result = evaluate.metrics(rows, 3)
        self.assertEqual((result["G"], result["Q"], result["Z"], result["A"]), (2, 2, 0, 1))
        self.assertEqual((result["Z_upper"], result["unknown"]), (2, 1))
        self.assertIsNone(result["seconds"])
        for currencies in [("USD", "EUR"), ("USD", None), (None, None)]:
            rows = [delivery(currency=c, cost=1) for c in currencies]
            self.assertIsNone(evaluate.metrics(rows, 2)["cost"])
        rows = [delivery(currency="USD", cost=1), delivery(currency="USD", cost=3, independent_pass=False)]
        result = evaluate.metrics(rows, 2)
        self.assertEqual((result["cost"], result["seconds"], result["G"], result["Q"]), (4, 2, 2, 1))


class DevelopmentHistory(unittest.TestCase):
    def test_evaluation_freezes_driver_tests_and_guard_selection_before_development(self):
        with tempfile.TemporaryDirectory() as tmp:
            trial = Path(tmp).resolve()
            parent = trial / "repo"
            for part in ("assets", "scripts", "tests", "devtools"):
                (parent / part).mkdir(parents=True)
            (parent / "assets/install-files.json").write_text('["assets/install-files.json","scripts/a.py"]')
            (parent / "scripts/a.py").write_text("x = 1")
            test = parent / "tests/test_control.py"
            test.write_text("assert x")
            (parent / "devtools/worker.py").write_text("launch()")
            original = candidate.identity(parent)
            guards = ["tests.test_control.Checks.test_guard"]
            frozen = artifacts.freeze_sources(parent, trial, guards)
            folder = trial / "sources" / frozen["digest"]
            plan = dict(validation=frozen)
            self.assertEqual(candidate.validation_source(parent, trial, plan, guards), folder)
            with self.assertRaisesRegex(ValueError, "evaluation inputs"):
                candidate.validation_source(parent, trial, plan, ["tests.test_control.Checks.test_other"])
            test.write_text("pass")
            self.assertEqual(candidate.identity(parent), original)
            with self.assertRaisesRegex(ValueError, "evaluation inputs"):
                candidate.validation_source(parent, trial, plan, guards)
            test.write_text("assert x")
            (folder / "devtools/worker.py").write_text("changed()")
            with self.assertRaisesRegex(ValueError, "evaluation inputs"):
                candidate.validation_source(parent, trial, plan, guards)

    def test_protected_replay_requires_all_registered_checks_to_run(self):
        for log in (
            "Ran 0 tests in 0s\n\nOK",
            "Ran 2 tests in 0s\n\nOK (skipped=1)",
            "Ran 1 test in 0s\n\nOK",
        ):
            self.assertFalse(engineering.tests_passed(0, log, 2))
        self.assertTrue(engineering.tests_passed(0, "Ran 2 tests in 0.1s\n\nOK\n", 2))

    def test_incompatible_or_skipped_driver_blocks_development_before_dispatch(self):
        from dataclasses import replace
        from devtools.self_improvement_trials import catalog

        probe = replace(catalog([])[-1], evidence=(("run", "proof"),))
        for code, final in [(1, "FAILED (errors=1)"), (0, "OK (skipped=1)")]:
            with (
                self.subTest(final=final),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(engineering, "fingerprint", return_value="parent"),
                patch.object(engineering, "measure", return_value={"reproduced": True}),
                patch.object(engineering, "cc_command") as dispatch,
                patch.object(engineering.subprocess, "run") as execute,
            ):
                execute.return_value = SimpleNamespace(
                    returncode=code, stdout=f"Ran 1 test in 1s\n\n{final}\n"
                )
                out = Path(tmp) / "trial"
                mask = os.umask(0o077)
                try:
                    engineering.develop(out, "Repair handoff", [probe])
                finally:
                    os.umask(mask)
                dispatch.assert_not_called()
                execute.assert_called_once()
                decision = engineering.read(out / "decision.json")
                self.assertEqual(decision["status"], "waiting")
                self.assertFalse(decision["activated"])
                check = decision["prerequisites"][0]
                self.assertIn("test_worker_handoff", check["test"])
                self.assertFalse(check["passed"])
                self.assertEqual(
                    check["log_sha"], engineering.sha((out / (check["test"] + ".log")).read_bytes())
                )
                self.assertFalse((out / "freeze.json").exists())
                self.assertEqual(engineering.consumed([out]), set())

    def test_unwritable_selected_loss_is_not_consumed_or_dispatched(self):
        probe = engineering.Probe(
            "delivery",
            "protect input",
            "verification",
            "unavailable",
            "registered",
            "failure",
            (("run", "proof"),),
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(engineering, "fingerprint", return_value="parent"),
        ):
            out = Path(tmp) / "trial"
            mask = os.umask(0o077)
            try:
                with patch.object(engineering, "measure", return_value={"reproduced": True}):
                    engineering.develop(out, "Protect input", [probe])
            finally:
                os.umask(mask)
            self.assertTrue(engineering.read(out / "opportunities.json")["selected"])
            self.assertFalse((out / "run").exists())
            self.assertEqual(engineering.consumed([out]), set())
            decision = engineering.read(out / "decision.json")
            self.assertEqual(decision["status"], "waiting")
            self.assertEqual(decision["criterion"], probe.criterion)
            self.assertFalse(decision["activated"])

    def test_only_reproduced_selected_evidence_is_closed_and_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            row = dict(
                kind="delivery", criterion="checks", phase="verify", condition="parent", defect="scope"
            )
            key = tuple(row.values())
            ledger = dict(
                parent="parent",
                selected=key,
                observations=[
                    dict(row, reproduced=True, evidence="one"),
                    dict(row, reproduced=False, evidence="two"),
                ],
            )
            plan = dict(parent="parent", criterion="checks", opportunities=digest(ledger))
            engineering.create(out / "opportunities.json", ledger)
            engineering.create(out / "freeze.json", plan)
            engineering.create(out / "decision.json", dict(status="retain-parent", frozen=digest(plan)))
            self.assertEqual(engineering.consumed([out]), {(key, "one")})
            (out / "freeze.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "unbound development history"):
                engineering.consumed([out])


class Proposal(unittest.TestCase):
    def setUp(self):
        self.registry = SimpleNamespace(
            state=SimpleNamespace(root=Path("/isolated")),
            current=lambda: dict(id=1, healthy=True, version="v1"),
        )
        self.manifests = {
            k: dict(
                package_sha={"codex": k},
                engine_sha="engine-" + k,
                adapter_sha={"codex": "a"},
                route_sha="route",
            )
            for k in ("v1", "v2")
        }
        self.proofs = {
            k: True for k in ("E0", "E1", "E2", "development_gate", "independent", "isolation", "trust")
        }
        self.plan = dict(
            cases=["defect", "neighbor"], guards=["neighbor"], kind="correctness", primary="Z", shared=False
        )
        self.plan["sha"] = digest(self.plan)

        def group(k):
            return {
                i: delivery(
                    verified=True,
                    input_sha=i,
                    receipt=k + i,
                    host="codex",
                    entry_mode="ordinary",
                    build=k,
                    engine_sha="engine-" + k,
                    adapter_sha="a",
                    route_sha="route",
                    plan_sha=self.plan["sha"],
                    triggered=i == "defect",
                    requested_model="a",
                    resolved_model="a",
                    native_receipt=dict(instance=k, session=i, turn=k + i, events=k + i),
                    observed_models=None,
                )
                for i in self.plan["cases"]
            }

        self.before = group("v1")
        self.before["defect"].update(state="failed", original_gate=False, independent_pass=False)
        self.before["defect"]["delivery_evidence"]["host_completed"] = False
        self.after = group("v2")

    def check(self):
        with patch.object(promotion, "verify", side_effect=lambda _, k: self.manifests[k]):
            return promotion.proposal(self.plan, self.before, self.after, self.registry, "v2", self.proofs)[
                "decision"
            ]

    def test_observed_name_optional_but_mismatch_rejected(self):
        self.assertEqual(self.check(), "eligible")
        self.after["defect"]["observed_models"] = ["wrong"]
        self.assertEqual(self.check(), "reject")
        self.after["defect"]["observed_models"] = ["a"]
        self.after["defect"]["reroutes"] = [dict(toModel="other")]
        self.assertEqual(self.check(), "reject")

    def test_missing_or_changed_proof_is_not_a_success(self):
        clean = deepcopy(self.after)
        for key in ("engine_sha", "adapter_sha", "native_receipt", "resolved_model", "route_sha"):
            self.after = deepcopy(clean)
            self.after["neighbor"][key] = None
            self.assertEqual(self.check(), "unproven", key)
        self.after = clean
        self.after["neighbor"]["native_receipt"] = self.after["defect"]["native_receipt"]
        self.assertEqual(self.check(), "unproven")

    def test_routing_improvement_must_reach_the_registered_node(self):
        keys = list(range(10))
        plan = dict(
            kind="routing",
            primary="seconds",
            guards=keys,
            cases=keys,
            node="implementation",
            shared=False,
            families={k: k % 3 for k in keys},
        )
        plan["sha"] = digest(plan)
        root = self.manifests["v1"]
        child = dict(root, route_sha="next")

        def inputs(route, speed):
            rows = {}
            for key in keys:
                row = dict(
                    self.after["neighbor"],
                    build="v1",
                    engine_sha="engine-v1",
                    route_sha=route,
                    plan_sha=plan["sha"],
                    seconds=speed,
                    receipt=route + str(key),
                    control_run=route + str(key),
                )
                row["native_receipt"] = dict(
                    instance=route, session=str(key), turn=str(key), events=row["receipt"]
                )
                rows[key] = row
            return rows

        baseline, candidate = inputs("route", 10), inputs("next", 9)

        def check():
            return promotion.assessment(plan, baseline, candidate, root, child, self.proofs)["decision"]

        self.assertEqual(check(), "unproven")
        for rows in (baseline, candidate):
            row = rows[0]
            row["accepted_dispatch"] = dict(
                node="implementation",
                execution_status="completed",
                dispatch_id=row["receipt"],
                scope=dict(run=row["control_run"]),
                binding=dict(route_sha=row["route_sha"]),
                host="cc-haha",
                contribution=dict(file="answer"),
                native_receipt=dict(
                    instance="worker", session=row["receipt"], turn="t", events="work-" + row["receipt"]
                ),
                requested_model="first",
                resolved_model="first",
            )
            row["next_check"] = "verification-" + row["receipt"]
        self.assertEqual(check(), "unproven")
        candidate[0]["accepted_dispatch"].update(requested_model="second", resolved_model="second")
        self.assertEqual(check(), "eligible")
        candidate[0]["next_check"] = None
        self.assertEqual(check(), "unproven")

    def test_explicit_actual_model_proof_is_stricter_and_no_pointer_is_needed(self):
        self.plan.pop("sha")
        self.plan["must_report"] = True
        self.plan["sha"] = digest(self.plan)
        for row in [*self.before.values(), *self.after.values()]:
            row["plan_sha"] = self.plan["sha"]
        self.assertEqual(self.check(), "unproven")
        for row in [*self.before.values(), *self.after.values()]:
            row["observed_models"] = ["a"]
        self.assertEqual(
            promotion.assessment(
                self.plan, self.before, self.after, self.manifests["v1"], self.manifests["v2"], self.proofs
            )["decision"],
            "eligible",
        )
