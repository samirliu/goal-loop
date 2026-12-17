# Goal Loop

**English** · [简体中文](README.zh-CN.md)

**v4.7.13** gives Claude Code, cc-haha, and Codex a verifiable way to finish multi-step work. Start with a deliverable and acceptance criteria. The plugin keeps the original request, records checks against the files they ran on, and lets you resume from the project ledger after an interruption.

- **Keep execution tied to acceptance.** Goal Loop uses open issues and check results to guide the next action. It requests independent review when the original requirements need judgment.
- **Carry progress between sessions.** The host runs `status`, `pause`, `resume`, and `clear` as commands. `resume --run` explicitly continues work from the saved goal.
- **Improve a method within the goal.** When a decision or repair repeats and the effect can be measured, the plugin can suggest a local trial. It checks the actual tool action and uses the next original check to confirm the repair and detect regressions before counting adoption or reuse.

## How it works

[![Goal Loop 4.7.13 architecture with the unified controller, independent review, local trials, original Gate and offline evaluation](docs/architecture/goal-loop.en-preview.png)](docs/architecture/goal-loop.en.html)

Open `docs/architecture/goal-loop.en.html` in a browser after downloading or cloning the repository. Select a node for its responsibilities and source lines. The top-right branch runs offline and requires separate authorization for experiments. [English interactive diagram](docs/architecture/goal-loop.en.html) · [Objective template and examples](docs/objective-template.md)

| Stage | What it does |
| --- | --- |
| **Loop** | One controller chooses the next action from current acceptance criteria, artifact versions, checks, and receipts. Ordinary goals run in Claude Code, cc-haha, or Codex. cc-haha also supports registered desktop goals with a preauthorized file scope and check set. Hosts and workers project that decision instead of selecting a competing action. |
| **Evals** | Runs checks on the required revision and binds each result to the decision and artifact it measured. When review is required, a separate reviewer checks the deliverable against the original request. Open defects and missing evidence still block delivery. |
| **Metrics** | Tracks comparable failures, passes, and regressions while keeping each decision basis, actual action, and outcome separate. A shrinking set of failures supports continued repair. Repeated failures can prompt a different approach, and regressions prompt rechecking. |
| **Evolve** | Proposes a method only for the controller-selected criterion and work unit. The plugin uses actual tool actions and original checks to decide whether it was adopted, reused, or withdrawn; a regression returns to the verified method and rechecks affected work. |

The **original Gate** decides delivery. Ordinary goals must pass the original audit and Gate on the current revision. Registered desktop goals also require the host turn to reach its native terminal state. A direction review, method result, or offline score never substitutes for the Gate. The offline history and scoring tools help maintainers review delivery quality, handovers, and time to close.

**New in 4.7.13** · P1-1 hardens method and judgment-task delivery before approval. Every `.goal/checks` script named by a criterion must exist before stamping. A draft checker that fails with its own code error—such as an invalid regular expression—is reported as `BROKEN`, and a self-authored checker with a red baseline stays `PENDING` until it is calibrated and its intended starting failure is declared with `initial: fail`. The T27 handover fixture rejects unsourced conditions and inferred facts. The [acceptance record](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/agentic-loop-next-acceptance.md) records the verified P1-1 scope and remaining limits.

In the 4.7.12 acceptance record, two cc-haha tasks—one ordinary and one registered—passed the original Gate and an independent check with zero extra handovers. A third ordinary handover task produced a valid artifact but stopped on one unanswered permission request outside the project and remains a negative example. Real Codex CLI hooks, review subagents, and the original Gate passed with an offline scripted model; a real `gpt-6.3-astra` native-hook rerun is still pending quota. Isolated self-improvement reached E0/E1 only, with no real automatic adoption. [Evidence by build](docs/history.md)

## Installation

Use the full plugin for Claude Code or cc-haha. The examples use `claude-haha`. Substitute `cc-haha` if that is your alias, or `claude` for official Claude Code.

From a clone of this repository, check dependencies and build into a new directory.

```bash
python3 scripts/goal_install.py doctor
python3 scripts/goal_install.py plugin --output /ABS/goal-loop-package
claude-haha plugin validate /ABS/goal-loop-package/.claude-plugin/plugin.json
claude-haha plugin validate /ABS/goal-loop-package/.claude-plugin/marketplace.json
```

Load it for the current session with `--plugin-dir`, or register it as a persistent local plugin.

```bash
# Current session
claude-haha --plugin-dir /ABS/goal-loop-package

# Persistent installation
claude-haha plugin marketplace add /ABS/goal-loop-package
claude-haha plugin install goal-loop-host@goal-loop
```

Inside the host, try the help command and then give it an objective.

```text
/goal-loop-host:goal-loop help
/goal-loop-host:goal-loop Fix the date sort in the order export. Preserve the original order for equal dates. Verify with the existing export fixture and regression tests. You may approve the acceptance contract automatically and run an independent review.
```

Keep the local package directory after registering the marketplace. For an update, build to a new directory, register or load the new package, and start a new session. For local development, `--plugin-dir /ABS/goal-loop` can load the working tree.

| Installation mode | Skills and roles | Host integration |
| --- | --- | --- |
| Full plugin (recommended) | Namespaced `goal-loop` and `contract-forge`, plus five roles | Loads the host hooks |
| Standalone skill | `goal-loop`, five global roles, and optional `contract-forge` | Uses the explicit host bridge |

To install only the standalone skill, use the installer below. It preserves your existing host settings and requires a config directory without colliding skills or roles.

```bash
python3 scripts/goal_install.py skill --config-dir ~/.claude --with-companion
# Inside the host, use /goal-loop <objective> or the goal-loop Skill.
```

For a local cc-haha source build that misses global agents, check and launch the standalone skill with `CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1`. The full plugin and the tested Claude Code 2.1.83 build can use their normal launch commands.

```bash
CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1 claude-haha agents
CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1 claude-haha
```

**Dependencies.** POSIX Python 3.10+, Bash 3.2+, GNU awk, common UNIX tools, and one of `sha256sum`, `shasum`, or `openssl`. On macOS, the system Bash works and `brew install gawk` supplies GNU awk. On Linux, install your distribution's `gawk` package. The doctor command checks dependencies. Native Windows Python's file locks and process-group behavior are outside the supported scope.

The [runtime inventory](assets/install-files.json) includes both README languages, the offline architecture, the reference guides, and runnable examples. Use `goal_install.py history --output /ABS/history` to export the historical material, or add `--with-history` when building a full package or installing a skill. [Distribution and historical evidence](docs/history.md) · [MIT license](LICENSE)

### Use with Codex

Build and register the local Codex marketplace from this repository. Keep the generated directory.

```sh
package="$HOME/.local/share/goal-loop/codex/$(date +%Y%m%d-%H%M%S)"
python3 -I adapters/codex/build.py --output "$package"
codex plugin marketplace add "$package"
codex plugin add goal-loop@goal-loop-local
```

Run `/hooks` in Codex and review and trust the hooks from `goal-loop@goal-loop-local`. In the Codex app, use the Hooks settings. Open a new session in your project and try the plugin commands.

```text
$goal-loop help
$goal-loop Fix the date sort in the order export. Preserve the original order for equal dates. Verify with the existing export fixture and regression tests. You may approve the acceptance contract automatically and run an independent review.
```

Use `$goal-loop:goal-loop` if another skill has the same short name. Each run belongs to its originating host. To start fresh in a different host, archive the run from the original host first. Native subagents must be available for plugin-dispatched independent review. After an update, review the hooks again when Codex prompts you. [Host integration details](references/host.md#原生配置) · [Codex hooks documentation](https://learn.chatgpt.com/docs/hooks)

## Commands and acceptance

Use the prefix for your host. Without an argument, the command shows status.

| Action | Claude Code and cc-haha | Codex |
| --- | --- | --- |
| Show status | `/goal-loop-host:goal-loop status` | `$goal-loop status` |
| Pause | `/goal-loop-host:goal-loop pause` | `$goal-loop pause` |
| Restore the saved goal state | `/goal-loop-host:goal-loop resume` | `$goal-loop resume` |
| Restore and continue work | `/goal-loop-host:goal-loop resume --run` | `$goal-loop resume --run` |
| Archive the current goal | `/goal-loop-host:goal-loop clear` | `$goal-loop clear` |
| Run the original audit and Gate | `/goal-loop-host:goal-loop check` | `$goal-loop check` |
| Recover an interrupted ledger transaction | `/goal-loop-host:goal-loop recover` | `$goal-loop recover` |
| Check dependencies | `/goal-loop-host:goal-loop doctor` | `$goal-loop doctor` |
| Show help | `/goal-loop-host:goal-loop help` | `$goal-loop help` |

`clear` archives the ledger to `.goal/history/` and preserves project deliverables. It waits for terminal confirmation when workers are still active. `resume` preserves the original deadline and restores state. Use `resume --run` to have the model work on the saved objective. `continue` and `继续` are aliases of `resume`. Standalone skill users can use `/goal-loop <command>`. [Management commands and standalone CLI](references/commands.md)

Give the plugin the **deliverable, acceptance criteria, and scope**. Include the deadline or required checkpoints if the work has them. The goal has no overall time limit by default. If you specify a time budget, it starts from the earliest observed entry and carries through retries and resume. Automatic contract approval requires your authorization.

```text
Original objective → acceptance contract → implementation → checks and independent review
                   → audit and Gate → GO / NO-GO / BLOCKED
```

For an **ordinary goal**, the controller records the original request, writes the acceptance contract and work plan, and freezes the approved checks. The native Claude Code and cc-haha hooks can bind a new goal when the first project file tool runs. Tool feedback surfaces the next contract or check action. Run the checks on any requested checkpoints and review the final revision. A known mechanical failure on the current revision can defer the final coverage review until the failure is repaired. [Ordinary goal workflow](SKILL.md#小任务快车道默认串行路径) · [Review and delivery](references/commands.md#普通入口的审阅与交付)

For a **registered desktop goal**, cc-haha binds the authorized checks and writable files at entry. When the full check set passes and there is no pending work, its result can provide a reviewer dispatch command if independent review is still needed. Once all required work and review are complete, the host observes the native terminal result and runs the original Gate. If the session failed while the goal was open, `status` can report `needs-resume`. [Registration and recovery](references/commands.md#登记可自动验收的桌面目标)

The standalone entry point uses the absolute installation path and identifies the run from a unique native host receipt. Pass an overall time budget in seconds after the project path only when the user set one. With hooks disabled, use the explicit bridge with the actual backend, session, and original request. [Host bridge](references/host.md)

```bash
python3 -I "/ABS/goal-loop-package/scripts/goal_host.py" enter /ABS/project --context --brief
```

| Exit code | Result | What to do |
| --- | --- | --- |
| 0 | GO | Deliver the verified revision. |
| 2 | NO-GO | Fix the outstanding issues and reverify. |
| 3 | BLOCKED | Report the budget, circuit-breaker, or task blocker. |
| 4 | State or invocation error | Correct the invocation, recover, or refresh the execution map. |

Judgment evidence is bound to the iteration, artifact, and file hashes. The Gate reruns baseline checks. Visual work may require reference evidence, screenshot views, and reviewer calibration. An optimization goal using `exit: forge` has additional quality floor and probe requirements. Tasks that depend on external approvals or deployments require evidence of the actual outcome.

| Reference | Covers |
| --- | --- |
| [Gate](references/gate.md) | Check order, errors, and invariants |
| [Instrument](references/packs/instrument.md) · [Visual](references/packs/visual.md) | Judgment, calibration, visual evidence, and references |
| [Gradient](references/packs/gradient.md) · [Improvement](references/packs/improvement.md) | Optimization, bounded method trials, adoption, and rollback |
| [External](references/packs/external.md) | External facts and delayed settlement |
| [Crew](references/crew.md) · [Host](references/host.md) | Worker scope, host events, and lifecycle evidence |
| [Transaction state](docs/transaction-state.md) | Ledger locks, idempotency, interruptions, and recovery |

If you see `recovery-required`, use the recovery command returned by the host. From the terminal, run the following. Recovery preserves the original budget and does not replay external tools. Run `migrate` for an older ledger only when it explicitly requires a migration.

```bash
bash scripts/goal_ctl.sh recover --project /ABS/project
```

## Optional execution controls in the development tree

An ordinary goal needs no supervisor or routing file. Views and executors project one controller decision bound to the original obligation and observed result; they do not reselect business work. A pending worker keeps its ticket across turns, and an older command cannot dispatch it again. After a return, the controller checks the current files against the original contract. A proposed method can be reused within the goal only when another matching decision and work unit exist. Deeper methods require real reuse of the parent version; a regression withdraws descendants, restores the last valid parent, and rechecks affected work. Named internal checkers must exist and calibrate before the contract freezes.

For a recurring, explicitly authorized input source, use the [development driver](https://github.com/samirliu/goal-loop/tree/main/devtools/autonomy). It keeps a durable record of each batch and stays idle without new input. To assign models to specific nodes, register a trusted routing policy and explicitly attach the foreground driver. Separate worker receipts identify the requested model, observed model and actual contribution. The original Gate decides delivery. A successful experiment never changes the installed plugin.

The [ordinary goal trial guide](https://github.com/samirliu/goal-loop/tree/main/devtools/autonomy#measure-one-ordinary-efficiency-change) explains how to diagnose repeated losses from real decisions and test one change in isolation. It measures elapsed time per qualified delivery, preserves independent acceptance and counts interventions. Missing results or authorization requests suspend further dispatch.

## Verification and development

Run an installation smoke test without a model API.

```bash
python3 /ABS/goal-loop-package/scripts/goal_install.py doctor
bash /ABS/goal-loop-package/examples/quickstart-one-shot/run.sh
```

From the source repository, run the checks used by CI.

```bash
bash tests/run_tests.sh
bash tests/test_parse.sh
bash tests/docs_consistency.sh
bash companions/contract-forge/tests/run_fixtures.sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

`SKILL.md` is the source of the generated Claude plugin entry. Run `python3 scripts/goal_install.py sync-entry` after editing it. For a local cc-haha build, the following command checks installation, the real loader, management commands, and simulated hook events using an isolated profile.

```bash
python3 devtools/check_claude_install.py --harness-root /ABS/claude-code-haha --output /TMP/fresh-install-check
```

Use `loop-history` to review local runs by host and starting build, or `loop-score` to evaluate a defined release window for the installed build. The release score includes independent acceptance, qualified delivery without handovers, false completion claims, cost, and missing data. Live tasks and replays are recorded separately.

```bash
python3 -B devtools/evaluate_delivery.py loop-history /ABS/project
python3 -B devtools/evaluate_delivery.py loop-score --plugin /ABS/goal-loop-package
```

Source-only experiments that explicitly launch another host use `devtools/goal_loop.sh`. Its `--dry-run` mode needs no model API. The standalone skill and full plugin run inside the current host. [Documentation index](docs/README.md) · [Evaluation and historical records](docs/history.md)

## Scope and limits

The Gate verifies the declared checks and evidence. Coverage of the original requirements depends on the quality of the acceptance contract and independent review. Project-level checks run with the host's user permissions. Budget and cancellation tracking apply to observed local sessions and process groups. The plugin reports token usage and cost as unknown when they have not been measured.
