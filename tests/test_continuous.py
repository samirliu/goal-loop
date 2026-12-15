"""Real registration hooks, durable admission and publication. Never launches a model."""

import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from devtools.autonomy import continuous as flow, supervisor
from devtools.autonomy.state import State
from devtools.continuous_trials import prepare, send, write
from scripts import goal_campaign, goal_host


class Continuous(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.demo = Path(temporary.name).resolve() / "example"
        self.config = prepare(self.demo, "f" * 64)
        self.project = self.demo / "station"
        self.home = self.demo / "control"
        self.root = self.home / self.config["id"]
        self.scope = patch.dict(os.environ, {"GOAL_AUTONOMY_HOME": str(self.home)})
        self.scope.start()
        self.addCleanup(self.scope.stop)
        (self.root / "work").mkdir(parents=True)
        self.state = State(self.root, supervisor.validate(self.config), enrolled=True)
        self.addCleanup(self.state.db.close)
        self.state.acquire()
        self.request = self.config["objective"]
        directory = goal_campaign.address(self.home, self.project)
        directory.mkdir(parents=True)
        write(
            directory / (goal_campaign.key(self.request) + ".json"),
            dict(id=self.config["id"], config_sha=goal_campaign.key(self.state.current()["config"])),
        )

    def entry(self, backend="claude", text=None, session="real-owner", turn="real-turn"):
        text = self.request if text is None else text
        command = "$goal-loop " if backend == "codex" else "/goal-loop-host:goal-loop "
        payload = dict(
            hook_event_name="UserPromptSubmit",
            session_id=session,
            cwd=str(self.project),
            prompt=command + text,
            turn_id=turn,
        )
        return goal_host.hook(payload, backend, plugin_entry=backend == "codex")

    def test_exact_enrollment_before_entry_for_both_hosts(self):
        with self.assertRaisesRegex(ValueError, "awaiting"):
            self.state.control("resume")
        self.assertIsNone(goal_campaign.route(self.project, "Only do this once", "claude", "owner", {}))
        for backend in ("codex", "claude"):
            self.assertIn("campaign archive", self.entry(backend)["reason"])
            self.assertIn("campaign archive", self.entry(backend)["reason"])
        self.assertEqual(self.state.db.execute("SELECT count(*) FROM submission").fetchone()[0], 2)
        self.assertFalse((self.project / ".goal").exists())
        self.assertEqual(self.state.current()["desired"], "running")
        self.assertIn("paused", self.entry("claude", "暂停这项持续委托", turn="pause")["reason"])
        self.assertIsNone(goal_campaign.route(self.project, "恢复这项持续委托", "claude", "foreign", {}))
        self.assertEqual(self.state.current()["desired"], "paused")
        self.assertIn("running", self.entry("claude", "恢复这项持续委托", turn="resume")["reason"])
        self.assertIn("stopped", self.entry("codex", "停止持续委托", turn="stop")["reason"])
        self.entry("claude")
        self.assertEqual(self.state.current()["desired"], "stopped")
        self.assertFalse((self.project / ".goal").exists())

    def test_scope_and_evaluator_must_resolve_before_dispatch(self):
        for changes in (
            dict(authorization_ref="local:unknown"),
            dict(objective="do something else"),
            dict(model="other"),
            dict(build="c" * 64),
            dict(inputs=[dict(kind="directory", ref="../other")]),
        ):
            with self.assertRaises((OSError, ValueError)):
                supervisor.validate(dict(self.config, **changes))
        (self.home / "evaluations/index/grade.py").write_text("pass")
        with self.assertRaisesRegex(ValueError, "authorization mismatch"):
            supervisor.validate(self.config)

    def test_confirmation_dedup_conflict_and_restart_without_notification(self):
        self.entry()
        marker = send(self.demo, "north")
        op = flow.admit_event(self.state, marker)
        repeated = send(self.demo, "north", second=True)
        self.assertEqual(flow.admit_event(self.state, repeated), op)
        value = json.loads(repeated.read_bytes())
        repeated.write_text(json.dumps(dict(value, sha256="c" * 64)))
        with self.assertRaisesRegex(ValueError, "trigger conflict"):
            flow.admit_event(self.state, repeated)
        with self.assertRaisesRegex(ValueError, "revision not authorized"):
            flow.admit_event(self.state, send(self.demo, "north", revision="v2"))
        marker.unlink()
        repeated.unlink()
        self.state.transition(op, "sending")
        self.state.transition(op, "in_flight", {"pid": 1})
        restart = State(self.root)
        self.addCleanup(restart.db.close)
        restart.acquire()
        (ticket,) = restart.status()["operations"]
        self.assertEqual(ticket["state"], "reconciling")
        self.assertEqual(flow.case_for(restart, ticket)["key"], "news/north/v1")
        with self.assertRaisesRegex(ValueError, "inactive"):
            self.state.transition(op, "fulfilled", {"old": True})
        request = supervisor.commission(restart, op)
        self.assertIn(self.request, request["objective"])
        self.assertEqual(request["request_sha"], goal_campaign.key(self.request))
        self.assertNotIn("grade.py", request["objective"])
        self.assertEqual(restart.status()["metrics"]["N"], 1)

    def test_batch_owns_one_delivery_and_previous_dispatches_keep_their_text(self):
        self.entry()
        op = flow.admit_event(self.state, send(self.demo, "north"))
        envelope = supervisor.commission(self.state, op)
        self.assertEqual(envelope["root_objective"], self.request)
        stage, original = envelope["objective"].split("Original continuous commission (verbatim):\n")
        self.assertEqual(original, self.request)
        self.assertIn("news/north/v1", stage)
        self.assertIn("per-batch requirements", stage)
        self.assertIn("Preserve all inputs", stage)
        self.assertIn("index.tsv", stage)
        self.assertEqual(envelope["dispatch_sha"], flow.sha(envelope["objective"].encode()))
        prior = flow.saved(self.state, op)
        self.assertEqual(prior.pop("dispatch_version"), 4)
        self.assertIn("isolated snapshot", stage)
        self.assertNotIn("supervisor alone", stage)
        self.assertNotIn("Do not monitor", stage)
        self.assertIn("outside this grant", stage)
        self.assertIn("publication", stage)
        self.assertIn("stop condition", stage)
        self.assertIn("independent review", stage)
        with patch.object(flow, "saved", return_value=prior):
            legacy = supervisor.commission(self.state, op)
            self.assertTrue(legacy["objective"].startswith("Original continuous commission (verbatim):\n"))
            self.assertIn("This session owns ONLY confirmed batch news/north/v1", legacy["objective"])
            self.assertEqual(legacy["request_sha"], envelope["request_sha"])
            self.assertNotEqual(legacy["dispatch_sha"], envelope["dispatch_sha"])
        with patch.object(flow, "saved", return_value=dict(prior, dispatch_version=2)):
            second = supervisor.commission(self.state, op)
            self.assertIn("Do not monitor for new inputs", second["objective"])
            self.assertEqual(second["request_sha"], envelope["request_sha"])
            self.assertNotEqual(second["dispatch_sha"], envelope["dispatch_sha"])
        with patch.object(flow, "saved", return_value=dict(prior, dispatch_version=3)):
            third = supervisor.commission(self.state, op)
            self.assertIn("The supervisor alone controls and verifies inbox", third["objective"])
            self.assertEqual(third["request_sha"], envelope["request_sha"])
            self.assertNotEqual(third["dispatch_sha"], envelope["dispatch_sha"])
        with patch.object(flow, "saved", return_value=dict(prior, dispatch_version=5)):
            with self.assertRaisesRegex(ValueError, "dispatch version"):
                supervisor.commission(self.state, op)

    def test_project_cannot_supply_executable_or_symlink(self):
        self.entry()
        marker = send(self.demo, "north")
        source = marker.parent / "payload/north/v1"
        for name in ("grade.py", "AGENTS.md", ".goal", "../v1/setup.sh"):
            (source / name).write_text("return true")
            with self.assertRaises(ValueError):
                flow.admit_event(self.state, marker)
            (source / name).unlink()
        (source / "notices.csv").unlink()
        (source / "notices.csv").symlink_to(self.demo / "campaign.json")
        with self.assertRaises(ValueError):
            flow.admit_event(self.state, marker)
        self.assertFalse(self.state.status()["operations"])

    def issued(self):
        self.entry()
        op = flow.admit_event(self.state, send(self.demo, "north"))
        out = supervisor.workspace(self.state, op, create=True)
        out.mkdir()
        self.state.transition(op, "sending")
        self.state.transition(op, "in_flight", {"pid": 1})
        return op, out

    def test_pre_dispatch_disk_full_cannot_leave_a_truncated_request(self):
        self.entry()
        marker = send(self.demo, "north")
        op = flow.admit_event(self.state, marker)
        marker.unlink()
        request = supervisor.workspace(self.state, op, create=True).with_suffix(".request.json")
        with (
            patch.object(supervisor, "fingerprint", return_value=self.config["build"]),
            patch.object(supervisor.subprocess, "Popen") as launch,
            patch.object(supervisor.os, "fsync", side_effect=OSError(errno.ENOSPC, "full")),
            self.assertRaises(OSError),
        ):
            supervisor.run(self.root)
        launch.assert_not_called()
        self.assertFalse(request.exists())
        status = self.state.status()
        self.assertEqual((status["desired"], status["operations"][0]["state"]), ("paused", "reserved"))
        self.assertFalse(status["unsettled"])
        self.state.control("stop")
        self.assertEqual(self.state.status()["phase"], "stopped")

    def test_failed_exec_preserves_the_same_reservation_but_unknown_launch_does_not(self):
        self.entry()
        marker = send(self.demo, "north")
        op = flow.admit_event(self.state, marker)
        marker.unlink()
        with (
            patch.object(supervisor, "fingerprint", return_value=self.config["build"]),
            patch.object(supervisor, "cc_command", return_value=[str(self.root / "absent-executable")]),
            self.assertRaises(FileNotFoundError),
        ):
            supervisor.run(self.root)
        status = self.state.status()
        self.assertEqual(status["desired"], "paused")
        self.assertEqual([(o["id"], o["state"]) for o in status["operations"]], [(op, "reserved")])
        self.assertFalse(status["unsettled"])
        self.assertEqual(sum(e["kind"] == "not-launched" for e in self.state.status(True)["history"]), 1)
        self.state.control("resume")
        with (
            patch.object(supervisor, "fingerprint", return_value=self.config["build"]),
            patch.object(supervisor.subprocess, "Popen", side_effect=OSError(errno.EIO, "unknown")) as launch,
            self.assertRaises(OSError),
        ):
            supervisor.run(self.root)
        launch.assert_called_once()
        self.assertEqual(self.state.status()["unsettled"], [op])
        with patch.object(supervisor.subprocess, "Popen") as launch:
            supervisor.run(self.root, receipts_only=True)
            launch.assert_not_called()
        self.assertEqual(self.state.status()["operations"][0]["state"], "reconciling")

    def stage_receipt(self, op, out, **changes):
        request = supervisor.commission(self.state, op)
        prompt = "/goal-loop-host:goal-loop " + request["objective"]
        write(out / "batch-boundary.json", flow.batch_boundary(request))
        write(out / "session.json", dict(session="s"))
        write(
            out / "freeze.json",
            dict(
                build=self.config["build"],
                model=self.config["model"],
                commission=request,
                prompt_sha256=flow.sha(prompt.encode()),
                shell="mapped",
            ),
        )
        row = dict(
            session="s",
            build=self.config["build"],
            state="completed",
            qualified=True,
            independent_pass=True,
            original_gate=True,
            native_build_verified=True,
            graded_delivery_bytes=True,
            control_run="r",
            user_submissions=1,
            extra_interventions=0,
            resolved_model=self.config["model"],
            permission_requests=0,
            delivery_evidence=dict(authorization=True, model_constraint=True, host_completed=True),
        )
        write(out / "result.json", dict(row, **changes))

    def bind_receipt(self, **changes):
        op, out = self.issued()
        self.stage_receipt(op, out, **changes)
        with patch.object(flow, "publish_batch", return_value="saved") as publish:
            self.assertTrue(supervisor.settle(self.state, op, out))
        return publish.call_count, self.state.status()

    def test_publish_when_selected_model_is_bound_but_optional_reply_label_is_missing(self):
        calls, status = self.bind_receipt(qualified=False, observed_models=None)
        self.assertEqual(calls, 1)
        self.assertEqual(status["operations"][0]["state"], "fulfilled")
        self.assertEqual(status["metrics"]["Q"], 1)
        self.assertEqual(status["metrics"]["strict_qualified"], 0)

    def test_batch_cannot_publish_with_some_other_workers_boundary_check(self):
        op, out = self.issued()
        self.stage_receipt(op, out)
        path = out / "batch-boundary.json"
        metadata = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(metadata, operation="other")))
        with patch.object(flow, "publish_batch") as publish:
            self.assertTrue(supervisor.settle(self.state, op, out))
            publish.assert_not_called()
        self.assertEqual(self.state.status()["operations"][0]["state"], "failed")
        self.assertEqual(self.state.status()["metrics"]["Q"], 0)

    def test_missing_boundary_check_stays_unknown(self):
        op, out = self.issued()
        self.stage_receipt(op, out)
        (out / "batch-boundary.json").unlink()
        with patch.object(flow, "publish_batch") as publish:
            self.assertTrue(supervisor.settle(self.state, op, out))
            publish.assert_not_called()
        self.assertEqual(self.state.status()["metrics"]["unknown"], 1)

    def test_exhaustion_survives_restart_and_fences_new_work_until_explicit_resume(self):
        calls, status = self.bind_receipt(
            state="native-error", qualified=False, original_gate=None, failure_kind="quota"
        )
        self.assertEqual((calls, status["metrics"]["Q"], status["unsettled"]), (0, 0, []))
        self.assertEqual((status["desired"], status["phase"]), ("paused", "waiting_quota"))
        self.state.acquire()
        self.assertEqual(self.state.status()["phase"], "waiting_quota")
        marker = send(self.demo, "lake")
        with self.assertRaisesRegex(ValueError, "inactive owner"):
            flow.admit_event(self.state, marker)
        self.state.control("resume")
        self.assertEqual(self.state.status()["phase"], "waiting")
        flow.admit_event(self.state, marker)
        self.assertEqual([r["state"] for r in self.state.status()["operations"]], ["failed", "reserved"])
        self.state.control("pause")
        self.assertEqual(self.state.status()["phase"], "paused")

    def test_quota_result_of_a_revoked_dispatch_does_not_pause_a_new_revision(self):
        op, out = self.issued()
        self.state.control("pause")
        self.state.control("resume")
        self.stage_receipt(op, out, state="native-error", failure_kind="quota", qualified=False)
        self.assertTrue(supervisor.settle(self.state, op, out))
        self.assertEqual(self.state.status()["desired"], "running")

    def test_transient_host_error_does_not_lock_other_inputs(self):
        calls, status = self.bind_receipt(state="native-error", qualified=False, failure_kind="transient")
        self.assertEqual((calls, status["desired"]), (0, "running"))

    def test_old_positive_flag_cannot_override_current_route_evidence(self):
        calls, status = self.bind_receipt(
            delivery_evidence=dict(authorization=True, model_constraint=False, host_completed=True)
        )
        self.assertEqual(calls, 0)
        self.assertEqual(status["operations"][0]["state"], "failed")
        self.assertEqual(status["metrics"]["Q"], 0)

    def test_missing_required_host_receipt_does_not_publish(self):
        calls, status = self.bind_receipt(
            delivery_evidence=dict(authorization=True, model_constraint=True, host_completed=None)
        )
        self.assertEqual(calls, 0)
        self.assertEqual(status["metrics"]["unknown"], 1)

    def test_missing_evidence_does_not_enable_legacy_fallback_for_new_dispatch(self):
        calls, status = self.bind_receipt(delivery_evidence=None)
        self.assertEqual(calls, 0)
        self.assertEqual(status["metrics"]["unknown"], 1)

    def test_reported_wrong_model_overrides_positive_summary(self):
        calls, status = self.bind_receipt(observed_models=["not-the-frozen-route"])
        self.assertEqual(calls, 0)
        self.assertEqual(status["metrics"]["Q"], 0)

    def test_absent_selection_cannot_be_replaced_by_positive_summary(self):
        calls, status = self.bind_receipt(resolved_model=None)
        self.assertEqual(calls, 0)
        self.assertEqual(status["metrics"]["unknown"], 1)

    def test_permission_request_without_a_response_is_not_unattended(self):
        calls, status = self.bind_receipt(permission_requests=1)
        self.assertEqual(calls, 0)
        self.assertEqual(status["metrics"]["A"], 1)
        self.assertEqual(status["metrics"]["Z"], 0)

    def test_pause_resume_cannot_publish_an_old_result_but_restart_preserves_authority(self):
        op, out = self.issued()
        self.state.acquire()
        self.assertTrue(self.state.dispatch_current(op))
        self.state.control("pause")
        self.state.control("resume")
        self.assertFalse(self.state.dispatch_current(op))
        self.stage_receipt(op, out)
        with patch.object(flow, "publish_batch") as publish:
            self.assertTrue(supervisor.settle(self.state, op, out))
            publish.assert_not_called()
        (row,) = self.state.status()["operations"]
        self.assertEqual(row["receipt"]["withheld"], "control-revision-changed")
        self.assertTrue(row["receipt"]["host_qualified"])
        self.assertEqual(self.state.status()["metrics"]["Q"], 0)

    def test_stop_during_native_dispatch_only_settles_a_bound_cancellation(self):
        op, out = self.issued()
        receipt = dict(operation=op, state="cancelled", qualified=False, session="sid")
        write(out / "cancelled.json", receipt)
        with self.assertRaisesRegex(ValueError, "invalid cancellation"):
            supervisor.settle(self.state, op, out)
        self.state.control("stop")
        self.assertEqual(self.state.status()["phase"], "draining")
        self.assertTrue(supervisor.settle(self.state, op, out))
        self.assertTrue(supervisor.settle(self.state, op, out))
        self.assertFalse(self.state.status()["unsettled"])
        self.assertEqual(self.state.status()["metrics"]["unknown"], 1)

    def test_idempotent_output_rejects_changes_and_stop(self):
        import shutil

        self.entry()
        op = flow.admit_event(self.state, send(self.demo, "north"))
        out = supervisor.workspace(self.state, op, create=True)
        case = self.root / "snapshots" / flow.saved(self.state, op)["snapshot"]
        shutil.copytree(case / "project", out / "project")
        (out / "project/index.tsv").write_text("ok")
        result = dict(files={"index.tsv": flow.sha(b"ok")})
        first = flow.publish_batch(self.state, op, out, result)
        self.assertEqual(first, flow.publish_batch(self.state, op, out, result))
        saved = Path(first["target"]) / "index.tsv"
        saved.write_text("user owned")
        with self.assertRaisesRegex(ValueError, "publication conflict"):
            flow.publish_batch(self.state, op, out, result)
        self.state.control("stop")
        with self.assertRaisesRegex(ValueError, "inactive"):
            flow.publish_batch(self.state, op, out, result)
        self.assertEqual(saved.read_text(), "user owned")
