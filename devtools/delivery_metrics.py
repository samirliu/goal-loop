"""All-attempt, matched-cohort metrics; absent accounting stays unknown."""
import math
from statistics import median


def number(value, name, integer=False):
    if (type(value) not in ((int,) if integer else (int, float)) or value < 0
            or type(value) is int and value > 2**63-1
            or type(value) is float and not math.isfinite(value)):
        raise RuntimeError('invalid '+name)
    return value


def accounting(value, model, session):
    """An explicit host/provider receipt, never an inferred dollar price."""
    if value is None:
        return dict(tokens=None, money=None, currency=None, source=None)
    if (not isinstance(value, dict) or set(value) !=
            {'model', 'session', 'tokens', 'money', 'currency', 'source', 'scope'}
            or value['model'] != model or value['session'] != session
            or value['scope'] != 'whole-attempt' or not isinstance(value['source'], str)
            or not value['source'].strip()):
        raise RuntimeError('accounting receipt identity/scope differs')
    for key in ('tokens', 'money'):
        if value[key] is not None:
            number(value[key], key, integer=key=='tokens')
    if value['money'] is not None and (
            not isinstance(value['currency'], str) or len(value['currency']) != 3
            or not value['currency'].isascii() or not value['currency'].isupper()
            or not value['currency'].isalpha()):
        raise RuntimeError('monetary receipt needs an explicit currency')
    return {key:value[key] for key in ('tokens', 'money', 'currency', 'source')}


def aggregate(rows):
    attempts = len(rows)
    qualified = sum(bool(row['qualified']) for row in rows)
    wall = sum(number(row['seconds'], 'attempt seconds') for row in rows)
    result = dict(attempts=attempts, qualified=qualified,
                  success_rate=qualified/attempts if attempts else None,
                  failed=attempts-qualified, all_attempt_wall_seconds=wall,
                  wall_seconds_per_qualified=wall/qualified if qualified else None)
    for key in ('tokens', 'money', 'human_interventions'):
        observed = [number(row[key], key, integer=key!='money')
                    for row in rows if row.get(key) is not None]
        covered = len(observed)
        total = sum(observed) if covered == attempts and attempts else None
        if key == 'money' and len({row.get('currency') for row in rows if row.get('money') is not None}) != 1:
            total = None
        result[key] = total
        result[key+'_coverage'] = dict(observed=covered, attempts=attempts)
        if key in ('tokens', 'money'):
            result[key+'_per_qualified'] = total/qualified if total is not None and qualified else None
    result['currency'] = next(iter({row.get('currency') for row in rows if row.get('money') is not None}), None)
    if result['money'] is None:
        result['currency'] = None
    return result


def decision_evidence(record, origin):
    """Prepare a review from saved host facts; neither judgment is inferred from advice."""
    result = dict(run=record['run'])
    ordinary = record.get('source') == 'ordinary-verify'
    saved = record.get('observations' if ordinary else 'decisions')
    if saved is None:
        return result
    decisions = []
    events = (event for event in saved if 'observation' in event and 'id' in event
              and (not ordinary or event.get('run') == record['run']))
    for event in sorted(events, key=lambda event: event['at']):
        next_step = event.get('next') or {}
        trend = event.get('trend')
        reviewable = (event['source'] == 'tool' and 'evidence' not in event
                      and event['action'] in ('repair', 'change-approach', 'diagnose', 'report-gap')
                      and trend in ('advanced', 'no-new-pass', 'regressed')
                      and next_step.get('kind') in ('check', 'Edit', 'Write', 'Read', 'Bash', 'exec_command', 'apply_patch'))
        identity = event['id']
        row = dict(id=identity, receipt=f'{origin}#{identity}', at=event['at'], trend=trend, action=event['action'],
                   observation=event['observation'], next=next_step or None, reviewable=reviewable,
                   changed_course=None, needed_change=None)
        if ordinary:
            row.update(artifact=event['artifact'], contract=event.get('contract', record['contract']), controller=event['controller'],
                       open_checks=event['open_checks'], outcome=event.get('outcome'))
        decisions.append(row)
    if ordinary:
        legacy = sum('id' not in event for event in saved)
        if legacy:
            result['legacy_observations'] = legacy
    return dict(result, decisions=decisions)


def drift_counts(rows):
    """Compare actual routing with independent labels based on facts available at that decision."""
    covered = unknown = 0
    counts = dict(true_change=0, true_continue=0, false_alarm=0, missed_change=0)
    missed, alarms, unlabelled = [], [], []
    latencies = []
    for row in rows:
        decisions = row.get('decisions')
        if decisions is None:
            continue
        if not isinstance(decisions, list):
            raise ValueError('decisions must be an array or null')
        covered += 1
        seen = set()
        for event in decisions:
            if not isinstance(event, dict) or not all(isinstance(event.get(k), str) and event[k].strip()
                                                      for k in ('id', 'receipt')):
                raise ValueError('each decision needs an identity and evidence reference')
            if event['id'] in seen:
                raise ValueError('duplicate decision: '+event['id'])
            seen.add(event['id'])
            if any(k not in event or (event[k] is not None and type(event[k]) is not bool)
                   for k in ('changed_course', 'needed_change')):
                raise ValueError('decision labels must be true, false or null')
            evidence = (row['run'], event['receipt'], event['id'])
            actual, needed = event['changed_course'], event['needed_change']
            if actual is None or needed is None:
                unknown += 1
                if event.get('reviewable') is True:
                    unlabelled.append((event.get('trend') == 'advanced', evidence))
                continue
            if needed:
                label = 'true_change' if actual else 'missed_change'
                if actual:
                    at, changed = event.get('at'), (event.get('next') or {}).get('at')
                    if (type(at) in (int, float) and type(changed) in (int, float) and
                            math.isfinite(at) and math.isfinite(changed) and 0 <= at <= changed):
                        latencies.append(changed - at)
            else:
                label = 'false_alarm' if actual else 'true_continue'
            counts[label] += 1
            if label == 'missed_change':
                missed.append(evidence)
            if label == 'false_alarm':
                alarms.append(evidence)
    positives = counts['missed_change'] + counts['true_change']
    negatives = counts['false_alarm'] + counts['true_continue']
    if not negatives:
        unlabelled.sort(key=lambda row: not row[0])
    elif not positives:
        unlabelled.sort(key=lambda row: row[0])
    summary = dict(**counts, covered_runs=covered, missing_runs=len(rows)-covered, unknown_decisions=unknown,
                   change_denominator=positives, continue_denominator=negatives, unlabelled_reviewable=len(unlabelled),
                   miss_rate=counts['missed_change']/positives if positives else None,
                   false_alarm_rate=counts['false_alarm']/negatives if negatives else None,
                   correction_latency_seconds=dict(measured=len(latencies), missing=positives-len(latencies),
                                                  median=median(latencies) if latencies else None))
    return summary, missed, alarms, [basis for _, basis in unlabelled]


def loop_score(rows, reviews=()):
    """Score one window of plugin goals. Keep every submission and its evidence gaps."""
    if not isinstance(rows, list):
        raise ValueError('runs must be an array')
    sources = {}
    qualified = failed = zero_touch = zero_touch_unknown = 0
    false_completions, unresolved_claims = [], []
    incomplete, missing_outcomes, handovers = [], [], []
    costs = {key: [] for key in ('wall_seconds', 'tokens', 'interventions', 'protocol_only_turns')}
    timed = dict(submitted=0, qualified=0, unknown=0)
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ('run', 'receipt')):
            raise ValueError('each submitted goal needs a run identity and evidence reference')
        run = row['run']
        if run in sources:
            raise ValueError('duplicate run: '+run)
        sources[run] = row['receipt']
        for key in ('delivered_on_time', 'accepted', 'completion_claimed'):
            if key not in row or (row[key] is not None and type(row[key]) is not bool):
                raise ValueError(key+' must be true, false or null')
        for key, values in costs.items():
            if row.get(key) is not None:
                values.append(number(row[key], key, integer=key != 'wall_seconds'))
        mode = row.get('deadline_mode', 'limited')
        if mode not in ('limited', 'unlimited'):
            raise ValueError('invalid deadline_mode')
        handed, accepted, claim = row['delivered_on_time'], row['accepted'], row['completion_claimed']
        if mode == 'unlimited':
            if handed is not None or 'delivered' not in row or row['delivered'] is not None and type(row['delivered']) is not bool:
                raise ValueError('unlimited goal needs delivered and a null delivered_on_time')
            handed = row['delivered']
        else:
            timed['submitted'] += 1
            timed['qualified'] += int(handed is True and accepted is True)
            timed['unknown'] += int(handed is not False and accepted is not False and (handed is None or accepted is None))
        if handed is False or accepted is False:
            incomplete.append(run)
            failed += 1
        elif handed is True and accepted is True:
            qualified += 1
            if row.get('interventions') == 0:
                zero_touch += 1
            elif row.get('interventions') is None:
                zero_touch_unknown += 1
        else:
            missing_outcomes.append(run)
            if row.get('interventions') in (None, 0):
                zero_touch_unknown += 1
        if claim is True and accepted is False:
            false_completions.append(run)
        elif claim is not False and accepted is not True:
            unresolved_claims.append(run)
        if (row.get('interventions') or 0) > 0:
            handovers.append(run)

    total, unknown = len(rows), len(missing_outcomes)
    timed['qualified_rate_bounds'] = ([timed['qualified']/timed['submitted'],
        (timed['qualified']+timed['unknown'])/timed['submitted']] if timed['submitted'] else None)
    def rate_bounds(low, missing):
        return [low/total, (low+missing)/total] if total else None
    spending = {}
    for key, values in costs.items():
        complete = len(values) == total and total > 0
        spending[key] = dict(observed=len(values), missing=total-len(values), known_sum=sum(values) if values else None,
                             per_qualified=sum(values)/qualified if complete and qualified and not unknown else None)
    drift, missed, alarms, unlabelled = drift_counts(rows)
    def run_evidence(runs):
        return [(run, sources[run], None) for run in runs]

    priority = [
        ('review-false-completion', run_evidence(false_completions)),
        ('inspect-missed-delivery', run_evidence(incomplete)),
        ('inspect-missed-change', missed),
        ('inspect-unnecessary-change', alarms),
        ('inspect-handover', run_evidence(handovers)),
        ('resolve-missing-outcome', run_evidence(missing_outcomes)),
        ('verify-completion-evidence', run_evidence(unresolved_claims)),
        ('label-unreviewed-decision', unlabelled),
    ]
    findings = [(action, *evidence) for action, events in priority for evidence in events]
    actions = {action for action, _ in priority}
    reviewed = set()
    for item in reviews:
        if not isinstance(item, dict):
            raise ValueError('invalid decision review')
        key = (item.get('action'), item.get('run'), item.get('basis'), item.get('decision'))
        if (not all(isinstance(x, str) and x.strip() for x in key[:3])
                or (key[3] is not None and (not isinstance(key[3], str) or not key[3].strip()))
                or key[0] not in actions or key[1] not in sources
                or key in reviewed or item.get('outcome') not in ('expected', 'fixed-in-replay', 'inconclusive')
                or not isinstance(item.get('receipt'), str) or not item['receipt'].strip()):
            raise ValueError('unmatched, duplicate or unsupported decision review')
        if key[0] == 'review-false-completion' and item['outcome'] == 'expected':
            raise ValueError('a confirmed false completion cannot be marked expected')
        reviewed.add(key)
    fallback = 'await-evidence' if reviewed or not total else 'no-change'
    focus = dict(action=fallback, run=None)
    for action, run, basis, decision in findings:
        if (action, run, basis, decision) not in reviewed:
            focus = dict(action=action, run=run, basis=basis)
            if decision is not None:
                focus['decision'] = decision
            break
    return dict(submitted=total, qualified=qualified, failed=failed, unknown=unknown,
                timed=timed, unlimited_submitted=total-timed['submitted'],
                qualified_rate_bounds=rate_bounds(qualified, unknown),
                zero_touch_qualified=zero_touch, zero_touch_rate_bounds=rate_bounds(zero_touch, zero_touch_unknown),
                false_completions=false_completions, unknown_false_completions=unresolved_claims,
                costs=spending, drift=drift, reviewed=len(reviewed), next_review=focus)


def cohort(rows, protocol):
    variants = sorted({row['variant'] for row in rows})
    totals = {variant:aggregate([row for row in rows if row['variant']==variant]) for variant in variants}
    families = {case['id']:case['family'] for case in protocol['cases']}
    by_family = {family:{variant:aggregate([row for row in rows
                    if row['variant']==variant and families[row['case']]==family]) for variant in variants}
                 for family in sorted(set(families.values()))}
    indexed = {(row['case'], row['variant']):row for row in rows}
    paired = {}
    for variant in variants:
        if variant == 'bare':
            continue
        pairs = [(indexed.get((case['id'], 'bare')), indexed.get((case['id'], variant)))
                 for case in protocol['cases']]
        complete = all(a is not None and b is not None for a,b in pairs)
        matched = [(a,b) for a,b in pairs if a is not None and b is not None]
        wins = sum(not a['qualified'] and b['qualified'] for a,b in matched)
        losses = sum(a['qualified'] and not b['qualified'] for a,b in matched)
        base, candidate = totals.get('bare', {}), totals[variant]
        cost = base.get('wall_seconds_per_qualified')
        candidate_cost = candidate['wall_seconds_per_qualified']
        gain = 1-candidate_cost/cost if cost and candidate_cost is not None and complete else None
        enough = all(sum(families[a['case']]==family for a,b in matched) >= protocol.get('minimum_pairs',3)
                     for family in by_family)
        eligible = (complete and enough and protocol.get('evidence_kind') == 'live-native'
                    and all(row.get('settings_verified', True) for row in rows))
        paired[variant] = dict(pairs=len(matched), delivery_wins=wins, delivery_losses=losses,
            delivery_ties=len(matched)-wins-losses, all_attempt_wall_gain=gain,
            criteria_met=bool(eligible and losses==0 and gain is not None
                              and gain>=protocol.get('minimum_cost_gain',.2)),
            eligible_for_cohort_decision=eligible,
            interpretation='descriptive matched cohort only; no general superiority claim')
    return dict(totals=totals, by_family=by_family, paired=paired)


RSI_FAMILIES = ('one-off', 'interrupted', 'recurring')
RSI_ARMS = ('plugin', 'native')


def lower_cost(plugin, native, points, *, floor=0, fraction=0):
    difference = abs(plugin-native)
    if difference == 0 or difference < max(floor, fraction*max(plugin, native)):
        return (points/2, points/2)
    return (points, 0) if plugin < native else (0, points)


def rsi_pair(plugin, native):
    if not plugin['qualified'] or not native['qualified']:
        return tuple(100 if arm['qualified'] else 0 for arm in (plugin, native))
    wall = lower_cost(plugin['wall_seconds'], native['wall_seconds'], 20, floor=5, fraction=.10)
    intervention = lower_cost(plugin['interventions'], native['interventions'], 15, floor=1)
    workers = lower_cost(plugin['worker_seconds'], native['worker_seconds'], 15, fraction=.10)
    return tuple(50+sum(costs) for costs in zip(wall, intervention, workers))


def rsi_arm(row, primary):
    """Book all actual business attempts and the product learning in their window."""
    attempts = row.get('attempts', [])
    if not isinstance(attempts, list):
        raise RuntimeError('expected observed business attempts')
    by_id = {attempt['id']:attempt for attempt in attempts}
    if len(by_id) != len(attempts):
        raise RuntimeError('duplicate business attempt')
    workers = [number(a['worker_seconds'], 'worker seconds') for a in attempts if a.get('worker_seconds') is not None]
    outcomes = [a['qualified'] for a in attempts if a.get('receipt') and type(a.get('qualified')) is bool]
    setup, learning = row.get('setup_seconds'), row.get('learning_worker_seconds')
    if setup is not None:
        number(setup, 'setup seconds')
    if learning is not None:
        number(learning, 'product learning worker seconds')
    output = dict(scoreable=False, critical=[flag for a in attempts for flag in a.get('critical', [])],
        setup_seconds=setup, learning_worker_seconds=learning, attempts=len(attempts),
        known_worker_seconds=sum(workers)+(learning or 0), worker_seconds_missing=len(attempts)-len(workers)+int(learning is None),
        known_qualified=sum(outcomes), outcome_missing=len(attempts)-len(outcomes))
    delivery = by_id.get(primary, {})
    if (not delivery or None in (setup, learning) or output['outcome_missing'] or output['worker_seconds_missing']
            or any(delivery.get(key) is None for key in ('wall_seconds', 'interventions', 'submitted_epoch'))):
        return output
    return dict(output, scoreable=True, qualified=delivery['qualified'], receipt=delivery['receipt'],
                submitted_epoch=number(delivery['submitted_epoch'], 'native submission time'),
                wall_seconds=number(delivery['wall_seconds'], 'delivery seconds')+setup/len(attempts),
                worker_seconds=delivery['worker_seconds']+learning/len(attempts),
                interventions=number(delivery['interventions'], 'interventions', integer=True))


def rsi_product_cohort(groups, observed):
    """Apply §4 to the preregistered groups and independently verified business receipts.

    Each observed row supplies both arms' project-window attempts. Attempt worker
    seconds already exclude overlapping parent wait, and deployment worker seconds
    include every product-side search, qualification and trial. Confirmed deadline
    failures have qualified=false; a missing independent or native verdict is null.
    """
    registered = {group['source']:group for group in groups}
    if (len(groups) != 18 or len(registered) != len(groups)
            or any(sum(row['family'] == family for row in groups) != 6 for family in RSI_FAMILIES)):
        raise RuntimeError('RSI comparison requires six frozen independent sources in each family')
    by_source = {row['source']:row for row in observed}
    if len(by_source) != len(observed) or set(by_source)-set(registered):
        raise RuntimeError('duplicate or unregistered source observation')
    results = []
    for group in groups:
        source, family = group['source'], group['family']
        order = tuple(group['order'])
        if order not in (RSI_ARMS, RSI_ARMS[::-1]):
            raise RuntimeError('invalid prerandomized order')
        record = by_source.get(source, {})
        arms = {role:rsi_arm(record[role], group['primary']) if role in record else None for role in RSI_ARMS}
        missing = [role for role, row in arms.items() if row is None or not row['scoreable']]
        result = dict(source=source, family=family, arms=arms, missing=missing, scores=None)
        if not missing:
            if arms[order[0]]['submitted_epoch'] >= arms[order[1]]['submitted_epoch']:
                result['missing'] = ['frozen order']
            else:
                result['scores'] = dict(zip(RSI_ARMS, rsi_pair(*(arms[arm] for arm in RSI_ARMS))))
        results.append(result)
    scored = [row for row in results if row['scores'] is not None]
    differences = [row['scores']['plugin']-row['scores']['native'] for row in scored]
    wins, losses = sum(d > 0 for d in differences), sum(d < 0 for d in differences)
    nonzero = wins+losses
    p = sum(math.comb(nonzero, n) for n in range(wins, nonzero+1))/2**nonzero
    qualified = {family:{role:sum(row['arms'][role]['qualified'] for row in scored if row['family'] == family)
                         for role in RSI_ARMS} for family in RSI_FAMILIES}
    costs = {}
    critical = []
    for role in RSI_ARMS:
        arms = [row['arms'][role] for row in results if row['arms'][role] is not None]
        for arm in arms:
            critical.extend(arm['critical'])
        known_time = sum(arm['known_worker_seconds'] for arm in arms)
        known_count = sum(arm['known_qualified'] for arm in arms)
        unknown_groups = len(groups)-len(arms)
        cost_missing = sum(arm['worker_seconds_missing'] for arm in arms)
        outcomes_missing = sum(arm['outcome_missing'] for arm in arms)
        setup_missing = sum(arm['setup_seconds'] is None for arm in arms)
        known_setup = sum(arm['setup_seconds'] or 0 for arm in arms)
        costs[role] = dict(sources=len(arms), missing_sources=unknown_groups,
                           attempts=sum(arm['attempts'] for arm in arms), known_qualified=known_count,
                           known_setup_seconds=known_setup, known_worker_seconds=known_time,
                           setup_missing=setup_missing, worker_seconds_missing=cost_missing, outcomes_missing=outcomes_missing,
                           worker_seconds_per_qualified=known_time/known_count if known_count and
                               not (unknown_groups or cost_missing or outcomes_missing) else None)
    complete = len(scored) == len(groups)
    means = {role:sum(row['scores'][role] for row in scored)/len(scored) for role in RSI_ARMS} if complete else None
    margin = means['plugin']-means['native'] if means is not None else None
    passed = (margin >= 5 and p <= .05 and not critical
              and all(row['plugin'] >= row['native'] for row in qualified.values())) if complete else None
    return dict(decision=passed, groups=results, means=means, mean_margin=margin, qualified=qualified,
                wins=wins, losses=losses, ties=len(scored)-nonzero, sign_p=p if complete else None,
                critical=critical, costs=costs)
