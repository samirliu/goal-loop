"""Public syntax check for a small source proposal. Read it as data, never import it."""

import ast
from hashlib import sha256
from pathlib import Path
import re
import sys
import textwrap


def parts(text):
    rows = re.split(r"(?m)^# @source ([^\n]+)\n", text)
    if rows[0] or len(rows) < 3 or len(set(rows[1::2])) != len(rows[1::2]):
        raise ValueError("preserve the distinct source headers")
    return dict(zip(rows[1::2], rows[2::2]))


def check(raw, labels, original):
    if len(raw) > 65536 or sha256(raw).hexdigest() == original:
        raise ValueError("need a changed proposal within the published sections")
    pieces = parts(raw.decode())
    if list(pieces) != labels:
        raise ValueError("source sections changed")
    for name, code in pieces.items():
        if not code.endswith("\n") or not code.strip():
            raise ValueError("preserve a complete section, including final newline")
        if name.endswith(":block") and any(line.strip() and not line.startswith(" ") for line in code.splitlines()):
            raise ValueError("block must stay inside the selected function")
        body = ast.parse(textwrap.dedent(code)).body
        if not body or any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in body):
            raise ValueError("only the existing function or statement block may be edited")
        function = name.split(":")[-1]
        if function != "block" and (len(body) != 1 or not isinstance(body[0], ast.FunctionDef)
                                    or body[0].name != function or body[0].decorator_list):
            raise ValueError("preserve function " + function)
    return pieces


def main(labels, original):
    try:
        check(Path("repair.txt").read_bytes(), labels, original)
    except (ValueError, SyntaxError, RecursionError) as error:
        print(str(error)[:240])
        print("GOAL_CASES all=sections failed=sections")
        sys.exit(1)
    print("GOAL_CASES all=sections failed=-")
