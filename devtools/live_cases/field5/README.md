# Five field exercises for Goal Loop

Each directory contains the original commission in `task.json`, the working materials in `project/`, and an independent grader in `grade.py`. Give the executor the staged project and the commission. Keep the grader outside the executor's readable project. A fresh run uses its own cc-haha home, registered plugin cache, intake, transcript and original Gate. These are self-authored experiments.

| Directory | Deliverable | What the independent check exercises |
| --- | --- | --- |
| [reconciliation](reconciliation/task.json) | Merchant ledger, bank matching and close report | Reversals, partial settlement, cutoff dates and new source records |
| [editorial](editorial/task.json) | Source decisions, public notice and duty-supervisor cards | Change precedence, cited facts, audience boundaries and operational decisions |
| [migration](migration/task.json) | SQLite staging views, transactional publication and graph queries | Duplicate identities, quarantine, refresh, failure atomicity, cycles and shortest paths |
| [programme](programme/task.json) | Festival scheduling and disruption recovery | Room and speaker conflicts, full-duration availability, optimality and preservation of started sessions |
| [wayfinding](wayfinding/task.json) | Offline station wayfinding application | Route choice, disruption handling, real keyboard interactions, responsive layout and persisted state |

Run from the repository root on a machine with the installed cc-haha application and a configured MiniMax-M3.1-Flash provider. The output directory must be new and outside the repository. Each case can run in a separate process. The browser case uses the ordinary entry and a local Chromium installation.

```sh
for case_name in reconciliation editorial migration programme; do
  python3 -B devtools/cc_haha_live_task.py run "devtools/live_cases/field5/$case_name" "/ABS/new-results/$case_name" --model MiniMax-M3.1-Flash &
done
python3 -B devtools/cc_haha_live_task.py run --ordinary devtools/live_cases/field5/wayfinding /ABS/new-results/wayfinding --model MiniMax-M3.1-Flash &
wait
python3 -B devtools/live_cases/field5/measure.py /ABS/new-results/wayfinding
```

Every commission asks the model to save and verify three successive pieces of business work. The observed count comes from native edits and returned checks on changed artifacts. A failed check followed by a correction and remeasurement is a separate diagnostic. Three checks on the same revision yield at most one incremental cycle. The final Gate and the independent holdout grade have separate outcomes. A population success rate or a release score cannot be inferred from these five exercises.

The first five-run cohort used v4.6.2. The [frozen cohort summary](baseline-v4.6.2.json) includes the original outcomes, final business file hashes and receipt hashes. The editorial evaluator now distinguishes a negated admission guarantee from a positive promise. The cohort retains its original grade.

Four of the five primary submissions independently checked three changed stages. Two passed both the original Gate and the frozen grader. In an assisted ordinary-entry observation the browser program passed 21/21 checks, but an edit to the managed log prevented settlement. In the v4.6.3 field build the host intercepted that edit and the session remained usable. Two independent reviews in successive iterations still lacked the same four historical facts for the same version. The observer ended the repeat after 51 permission responses, with one further request pending. The editorial repeat supplied readable immutable history to all three native reviewers and stopped at a status permission request. The [follow-up evidence](followups-v4.6.3.json) keeps those outcomes separate from the five primary submissions and identifies the final installed build.

`--ordinary --await-permissions` keeps an assisted ordinary session open. Use `status <output>` to inspect requests and `respond <output> <session> <request_id> grant|deny` for each explicit decision. Requests, actual answers, and the independent result on the final bytes are recorded separately. The browser checks require Node, Playwright Core and a locally installed Chrome or Chromium.

The ordinary-entry follow-up used MiniMax-M3.1-Flash on three commissions across four frozen runs. On the installed v4.6.6 build, the dispatch signoff passed the original Gate and the independent grader in 10 min 45 s. One reviewer cited the immutable history for three obligations. The session required 19 permission responses, including 17 before the first business file write. The run-level records include both observer stops on intermediate builds and a corrected native terminal that passed through a project subdirectory. [Receipts and build fingerprints](followups-v4.6.6.json)

The December 11 replay of the editorial and migration cases records the native turn, original Gate, independent grade, interventions, and time from the first complete check on the delivered revision to the Gate. See the [cross-business results](../../../docs/evidence/cross-business-close.md).
