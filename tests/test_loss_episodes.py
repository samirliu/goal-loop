"""Decisions, submissions and proved route changes are different units."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from devtools.autonomy import episodes, evaluate
from scripts import goal_feedback


class LossEvidence(unittest.TestCase):
    row = dict(
        submission="order",
        build="kernel",
        control_run="run",
        native_build_verified=True,
    )

    def test_recurring_controller_rejections_are_observed_before_a_reproducer_exists(self):
        project = Path("/run/project")
        def request(text, program="/run/package/scripts/goal_host.py", verb="prepare-review"):
            cmd = f"python3 -I {program} {verb} /run/project {'c'*64} --auto"
            return ("Bash", dict(command=cmd), "Exit code 4\nGOAL_HOST: ERROR " + text, True)

        def losses(*values):
            return list(episodes.tool_losses(project, self.row, "src", dict(enumerate(values))))

        known = request("no current independent review to dispatch")
        new = request("unseen failure with private filename")
        self.assertFalse(losses(known))
        self.assertFalse(losses(known, new))
        self.assertFalse(losses(known, request("no current independent review to dispatch", "/tmp/goal_host.py")))
        self.assertFalse(losses(known, (*known[:3],False)))
        extra = ("Bash",dict(command=known[1]["command"]+" && echo done"),*known[2:])
        self.assertFalse(any(item["replay"] for item in losses(known, extra)))
        malformed = ("Bash",dict(command=known[1]["command"].replace("c"*64,"other")),*known[2:])
        self.assertFalse(any(item["replay"] for item in losses(malformed, malformed)))
        # The error survives a better explanation. A message change cannot
        # make unchanged retry behaviour disappear in a later assessment.
        changed = losses(request("no current independent review to dispatch Repair the cited defect."),
                         request("no current independent review to dispatch Use the current evidence."))
        self.assertEqual([r["replay"] for r in changed],["unavailable-review"]*2)
        self.assertEqual([r["decision"] for r in changed], [r["decision"] for r in losses(known,known)])
        self.assertFalse(losses(known,request("no current independent review to dispatcher")))
        for calls, replay in [((known,known), "unavailable-review"), ((new,new),None)]:
            observed = losses(*calls)
            self.assertEqual(len(observed),2)
            self.assertEqual(len({r["decision"] for r in observed}),2)
            self.assertEqual({r["replay"] for r in observed}, {replay})
            self.assertEqual(len({r["submission"] for r in observed}),1)
            self.assertNotIn("private filename",json.dumps(observed))
            self.assertNotIn("/run/",json.dumps(observed))

    def test_edit_wire_default_can_only_account_for_an_omitted_false(self):
        args = dict(file_path="notes", old_string="first", new_string="second")
        events = [
            dict(type="tool_use_complete", toolUseId="a", toolName="Edit", input=args),
            dict(type="tool_result", toolUseId="a", content="saved", isError=False),
        ]

        def join(**changes):
            use = dict(type="tool_use", id="a", name="Edit", input=dict(args, **changes))
            reply = dict(type="tool_result", tool_use_id="a", content="saved")
            transcript = "\n".join(json.dumps(dict(type=t, sessionId="s", message=dict(content=[b])))
                                    for t,b in [("assistant",use), ("user",reply)])
            return episodes.interactions(events, transcript, "s")

        self.assertIn("a", join(replace_all=False))
        for change in [dict(replace_all=True), dict(replace_all=0), dict(replace_all=False, old_string="other"),
                       dict(replace_all=False, extra=False)]:
            self.assertFalse(join(**change))

    def test_truncated_model_turn_is_visible_without_nominating_a_route_or_a_repair(self):
        row = dict(self.row, state="native-error", failure_kind="output-limit", independent_pass=True,
                   original_gate=None, qualified=False)
        error = dict(type="error", code="max_output_tokens", message="private fragment")
        done = dict(type="message_complete")
        events = [error, done]
        def evidence(stream=events, **overrides):
            return list(episodes.terminal_losses(dict(row, **overrides), "frozen", events=stream))

        observed = evidence()
        self.assertEqual(len(observed), 1)
        record, = observed
        self.assertEqual((record["kind"], record["phase"], record["defect"]),
                         ("delivery", "execution", "native-output-limit"))
        self.assertIsNone(record["replay"])
        self.assertNotIn("private fragment", json.dumps(record))
        self.assertEqual(episodes.ledger(observed * 2)["independent_submissions"], {"native-output-limit": 1})
        self.assertIsNone(evaluate.select(observed, set()))
        for stream in (None, [], [error], [done], [error, error, done], [dict(error, errorStatus=429), done],
                       [dict(error, type="tool_result"), done], [dict(error, code="insufficient_quota"), done]):
            self.assertFalse(evidence(stream))
        self.assertFalse(evidence(state="completed"))
        self.assertFalse(evidence(original_gate=True))
        self.assertFalse(evidence(failure_kind="unknown"))

    def test_disagreement_and_intervention_can_coexist_and_unknowns_stay_unknown(self):
        row = dict(self.row, original_gate=True, independent_pass=False, extra_interventions=1)
        losses = list(episodes.terminal_losses(row, "frozen"))
        self.assertEqual([r["kind"] for r in losses], ["false-complete", "intervention"])
        self.assertFalse(list(episodes.terminal_losses(self.row, "frozen")))
        self.assertEqual(len(episodes.ledger(losses * 2)["observations"]), 2)
        summary = evaluate.review_history(
            [
                dict(id="first", receipt=row),
                dict(id="second", receipt=dict(row, submission="new")),
            ]
        )
        self.assertEqual(summary["defect"], "gate-grade-disagreement")
        self.assertEqual(summary["evidence"], ["first", "second"])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            episodes.ledger([*losses, dict(losses[0], consequence="other")])

    def test_paired_observations_are_not_model_text_or_child_operations(self):
        output = "goal-loop: The ledger is ready. SECRET"
        args = dict(command="ls .goal")
        events = [
            dict(type="tool_use_complete", toolName="Bash", toolUseId="a", input=args),
            dict(type="tool_result", toolUseId="a", content=output, isError=True),
        ]
        lines = [
            dict(
                type="assistant",
                message=dict(content=[dict(type="tool_use", id="a", name="Bash", input=args)]),
            ),
            dict(
                type="user",
                message=dict(
                    content=[
                        dict(
                            type="tool_result",
                            tool_use_id="a",
                            content=output,
                            is_error=True,
                        )
                    ]
                ),
            ),
        ]

        def observed(events, session="original"):
            data = "\n".join(json.dumps(dict(item, sessionId=session)) for item in lines).encode()
            calls = episodes.interactions(events, data, "original")
            return list(episodes.tool_losses(Path("/work"), self.row, "evidence", calls))

        items = observed(events)
        self.assertEqual(items[0]["defect"], "entry-detour")
        self.assertNotIn("SECRET", json.dumps(items))
        self.assertFalse(observed(events[::-1]))
        self.assertFalse(observed(events, "foreign"))
        self.assertFalse(observed([dict(r, parentToolUseId="nested") for r in events]))
        self.assertFalse(observed([events[0], dict(events[1], content="other")]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            observed(events * 2)
        lines.append(deepcopy(lines[0]))
        self.assertEqual(observed(events), items)
        lines[0]["message"]["content"][0]["input"] = {"command": "foreign"}
        with self.assertRaisesRegex(ValueError, "conflicting"):
            observed(events)

    def test_failed_delivery_before_bookkeeping_keeps_distinct_decisions_without_raw_paths(self):
        project = Path("/lab/project")
        revision = "4"*64
        command = f"python3 -I /lab/package/scripts/goal_context.py submit /lab/project {revision} deliver --review-note ok"
        result = "Exit code 4\nCTL: ERROR missing-claimed-file:Private Report.md (work-plan [x] names paths)"
        call = ("Bash", {"command":command}, result, True)
        calls = dict(first=call, second=call)
        rows = list(episodes.tool_losses(project, self.row, "distinct", calls))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["revision"] for r in rows}, {revision})
        self.assertEqual(episodes.ledger(rows*2)["independent_submissions"], {"missing-claimed-file":1})
        self.assertEqual(episodes.history_counts(rows*2),
                         {"missing-claimed-file": {"decisions": 2, "independent_submissions": 1}})
        self.assertNotIn("Private", json.dumps(rows))
        self.assertTrue(all(r["replay"] is None for r in rows))
        for bad in (command.replace("/lab/package", "/other"), command.replace("/lab/project", "/foreign"),
                    command.replace("deliver", "stamp"), command.replace(revision, "wrong"), "echo error"):
            self.assertFalse(list(episodes.tool_losses(project, self.row, "proof",
                                                      dict(call=("Bash", {"command":bad}, result, True)))))
        for text, failed in ((result, False), (result.replace("ERROR", "WARN"), True), ("note "+result, True)):
            self.assertFalse(list(episodes.tool_losses(project, self.row, "proof",
                                                      dict(call=("Bash", call[1], text, failed)))))

    def test_same_version_failure_uses_named_cases_and_real_tool_ids(self):
        def event(index, artifact="v1", failed=("one", "two")):
            row = dict(
                id=str(index),
                contract="fixed",
                controller=["claude", "session", "owner"],
                source="tool",
                tool_use_id="id" + str(index),
                run="run",
                checks=["AC-1"],
                trend="no-new-pass",
                action="change-approach",
                observation={"AC-1": "FAIL"},
                artifact=artifact,
                open_checks=["AC-1"],
                failing_cases={"AC-1": list(failed)},
            )
            goal_feedback.freeze_decision(
                row, run="run", contract="fixed", objective="produce", requirements=[]
            )
            return row

        calls = {"id" + str(i): ("Bash", {}, "red", True) for i in range(3)}

        def signals(*rows):
            return list(episodes.verification_losses(self.row, "observations", rows, calls))

        first = event(0)
        self.assertFalse(signals(first, first))
        self.assertFalse(signals(first, event(1, "v2")))
        self.assertFalse(signals(first, event(1, failed=["two"])))
        self.assertFalse(signals(first, event(4)))
        changed = event(1)
        changed["before"]["pending"] = ["external"]
        self.assertFalse(signals(first, changed))
        rows = signals(first, event(1), event(2))
        self.assertEqual(len({r["decision"] for r in rows}), 2)
        self.assertEqual(episodes.ledger(rows * 2)["independent_submissions"], {"repeat-check": 1})

    def test_reader_activity_binds_private_ready_and_every_later_fetch_to_native_calls(self):
        from tempfile import TemporaryDirectory
        from scripts import goal_host as host

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            directory = root / ".goal/evidence/host"
            directory.mkdir(parents=True)
            contract = root / ".goal/goal.md"
            contract.write_text("approved: 7654321 auto\n")
            dispatch = directory / "review-dispatch-one.json"
            worker = dict(id="one", nonce="nonce", session="session", agent_id="cold", call_id="parent",
                          ready={"epoch": 123}, review={"contract": host.store._hash(contract.read_bytes())})
            host.save(dispatch, dict(version=1, ticket="one", reviewer="cold", contract=worker["review"]["contract"]))
            materials = host.review_materials(root, worker, dispatch, host.load(dispatch))
            worker["sources_shown"] = {m["artifact"]: m["sha256"] for m in materials.values()}
            receipt = dict(ticket="one:nonce", reviewer="cold", project=str(root), ready=worker["ready"],
                           dispatch_evidence=dispatch.relative_to(root).as_posix(), review_evidence=materials)

            def sample(received=receipt, read=False, other=(), ids=None):
                calls = [("Bash", {"command":"ready"}, json.dumps(received))]
                if read:
                    calls.append(("Read", {"file_path": str(contract)}, "original"))
                calls.extend(("Read", {"file_path": str(name)}, "inspected") for name in other)
                events, lines = [], []
                for i, (name, args, value) in enumerate(calls):
                    key = str(i)
                    native = dict(parentToolUseId="parent", toolUseId="parent/"+key, originalToolUseId=key)
                    events.extend([dict(native, type="tool_use_complete", input=args, toolName=name),
                                   dict(native, type="tool_result", content=value, isError=False)])
                    for kind, block in [
                        ("assistant", dict(type="tool_use", name=name, id=key, input=args)),
                        ("user", dict(type="tool_result", tool_use_id=key, content=value)),
                    ]:
                        lines.append(json.dumps(dict(type=kind, isSidechain=True, sessionId="session", agentId="cold",
                                                     message=dict(id=ids[i] if ids else None, content=[block]))))
                return "\n".join(lines), events

            def observe(data, events):
                return episodes.reader_activity(root, worker, "ready", data, events)

            self.assertTrue(observe(*sample())["inline"])
            transcript, events = sample(read=True)
            self.assertEqual(observe(transcript, events)["reads"], 1)
            self.assertIsNone(observe(transcript, events)["followup_tool_turns"])
            shown = dict(text="contents", sha256=host.store._hash(b"contents"))
            worker["sources_shown"]["answer"] = shown["sha256"]
            supplied = dict(receipt, project_texts={"answer": shown})
            readers = [dispatch, root / "answer", root / "other"]
            for turns, only in [(("start", "a", "a", "a", "a"), 0), (("start", "a", "a", "b", "b"), 1)]:
                result = observe(*sample(supplied, True, readers, turns))
                self.assertEqual(result["reads"], 2)
                self.assertEqual(result["project_rereads"], 1)
                self.assertEqual(result["followup_tool_turns"], len(set(turns)) - 1)
                self.assertEqual(result["evidence_only_turns"], only)
            self.assertIsNone(observe(*sample(dict(receipt, project_texts={"answer": dict(shown, text="forged")}))))
            check = ".goal/checks/reusable.py"
            attached = dict(receipt, project_texts={check:shown})
            worker["sources_shown"][check] = shown["sha256"]
            self.assertIsNone(observe(*sample(attached)))
            worker["review"].update(request="Include "+check, coverage=True, process_basis="frozen")
            self.assertIsNone(observe(*sample(attached)))
            worker["review_versions"] = {check:shown["sha256"]}
            self.assertEqual(observe(*sample(attached))["requested_checks"], 1)
            self.assertEqual(observe(*sample())["requested_checks"], 0)
            self.assertIsNone(observe(transcript, events[:-1]))
            self.assertIsNone(observe(transcript.replace("cold", "stranger"), events))
            events[-1]["parentToolUseId"] = "other"
            self.assertIsNone(observe(transcript, events))
            self.assertIsNone(observe(*sample(dict(receipt, reviewer="unbound"))))
            self.assertIsNone(observe(*sample(dict(receipt, stale=True))))
            self.assertFalse(observe(*sample(dict(receipt, review_evidence={})))["inline"])
            materials["approval"]["text"] = "approved: 9999999"
            self.assertIsNone(observe(*sample()))

    def test_missing_pass_file_uses_the_assigned_row_across_repair_formats(self):
        from tempfile import TemporaryDirectory
        from scripts import goal_quality as quality

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "source").write_text("evidence")
            scope = dict(coverage=True, coverage_version=2, request="approved", criteria=[])
            passed = dict(requirement="approved", verdict="PASS", criteria=[], observation="inspected")

            def measured(row):
                report = dict(coverage=[row])
                original = dict(items=quality.supplement_items(scope, report, root=root),
                                cited_versions=quality.cited_versions(root, report))
                questions = quality.supplement_questions(root, scope, report, original)
                return quality.missing_pass_file(questions)

            for row in (passed, dict(passed, artifact=None), dict(passed, artifact=""),
                        dict(passed, artifact="  "), dict(passed, artifact=None, extra=1)):
                self.assertTrue(measured(row), row)
            for row in (dict(passed, artifact="source"), dict(passed, artifact="changed"),
                        dict(passed, verdict="UNVERIFIABLE"), dict(passed, verdict="FAIL"),
                        dict(passed, counterexample=dict(subject="x", expected=1, actual=0))):
                self.assertFalse(measured(row), row)
            self.assertFalse(quality.missing_pass_file({"R1": {"reason": "review-coverage: PASS needs a reviewed file"}}))

    def test_a_dispatched_reader_without_a_verified_transcript_cannot_disappear_from_counts(self):
        from tempfile import TemporaryDirectory
        from scripts import goal_host as host
        from devtools.autonomy import actions

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "project"
            records = project / ".goal/evidence/host"
            records.mkdir(parents=True)
            transcript = root / "home/session.jsonl"
            transcript.parent.mkdir()
            transcript.touch()
            entry = dict(self.row, session="session", transcript=str(transcript))
            worker = dict(version=1, session="session", run="run", project=str(project), review_kind="initial",
                          agent_id="reader", call_id="dispatch", review={"process_basis": "bound"})
            for name, override in (("prepared", dict(agent_id=None, call_id=None)),
                                   ("foreign", dict(session="elsewhere")), ("revision", dict(review_kind="revision"))):
                host.save(records / f"attempt-{name}.json", dict(worker, id=name, **override))
            self.assertEqual(episodes.collect(root, entry, [], "receipt")["reviews"], [])
            host.save(records / "attempt-actual.json", dict(worker, id="actual"))
            observed = episodes.collect(root, entry, [], "receipt")
            self.assertEqual(len(observed["reviews"]), 1)
            self.assertFalse(observed["losses"])
            complete = dict(initial=True, reader=dict(proof="bound", tools=1, inline=True, reads=0))
            observed["reviews"].append(complete)
            self.assertIsNone(actions.review_counts({"case": dict(episode=observed)}))

    def test_work_plan_gap_requires_an_uncited_original_obligation_and_the_bound_return(self):
        from tempfile import TemporaryDirectory
        from scripts import goal_host, goal_quality
        from scripts.goal_model_route import digest

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            requirement = "Mention both reports in the work plan."
            gap = dict(requirement=requirement, verdict="UNVERIFIABLE", artifact=None, observation="Missing.")
            reply = dict(agentId="reviewer", content=json.dumps(dict(coverage=[gap])))
            sha = digest(reply)
            path = root / "review-return-one.json"
            goal_host.save(path, dict(version=1, ticket="one", result=reply, return_sha256=sha))
            result = dict(return_sha256=sha, coverage=[gap])
            scope = dict(request=requirement)
            worker = dict(id="one", receipts=[sha], agent_id="reviewer", review=scope, review_result=result)
            def observed(dispatch=None, **change):
                item = dict(worker, **change)
                item["review_binding"] = goal_quality.review_binding(item)
                return episodes.missing_plan_evidence(root, item, dispatch or {})
            self.assertTrue(observed())
            self.assertFalse(observed(dispatch={"plan_files":[]}))
            self.assertFalse(observed(review=dict(scope, plan_files=[])))
            self.assertFalse(observed(review=dict(request="Another objective.")))
            self.assertFalse(observed(agent_id="another"))
            self.assertFalse(observed(stale_return=sha))
            self.assertFalse(observed(receipts=[]))
            for change in (dict(artifact="source.txt"), dict(verdict="PASS"), dict(requirement="work plan"),
                           dict(observation="Rewritten.")):
                self.assertFalse(observed(review_result=dict(result, coverage=[dict(gap, **change)])))
            path.unlink()
            self.assertFalse(observed())

    def test_plan_omission_requires_an_output_bound_only_through_the_frozen_plan(self):
        from scripts import goal_quality

        path, sha = "目录/Final chapters.json", "a"*64
        request = "List 目录/Final chapters.json in the work plan."
        scope = dict(request=request, plan_files=[])
        worker = dict(review=scope, review_versions={path: sha}, sources_shown={path: sha},
                      review_history="review-process.jsonl")
        def omitted(*, files=None, dispatch=None, **updates):
            item = dict(worker, **updates)
            item["review_binding"] = goal_quality.review_binding(item)
            return episodes.omitted_assignment(item, dict(plan_files=[]) if dispatch is None else dispatch,
                                               {path: sha} if files is None else files)
        self.assertTrue(omitted())
        assignments = [dict(task="T1", files=[path])]
        self.assertFalse(omitted(review=dict(scope, plan_files=assignments),
                                 dispatch=dict(plan_files=assignments)))
        for malformed in (["notes"], [dict(task="T1")], [dict(task="T1", files=path)],
                          [dict(task="T1", files=[".goal/work-plan.md"])]):
            self.assertFalse(omitted(review=dict(scope, plan_files=malformed),
                                     dispatch=dict(plan_files=malformed)))
        for case in (dict(dispatch={}), dict(dispatch=dict(plan_files=assignments)), dict(files={}),
                     dict(files={path:"b"*64}), dict(review_versions={}), dict(sources_shown={}),
                     dict(review_history=None), dict(review_index={"files":[path]}),
                     dict(review=dict(scope, request="Another work plan.")),
                     dict(review=dict(scope, request_files=[path])),
                     dict(review=dict(scope, support=dict(sources={path:sha})))):
            self.assertFalse(omitted(**case))
        self.assertFalse(episodes.omitted_assignment(dict(worker, review_binding="changed"),
                                                     dict(plan_files=[]), {path:sha}))

    def test_entry_omission_needs_a_named_new_delivery_and_a_recorded_tail(self):
        name = '出刊 资料/正式 书单.json'
        origin = dict(request='保存「'+name+'」。', initial_files={'书单.json':'missing'})
        files = {'desk.md':{'sha256':'b'*64}}
        row = dict(self.row, files={name:'a'*64}, independent_pass=True)
        self.assertTrue(episodes.missed_entry_path(origin, files, row))
        for missing in (dict(request=name), dict(initial_files={}), dict(initial_files={name:'missing'}),
                        dict(initial_files={'书单.json':'missing', name:'a'*64})):
            self.assertFalse(episodes.missed_entry_path(dict(origin, **missing), files, row))
        self.assertFalse(episodes.missed_entry_path(origin, None, row))
        self.assertFalse(episodes.missed_entry_path(origin, {name:{}}, row))
        self.assertFalse(episodes.missed_entry_path(origin, files, dict(row, independent_pass=None)))
        self.assertFalse(episodes.missed_entry_path(origin, files, dict(row, files={})))

    def test_supplement_requires_the_same_scope_and_both_native_returns(self):
        from tempfile import TemporaryDirectory
        from scripts import goal_host
        from scripts.goal_model_route import digest

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def worker(kind):
                result = {"agentId": "agent-" + kind}
                sha = digest(result)
                goal_host.save(root / f"review-return-{kind}.json",
                               dict(version=1, ticket=kind, result=result, return_sha256=sha))
                return dict(id=kind, agent_id=result["agentId"], call_id=kind, receipts=[sha],
                            run="run", project=str(root), session="owner", review_kind=kind,
                            review={"contract": "c", "artifact": "v1", "iteration": 1})

            a = worker("initial")
            b = worker("supplement")
            a["supplement_needed"] = dict(ticket="initial", return_sha256=a["receipts"][0], items=["q"])
            b["supplement"] = deepcopy(a["supplement_needed"])
            b["review_result"] = dict(supplements="initial", return_sha256=b["receipts"][0])
            self.assertTrue(episodes.settled_supplement(root, a, b))
            for change in (
                dict(review_kind="revision"), dict(review={}), dict(receipts=[]), dict(session="other"),
                dict(agent_id=a["agent_id"]), dict(stale_return="old"),
                dict(supplement=dict(b["supplement"], items=["different"])),
                dict(review_result=dict(b["review_result"], supplements="foreign")),
            ):
                self.assertFalse(episodes.settled_supplement(root, a, dict(b, **change)), change)
            path = root / "review-return-initial.json"
            saved = goal_host.load(path)
            goal_host.save(path, dict(saved, result={"agentId": "other"}))
            self.assertFalse(episodes.settled_supplement(root, a, b))
            path.unlink()
            self.assertFalse(episodes.settled_supplement(root, a, b))

    def test_retry_requires_same_operation_and_proved_terminal_refusal(self):
        a = dict(
            operation_id="op",
            node="review",
            host="cc-haha",
            requested_model="go/model",
            binding=dict(build="kernel", artifact_before="v1"),
            scope=dict(run="run", decision="v1"),
            native_receipt=dict(events="e1"),
            execution_status="unsupported",
        )
        b = dict(deepcopy(a), prior_dispatches=["a"], native_receipt=dict(events="e2"))

        def observed(old=a, **change):
            return list(episodes.route_losses({"a": old, "b": dict(b, **change)}))

        self.assertEqual(observed()[0]["defect"], "repeated-refusal")
        self.assertFalse(observed(requested_model="other/model"))
        self.assertFalse(observed(operation_id="new"))
        self.assertFalse(observed(native_receipt=dict(events="e1")))
        self.assertFalse(observed(old=dict(a, execution_status="transient")))
        self.assertFalse(observed(prior_dispatches=[]))


class Recovery(unittest.TestCase):
    def test_completed_service_errors_stay_diagnostic_and_keep_the_exact_model_prefix(self):
        from tempfile import TemporaryDirectory
        from devtools.autonomy import field

        route = dict(model="go/model", provider="local")
        frozen = dict(trial_route=route, model=route["model"])
        row = dict(LossEvidence.row, session="native", state="completed", trial_route=route)
        received = [dict(type="runtime_config_applied", providerId="local")]

        def failed(identifier, model="go/model"):
            text = json.dumps(dict(model=model, contents="PRIVATE"))
            body = dict(preview=text, bytes=len(text), sha256=field.sha(text.encode()), truncated=False)
            return dict(type="call", record=dict(
                sessionId="native", provider={"id": "local"}, model="go/model", id=identifier, status="error",
                request=dict(body=body), response=dict(status=429), durationMs=820,
                metadata=dict(phase="api_call_completed"),
            ))

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            trace = root / "home/.claude/cc-haha/traces/native.jsonl"
            trace.parent.mkdir(parents=True)

            def events(*calls, **change):
                trace.write_text("".join(json.dumps(r) + "\n" for r in calls))
                return list(field.completed_call_errors(root, dict(row, **change), frozen, received, "p"))

            timeout = failed("timeout")
            del timeout["record"]["response"]
            timeout["record"]["error"] = dict(name="TimeoutError")
            timeout["record"]["metadata"]["phase"] = "api_call_failed"
            items = events(failed("rate"), timeout)
            self.assertEqual([i["defect"] for i in items], ["request-429", "request-timeout"])
            self.assertNotIn("PRIVATE", json.dumps(items))
            self.assertTrue(all(i["kind"] == "service" and not i["replay"] for i in items))
            self.assertFalse(events(failed("wrong", "model")))
            self.assertFalse(events(timeout, state="native-error"))
            self.assertFalse(events(timeout, trial_route=dict(route, provider="foreign")))
            timeout["record"]["request"]["body"]["truncated"] = True
            self.assertFalse(events(timeout)[0]["consequence"]["verified_request"])
            timeout["record"]["request"]["body"]["sha256"] = "changed"
            self.assertFalse(events(timeout))

    def test_unanswered_requests_are_distinct_from_actual_responses(self):
        row = dict(LossEvidence.row, permission_requests=2, extra_interventions=0)
        events = [dict(type="permission_request", requestId=str(i)) for i in (1, 1, 2)]
        first = list(episodes.terminal_losses(row, "origin", events=events))
        self.assertEqual(len(first), 2)
        self.assertEqual(episodes.ledger(first)["independent_submissions"], {"permission-request": 1})
        with self.assertRaisesRegex(ValueError, "permission"):
            list(episodes.terminal_losses(row, "origin", events=[]))
        second = list(episodes.terminal_losses(dict(row, extra_interventions=1), "origin", events=events))
        self.assertEqual(second[-1]["defect"], "additional-input")

    def test_history_audit_has_no_development_dispatch(self):
        from devtools import self_improvement_trials as owner
        import tempfile
        from unittest.mock import patch

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(owner, "develop", side_effect=AssertionError("paid")),
        ):
            out = Path(tmp).resolve() / "audit"
            self.assertFalse(owner.audit(out, [])["dispatched"])
            self.assertEqual(json.loads((out / "episodes.json").read_bytes())["observations"], [])
            self.assertFalse((out / "development").exists())

    def test_refuse_premature_positive_claim_before_prompt_without_blocking_work_logs(self):
        import os
        import shlex
        import sys
        import tempfile
        from unittest.mock import patch
        from scripts import goal_host, goal_context

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            root = home / "project"
            root.mkdir()
            (home / "goal-loop-shell.json").write_text(
                json.dumps(dict(version=1, mode="mapped", project=str(root)))
            )
            command = shlex.join(
                [
                    sys.executable,
                    "-I",
                    str(Path(goal_context.__file__).resolve()),
                    "submit",
                    str(root),
                    "b" * 64,
                    "close",
                    "--input",
                    "-",
                ]
            )
            current = dict(request="task", review_transcript="active")
            resolver = goal_host.module

            def submit(exit_signal, **change):
                literal = command + " <<'EOF'\n" + json.dumps(dict(exit_signal=exit_signal)) + "\nEOF"
                payload = dict(tool_name="Bash", tool_input=dict(command=literal), transcript_path="active")
                return goal_host.mapped_shell_hint(root, current, dict(payload, **change))

            with (
                patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}),
                patch.object(
                    goal_host,
                    "module",
                    side_effect=lambda n: goal_context if n == "goal_context" else resolver(n),
                ),
                patch.object(goal_context, "show") as show,
            ):
                self.assertIsNone(submit("no"))
                self.assertIsNone(submit("yes", agent_id="worker"))
                show.assert_not_called()
                for step, status, instruction in [
                    ("resolve-original-request-evidence", "unverifiable", "evidence"),
                    ("repair-original-request", "failed", "Repair"),
                ]:
                    show.return_value = dict(
                        next=step, submissions=dict(close=dict(review=dict(coverage=dict(status=status)))),
                        execution_route=goal_feedback.decide(dict(original_review=dict(status=status))),
                    )
                    result = submit("yes")["hookSpecificOutput"]
                    self.assertEqual(result["permissionDecision"], "deny")
                    self.assertIn(instruction, result["permissionDecisionReason"])
                    show.return_value["next"] = "review-and-submit-close"
                    show.return_value["next_command"] = "obsolete-delivery"
                    self.assertEqual(submit("yes")["hookSpecificOutput"], result)
                    show.return_value.pop("execution_route")
                    stale = submit("yes")["hookSpecificOutput"]
                    self.assertEqual(stale["permissionDecision"], "deny")
                    self.assertNotIn("obsolete-delivery", stale["permissionDecisionReason"])
                show.return_value = dict(next="review-and-submit-close", submissions=dict(close={}))
                self.assertIsNone(submit("yes"))
