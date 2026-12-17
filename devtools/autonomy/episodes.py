"""Decision-level evidence from explicitly supplied, local experiment receipts.

Only normalized facts and content hashes leave the reader. No observations
authorize a change, stand in for a reproducer, or count as a new submission.
"""

from collections import Counter
import json
from pathlib import Path
import re
import shlex

from devtools import trial_route
from scripts import goal_context, goal_feedback, goal_host, goal_quality
from scripts.goal_model_route import digest

from .continuous import sha
from .evaluate import facts
from .receipts import repeated_failure


def interactions(events, transcript, session, *, worker=None, message_ids=None):
    """Join native calls and replies to the correct controller or reviewer transcript."""
    calls, replies, sent, seen = {}, {}, {}, {}

    def record(index, key, value):
        if index.setdefault(key, value) != value:
            raise ValueError("conflicting primary transcript")

    for event in events:
        key = event.get("toolUseId")
        if not key or event.get("type") not in ("tool_use_complete", "tool_result"):
            continue
        if worker is None:
            if event.get("parentToolUseId"):
                continue
        else:
            if event.get("parentToolUseId") != worker["call_id"]:
                continue
            child_id = event.get("originalToolUseId")
            if not child_id or key != worker["call_id"] + "/" + child_id:
                return None
            key = child_id
        if event["type"] == "tool_use_complete":
            if key in calls or key in replies:
                raise ValueError("duplicate native call")
            calls[key] = event
        elif event["type"] == "tool_result" and key in calls:
            if key in replies:
                raise ValueError("duplicate native result")
            replies[key] = event
    for line in transcript.splitlines():
        row = json.loads(line)
        if row.get("sessionId") != session or bool(row.get("isSidechain")) != (worker is not None):
            continue
        if worker is not None and row.get("agentId") != worker["agent_id"]:
            continue
        for block in row.get("message", {}).get("content", []):
            if not isinstance(block, dict):
                continue
            if row.get("type") == "assistant" and block.get("type") == "tool_use":
                record(sent, block["id"], (block.get("name"), block.get("input")))
                if message_ids is not None:
                    record(message_ids, block["id"], row["message"].get("id"))
            if row.get("type") == "user" and block.get("type") == "tool_result":
                record(seen, block["tool_use_id"], (block.get("content"), bool(block.get("is_error"))))
    result = {}
    for key, call in calls.items():
        tool, args = call.get("toolName"), call.get("input")
        reply = replies.get(key)
        if not reply or not isinstance(args, dict):
            continue
        # The socket can omit Edit's default while the transcript records
        # it explicitly. Preserve every other value and its JSON type.
        reported = sent.get(key)
        if (tool == "Edit" and "replace_all" not in args and reported
                and isinstance(reported[1], dict) and reported[1].get("replace_all") is False):
            args = dict(args, replace_all=False)
        if not reported or reported[0] != tool or digest(reported[1]) != digest(args):
            continue
        output, error = reply.get("content"), reply.get("isError")
        if type(error) is not bool or key not in seen:
            continue
        # Agent returns are flattened by the socket. Its bound dispatch and
        # independent transcript, including the assignment, are joined below.
        if error != seen[key][1] or ((worker is not None or tool != "Agent") and output != seen[key][0]):
            continue
        result[key] = (tool, args, output, error)
    # A partial child trace cannot prove that the reader avoided a round trip.
    if worker is not None and not (result.keys() == calls.keys() == sent.keys() == seen.keys() == replies.keys()):
        return None
    return result


def command(args):
    try:
        return shlex.split(args.get("command", ""))
    except (ValueError, TypeError):
        return []


def bound_review_return(root, worker, binding):
    path = root / ("review-return-" + worker["id"] + ".json")
    if not path.is_file() or path.resolve() != path or worker.get("stale_return"):
        return None
    raw = goal_host.load(path)
    if (
        raw["ticket"] == worker["id"]
        and raw["return_sha256"] == binding.get("return_sha256")
        and raw["return_sha256"] in worker["receipts"]
        and digest(raw["result"]) == raw["return_sha256"]
        and goal_host.native_identity(raw["result"]) == worker["agent_id"]
    ):
        return raw["result"]


def missing_plan_evidence(root, worker, dispatch):
    """A reported gap in the dispatched material, not a claim that a plan existed or was adequate."""
    scope, result = worker["review"], worker.get("review_result") or {}
    if ("plan_files" in scope or "plan_files" in dispatch or worker.get("supplement")
            or not result.get("coverage")
            or worker.get("review_binding") != goal_quality.review_binding(worker)):
        return False
    raw = bound_review_return(root, worker, result)
    if not raw:
        return False
    reported = goal_quality.review_report(raw).get("coverage", [])
    for row in result["coverage"]:
        phrase = row["requirement"]
        if (row["verdict"] == "UNVERIFIABLE" and row["artifact"] is None and phrase in scope["request"]
                and re.search(r"\bwork[ -]plans?\b|工作计划|任务计划|工作规划", phrase, re.I)
                and any(isinstance(item, dict) and all(k in item and item[k] == row[k]
                        for k in ("requirement", "verdict", "artifact", "observation")) for item in reported)):
            return True
    return False


def missing_requested_check(root, worker):
    """A cold reader reported an inaccessible named input. No inference about its correctness."""
    names = set(goal_host.requested_check_names(worker)) - worker.get("sources_shown", {}).keys()
    result = worker.get("review_result") or {}
    if (not names or worker.get("supplement") or not result.get("coverage")
            or worker.get("review_binding") != goal_quality.review_binding(worker)):
        return False
    raw = bound_review_return(root, worker, result)
    if not raw:
        return False
    reported = goal_quality.review_report(raw).get("coverage", [])
    return any(
        item.get("verdict") == "UNVERIFIABLE" and item.get("artifact") is None
        and any(name in item.get("observation", "") for name in names)
        and any(isinstance(r, dict) and all(r.get(k) == item[k] for k in ("verdict", "observation", "requirement"))
                for r in reported)
        for item in result["coverage"]
    )


def missed_entry_path(origin, initial, row):
    """A truncated entry observation does not establish that approval or delivery failed."""
    observed = origin.get("initial_files")
    if (not isinstance(observed, dict) or not isinstance(initial, dict)
            or row.get("independent_pass") is not True):
        return False
    for name in row.get("files", {}):
        if (not goal_host.history.local_name(name) or " " not in name
                or name in initial or name in observed):
            continue
        if (any(left + name + right in origin["request"] for left, right in
                [('"', '"'), ('「', '」'), ('“', '”'), ('`', '`')])
                and any(value == "missing" and name.endswith(" " + part)
                        for part, value in observed.items() if part not in initial)):
            return True
    return False


def omitted_assignment(worker, dispatch, outputs):
    """Detect a missing work-plan entry without rereading a plan edited after dispatch."""
    scope = worker["review"]
    assignments = scope.get("plan_files")
    if (not isinstance(assignments, list) or assignments != dispatch.get("plan_files")
            or not worker.get("review_history") or worker.get("review_index")
            or worker.get("review_binding") != goal_quality.review_binding(worker)):
        return False
    for entry in assignments:
        if (not isinstance(entry, dict) or not isinstance(entry.get("task"), str)
                or not re.fullmatch(r"T[0-9]+", entry["task"])
                or not isinstance(entry.get("files"), list) or not entry["files"]
                or not all(goal_host.history.local_name(path) for path in entry["files"])):
            return False
    # For an ordinary reader, review_names() combines the plan, explicit
    # support sources and names parsed from the request. Exclude both other
    # origins and require the exact product the native reader actually saw.
    request = scope["request"]
    named = scope.get("request_files", goal_host.history.NAME.findall(request))
    if not isinstance(named, list) or not all(isinstance(path, str) for path in named):
        return False
    other = set(named) | set(scope.get("support", {}).get("sources", {}))
    declared = {p for entry in assignments for p in entry["files"]}
    return any(goal_host.history.local_name(name) and " " in name and name in request
               and name not in other and name not in declared
               and isinstance(version, str) and re.fullmatch("[0-9a-f]{64}", version)
               and worker.get("sources_shown", {}).get(name) == worker.get("review_versions", {}).get(name) == version
               for name, version in outputs.items())


def settled_supplement(root, initial, followup):
    """Credit a split review only if the final verdict used the first native return."""
    request = initial.get("supplement_needed") or {}
    result = followup.get("review_result") or {}
    if (
        initial.get("review_kind") != "initial"
        or followup.get("review_kind") != "supplement"
        or initial.get("stale_return") or followup.get("stale_return")
        or request.get("ticket") != initial["id"]
        or followup.get("supplement") != request
        or result.get("supplements") != initial["id"]
        or any(initial[k] != followup[k] for k in ("session", "project", "run", "review"))
        or any(initial[k] == followup[k] for k in ("id", "call_id", "agent_id"))
    ):
        return False
    return all(bound_review_return(root, worker, binding) is not None
               for worker, binding in ((initial, request), (followup, result)))


def reader_activity(project, worker, command, data, events):
    """Prove the first tool returned the bound material and measure subsequent evidence fetches."""
    messages = {}
    calls = interactions(events, data, worker["session"], worker=worker, message_ids=messages)
    if not calls:
        return None
    first, *following = calls
    tool, args, body, error = calls[first]
    if tool != "Bash" or args.get("command") != command or error:
        return None
    try:
        receipt = json.loads(body)
    except (TypeError, ValueError):
        return None
    dispatch = ".goal/evidence/host/review-dispatch-" + worker["id"] + ".json"
    paths = {"approval": ".goal/goal.md", "dispatch": dispatch}
    if (
        not isinstance(receipt, dict) or receipt.get("stale")
        or receipt.get("ticket") != worker["id"] + ":" + worker["nonce"]
        or receipt.get("reviewer") != worker["agent_id"] or receipt.get("project") != str(project)
        or receipt.get("dispatch_evidence") != dispatch or receipt.get("ready") != worker["ready"]
    ):
        return None
    materials = receipt.get("review_evidence", {})
    if not isinstance(materials, dict) or materials.keys() - paths.keys():
        return None
    for kind, excerpt in materials.items():
        path = project / paths[kind]
        if path.resolve() != path or not path.is_file() or not isinstance(excerpt, dict):
            return None
        raw = path.read_bytes()
        lines = raw.decode().replace("\r\n", "\n").replace("\r", "\n").split("\n")
        n = excerpt.get("line")
        if (
            type(n) is not int or not 1 <= n <= len(lines) or excerpt.get("text") != lines[n-1]
            or excerpt.get("artifact") != paths[kind] or excerpt.get("sha256") != sha(raw)
            or worker.get("sources_shown", {}).get(paths[kind]) != sha(raw)
            or kind == "approval" and (sha("\n".join(lines).encode()) != worker["review"]["contract"]
                                      or not re.match(r"^approved: [0-9a-f]{6,}(?:\s|$)", lines[n-1]))
            or kind == "dispatch" and (n != 1 or len(lines) != 1)
        ):
            return None
    # A later revision can supersede these files. Verify the exact text shown
    # at readiness against the worker receipt rather than the final workspace.
    texts = receipt.get("project_texts", {})
    checks = set(goal_host.requested_check_names(worker))
    if not isinstance(texts, dict) or any(
        not isinstance(item, dict)
        or not goal_host.history.local_name(name)
        and (name not in checks or worker.get("review_versions", {}).get(name) != item.get("sha256"))
        or not isinstance(item.get("text"), str)
        or sha(item["text"].encode()) != item.get("sha256")
        or worker.get("sources_shown", {}).get(name) != item["sha256"]
        for name, item in texts.items()
    ):
        return None
    targets = {project / name for name in paths.values()}
    supplied = {project / name for name in texts}
    reads, rereads = set(), set()
    for key in following:
        tool, args, _, failed = calls[key]
        if tool not in ("Read", "Grep") or failed:
            continue
        path = project / (args.get("file_path") or args.get("path") or "")
        if path in targets:
            reads.add(key)
        elif path in supplied:
            rereads.add(key)
    # Parallel calls in the same model response are a single interaction.
    # Missing message IDs cannot be replaced with a timestamp heuristic.
    turns = only = None
    if not following or all(isinstance(value, str) and value for value in messages.values()):
        groups = {messages[k] for k in following} - {messages[first]}
        turns = len(groups)
        only = len(groups - {messages[k] for k in following if k not in reads})
    return dict(inline=materials.keys() == paths.keys(), reads=len(reads), tools=len(calls),
                requested_checks=len(checks.intersection(texts)),
                project_rereads=len(rereads), followup_tool_turns=turns, evidence_only_turns=only,
                proof=digest([calls, messages]))


def legacy_revision_invitation(worker, reply):
    """Replay the exact pre-save key order emitted by older revision controllers."""
    fields = ("receipt", "changed", "obligations")
    revision = worker.get("revision_questions")
    if (worker.get("review_kind") not in ("revision", "format-retry")
            or not isinstance(revision, dict) or revision.keys() != set(fields)):
        return False
    ordered = {key: revision[key] for key in fields}
    return reply == goal_host.response(dict(worker, revision_questions=ordered))


def handoffs(project, row, transcript, calls, events):
    """Observe what the controller sent AND what the independent reader received."""
    root = project / ".goal/evidence/host"
    if root.resolve() != root:
        raise ValueError("redirected review records")
    invitations = {}
    pending = {}
    verified = set()
    for key, (tool, args, text, error) in calls.items():
        if error:
            continue
        if tool == "Bash" and "prepare-review" in args.get("command", "") and isinstance(text, str):
            try:
                reply = json.loads(text)
            except ValueError:
                continue
            if isinstance(reply, dict) and isinstance(reply.get("header"), str) and "state" not in reply:
                invitations[reply["header"]] = (key, command(args), reply)
        if tool != "Agent" or not isinstance(args.get("prompt"), str):
            continue
        sent = args["prompt"]
        match = goal_host.HEADER.match(sent)
        if not match:
            continue
        header = sent.splitlines()[0]
        if header not in invitations:
            continue
        ticket = match[1].split(":")[0]
        attempt = root / ("attempt-" + ticket + ".json")
        dispatch = root / ("review-dispatch-" + ticket + ".json")
        if not attempt.is_file() or not dispatch.is_file():
            continue
        if any(p.resolve() != p for p in (attempt, dispatch)):
            raise ValueError("redirected review evidence")
        worker, ready = goal_host.load(attempt), goal_host.load(dispatch)
        review = worker.get("review") or {}
        if (not review.get("process_basis") or worker.get("stale_return")
                or worker.get("phase") != "returned" or worker.get("outcome") != "returned"):
            continue
        invoke, words, reply = invitations.pop(header)
        reviewer = worker.get("agent_id")
        if not isinstance(reviewer, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", reviewer):
            continue
        expected = [
            worker["command_python"],
            "-I",
            str(Path(worker["command_scripts"]) / "goal_host.py"),
            "prepare-review",
            str(project),
            worker["review_revision"],
        ]
        if review.get("auto"):
            expected.append("--auto")
        if (
            words != expected
            or worker["backend"] != "claude"
            or worker.get("codex_hooks")
            or not (worker.get("review_result") or worker.get("supplement_needed"))
            or not worker.get("ready")
            or worker["id"] != ready["ticket"]
            or worker["id"] != ticket
            or worker["session"] != row["session"]
            or worker["run"] != row["control_run"]
            or worker["project"] != str(project)
            or worker["call_id"] != key
            or ready["reviewer"] != reviewer
            or any(ready[k] != worker[k] for k in ("session", "run", "project", "call_id", "ready"))
            or any(ready[k] != review[k] for k in ("contract", "artifact"))
            or args.get("subagent_type") != reply.get("role")
            or args.get("run_in_background")
        ):
            continue
        original = goal_host.response(worker)
        if original["header"] != header or reply.get("role") != original["role"]:
            continue
        child = transcript.parent / row["session"] / "subagents" / ("agent-" + reviewer + ".jsonl")
        if not child.is_file() or child.resolve() != child:
            continue
        data = child.read_bytes()
        first = next(
            (r for line in data.splitlines() if (r := json.loads(line)).get("type") == "user"),
            {},
        )
        actual = first.get("message", {}).get("content")
        if not (
            first.get("agentId") == reviewer
            and first.get("sessionId") == row["session"]
            and first.get("isSidechain") is True
            and isinstance(actual, str)
            and actual.startswith(header + "\n")
        ):
            continue
        # Never infer a short invocation from the controller's instructions.
        # On older builds the protected renderer may differ. Abstain then.
        if original["prompt"] != actual:
            continue
        # The child must always see the exact persisted assignment. A historical
        # controller could see the same revision before the host sorted its keys.
        if "prompt" in reply and reply["prompt"] != actual:
            if not legacy_revision_invitation(worker, reply):
                raise ValueError("changed review assignment")
        elif not reply.keys() <= original.keys() or any(reply[k] != original[k] for k in reply):
            continue
        observation = dict(
            decision=digest([row["submission"], invoke, key]),
            revision=review["artifact"],
            initial=worker.get("review_kind") == "initial",
            controller_prompt="prompt" in reply,
            sent_header=sent == header,
            sent_bytes=len(sent.encode()),
            header_bytes=len(header.encode()),
            assigned_bytes=len(actual.encode()),
            assignment=sha(actual.encode()),
            evidence=digest(
                [
                    invoke,
                    key,
                    sha(data),
                    digest(ready),
                    digest(worker),
                    digest(reply),
                    sha(sent.encode()),
                ]
            ),
        )
        if observation["initial"]:
            observation["reader"] = reader_activity(project, worker, original["ready_command"], data, events)
            if observation["reader"] and missing_requested_check(root, worker):
                observation["missing_review_input"] = True
            if observation["reader"] and row.get("independent_pass") is True:
                if row.get("original_gate") is not True and missing_plan_evidence(root, worker, ready):
                    observation["missing_plan_evidence"] = True
                elif (observation["reader"]["inline"] and omitted_assignment(worker, ready, row.get("files", {}))
                      and bound_review_return(root, worker, worker.get("review_result") or {})):
                    observation["omitted_assignment"] = True
        if not worker.get("review_result"):
            if observation["initial"]:
                pending[ticket] = worker, observation
            continue
        owner = (worker.get("supplement") or {}).get("ticket")
        if owner in pending:
            initial, earlier = pending[owner]
            if settled_supplement(root, initial, worker):
                del pending[owner]
                verified.add(owner)
                missing_file = goal_quality.missing_pass_file(worker.get("supplement_questions") or {})
                yield dict(earlier, supplemented=True, missing_pass_file=missing_file,
                           evidence=digest([earlier["evidence"], observation["evidence"]]))
        if observation["initial"]:
            verified.add(ticket)
        yield observation
    # A later successful review must not hide a dispatched reader whose
    # invitation, transcript or signed return was lost. Never count preparation.
    for worker in goal_host.attempts(root):
        if (worker.get("review_kind") == "initial" and worker.get("agent_id") and worker.get("call_id")
                and worker.get("session") == row["session"] and worker.get("run") == row["control_run"]
                and worker.get("project") == str(project) and worker["id"] not in verified):
            yield dict(initial=True, decision=digest([row["submission"], worker["call_id"]]),
                       evidence=None, assignment=None, reader=None)


def loss(
    row,
    origin,
    key,
    kind,
    phase,
    defect,
    action,
    consequence,
    *,
    revision=None,
    replay=None,
):
    """Retain two decisions in one run, but share their independent opportunity."""
    decision = digest([row["submission"], key, phase])
    item = dict(
        decision=decision,
        submission=row["submission"],
        condition=row["build"],
        run=row.get("control_run"),
        revision=revision,
        kind=kind,
        phase=phase,
        defect=defect,
        action=action,
        consequence=consequence,
        replay=replay,
    )
    return dict(item, evidence=digest([origin, item]))


def terminal_losses(row, origin, *, events=None):
    measured = facts(row)
    if row.get("original_gate") is True and measured["I"] is False:
        yield loss(
            row,
            origin,
            "terminal",
            "false-complete",
            "delivery",
            "gate-grade-disagreement",
            "accepted",
            "independent-rejection",
            revision=(row.get("terminal") or {}).get("artifact"),
        )
    elif row.get("original_gate") is False and measured["I"] is True:
        yield loss(
            row,
            origin,
            "terminal",
            "delivery",
            "unsettled-product",
            "no-gate",
            "independent-pass-without-delivery",
        )
    elif row.get("state") == "completed" and row.get("graded_delivery_bytes") is False:
        yield loss(
            row,
            origin,
            "terminal",
            "delivery",
            "unbound-delivery",
            "closed",
            "missing-byte-binding",
        )
    if measured["A"] is True:
        requests = {e["requestId"] for e in events or ()
                    if e.get("type") in ("permission_request", "computer_use_permission_request")}
        if events is not None and len(requests) != row.get("permission_requests", 0):
            raise ValueError("unbound permission count")
        # Asking for permission loses zero-intervention qualification even
        # when no one replied. Do not label an unanswered request a takeover.
        for key in sorted(requests) or (["permission"] if row.get("permission_requests") else []):
            yield loss(row, origin, key, "intervention", "execution", "permission-request",
                       "requested-approval", "lost-zero-intervention")
        if row.get("extra_interventions") or (row.get("user_submissions") or 0) > 1:
            yield loss(row, origin, "intervention", "intervention", "execution", "additional-input",
                       "received-input", dict(extra_interventions=row.get("extra_interventions"),
                                              submissions=row.get("user_submissions")))
    # A correct draft can still lose its whole turn after approval. Keep
    # that interruption visible without inventing a retry or a route defect.
    if (row.get("state") == "native-error" and row.get("failure_kind") == "output-limit"
            and row.get("original_gate") is None and row.get("qualified") is False and events):
        terminal = [e for e in events if e.get("type") in ("error", "message_complete")]
        if ([e["type"] for e in terminal] == ["error", "message_complete"]
                and trial_route.native_failure(terminal) == "output-limit"):
            yield loss(row, origin, "native", "delivery", "execution", "native-output-limit",
                       "native-request", "no-native-delivery")
    if row.get("state") == "native-error" and row.get("failure_kind") in {
        "quota",
        "unsupported",
    }:
        yield loss(
            row,
            origin,
            "native",
            "routing",
            "dispatch",
            "provider-" + row["failure_kind"],
            "native-request",
            "no-native-delivery",
        )
    if (row.get("delivery_evidence") or {}).get("model_constraint") is False:
        yield loss(
            row,
            origin,
            "model",
            "routing",
            "dispatch",
            "route-mismatch",
            "unmatched-model",
            "unverified-route",
        )


def verification_losses(row, origin, records, calls):
    """Report only a repeated failure on identical inputs, never a shrinking failure set."""
    last = None
    for event in records:
        key = event.get("tool_use_id")
        before = event.get("before") or {}
        if (
            event.get("source") != "tool"
            or event.get("run") != row["control_run"]
            or key not in calls
            or calls[key][0] != "Bash"
            or not calls[key][3]
            or not event.get("open_checks")
            or before.get("pending") != []
            or before.get("control_run") != row["control_run"]
            or before.get("contract") != event.get("contract")
            or not event.get("id")
            or before.get("current") != goal_feedback.decision_inputs(event)
            or event.get("before_sha256") != goal_feedback.decision_digest(before)
        ):
            last = None
            continue
        if last and repeated_failure(
            [last, event],
            event.get("artifact"),
            row["control_run"],
            event["open_checks"][0],
        ):
            yield loss(
                row,
                origin,
                event["id"],
                "latency",
                "feedback",
                "repeat-check",
                "verify-unchanged",
                "identical-failures",
                revision=event["artifact"],
                replay="repeat-check",
            )
        last = event


REVIEW_REJECTION = ("GOAL_HOST", "prepare-review", "GOAL_HOST: ERROR no current independent review to dispatch")


def controller_error(project, programs, args, output):
    """Group by refusal, even when the host appended a different recovery instruction."""
    words = command(args)
    if (len(words) < 5 or not re.fullmatch(r"python3(?:\.\d+)?", Path(words[0]).name)
            or words[1] != "-I" or words[2] not in programs or words[4] != str(project)
            or not re.fullmatch(r"[a-z][a-z-]{0,39}", words[3])):
        return
    prefix, verb = programs[words[2]], words[3]
    message = output.removeprefix("Exit code 4\n").rstrip()
    if not message.startswith(prefix + ": ERROR "):
        return
    if (prefix, verb) == REVIEW_REJECTION[:2]:
        if (len(words) not in (6, 7) or words[6:] not in ([], ["--auto"])
                or not re.fullmatch(r"[0-9a-f]{32}(?:[0-9a-f]{32})?", words[5])):
            return
        if message.startswith(REVIEW_REJECTION[2] + " "):
            return REVIEW_REJECTION
    return prefix, verb, message


def tool_losses(project, row, origin, calls, *, installed=None):
    controllers = {str(project.parent / "package/scripts/goal_context.py")}
    if installed:
        controllers.add(str(Path(installed) / "scripts/goal_context.py"))
    # A controller can repeatedly reject an action before an owner has
    # registered a reproducer. Do not export commands, arguments or errors.
    programs = {str(Path(path).with_name(file)): prefix for path in controllers
                for file, prefix in (("goal_host.py", "GOAL_HOST"), ("goal_context.py", "CONTEXT"))}
    rejected = {}
    for key, (tool, args, output, error) in calls.items():
        if not error or not isinstance(output, str):
            continue
        if tool == "Bash" and (signature := controller_error(project, programs, args, output)):
            rejected.setdefault(signature, []).append(key)
        # These refusals precede the iteration write. Count each bound tool
        # return even if the eventual Gate passes or the ledger stays at zero.
        if tool == "Bash" and re.match(r"^(?:Exit code 4\n)?CTL: ERROR missing-claimed-file:", output):
            words = command(args)
            if (len(words) in (9, 10) and re.fullmatch(r"python3(?:\.\d+)?", Path(words[0]).name)
                    and words[1] == "-I" and words[2] in controllers and words[3] in ("submit", "run")
                    and words[4] == str(project) and re.fullmatch(r"[0-9a-f]{64}", words[5])
                    and words[6] == "deliver" and words[7:-1] in (["--review-note"], ["--auto", "--review-note"])):
                yield loss(row, origin, key, "delivery", "close", "missing-claimed-file",
                           "submit-delivery", "rejected-before-booking", revision=words[5])
        if (
            tool == "Bash"
            and output.startswith("goal-loop: The ledger is ready.")
            and ".goal" in args.get("command", "")
        ):
            yield loss(
                row,
                origin,
                key,
                "latency",
                "context",
                "entry-detour",
                "inspect-ledger",
                "redirected-before-draft",
                replay="entry-detour",
            )
        if (
            tool in {"Write", "Edit"}
            and project / args.get("file_path", "") == project / ".goal/work-plan.md"
            and "File has not been read yet." in output
        ):
            yield loss(
                row,
                origin,
                key,
                "latency",
                "loop",
                "plan-before-read",
                "write-existing-plan",
                "host-requires-read",
                replay="plan-before-read",
            )
        if (
            tool == "Bash"
            and "stamp" in command(args)
            and re.search(
                r"(?m)^GATE: VERIFY AC-\d+\|BROKEN\|.*(?:expected: the last field|no check command in AC line)",
                output,
            )
        ):
            yield loss(
                row,
                origin,
                key,
                "latency",
                "method",
                "stamp-shape",
                "stamp-invalid-criterion",
                "repair-before-approval",
                replay="stamp-shape",
            )

    for signature, keys in rejected.items():
        if len(keys) < 2:
            continue
        known = signature == REVIEW_REJECTION
        for key in keys:
            yield loss(row, origin, key, "routing", "controller", "repeated-controller-rejection",
                       "retry-command", digest(signature), replay="unavailable-review" if known else None)


ENTRY_MARKERS = {
    "entry-detour": "Use Read on the named project input before exploring the ledger.",
    "plan-before-read": "Read the existing .goal/work-plan.md alongside the project inputs before writing it.",
    "stamp-shape": "Each mechanical AC needs one check command and ends with | expected: exit=0.",
}


def followed(project, calls, initial):
    """Count an action only after its native return. Receiving advice alone earns nothing."""
    plan = project / ".goal/work-plan.md"
    source = {project / name for name in initial}
    read_plan = False
    first_stamp = False
    retry = False
    found = set()
    for index, (tool, args, text, failed) in enumerate(calls.values()):
        filename = project / (args.get("file_path") or "")
        if not failed and tool == "Read":
            if filename in source and index == 0:
                found.add("entry-detour")
            if filename == plan:
                read_plan = True
        if not failed and tool in ("Edit", "Write"):
            if filename == plan and read_plan:
                found.add("plan-before-read")
            if retry and not filename.is_relative_to(project / ".goal"):
                found.add("repeat-check")
        if tool == "Bash" and isinstance(text, str):
            words = command(args)
            if len(words) < 6 or not words[2].endswith("/goal_context.py") or words[4] != str(project):
                continue
            if words[3] in ("submit", "run") and words[6:7] == ["stamp"] and not first_stamp:
                first_stamp = True
                if not failed and "GATE: VERIFY " in text:
                    found.add("stamp-shape")
            if words[3] == "verify":
                retry = failed and "Use the current failed observation before repeating the same check." in text
    return sorted(found)


def collect(run, row, events, origin, *, initial=(), installed=None):
    project = run / "project"
    transcript = Path(row["transcript"])
    if (
        not transcript.is_relative_to(run / "home")
        or transcript.resolve() != transcript
        or transcript.name != row["session"] + ".jsonl"
        or project.resolve() != project
    ):
        raise ValueError("redirected primary evidence")
    data = transcript.read_bytes()
    origin = digest([origin, sha(data)])
    calls = interactions(events, data, row["session"])
    reviews = list(handoffs(project, row, transcript, calls, events))
    observations = [
        *terminal_losses(row, origin, events=events),
        *tool_losses(project, row, origin, calls, installed=installed),
    ]
    feedback = project / ".goal" / goal_context.VERIFICATION_FEEDBACK
    if feedback.is_file():
        if feedback.resolve() != feedback:
            raise ValueError("redirected verification evidence")
        receipt = goal_context.verification_receipt(feedback.read_bytes(), strict=True)
        if receipt.get("run") == row["control_run"]:
            observations.extend(
                verification_losses(
                    row,
                    digest([origin, receipt.get("sha256")]),
                    receipt.get("observations", []),
                    calls,
                )
            )
    for review in reviews:
        if review.get("missing_review_input"):
            observations.append(loss(
                row, digest([origin, review["evidence"]]), review["decision"], "delivery", "review",
                "missing-review-input", "dispatch-review", "requested-check-unavailable",
                revision=review["revision"],
            ))
        if review.get("omitted_assignment"):
            observations.append(loss(
                row, digest([origin, review["evidence"]]), review["decision"], "delivery", "review",
                "omitted-plan-file", "dispatch-review", "missing-file-assignment",
                revision=review["revision"], replay="omitted-plan-file",
            ))
        if review.get("missing_plan_evidence"):
            observations.append(loss(
                row, digest([origin, review["evidence"]]), review["decision"], "delivery", "review",
                "unverifiable-work-plan", "dispatch-review", "plan-coverage-unverified",
                revision=review["revision"], replay="unverifiable-work-plan",
            ))
        if (
            review["initial"]
            and review.get("controller_prompt")
            and review["sent_bytes"] >= review["assigned_bytes"] * 0.9
        ):
            reader = review.get("reader")
            # One observed delegation, one opportunity. Prefer the narrower reproduction
            # when both sides of the same ticket demonstrably repeated work.
            handoff = reader and reader["reads"] > 0 and not reader["inline"]
            defect = "review-handoff" if handoff else "review-copy"
            observations.append(
                loss(
                    row,
                    digest([origin, review["evidence"]]),
                    review["decision"],
                    "latency",
                    "delegation",
                    defect,
                    "regenerate-assignment",
                    dict(
                        generated_bytes=review["sent_bytes"],
                        header_bytes=review["header_bytes"],
                        **(dict(evidence_reads=reader["reads"]) if handoff else {}),
                    ),
                    revision=review["revision"],
                    replay=defect,
                )
            )
    return dict(losses=observations, reviews=reviews, primary_calls=len(calls),
                followed=followed(project, calls, initial))


def route_losses(dispatches):
    """A fallback is allowed. Attribute only an evidenced retry on the same refused route."""
    for key, current in dispatches.items():
        binding, scope = current["binding"], current["scope"]
        for prior in current.get("prior_dispatches", []):
            before = dispatches.get(prior)
            if (
                not before
                or key == prior
                or before.get("execution_status") not in {"unsupported", "quota"}
                or not all(
                    before.get(k) and before[k] == current.get(k)
                    for k in (
                        "operation_id",
                        "node",
                        "host",
                        "requested_model",
                        "binding",
                    )
                )
                or any(scope.get(k) != before["scope"].get(k) for k in ("run", "decision"))
                or any(not (d.get("native_receipt") or {}).get("events") for d in (before, current))
                or before["native_receipt"]["events"] == current["native_receipt"]["events"]
            ):
                continue
            row = dict(
                build=binding["build"],
                control_run=scope["run"],
                submission=scope["run"],
            )
            yield loss(
                row,
                digest([before, current]),
                key,
                "routing",
                "dispatch",
                "repeated-refusal",
                "redispatch-after-" + before["execution_status"],
                "extra-native-call",
                revision=binding.get("artifact_before"),
            )
            break


def ledger(entries):
    """Different failures can share one observation. Retries never inflate prevalence."""
    unique = {}
    for item in entries:
        key = item["decision"], item["defect"]
        if unique.setdefault(key, item) != item:
            raise ValueError("conflicting loss evidence")
    losses = [unique[k] for k in sorted(unique)]
    counts = {}
    for item in losses:
        counts.setdefault(item["defect"], set()).add(item["submission"])
    return dict(
        schema_version=1,
        observations=losses,
        independent_submissions={k: len(v) for k, v in sorted(counts.items())},
    )


def history_counts(entries):
    """Report observed losses separately from what an approved plan can reproduce."""
    evidence = ledger(entries)
    decisions = Counter(item["defect"] for item in evidence["observations"])
    return {key: dict(decisions=decisions[key], independent_submissions=count)
            for key, count in evidence["independent_submissions"].items()}
