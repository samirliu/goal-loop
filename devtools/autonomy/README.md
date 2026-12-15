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

```sh
python3 -BI adapters/codex/build.py --output "$lab/market"
python3 -B -m devtools.codex_live_task "$lab/materials/D" "$lab/writing" \
  "$lab/market/plugins/goal-loop/runtime" "$CODEX_EXPERIMENT_PROFILE" \
  --entry bridge --model gpt-6.3-astra --review-model MiniMax-M3.1-Flash
```

## Run one case

Run from the repository root on a Mac with the matching provider configured.
Choose a fresh ID for a new commission. Keep the control directory outside the
repository. The following commands generate a configuration without starting a task.

```sh
python3 -B - <<'PY'
import json
from pathlib import Path
from devtools.autonomy.supervisor import ROOT, fingerprint, tree
case = ROOT/'devtools/live_cases/refunds'
config = dict(schema_version=1, id='refund-pilot', mode='continuous',
              objective=json.loads((case/'task.json').read_text())['objective'],
              authorization_ref='local:refund-pilot', evaluation_ref='local:refund-grade',
              build=fingerprint(), model='MiniMax-M3.1-Flash', review_model='MiniMax-M4',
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
    "profiles": {"worker": {"host": "cc-haha", "provider": "minimax", "model": "MiniMax-M4"}},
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

A job may register one write target. Preparatory triage, diagnosis, architecture
and test design may run on independent read-only copies. Independent judged
review receives scoped inputs and a fresh context. Native coverage and visual
review still follow their dedicated entry. The per-node routing vocabulary is
larger than the set of live job types. Declaring a node cannot switch the model
of a running message. The archive driver only maps implementation and review
aliases in its isolated cc-haha profile.

```sh
python3 -B -m devtools.delegated_live "$lab/real-controller"
python3 -B -m devtools.node_trials "$lab/roles" --profile "$CODEX_EXPERIMENT_PROFILE"
python3 -B -m devtools.wait_trials "$lab/wait" "$PWD"
```

The first exercise uses a real ordinary controller and a separate writer.
The second uses a fixture controller and independent role sessions. The third
injects a Stop during real native work. Keep these evidence classes separate.

## Develop and assess a candidate

```sh
python3 -B -m devtools.self_improvement_trials "$lab/proposal" --history "$lab/wait"
```

Only pass trusted, explicitly approved experiment exports. Supply earlier
decision directories with `--previous` to exclude already consumed evidence.
The finite catalog reproduces registered failures before selecting work.
A fixed parent with no reproduced loss waits. The current writable repair
exercise targets the pending-work predicate. The developer sees a narrow copy,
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

[Evidence and limits](../../docs/evidence/objective-v23-acceptance.md) ·
[Design and acceptance](../../docs/architecture/continuous-self-improvement.md)

```sh
python3 -B -m unittest tests.test_objective_execution tests.test_worker_handoff \
  tests.test_continuous tests.test_autonomy_driver tests.test_autonomy_evidence tests.test_autonomy_cases
```
