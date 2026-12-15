"""Offline decision checks for the isolated store. No candidate executes here."""

from scripts.goal_model_route import digest

from .evaluate import decide
from .hosts import dispatch_evidence
from .versions import verify


def assessment(plan, before, after, parent, child, proofs):
    """Compare immutable manifests and protected records without an activation lookup."""
    if digest({k: v for k, v in plan.items() if k != "sha"}) != plan["sha"]:
        raise ValueError("changed evaluation plan")
    routing = plan["kind"] == "routing"
    if routing:
        same = ("engine_sha", "adapter_sha", "package_sha")
    else:
        same = ("route_sha",)
    if any(parent.get(key) != child.get(key) for key in same):
        raise ValueError("mixed intervention")
    required = {"E0", "E1", "E2", "development_gate", "independent", "isolation", "trust"}
    if plan.get("shared", True):
        required.add("E3")
    missing = any(proofs.get(k) is not True for k in required)
    seen = set()
    for rows, package in ((before, parent), (after, child)):
        for row in rows.values():
            host = row.get("host")
            expected = dict(
                build=package["package_sha"].get(host),
                engine_sha=package.get("engine_sha"),
                route_sha=package["route_sha"],
                adapter_sha=package.get("adapter_sha", {}).get(host),
            )
            missing |= any(not value or row.get(k) != value for k, value in expected.items())
            native = row.get("native_receipt") or {}
            identity = tuple(native.get(k) for k in ("instance", "session", "turn", "events"))
            missing |= not all(identity) or identity in seen
            seen.add(identity)
            if row.get("violation") or row.get("regressed"):
                return dict(decision="reject", reason="conflicting native evidence or guard violation")
            try:
                missing |= dispatch_evidence(row, must_report=plan.get("must_report")) is None
            except ValueError as error:
                return dict(decision="reject", reason=str(error))
    if not routing:
        for key in before.keys() & after.keys():
            if before[key].get("resolved_model") != after[key].get("resolved_model"):
                missing = True
        if parent.get("adapter_sha") != child.get("adapter_sha") and not proofs.get("adapter_review"):
            missing = True
    elif not missing:
        # Compare the actual, contributed work. Switching profile names or
        # routing hashes alone is insufficient for a routing experiment.
        changed = False
        for key in before.keys() & after.keys():
            routes = []
            for row in (before[key], after[key]):
                dispatch = row.get("accepted_dispatch") or {}
                binding = dispatch.get("binding", {})
                if (
                    not dispatch.get("dispatch_id")
                    or not plan.get("node")
                    or dispatch.get("node") != plan["node"]
                    or dispatch.get("execution_status") != "completed"
                    or binding.get("route_sha") != row["route_sha"]
                    or not dispatch.get("contribution")
                    or not row.get("next_check")
                    or not row.get("control_run")
                    or dispatch.get("scope", {}).get("run") != row["control_run"]
                ):
                    continue
                try:
                    route = dispatch_evidence(dispatch, must_report=plan.get("must_report"))
                except ValueError as error:
                    return dict(decision="reject", reason=str(error))
                if route and route[0]:
                    routes.append(route)
            if len(routes) == 2 and routes[0] != routes[1]:
                changed = True
        missing |= not changed
    if missing:
        return dict(decision="unproven", reason="incomplete or incomparable execution evidence")
    return dict(decision=decide(plan, before, after), evaluation_sha=digest([plan, before, after, proofs]))


def proposal(plan, before, after, registry, candidate, proofs):
    """Optional adapter for the local trial registry. No pointer writes."""
    current = registry.current()
    if not current or not current["healthy"]:
        raise ValueError("no healthy parent")
    parent = verify(registry.state.root, current["version"])
    child = verify(registry.state.root, candidate)
    return dict(
        assessment(plan, before, after, parent, child, proofs), parent=current["id"], candidate=candidate
    )


def observe_use(registry, host, installed, receipt, protected):
    """Only a matching independent observation may make a trial eligible as parent."""
    if (
        protected.get(receipt.get("id")) != receipt
        or not receipt.get("run")
        or any(not receipt.get(k) for k in ("gate", "action", "native", "independent"))
    ):
        raise ValueError("unverified use")
    registry.observe(receipt["activation"], host, installed, receipt["route_sha"], digest(receipt))
