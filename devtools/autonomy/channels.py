"""An opt-in repair capability for evidence advice. Scope is data, never new executable logic."""

from collections import defaultdict
from pathlib import Path
import re

from scripts.goal_model_route import digest
from devtools.self_cases.check_channel import selectors
from devtools.self_cases.grade_channel import check, describe

from .artifacts import tree
from .continuous import sha
from .engineering import Probe
from .field import CHANNELS
from .hosts import ROOT
from .supervisor import read

TARGET = "scripts/goal_evidence.py"
GUARDS = tuple(
    "tests.test_objective_execution.ObjectiveExecution.test_" + name
    for name in [
        "ordinary_entry_points_to_real_runtime_without_probing_or_granting",
        "source_guard_compares_bytes_without_parsing_shell_output",
        "citation_guidance_is_optional_and_scoped_to_the_original_request",
        "explicit_output_scope_also_prevents_made_up_checkpoints",
    ]
) + (
    "tests.test_context_submit.ContextEntry.test_draft_cannot_freeze_the_pending_program_as_its_own_instrument",
    "tests.test_context_submit.ContextEntry.test_checker_looking_for_project_input_inside_ledger_stays_repairable",
    "tests.test_context_submit.ContextEntry.test_an_open_check_task_still_freezes_the_internal_checker",
    "tests.test_context_submit.ContextEntry.test_mapped_stamp_smokes_the_checker_before_approving_and_keeps_red_baselines",
    "tests.test_context_submit.ContextEntry.test_missing_new_file_does_not_calibrate_a_broken_present_file_branch",
    "tests.test_context_submit.ContextEntry.test_named_new_delivery_in_mixed_plan_still_requires_checker_calibration",
    "tests.test_context_submit.ContextEntry.test_existing_named_delivery_has_a_legitimate_red_baseline",
    "tests.test_context_submit.ContextEntry.test_judged_rubric_after_expected_is_repairable_and_never_measured_as_exit_zero",
    "tests.test_context_submit.ContextEntry.test_multiline_smoke_identifies_a_frozen_script_repair",
)


def freeze_panel(folder, *, efficiency=False):
    """The grader, source and task are trusted operator inputs outside the development workspace."""
    if folder.resolve(strict=True) != folder:
        raise ValueError("redirected panel")
    definitions = read(folder / "panel.json")
    result = {}
    for key, row in definitions.items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", key)
            or row["method"] not in CHANNELS
            or (
                row["role"] not in {"discover", "affected", "neighbor"}
                or row["method"] == "direct"
                or not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", row["family"])
                or not re.fullmatch(r"[\w-]+\.[a-z][a-z0-9]{0,14}", row["input"])
            )
        ):
            raise ValueError("invalid panel input")
        case = folder / key
        checksum = tree(case)
        task = read(case / "task.json")
        if (
            not (case / "grade.py").is_file()
            or task["checks"]
            or not task["files"]
            or any(not re.fullmatch(r"[\w-]+\.[\w-]+", name) for name in task["files"])
            or row["input"] not in task["objective"]
            or row["input"] in task["files"] and not (efficiency and row["role"] == "discover")
            or {p.name for p in (case / "project").iterdir()} != {row["input"]}
            or not (case / "project" / row["input"]).is_file()
        ):
            raise ValueError("expected one ordinary input without a supplied checker")
        result[key] = dict(
            row,
            input_sha=checksum,
            request_sha=sha(task["objective"].encode()),
            source_sha=sha((case / "project" / row["input"]).read_bytes()),
        )
    if not result or any(
        len({r[k] for r in result.values()}) != len(result) for k in ("request_sha", "source_sha")
    ):
        raise ValueError("empty or repeated panel")
    return result


def signature(row):
    return row["method"], Path(row["input"]).suffix


def retired_cases(panel, prior):
    """Retire a frozen comparison in full, even if a call never returned."""
    fields, exposed = set(), set()
    dimensions = ("request_sha", "source_sha", "family")
    for root in prior:
        commission = root / "commission.json"
        paths = sorted(root.glob("check-*/field.json"))
        if not paths or commission.resolve() != commission:
            raise ValueError("missing or redirected prior comparison")
        original = read(commission)
        for path in paths:
            if path.resolve() != path:
                raise ValueError("redirected prior comparison")
            field = read(path)
            fingerprint = field.pop("sha", None)
            if (
                digest(field) != fingerprint
                or field.get("commission") != digest(original)
                or not field["cases"]
                or set(field["cases"]) != set(field["inputs"])
            ):
                raise ValueError("unbound prior comparison")
            fields.add(fingerprint)
            for key, expected in field["inputs"].items():
                row = original["panel"][key]
                if row["role"] not in ("affected", "neighbor") or row["input_sha"] != expected:
                    raise ValueError("changed prior comparison inputs")
                exposed.update((name, row[name]) for name in dimensions)
    cases = sorted(
        key for key, row in panel.items() if any((name, row[name]) in exposed for name in dimensions)
    )
    return dict(fields=sorted(fields), cases=cases)


def panels_for(panel, method, suffix):
    affected = [k for k, r in panel.items() if r["role"] == "affected" and signature(r) == (method, suffix)]
    families = {panel[k]["family"] for k in affected}
    guards = [
        k
        for k, r in panel.items()
        if r["role"] == "neighbor"
        and r["family"] in families
        and r["method"] == method
        and signature(r) != (method, suffix)
    ]
    if not affected or families != {panel[k]["family"] for k in guards}:
        return None
    return dict(cases=sorted(affected) + sorted(guards), guards=sorted(guards))


def probe(folder, method, suffix, observations):
    check_name = "channel." + method + suffix
    directory = folder / check_name
    directory.mkdir()
    public = directory / "check_channel.py"
    examples = ROOT / "devtools/self_cases"
    before = describe((ROOT / TARGET).read_bytes(), method, selectors)
    public.write_text(
        (examples / "check_channel.py")
        .read_text()
        .replace("__METHOD__", method)
        .replace("__SUFFIX__", suffix)
        .replace("__ORIGINAL__", sha((ROOT / TARGET).read_bytes()))
    )
    private = (
        (examples / "grade_channel.py")
        .read_text()
        .replace('"__BEFORE__"', repr(before))
        .replace("__PUBLIC__", sha(public.read_bytes()))
        .replace("__METHOD__", method)
        .replace("__SUFFIX__", suffix)
    )
    return Probe(
        kind="delivery",
        criterion=f"Use {method} evidence guidance for {suffix} inputs",
        phase="evidence-selection",
        defect=check_name,
        check=check_name,
        assertion="EVIDENCE_CHANNEL_MISMATCH",
        evidence=tuple(observations),
        target=TARGET,
        hypothesis=(
            "This input format falls back to generic evidence in the registered entry replay. "
            "Classify the extension in the appropriate existing filename suffix set in options. "
            "Only one literal suffix may be added. Preserve all other bytes including guidance and controls. "
            "The registered check covers the exact byte change, classification and ambiguity together. "
            "Use this one command for all three checks and keep it unchanged. Do not execute the proposed plugin."
        ),
        public=public,
        private=private,
    )


def discover(panel, rows, folder):
    """Group observed mismatches by decision and comparable format, not by task name."""
    grouped = defaultdict(list)
    diagnostics = {}
    for key, row in rows.items():
        spec = panel[key]
        method, suffix = signature(spec)
        if spec["role"] != "discover" or row["input_sha"] != spec["input_sha"]:
            raise ValueError("unbound discovery data")
        if row["original_gate"] is True and row["independent_pass"] is False:
            reason = "gate-grade-disagreement"
        elif row["channel"] is None:
            reason = "no-observed-guidance"
        elif row["channel"] == method:
            reason = "no-mismatch"
        elif row["channel"] != "direct":
            reason = "outside-additive-scope"
        elif not panels_for(panel, method, suffix):
            reason = "missing-independent-panel"
        else:
            reason = "advisory-mismatch"
            grouped[method, suffix].append((row["submission"], row["receipt"]))
        diagnostics[key] = dict(
            reason=reason,
            method=method,
            observed=row["channel"],
            receipt=row["receipt"],
            submission=row["submission"],
        )
    folder.mkdir()
    return [probe(folder, *key, values) for key, values in sorted(grouped.items())], diagnostics


def verify_scope(parent, candidate, method, suffix):
    """Compare to trusted source again before any live host sees the bytes."""
    return verify_bytes(parent, (candidate / TARGET).read_bytes(), method, suffix)


def verify_bytes(parent, proposed, method, suffix):
    """Require the field boundary during grading too, including after a correction."""
    if method not in CHANNELS or method == "direct" or not re.fullmatch(r"\.[a-z][a-z0-9]{0,14}", suffix):
        raise ValueError("invalid channel change")
    expected = describe((parent / TARGET).read_bytes(), method, selectors)
    check(proposed, method, suffix, expected, selectors)
    return digest([TARGET, method, suffix, expected[:2], sha(expected[2])])
