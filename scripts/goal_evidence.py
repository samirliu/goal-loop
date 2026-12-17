"""Evidence options and transparent read-only checks of known input versions."""

import json
import os
from pathlib import Path
import re
import shlex
import sys


def installed(root, candidates, executable=False):
    """Metadata only. Do not recommend a project-supplied executable as a host tool."""
    for path in candidates:
        try:
            if (
                path.is_absolute()
                and ".." not in path.parts
                and not path.is_relative_to(root)
                and re.fullmatch(r"[\w ./@+_-]+", str(path))
                and path.is_file()
                and not path.resolve(strict=True).is_relative_to(root)
                and (not executable or os.access(path, os.X_OK))
            ):
                return path
        except (OSError, RuntimeError):
            continue


def browser(root):
    # No shell, imports of application packages, package manager, cache traversal or downloads.
    directories = [Path(p) for p in os.get_exec_path() if os.path.isabs(p)]
    if sys.platform == "darwin":
        directories.extend(map(Path, ("/opt/homebrew/bin", "/usr/local/bin")))
    node = installed(root, (d / "node" for d in directories), executable=True)
    if not node:
        return
    chrome = [d / name for d in directories for name in ("chromium", "chromium-browser", "google-chrome")]
    if sys.platform == "darwin":
        chrome.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    binary = installed(root, chrome, executable=True)
    bases = [d.parent / "lib/node_modules" for d in dict.fromkeys(directories)]
    entry = installed(
        root,
        (
            base / name / "index.js"
            for base in bases
            for name in ("playwright-core", "playwright", "@playwright/cli/node_modules/playwright-core")
        ),
    )
    if binary and entry:
        return dict(node=str(node), chromium=str(binary), playwright=str(entry.parent))


def options(root, request, initial):
    """Advisory only. A file name is a clue for tool selection, never an acceptance condition."""
    suffixes = {Path(name).suffix.lower() for name in initial}
    if suffixes & {".htm", ".html", ".jsx", ".tsx", ".vue", ".svelte"} or re.search(
        r"\b(?:webpage|browser|viewport|html)\b|网页|浏览器|视口", request, re.I
    ):
        runtime = browser(root)
        if runtime:
            module = json.dumps(runtime["playwright"])
            chrome = json.dumps(runtime["chromium"])
            return dict(
                channel="browser",
                runtime=runtime,
                instruction=(
                    "For authorized browser behavior checks use the real renderer, never simulate layout. "
                    "Local paths found (availability still needs a successful run). No setup probes needed. "
                    f"Use {runtime['node']} .goal/checks/ui.cjs in a draft AC. In that CommonJS file use "
                    f"const {{chromium}}=require({module}); const browser=await chromium.launch({{executablePath:{chrome}}}) "
                    "inside an async function. Use one browser launch per run and one AC for all viewports. "
                    "Block network. On each fresh page await page.goto(fileURL) BEFORE querying the DOM. "
                    "Measure hits and interactions before and after under identical conditions. Check for missing "
                    "or hidden controls before waiting. Calibrate the same assertion function on small good/bad "
                    "observations in memory. Close in finally. Use stable named cases for every expected behavior. "
                    "If the page was not loaded or no cases ran, emit SELFTEST FAIL: with the cause. "
                    "Run through stamp then verify_current. For a background task wait for TaskOutput."
                ),
            )
        return dict(
            channel="browser",
            instruction=(
                "No complete local browser toolchain identified. Prefer an available authorized project or host "
                "runtime. Static source inspection cannot establish actual rendering or interaction. "
                "If observation is unavailable report the missing evidence."
            ),
        )
    if suffixes & {".csv", ".tsv", ".jsonl", ".xlsx"}:
        return dict(
            channel="recompute",
            instruction=(
                "Recompute each output from the original records. Have the checker derive expectations "
                "independently from the source data. Keep any user-supplied exact values. "
                "Compare keys, values and completeness. Test a minimal boundary case separately. "
                "Calibrate with an altered mapping that preserves the aggregate. For a reusable check, also try another valid input."
            ),
        )
    if suffixes & {".txt", ".md", ".rst"}:
        return dict(
            channel="source",
            instruction=(
                "For sourced writing, keep each decision or factual assertion tied to a specific passage. "
                "Distinguish explicit permission, prohibition and missing information. Omit inferred obligations, "
                "exceptions and extra operational advice. Keep the document concise. Use independent reading "
                "for meaning, mechanical checks for verifiable facts."
            ),
        )
    return dict(
        channel="direct",
        instruction=(
            "Choose the smallest direct observation of the requested result. Reuse original project checks first. "
            "Use the real system for behavior and independent judgment for claims a script cannot test."
        ),
    )


def preserve(name, digest):
    """A complete criterion fragment, never invoked at discovery or added to a draft automatically."""
    if not re.fullmatch(r"[\w .+/@-]+", name) or not re.fullmatch("[a-f0-9]{64}", digest):
        return ""
    if Path(name).is_absolute() or any(part in ("", ".", "..", ".goal") for part in Path(name).parts):
        return ""
    # Embed the small comparison so the author can inspect the exact assertion
    # without requesting access to the implementation directory.
    program = (
        "import hashlib,pathlib,sys; p=pathlib.Path(sys.argv[1]); "
        "sys.exit(0 if p.absolute()==p.resolve() and p.is_file() and "
        "hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[2] else 1)"
    )
    command = shlex.join([sys.executable, "-I", "-c", program, name, digest])
    if any(char in command for char in "\r\n`"):
        return ""
    return f" | initial: pass | check: `{command}` | expected: exit=0"
