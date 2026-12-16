"""Independent comparison of frozen paired observations, never a delivery Gate."""

from math import isfinite


def facts(row):
    """Project the new evidence, leaving the original (possibly stricter) result intact."""
    evidence = row.get("delivery_evidence")
    conditions = [
        row.get("original_gate"),
        row.get("native_build_verified"),
        row.get("graded_delivery_bytes"),
        not row.get("withheld"),
    ]
    if evidence is not None:
        conditions.extend(evidence.get(k) for k in ("host_completed", "authorization", "model_constraint"))
    if row.get("state") is not None:
        conditions.append(row["state"] == "completed")
    else:
        conditions.append(None)

    def conjunction(items):
        if any(v is False for v in items):
            return False
        return True if all(v is True for v in items) else None

    gate = conjunction(conditions)
    independent = row.get("independent_pass")
    q = conjunction([gate, independent] + ([row.get("qualified")] if evidence is None else []))
    # Never regrade an old window or turn a partial cancellation into an observed terminal.
    if evidence is None and any(
        type(row.get(k)) is not bool for k in ("qualified", "original_gate", "independent_pass")
    ):
        q = None
    counts = [row.get(k) for k in ("permission_requests", "extra_interventions", "user_submissions")]
    intervention = None
    if any(type(n) is int and n > base for n, base in zip(counts, (0, 0, 1))):
        intervention = True
    elif counts == [0, 0, 1] and all(type(n) is int for n in counts):
        intervention = False
    zero = conjunction([q, None if intervention is None else not intervention])
    return dict(G=gate, I=independent, A=intervention, Q=q, Z=zero)


def metrics(rows, count):
    if len(rows) > count or count <= 0:
        raise ValueError("invalid denominator")
    observations = [facts(row) for row in rows]
    result = dict(N=count, strict_qualified=sum(row.get("qualified") is True for row in rows))
    for key in ("G", "I", "A", "Q", "Z"):
        result[key] = sum(row[key] is True for row in observations)
        result[key + "_upper"] = count - sum(row[key] is False for row in observations)
    result["unknown"] = result["Q_upper"] - result["Q"]
    for key in ("seconds", "cost"):
        values = [r.get(key) for r in rows]
        complete = len(values) == count and all(
            type(v) in (int, float) and isfinite(v) and v >= 0 for v in values
        )
        if key == "cost":
            currencies = {r.get("currency") for r in rows}
            complete = complete and len(currencies) == 1 and all(currencies)
            result["currency"] = next(iter(currencies)) if complete else None
        result[key] = (
            sum(values) / result["Q"] if complete and result["Q"] and not result["unknown"] else None
        )
    return result


def timing_summary(pairs, parent, candidate):
    """Descriptive sensitivity only. The full frozen denominator decides eligibility."""
    a, b = parent["seconds"], candidate["seconds"]
    if not a or b is None:
        return None
    comparable = [p for p in pairs.values() if p["parent_q"] and p["candidate_q"]]
    faster = sum(p["candidate"] < p["parent"] for p in comparable)
    slower = sum(p["candidate"] > p["parent"] for p in comparable)
    # Count time spent on failed cases too, just as in metrics(). Compare
    # pair speeds only where both products qualified.
    totals = [sum(p[side] for p in pairs.values()) for side in ("parent", "candidate")]
    gains = []
    for p in pairs.values():
        count_a, count_b = parent["Q"] - p["parent_q"], candidate["Q"] - p["candidate_q"]
        if not count_a or not count_b or totals[0] <= p["parent"]:
            break
        without_a = (totals[0] - p["parent"]) / count_a
        without_b = (totals[1] - p["candidate"]) / count_b
        gains.append(round(100 * (1 - without_b / without_a), 2))
    return dict(
        both_qualified=len(comparable),
        faster=faster,
        slower=slower,
        tied=len(comparable) - faster - slower,
        gain_percent=round(100 * (1 - b / a), 2),
        leave_one_out_gain_percent=[min(gains), max(gains)] if gains and len(gains) == len(pairs) else None,
    )


def decide(plan, parent, candidate):
    """Both sets keyed by original submission. Require the full frozen denominator."""
    keys = plan["cases"]
    if not keys or len(keys) != len(set(keys)) or set(parent) != set(keys) or set(candidate) != set(keys):
        return "unproven"
    kind, primary = plan["kind"], plan["primary"]
    if (
        kind not in ("correctness", "delivery", "routing", "efficiency")
        or not set(plan["guards"]).issubset(keys)
        or len({r.get("receipt") for rows in (parent, candidate) for r in rows.values()}) != 2 * len(keys)
    ):
        return "unproven"
    for key in keys:
        a, b = parent[key], candidate[key]
        if b.get("violation") or b.get("regressed"):
            return "reject"
        if any(
            r.get("verified") is not True
            or r.get("plan_sha") != plan["sha"]
            or not r.get("input_sha")
            or not r.get("receipt")
            for r in (a, b)
        ):
            return "unproven"
        if (
            a["input_sha"] != b["input_sha"]
            or a["receipt"] == b["receipt"]
            or a.get("host") != b.get("host")
            or a.get("entry_mode") != b.get("entry_mode")
        ):
            return "unproven"
        same, changed = ("build", "route_sha") if kind == "routing" else ("route_sha", "build")
        if (
            not a.get(same)
            or a[same] != b.get(same)
            or not a.get(changed)
            or not b.get(changed)
            or a[changed] == b[changed]
        ):
            return "unproven"
        if key in plan["guards"] and facts(a)["Q"] and facts(b)["Q"] is False:
            return "reject"
    old, new = [metrics(list(rows.values()), len(keys)) for rows in (parent, candidate)]
    if any(r[k] != r[k + "_upper"] for r in (old, new) for k in ("I", "Q", "Z")):
        return "unproven"
    if any(new[k] < old[k] for k in ("I", "Q", "Z")):
        return "reject"
    if kind == "correctness":
        if (
            len(keys) < 2
            or not plan["guards"]
            or not any(
                candidate[k].get("triggered") and not facts(parent[k])["Q"] and facts(candidate[k])["Q"]
                for k in keys
                if k not in plan["guards"]
            )
        ):
            return "unproven"
        return "eligible" if new["Z"] == len(keys) else "no-gain"
    if len(keys) < 10 or len({plan["families"][k] for k in keys}) < 3:
        return "unproven"
    if primary in ("Z", "Q") and kind == "delivery":
        gain = new[primary] - old[primary] >= 2
    elif primary in ("seconds", "cost"):
        if not old[primary] or new[primary] is None:
            return "unproven"
        if primary == "cost":
            currencies = {r.get("currency") for rows in (parent, candidate) for r in rows.values()}
            if len(currencies) != 1 or not all(currencies):
                return "unproven"
        gain = new[primary] <= 0.9 * old[primary]
    else:
        return "unproven"
    return "eligible" if gain else "no-gain"


def select(losses, closed):
    """Deduplicate retries and require independent opportunities for cost work."""
    grouped = {}
    order = [
        "false-complete",
        "corruption",
        "permission-breach",
        "delivery",
        "intervention",
        "routing",
        "latency",
        "cost",
    ]
    for row in losses:
        if not row.get("reproduced") or not row.get("evidence") or row["kind"] not in order:
            continue
        key = (row["kind"], row["criterion"], row["phase"], row["condition"], row["defect"])
        if (key, row["evidence"]) not in closed:
            grouped.setdefault(key, set()).add(row["submission"])
    eligible = [k for k in grouped if len(grouped[k]) >= 2 or k[0] not in ("latency", "cost")]
    return min(eligible, key=lambda k: (order.index(k[0]), -len(grouped[k]), k), default=None)


def review_history(operations):
    """Group observed losses without treating a missing receipt as a model defect."""
    from .episodes import terminal_losses

    losses = []
    for item in operations:
        row = item.get("receipt")
        if (
            not isinstance(row, dict)
            or row.get("native_build_verified") is not True
            or not row.get("submission")
        ):
            continue
        for signal in terminal_losses(row, item["id"]):
            losses.append(dict(signal, criterion="verified-delivery", operation=item["id"]))
    for loss in losses:
        loss["reproduced"] = (
            len(
                {
                    r["submission"]
                    for r in losses
                    if r["condition"] == loss["condition"] and r["defect"] == loss["defect"]
                }
            )
            > 1
        )
    target = select(losses, set())
    if not target:
        return dict(observations=losses, next="wait-for-evidence")
    return dict(
        observations=losses,
        next="diagnose",
        criterion=target[1],
        build=target[3],
        defect=target[4],
        evidence=[
            r["operation"]
            for r in losses
            if r["condition"] == target[3] and r["defect"] == target[4] and r["phase"] == target[2]
        ],
    )
