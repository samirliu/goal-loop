"""A real map, plugin commands, host receipts and Gate with deterministic isolated workers."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from devtools.autonomy import receipts, workers
from devtools.autonomy.broker import Broker, router
from devtools.autonomy.hosts import ROOT
from scripts import goal_context as ctx, goal_commands as controls, goal_host as host


class HandoffBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = pr = self.home / "project"
        pr.mkdir()
        self.state = pr / ".goal"
        self.session = "worker-fixture"
        self.calls = []
        self.prompts = []
        self.release = threading.Event()
        self.release.set()
        self.faults = []
        (pr / "answer").write_text("wrong")
        (pr / "source").write_text("correct")
        (pr / "check.py").write_text(
            "from pathlib import Path\n"
            "failed=Path('answer').read_bytes()!=Path('source').read_bytes()\n"
            "print('GOAL_CASES all=match failed='+('match' if failed else '-'))\n"
            "raise SystemExit(int(failed))\n"
        )
        args = [
            sys.executable,
            "-I",
            ROOT / "scripts/goal_host.py",
            "begin",
            pr,
            "codex",
            self.session,
            "--context",
            "--auto",
        ]
        request = getattr(self, "request", "")
        if request:
            args.append("--request-stdin")
        init = json.loads(subprocess.check_output(args, input=request.encode()))["context"]
        (self.state / "goal.md").write_text(
            init["author_contract"]["template"]
            .replace("<outcome>", "Copy source into answer.")
            .replace("<yes/no statement>", "answer equals source")
            .replace("<command>", "python3 check.py")
        )
        (self.state / "work-plan.md").write_text("- [ ] T1 answer | owner=controller | files=answer\n")
        if not getattr(self, "start_unstamped", False):
            self.command(self.view()["submissions"]["stamp"]["command"])
        self.policy = dict(
            schema_version=1,
            profiles={k: dict(host="cc-haha", model=k, provider="demo") for k in ("first", "next")},
            nodes=dict(implementation=dict(profile="first")),
        )
        self.jobs = dict(implementation=dict(inputs=["source"], instruction="fix", write="answer"))

    def broker(self, **kw):
        return Broker(
            self.project,
            self.home / "owner",
            self.session,
            "codex",
            self.policy,
            {k: dict(available=True, **({"features":["fresh_context"]} if "independent_review" in self.jobs else {}))
             for k in self.policy["profiles"]},
            self.jobs,
            executor=self.worker,
            **kw,
        )

    def worker(self, out, spec, prompt, protected, **kw):
        self.calls.append(out)
        self.prompts.append(prompt)
        self.release.wait(12)
        status = self.faults.pop(0) if self.faults else "completed"
        if status in ("completed", "mismatch", "overreach"):
            (out / "project/answer").write_text("correct")
        if status == "overreach":
            (out / "project/rogue").write_text("unauthorized")
        result = dict(
            prompt_sha=router.digest(prompt),
            status="completed" if status in ("mismatch", "overreach") else status,
            selected=spec["model"],
            observed=["unexpected" if status == "mismatch" else spec["model"]],
            native=dict(instance=out.name, session="worker", turn="t", events="x"),
            reads=["source", "answer"],
            writes=["answer"] if status == "completed" else [],
            tools=[],
            answer="ok",
        )
        (out / "terminal.json").write_text(json.dumps(result))
        return result

    def view(self):
        return ctx.show(self.project, True)

    def command(self, cmd, code=0):
        r = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=25)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout if code == 0 else r.stderr

    def start(self):
        before = self.view()
        old = before["delegate_command"]
        result = json.loads(self.command(old))
        return old, result

    def obtain(self):
        _, result = self.start()
        if result["status"] == "pending":
            result = json.loads(self.command(self.view()["collect_command"]))
        return result


class StagedReview(HandoffBase):
    start_unstamped = True
    request = ("Update only `answer` to match `source`. Verify as received before any changes, then after the update. "
               "Use the original registered full verification of python3 check.py on each saved revision. "
               "Automatic approval and independent review are authorized.")

    def setUp(self):
        super().setUp()
        contract = self.state/"goal.md"
        criterion = ("- AC-2 | Check the order of original verifications and inspect the exact answer against source. "
                     "| check: `cat answer source` | expected: judged\n")
        contract.write_text(contract.read_text().replace("## Approval",criterion+"\n## Approval"))
        self.policy["nodes"] = dict(independent_review=dict(profile="first",fresh_context=True,pinned=True))
        self.jobs = dict(independent_review=dict(inputs=["answer","source","check.py"],
                                                instruction="Compare with the original.",must_report=True))

    def worker(self,out,spec,prompt,protected,**kw):
        self.prompts.append(prompt)
        report = dict(verdicts=[dict(id="AC-2",artifact="answer",verdict="PASS",
                                     observation="answer equals source at the checked revision.")])
        result = dict(prompt_sha=router.digest(prompt),status="completed",selected=spec["model"],
                      observed=[spec["model"]],native=dict(instance=out.name,session="worker",turn="t",events="x"),
                      reads=["answer","source","check.py"],writes=[],tools=[],answer=json.dumps(report))
        (out/"terminal.json").write_text(json.dumps(result))
        return result

    def test_real_map_sends_only_bound_post_approval_observations_to_review(self):
        with self.broker():
            self.command(self.view()["submissions"]["stamp"]["command"])
            first = self.view()
            self.assertEqual(first["execution_route"]["reason_code"], "required-initial")
            self.assertNotIn("delegate_command",first)
            self.command(first["verify_current"],2)
            (self.project/"answer").write_text("correct")
            self.command(self.view()["verify_current"])
            plan=self.state/"work-plan.md"
            plan.write_text(plan.read_text().replace("[ ]","[x]"))
            view=self.view()
            self.assertEqual(view["objective_view"]["route"]["node"],"independent_review")
            self.assertIn("delegate_command",view)
            self.obtain()
            self.assertEqual(len(self.prompts),1)
            rows=json.loads((self.state/ctx.VERIFICATION_FEEDBACK).read_bytes())["observations"]
            self.assertEqual(len(rows),2)
            self.assertIn("entry_checkpoint", rows[0])
            self.assertEqual(rows[0]["entry_checkpoint"]["files"], rows[0]["entry_checkpoint"]["initial_files"])
            for row in rows:
                self.assertIn(row["id"],self.prompts[0])
                self.assertIn(row["artifact"],self.prompts[0])
            self.assertNotIn("method_work",self.prompts[0])
            self.assertNotIn("execution_route",self.prompts[0])
            session = next(s for s in view["binding"]["host_sessions"] if s.get("active"))
            scope = dict(contract=view["binding"]["contract"],artifact=view["binding"]["artifact"])
            history = ctx.staged_review_rows(self.project,session,scope,delegated_inputs=["answer"])
            self.assertEqual(set(history[1]["entry_checkpoint"]["initial_files"]),{"answer"})
            for owner,part in [(dict(session,session="other"),scope),(session,dict(scope,contract="other")),
                               (session,dict(scope,artifact=rows[0]["artifact"]))]:
                self.assertEqual(ctx.staged_review_rows(self.project,owner,part,delegated_inputs=["answer"]),[])

    def test_same_bytes_restored_before_the_first_tool_check_do_not_prove_order(self):
        with self.broker():
            self.command(self.view()["submissions"]["stamp"]["command"])
            answer=self.project/"answer"
            answer.write_text("correct")
            answer.write_text("wrong")
            self.command(self.view()["verify_current"],2)
            self.assertEqual(self.view()["evidence_gap"]["reason"],"missing-baseline")
            self.assertEqual(self.prompts,[])

    def test_late_first_check_and_restoring_bytes_cannot_fill_the_gap(self):
        with self.broker():
            self.command(self.view()["submissions"]["stamp"]["command"])
            answer=self.project/"answer"
            answer.write_text("correct")
            self.command(self.view()["verify_current"])
            answer.write_text("wrong")
            view=self.view()
            self.assertEqual(view["evidence_gap"]["reason"],"missing-baseline")
            self.assertNotIn("delegate_command",view)
            self.assertEqual(self.prompts,[])


class DraftAssignment(HandoffBase):
    start_unstamped = True

    def test_editor_guard_does_not_infer_worker_ownership_from_display_fields(self):
        with self.broker():
            session = host.active(self.state / "evidence/host", self.project)
            allowed = self.view()
            stale = dict(allowed, next="driver-required", delegate_command="obsolete")
            targets = [self.project / "other"]
            original = host.module
            def load(name):
                return ctx if name == "goal_context" else original(name)
            with patch.object(host, "module", load), patch.object(ctx, "show", return_value=stale):
                self.assertIsNone(host.before_checkpoint_edit(self.project, session, targets))
            self.command(allowed["submissions"]["stamp"]["command"])
            current = self.view()
            self.assertIn("delegate_command", current)
            current.pop("delegate_command")
            current["next"] = "implement-or-dispatch"
            with patch.object(host, "module", load), patch.object(ctx, "show", return_value=current):
                self.assertIsNotNone(host.before_checkpoint_edit(self.project, session, targets))
                current.pop("execution_route")
                self.assertIsNotNone(host.before_checkpoint_edit(self.project, session, targets))

    def test_pinned_implementation_file_waits_for_delegation_even_during_drafting(self):
        self.policy["nodes"]["implementation"]["pinned"] = True
        with self.broker():
            session = host.active(self.state / "evidence/host", self.project)
            view = self.view()
            self.assertFalse(view["stamped"])
            self.assertIsNone(host.before_checkpoint_edit(self.project, session, [self.state / "goal.md"]))
            self.assertIsNone(host.before_checkpoint_edit(self.project, session, [self.project / "other"]))
            result = host.before_checkpoint_edit(self.project, session, [self.project / "answer"])
            self.assertIsNotNone(result)
            reason = result["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("delegate_command", reason)
            self.assertIn("stamp", reason)
            self.command(self.view()["submissions"]["stamp"]["command"])
            self.assertIn("delegate_command", self.view())
            self.assertEqual(self.calls, [])


class FirstAssignment(HandoffBase):
    def test_pre_edit_requirement_beats_initial_delegation(self):
        with self.broker():
            with (
                patch.object(ctx, "controller_host", return_value=host),
                patch.object(
                    host, "checkpoint_requirement", return_value=("python3 check.py", {"check.py": "hash"})
                ),
            ):
                current = self.view()
                self.assertNotIn("delegate_command", current)
                self.assertIn("verify_current", current)
                self.assertEqual(current["objective_view"]["action"], "verify")
            self.assertEqual(self.calls, [])

    def test_registered_writer_cannot_expand_the_original_file_scope(self):
        path = host.session_path(self.state / "evidence/host", "codex", self.session)
        row = host.load(path)
        row["request"] = "Write only other.txt."
        host.save(path, row)
        with self.broker():
            self.command(self.view()["delegate_command"], 4)
            self.assertEqual(self.calls, [])

    def test_unmeasured_is_distinct_from_stale_and_return_needs_verification(self):
        with self.broker():
            session = host.active(self.state / "evidence/host", self.project)
            self.assertEqual(self.view()["next"], "delegate")
            denial = host.before_checkpoint_edit(self.project, session, [self.project / "answer"])
            self.assertEqual(denial["hookSpecificOutput"]["permissionDecision"], "deny")
            received = self.obtain()
            after = self.view()
            self.assertEqual(received["status"], "returned")
            self.assertNotIn("delegate_command", after)
            self.assertEqual(received["verify_current"], after["verify_current"])
            self.assertEqual(after["next"], "verify-worker-result")
            self.command(after["verify_current"])
            self.assertNotIn("delegate_command", self.view())
            self.assertEqual(len(self.calls), 1)
            for name in ("source", "answer"):
                self.assertIn(str(self.calls[0] / "project" / name), self.prompts[0])
                self.assertNotIn(str(self.project / name), self.prompts[0])
            self.assertNotIn(str(self.calls[0] / "project" / "check.py"), self.prompts[0])

    def test_unattached_pinned_first_implementation_does_not_become_local(self):
        entry = host.session_path(self.state / "evidence/host", "codex", self.session)
        row = host.load(entry)
        row["routing_profile"] = dict(routing=self.policy, capabilities=dict(first=dict(available=True)))
        host.save(entry, row)
        self.assertEqual(self.view()["next"], "driver-required")
        self.assertNotIn("verify_current", self.view())
        self.assertIsNotNone(host.before_checkpoint_edit(self.project, row, [self.project / "answer"]))


class Handoff(HandoffBase):
    def setUp(self):
        super().setUp()
        self.command(self.view()["verify_current"], 2)

    def test_only_one_live_action_then_idempotent_recovery(self):
        self.release.clear()
        with self.broker() as driver:
            selected = self.view()["execution_route"]
            old, result = self.start()
            self.assertEqual(result["status"], "pending")
            view = self.view()
            self.assertIn("collect_command", view)
            self.assertEqual(result["collect_command"], view["collect_command"])
            self.assertEqual(selected['target'], 'AC-1')
            self.assertTrue(ctx.feedback.permits(selected, "delegate"))
            route = view["execution_route"]
            self.assertEqual((route["action"], route["target"], route["ticket"]), ("wait", "AC-1", result["ticket"]))
            self.assertEqual(view["objective_view"]["target"], "AC-1")
            self.assertTrue(ctx.feedback.permits(route, "collect"))
            self.assertFalse(ctx.feedback.permits(route, "delegate"))
            row = host.get(self.state / "evidence/host", shlex.split(view['collect_command'])[6], external=True)[1]
            self.assertEqual(row['delegated']['decision_id'], selected['decision_id'])
            session = host.active(self.state / "evidence/host", self.project)
            denied = host.before_checkpoint_edit(self.project, session, [self.project / "answer"])
            self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertFalse(
                any(
                    view.get(k)
                    for k in (
                        "delegate_command",
                        "settle_command",
                        "submissions",
                        "verify_current",
                        "actions",
                    )
                )
            )
            self.assertIn("stale-context", self.command(old, 4))
            self.release.set()
            driver.work[result["ticket"]].join()
            self.assertEqual((self.project / "answer").read_text(), "wrong")
        # New service, same native result. Only collect may apply its version.
        with self.broker() as driver:
            returned = json.loads(self.command(view["collect_command"]))
            self.assertTrue(returned["result"]["requires_verification"])
            self.assertEqual((self.project / "answer").read_text(), "correct")
            self.assertEqual(driver.handle("collect", shlex.split(view["collect_command"])[6]), returned)
            self.assertIn("stale-context", self.command(view["collect_command"], 4))
            self.command(self.view()["verify_current"])
        self.assertEqual(len(self.calls), 1)

    def test_foreground_driver_accepts_only_an_explicit_matching_run(self):
        from devtools.autonomy.attach import configured
        from devtools.autonomy.supervisor import fingerprint
        import select
        import signal

        config = self.home / "authority.json"
        run = host.active(self.state / "evidence/host", self.project)["run"]
        spec = dict(
            schema_version=1,
            backend="codex",
            session=self.session,
            run=run,
            build=fingerprint(),
            project=str(self.project),
            private=str(self.home / "foreground"),
            routing=self.policy,
            capabilities={k: dict(available=True) for k in self.policy["profiles"]},
            jobs=self.jobs,
        )
        config.write_text(json.dumps(spec))
        config.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            configured(config)
        config.chmod(0o600)
        config.write_text(json.dumps(dict(spec, run="another")))
        with self.assertRaisesRegex(ValueError, "run changed"):
            with configured(config):
                self.fail("unbound driver")
        self.assertNotIn("delegate_command", self.view())
        config.write_text(json.dumps(spec))
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "devtools.autonomy", "attach", "--config", config],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertTrue(select.select([process.stdout], [], [], 15)[0])
            line = process.stdout.readline()
            self.assertTrue(line or self.fail(process.stderr.read()))
            self.assertEqual(json.loads(line)["run"], run)
            self.assertIn("delegate_command", self.view())
            self.assertFalse(host.attempts(self.state / "evidence/host"))
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
            _, errors = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, errors)
        self.assertFalse((self.home / "foreground/channel").exists())

    def test_changed_after_reservation_before_first_dispatch_never_calls_the_model(self):
        with self.broker() as driver:
            send = driver.call
            def intervene(*args, **kwargs):
                (self.project / "answer").write_text("user edit")
                return send(*args, **kwargs)
            with patch.object(driver, 'call', side_effect=intervene):
                result = self.obtain()
            self.assertEqual(self.calls, [])
            self.assertEqual(result["status"], "failed")
            self.assertEqual((self.project / "answer").read_text(), "user edit")
            self.assertFalse(list(driver.state.glob('*/*-sending.json')))

    def test_stale_file_survives_late_result(self):
        self.release.clear()
        with self.broker():
            _, pending = self.start()
            (self.project / "answer").write_text("user edit")
            self.release.set()
            result = json.loads(self.command(self.view()["collect_command"]))
            self.assertEqual(result["status"], "failed")
            self.assertEqual((self.project / "answer").read_text(), "user edit")
            self.assertEqual(len(self.calls), 1)

    def test_passive_stop_keeps_one_worker_but_invalidates_old_map(self):
        self.release.clear()
        with self.broker():
            _, pending = self.start()
            before = self.view()
            folder = self.state / "evidence/host"
            current = host.active(folder, self.project)
            host.lifecycle(
                self.project, folder, current, dict(hook_event_name="Stop", last_assistant_message="Waiting.")
            )
            after = self.view()
            self.release.set()
            self.assertNotEqual(before["revision"], after["revision"])
            self.assertEqual(before["binding"]["delegated"]["basis"], after["binding"]["delegated"]["basis"])
            self.assertIn("stale-context", self.command(before["collect_command"], 4))
            result = json.loads(self.command(after["collect_command"]))
            self.assertEqual(result["ticket"], pending["ticket"])
            self.assertEqual(result["status"], "returned")
            self.assertEqual(len(self.calls), 1)

    def test_active_lifecycle_decision_still_invalidates_a_ticket(self):
        self.release.clear()
        with self.broker():
            self.start()
            folder = self.state / "evidence/host"
            current = host.active(folder, self.project)
            host.lifecycle(self.project, folder, current, dict(hook_event_name="Stop"), decision="block")
            self.release.set()
            result = json.loads(self.command(self.view()["collect_command"]))
            self.assertEqual(result["status"], "failed")
            self.assertEqual((self.project / "answer").read_text(), "wrong")

    def test_cancelled_after_sending_before_native_agent_id(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            paused = controls.pause(self.project, "codex", self.session)
            self.assertEqual(len(paused["cancellation_pending"]), 1)
            self.assertIsNone(paused["cancellation_pending"][0]["agent_id"])
            self.release.set()
            driver.work[pending["ticket"]].join()
            attempts = host.attempts(self.state / "evidence/host")
            self.assertEqual(attempts[0]["phase"], "cancelled")
            self.assertFalse(controls.outstanding(attempts))
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertNotIn("delegate_command", self.view())

    def test_never_sent_is_retired_without_creating_a_native_worker(self):
        with self.broker() as driver:
            driver.server.shutdown()
            driver.server.server_close()
            self.command(self.view()["delegate_command"], 4)
            paused = controls.pause(self.project, "codex", self.session)
            self.assertFalse(paused["cancellation_pending"])
            (row,) = host.attempts(self.state / "evidence/host")
            self.assertEqual(row["cancellation_basis"], "delegation-never-dispatched")
            self.assertFalse(self.calls)

    def test_subscribing_to_a_lost_reservation_is_not_permission_to_launch(self):
        with self.broker() as driver:
            driver.server.shutdown()
            driver.server.server_close()
            self.command(self.view()["delegate_command"], 4)
        with self.broker():
            result = json.loads(self.command(self.view()["collect_command"]))
            self.assertEqual(result["status"], "reconciling")
            self.assertFalse(self.calls)
            old = self.view()["collect_command"]
            recovered = controls.recover(self.project, "codex", self.session)
            self.assertEqual(recovered["released_unsent"], [result["ticket"]])
            self.assertFalse(self.calls)
            self.assertIn("stale-context", self.command(old, 4))
            self.assertEqual(self.obtain()["status"], "returned")
            self.assertEqual(len(self.calls), 1)

    def test_pause_after_worker_return_requires_no_model_to_collect(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            self.release.set()
            driver.work[pending["ticket"]].join()
            controls.pause(self.project, "codex", self.session)
            driver.drain()
            driver.drain()
            (row,) = host.attempts(self.state / "evidence/host")
            self.assertEqual(row["phase"], "cancelled")
            self.assertFalse(controls.outstanding([row]))
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertEqual(len(self.calls), 1)

    def test_driver_restart_only_drains_when_the_controller_is_paused(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            self.release.set()
            driver.work[pending["ticket"]].join()
        controls.pause(self.project, "codex", self.session)
        with self.broker() as driver:
            (row,) = host.attempts(self.state / "evidence/host")
            self.assertEqual(row["phase"], "cancelled")
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertEqual(len(self.calls), 1)

    def test_failed_preflight_retires_only_the_unsent_reservation(self):
        self.jobs["implementation"]["inputs"] = ["unavailable"]
        with self.broker():
            self.command(self.view()["delegate_command"], 4)
            (row,) = host.attempts(self.state / "evidence/host")
            self.assertEqual(row["phase"], "cancelled")
            self.assertEqual(row["cancellation_basis"], "delegation-never-dispatched")
            self.assertFalse(self.calls)

    def test_changed_receipt_before_collection_rejects_adoption(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            self.release.set()
            driver.work[pending["ticket"]].join()
            (receipt,) = (driver.state / pending["ticket"]).glob("*-receipt.json")
            record = json.loads(receipt.read_bytes())
            record["reported_models"] = ["other"]
            receipt.write_text(json.dumps(record))
            result = json.loads(self.command(self.view()["collect_command"]))
            self.assertEqual(result["status"], "failed")
            self.assertEqual((self.project / "answer").read_text(), "wrong")

    def test_restart_between_native_receipt_and_ticket_index_does_not_resend(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            self.release.set()
            driver.work[pending["ticket"]].join()
            old = self.view()["collect_command"]
            (driver.state / pending["ticket"] / "terminal.json").unlink()
        with self.broker():
            self.assertEqual(json.loads(self.command(old))["status"], "returned")
            self.assertEqual((self.project / "answer").read_text(), "correct")
            self.assertEqual(len(self.calls), 1)

    def test_missing_native_confirmation_is_never_reconstructed_from_a_file(self):
        self.release.clear()
        with self.broker() as driver:
            _, pending = self.start()
            self.release.set()
            driver.work[pending["ticket"]].join()
            collect = self.view()["collect_command"]
            (driver.state / pending["ticket"] / "terminal.json").unlink()
            (self.calls[0] / "terminal.json").unlink()
        with self.broker():
            self.assertEqual(json.loads(self.command(collect))["status"], "reconciling")
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertEqual(len(self.calls), 1)

    def test_explicit_fallback_keeps_the_primary_failure(self):
        self.policy["nodes"]["implementation"]["fallback"] = ["next"]
        self.faults = ["unsupported"]
        with self.broker() as driver:
            result = self.obtain()
            self.assertEqual(result["result"]["profile"], "next")
            self.assertEqual(len(self.calls), 2)
            receipts = [json.loads(f.read_bytes()) for f in driver.state.glob("*/*-receipt.json")]
            self.assertEqual(len({r["operation_id"] for r in receipts}), 1)
            self.assertEqual({r["execution_status"] for r in receipts}, {"unsupported", "completed"})

    def test_unapproved_model_or_files_cannot_reach_the_project(self):
        self.faults = ["mismatch"]
        with self.broker():
            returned = self.obtain()
            self.assertEqual(returned["status"], "failed")
            self.assertIn("mismatch", returned["result"]["reason"])
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertNotIn("delegate_command", self.view())

    def test_unapproved_write_rejected_without_adoption(self):
        self.faults = ["overreach"]
        with self.broker():
            self.assertEqual(self.obtain()["status"], "failed")
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertFalse((self.project / "rogue").exists())

    def test_permission_is_not_model_outage(self):
        self.policy["nodes"]["implementation"]["fallback"] = ["next"]
        self.faults = ["permission"]
        with self.broker():
            self.assertEqual(self.obtain()["status"], "failed")
            self.assertEqual(len(self.calls), 1)

    def test_exhausted_plan_does_not_retry_or_switch_provider_on_429(self):
        from devtools.autonomy.workers import classified

        self.policy["nodes"]["implementation"]["fallback"] = ["next"]
        self.faults = [classified("API Error: 429 已达到 Token Plan 用量上限。 (2056)")]
        with self.broker():
            result = self.obtain()
            self.assertEqual([result["status"], len(self.calls)], ["failed", 1])
            self.assertEqual(result["result"]["reason"], "native worker: quota")
            self.assertEqual((self.project / "answer").read_text(), "wrong")

    def test_retry_then_fallback_share_one_operation_and_stop_at_policy(self):
        self.policy["nodes"]["implementation"]["fallback"] = ["next"]
        self.policy["limits"] = dict(max_transient_retries=1)
        self.faults = ["transient", "transient"]
        with self.broker() as driver:
            result = self.obtain()
            self.assertEqual(result["status"], "returned", result)
            receipts = [json.loads(p.read_bytes()) for p in driver.state.glob("*/*-receipt.json")]
            self.assertEqual(
                [r["profile"] for r in sorted(receipts, key=lambda r: len(r["prior_dispatches"]))],
                ["first", "first", "next"],
            )
            self.assertEqual(len({r["operation_id"] for r in receipts}), 1)

    def test_diagnosis_must_settle_and_identify_the_specific_capability_gap(self):
        self.command(self.view()["verify_current"], 2)
        policy = dict(self.policy, nodes=dict(diagnosis=dict(profile="first", escalate="next")))
        jobs = dict(diagnosis=dict(inputs=["source", "answer"], instruction="Investigate match."))
        caps = dict(first=dict(available=True), next=dict(available=True, features=["domain-knowledge"]))

        def worker(out, spec, prompt, *_, **kwargs):
            self.calls.append(spec["model"])
            answer = json.dumps(
                dict(
                    criterion="AC-1",
                    case="match",
                    missing_capability="domain-knowledge",
                    finding="The representation of match is ambiguous.",
                )
            )
            return dict(
                status="completed",
                prompt_sha=router.digest(prompt),
                observed=[spec["model"]],
                native=dict(instance=out.name, session=out.name, turn="t", events="x"),
                selected=spec["model"],
                reads=["source", "answer"],
                writes=[],
                tools=[],
                answer=answer,
            )

        with Broker(
            self.project, self.home / "owner", self.session, "codex", policy, caps, jobs, executor=worker
        ) as driver:
            result = self.obtain()
            self.assertEqual(result["status"], "returned", result)
            self.assertEqual(self.calls, ["first", "next"])
            self.assertEqual(result["result"]["profile"], "next")
            self.assertEqual((self.project / "answer").read_text(), "wrong")
            self.assertNotIn("delegate_command", self.view())
            records = [json.loads(p.read_bytes()) for p in driver.state.glob("*/*-receipt.json")]
            self.assertCountEqual([r["reason"] for r in records], ["initial", "escalate"])
            self.assertEqual(len({r["operation_id"] for r in records}), 1)


class Receipt(unittest.TestCase):
    def test_read_only_desktop_workers_deny_extra_access_without_prompting(self):
        cc = workers.cc
        for writable, mode in ((False, "dontAsk"), (True, "acceptEdits")):
            with self.subTest(writable=writable), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp).resolve()
                (out / "project").mkdir()
                config = out / "home/.claude"
                config.mkdir(parents=True)
                with (
                    patch.object(cc, "provider_environment", return_value=({}, out, out / "cli", "fixture")),
                    patch.object(cc.desktop, "run_service"),
                    patch.object(cc.desktop, "wait_ready"),
                    patch.object(cc.desktop, "rpc", return_value=(201, dict(sessionId="fixture"))) as rpc,
                    patch.object(workers, "cc_observation"),
                ):
                    workers.desktop(
                        out,
                        dict(model="worker", provider="fixture"),
                        "Read source",
                        [],
                        writable,
                        lambda: True,
                    )
                settings = json.loads((config / "settings.json").read_text())["permissions"]
                self.assertEqual(settings["defaultMode"], mode)
                self.assertEqual(rpc.call_args.args[3]["permissionMode"], mode)
                self.assertIn("Bash", settings["deny"])
                self.assertEqual("Write" in settings["deny"], not writable)
                self.assertEqual("Edit" in settings["deny"], not writable)

    def test_retry_progress_and_invalid_checks_are_not_confirmed_gaps(self):
        a = dict(
            id="first",
            run="run",
            contract="frozen",
            controller=["claude", "a"],
            open_checks=["AC-1"],
            checks=["AC-1"],
            observation={"passed": []},
            artifact="same",
            failing_cases={"AC-1": ["X"]},
        )
        b = dict(a, id="second", action="change-approach", trend="no-new-pass")

        def repeated(**overrides):
            return receipts.repeated_failure([a, dict(b, **overrides)], "same", "run", "AC-1")

        self.assertIsNotNone(repeated())
        for replacement in (
            dict(id="first"),
            dict(trend="advanced"),
            dict(artifact="updated"),
            dict(measurement_issues={"AC-1": "unexpected-exit"}),
            dict(external_pending=True),
            dict(failing_cases={"AC-1": ["Y"]}),
            dict(observation={"passed": ["AC-2"]}),
        ):
            self.assertIsNone(repeated(**replacement))
        claim = json.dumps(
            dict(criterion="AC-1", case="X", missing_capability="review", finding="different rule")
        )
        self.assertIsNone(receipts.confirmed_gap(claim, repeated(), ["unrelated"]))
        self.assertIsNone(receipts.confirmed_gap(claim.replace("X", "Y"), repeated(), ["review"]))

    def test_selection_does_not_confirm_inference(self):
        spec = dict(host="codex", model="selected")
        result = dict(
            selected="selected",
            observed=[],
            status="completed",
            native=dict(instance="i", session="s", turn="t", events="e"),
        )
        self.assertEqual(receipts.verify(spec, result), "selection-only")
        with self.assertRaisesRegex(ValueError, "attribution"):
            receipts.verify(spec, result, must_report=True)
        with self.assertRaisesRegex(ValueError, "reroute"):
            receipts.verify(spec, dict(result, reroutes=["other"]))

    def test_bad_policy_and_unknown_outages(self):
        policy = dict(
            schema_version=1, profiles=dict(a=dict(host="codex", model="m", provider="p")), nodes={}
        )
        for rule in (
            {},
            None,
            dict(profile="a", fallback=[{}]),
            dict(profile="a", pinned=True, escalate="a"),
        ):
            with self.assertRaises(ValueError):
                router.validate(dict(policy, nodes=dict(implementation=rule)))
