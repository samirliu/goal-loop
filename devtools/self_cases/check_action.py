"""Public data check. The controller already attaches the protected reviewer assignment.

reader-brief omits the redundant full prompt on the controller only.
reader-evidence sends the controller a header and supplies the reader with the complete
assignment and bound approval and dispatch evidence at readiness.
reader-command also omits the reviewer's ready command there.
read-source and skip-ledger prioritize project input over setup probes.
read-plan and edit-plan prioritize the correct order for existing work plans.
check-shape and separate-judgment distinguish mechanical checks and rubrics.
reuse-result and change-input prioritize current evidence for repeat diagnoses.
"""

import hashlib
import json
from pathlib import Path
import sys


if __name__ == "__main__":
    name = "__DEFECT__"
    keys = "__KEYS__"
    data = Path("assets/ordinary-advice.json").read_bytes()
    prefix = b'  "' + name.encode() + b'": '
    lines = [line for line in data.splitlines() if line.startswith(prefix)]
    value = lines[0][len(prefix) :].removesuffix(b",") if len(lines) == 1 else b""
    try:
        selected = json.loads(value)
    except ValueError:
        selected = None
    checks = {
        "scope": bool(value)
        and hashlib.sha256(data.replace(prefix + value, prefix + b"[]", 1)).hexdigest() == "__SOURCE__",
        "fragments": type(selected) is list
        and all(type(k) is str and k in keys for k in selected)
        and len(set(selected)) == len(selected),
        "action": type(selected) is list and keys[0] in selected,
    }
    failed = ",".join(name for name, ok in checks.items() if not ok)
    print("GOAL_CASES all=" + ",".join(checks) + " failed=" + (failed or "-"))
    sys.exit(bool(failed))
