"""Pure node routing. A plan never authorizes tools or changes the Gate."""

import hashlib
import json
import os
from pathlib import Path
import re

NODES = set(
    "triage diagnosis objective architecture implementation mechanical test_design method_proposal independent_review adjudication evaluation".split()
)
COLD = {"independent_review", "adjudication"}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def configuration(root, backend):
    """Resolve only trusted out-of-project settings. Freeze the result at entry."""
    base = (
        Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        if backend == "codex"
        else Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    )
    default = base / "goal-loop-routing.json"
    explicit = os.environ.get("GOAL_LOOP_ROUTING_FILE")
    if not explicit and not default.exists():
        return None

    def load(path):
        if (
            not path.is_absolute()
            or path.resolve(strict=True) != path
            or path.is_relative_to(root)
            or not path.is_file()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o022
        ):
            raise ValueError("untrusted routing file")
        return json.loads(path.read_bytes())

    saved = load(default) if default.exists() else {}
    local = saved.pop("projects", {}).get(str(root), {})
    return compose(saved, local, load(Path(explicit)) if explicit else {})


def compose(*layers):
    """Profiles name fixed providers. A node overrides one complete route, never a partial fallback."""
    result = {}
    policy = dict(schema_version=1, profiles={}, nodes={}, limits={})
    for layer in layers:
        if not isinstance(layer, dict) or set(layer) - {
            "routing",
            "current",
            "capabilities",
            "mode",
            "parent_ref",
        }:
            raise ValueError("invalid routing settings")
        for key in ("current", "mode", "parent_ref"):
            if key in layer:
                result[key] = layer[key]
        if "capabilities" in layer:
            if not isinstance(layer["capabilities"], dict):
                raise ValueError("invalid capabilities")
            result.setdefault("capabilities", {}).update(layer["capabilities"])
        if "routing" not in layer:
            continue
        route = layer["routing"]
        if (
            not isinstance(route, dict)
            or route.get("schema_version") != 1
            or set(route) - set(policy)
            or any(not isinstance(route.get(k, {}), dict) for k in ("profiles", "nodes", "limits"))
        ):
            raise ValueError("routing schema")
        for name, spec in route.get("profiles", {}).items():
            if policy["profiles"].get(name, spec) != spec:
                raise ValueError("profile identity cannot be changed")
            policy["profiles"][name] = spec
        for node, rule in route.get("nodes", {}).items():
            old = policy["nodes"].get(node, {})
            if old.get("pinned") and old != rule:
                raise ValueError("cannot override a pinned node")
            policy["nodes"][node] = rule
        for key, n in route.get("limits", {}).items():
            if type(n) != int or n < 0:
                raise ValueError("invalid limit")
            policy["limits"][key] = min(n, policy["limits"].get(key, n))
        validate(policy)
        result["routing"] = policy
    if result.get("mode", "deliver") not in ("deliver", "improve"):
        raise ValueError("a business stage must be finite")
    for name, cap in result.get("capabilities", {}).items():
        if (
            name not in policy["profiles"]
            or not isinstance(cap, dict)
            or type(cap.get("available")) != bool
            or not isinstance(cap.get("features", []), list)
            or any(not isinstance(f, str) for f in cap.get("features", []))
        ):
            raise ValueError("invalid profile capabilities")
    if "current" in result and result["current"] not in policy["profiles"]:
        raise ValueError("unknown current profile")
    return result


def validate(policy):
    if (
        not isinstance(policy, dict)
        or policy.get("schema_version") != 1
        or set(policy) - {"schema_version", "profiles", "nodes", "limits"}
        or not isinstance(policy.get("profiles"), dict)
        or not isinstance(policy.get("nodes"), dict)
        or not isinstance(policy.get("limits", {}), dict)
    ):
        raise ValueError("routing schema")
    profiles = policy["profiles"]
    for name, profile in profiles.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(profile, dict)
            or set(profile) - {"host", "provider", "model", "effort"}
            or "effort" in profile
            and (
                profile.get("host") != "codex"
                or profile["effort"] not in ("minimal", "low", "medium", "high", "xhigh")
            )
        ):
            raise ValueError("invalid profile options")
        if profile.get("host") not in ("codex", "cc-haha") or not all(
            isinstance(profile.get(k), str) and profile[k] for k in ("model", "provider")
        ):
            raise ValueError("invalid profile")
    for key, n in policy.get("limits", {}).items():
        if key not in ("max_escalations_per_action", "max_transient_retries") or type(n) != int or n < 0:
            raise ValueError("invalid limit")
    for node, rule in policy["nodes"].items():
        if (
            node not in NODES
            or not isinstance(rule, dict)
            or "profile" not in rule
            or set(rule) - {"profile", "fresh_context", "pinned", "fallback", "escalate"}
        ):
            raise ValueError("invalid node")
        if node in COLD and rule.get("fresh_context") is not True:
            raise ValueError("cold review required")
        if any(type(rule.get(flag, False)) is not bool for flag in ("fresh_context", "pinned")):
            raise ValueError("invalid routing flag")
        if not isinstance(rule.get("fallback", []), list):
            raise ValueError("fallback must be ordered")
        chain = [rule["profile"], *rule.get("fallback", [])]
        if "escalate" in rule:
            chain.append(rule["escalate"])
        if (
            not all(isinstance(n, str) for n in chain)
            or len(set(chain)) != len(chain)
            or set(chain) - profiles.keys()
            or rule.get("pinned")
            and len(chain) > 1
        ):
            raise ValueError("invalid replacement")
    return digest(policy)


def resolve(node, binding, policy, capabilities, observations):
    route = validate(policy)
    rule = policy["nodes"].get(node)

    def plan(kind, reason, name=None, missing=()):
        return dict(
            node=node,
            disposition=kind,
            reason=reason,
            profile=name,
            route_sha=route,
            missing_capabilities=sorted(missing),
        )

    if binding.get("blocked") or binding.get("route_sha", route) != route:
        return plan("wait", "control")
    if not rule:
        return plan("current", "host-default")
    limits = policy.get("limits", {})
    name = observations.get("profile", rule["profile"])
    chain = [rule["profile"], *rule.get("fallback", [])]
    if not name or name not in chain and name != rule.get("escalate"):
        return plan("wait", "stale-profile")
    required = set(binding.get("requires", []))
    if rule.get("fresh_context"):
        required.add("fresh_context")

    def capable(candidate):
        cap = capabilities.get(candidate, {})
        return cap.get("available") is True and required.issubset(cap.get("features", []))

    reason = "initial"
    failure = observations.get("failure")
    if failure and failure not in ("transient", "unsupported"):
        return plan("wait", failure)
    if failure == "unsupported" or (
        failure == "transient" and observations.get("retries", 0) >= limits.get("max_transient_retries", 2)
    ):
        rest = chain[chain.index(name) + 1 :] if name in chain else []
        name = next((p for p in rest if capable(p)), None)
        reason = "fallback"
    elif failure == "transient":
        return plan("wait", "backoff", name)
    elif (
        observations.get("repeat_confirmed")
        and observations.get("bottleneck")
        and not observations.get("progress")
        and observations.get("settled")
        and observations.get("escalations", 0) < min(1, limits.get("max_escalations_per_action", 1))
        and name == rule["profile"]
        and rule.get("escalate")
    ):
        name, reason = rule["escalate"], "escalate"
    cap = capabilities.get(name, {})
    missing = required - set(cap.get("features", []))
    if not name or not capable(name):
        return plan("wait", "route-unavailable", name, missing or ["profile"])
    current = binding.get("current") == name and not rule.get("fresh_context")
    return plan("current" if current else "dispatch", reason, name)


def view(value, config):
    action = value["next"]
    if config.get("mode", "deliver") not in ("deliver", "improve"):
        raise ValueError("a business stage must be finite")
    # Feedback can outlive the exact state which prompted a review.
    controlled = value.get("claim_current") or value["expired"] or value["paused"]
    review = value.get("submissions", {}).get("close", {}).get("review")
    if (
        action.startswith("review-")
        and isinstance(review, dict)
        and (
            review.get("prepare_command")
            or config.get("driver")
            and not review.get("coverage")
            and any(
                r.get("status") in ("missing", "invalid", "stale") for r in review.get("requirements", [])
            )
        )
    ):
        action = "request-review"
    node = {
        "implement-or-dispatch": "implementation",
        "repair-open-check": "implementation",
        "author-contract-and-smoke": "objective",
        "diagnose-one-open-check": "diagnosis",
        "change-approach-on-open-check": "diagnosis",
        "request-review": "independent_review",
    }.get(action)
    # This projection may narrow a decision, never invent a second one from an
    # older map. Keep the adapter's spelling for compatible legacy commands.
    decision = value.get("execution_route") or {}
    selected = decision.get("action")
    allowed = {
        "implement-or-dispatch": ("continue",),
        "repair-open-check": ("repair",),
        "diagnose-one-open-check": ("diagnose",),
        "change-approach-on-open-check": ("change-approach",),
        "request-review": ("request-review", "review"),
    }
    feedback = value.get("loop_feedback") or {}
    # A fresh stamped plan can have no observations at all. There is no
    # previous judgment to reuse, so dispatch from the plan alone. A real
    # observation about another revision must still suppress routing.
    initial = (
        action == "implement-or-dispatch"
        and value["stamped"]
        and value.get("pending")
        and not decision
        and feedback.get("action") == "observe"
        and feedback.get("observations") == 0
        and feedback.get("source") is None
    )
    stale = feedback.get("artifact_current") is False and not initial
    if (
        controlled
        or value["iteration_budget"]["exhausted"]
        or stale
        or decision.get("mode") in ("crew", "trial")
        or decision.get("method_id")
        or (decision and selected not in allowed.get(action, ()))
    ):
        node = None
    binding = value["binding"]
    requests = value.get("quality", {}).get("original_requests", [])
    refs = [row["sha256"] for row in requests]
    text = requests[0]["text"] if len(requests) == 1 else ""
    # A finite improvement label never creates a subscription or overrides
    # the stamped conditions. Ambiguous or legacy requests stay finite.
    text = re.sub(r"^\s*(?:/(?:goal-loop-host:)?goal-loop|\$(?:goal-loop:)?goal-loop)\s+", "", text)
    improve = re.match(r"^(?:(?:please )?(?:improve|optimi[sz]e)\b|请?(?:优化|改善|提升))", text, re.I)
    result = dict(
        mode=config.get("mode", "improve" if improve else "deliver"),
        mode_basis="configured"
        if "mode" in config
        else "original-improvement"
        if improve
        else "finite-default",
        revision=value.get("revision"),
        artifact=binding.get("artifact"),
        budget_ref=digest(binding["budget"]) if "budget" in binding else None,
        request_ref=refs[0] if len(refs) == 1 else None,
        parent_ref=config.get("parent_ref"),
        objective_id=binding["verification_scope"],
        approved=value["stamped"],
        criteria=value["acceptance"],
        contract=binding["contract"],
        request_refs=refs,
        action=selected or action,
        target=decision.get("target"),
    )
    if node and config.get("routing"):
        result["route"] = resolve(
            node,
            dict(current=config.get("current")),
            config["routing"],
            config.get("capabilities", {}),
            {},
        )
    return result
