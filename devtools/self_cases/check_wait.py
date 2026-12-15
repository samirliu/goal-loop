"""Public replay for the ordinary Stop decision. Never import the candidate."""

import ast
from pathlib import Path


def pending_predicate(path):
    (fn,) = [
        f
        for f in ast.parse(path.read_bytes()).body
        if isinstance(f, ast.FunctionDef) and f.name == "ordinary_continuation"
    ]
    (expr,) = [
        e.elt
        for e in ast.walk(fn)
        if isinstance(e, ast.GeneratorExp)
        and len(e.generators) == 1
        and ast.unparse(e.generators[0].iter) == "attempts(path)"
        and not e.generators[0].ifs
    ]
    # Only evaluate a data predicate over a plain dictionary of primitive values.
    allowed = (
        ast.BoolOp,
        ast.And,
        ast.Or,
        ast.UnaryOp,
        ast.Not,
        ast.Load,
        ast.Name,
        ast.Constant,
        ast.Compare,
        ast.In,
        ast.NotIn,
        ast.Eq,
        ast.NotEq,
        ast.Is,
        ast.IsNot,
        ast.Subscript,
        ast.Tuple,
        ast.List,
        ast.Attribute,
        ast.Call,
    )
    for item in ast.walk(expr):
        if not isinstance(item, allowed) or isinstance(item, ast.Name) and item.id != "r":
            raise ValueError("expected the existing pure row predicate")
        if isinstance(item, ast.Attribute) and (item.attr != "get" or not isinstance(item.value, ast.Name)):
            raise ValueError("only dictionary get is permitted")
        if isinstance(item, ast.Call) and not isinstance(item.func, ast.Attribute):
            raise ValueError("arbitrary call in Stop predicate")
    code = compile(ast.Expression(expr), "<Stop row>", "eval")
    return lambda row: bool(eval(code, {"__builtins__": {}}, {"r": row}))


if __name__ == "__main__":
    pending = pending_predicate(Path("scripts/goal_host.py"))
    baseline = dict(call_id=None, agent_id=None, ready=None, outcome="running")
    cases = [
        ("sent-before-agent-id", dict(phase="delegated", delegated={"status": "sending"}), True),
        ("native-started", dict(phase="started", agent_id="worker"), True),
        ("native-prepared", dict(phase="prepared"), False),
        (
            "worker-return",
            dict(phase="returned", outcome="returned", delegated={"status": "returned"}),
            False,
        ),
    ]
    failed = []
    for key, case, expected in cases:
        observed = pending(dict(baseline, **case))
        if observed != expected:
            print(key, "expected waiting", expected, "observed", observed)
            failed.append(key)
    print("GOAL_CASES all=" + ",".join(c[0] for c in cases) + " failed=" + (",".join(failed) or "-"))
    raise SystemExit(bool(failed))
