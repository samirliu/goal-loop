"""Isolated self-development on an approved experiment export or an owner-controlled live panel."""

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

from devtools import trial_route
from devtools.autonomy import episodes
from devtools.autonomy.engineering import Probe, consumed, create, develop, qualify
from devtools.autonomy.candidate import validate
from devtools.autonomy.continuous import sha
from devtools.autonomy.field import contract_incidents, history_episodes, registered_review_losses
from devtools.autonomy.hosts import ROOT
from devtools.self_cases.grade_wait import normalized
from devtools.autonomy.supervisor import fingerprint, read

OBJECTIVE = (
    "Continuously improve Goal Loop zero-intervention qualified deliveries on unfamiliar tasks and reduce "
    "time per qualified delivery. Select from reproduced failures, repair and independently verify. Preserve "
    "working behavior and authority. Work only in the designated isolated scope until stopped or out of resources."
)

GUARDS = (
    "tests.test_goal_commands.GoalCommands.test_ordinary_stop_requires_a_new_failed_close_in_the_current_turn",
    "tests.test_goal_commands.GoalCommands.test_pause_resume_same_session_preserves_budget_request_and_invalidates_old_map",
    "tests.test_goal_commands.GoalCommands.test_active_resume_preserves_owner_and_map",
    "tests.test_objective_execution.ObjectiveExecution.test_t24_only_current_controller_can_route",
)


def catalog(histories, *, losses=None):
    # These are observed opportunities to run regressions, not automatic claims
    # that every pending worker caused another native call.
    workers, freeze, empty, locked, copies, red = [], [], [], [], [], []
    silent = set()
    for history in dict.fromkeys(histories):
        if history.is_symlink() or not history.is_dir():
            raise ValueError("expected explicit history directories")
        stop = read(history / "stop.json") if (history / "stop.json").is_file() else None
        dispatches = {}
        for path in history.glob("driver/*/*-receipt.json"):
            row = read(path)
            if path.name != row["dispatch_id"] + "-receipt.json":
                raise ValueError("unbound dispatch")
            origin = path.with_name(row["dispatch_id"] + "-sending.json")
            intent = read(origin)
            if (losses is not None and intent.get("binding") == row.get("binding") and row.get("binding")
                    and intent["ticket"]["operation"] == row["operation_id"]
                    and intent["spec"]["model"] == row["requested_model"]):
                dispatches[row["dispatch_id"]] = row
            proof = row.get("native_receipt") or {}
            if (
                row.get("execution_status") == "completed"
                and proof.get("events")
                and proof.get("turn")
                and intent["ticket"]["operation"] == row["operation_id"]
            ):
                if stop is not None:
                    if (
                        not stop.get("conflict")
                        or stop.get("phase") != "delegated"
                        or stop.get("operation") != row["operation_id"]
                        or stop.get("ticket") != path.parent.name
                    ):
                        continue
                    experiment = read(history / "result.json")
                    if (
                        experiment.get("native_worker") is not True
                        or experiment["run"] != row["scope"]["run"]
                        or experiment.get("stop_conflicts") != 1
                        or row not in experiment["records"]
                    ):
                        continue
                workers.append((row["scope"]["run"], sha(origin.read_bytes() + path.read_bytes())))
        if losses is not None:
            losses.extend(episodes.route_losses(dispatches))
        result = history / "result.json"
        if not result.is_file():
            continue
        row = read(result)
        if not row.get("native_build_verified"):
            continue
        raw = history / "native-ws.jsonl"
        if not raw.is_file() or raw.is_symlink():
            continue
        content = raw.read_bytes()
        raw_sha = sha(content)
        events = [json.loads(line) for line in content.splitlines()]
        signals = [entry["event"] for entry in events if entry.get("direction") == "received"]
        key = (row["submission"], raw_sha)
        if losses is not None:
            losses.extend(history_episodes(history, row, events, raw_sha))
        for decision in registered_review_losses(history, row, signals):
            silent.add((row["submission"], sha((raw_sha + decision).encode())))
            if losses is not None:
                losses.append(episodes.loss(row, raw_sha, decision, "latency", "group-check", "silent-review",
                                            "verify", "failed-review-not-reported", replay="silent-review"))
        incidents = contract_incidents(history, row, signals, losses=losses)
        if "locked-output" in incidents:
            locked.append(key)
        if "ledger-copy" in incidents:
            copies.append(key)
        if "frozen-red-check" in incidents:
            red.append(key)
        if not row.get("permission_requests"):
            continue
        text = str([e.get("input") for e in signals if e["type"] == "permission_request"])
        if "frozen" in text and "unsatisfiable" in text:
            freeze.append(key)
        if "GOAL_CASES" in text or any(
            "GOAL_CASES all= failed=-" in str(e.get("content", ""))
            for e in signals
            if e["type"] == "tool_result"
        ):
            empty.append(key)
    cases = ROOT / "devtools/self_cases"
    source = ROOT / "scripts/goal_host.py"
    private = (
        (cases / "grade_wait.py")
        .read_text()
        .replace("__PARENT_SCOPE__", normalized(source))
        .replace("__PUBLIC_CHECK__", sha((cases / "check_wait.py").read_bytes()))
    )
    return [
        Probe(
            "latency",
            "A green group check must report an outstanding independent review",
            "group-check",
            "silent-review",
            "tests.test_desktop_delivery.DesktopDelivery.test_uncovered_request_uses_native_review_then_repairs_before_settlement",
            "'devtools/release_evidence.py' not found",
            tuple(sorted(silent)),
        ),
        Probe(
            "false-complete",
            "No approval of empty named controls",
            "initial-check",
            "empty-observation",
            "tests.test_context_submit.ContextEntry.test_empty_or_inconsistent_named_cases_cannot_freeze_a_false_pass",
            "'AC-1|BROKEN|' not found",
            tuple(empty),
        ),
        Probe(
            "delivery",
            "No immutable contradictory checker on new files",
            "stamp",
            "invalid-baseline",
            "tests.test_context_submit.ContextEntry.test_fresh_output_does_not_silently_freeze_a_contradictory_local_check",
            "0 == 0",
            tuple(freeze),
        ),
        Probe(
            "delivery",
            "A pending output must remain editable after approval",
            "stamp",
            "locked-output",
            "tests.test_context_submit.ContextEntry.test_draft_cannot_freeze_the_pending_program_as_its_own_instrument",
            "0 == 0",
            tuple(locked),
        ),
        Probe(
            "delivery",
            "Calibrate failing local checks on named fresh outputs before freezing",
            "stamp",
            "frozen-red-check",
            "tests.test_context_submit.ContextEntry.test_named_new_delivery_in_mixed_plan_still_requires_checker_calibration",
            "0 == 0",
            tuple(red),
        ),
        Probe(
            "false-complete",
            "Check actual project inputs and deliverables rather than ledger copies",
            "stamp",
            "ledger-copy",
            "tests.test_context_submit.ContextEntry.test_checker_looking_for_project_input_inside_ledger_stays_repairable",
            "0 == 0",
            tuple(copies),
        ),
        Probe(
            "intervention",
            "Avoid a redundant repair continuation while an external worker is pending",
            "Stop",
            "wait-conflict",
            "tests.test_goal_commands.GoalCommands.test_stop_must_wait_for_external_worker_without_native_child_identity",
            "WAIT_CONFLICT: ordinary Stop prompted a second repair",
            tuple(workers),
            "scripts/goal_host.py",
            "A repairable close triggers Stop while an external ticket has no native child ID. "
            "All definitions for this repair are in the project copies. The reserve function in the local "
            "scripts/goal_delegate.py creates the external row and check_wait.py supplies the lifecycle samples. "
            "Make the existing in-flight row predicate in ordinary_continuation recognize this pending work, "
            "including prepared external reservations. Preserve native semantics and allow real repair after settlement. "
            "Keep the change local to that one pure predicate. The rest of this large file must be unchanged.",
            cases / "check_wait.py",
            private,
            ("scripts/goal_delegate.py",),
            prerequisites=(
                "tests.test_worker_handoff.Handoff.test_only_one_live_action_then_idempotent_recovery",
            ),
        ),
    ]


def audit(out, histories):
    """Write a private diagnostic ledger and replay trusted controls without dispatching."""
    out = Path(out).resolve()
    if out.is_relative_to(ROOT) or any(out.is_relative_to(p.resolve()) for p in histories):
        raise ValueError("independent audit directory required")
    out.mkdir(mode=0o700, parents=True)
    entries = []
    probes = catalog(histories, losses=entries)
    ledger = episodes.ledger(entries)
    create(out / "episodes.json", ledger)
    qualify(probes, out, fingerprint(), set())
    return dict(status="audited", decisions=len(ledger["observations"]),
                independent_submissions=ledger["independent_submissions"], dispatched=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--model", default=trial_route.model(), help="pin one cc-haha model for every stage")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--history", type=Path, nargs="+")
    inputs.add_argument(
        "--panel", type=Path, help="trusted operator cases and graders for a live advisory trial"
    )
    parser.add_argument("--observations", type=Path, help="existing discovery runs named by the panel")
    parser.add_argument("--efficiency", action="store_true",
                        help="freeze time per qualified delivery and one ordinary action on ten or more pairs")
    parser.add_argument("--audit-only", action="store_true",
                        help="diagnose approved histories and replay existing controls without model calls")
    parser.add_argument("--prior-panel", type=Path, nargs="+", default=[],
                        help="retire protected pairs frozen in these previous experiment directories")
    bounds = parser.add_mutually_exclusive_group()
    bounds.add_argument("--max-changes", type=int, default=1, help="maximum different repairs for this panel")
    bounds.add_argument(
        "--until-idle",
        action="store_true",
        help="consume distinct, supported panel opportunities or stop on a decision requiring the owner",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        nargs="+",
        default=[],
        help="prior decision folders in this commission",
    )
    args = parser.parse_args()
    if args.audit_only:
        if (not args.history or args.observations or args.prior_panel or args.max_changes != 1
                or args.until_idle or args.efficiency or args.previous):
            parser.error("--audit-only requires histories without a development commission")
        print(json.dumps(audit(args.out, args.history)))
        raise SystemExit(0)
    if args.panel:
        if args.previous:
            parser.error("panel trials use the original work directory for recovery")
        from devtools.autonomy.improve import execute, UnresolvedCall, WaitingQuota

        try:
            # A supervising process must be able to parse one final status
            # even when a paid call stops before its terminal receipt.
            with redirect_stdout(sys.stderr):
                report = execute(
                    args.out,
                    args.panel,
                    OBJECTIVE,
                    args.model,
                    None if args.until_idle else args.max_changes,
                    args.observations.resolve() if args.observations else None,
                    prior=args.prior_panel,
                    efficiency=args.efficiency,
                )
        except (InterruptedError, UnresolvedCall) as error:
            if isinstance(error, InterruptedError):
                status = "stopped"
            elif isinstance(error, WaitingQuota):
                status = "waiting_quota"
            else:
                status = "pending-reconciliation"
            print(json.dumps(dict(status=status, reason=str(error), activated=False)))
            raise SystemExit(2)
        print(json.dumps(report))
        raise SystemExit(0)
    if args.observations or args.prior_panel or args.max_changes != 1 or args.until_idle or args.efficiency:
        parser.error("observations and change bounds require a panel")
    losses = []
    probes = catalog(args.history, losses=losses)
    decision = develop(args.out, OBJECTIVE, probes, closed=consumed(args.previous), guards=GUARDS,
                       model=args.model, episodes=episodes.ledger(losses))
    if decision and decision["qualified"]:
        verdict = validate(ROOT, args.out, args.out.with_name(args.out.name + "-validation"), GUARDS)
        print(json.dumps(verdict))
