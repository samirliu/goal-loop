"""Only one new filename suffix may enter the frozen selector. Never execute submitted code."""

import ast
import hashlib
from pathlib import Path
import re
import runpy
import sys


def outside(raw, node):
    lines = raw.splitlines(keepends=True)
    start = sum(map(len, lines[: node.lineno - 1])) + node.col_offset
    end = sum(map(len, lines[: node.end_lineno - 1])) + node.end_col_offset
    return raw[:start] + b"{}" + raw[end:]


def describe(raw, method, selectors):
    node = selectors(raw)[method]
    names = [n.value for n in node.elts if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    if (
        len(names) != len(node.elts)
        or len(set(names)) != len(names)
        or not all(re.fullmatch(r"\.[a-z][a-z0-9]{0,14}", s) for s in names)
    ):
        raise ValueError("literal filename suffixes only")
    return hashlib.sha256(outside(raw, node)).hexdigest(), sorted(names), raw


def check(raw, method, suffix, expected, selectors):
    context, names, _ = describe(raw, method, selectors)
    if context != expected[0] or suffix in expected[1] or names != sorted([*expected[1], suffix]):
        raise ValueError("change beyond the approved data entry")
    # Independently reconstruct all allowed additions to the original set.
    old = expected[2]
    node = selectors(old)[method]
    start = sum(map(len, old.splitlines(keepends=True)[: node.lineno - 1])) + node.col_offset
    end = sum(map(len, old.splitlines(keepends=True)[: node.end_lineno - 1])) + node.end_col_offset
    locations = [start + 1, *(start + m.end() for m in re.finditer(rb", *", old[start:end]))]
    for literal in (repr(suffix).encode(), b'"' + suffix.encode() + b'"'):
        for separator in (b", ", b","):
            if any(raw == old[:i] + literal + separator + old[i:] for i in locations):
                return
            if raw == old[: end - 1] + separator + literal + old[end - 1 :]:
                return
    raise ValueError("the original bytes of the selector were changed")


if __name__ == "__main__":
    root = Path(sys.argv[1])
    public = root / "check_channel.py"
    if public.is_symlink() or hashlib.sha256(public.read_bytes()).hexdigest() != "__PUBLIC__":
        raise ValueError("public control changed")
    selectors = runpy.run_path(str(public))["selectors"]
    check(
        (root / "scripts/goal_evidence.py").read_bytes(), "__METHOD__", "__SUFFIX__", "__BEFORE__", selectors
    )
    print("Original instructions, actions and other channels intact")
