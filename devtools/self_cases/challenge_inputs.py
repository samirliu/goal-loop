"""Exercise the supplied inputs without access to expected answers or a historical run."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from scripts import goal_context, goal_evidence, goal_host, goal_quality, goal_review_history


def draft(root, state, subject, sibling, reverse, red):
    target = "totals.json"
    run = "f" * 32
    host = state / "evidence/host"
    host.mkdir(parents=True)
    goal_host.save(host / "session-input.json", dict(
        version=1, active=True, project=str(root), session="input", backend="claude", run=run,
        request="Update totals.json and a note."))
    initial = {target: "missing" if subject == "new" else "c" * 64}
    (root / target).write_text("42")
    if sibling != "none":
        initial["note.txt"] = "missing" if sibling == "pending" else "b" * 64
        if sibling == "existing":
            (root / "note.txt").write_text("current")
    goal_host.save(goal_review_history.record_path(root, run), dict(version=1, initial_files=initial))
    names = list(initial)
    if reverse:
        names.reverse()
    (state / "work-plan.md").write_text("- [ ] T1 source | owner=controller | files=" + ",".join(names) + "\n")
    start = " | initial: fail" if red else ""
    ac = "- AC-1 | Check totals.json" + start + " | check: `python3 .goal/checks/a.py` | expected: exit=0"
    try:
        goal_context.check_new_output_baseline(root, state, [ac], "GATE: VERIFY AC-1|FAIL|wrong total")
    except ValueError as exc:
        if "PENDING" in str(exc) and "AC-1" in str(exc):
            return "pending"
        raise
    return "allow"


def review_recovery(root, step, status, flag):
    """Exercise the actual refusal on the owner's map, without scheduling a worker."""
    review = dict(coverage=dict(status=status))
    view = dict(next=step, submissions=dict(close=dict(review=review)), paused=flag=="paused",
                expired=flag=="expired", iteration_budget=dict(exhausted=flag=="exhausted"),
                execution_route=dict(action="wait" if flag=="waiting" else "repair"))
    if flag in ("delegate_command", "collect_command"):
        view.update({flag: "private worker instruction"}, execution_route=dict(action="wait"))
    if flag == "mismatched":
        review["coverage"]["status"] = "pending"
        view["next_command"] = "unrelated command"
    context = goal_host.module("goal_context")
    modules = goal_host.module
    with (patch.object(goal_host, "locked") as lock, patch.object(goal_host, "limits", return_value=(0,0,None)),
          patch.object(goal_host, "active", return_value=dict(backend="claude")),
          patch.object(goal_host, "module", side_effect=lambda n: context if n=="goal_context" else modules(n)),
          patch.object(context, "show", return_value=view)):
        lock.return_value.__enter__.return_value = (root, root / ".goal")
        try:
            goal_host.find_or_prepare_review(root, "1"*64, False)
        except ValueError as exc:
            message = str(exc)
            base = "no current independent review to dispatch"
            if message == base:
                return "denied"
            if message.startswith(base) and not any(x in message for x in ("prepare-review","submit ")):
                if "Repair the cited defect" in message:
                    return "repair"
                if "collect the missing original evidence" in message:
                    return "evidence"
    return "invalid"


def measure(interface, inputs):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / ".goal"
        state.mkdir()
        if interface == "review-recovery":
            return review_recovery(root, **inputs)
        if interface == "entry":
            return sorted(goal_review_history.entry(root, inputs["request"])["initial_files"])
        if interface == "assignments":
            name = root / inputs["product"]
            name.parent.mkdir(exist_ok=True)
            name.write_text("done")
            (state / "work-plan.md").write_text("- [ ] T3 publish | files=" + ",".join(inputs["files"]) + "\n")
            request = "Review work plan" if inputs["requested"] else "Review output"
            return goal_quality.requested_plan_files(root, request)
        if interface == "draft":
            return draft(root, state, **inputs)
        if interface == "advice":
            name = inputs["name"]
            return goal_evidence.options(root, "Process " + name, {name: "a" * 64})["channel"]
        raise ValueError("unknown interface")


if __name__ == "__main__":
    result = []
    for row in json.loads(sys.argv[1]):
        try:
            result.append(measure(**row))
        except Exception as exc:
            result.append({"error": type(exc).__name__})
    print(json.dumps(result, ensure_ascii=True))
