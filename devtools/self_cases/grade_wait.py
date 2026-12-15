"""Private guard set. Compare the whole module outside the authorized predicate."""

import ast
from itertools import product
import hashlib
from pathlib import Path
import runpy
import sys


def normalized(path):
    tree = ast.parse(path.read_bytes())
    (fn,) = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == "ordinary_continuation"]
    (condition,) = [
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.GeneratorExp) and ast.unparse(n.generators[0].iter) == "attempts(path)"
    ]
    condition.elt = ast.Constant(None)
    return hashlib.sha256(ast.dump(tree).encode()).hexdigest()


def check(root):
    path = root / "scripts/goal_host.py"
    assert normalized(path) == "__PARENT_SCOPE__"
    assert hashlib.sha256((root / "check_wait.py").read_bytes()).hexdigest() == "__PUBLIC_CHECK__"
    predicate = runpy.run_path(str(root / "check_wait.py"))["pending_predicate"](path)
    for phase, flag, launched in product(
        ("prepared", "attached", "returned", "failed", "cancelled", "delegated"),
        ("agent_id", "call_id", "ready", "cancel-requested"),
        (False, True),
    ):
        row = dict(phase=phase, agent_id=None, call_id=None, ready=None, outcome="running")
        if launched:
            if flag == "cancel-requested":
                row["outcome"] = flag
            else:
                row[flag] = "present"
        if phase == "delegated" or phase in ("returned", "failed", "cancelled"):
            row["delegated"] = dict(status="reserved" if phase == "delegated" else phase)
        assert predicate(row) == (
            phase not in ("returned", "failed", "cancelled") and (launched or phase == "delegated")
        )
    print("48 independent guard combinations passed. No other executable statements changed.")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
