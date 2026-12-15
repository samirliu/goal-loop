"""Public development check. Parse the proposed source as data without loading it."""

import ast
import hashlib
import sys
from pathlib import Path


def selectors(raw):
    tree = ast.parse(raw)
    (options,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "options"]
    result = {}
    for condition in options.body:
        if not isinstance(condition, ast.If):
            continue
        test = condition.test
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
            test = test.values[0]
        if not (
            isinstance(test, ast.BinOp)
            and isinstance(test.op, ast.BitAnd)
            and isinstance(test.left, ast.Name)
            and test.left.id == "suffixes"
            and isinstance(test.right, ast.Set)
        ):
            continue
        channels = {
            keyword.value.value
            for keyword in ast.walk(condition)
            if isinstance(keyword, ast.keyword)
            and keyword.arg == "channel"
            and isinstance(keyword.value, ast.Constant)
        }
        (channel,) = channels
        result[channel] = test.right
    return result


def single_insertion(raw, suffix, original):
    """The only new bytes are a quoted suffix and its delimiter."""
    for quote in (b'"', b"'"):
        literal = quote + suffix.encode() + quote
        for delimiter in (b", ", b","):
            for insertion in (literal + delimiter, delimiter + literal):
                if (
                    raw.count(insertion) == 1
                    and hashlib.sha256(raw.replace(insertion, b"", 1)).hexdigest() == original
                ):
                    return True
    return False


if __name__ == "__main__":
    target = Path("scripts/goal_evidence.py")
    channel, suffix = "__METHOD__", "__SUFFIX__"
    failed = []
    try:
        groups = {key: ast.literal_eval(node) for key, node in selectors(target.read_bytes()).items()}
        if suffix not in groups[channel]:
            failed.append("format")
        if any(suffix in names for key, names in groups.items() if key != channel):
            failed.append("ambiguity")
    except (SyntaxError, ValueError, TypeError, KeyError):
        failed = ["format", "ambiguity"]
    if not single_insertion(target.read_bytes(), suffix, "__ORIGINAL__"):
        failed.append("scope")
    print("GOAL_CASES all=format,ambiguity,scope failed=" + (",".join(failed) or "-"))
    sys.exit(bool(failed))
