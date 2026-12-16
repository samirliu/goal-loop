# Objective execution experiments

A normal, finite objective works with the installed runtime alone. This directory
contains opt-in drivers for repeated inputs, scoped native calls, and development
on an isolated copy. Each action still follows the current execution map and
every delivery still goes to its original Gate. The drivers do not install login
services, publish releases, edit host trust, or activate a candidate.

Use a trusted checkout, private scratch storage outside it, and dedicated host
profiles. Live commands use real inference and the configured provider allowance.
The desktop experiments use macOS, cc-haha, Bun and the provider entries in the
selected profile. Browser exercises also need local Chrome and Playwright.
Run the examples from the top of the repository. Use a new output path for each
new submission. For recovery, keep the original operation and directory.

### Choose a cc-haha test route

The ordinary launcher, raw desktop turns, archive, worker and self-improvement
experiments share a local default. Use names from an existing cc-haha provider in
`~/.config/goal-loop/trials.json`. Keep the file private. It contains no
credentials or network address. A minimal configuration has `provider` and
`model`. This example also declares how the provider reports the raw model ID.

```json
{
  "provider": "Local_Custom",
  "model": "go/deepseek-v4.1-flash",
  "reported": "deepseek-v4.1-flash",
  "fallback_429": "Inkling-2-Mini"
}
```

The default without a file is `MiniMax-M3.1-Flash`. The optional `reported`
value must be the requested name or that same name without its prefix. The
driver binds the selected provider, a digest of its endpoint and the exact
request and response names. Keep the raw names when checking attribution.
The trial pins roles in a private copy of the profile so a version experiment
can hold the model constant. This does not edit daily role mappings.
For a direct Bun turn, a complete `turn-request.json` model and provider pair
takes precedence. Otherwise the driver resolves defaults against the desktop's
`CLAUDE_CONFIG_DIR` before connecting. Check the selected model and provider ID
offline with `echo '{}' | python3 -I devtools/trial_route.py`.

For a new, independent trial use `--model` on the ordinary or panel command.
After a 429, `--model Inkling-2-Mini` selects the example's named backup.
No running comparison silently switches models. A fallback uses a new output
directory and a separate comparison with fresh inputs, preserving the original
denominator. The environment variables `GOAL_TRIAL_PROFILE` (the directory
containing `cc-haha/`), `GOAL_TRIAL_PROVIDER`, `GOAL_TRIAL_MODEL` and
`GOAL_TRIAL_REPORTED_MODEL` replace the entire local selection when any one
is set. Supply a consistent set when overriding the profile.

## Exercise an ordinary objective

```sh
umask 077
lab="$(mktemp -d /private/tmp/goal-trial.XXXXXX)"
python3 -B -m devtools.ordinary_holdout "$lab/materials"
python3 -B devtools/cc_haha_live_task.py run "$lab/materials/A" "$lab/accounting" --ordinary --mapped-shell
```

A contains transfers, B an offline interface, D dated decisions. Each receives
an original request and raw files without a supplied check. E is the separate
multi-batch reuse exercise with a supplied verifier. The launcher's mapped
shell option steers calls to the project-bound operations. It never grants
additional host permissions. Inspect `result.json`, `independent-result.json`,
and the project ledger. A missing host close, an independent grade failure
and a request for permission have different meanings.

For the Codex development bridge, build a separate package and use a signed-in,
isolated, hook-free Codex profile. A run with `--entry native` requires a
separate installation and trusted hooks for that actual package. A bridge
receipt earns only `bridge_qualified`. The controller check also verifies
the original project, thread, prompt, final tool result, final response and
current bytes. A review continuation has exactly one bound return link.
The default external reviewer runs through cc-haha when `--review-model`
is given. To use an independent, read-only Codex review, also supply
`--review-host codex --review-profile "$CODEX_REVIEW_PROFILE"` with a separate
hook-free profile and choose an available Codex review model. The original
commission must authorize that review. No reviewer is added by default.

```sh
python3 -BI adapters/codex/build.py --output "$lab/market"
python3 -B -m devtools.codex_live_task "$lab/materials/D" "$lab/writing" \
  "$lab/market/plugins/goal-loop/runtime" "$CODEX_EXPERIMENT_PROFILE" \
  --entry bridge --model "${CODEX_EXPERIMENT_MODEL:?select a Responses-compatible model}" \
  --review-model "$(python3 -B -c 'from devtools import trial_route; print(trial_route.model())')"
```

## Run one case

Run from the repository root on a Mac with the matching provider configured.
Choose a fresh ID for a new commission. Keep the control directory outside the
repository. The following commands generate a configuration without starting a task.

```sh
python3 -B - <<'PY'
import json
from pathlib import Path
from devtools import trial_route
from devtools.autonomy.supervisor import ROOT, fingerprint, tree
case = ROOT/'devtools/live_cases/refunds'
model = trial_route.model()
config = dict(schema_version=1, id='refund-pilot', mode='continuous',
              objective=json.loads((case/'task.json').read_text())['objective'],
              authorization_ref='local:refund-pilot', evaluation_ref='local:refund-grade',
              build=fingerprint(), model=model, review_model=model,
              continuation=dict(trigger='approved-case', max_inputs=1),
              inputs=[dict(key='refunds', ref=str(case), sha=tree(case))])
with Path('/tmp/refund-pilot.json').open('x') as f:
    json.dump(config, f)
PY
```

```sh
python3 -B -m devtools.autonomy start --config /tmp/refund-pilot.json
python3 -B -m devtools.autonomy status --id refund-pilot --json
python3 -B -m devtools.autonomy history --id refund-pilot --json
```

The submitted text comes from `config.objective`. The example explicitly chooses
the fixture's instructions. The driver binds the operation, input, build and
prompt digest to the receipt. An older result without this binding cannot
settle a new commission. No authority is inferred from the fixture text.

Use `pause`, `resume` or `stop` with the same `--id`. Status includes
the control directory, submission and model receipts, and unresolved operations.
A finished campaign may have failed deliveries. A stop persists. A pause during
a model call requests interruption. If no definitive receipt exists, the operation
stays unresolved and resume cannot automatically redispatch it. Do not resubmit
it under another ID to work around that check. Logs and isolated host profiles
can contain sensitive data. Keep the entire control directory private.

An explicit native spending-limit error settles the failed ticket and pauses a
running campaign in `waiting_quota`. The operation, workspace and remaining
input allowance survive a restart. Confirm quota is available before using
`resume`. This permits new inputs. It does not resend a terminated request or
publish its unfinished files. A revoked ticket cannot pause a newer control
revision. A worker that hits a confirmed limit cannot retry or fall back to
another provider. A temporary overload has a separate retry policy. The
provider and host can perform their own retries before returning an error.

For event-driven runs, change the trigger to `confirmed-batch` and set
`continuation.inbox` to an existing absolute directory. Atomically publish
`<key>.json` there with exactly the approved `key` and `sha` for the case.
After admission the operation survives removal of that notification. Recovery
checks outstanding receipts first. After pause or stop, status and history
may reconcile late receipts under the owner lock without restarting work.
An idle watcher uses no inference. The finite list of allowed cases stays frozen.
The process exits at the configured count. Input files cannot add model calls
beyond the approved cases or authorize shell commands.

## Authorize recurring input

Version 2 takes authorized input directories and snapshots the actual input
bytes. The independent grader, source policy, output directory, engine and
request are bound outside the project. The example generator creates only a
private demonstration. `init` makes no model request.

```sh
python3 -B -m devtools.continuous_trials "$lab/archive" init
export GOAL_AUTONOMY_HOME="$lab/archive/control"
python3 -B -m devtools.autonomy enroll --config "$lab/archive/campaign.json" --foreground
```

The foreground driver first waits in `ready`. In the host pointed at the
same control home, open `$lab/archive/station` and submit the exact
`objective` in the configuration through the ordinary Goal Loop entry.
A private host profile can also point at the control home with
`goal-loop-campaigns.json` containing `{"version":1,"home":"/absolute/control"}`.
An ordinary ledger takes precedence. An edited objective does not match this
registration. Issuing `start` on a reviewed configuration explicitly authorizes
it from the command line. Use the enrollment path to exercise native registration.

From a second terminal with the same `lab` and `GOAL_AUTONOMY_HOME`, publish
the samples and inspect the receipts.

```sh
python3 -B -m devtools.continuous_trials "$lab/archive" north
python3 -B -m devtools.continuous_trials "$lab/archive" north-again
python3 -B -m devtools.continuous_trials "$lab/archive" lake
python3 -B -m devtools.autonomy status --id archive --json
python3 -B -m devtools.autonomy stop --id archive --json
```

A confirmation binds the source, batch, revision and content hash. A repeated
confirmation cannot start a second operation. A changed digest for the same
revision is a conflict. Run `serve --id archive` on the same control home after
a supervisor interruption. It consumes outstanding receipts first, even if the
original marker disappeared. Publication requires a current authorization and
a verified receipt. A paused or stopped owner cannot publish a late result.
The v2 archive driver supports an authorized file batch with a fixed rubric.
A new domain needs an input and evaluation contract. Free-form text cannot
authorize an arbitrary background service.

New batch dispatches use version 4. The supervisor verifies inbox isolation,
scheduling restrictions and publication authority. The worker and reviewer
check only the current snapshot against the original business requirements.
They cannot certify future publication, deduplication or continued monitoring.
Before native work, the launcher probes the actual macOS sandbox and checks
the isolated scheduling policy. The supervisor checks `batch-boundary.json`
against this operation, snapshot, request and policy before publishing.
Missing proof withholds publication. Earlier dispatches retain their original
prompt and receipt rules during recovery.

The complete restart and cancellation rehearsals use new workspaces.

```sh
python3 -B -m devtools.continuous_live "$lab/resume"
python3 -B -m devtools.continuous_live "$lab/interrupt" --stop-in-flight
python3 -B -m devtools.continuous_live "$lab/codex-entry" --codex-bridge-profile "$CODEX_EXPERIMENT_PROFILE"
```

The last command registers and stops through an explicit live Codex thread.
The batch workers still run in cc-haha.

## Delegate an approved action

An opt-in `goal-loop-routing.json` in the host profile supplies `routing`
and `capabilities`. The profile may add project overrides in `projects`,
keyed by absolute project path. `GOAL_LOOP_ROUTING_FILE` selects an additional
trusted layer. Project content cannot grant a route. Follow the
[policy schema](../../docs/architecture/continuous-self-improvement.md#routing).
A policy describes choices. A separate foreground driver actually starts work.

For a live run put this configuration in a new owner-only file (mode 0600)
outside the project and driver storage. Replace the example IDs and paths. Use
`python3 -BI scripts/goal_install.py fingerprint` for the exact build. The
session file in `.goal/evidence/host` identifies the active backend, session
and run. Use the same routing and capabilities as the frozen host policy.

```json
{
  "schema_version": 1,
  "build": "actual-runtime-sha256",
  "project": "/absolute/project",
  "private": "/absolute/private-driver-state",
  "session": "active-session",
  "backend": "claude",
  "run": "active-run",
  "routing": {
    "schema_version": 1,
    "profiles": {"worker": {"host": "cc-haha", "provider": "configured-provider-id", "model": "configured-model"}},
    "nodes": {"implementation": {"profile": "worker", "pinned": true}}
  },
  "capabilities": {"worker": {"available": true}},
  "jobs": {
    "implementation": {
      "inputs": ["cargo.csv"], "write": "summary.csv", "must_report": true,
      "instruction": "Sum accepted pallets by depot. Preserve depot codes and sort ascending."
    }
  }
}
```

```sh
python3 -B -m devtools.autonomy attach --config /absolute/driver.json
```

Use short canonical paths for Unix sockets on macOS. Set `codex_profile`
to a dedicated hook-free test profile when a Codex worker is needed. The host
keeps its ordinary controller. A matching decision exposes `delegate_command`,
an in-flight ticket exposes `collect_command`, and a returned file must be
verified. Refresh the map after each result. A lost reservation without a
confirmed dispatch needs reconciliation. A collector cannot launch new work.
Unknown terminal status, mismatched scope and unapproved routes never grant
adoption. Stop the foreground driver after the operation settles.

A job may register one write target. With an attached driver and a pinned
implementation node, that file is reserved for the assigned worker during
drafting. The controller can prepare and stamp the contract, preserve the
required baseline, then follow the current delegation command.
Preparatory triage, diagnosis, architecture
and test design may run on independent read-only copies. Independent judged
review receives scoped inputs and a fresh context. Native coverage and visual
review still follow their dedicated entry. The per-node routing vocabulary is
larger than the set of live job types. Declaring a node cannot switch the model
of a running message. The archive driver only maps implementation and review
aliases in its isolated cc-haha profile.

```sh
python3 -B -m devtools.delegated_live "$lab/real-controller"
python3 -B -m devtools.node_trials "$lab/roles"
python3 -B -m devtools.wait_trials "$lab/wait" "$PWD"
```

The first exercise uses a real ordinary controller and a separate writer.
The second uses a fixture controller and four independent role sessions.
The selected cc-haha trial model handles all four when a local default is set.
Check `distinct_reported_models` before interpreting a run as a multi-model
experiment. For an explicitly authorized Codex architecture call, append
`--profile "$CODEX_EXPERIMENT_PROFILE"` to the second command. Without a local
selection, the legacy cc-haha role defaults are Flash and M4. The third
exercise injects a Stop during real native work. Keep these evidence classes
separate.

## Develop and assess a candidate

### Audit without launching a developer

Use an unused output directory and existing private experiment exports at
their original paths. The audit reads the supplied histories and runs only
registered local regression tests from the trusted checkout.

```sh
python3 -B -m devtools.self_improvement_trials "$lab/audit" \
  --audit-only --history "$lab/accounting" "$lab/wait"
```

`episodes.json` keeps one row per decision and defect, with the original
submission, build, phase, action, consequence, evidence digest and available
reproducer. Several real failures in one submission remain visible. Importing
the same receipt twice earns no extra support. `independent_submissions`
counts affected submissions for each defect. Its counts can overlap.
`opportunities.json` records what the history catalog could replay on the
current build. Empty selection means the catalog found nothing eligible.
The panel below can test a separate set of ordinary controller changes.

A disagreement between the Gate and a grader needs investigation of both.
A permission request disqualifies zero-intervention delivery even when nobody
answered. Provider refusal, a real second dispatch on the refused route and
unobserved model identity have different meanings. For a repeated check the
reader requires bound tool calls, unchanged artifacts and matching named
failures. A shrinking failure set earns no repeat penalty.
On completed, route-bound sessions the audit can recover individual HTTP 429
or timeout observations from local traces. A truncated, checksummed preview
can establish a host error but leaves `verified_request=false`. These
service observations cannot commission a plugin change, prove quota exhaustion
or remove elapsed time from the comparison. Missing traces leave this
diagnostic incomplete.

### Reproduce a scoped repair from history

```sh
python3 -B -m devtools.self_improvement_trials "$lab/proposal" --history "$lab/wait"
```

Only pass trusted, explicitly approved experiment exports. Supply earlier
decision directories with `--previous` to exclude already consumed evidence.
The finite catalog reproduces registered failures before selecting work.
A fixed parent with no reproduced loss waits. The current writable repair
exercise in history mode targets the pending-work predicate. The catalog
also checks for an output accidentally frozen as a checker, attempts to repair
a frozen failing checker, and a checker reading a ledger copy of the input.
For a settled registered run it also pairs each failed review with the actual
group check and native reply. A green check that omits the outstanding review
is a latency signal. Repeated calls in one submission count as one independent
opportunity, even when the final delivery passed. These diagnoses cannot authorize changes
to the approval or delivery rules. The developer sees a narrow copy,
a public reproducer, and the allowed inputs. The independent grader stays
outside. The grader checks the change boundary and positive and negative
behavior. The external validator uses a macOS sandbox and GNU awk.

The handoff exercise runs a local worker round trip on the parent before any
model dispatch. An incompatible driver, a skipped prerequisite or an unavailable
write scope leaves a waiting record. That record does not consume the loss.
Before launching the developer the driver archives the install inputs, adapters,
test suite and developer tools in `sources/<digest>` and freezes the list of
protected tests. The validator rejects changes even if the installed plugin
fingerprint stayed the same. Older replays report `validation_frozen=false`.

`decision.json` records development. A qualified change also produces an
isolated evaluation directory with the E0 build, E1 replay, protected tests
and a retain-parent decision. New real business evidence and compatibility
are evaluated separately. No example modifies the active installation or
automatically switches versions. A manually triggered Stop only proves that
specific recovery path. A candidate passing the replay alone has no adoption
authority.

### Run a panel until the supported work is exhausted

Use a private directory and a stable checkout. This foreground experiment
uses real cc-haha sessions on the [selected route](#choose-a-cc-haha-test-route).
With the supplied panel
it can launch two discovery jobs and, per distinct repair, one development
job and four business jobs. Each job can include its own reviews.

```sh
umask 077
lab="$(mktemp -d /private/tmp/goal-improve.XXXXXX)"
python3 -B -m devtools.evidence_holdout "$lab/panel"
python3 -B -m devtools.self_improvement_trials "$lab/run" --panel "$lab/panel" --until-idle
```

Omit `--until-idle` for one repair or use `--max-changes N` for a smaller
explicit allowance. Each distinct opportunity can be tried once on the frozen
parent. The process exits after draining the panel, a blocking condition,
rejection or an eligible proposal. It never watches unrelated user projects.
Generate the alternate reconciliation pair with `--reserve` only when preparing
a **new** panel. Preserve every original result. Never substitute a new task
into a failed comparison.

* The owner provides trusted `task.json`, `project/` and `grade.py` files per
  case. A grader runs as owner code. Never accept one from a developer session.
  `panel.json` specifies the input, family, expected form of evidence, and role
  (`discover`, `affected` or `neighbor`). A case has one input, named outputs,
  and no supplied check. Only the original request and input go to the worker.
* `--observations DIR` can supply complete owner-approved ordinary sessions at
  `DIR/<discovery key>` or `DIR/baseline-<discovery key>`, never both.
  A JSON file can instead map every discovery key to its original absolute
  session directory. An index avoids copying or relocating bound receipts.
  The original prompt, inputs, grader, model, installed
  version, transcript, native events, Gate, and current bytes are checked again.
  Older observations can nominate a loss. A fresh reproduction on the current
  parent is required before development.
* Supply `--prior-panel RUN1 RUN2` with earlier experiment directories to retire
  a frozen pair, even when a previous comparison stopped before the last call.
  A matching request, source or family disqualifies the affected group.
  The driver does not scan other workspaces for prior exposure.
* The native transcript can establish delivery of an evidence hint by a
  verified tool return. For hosts that inject the hint before the first tool,
  the driver can also verify the initial request and response against the
  session and tool receipts. Missing evidence stays unknown. Receiving advice
  alone cannot prove the model followed it or improved delivery.
* A discrepancy between a received generic hint and the registered evidence
  method can authorize one literal extension in `scripts/goal_evidence.py`.
  The independent verifier reconstructs allowed bytes. A changed checker,
  driver, control, sibling file or executable expression fails closed. Other
  changes still need their own authority and independent tests.
* Read `diagnosis.json`, `development-N/decision.json`, `check-N/verdict.json`
  and `assessment-N.json` in that order. The latter joins fresh parent and
  candidate runs on identical held-out inputs, with the call order reversed
  on the neighbor. A changed hint can pass E2 while the preselected delivery
  gain remains unproven. Missing receipts never establish a gain.
* Use `touch "$lab/run/STOP"` from another terminal to withdraw the commission.
  Keep the marker. A cancelled native session leaves a cancellation receipt
  and earns no delivery credit. A permission request, quota failure or uncertain
  return holds further dispatch. Inspect the intent, hold or cancellation and
  the original session before authorizing any new work.
* Panel mode writes progress to standard error. Read the single JSON result
  on standard output. Exit 2 with `stopped`, `pending-reconciliation` or
  `waiting_quota` means the experiment did not settle. A confirmed spending
  limit holds the operation. An ordinary transient overload is insufficient
  to establish a spending limit. An invalid invocation can also exit 2
  without a result. Inspect each decision even on exit 0.
* Reopen a completed or interrupted experiment with the exact original command
  and unchanged inputs. A single owner holds the lock. Paid calls with an
  existing intent require their receipt. Lost returns do not trigger retries.
  A cached protected replay still requires the original development result,
  source, patch, tests and grader. An abnormal exit leaves a hold even if a
  result file appeared. Keep the original evidence for reconciliation.
  No result changes the checkout, default installation, trust or active engine.

### Measure one ordinary efficiency change

Prepare a fresh owner-reviewed panel. The small extension panel above
cannot establish an efficiency gain. Each `panel.json` key names a directory
with `project/<input>`, `task.json` and a trusted independent `grade.py`.
Each definition has `role`, `family`, `input` and `method` (`recompute`,
`source` or `browser`). The task names its source in `objective`, declares
`files` and has `checks: []`. Supply at least two discovery cases, then at
least ten different held-out cases across three or more other families.
Mark one or more held-out cases `affected` and at least one `neighbor`.
The owner checks semantic novelty and supplies every previous exposed panel.
The driver checks exact source and request digests and family overlap.

```sh
python3 -B -m devtools.self_improvement_trials "$lab/measure" \
  --efficiency --panel "$lab/fresh-panel" --observations "$lab/exports.json" \
  --prior-panel "$lab/earlier-exposed-run" --model go/deepseek-v4.1-flash
```

Omit `--prior-panel` for a first experiment. Without `--observations` the
driver pays for one ordinary session per discovery case. Ten complete
pairs with archived discovery use one development session and twenty
business sessions. Each can invoke independent reviewers.

The driver selects one reproducible action supported by two distinct
qualified submissions on a comparable build. The developer may choose
predefined fragments in one empty list in `assets/ordinary-advice.json`.
The default lists are empty. Four choices affect initial reading,
work-plan ordering, check format and repeat diagnosis. Two concern the
handoff to the independent reviewer.
The developer receives the JSON and a public checker. The protected validator
checks the entire byte difference before running isolated tests. A shorter
review invitation earns credit only when the native dispatch and independent
review transcript prove delivery of the complete protected assignment.
If the reviewer requested a supplement, both native returns must match
their checksums and reviewer identities. The supplemental verdict must link
to the initial ticket for the same session, run, project and review scope.

#### Measure the cost of handing off a review

`review-copy` measures the controller repeating a long assignment. When
the reader also fetched the contract or its own dispatch in a separate
tool call, the same ticket can support `review-handoff`. Each ticket
nominates one intervention. Repeated calls inside a single submission
cannot qualify one for development.

The `reader-evidence` option gives the mapped controller a header. The
reader still receives the complete protected assignment. Its first tool
can supply the exact approval line of a small contract and the dispatch
record for its own ticket. The reader can independently inspect more
evidence. Neither document proves the product meets its requirements.
Only a verified marker from the bound contract can be shown. Large
contracts and ambiguous or absent markers require direct inspection.
Codex keeps its native dispatch message and can use the same evidence
at readiness. The paired field driver currently measures cc-haha.

Ordinary corrections for a missing PASS citation receive these excerpts even
with the trial switches off. Correcting a quote alone adds no such material.
When a positive row omits its file, leaves it empty or supplies `null`,
the reader can reassess the exact quoted clause. This lets the reader report
a defect or insufficient evidence without losing other valid rows. Every
PASS still requires an inspected file. A passing boundary example belongs
in `observation` with `counterexample=null`. A real counterexample still
blocks delivery even when the reviewer also wrote PASS.

The host saves the readiness timestamp and all shown file hashes in one
write. A retry can publish the same interrupted dispatch. Changed evidence
invalidates the review. Both the invitation and the child assignment use
the persisted ticket. For historical revisions, the evaluator recognizes
the exact original pre-save ordering of `receipt`, `changed` and `obligations`
on the controller side only. The reader must still have received the exact
persisted assignment.

The evaluator matches each child call and result to its parent call,
reviewer, transcript and native event. The `review_counts` section reports
initial reviews, packets received, additional contract and dispatch reads,
tool counts, supplemented reviews and missing-file corrections. A dispatched
reader with a partial trace leaves the action unverified, even if another
review succeeded. A prepared ticket without a native reader is excluded.
Every initial candidate handoff must
provide the bound evidence. A qualifying change must eliminate the extra
fetch on an affected case, reduce total such reads and avoid any increase
in supplements for a PASS missing its file. The delivery criteria still apply.

Use three diagnostics to distinguish fewer tool calls from less work.
`project_rereads` counts successful reads or searches of files already
supplied in full, which can be appropriate when checking context.
`followup_tool_turns` counts distinct assistant messages issuing tools after
readiness. `evidence_only_turns` counts the subset spent exclusively fetching
the contract or dispatch. Parallel tools in a single response count once
for turns. If message identity is unavailable, the turn counts are unknown.
These diagnostics do not change the registered primary measure or thresholds.

#### Check draft criteria before approval

For ordinary goals the controller uses the initial observation of the named
outputs. The cc-haha process receipt and Codex's adopted prompt supply that
observation for their respective hosts. When a draft check spans multiple
lines, the edit handoff points to the affected AC before suggesting a stamp.
Move the assertions into a check script and keep its invocation on one line.
The original Gate still checks direct submissions.

When the request explicitly requires running an existing checker before
and after the edit, keep its exact command in the contract. A missing
required checkpoint must be resolved before freezing the draft. In both
ordinary hosts, the next action after approval is `verify-initial-checkpoint`
until the starting revision has been observed. Use `verify_current` then
and after the repair. A witnessed native check against the original inputs
already supplies the baseline. The draft smoke alone cannot supply it.

When authorized, exercise checks on the first draft of a new file. Compute
expected results independently from the original sources. A failure that
only reports a missing new output cannot calibrate a newly authored inline
program that names it. The contract stays pending for correction. Preserve
user-provided checks and required before-edit failures. An intentional red
baseline uses `| initial: fail |` before `check:` and must still pass at
delivery. These checks cannot prove that a draft and its checker do not
share a business error. Keep the independent review and external grader.

#### Decide whether to retain the parent

`commission.json` freezes the cases, primary measure and guards before
development. The field plan binds the resulting builds before the first
business call. Parent and candidate take turns going first. Read
`assessment-1.json` for the matched actions, times and quality counts.
Each side's time per qualified delivery is total measured elapsed time
over all cases divided by qualified deliveries. Eligibility requires a
verified change on an affected case, at least 10% less time, no decrease
in independent passes (`I`), qualified deliveries (`Q`) or zero-intervention
qualified deliveries (`Z`), and no such loss on any protected neighbor.
`timing` counts faster, slower and tied pairs where both deliveries
qualified. The leave-one-out range shows how sensitive the aggregate gain
is to each pair. It never changes the decision or supplies a confidence level.
Missing proof cannot earn adoption. Even an eligible result leaves
`activated=false`. Recovery, withdrawal and exposure rules above still apply.

[Review handoff experiment](../../docs/evidence/ordinary-review-handoff.md) ·
[Ordinary efficiency experiment](../../docs/evidence/ordinary-decision-efficiency.md) ·
[Live panel results](../../docs/evidence/objective-improvement-panel.md) ·
[Evidence and limits](../../docs/evidence/objective-v23-acceptance.md) ·
[Design and acceptance](../../docs/architecture/continuous-self-improvement.md)

```sh
python3 -B -m unittest tests.test_objective_execution tests.test_worker_handoff \
  tests.test_continuous tests.test_autonomy_driver tests.test_autonomy_evidence tests.test_autonomy_cases \
  tests.test_improvement_cycle tests.test_loss_episodes tests.test_action_trials
```
