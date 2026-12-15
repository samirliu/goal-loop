"""Use the host's selection, native work and contribution separately. Never infer a model name."""

import json
from pathlib import Path

from scripts.goal_model_route import digest
from .hosts import dispatch_evidence


def repeated_failure(observations, artifact, run, target):
    """Pin the specific failure on two measured attempts. A count or a retry is insufficient."""
    if len(observations) < 2 or not target or not artifact:
        return
    a, b = observations[-2:]
    if (
        not a.get("id")
        or not b.get("id")
        or a["id"] == b["id"]
        or b.get("trend") != "no-new-pass"
        or b.get("action") not in ("change-approach", "diagnose")
        or a.get("tool_use_id")
        and a.get("tool_use_id") == b.get("tool_use_id")
    ):
        return
    for row in (a, b):
        if (
            row.get("run") != run
            or row.get("artifact") != artifact
            or row.get("terminal")
            or row.get("measurement_issues")
            or row.get("external_pending")
            or row.get("pending_tool")
            or row.get("regressed_checks")
            or target not in row.get("open_checks", [])
            or not row.get("failing_cases", {}).get(target)
        ):
            return
    if any(
        not a.get(k) or a[k] != b.get(k)
        for k in ("controller", "contract", "checks", "observation", "failing_cases")
    ):
        return
    return dict(
        criterion=target,
        failed=b["failing_cases"][target],
        decisions=[a["id"], b["id"]],
        key=digest([run, artifact, b["contract"], target, b["observation"]]),
    )


def confirmed_gap(text, proof, available):
    """A completed diagnostic must cite a real failed item and an approved capability."""
    if not proof or not available:
        return
    try:
        row = json.loads(text)
    except (TypeError, ValueError):
        return
    if (
        isinstance(row, dict)
        and set(row) == {"criterion", "case", "missing_capability", "finding"}
        and row["criterion"] == proof["criterion"]
        and row["case"] in proof["failed"]
        and isinstance(row["missing_capability"], str)
        and row["missing_capability"] in available
        and isinstance(row["finding"], str)
        and row["finding"].strip()
    ):
        return row


def verify(spec, outcome, *, must_report=False):
    native = outcome.get("native") or {}
    if not all(native.get(key) for key in ("instance", "session", "turn", "events")):
        raise ValueError("missing native receipt")
    if outcome.get("status") != "completed":
        raise ValueError("incomplete native operation")
    observed = outcome.get("observed") or []
    if observed and set(observed) != {spec["model"]}:
        raise ValueError("reported model mismatch")
    if not dispatch_evidence(
        dict(
            native_receipt=native,
            host=spec["host"],
            requested_model=spec["model"],
            resolved_model=outcome.get("selected"),
            reroutes=outcome.get("reroutes"),
            reported_models=observed,
        ),
        must_report=must_report or spec["host"] == "cc-haha",
    ):
        raise ValueError("model attribution unavailable")
    return "reported" if observed else "selection-only"


def record(ticket, binding, plan, spec, outcome):
    reroutes = outcome.get("reroutes", [])
    return dict(
        schema_version=1,
        operation_id=ticket["operation"],
        dispatch_id=ticket["id"],
        scope=dict(
            run=ticket["run"], binding_id=ticket["owner"], decision=ticket["revision"], ticket=ticket["id"]
        ),
        binding=binding,
        node=plan["node"],
        reason=plan["reason"],
        profile=plan["profile"],
        host=spec["host"],
        requested_model=spec["model"],
        resolved_model=outcome.get("selected"),
        reported_models=outcome.get("observed") or None,
        execution_status=outcome.get("status"),
        rerouted_model=reroutes[-1]["toModel"] if reroutes else None,
        reroutes=reroutes,
        native_receipt=outcome.get("native"),
        token_usage=outcome.get("usage"),
        duration=outcome.get("duration"),
        result_sha=digest(outcome),
        contribution=None,
    )


def assignments(review):
    if review.get("coverage") or review.get("visual") or review.get("pending_checks"):
        raise ValueError("native coverage/visual review required")
    requirements = [r for r in review["requirements"] if r["status"] in ("missing", "stale", "invalid")]
    assigned = {}
    for req in requirements:
        key = req["criterion"].split()[1]
        assigned[key] = None
        assigned.update({key + "#" + side: file for side, file in req.get("calibration", {}).items()})
    if not assigned:
        raise ValueError("no missing judgment")
    return assigned


def judgments(quality, root, review, outcome, sources):
    """Validate the same judged ACs and paired witnesses used by the original bind path."""
    assigned = assignments(review)
    if outcome["writes"] or not sources or not set(sources).issubset(outcome["reads"]):
        raise ValueError("incomplete independent reading")
    if any(c[0] in ("Agent", "Task", "collabAgentToolCall", "mcpToolCall") for c in outcome["tools"]):
        raise ValueError("unapproved review participant")
    report = quality.review_report(dict(content=outcome["answer"]))
    if set(report) != {"verdicts"}:
        raise ValueError("expected a verdict-only response")
    rows = quality.judged_rows(Path(root), dict(judgments=assigned, criteria=[]), report["verdicts"])
    if any(r.get("artifact") and r["artifact"] not in sources for r in rows):
        raise ValueError("unread artifact in independent judgment")
    return rows


def review_lines(rows, review, ticket):
    lines = []
    for row in rows:
        observation = " ".join(row["observation"].split()).replace("|", "｜")
        text = "delegated-review: " + ticket + " " + observation
        if row["artifact"]:
            text += " artifact: " + row["artifact"] + " digest: " + row["sha256"]
        lines.append(
            "|".join([row["id"], row["verdict"], str(review["iteration"]), review["artifact"], "-", text])
        )
    return "\n".join(lines) + "\n"
