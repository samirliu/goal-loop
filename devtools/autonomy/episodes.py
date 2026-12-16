"""Decision-level evidence from explicitly supplied, local experiment receipts.

Only normalized facts and content hashes leave the reader. No observations
authorize a change, stand in for a reproducer, or count as a new submission.
"""

import json
from pathlib import Path
import re
import shlex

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
        if not reply or not isinstance(args, dict) or sent.get(key) != (tool, args):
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
    for worker, binding in ((initial, request), (followup, result)):
        path = root / ("review-return-" + worker["id"] + ".json")
        if not path.is_file() or path.resolve() != path:
            return False
        raw = goal_host.load(path)
        if (
            raw["ticket"] != worker["id"]
            or raw["return_sha256"] != binding.get("return_sha256")
            or raw["return_sha256"] not in worker["receipts"]
            or digest(raw["result"]) != raw["return_sha256"]
            or goal_host.native_identity(raw["result"]) != worker["agent_id"]
        ):
            return False
    return True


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
    if not isinstance(texts, dict) or any(
        not goal_host.history.local_name(name) or not isinstance(item, dict)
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


def tool_losses(project, row, origin, calls):
    for key, (tool, args, output, error) in calls.items():
        if not error or not isinstance(output, str):
            continue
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


def collect(run, row, events, origin, *, initial=()):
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
        *tool_losses(project, row, origin, calls),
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
