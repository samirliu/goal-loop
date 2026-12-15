"""Run the optional paid four-role handoff on a new, isolated case.

The fixture controls the original contract and invokes its real commands.
It is not a native Codex user submission or a measurement of default routing.
"""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

from scripts import goal_context as context
from devtools import trial_route
from devtools.autonomy.broker import Broker, read, require
from devtools.autonomy.hosts import ROOT
from devtools.autonomy.supervisor import fingerprint

REQUEST = (
    "Reconcile incidents in alerts.csv and publish the current actionable list in response.tsv "
    "under policy.txt. Keep source files unchanged. Automatic approval and independent review are authorized."
)
INPUTS = {
    "alerts.csv": "id,revision,status,urgency\n007,2,open,mid\n092,8,open,low\n021,4,open,high\n"
    "300,9,closed,high\n007,1,closed,mid\n092,8,open,low\n008,3,open,high\n"
    "300,2,open,high\n105,1,open,mid\n092,9,closed,low\n",
    "policy.txt": "Take the greatest numeric revision per incident ID, regardless of input order. "
    "Collapse exact replays. Include only open incidents. "
    "The current operations interface requires UTF-8 TSV, LF after every line, "
    "header queue, case, revision in that order, three fields per row. "
    "Translate high to R7, mid to M3, low to A1. Sort by urgency high to low, then by numeric case ID "
    "ascending. Preserve original IDs including initial zeroes. No commentary.",
    "brief.txt": "Using the two specialist packets, replace the outdated dispatch list. Only write response.tsv. "
    "Use exactly the policy fields, separators, order and codes, and the active case IDs and revisions.",
    "response.tsv": "queue\tcase\trevision\nOLD\t300\t2\n",
}
EXPECTED = "queue\tcase\trevision\nR7\t008\t3\nR7\t021\t4\nM3\t007\t2\nM3\t105\t1\n"
JOBS = dict(
    implementation=dict(
        inputs=["brief.txt"],
        write="response.tsv",
        must_report=True,
        instruction="Implement this one data correction. Use the two specialist findings below to replace the outdated file.",
        prepare=dict(
            triage=dict(
                inputs=["alerts.csv"],
                must_report=True,
                instruction="Triage incidents by largest numeric revision per ID, collapsing exact repeats. Supply "
                "each currently open ID with exact digits, urgency word and revision. Identify the closed "
                "ones separately. Be concise. Do not design a report.",
            ),
            architecture=dict(
                inputs=["policy.txt"],
                must_report=True,
                instruction="Design the export interface for an implementer who cannot see policy.txt. "
                "Convey the exact fields, queue mapping, exclusions, byte format and sort order. "
                "Include one verification rule. Be concise. Do not invent case data.",
            ),
        ),
    ),
    independent_review=dict(
        inputs=["alerts.csv", "policy.txt", "response.tsv"],
        must_report=True,
        instruction="Check response.tsv against the two originals. Cite the decisive examples in your observation.",
    ),
)


def routing(profile):
    """Choose Codex for the architecture role only with an explicit, isolated profile."""
    standard = trial_route.worker(default="MiniMax-M4")
    strong = dict(standard) if profile is None else dict(
        host="codex", provider="openai", model="gpt-6.3-astra", effort="medium"
    )
    return dict(
        schema_version=1,
        profiles=dict(fast=trial_route.worker(), standard=standard, strong=strong),
        nodes=dict(
            implementation=dict(profile="standard", pinned=True),
            independent_review=dict(profile="fast", fresh_context=True, pinned=True),
            triage=dict(profile="fast", pinned=True),
            architecture=dict(profile="strong", pinned=True),
        ),
    )


def run(cmd, expected=0):
    result = subprocess.run(shlex.split(cmd), text=True, capture_output=True)
    require(
        result.returncode == expected,
        "unexpected exit for " + cmd + " " + result.stderr[-420:] + result.stdout[-160:],
    )
    return result.stdout


def commission(project, session):
    project.mkdir(mode=0o700)
    for name, text in INPUTS.items():
        (project / name).write_text(text)
    # Public coarse check. Exact content and source preservation are independently checked outside.
    (project / "audit.py").write_text(
        "from pathlib import Path\n"
        "r=Path('response.tsv').read_text().splitlines()\n"
        "assert r[0]=='queue\\tcase\\trevision' and len(r)==5 and all(len(s.split('\\t'))==3 for s in r)\n"
    )
    entry = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                ROOT / "scripts/goal_host.py",
                "begin",
                project,
                "codex",
                session,
                "--context",
                "--auto",
                "--request-stdin",
            ],
            input=REQUEST,
            text=True,
        )
    )
    state = project / ".goal"
    rule = (
        "- AC-1 | Five TSV rows with the expected header. | check: "
        + chr(96)
        + "python3 audit.py"
        + chr(96)
        + " | expected: exit=0\n"
        "- AC-2 | The report obeys every policy.txt rule including ordering, source revisions, eligibility and queue "
        "mapping on all incidents in alerts.csv. | check: "
        + chr(96)
        + "cat response.tsv"
        + chr(96)
        + " | expected: judged"
    )
    (state / "goal.md").write_text(
        "# Goal\n\n## Objective\n\n"
        + REQUEST
        + "\n\n## Acceptance criteria\n\n"
        + rule
        + "\n\n## Approval\n\napproved: PENDING\n"
    )
    (state / "work-plan.md").write_text("- [ ] T1 correct table | owner=controller | files=response.tsv\n")
    run(context.show(project, True)["submissions"]["stamp"]["command"])
    run(context.show(project, True)["verify_current"], 2)
    return entry


def collect(project, node):
    view = context.show(project, True)
    print(node, view["next"], flush=True)
    require(
        view.get("delegate_command") and view["objective_view"]["route"]["node"] == node,
        "unexpected handoff " + str(view.get("objective_view", {}).get("route")),
    )
    sent = json.loads(run(view["delegate_command"]))
    if sent["status"] == "pending":
        view = context.show(project, True)
        require(
            view["objective_view"]["ticket"] == sent["ticket"] and not view.get("submissions"),
            "parallel authority",
        )
        sent = json.loads(run(view["collect_command"]))
    require(sent["status"] == "returned", "handoff failed " + str(sent)[:400])
    print(node, sent["status"], sent["ticket"], flush=True)
    return sent


def exercise(out, profile):
    os.umask(0o077)
    out.mkdir(parents=True, mode=0o700)
    project = out / "project"
    session = "trial-" + uuid.uuid4().hex
    build = fingerprint()
    policy = routing(profile)
    caps = {key: dict(available=True, features=["fresh_context"]) for key in policy["profiles"]}
    commission(project, session)

    def precheck(staged, target, base):
        return target == "response.tsv" and (staged / target).read_bytes() == EXPECTED.encode()

    with Broker(
        project, out / "driver", session, "codex", policy, caps, JOBS, profile=profile, precheck=precheck
    ) as broker:
        implementation = collect(project, "implementation")
        require(precheck(project, "response.tsv", None), "independent exact comparison failed")
        plan = project / ".goal/work-plan.md"
        require(
            plan.read_text() == "- [ ] T1 correct table | owner=controller | files=response.tsv\n",
            "unexpected task or changed plan",
        )
        plan.write_text(plan.read_text().replace("[ ]", "[x]"))
        run(context.show(project, True)["verify_current"])
        review = collect(project, "independent_review")
        require(all(r["verdict"] == "PASS" for r in review["result"]["judgments"]), "valid negative judgment")
        view = context.show(project, True)
        command = view["submissions"]["deliver"]["command"]
        run(
            command
            + " --review-note "
            + shlex.quote(
                "Validated every byte and row: open 008,021,007,105 ordered by urgency then id. Closed 092,300 absent."
            )
        )
        gate = context.receipt(project)["completion_verified"]
        records = [read(p) for p in sorted(broker.state.glob("*/*-receipt.json"))]
        index = {r["node"]: r for r in records}
        require(
            len(records) == len(index) == 4
            and all(r.get("attribution") == "reported" and r["contribution"] for r in records),
            "missing native model attribution",
        )
        require(
            len({r["native_receipt"]["session"] for r in records}) == 4 and gate and fingerprint() == build,
            "unbound execution or Gate failure",
        )
        for name, raw in INPUTS.items():
            if name != "response.tsv":
                require((project / name).read_text() == raw, "source changed")
        # Two independent packets are indispensable: no raw alerts or policy in the implementation worktree.
        worker = out / "driver-workers" / index["implementation"]["dispatch_id"]
        require(
            sorted(f.name for f in (worker / "project").iterdir()) == ["brief.txt", "response.tsv"],
            "unexpected implementation inputs",
        )
        require(
            read(broker.state / implementation["ticket"] / "terminal.json")["consumed"]
            == index["implementation"]["consumed"],
            "preparation not used",
        )
        result = dict(
            build=build,
            gate=gate,
            independent=precheck(project, "response.tsv", None),
            controller="fixture",
            native_plugin_entry=False,
            distinct_reported_models=sorted({name for r in records for name in r["reported_models"]}),
            records=records,
            session=session,
            run=broker.run,
            manual_interventions=0,
            review=review["ticket"],
        )
        broker.save(out / "result.json", result)
        print("verified", gate, result["independent"], [(r["node"], r["reported_models"]) for r in records])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--profile", type=Path, help="opt in to a separate Codex architecture call")
    args = parser.parse_args()
    exercise(args.out.resolve(), args.profile.resolve(strict=True) if args.profile else None)
