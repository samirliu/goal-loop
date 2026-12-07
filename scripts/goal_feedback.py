"""Derive the next repair from complete observations of the original exit checks."""
from decimal import Decimal
import hashlib
import json
import re


STALL_LIMIT = 3
REPAIR_STEPS = {'repair': 'repair-open-check', 'change-approach': 'change-approach-on-open-check',
                'diagnose': 'diagnose-one-open-check', 'report-gap': 'report-stalled-checks',
                'resolve-review-conflict': 'resolve-review-conflict', 'resolve-review-evidence': 'resolve-review-evidence'}
CASE_REPORT = re.compile(r'GOAL_CASES all=([^ ]+) failed=([^ ]+)')
CASE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}')
SPECIALIZED = re.compile(r'^exit: *forge|^objective: *(?:minimize|maximize) ', re.M)
VERIFY_ROW = re.compile(r'GATE: (VERIFY|EXTERNAL) (AC-[0-9]+)\|(PASS|FAIL|BROKEN|DEFERRED|SKIP)\|(.*)')
DECIMAL = r'-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)'
METRIC_REPORT = re.compile(rf'observed=({DECIMAL}) expect=(<=|>=|==|<|>)({DECIMAL})')


BEFORE_FIELDS = ('id', 'at', 'source', 'controller', 'generation', 'iteration', 'artifact', 'files',
                 'checks', 'selection', 'observation', 'evidence', 'details', 'external_pending', 'visual')


def decision_digest(facts):
    return hashlib.sha256(json.dumps(facts, sort_keys=True, separators=(',', ':')).encode('ascii')).hexdigest()


def decision_inputs(event):
    return {key: event[key] for key in BEFORE_FIELDS if key in event}


def freeze_decision(event, *, run, contract, objective, requirements, previous=(), pending=(), control=None):
    """Capture facts already visible, excluding the resulting advice and later tool activity."""
    scope = ('controller', 'generation')
    history = [decision_inputs(row) for row in previous if row is not event and 'at' in row
               and row['at'] <= event['at'] and row.get('contract', contract) == contract
               and all(row.get(key) == event.get(key) for key in scope)]
    before = dict(control_run=run, contract=contract, objective=objective, requirements=requirements,
                  current=decision_inputs(event), previous=history[-3:], pending=list(pending), control=control)
    event.update(before=before, before_sha256=decision_digest(before))


def exit_checks(contract):
    """Only decide mechanically when the entire contract has deterministic exit checks."""
    if SPECIALIZED.search(contract) or re.search(r'\bexternal:', contract):
        return []
    ids = []
    for line in contract.splitlines():
        if not re.match(r'^- AC-[0-9]+\b', line):
            continue
        match = re.fullmatch(r'- (AC-[0-9]+) \|.*?\| *expected: *exit\s*=\s*[0-9]+\s*', line)
        if not match or match[1] in ids:
            return []
        ids.append(match[1])
    return ids


def feedback_scope(contract):
    """Return all criteria and the local threshold checks eligible for repair advice."""
    ids, tracked = [], []
    if SPECIALIZED.search(contract):
        return ids, tracked
    for line in contract.splitlines():
        criterion = re.match(r'^- (AC-[0-9]+)\b', line)
        if not criterion:
            continue
        key = criterion[1]
        if key in ids:
            return [], []
        ids.append(key)
        metadata = re.sub(r'`[^`]*`', '', line)
        expected = re.search(r'\|\s*expected:\s*([^|]+)$', metadata)
        if expected is None or re.search(r'\bexternal:', metadata):
            continue
        token = re.sub(r'\s', '', expected[1])
        if re.fullmatch(rf'exit=[0-9]+|(?:<=|>=|==|!=|<|>){DECIMAL}', token):
            tracked.append(key)
    return ids, tracked


def case_report(line, failed):
    if len(line) > 8192:
        return None
    match = CASE_REPORT.fullmatch(line)
    if not match:
        return None
    cases = match[1].split(',')
    failures = [] if match[2] == '-' else match[2].split(',')
    if (len(set(cases)) != len(cases) or len(set(failures)) != len(failures)
            or any(not CASE_ID.fullmatch(case) for case in cases)
            or not set(failures).issubset(cases) or bool(failures) != failed):
        return None
    return dict(all=sorted(cases), failed=sorted(failures))


def check_result(key, passed, detail=''):
    cases = case_report(detail, not passed)
    result = [key] if passed else []
    return dict(passed=result, cases={key: cases}) if cases else result


def passed_checks(row):
    return row['passed'] if isinstance(row, dict) else row


def case_results(row):
    return row.get('cases', {}) if isinstance(row, dict) else {}


def failure_example(marker, failures):
    if not marker or len(marker) > 1024 or not failures:
        return None
    try:
        example = json.loads(marker)
    except ValueError:
        return None
    if (isinstance(example, dict) and example.keys() == {'case', 'expected', 'actual'}
            and example['case'] in failures
            and all(isinstance(example[key], str) and len(example[key]) <= 160 for key in ('expected', 'actual'))):
        return example
    return None


def verifier_details(output, observed, ids):
    """Read a failing case's expected and actual result from a verified batch."""
    cases = case_results(observed)
    details = {}
    for line in output.splitlines() if observed is not None else ():
        match = re.match(r'^GATE: VERIFY (AC-[0-9]+)\|(?:PASS|FAIL)\|exit=([0-9]+)(?:[ |]|$)', line)
        if not match or match[1] not in ids:
            continue
        key = match[1]
        details[key] = dict(exit=int(match[2]))
        prefix, _, _ = line.rpartition('|GOAL_CASES ')
        marker = prefix.partition('|GOAL_DIAG ')[2]
        if example := failure_example(marker, cases.get(key, {}).get('failed')):
            details[key]['example'] = example
    return details


def repair_focus(summary, details):
    """Choose one check and a discriminating observation for the next repair."""
    candidates = summary['regressed_checks'] or summary['open_checks']
    if not candidates:
        return None
    key = next((key for key in candidates if details.get(key, {}).get('example')), candidates[0])
    example = details.get(key, {}).get('example')
    cases = summary['failing_cases'].get(key, [])
    reading = summary['failing_metrics'].get(key)
    focus = dict(criterion=key)
    if example:
        focus['example'] = example
        focus['probe'] = f"Trace case {example['case']} to the first step where observed behavior diverges from its expected result."
    elif cases:
        focus['case'] = cases[0]
        focus['probe'] = f'Isolate case {cases[0]} and compare its actual result to the frozen expectation.'
    elif reading:
        focus['reading'] = reading
        focus['probe'] = 'Locate which input or step accounts for the gap to the frozen threshold, then measure that same input again.'
    else:
        focus['probe'] = 'Inspect the first failing assertion and compare its expectation to the original requirement.'
    return focus


def prior_attempt(previous, same_artifact):
    steps = previous.get('operations') or [previous.get('next', {})]
    return dict(decision=previous['id'], same_artifact=same_artifact,
                actions=[{key: step[key] for key in ('kind', 'path', 'description', 'ok') if key in step}
                         for step in steps[-3:] if step])


def metric_distances(metrics, passed):
    distances = {}
    for key, report in metrics.items():
        operator, threshold = report['operator'], report['threshold']
        value, target = Decimal(report['observed']), Decimal(threshold)
        if operator.startswith('<'):
            gap = value - target
        elif operator.startswith('>'):
            gap = target - value
        else:
            gap = abs(value - target)
        distances[key, operator, threshold] = 0 if key in passed else max(0, gap)
    return distances


def observation(ids, output, returncode=None, *, contract_ids=None):
    """Validate the complete Gate batch, then read the locally measurable subset."""
    complete = set(ids if contract_ids is None else contract_ids)
    verdicts, external, cases, metrics = {}, {}, {}, {}
    terminal = None
    for line in output.splitlines():
        if not line.startswith('GATE:'):
            continue
        match = VERIFY_ROW.fullmatch(line)
        if terminal is not None:
            return None
        if match:
            channel, key, verdict, text = match.groups()
            table = verdicts if channel == 'VERIFY' else external
            if key not in complete or key in table:
                return None
            if channel == 'EXTERNAL' and (verdicts.get(key) != 'SKIP' or verdict == 'SKIP'):
                return None
            table[key] = verdict
            if channel == 'VERIFY' and key in ids and verdict in ('PASS', 'FAIL'):
                if metric := METRIC_REPORT.fullmatch(text):
                    metrics[key] = dict(observed=metric[1], operator=metric[2], threshold=metric[3])
                _, marker, detail = text.rpartition('|GOAL_CASES ')
                if marker and (result := case_report('GOAL_CASES '+detail, verdict == 'FAIL')):
                    cases[key] = result
        else:
            terminal = line
    if not ids or verdicts.keys() != complete or any(verdicts.get(key) not in ('PASS', 'FAIL') for key in ids):
        return None
    passed = [key for key in ids if verdicts[key] == 'PASS']
    checked = [verdict for verdict in verdicts.values() if verdict != 'SKIP'] + list(external.values())
    failures, broken, pending = (checked.count(verdict) for verdict in ('FAIL', 'BROKEN', 'DEFERRED'))
    if failures or broken:
        expected = f'GATE: NO-GO reason=verify-failures:fail={failures} broken={broken}'
    else:
        expected = f'GATE: VERIFY-OK checked={len(checked)}'
        if pending:
            expected += f' pending={pending} (external sources not settled - claim is NOT ready)'
    if terminal != expected or (returncode is not None and returncode != (2 if failures or broken else 0)):
        return None
    if not (cases or metrics):
        return passed
    sample = dict(passed=passed)
    if cases:
        sample['cases'] = cases
    if metrics:
        sample['metrics'] = metrics
    return sample


def evaluate(ids, observations):
    """Track passing criteria, fixed-suite cases and fixed-threshold metrics."""
    previous = None
    best = None
    prior_cases, best_failures = {}, {}
    prior_metrics, best_metrics = {}, {}
    metrics = {}
    streak = measured = comparisons = advances = regressions = 0
    after_change = dict(measured=0, advanced=0, unknown=0)
    action, trend, open_ids, lost = 'observe', 'unmeasured', None, []
    for row in observations:
        follows_change = action == 'change-approach'
        if row is None:
            if follows_change:
                after_change['unknown'] += 1
            previous, streak = None, 0
            prior_cases, prior_metrics, metrics = {}, {}, {}
            action, trend, open_ids, lost = 'observe', 'unmeasured', None, []
            continue
        passed = set(passed_checks(row))
        cases = case_results(row)
        metrics = row.get('metrics', {}) if isinstance(row, dict) else {}
        distances = metric_distances(metrics, passed)
        measured += 1
        open_ids = [key for key in ids if key not in passed]
        lost = [key for key in ids if previous is not None and key in previous and key not in passed]
        if previous is None:
            trend = 'baseline'
        else:
            still_open = set(open_ids) - previous
            comparable = all(cases.get(key, {}).get('all') == prior_cases.get(key, {}).get('all')
                             for key in still_open)
            partial_advance = False
            for key, result in cases.items():
                prior = prior_cases.get(key)
                if not prior or prior['all'] != result['all']:
                    continue
                failures = set(result['failed'])
                if failures.difference(prior['failed']) and key not in lost:
                    lost.append(key)
                elif len(failures) < best_failures[key, tuple(result['all'])]:
                    partial_advance = True
            for metric, gap in distances.items():
                if metric not in prior_metrics:
                    continue
                key = metric[0]
                if gap > prior_metrics[metric] and key not in lost:
                    lost.append(key)
                elif gap < best_metrics[metric]:
                    partial_advance = True
            if lost:
                trend = 'regressed'
                regressions += 1
            elif not comparable:
                trend = 'incomparable'
            elif len(passed) > best or partial_advance:
                trend = 'advanced'
                advances += 1
            else:
                trend = 'no-new-pass'
            comparisons += int(trend != 'incomparable')
        if follows_change:
            after_change['measured'] += 1
            after_change['advanced'] += int(trend == 'advanced')
        streak = streak + 1 if open_ids and trend in ('no-new-pass', 'regressed') else 0
        if not open_ids:
            action = 'review'
        elif streak >= STALL_LIMIT:
            action = 'report-gap'
        elif streak == 2:
            action = 'diagnose'
        elif streak:
            action = 'change-approach'
        else:
            action = 'repair'
        for key, result in cases.items():
            suite = key, tuple(result['all'])
            count = len(result['failed'])
            best_failures[suite] = min(best_failures.get(suite, count), count)
        for metric, gap in distances.items():
            best_metrics[metric] = min(best_metrics.get(metric, gap), gap)
        previous, prior_cases, prior_metrics = passed, cases, distances
        best = len(passed) if best is None else max(best, len(passed))
    return dict(action=action, trend=trend, open_checks=open_ids, regressed_checks=lost,
                no_gain_streak=streak, best_pass_count=best, total_checks=len(ids),
                observations=len(observations), measured=measured, comparisons=comparisons,
                advances=advances, regressions=regressions, after_change=after_change,
                failing_cases={key: result['failed'] for key, result in prior_cases.items() if result['failed']},
                failing_metrics={key: metrics[key] for key in open_ids or () if key in metrics})


def ledger(state, contract, log, *, verifications=(), artifact=None):
    contract_ids, ids = feedback_scope(contract)
    if not ids:
        return None
    by_iteration = {}
    for receipt in verifications:
        if receipt.get('visual'):
            continue
        by_iteration.setdefault(receipt['iteration'], []).append((receipt['artifact'], receipt['observation']))
    blocks = re.split(r'^## iteration ([1-9][0-9]*)[ \t]*$', log, flags=re.M)
    rows, last_iteration = [], 0
    for number, block in zip(blocks[1::2], blocks[2::2]):
        last_iteration = int(number)
        rows.extend(by_iteration.get(last_iteration, ()))
        raw = state/'evidence/raw'/(number+'.txt')
        digest = re.search(r'^digest=(\S+)\s*$', block, re.M)
        measured = observation(ids, raw.read_text(errors='replace'), contract_ids=contract_ids) if raw.is_file() else None
        closed = (digest[1] if digest else None, measured)
        # A close that confirms the last verification adds no repair evidence.
        if not by_iteration.get(last_iteration) or rows[-1] != closed:
            rows.append(closed)
    live = by_iteration.get(last_iteration + 1, ())
    rows.extend(live)
    result = evaluate(ids, [observed for _, observed in rows])
    result['other_checks'] = [key for key in contract_ids if key not in ids]
    result['source'] = 'verify' if live else 'close' if rows else None
    if artifact is not None:
        result['artifact_current'] = bool(rows and rows[-1][0] == artifact)
    return result


def visual_conflicts(rows, current):
    """A new review cannot settle opposite judgments of the very same evidence."""
    conflicts = set()
    for row in rows:
        if row['criterion'] != current['criterion']:
            continue
        for name, view in current['views'].items():
            old = row['views'].get(name)
            if (old and old['sha256'] == view['sha256']
                    and {old['verdict'], view['verdict']} == {'PASS', 'FAIL'}):
                conflicts.add(name)
    return sorted(conflicts)


def visual_feedback(rows, artifact=None):
    if not rows:
        return None
    latest = rows[-1]
    current = latest['visual']
    key = current['criterion']
    samples, previous = [], None
    for row in rows:
        visual = row['visual']
        if visual['criterion'] != key:
            continue
        views, verdict = visual['views'], visual['verdict']
        identity = (row['artifact'], views, verdict, visual.get('conflicts'))
        if identity == previous:
            continue
        previous = identity
        if verdict == 'UNVERIFIABLE':
            samples.append(None)
            continue
        failed = [name for name, view in views.items() if view['verdict'] == 'FAIL']
        # The whole criterion can remain open even after all named views pass.
        overall = key+'#overall'
        if verdict == 'FAIL':
            failed.append(overall)
        samples.append(dict(passed=[key] if verdict == 'PASS' else [],
                            cases={key:dict(all=sorted([*views, overall]), failed=sorted(failed))}))
    result = evaluate([key], samples)
    if current.get('conflicts'):
        result.update(action='resolve-review-conflict', trend='conflicting', open_checks=[key])
    elif current['verdict'] == 'UNVERIFIABLE':
        result.update(action='resolve-review-evidence', trend='unmeasured', open_checks=[key])
    result.update(source='review', artifact_current=latest['artifact'] == artifact,
                  other_checks=[], criterion=key, report=current['report'],
                  conflicts=current.get('conflicts', []))
    return result
