import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from devtools.autonomy import artifacts, evaluate
from devtools.autonomy.state import State
from scripts.goal_model_route import resolve, validate


class Driver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = State(
            self.root, dict(id="archive", objective="archive", continuation=dict(max_inputs=2))
        )
        self.addCleanup(self.state.db.close)
        self.state.acquire()
        doc = (ROOT / "docs/architecture/continuous-self-improvement.md").read_text()
        self.policy = json.loads(re.findall(r"```json\n([\s\S]*?)```", doc)[1])

    def route(self, node="implementation", **obs):
        caps = {name: dict(available=True, features=["fresh_context"]) for name in self.policy["profiles"]}
        return resolve(node, dict(current="standard"), self.policy, caps, obs)

    def test_progress_and_escalation(self):
        stalled = dict(repeat_confirmed=True, bottleneck=True, settled=True)
        self.assertEqual(self.route(**stalled)["profile"], "strong")
        self.assertEqual(self.route(progress=True, **stalled)["disposition"], "current")
        self.assertEqual(self.route(failure="permission")["disposition"], "wait")
        self.assertEqual(self.route("independent_review")["disposition"], "dispatch")
        self.assertEqual(self.route("evaluation", failure="unsupported")["disposition"], "wait")
        self.policy["nodes"]["evaluation"]["fallback"] = ["standard"]
        with self.assertRaises(ValueError):
            validate(self.policy)

    def test_fallback(self):
        self.policy["nodes"]["implementation"]["fallback"] = ["fast"]
        self.assertEqual(self.route(failure="transient", retries=1)["reason"], "backoff")
        self.assertEqual(self.route(failure="unsupported")["profile"], "fast")
        self.assertEqual(self.route(failure="transient", retries=2)["profile"], "fast")
        self.assertEqual(self.route(failure="unsupported", profile="fast")["disposition"], "wait")

    def test_reconcile_fencing_and_stop(self):
        s = self.state
        a = s.admit("a", "input")
        self.assertEqual(a, s.admit("a", "input"))
        with self.assertRaises(ValueError):
            s.admit("a", "changed")
        s.transition(a, "sending")
        other = State(self.root)
        self.addCleanup(other.db.close)
        other.acquire()
        self.assertEqual(other.status()["operations"][0]["state"], "reconciling")
        with self.assertRaises(ValueError):
            s.transition(a, "in_flight")
        with self.assertRaises(ValueError):
            other.transition(a, "sending")
        other.control("pause")
        with self.assertRaises(ValueError):
            other.admit("b", "input")
        other.control("resume")
        other.transition(a, "failed", dict(error="cancelled"))
        other.control("stop")
        with self.assertRaises(ValueError):
            other.control("resume")

    def test_limit_counts_failed(self):
        for k in ["a", "b"]:
            op = self.state.admit(k, k)
            for action in ["sending", "in_flight"]:
                self.state.transition(op, action)
            self.state.transition(op, "failed", k)
        self.assertEqual(self.state.current()["desired"], "finished")
        with self.assertRaises(ValueError):
            self.state.admit("c", "c")

    def test_snapshot_and_publication(self):
        src, dst = self.root / "in", self.root / "out"
        src.mkdir()
        (src / "a").write_text("good")
        sha = artifacts.tree(src)
        artifacts.publish(src, dst, sha)
        artifacts.publish(src, dst, sha)
        (dst / "a").write_text("new")
        with self.assertRaises(ValueError):
            artifacts.publish(src, dst, sha)
        (src / "escape").symlink_to(dst)
        with self.assertRaises(ValueError):
            artifacts.tree(src)

    def test_whole_delivery_cost(self):
        keys = list(range(10))
        plan = dict(
            cases=keys,
            kind="routing",
            primary="seconds",
            guards=keys,
            sha="p",
            families={i: i % 3 for i in keys},
        )
        parent = {
            i: dict(
                state="completed",
                qualified=True,
                original_gate=True,
                independent_pass=True,
                native_build_verified=True,
                graded_delivery_bytes=True,
                user_submissions=1,
                permission_requests=0,
                extra_interventions=0,
                seconds=10,
                verified=True,
                input_sha=str(i),
                plan_sha="p",
                build="v",
                route_sha="a",
                receipt=str(i),
            )
            for i in keys
        }
        candidate = {i: dict(parent[i], seconds=9, route_sha="b", receipt="b" + str(i)) for i in keys}
        check = lambda: evaluate.decide(plan, parent, candidate)
        self.assertEqual(check(), "eligible")
        candidate[1]["seconds"] = None
        self.assertEqual(check(), "unproven")
        candidate[1]["qualified"] = False
        self.assertEqual(check(), "reject")
        del candidate[1]
        self.assertEqual(check(), "unproven")

    def test_review_cannot_reopen_claimed_delivery(self):
        from scripts.goal_model_route import view

        v = dict(
            binding=dict(verification_scope="r", contract="c"),
            next="verify-gate-and-deliver",
            claim_current=True,
            iteration_budget={"exhausted": False},
            expired=False,
            paused=False,
            acceptance=[],
            stamped=True,
            execution_route={"action": "review"},
        )
        self.assertNotIn("route", view(v, dict(routing=self.policy)))

    def test_staged_build_and_wrong_version(self):
        from devtools.autonomy.versions import Versions, stage

        versions = Versions(self.state)
        base = stage(self.root, "p1")
        other = stage(self.root, "p2")
        current = versions.switch(base, None, "bootstrap")
        package = self.root / "builds" / base / "cc-haha"
        versions.observe(current, "cc-haha", package, "p1", "native")
        second = versions.switch(other, current, "independent")
        with self.assertRaises(ValueError):
            versions.observe(second, "cc-haha", package, "p1", "stale")
        restored = versions.switch(base, second, "failure", restore=True)
        self.assertGreater(restored, second)
        self.assertEqual(versions.current()["version"], base)

    def test_cross_turn_and_missing_link(self):
        from devtools.autonomy.hosts import continuation

        scope = dict(session="h", run="r", request_sha="q", binding_id="b")
        origin = dict(scope, turn="a")
        link = dict(scope, **{"from": "a"}, to="b", operation_id="op", ticket="t", reason="worker-returned")
        terminal = dict(turn="b", status="completed", answers=["done"])
        self.assertEqual(continuation(origin, [link], terminal, {"op": link})["continuations"], 1)
        with self.assertRaises(ValueError):
            continuation(origin, [], terminal, {"op": link})
        with self.assertRaises(ValueError):
            continuation(origin, [dict(link, session="foreign")], terminal, {"op": link})

    def test_explicit_review_applies_before_stamp_only_to_authorized_bridge_trials(self):
        from devtools.codex_live_task import review_instructions
        from devtools.objective_trials import AUTHORITY

        task = "Preserve the source." + AUTHORITY
        self.assertEqual(review_instructions("bridge", task, None), "")
        for objective in (task, "Automatic approval and independent review are authorized within this scope."):
            text = review_instructions("bridge", objective, "reviewer")
            self.assertIn("expected: judged", text)
            self.assertIn("retain all deterministic checks", text)
        for entry, text in (
            ("native", task),
            ("bridge", "No independent review is authorized."),
            ("bridge", "Do not request independent review."),
        ):
            with self.assertRaisesRegex(ValueError, "authorized"):
                review_instructions(entry, text, "reviewer")

    def test_bridge_review_pins_one_host_and_separate_worker_profile(self):
        from devtools.autonomy.return_event import reviewer

        author, worker = self.root / "author", self.root / "review"
        author.mkdir()
        worker.mkdir()
        self.assertIsNone(reviewer(None, None, None, author))
        self.assertEqual(reviewer("fast", None, None, author),
                         dict(host="cc-haha", model="fast", provider="minimax"))
        self.assertEqual(reviewer("strong", "codex", worker, author),
                         dict(host="codex", model="strong", provider="openai", effort="medium"))
        for args in (
            (None, "codex", worker), ("strong", "codex", None), ("strong", None, worker),
            ("strong", "cc-haha", worker), ("x", "unsupported", None),
            ("x", "codex", author), ("x", "codex", author / ".." / "author"),
            ("x", "codex", self.root), ("x", "codex", Path.home() / ".codex"),
            ("x", "codex", self.root / "absent"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                reviewer(*args, author)

    def test_worker_can_only_attribute_a_pinned_alias_to_the_selected_provider(self):
        from devtools.autonomy.workers import cc_observation

        out = self.root / "test-worker"
        folder = out / "home/.claude/projects/test-worker"
        folder.mkdir(parents=True)
        events = [
            dict(direction="sent", event=dict(type="user_message", content="check")),
            dict(direction="received", event=dict(type="connected", sessionId="session")),
            dict(direction="received", event=dict(type="runtime_config_applied",
                                                  providerId="local", modelId="group/flash")),
            dict(direction="received", event=dict(type="message_complete")),
        ]
        (out / "native-ws.jsonl").write_text("".join(json.dumps(row) + "\n" for row in events))
        (out / "native-turn.json").write_text(json.dumps(dict(
            session="session", sawTerminal=True, taskSent=True, reason="native-message-complete"
        )))
        message = dict(type="assistant", sessionId="session", cwd=str(out / "project"),
                       message=dict(model="flash", id="returned", content=[dict(type="text", text="done")]))
        (folder / "session.jsonl").write_text(json.dumps(message) + "\n")
        args = out, "session", "local", "check"
        route = dict(provider="local", model="group/flash", reported="flash")
        received = cc_observation(*args, route)
        self.assertEqual(received["observed"], ["group/flash"])
        self.assertEqual(received["native"]["raw_models"], ["flash"])
        self.assertEqual(cc_observation(*args)["observed"], ["flash"])
        for bad in (dict(provider="other"), dict(model="other"), dict(reported="other")):
            with self.assertRaises(ValueError):
                cc_observation(*args, {**route, **bad})

    def test_failed_review_keeps_classified_cause_and_never_releases_the_turn(self):
        from devtools.autonomy.return_event import require_review

        require_review(dict(status="returned", result=dict(judgments=["checked"])))
        for status in ("permission", "quota", "unsupported", "cancelled"):
            with self.assertRaisesRegex(ValueError, "review worker: " + status):
                require_review(dict(status="failed", result=dict(reason="native worker: " + status)))
        for result in (
            dict(status="reconciling"),
            dict(status="failed", result=dict(reason="native worker: private details")),
            dict(status="returned", result=dict(judgments=[])),
        ):
            with self.assertRaisesRegex(ValueError, "^missing bound review$"):
                require_review(result)

    def test_controller_continuation_rejects_later_disguised_prompts(self):
        from devtools.autonomy.return_event import authentic
        import hashlib

        transcript = self.root / "rollout-h.jsonl"
        directory = self.root.resolve()
        origin = dict(session="h", turn="a")
        expected = [(t, hashlib.sha256(t.encode()).hexdigest()) for t in ("a", "b")]

        def message(text):
            return dict(
                type="response_item",
                payload=dict(type="message", role="user", content=[dict(type="input_text", text=text)]),
            )

        environment = message("<environment_context>project</environment_context>")
        rows = [dict(type="session_meta", payload=dict(id="h", cwd=str(directory)))]
        for t in ("a", "b"):
            rows.append(dict(type="event_msg", payload=dict(type="task_started", turn_id=t)))
            if t == "a":
                rows.append(environment)
            rows.append(message(t))
            rows.append(dict(type="event_msg", payload=dict(type="task_complete", turn_id=t)))

        def check(events):
            transcript.write_text("".join(json.dumps(dict(e, timestamp="0")) + "\n" for e in events))
            authentic(transcript, None, origin, expected, directory)

        check(rows)
        for index in (3, 4, 6, 7):
            with self.assertRaises(ValueError):
                check(rows[:index] + [environment] + rows[index:])
        with self.assertRaises(ValueError):
            check(rows + [dict(type="event_msg", payload=dict(type="task_started", turn_id="third"))])

    def test_idle_and_repeated_loss(self):
        item = dict(
            criterion="a",
            condition="b",
            defect="c",
            phase="verify",
            kind="cost",
            reproduced=True,
            evidence="e",
            submission="r",
        )
        self.assertIsNone(evaluate.select([item, item], set()))
        self.assertEqual(evaluate.select([item, dict(item, submission="r2")], set())[0], "cost")
        self.assertIsNone(evaluate.select([], set()))

    def test_untrusted_hook_and_wrong_source(self):
        from devtools.autonomy.hosts import verify_hooks

        hooks = [
            dict(
                eventName=name,
                currentHash=name,
                sourcePath=str(self.root / "hooks.json"),
                enabled=True,
                trustStatus="trusted",
                pluginId="goal-loop@goal-loop-local",
            )
            for name in (
                "preToolUse",
                "postToolUse",
                "sessionEnd",
                "userPromptSubmit",
                "subagentStop",
                "stop",
                "interrupt",
            )
        ]
        self.assertEqual(len(verify_hooks(hooks, self.root)), 7)
        with self.assertRaises(ValueError):
            verify_hooks(hooks, self.root / "other")
        hooks[0]["trustStatus"] = "untrusted"
        with self.assertRaisesRegex(ValueError, "blocked-trust"):
            verify_hooks(hooks, self.root)

    def test_missing_real_control_evidence(self):
        results = [
            dict(
                qualified=True,
                original_gate=True,
                graded_delivery_bytes=True,
                independent_pass=True,
                native_build_verified=True,
                state="completed",
            )
        ]
        m = evaluate.metrics(results, 2)
        self.assertEqual((m["Q"], m["Z"], m["unknown"]), (1, 0, 1))
        self.assertIsNone(m["cost"])
        self.assertIsNone(m["seconds"])

    def test_foreign_session_cannot_settle(self):
        from devtools.autonomy.supervisor import settle

        self.state.config.update(build="package", model="model")
        for name, data in [
            ("session", dict(session="right")),
            ("result", dict(session="wrong", build="package")),
            ("freeze", dict(build="package", model="model")),
        ]:
            (self.root / (name + ".json")).write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "foreign receipt"):
            settle(self.state, "ticket", self.root)

    def test_no_model_on_idle_and_conflicting_markers(self):
        from unittest.mock import patch
        from devtools.autonomy.supervisor import run

        home = self.root / "isolated"
        home.mkdir()
        marker = self.root / "batch.json"
        marker.write_text('{"key":"batch","sha":"changed"}')
        state = State(
            home,
            dict(
                id="events",
                objective="archive",
                inputs=[dict(key="batch", sha="expected")],
                continuation=dict(trigger="confirmed-batch", inbox=str(self.root)),
            ),
        )
        self.addCleanup(state.db.close)
        with patch("devtools.autonomy.supervisor.subprocess.Popen") as launch:
            with self.assertRaisesRegex(ValueError, "conflicting"):
                run(home)
            launch.assert_not_called()
        self.assertFalse(state.status()["operations"])

    def test_history_requires_independent_submissions_on_the_same_build(self):
        a = dict(
            native_build_verified=True,
            state="needs-intervention",
            permission_requests=1,
            submission="s1",
            build="v1",
        )
        op = dict(id="a", receipt=a)

        def with_second(**changes):
            return evaluate.review_history([op, dict(id="b", receipt=dict(a, **changes))])["next"]

        self.assertEqual(with_second(), "wait-for-evidence")
        self.assertEqual(with_second(submission="s2", build="v2"), "wait-for-evidence")
        self.assertEqual(with_second(submission="s2"), "diagnose")
