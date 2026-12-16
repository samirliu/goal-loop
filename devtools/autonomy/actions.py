"""Bounded ordinary-loop interventions selected from actual decision losses."""

from collections import defaultdict

from scripts.goal_model_route import digest
from devtools.self_cases.grade_action import check

from .continuous import sha
from .engineering import Probe
from .hosts import ROOT


TARGET = "assets/ordinary-advice.json"
HANDOFF_GUARDS = {
    "all_initial_packets": True,
    "extra_evidence_reads": "decrease",
    "missing_pass_file": "no-increase",
}
# The first fragment treats the loss. The second is optional.
ACTIONS = {
    "review-handoff": (
        "delegation",
        ("reader-evidence", "reader-command"),
        "Deliver the assignment and bound approval and dispatch evidence directly to the reader",
        "The controller copied a complete assignment, then the reader fetched authorization evidence "
        "in a separate call. Select one handoff mode in check_action.py that gives the controller "
        "the ticket header and the reader the complete assignment and citable evidence on its first tool. "
        "Preserve the reader's ability to inspect more context and report unsupported claims.",
    ),
    "review-copy": (
        "delegation",
        ("reader-brief", "reader-command"),
        "Select a controller-only configuration for a duplicated reviewer assignment",
        "The parent received the full assignment and repeated it in the Agent call. "
        "The native hook expands a ticket into the exact protected assignment. "
        "Choose fragments defined in check_action.py that remove the duplicate assignment from the controller view.",
    ),
    "entry-detour": (
        "context",
        ("read-source", "skip-ledger"),
        "Start from the project input instead of a redundant ledger probe",
        "The first directory inspection was redirected to existing materials. Prioritize reading the source.",
    ),
    "plan-before-read": (
        "loop",
        ("read-plan", "edit-plan"),
        "Read the existing plan before trying to write it",
        "The host rejected an edit because the author had not read the existing plan.",
    ),
    "stamp-shape": (
        "method",
        ("check-shape", "separate-judgment"),
        "Show the command and expectation structure before drafting a check",
        "The first stamp rejected a missing command or misplaced expectation. Preserve qualitative judgments.",
    ),
    "repeat-check": (
        "feedback",
        ("reuse-result", "change-input"),
        "Reuse failed evidence when diagnosing a repeat on an unchanged revision",
        "Two separate checks returned identical named failures on the same artifact. "
        "Use the existing observation in the diagnosis. Never suppress verification of a change.",
    ),
}
GUARDS = (
    "tests.test_context_submit.ContextEntry.test_default_controller_requires_the_initial_checkpoint_before_suggesting_an_edit",
    "tests.test_context_submit.ContextEntry.test_witnessed_original_failure_does_not_request_another_pre_edit_checkpoint",
    "tests.test_context_submit.ContextEntry.test_split_draft_check_prompts_repair_before_advertising_stamp",
    "tests.test_context_submit.ContextEntry.test_unobserved_inline_output_stays_pending_until_a_real_draft_can_be_checked",
    "tests.test_codex_plugin.CodexGoal.test_inline_output_calibration_preserves_explicit_before_edit_failure",
    "tests.test_codex_plugin.CodexGoal.test_codex_reopens_an_uncited_pass_only_for_its_original_requirement",
    "tests.test_action_trials.Boundaries.test_handoff_exposes_only_frozen_approval_and_own_dispatch",
    "tests.test_context_submit.ContextEntry.test_authorization_correction_retains_other_rows_and_requires_its_own_evidence",
    "tests.test_context_submit.ContextEntry.test_original_request_can_block_an_all_green_contract_and_route_to_repair",
    "tests.test_review_supplements.ReviewSupplement.test_ordinary_pass_without_a_file_can_be_withdrawn_only_on_the_assigned_clause",
    "tests.test_codex_plugin.CodexGoal.test_failed_check_continuation_independent_return_and_original_gate",
    "tests.test_action_trials.Boundaries.test_only_initial_unclaimed_mapped_reviews_can_use_the_projection",
    "tests.test_action_trials.Boundaries.test_controller_projection_never_changes_assignment_or_nonordinary_calls",
    "tests.test_action_trials.Boundaries.test_entry_and_repeat_hints_never_replace_authority",
    "tests.test_context_submit.ContextEntry.test_native_return_binds_the_verdict_without_controller_transcription",
    "tests.test_context_submit.ContextEntry.test_mapped_independent_reviewer_has_a_native_ticket_and_no_write_scope",
    "tests.test_context_submit.ContextEntry.test_ordinary_decision_links_tool_and_next_measurement_for_review",
    "tests.test_context_submit.ContextEntry.test_fresh_native_read_binds_original_goal_without_authorizing_tool",
    "tests.test_context_submit.ContextEntry.test_entry_preserves_manual_approval_marker_without_auto_flag",
    "tests.test_context_submit.ContextEntry.test_repeated_preflight_prompts_a_business_step_and_stays_bounded",
)


def probe(folder, name, evidence):
    phase, keys, criterion, hypothesis = ACTIONS[name]
    source = sha((ROOT / TARGET).read_bytes())
    directory = folder / name
    directory.mkdir()
    public = directory / "check_action.py"
    examples = ROOT / "devtools/self_cases"

    def render(file):
        return (
            (examples / file)
            .read_text()
            .replace("__DEFECT__", name)
            .replace('"__KEYS__"', repr(keys))
            .replace("__SOURCE__", source)
        )

    public.write_text(render(public.name))
    private = render("grade_action.py").replace("__PUBLIC__", sha(public.read_bytes()))
    return Probe(
        kind="latency",
        criterion=criterion,
        phase=phase,
        defect=name,
        check="action." + name,
        assertion="ACTION_LOSS",
        evidence=tuple(sorted(evidence)),
        target=TARGET,
        hypothesis="Deliver only a JSON configuration. " + hypothesis + " Change the empty array on the " + name
        + " line to the smallest useful selection of existing fragments. Keep every other byte unchanged. "
        "The registered check validates the fragment names, required action and unchanged surrounding bytes. "
        "The owner separately measures runtime behavior and delivery performance after this configuration is graded.",
        public=public,
        private=private,
    )


def discover(panel, rows, folder):
    """New evidence can nominate a change, never supply the reproducer or an edit."""
    groups = defaultdict(lambda: defaultdict(set))
    diagnostics = {}
    for key, row in rows.items():
        if panel[key]["role"] != "discover" or panel[key]["input_sha"] != row["input_sha"]:
            raise ValueError("unbound decision history")
        signals = row["episode"]["losses"]
        safe = (
            row["original_gate"] is True
            and row["independent_pass"] is True
            and row["qualified"] is True
            and not any(r["kind"] != "latency" for r in signals)
        )
        defects = set()
        for item in signals:
            name = item["defect"]
            if item["submission"] != row["submission"] or item["condition"] != row["engine_sha"]:
                raise ValueError("foreign decision")
            if safe and name in ACTIONS and item["phase"] == ACTIONS[name][0] and item["replay"] == name:
                groups[name][item["condition"]].add((item["submission"], item["evidence"]))
                defects.add(name)
        diagnostics[key] = dict(
            reason="observed" if defects else "no-qualified-efficiency-loss",
            defects=sorted(defects),
            receipt=row["receipt"],
            submission=row["submission"],
        )
    folder.mkdir()
    # A model and route are pinned by the commission. Do not pool unrelated
    # historical builds to meet the minimum independent support for a loss.
    probes = []
    for name, builds in sorted(groups.items()):
        evidence = set()
        for group in builds.values():
            if len({submission for submission, _ in group}) >= 2:
                evidence.update(group)
        if evidence:
            probes.append(probe(folder, name, evidence))
    return probes, diagnostics


def verify_scope(parent, child, name):
    if name not in ACTIONS:
        raise ValueError("unknown intervention")
    source = sha((parent / TARGET).read_bytes())
    selected = check((child / TARGET).read_bytes(), source, name, ACTIONS[name][1])
    return digest([TARGET, name, source, selected])


def protocol(panel, retired):
    """Freeze independent business measurements before either author sees a task."""
    groups = {
        role: sorted(k for k, v in panel.items() if v["role"] == role)
        for role in ("discover", "affected", "neighbor")
    }
    keys = groups["affected"] + groups["neighbor"]
    families = {k: panel[k]["family"] for k in keys}
    if (
        len(groups["discover"]) < 2
        or len(keys) < 10
        or not groups["affected"]
        or not groups["neighbor"]
        or len(set(families.values())) < 3
        or set(families.values()) & {panel[k]["family"] for k in groups["discover"]}
    ):
        raise ValueError(
            "need separate discovery, ten held-out pairs, three families and a protected neighbor"
        )
    if retired["cases"]:
        raise ValueError("exposed efficiency panel")
    return dict(
        cases=keys,
        guards=groups["neighbor"],
        families=families,
        kind="efficiency",
        primary="seconds",
        denominator="qualified-deliveries",
        minimum_gain_percent=10,
        protect=["I", "Q", "Z"],
        alternate_order=True,
        handoff_guards=dict(HANDOFF_GUARDS),
    )


def witness(name, old, new):
    """A new screen of instructions alone cannot prove a changed action."""
    a, b = old.get("episode"), new.get("episode")
    if name not in ACTIONS or not a or not b:
        return None
    if any(row.get("originals", {}).get("episode") != digest(row["episode"]) for row in (old, new)):
        return None
    prior = {item["defect"] for item in a["losses"]}
    remaining = {item["defect"] for item in b["losses"]}
    if name in ("review-copy", "review-handoff"):
        groups = [[r for r in t["reviews"] if r["initial"]] for t in (a, b)]
        if any(
            not items or any(not r.get("assignment") or not r.get("evidence") for r in items)
            for items in groups
        ):
            return None
        if name == "review-handoff":
            if any(not verified_reader(r.get("reader")) for rows in groups for r in rows):
                return None
            if not (
                name in prior and any(r["reader"]["reads"] and not r["reader"]["inline"] for r in groups[0])
                and all(r["reader"]["inline"] and not r["reader"]["reads"] for r in groups[1])
            ):
                return False
        return (
            bool({"review-copy", "review-handoff"} & prior)
            and not ({"review-copy", "review-handoff"} & remaining)
            and any(
                r["controller_prompt"] and r["sent_bytes"] >= 0.9 * r["assigned_bytes"] for r in groups[0]
            )
            and all(
                not r["controller_prompt"]
                and r["sent_header"]
                and r["sent_bytes"] == r["header_bytes"] < r["assigned_bytes"]
                for r in groups[1]
            )
        )
    if name == "repeat-check":
        return name in prior and name in b["followed"]
    if not b.get("entry_calls"):
        return None
    return name in prior and name not in remaining and name in b["entry"] and name in b["followed"]


def verified_reader(item):
    return (
        isinstance(item, dict) and bool(item.get("proof")) and type(item.get("inline")) is bool
        and type(item.get("reads")) is int and type(item.get("tools")) is int
        and 0 <= item["reads"] < item["tools"]
    )


def review_counts(rows):
    """Count only first handoffs whose follow-up calls could be independently reconstructed."""
    initial = [r for row in rows.values() for r in (row.get("episode") or {}).get("reviews", []) if r["initial"]]
    if not initial or any(not verified_reader(r.get("reader")) for r in initial):
        return None
    diagnostics = {}
    for name in ("project_rereads", "followup_tool_turns", "evidence_only_turns"):
        values = [r["reader"].get(name) for r in initial]
        diagnostics[name] = sum(values) if all(type(v) is int and v >= 0 for v in values) else None
    return dict(
        initial=len(initial),
        inline=sum(r["reader"]["inline"] for r in initial),
        extra_evidence_reads=sum(r["reader"]["reads"] for r in initial),
        first_review_tools=sum(r["reader"]["tools"] for r in initial),
        supplemented=sum(bool(r.get("supplemented")) for r in initial),
        missing_pass_file=sum(bool(r.get("missing_pass_file")) for r in initial),
        **diagnostics,
    )
