"""Derive the next repair from complete observations of the original exit checks."""
from decimal import Decimal
import hashlib
import json
import re


STALL_LIMIT = 3
REPAIR_STEPS = {'repair': 'repair-open-check', 'change-approach': 'change-approach-on-open-check',
                'resolve-check-evidence': 'resolve-check-evidence',
                'diagnose': 'diagnose-one-open-check', 'report-gap': 'report-stalled-checks',
                'resolve-review-conflict': 'resolve-review-conflict', 'resolve-review-evidence': 'resolve-review-evidence'}
CASE_REPORT = re.compile(r'GOAL_CASES all=([^ ]+) failed=([^ ]+)')
CASE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}')
SPECIALIZED = re.compile(r'^exit: *forge|^objective: *(?:minimize|maximize) ', re.M)
VERIFY_ROW = re.compile(r'GATE: (VERIFY|EXTERNAL) (AC-[0-9]+)\|(PASS|FAIL|BROKEN|DEFERRED|SKIP)\|(.*)')
DECIMAL = r'-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)'
METRIC_REPORT = re.compile(rf'observed=({DECIMAL}) expect=(<=|>=|==|<|>)({DECIMAL})')


def shadowed_file(root, name):
    """A project input or declared output cannot be measured through a ledger copy."""
    if (not name or name.startswith('.') or name in ('goal.md', 'work-plan.md', 'pre-reg.md')
            or '/' in name or '\\' in name or '\0' in name):
        return False
    if (root/name).is_file():
        return True
    plan = root/'.goal/work-plan.md'
    return (plan.is_file() and not plan.is_symlink()
            and any(name == path.strip()
                    for row in re.findall(r'^- \[[ x]\] T\d+\b[^\n]*?\bfiles[=:] *([^|\n]+)', plan.read_text(), re.M)
                    for path in row.split(',')))


def checker_shadow(root, diagnostic):
    """A missing deliverable at project root is still a valid failing baseline."""
    trace = diagnostic.rsplit('Traceback (most recent call last):', 1)
    if len(trace) != 2 or 'File "' + str(root/'.goal/checks') + '/' not in trace[1]:
        return False
    matched = re.search(r"""^FileNotFoundError: .+?: (['"])(.+)\1\s*\Z""", trace[1], re.M)
    if not matched:
        return False
    path = root/matched[2]
    return path.parent == root/'.goal' and shadowed_file(root, path.name)


BEFORE_FIELDS = ('id', 'at', 'source', 'controller', 'generation', 'iteration', 'artifact', 'files', 'measurement_issues',
                 'checks', 'selection', 'observation', 'evidence', 'details', 'external_pending', 'visual')


def route(facts, method=None, crew=None):
    """Prioritize one action. Only adapters can authorize, issue tickets or settle."""
    focus = facts.get('focus') or {}
    prior = focus.get('prior') or {}
    refs = [r for r in (facts.get('id'), prior.get('decision')) if r]
    target = focus.get('criterion') or next(iter(facts.get('open_checks') or []),None)
    def choose(action, reason, mode='direct', **fields):
        return dict(action=action, reason_code=reason, mode=mode, target=target, basis_refs=refs, **fields)

    action = facts.get('action') or 'observe'
    if facts.get('paused') or facts.get('expired') or facts.get('stale') or facts.get('exhausted'):
        return choose('wait','control')
    if facts.get('in_flight') or facts.get('permission'):
        return choose('wait','pending')
    if issues := facts.get('measurement_issues'):
        target = next(iter(issues))
        return choose('resolve-check-evidence', ISSUE_HINTS[issues[target]][0])
    if action == 'wait':
        return choose('wait','external' if facts.get('external_pending') else 'pending')
    if action in ('report-gap','repair-review','resolve-review-conflict','resolve-review-evidence','finish-stage'):
        return choose(action,'required-evidence')
    if facts.get('external_pending'):
        independent = facts.get('independent_checks') or []
        target = next((ac for ac in facts.get('open_checks', []) if ac in independent), None)
        if target is None:
            return choose('wait','external')
        return choose('repair','independent-local-check')
    if facts.get('regressed_checks') or facts.get('trend')=='regressed' or facts.get('recheck'):
        return choose(action if action in ('diagnose','change-approach') else 'repair','restore-guards')
    if not facts.get('open_checks'):
        if facts.get('ready') or action=='submit':
            return choose('submit','gate-ready')
        if action in ('request-review','review') or facts.get('needs_review'):
            return choose(action if action=='request-review' else 'review','required-review')
        if action in ('observe','verify'):
            return choose(action,'missing-measurement')
    if action in ('change-approach','diagnose'):
        if facts.get('local_trial'):
            return choose(action,'authorized-diagnostic','trial')
        return choose(action,'repeat-unchanged' if prior.get('same_artifact') else 'test-explanation','diagnostic')
    if action == 'repair' and method and method.get('selected') and not facts.get('external_pending'):
        return choose(action,'applicable-method',method['mode'],method_id=method['selected']['id'])
    if crew and crew.get('choice')=='crew' and crew.get('eligible') and not facts.get('serial'):
        return choose(action,'independent-work','crew')
    return choose(action,'progress' if facts.get('trend') in ('advanced','recovering') else 'original-work')


def apply_route(event, *, crew=None, **conditions):
    """Render only the selected proposal. Keep native commands with their adapter."""
    before = event.get('before',{})
    facts = dict(before.get('routing_inputs',{}), **conditions)
    facts.update({k:event[k] for k in ('id','action','trend','open_checks','regressed_checks',
                                     'external_pending','focus','local_trial') if k in event})
    work = event.get('method_work')
    planned = route(facts, work, crew)
    if work and work.get('selected') and not planned.get('method_id'):
        for key in ('selected','mode','binding','presented_source_lines'):
            work.pop(key,None)
        if opportunity := work.get('opportunity'):
            opportunity.update(eligible=False, reason=planned['reason_code'])
        event.pop('guidance',None)
    event['execution_route'] = planned
    event['action'] = planned['action']
    if planned['action']=='wait':
        event.pop('guidance',None)
    if planned['mode']=='diagnostic' and not event.get('guidance'):
        focus = event.get('focus') or {}
        example = focus.get('example') or {}
        case = focus.get('case') or example.get('case') or planned['target']
        prefix = 'The same version failed again. ' if planned['reason_code']=='repeat-unchanged' else ''
        evidence = (' Expected '+str(example['expected'])+', observed '+str(example['actual'])+'.'
                    if 'expected' in example and 'actual' in example else '')
        event['guidance'] = (prefix+f'Recheck the original requirement for {case} independently of the prior explanation.'
                             +evidence+' '+focus.get('probe','Use one existing counterexample before changing the repair.'))
    return planned


def decision_digest(facts):
    return hashlib.sha256(json.dumps(facts, sort_keys=True, separators=(',', ':')).encode('ascii')).hexdigest()


def decision_inputs(event):
    return {key: event[key] for key in BEFORE_FIELDS if key in event}


def freeze_decision(event, *, run, contract, objective, requirements, previous=(), pending=(), control=None):
    """Capture facts already visible, excluding the resulting advice and later tool activity."""
    scope = ('controller', 'generation')
    history = []
    for row in reversed(previous):
        if (row is not event and 'at' in row
               and row['at'] <= event['at'] and row.get('contract', contract) == contract
               and all(row.get(key) == event.get(key) for key in scope)):
            history.append(decision_inputs(row))
            if len(history) == 3:
                break
    history.reverse()
    before = dict(control_run=run, contract=contract, objective=objective, requirements=requirements,
                  current=decision_inputs(event), previous=history[-3:], pending=list(pending), control=control)
    if 'measurement_basis' in event:
        before['measurement_basis'] = event['measurement_basis']
    elif event.get('visual'):
        samples = visual_samples((row for row in previous if row.get('visual') and row is not event
                                  and row.get('contract', contract) == contract
                                  and all(row.get(k) == event.get(k) for k in scope)), event['visual']['criterion'])
        before['measurement_basis'] = evaluate(event['checks'], samples, capture=True)['checkpoint']
    elif event.get('checks') and previous:
        comparable = [r['observation'] for r in previous if r is not event and 'observation' in r and not r.get('visual')
                      and r.get('at', float('inf')) <= event['at']
                      and r.get('contract', contract) == contract and r.get('checks') == event['checks']
                      and all(r.get(key) == event.get(key) for key in scope)]
        before['measurement_basis'] = evaluate(event['checks'], comparable, capture=True)['checkpoint']
    # Persist facts, not the recommendation or the successor's outcome.
    keys = ('open_checks','regressed_checks','trend','external_pending','independent_checks','in_flight','measurement_issues',
            'permission','paused','expired','exhausted','stale','serial','ready','needs_review','recheck')
    before['routing_inputs'] = {key:event[key] for key in keys if key in event}
    for key, value in (control or {}).items():
        if key in keys:
            before['routing_inputs'][key] = value or before['routing_inputs'].get(key, value)
    event.update(before=before, before_sha256=decision_digest(before))


ISSUE_HINTS = {
    'permission': ('missing-permission', 'Report the missing permission. Resume with the original check when authorized.'),
    'evidence': ('missing-evidence', 'Obtain the missing observation before retrying the original check.'),
    'checker': ('broken-checker', 'Preserve the frozen check and report its error. Reverify once the cause is resolved.'),
}


def measurement_issues(output, ids):
    """Only classify errors reported by the Gate. Never infer a product failure from an exception."""
    issues = {}
    for line in output.splitlines():
        match = VERIFY_ROW.fullmatch(line)
        if match and match[2] in ids and match[3] == 'BROKEN':
            issues[match[2]] = ('permission' if match[4].startswith('Missing permission.') else
                                'evidence' if match[4].startswith('Missing observation.') else 'checker')
    return issues


def issue_guidance(issues):
    return ' '.join(f'{key} pending. {ISSUE_HINTS[reason][1]}' for key, reason in issues.items())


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


def evaluate(ids, observations, *, checkpoint=None, capture=False, receipts=None):
    """Track passing criteria, fixed-suite cases and fixed-threshold metrics."""
    previous = None
    best = None
    prior_cases, best_failures = {}, {}
    prior_metrics, best_metrics = {}, {}
    metrics = {}
    streak = measured = comparisons = advances = regressions = 0
    after_change = dict(measured=0, advanced=0, unknown=0)
    action, trend, open_ids, lost = 'observe', 'unmeasured', None, []
    segment_pass = None
    segment_cases, segment_metrics = {}, {}
    offset = 0
    if checkpoint:
        if checkpoint['checks'] != list(ids):
            raise ValueError('measurement checkpoint belongs to different checks')
        offset = checkpoint['count']
        best, segment_pass, streak = checkpoint['best'], checkpoint['segment_pass'], checkpoint['streak']
        measured, comparisons, advances, regressions = checkpoint['counts']
        after_change = checkpoint['after_change'].copy()
        action = checkpoint['previous_action']
        trend, open_ids, lost, metrics = checkpoint.get('last_result', ('unmeasured', None, [], {}))
        previous_row = checkpoint['previous']
        if previous_row is not None:
            previous = set(passed_checks(previous_row))
            prior_cases = case_results(previous_row)
            prior_metrics = metric_distances(previous_row.get('metrics', {}) if isinstance(previous_row, dict) else {}, previous)
        best_failures = checkpoint['case_min'].copy()
        segment_cases = checkpoint['segment_case_min'].copy()
        best_metrics = {k: Decimal(v) for k, v in checkpoint['metric_min'].items()}
        segment_metrics = {k: Decimal(v) for k, v in checkpoint['segment_metric_min'].items()}
    sources = {name: values.copy() for name, values in (checkpoint or {}).get('sources', {}).items()}
    for index, row in enumerate(observations):
        source = (receipts[index] if receipts is not None else None) or (
            [offset + index, decision_digest(row)] if capture else None)
        follows_change = action == 'change-approach'
        if row is None:
            if follows_change:
                after_change['unknown'] += 1
            segment_pass, segment_cases, segment_metrics = None, {}, {}
            if capture:
                sources['segment'] = {'boundary': source}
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
            recovering = len(passed) > segment_pass
            for key, result in cases.items():
                prior = prior_cases.get(key)
                if not prior or prior['all'] != result['all']:
                    continue
                failures = set(result['failed'])
                if failures.difference(prior['failed']) and key not in lost:
                    lost.append(key)
                elif len(failures) < best_failures[decision_digest([key, result['all']])]:
                    partial_advance = True
                elif failures < set(prior['failed']) and len(failures) < segment_cases[decision_digest([key, result['all']])]:
                    recovering = True
            for metric, gap in distances.items():
                if metric not in prior_metrics:
                    continue
                key = metric[0]
                if gap > prior_metrics[metric] and key not in lost:
                    lost.append(key)
                elif gap < best_metrics[decision_digest(metric)]:
                    partial_advance = True
                elif gap < segment_metrics[decision_digest(metric)]:
                    recovering = True
            if lost:
                trend = 'regressed'
                regressions += 1
            elif not comparable:
                trend = 'incomparable'
            elif len(passed) > best or partial_advance:
                trend = 'advanced'
                advances += 1
            elif recovering:
                trend = 'recovering'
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
            suite = decision_digest([key, result['all']])
            count = len(result['failed'])
            if capture and count < best_failures.get(suite, count+1):
                sources.setdefault('best', {})[suite] = source
            if capture and count < segment_cases.get(suite, count+1):
                sources.setdefault('segment', {})[suite] = source
            segment_cases[suite] = min(segment_cases.get(suite, count), count)
            best_failures[suite] = min(best_failures.get(suite, count), count)
        for metric, gap in distances.items():
            metric = decision_digest(metric)
            if capture and (metric not in best_metrics or gap < best_metrics[metric]):
                sources.setdefault('best', {})[metric] = source
            if capture and (metric not in segment_metrics or gap < segment_metrics[metric]):
                sources.setdefault('segment', {})[metric] = source
            segment_metrics[metric] = min(segment_metrics.get(metric, gap), gap)
            best_metrics[metric] = min(best_metrics.get(metric, gap), gap)
        if capture and (best is None or len(passed) > best):
            sources.setdefault('best', {})['passed'] = source
        if capture and (segment_pass is None or len(passed) > segment_pass):
            sources.setdefault('segment', {})['passed'] = source
        segment_pass = len(passed) if segment_pass is None else max(segment_pass, len(passed))
        previous, prior_cases, prior_metrics = passed, cases, distances
        best = len(passed) if best is None else max(best, len(passed))
    result = dict(action=action, trend=trend, open_checks=open_ids, regressed_checks=lost,
                no_gain_streak=streak, best_pass_count=best, total_checks=len(ids),
                observations=offset + len(observations), measured=measured, comparisons=comparisons,
                advances=advances, regressions=regressions, after_change=after_change,
                failing_cases={key: result['failed'] for key, result in prior_cases.items() if result['failed']},
                failing_metrics={key: metrics[key] for key in open_ids or () if key in metrics})

    if capture:
        result['checkpoint'] = dict(checks=list(ids), count=result['observations'], best=best, sources=sources,
            previous=observations[-1] if observations else (checkpoint or {}).get('previous'),
            last_result=[trend, open_ids, lost, metrics], previous_action=action, segment_pass=segment_pass, streak=streak, case_min=best_failures,
            segment_case_min=segment_cases, metric_min={k:str(v) for k,v in best_metrics.items()},
            segment_metric_min={k:str(v) for k,v in segment_metrics.items()},
            counts=[measured, comparisons, advances, regressions], after_change=after_change)
    return result


def ledger(state, contract, log, *, verifications=(), artifact=None, record=None):
    contract_ids, ids = feedback_scope(contract)
    if not ids:
        return None
    log_id = hashlib.sha256(log.encode()).hexdigest()
    latest = next((r for r in reversed(verifications) if not r.get('visual') and r is not record), {})
    cache = latest.get('measurement_cache', {})
    if cache.get('log') == log_id and cache.get('checks') == ids and (record is None or
            record['iteration'] == latest['iteration'] and record.get('controller') == latest.get('controller')):
        if record is None:
            return dict(cache['summary'], artifact_current=latest['artifact'] == artifact)
        basis = cache['checkpoint']
        result = evaluate(ids, [record['observation']], checkpoint=basis, capture=True, receipts=[record.get('id')])
        checkpoint = result.pop('checkpoint')
        result.update(other_checks=[key for key in contract_ids if key not in ids], source='verify',
                      artifact_current=record['artifact'] == artifact)
        record.update(measurement_basis=basis, measurement_cache=dict(log=log_id, checks=ids,
                      checkpoint=checkpoint, summary=result.copy()))
        return result
    by_iteration = {}
    for receipt in verifications:
        if receipt.get('visual'):
            continue
        by_iteration.setdefault(receipt['iteration'], []).append((receipt['artifact'], receipt['observation'], receipt.get('id')))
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
        if not by_iteration.get(last_iteration) or rows[-1][:2] != closed:
            rows.append((*closed, 'close:'+number))
    live = by_iteration.get(last_iteration + 1, ())
    rows.extend(live)
    samples = [r[1] for r in rows]
    if record is not None and live and rows[-1][:2] == (record['artifact'], record['observation']):
        basis = evaluate(ids, samples[:-1], capture=True, receipts=[r[2] for r in rows[:-1]])['checkpoint']
        record['measurement_basis'] = basis
        result = evaluate(ids, samples[-1:], checkpoint=basis, capture=True, receipts=[record.get('id')])
    else:
        result = evaluate(ids, samples)
    result['other_checks'] = [key for key in contract_ids if key not in ids]
    result['source'] = 'verify' if live else 'close' if rows else None
    if artifact is not None:
        result['artifact_current'] = bool(rows and rows[-1][0] == artifact)
    if 'checkpoint' in result:
        checkpoint = result.pop('checkpoint')
        record['measurement_cache'] = dict(log=log_id, checks=ids, checkpoint=checkpoint, summary=result.copy())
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


def visual_samples(rows, key):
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
    return samples


def visual_feedback(rows, artifact=None):
    if not rows:
        return None
    latest = rows[-1]
    current = latest['visual']
    key = current['criterion']
    samples = visual_samples(rows, key)
    result = evaluate([key], samples)
    if current.get('conflicts'):
        result.update(action='resolve-review-conflict', trend='conflicting', open_checks=[key])
    elif current['verdict'] == 'UNVERIFIABLE':
        result.update(action='resolve-review-evidence', trend='unmeasured', open_checks=[key])
    result.update(source='review', artifact_current=latest['artifact'] == artifact,
                  other_checks=[], criterion=key, report=current['report'],
                  conflicts=current.get('conflicts', []))
    return result


if __name__ == '__main__':
    # The Gate and progress estimator must agree on the named case universe.
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == 'checker-shadow':
        from pathlib import Path
        raise SystemExit(0 if checker_shadow(Path(sys.argv[2]).resolve(), sys.stdin.read()) else 1)
    if len(sys.argv) != 3 or sys.argv[1] != 'check-cases':
        raise SystemExit(2)
    raise SystemExit(0 if case_report(sys.stdin.read(8193), sys.argv[2] != '0') else 1)
