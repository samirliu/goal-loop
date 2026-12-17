"""P0 regressions. No real model requests or changes to installed profiles."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from devtools.autonomy import supervisor as pilot
from devtools.autonomy.state import State
from scripts import goal_host
from scripts import goal_feedback as feedback
from scripts import goal_model_route as routes

ROOT = Path(__file__).resolve().parents[1]


class ObjectiveExecution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "work").mkdir()
        source = ROOT / "devtools/live_cases/cash-audit"
        self.case = {"key": "cash", "ref": str(source), "sha": pilot.tree(source)}
        self.config = {
            "id": "probe",
            "schema_version": 1,
            "objective": "核对原表，写一份差异表",
            "mode": "continuous",
            "authorization_ref": "test",
            "evaluation_ref": "test",
            "model": "M",
            "build": pilot.fingerprint(),
            "inputs": [self.case],
            "continuation": {"trigger": "approved-case", "max_inputs": 1},
        }

    def state(self):
        s = State(self.root, pilot.validate(self.config))
        self.addCleanup(s.db.close)
        s.acquire()
        return s

    def test_ordinary_entry_points_to_real_runtime_without_probing_or_granting(self):
        import os

        tools = self.root / "tools"
        project = self.root / "work"
        node = tools / "bin/node"
        chrome = node.with_name("chromium")
        driver = tools / "lib/node_modules/playwright-core/index.js"
        for file in (node, chrome, driver):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("raise SystemExit(31)")
            file.chmod(0o755)
        files = {"desk.htm": "a" * 64}
        request = "Improve the checkout on touch screens."
        with patch.dict(os.environ, {"PATH": str(node.parent)}), patch("subprocess.Popen") as start:
            author = goal_host.ordinary_author(project, request, files)
            self.assertIn(str(driver.parent), author["first_step"])
            self.assertIn(str(chrome), author["first_step"])
            self.assertNotIn("approved: auto", author["template"])
            self.assertNotIn(str(node), goal_host.ordinary_author(project, "Sort the rows", {})["first_step"])
            exact = goal_host.ordinary_author(
                project, "Verify with node exam.js.", dict(files, **{"exam.js": "b" * 64})
            )
            self.assertIn("node exam.js", exact["template"])
            self.assertNotIn(str(driver.parent), exact["first_step"])
            driver.unlink()
            self.assertNotIn(
                str(driver.parent), goal_host.ordinary_author(project, request, files)["first_step"]
            )
            driver.symlink_to(project / "index.js")
            (project / "index.js").touch()
            self.assertNotIn(
                str(driver.parent), goal_host.ordinary_author(project, request, files)["first_step"]
            )
            start.assert_not_called()

    def test_sourced_decision_requires_an_actual_passage_on_current_bytes(self):
        from scripts import goal_quality as quality

        (self.root / "report.md").write_text("Internal rehearsal. Nobody outside the team needs notice.")
        source = self.root / "notes.txt"
        source.write_text("The internal rehearsal is authorized.")
        sources = {"notes.txt": quality.digest(source.read_bytes())}
        request = "Write a guide and cite the source."
        prompts = quality.source_challenges(self.root, request, {"report.md"}, sources)
        self.assertIn("Nobody outside", prompts["claims"]["S1"]["text"])
        scope = {"support": prompts}
        passed = {"coverage": [{"verdict": "PASS"}]}
        for proposed in (
            None,
            {},
            {"S1": ["report.md", "Nobody outside the team needs notice."]},
            {"S1": ["notes.txt", "No notification required."]},
        ):
            with self.assertRaises(quality.QualityError):
                quality.confirm_support(self.root, scope, dict(passed, support=proposed))
        self.assertFalse(quality.confirm_support(self.root, scope, {"coverage": [{"verdict": "FAIL"}]}))
        anchored = dict(passed, support={"S1": ["notes.txt", "The internal rehearsal is authorized."]})
        # Matching the quote establishes provenance only. The reviewer decides entailment.
        self.assertTrue(quality.confirm_support(self.root, scope, anchored))
        source.write_text("The internal rehearsal is authorized. New decision.")
        with self.assertRaises(quality.QualityError):
            quality.confirm_support(self.root, scope, anchored)
        self.assertFalse(quality.source_challenges(self.root, "Design a board", {"report.md"}, sources))

    def test_citation_guidance_is_optional_and_scoped_to_the_original_request(self):
        where = self.root / "work"
        for task in ["Write a guide. Cite the current policy.", "写交接说明并标注出处。"]:
            author = goal_host.ordinary_author(where, task, {})
            self.assertIn("next to the claim", author["first_step"])
            self.assertNotIn("next to the claim", author["template"])
        self.assertNotIn(
            "next to the claim",
            goal_host.ordinary_author(where, "Fix the parser and preserve the source files.", {})[
                "first_step"
            ],
        )

    def test_source_guard_compares_bytes_without_parsing_shell_output(self):
        from scripts import goal_evidence as evidence
        from scripts import goal_quality as quality
        import shlex
        import subprocess

        source = self.root / "my notes.txt"
        source.write_bytes(b"item\n")
        original = quality.digest(source.read_bytes())
        hint = goal_host.ordinary_author(self.root, "Preserve the notes.", {source.name: original})
        suffix = evidence.preserve(source.name, original)
        self.assertIn(suffix, hint["first_step"])
        command = shlex.split(suffix.split("`")[1])
        self.assertEqual(subprocess.run(command, cwd=self.root).returncode, 0)
        source.write_bytes(b"item")
        self.assertEqual(subprocess.run(command, cwd=self.root).returncode, 1)
        self.assertFalse(evidence.preserve("name` && echo other", original))
        self.assertFalse(evidence.preserve("../other", original))
        source.unlink()
        source.symlink_to(self.root / "alias")
        self.assertEqual(subprocess.run(command, cwd=self.root).returncode, 1)

    def test_explicit_output_scope_also_prevents_made_up_checkpoints(self):
        owner = dict(request="Only team/answer.md may be edited.")
        self.assertEqual(
            goal_host.before_checkpoint_edit(self.root, owner, [self.root / "versions/v1.txt"])[
                "hookSpecificOutput"
            ]["permissionDecision"],
            "deny",
        )
        for name in ["team/answer.md", ".goal/work-plan.md", ".goal/checks/read.py"]:
            self.assertIsNone(goal_host.before_checkpoint_edit(self.root, owner, [self.root / name]))

    def test_scoped_controller_rejects_outside_writes_without_retargeting_them(self):
        import os

        config = self.root / "config"
        config.mkdir()
        project = self.root / "work" / "project"
        project.mkdir(parents=True)
        (project / "external").symlink_to(config)
        owner = dict(request="Deliver an index.", review_transcript="receipt")

        def probe(name, path, receipt="receipt"):
            key = "notebook_path" if name == "NotebookEdit" else "file_path"
            call = dict(tool_name=name, tool_input={key: str(path)}, transcript_path=receipt)
            return goal_host.mapped_shell_hint(project, owner, call)

        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)}):
            policy = config / "goal-loop-shell.json"
            typo = self.root / "wrk" / "project" / "index.tsv"
            self.assertIsNone(probe("Write", typo))
            data = dict(mode="mapped", version=1, project=str(project), project_reads_only=True)
            policy.write_text(json.dumps(data))
            self.assertIsNone(probe("Write", typo))
            policy.write_text(json.dumps(dict(data, project_writes_only=True)))
            for name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                for path in (typo, "external/name", "../another/file"):
                    answer = probe(name, path)["hookSpecificOutput"]
                    self.assertEqual(answer["permissionDecision"], "deny")
                    self.assertIn(str(project), answer["permissionDecisionReason"])
                    self.assertNotIn("updatedInput", answer)
                self.assertIsNone(probe(name, typo, "foreign"))
                self.assertIsNone(probe(name, project / "index.tsv"))
            self.assertFalse(typo.exists())

    def test_mapped_shell_scoped_to_controller_never_grants(self):
        import os
        import shlex
        import sys

        config = self.root / "configuration"
        config.mkdir()
        project = self.root / "work"
        owner = dict(request="Execute python3 check.py then summarize.", review_transcript="receipt")

        def command(value, **extra):
            return goal_host.mapped_shell_hint(
                project,
                owner,
                dict(tool_name="Bash", transcript_path="receipt", tool_input=dict(command=value), **extra),
            )

        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)}):
            self.assertIsNone(command("bash unregistered"))
            policy = config / "goal-loop-shell.json"
            policy.write_text(
                json.dumps(
                    dict(mode="mapped", version=1, project=str(project), commands=["python3 check.py"])
                )
            )
            for call in ["bash unregistered", "python3 check.py; other", "python3 - <<EOF\nprint(1)\nEOF"]:
                self.assertEqual(command(call)["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIsNone(command("python3 check.py"))
            self.assertIsNone(command("bash unregistered", agent_id="reviewer"))
            show = shlex.join(
                [sys.executable, "-I", str(ROOT / "scripts/goal_context.py"), "show", str(project), "--brief"]
            )
            self.assertIsNone(command(show))
            enter = shlex.join(
                [sys.executable, "-I", str(ROOT / "scripts/goal_host.py"), "enter", str(project)]
            )
            for options in (" --context --brief", " 120 --context --brief", " --context --backend claude --session s"):
                self.assertIsNone(command(enter + options))
            copied = enter + " --context --brief first"
            self.assertIsNone(command(copied, agent_id="reviewer"))
            denied = command(copied)["hookSpecificOutput"]
            self.assertEqual(denied["permissionDecision"], "deny")
            self.assertEqual(denied["permissionDecisionReason"].splitlines()[-1], show)
            self.assertNotIn("updatedInput", denied)
            # The sidecar matches literal path spellings. A real controller
            # reconstructed a sibling path from cwd and triggered a prompt.
            verify = shlex.join(
                [
                    sys.executable,
                    "-I",
                    str(ROOT / "scripts/goal_context.py"),
                    "verify",
                    str(project),
                    "a" * 32,
                    "--auto",
                ]
            )
            self.assertIsNone(command(verify))
            for raw in ("/scripts/../scripts/", "//scripts/", "/./scripts/"):
                alias = verify.replace("/scripts/goal_context.py", raw + "goal_context.py")
                guidance = command(alias)["hookSpecificOutput"]
                self.assertEqual(guidance["permissionDecision"], "deny")
                self.assertIn(show, guidance["permissionDecisionReason"])
                self.assertNotIn("updatedInput", guidance)
            shell = shlex.join(
                ["bash", str(ROOT / "scripts/goal_ctl.sh"), "status", "--project", str(project)]
            )
            self.assertIsNone(command(shell))
            self.assertEqual(
                command(shell.replace("/scripts/", "/scripts/../scripts/"))["hookSpecificOutput"][
                    "permissionDecision"
                ],
                "deny",
            )
            for suffix in (" > /dev/null; ls -la .goal", " && other", "|head", " $(ls)", "\nls", " --bogus"):
                self.assertEqual(command(show + suffix)["hookSpecificOutput"]["permissionDecision"], "deny")
            close = shlex.join(
                [
                    sys.executable,
                    "-I",
                    str(ROOT / "scripts/goal_context.py"),
                    "submit",
                    str(project),
                    "f" * 64,
                    "close",
                    "--auto",
                    "--input",
                    "-",
                ]
            )
            self.assertIsNone(command(close + ' <<\'JSON\'\n{"note":"a | b"}\nJSON'))
            for key in ("operation_id", "receipt", "checks_source", "expect_artifact"):
                response = command(close + " <<'JSON'\n" + json.dumps({key: "value"}) + "\nJSON")
                decision = response["hookSpecificOutput"]
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertIn("submissions.close.template", decision["permissionDecisionReason"])
                self.assertNotIn("updatedInput", decision)
            self.assertEqual(
                command(close + " <<'JSON'\n{}\nJSON\nother")["hookSpecificOutput"]["permissionDecision"],
                "deny",
            )

            def search(folder):
                return goal_host.mapped_shell_hint(
                    project,
                    owner,
                    dict(tool_name="Grep", transcript_path="receipt", tool_input=dict(path=str(folder))),
                )

            self.assertIsNone(search(ROOT / "scripts"))
            policy.write_text(
                json.dumps(
                    dict(
                        mode="mapped",
                        version=1,
                        project=str(project),
                        project_reads_only=True,
                        commands=["python3 check.py"],
                    )
                )
            )
            self.assertEqual(search(ROOT / "scripts")["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIsNone(search(project / "scripts"))
            self.assertIsNone(goal_host.module("goal_host_config").mapped_shell(self.root / "other", ""))

    def test_limited_file_scope_is_complete_or_unknown_and_never_walks_ledger(self):
        history = goal_host.history
        (self.root / ".goal").mkdir()
        (self.root / ".goal/private.txt").write_text("hidden")
        (self.root / "work/one.txt").write_text("original")
        self.assertEqual(
            history.entry(self.root, "Write only answer.tsv.")["initial_inventory"], ["work/one.txt"]
        )
        self.assertNotIn("initial_inventory", history.entry(self.root, "Write answer.tsv."))
        (self.root / "extra").write_bytes(b"")
        self.assertEqual(history.project_files(self.root), ["extra", "work/one.txt"])
        (self.root / "outside").symlink_to(self.root.parent)
        self.assertIsNone(history.project_files(self.root))
        (self.root / "outside").unlink()
        (self.root / ".env").write_text("")
        self.assertIsNone(history.project_files(self.root))

    def test_t23_dispatch_carries_actual_request(self):
        s = self.state()
        with (
            patch.object(pilot, "fingerprint", return_value=self.config["build"]),
            patch("subprocess.Popen", side_effect=InterruptedError) as start,
            self.assertRaises(InterruptedError),
        ):
            pilot.process(s, self.case)
        argv = start.call_args.args[0]
        self.assertIn("--commission", argv)
        path = Path(argv[argv.index("--commission") + 1])
        self.assertEqual(json.loads(path.read_bytes())["objective"], self.config["objective"])

    def test_t23_prohibited_writes_before_ledger_or_fixture(self):
        for text in [
            "只读核对，禁止写文件",
            "Read-only, do not write files.",
            "只读检查，禁止写入任何文件",
        ]:
            self.assertTrue(pilot.forbids_ledger(text))
        for text in ["不要修改文件名", "Read only the inputs. Write a report.", "翻译“禁止写文件”"]:
            self.assertFalse(pilot.forbids_ledger(text))
        self.config["objective"] = "只读检查，禁止写入任何文件"
        with self.assertRaisesRegex(ValueError, "read-only"):
            pilot.validate(self.config)
        for backend, prefix in [("claude", "/goal-loop-host:goal-loop "), ("codex", "$goal-loop ")]:
            payload = {
                "cwd": str(self.root),
                "session_id": "abc",
                "hook_event_name": "UserPromptSubmit",
                "turn_id": "t1",
                "prompt": prefix + self.config["objective"],
            }
            result = goal_host.hook(payload, backend, plugin_entry=backend == "codex")
            self.assertEqual(result["decision"], "block")
            self.assertFalse((self.root / ".goal").exists())

    def test_user_project_and_explicit_profiles_resolve_once_and_survive_resume(self):
        import os
        from scripts import goal_commands, goal_context

        root = self.root / "work"
        profile = self.root / "profile"
        profile.mkdir()
        profiles = {name: dict(host="codex", provider="openai", model=name) for name in ("a", "b", "c")}
        settings = dict(
            routing=dict(
                schema_version=1,
                profiles=profiles,
                nodes=dict(objective=dict(profile="a", fallback=["b"]), implementation=dict(profile="a")),
            ),
            capabilities={name: dict(available=True) for name in profiles},
            projects={
                str(root): dict(
                    routing=dict(
                        schema_version=1,
                        nodes=dict(objective=dict(profile="b"), implementation=dict(profile="b")),
                    )
                )
            },
        )
        default = profile / "goal-loop-routing.json"
        default.write_text(json.dumps(settings))
        explicit = profile / "override.json"
        explicit.write_text(
            json.dumps(dict(routing=dict(schema_version=1, nodes=dict(objective=dict(profile="c")))))
        )
        with patch.dict(os.environ, dict(CODEX_HOME=str(profile), GOAL_LOOP_ROUTING_FILE=str(explicit))):
            goal_host.begin(root, "codex", "original", request="Produce a short draft.")
            first = goal_context.show(root)
            route = first["objective_view"]["route"]
            self.assertEqual(
                (first["next"], route["profile"], route["disposition"]), ("driver-required", "c", "wait")
            )
            self.assertFalse(first.get("delegate_command"))
            default.write_text("invalid after entry")
            explicit.unlink()
            self.assertEqual(goal_context.show(root)["revision"], first["revision"])
            goal_commands.pause(root, "codex", "original")
            response, code = goal_commands.resume(root, "codex", "after-pause", with_context=False)
            self.assertEqual(code, 0)
            self.assertTrue(response["resumed"])
            recovered = goal_context.show(root)
            self.assertEqual(recovered["objective_view"]["route"]["profile"], "c")
            current = next(s for s in recovered["binding"]["host_sessions"] if s["active"])
            self.assertEqual(
                current["routing_profile"]["routing"]["nodes"],
                dict(implementation=dict(profile="b"), objective=dict(profile="c")),
            )

    def test_pinned_defaults_cannot_be_widened_and_a_project_file_has_no_authority(self):
        import os

        base = dict(
            routing=dict(
                schema_version=1,
                profiles=dict(p=dict(host="codex", model="a", provider="openai")),
                nodes=dict(implementation=dict(profile="p", pinned=True)),
            )
        )
        with self.assertRaisesRegex(ValueError, "pinned"):
            routes.compose(
                base, dict(routing=dict(schema_version=1, nodes=dict(implementation=dict(profile="p"))))
            )
        file = self.root / "work/route.json"
        file.write_text(json.dumps(base))
        with patch.dict(os.environ, dict(GOAL_LOOP_ROUTING_FILE=str(file), CODEX_HOME=str(self.root))):
            with self.assertRaisesRegex(ValueError, "untrusted"):
                goal_host.begin(self.root / "work", "codex", "controller")
        self.assertFalse((self.root / "work/.goal").exists())

    def test_t24_only_current_controller_can_route(self):
        config = {
            "routing": {
                "schema_version": 1,
                "profiles": {"standard": {"host": "cc-haha", "provider": "minimax", "model": "M"}},
                "nodes": {"implementation": {"profile": "standard"}},
            },
            "capabilities": {"standard": {"available": True}},
        }
        v = {
            "next": "repair-open-check",
            "binding": {"verification_scope": "g", "contract": "u"},
            "paused": False,
            "expired": False,
            "iteration_budget": {"exhausted": False},
            "stamped": True,
            "acceptance": [],
            "quality": {"original_requests": [{"sha256": "s", "text": "secret"}]},
        }
        for decision in [
            {"action": "wait"},
            {"action": "submit"},
            {"action": "diagnose"},
            {"action": "repair", "mode": "crew"},
        ]:
            result = routes.view(dict(v, execution_route=decision), config)
            self.assertNotIn("route", result)
        v["revision"] = "current"
        v["binding"]["artifact"] = "saved"
        v["execution_route"] = feedback.decide(dict(run="g", contract="u", artifact="saved", checks=["AC-1"],
                                                    open_checks=["AC-1"], scope_revision="current"))
        for condition in [
            {"paused": True},
            {"expired": True},
            {"iteration_budget": {"exhausted": True}},
            {"loop_feedback": {"artifact_current": False}},
            {"revision":"obsolete"},
            {"binding":dict(v["binding"], artifact="changed")},
            {"execution_route":dict(v["execution_route"], steps=[dict(kind="repair", effect_id="stale")])},
            {"execution_route":dict(v["execution_route"], decision_id="forged")},
        ]:
            self.assertNotIn("route", routes.view(dict(v, **condition), config))
        self.assertNotIn("route", routes.view(v, {}))
        for choice in (dict(mode="trial"), dict(method_id="local-1"), dict(mode="crew"), dict(mode="reuse", diagnostic_id='x')):
            stage = dict(v, execution_route=dict(v["execution_route"], **choice))
            self.assertNotIn("route", routes.view(stage, config))
        delivery = dict(
            v,
            next="review-and-submit-close",
            execution_route={"action": "submit"},
            submissions={"deliver": {"review": "delivery note"}},
        )
        self.assertNotIn("route", routes.view(delivery, config))
        result = routes.view(v, config)
        self.assertEqual(result["route"]["disposition"], "dispatch")
        self.assertEqual(result["target"], "AC-1")
        self.assertEqual(result["request_refs"], ["s"])
        self.assertNotIn("secret", str(result))
        v["quality"]["original_requests"][0]["text"] = "$goal-loop 改善导览入口"
        self.assertEqual(routes.view(v, {})["mode"], "improve")
        self.assertEqual(routes.view(v, {})["request_ref"], "s")
        self.assertEqual(routes.view(v, {"mode": "deliver"})["mode"], "deliver")

    def pending(self):
        self.config["continuation"].update(trigger="confirmed-batch", inbox=str(self.root))
        s = self.state()
        op = s.admit("cash", self.case["sha"])
        output = self.root / "work" / op[:16]
        output.with_suffix(".owner").write_text(op)
        output.mkdir()
        s.transition(op, "sending")
        s.transition(op, "in_flight", {"pid": 1})
        request = pilot.commission(s, op)
        sha = pilot.hashlib.sha256(("/goal-loop-host:goal-loop " + request["objective"]).encode()).hexdigest()
        freeze = {
            "build": self.config["build"],
            "model": "M",
            "commission": request,
            "prompt_sha256": sha,
        }
        (output / "freeze.json").write_text(json.dumps(freeze))
        (output / "session.json").write_text(json.dumps({"session": "orig"}))

        def deliver():
            (output / "result.json").write_text(
                json.dumps(
                    {
                        "session": "orig",
                        "build": self.config["build"],
                        "state": "completed",
                        "qualified": True,
                        "independent_pass": True,
                        "original_gate": True,
                        "native_build_verified": True,
                        "graded_delivery_bytes": True,
                    }
                )
            )

        return s, output, deliver

    def test_t25_missing_marker_and_late_result(self):
        s, _, deliver = self.pending()

        def delayed(_):
            if sleep.call_count > 1:
                self.fail("receipt ignored")
            deliver()

        with (
            patch("subprocess.Popen") as child,
            patch.object(pilot.time, "sleep", side_effect=delayed) as sleep,
        ):
            pilot.run(self.root)
            pilot.run(self.root)
            child.assert_not_called()
        self.assertEqual(s.current()["desired"], "finished")
        self.assertEqual(s.db.execute("select count(*) from event where kind='fulfilled'").fetchone()[0], 1)

    def test_t25_stopped_can_only_receive(self):
        s, _output, deliver = self.pending()
        s.control("stop")
        deliver()
        with patch("subprocess.Popen") as child:
            pilot.run(self.root)
            child.assert_not_called()
        self.assertEqual(s.current()["desired"], "stopped")
        self.assertEqual(s.status()["unsettled"], [])

    def test_t25_pause_and_delivery_race_preserves_cap(self):
        s, _, deliver = self.pending()
        s.control("pause")
        deliver()
        with patch("subprocess.Popen") as child:
            pilot.run(self.root, receipts_only=True)
            self.assertEqual(s.current()["desired"], "paused")
            self.assertEqual(s.status()["unsettled"], [])
            s.control("resume")
            self.assertEqual(s.current()["desired"], "finished")
            child.assert_not_called()

    def test_t25_reserved_input_survives_missing_notification(self):
        self.config["continuation"].update(trigger="confirmed-batch", inbox=str(self.root))
        s = self.state()
        op = s.admit("cash", self.case["sha"])
        with (
            patch.object(pilot, "process", side_effect=InterruptedError) as launch,
            self.assertRaises(InterruptedError),
        ):
            pilot.run(self.root)
        self.assertEqual(launch.call_args.args[1], self.case)
        self.assertEqual([r["id"] for r in s.status()["operations"]], [op])

    def test_t25_wrong_request_cannot_settle(self):
        s, output, deliver = self.pending()
        deliver()
        f = output / "freeze.json"
        data = json.loads(f.read_bytes())
        data["commission"]["objective"] = "other"
        f.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "unbound"):
            pilot.settle(s, s.status()["unsettled"][0], output)

    def test_t26_graded_obligations_and_invalid_evidence(self):
        from scripts import goal_feedback as feedback
        from scripts import goal_quality as quality

        contract = "- AC-1 | by id | check: `./audit` | expected: exit=0\n- AC-2 | clarity | check: `cat out` | expected: judged"
        criteria, tracked = feedback.feedback_scope(contract)
        for verdict, detail, terminal, rc, expected in [
            ("PASS", "all=x,y failed=-", "VERIFY-OK checked=1", 0, "passed"),
            ("FAIL", "all=x,y failed=x", "NO-GO reason=verify-failures:fail=1 broken=0", 2, "failed"),
            ("BROKEN", "", "NO-GO reason=verify-failures:fail=0 broken=1", 2, "unknown"),
        ]:
            output = f"GATE: VERIFY AC-1|{verdict}|msg|GOAL_CASES {detail}\nGATE: VERIFY AC-2|SKIP|judge\nGATE: {terminal}"
            row = feedback.observation(tracked, output, rc, contract_ids=criteria)
            measured = dict(feedback.evaluate(tracked, [row]), artifact_current=True)
            result = quality.evaluation(contract.splitlines(), tracked, measured, [], [])
            self.assertEqual(result[expected], ["AC-1", "AC-2"] if expected == "unknown" else ["AC-1"])
            self.assertEqual(result["unknown"][-1], "AC-2")
            if expected == "failed":
                self.assertEqual(result["failing_cases"], {"AC-1": ["x"]})
            stale = quality.evaluation(
                contract.splitlines(), tracked, dict(measured, artifact_current=False), ["AC-2"], []
            )
            self.assertEqual(stale["unknown"], ["AC-1"])
            self.assertFalse(stale["failing_cases"])
