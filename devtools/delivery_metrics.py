"""All-attempt, matched-cohort metrics; absent accounting stays unknown."""
import json
import math
from pathlib import Path
import re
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
                      and (trend in ('baseline', 'advanced', 'no-new-pass', 'regressed') or event.get('diagnostic_trial'))
                      and next_step.get('kind') in ('check', 'Edit', 'Write', 'Read', 'Grep', 'Glob',
                                                    'Bash', 'exec_command', 'apply_patch'))
        identity = event['id']
        row = dict(id=identity, receipt=f'{origin}#{identity}', at=event['at'], trend=trend, action=event['action'],
                   observation=event['observation'], next=next_step or None, reviewable=reviewable,
                   changed_course=None, needed_change=None)
        row.update({key: event[key] for key in ('operations', 'focus', 'outcome', 'selection',
                                                'baseline_action', 'diagnostic_trial', 'advice_from') if key in event})
        if ordinary:
            row.update(artifact=event['artifact'], contract=event.get('contract', record['contract']), controller=event['controller'],
                       open_checks=event['open_checks'], outcome=event.get('outcome'))
        else:
            row.update(files=event.get('files'), checks=event.get('checks'), generation=event.get('generation'),
                       contract=record.get('contract'))
        decisions.append(row)
    if ordinary:
        legacy = sum('id' not in event for event in saved)
        if legacy:
            result['legacy_observations'] = legacy
    return dict(result, decisions=decisions)


def repeated_condition(previous, current):
    """Require a recorded follow-up on the same evidence before carrying time forward."""
    step = previous.get('next') or {}
    outcome = previous.get('outcome') or {}
    linked = (step.get('kind') == 'check' and step.get('decision') == current['id']
              or outcome.get('decision') == current['id'])
    if not linked or any(previous.get(key) != current.get(key)
                         for key in ('contract', 'controller', 'generation', 'checks', 'open_checks')):
        return False
    product = previous.get('artifact') or previous.get('files')
    if not product or product != (current.get('artifact') or current.get('files')):
        return False
    if previous.get('observation') is not None:
        return previous['observation'] == current.get('observation')
    failures = previous.get('failed_cases')
    return (isinstance(failures, dict) and any(failures.values()) and failures == current.get('failed_cases')
            and previous.get('passed') == current.get('passed'))


def review_packet(record, origin, decision, expectation=None):
    """Reveal only time-local facts until a separate expected judgment has been supplied."""
    exported = decision_evidence(record, origin)
    events = exported.get('decisions') or []
    matches = [event for event in events if event['id'] == decision]
    if len(matches) != 1:
        raise ValueError('decision missing or ambiguous')
    event = matches[0]
    result = dict(control_run=exported['run'], decision=decision, basis=event['receipt'])
    if expectation is not None:
        if (not isinstance(expectation, dict) or expectation.keys() != {'decision', 'basis', 'needed_change', 'reason'}
                or expectation['decision'] != decision or expectation['basis'] != event['receipt']
                or expectation['needed_change'] is not None and type(expectation['needed_change']) is not bool
                or not isinstance(expectation['reason'], str) or not expectation['reason'].strip()):
            raise ValueError('expected judgment must identify this decision, its receipt and the time-local reason')
        outcome = event.get('outcome') or {}
        following = next((d for d in events if d['id'] == outcome.get('decision')), None)
        return dict(result, expectation=expectation, operations=event.get('operations', []),
                    next=event.get('next'), outcome=event.get('outcome'),
                    next_measurement=following.get('observation') if following else None)
    fields = ('id', 'at', 'contract', 'checks', 'open_checks', 'files', 'artifact', 'observation', 'selection')
    history = [d for d in events if d['at'] < event['at']
               and all(d.get(k) == event.get(k) for k in ('contract', 'controller', 'generation'))]
    result.update(objective=record.get('objective'), requirement=(event.get('focus') or {}).get('requirement'),
                  previous=[{k: d[k] for k in fields if k in d} for d in history],
                  current={k: event[k] for k in fields if k in event})
    return result


def correction_delays(decisions):
    latencies = []
    missing = 0
    first = previous = None
    for event in decisions:
        needed, actual = event['needed_change'], event['changed_course']
        if first and (needed is False or not repeated_condition(previous, event)):
            missing += 1
            first = None
        if needed is True and first is None:
            first = event
        if first and actual is True:
            if 'operations' in event:
                tool = event.get('corrective_tool')
                correction = next((step for step in event['operations'] if tool and step.get('tool_use_id') == tool
                                   and step.get('ok') is True), {})
            else:
                correction = event.get('next') or {}
            start, decision, end = first.get('at'), event.get('at'), correction.get('at')
            times = (start, decision, end)
            if all(type(t) in (float, int) and math.isfinite(t) for t in times) and 0 <= start <= decision <= end:
                latencies.append(end - start)
            else:
                missing += 1
            first = None
        previous = event
    return latencies, missing + int(first is not None)


def drift_counts(rows):
    """Compare actual routing with independent labels based on facts available at that decision."""
    covered = unknown = 0
    counts = dict(true_change=0, true_continue=0, false_alarm=0, missed_change=0)
    missed, alarms, unlabelled = [], [], []
    latencies = []
    missing_timings = 0
    advice = dict(judged=0, wrong=0, missed_change=0, unnecessary_change=0,
                  correct_with_observed_action=0, correct_but_not_followed=0)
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
            action = event.get('action')
            if needed is not None and action in ('repair', 'change-approach', 'diagnose'):
                advise_change = action != 'repair'
                advice['judged'] += 1
                if advise_change != needed:
                    advice['wrong'] += 1
                    advice['missed_change' if needed else 'unnecessary_change'] += 1
                elif actual is not None:
                    advice['correct_with_observed_action'] += 1
                    advice['correct_but_not_followed'] += int(actual != needed)
            if actual is None or needed is None:
                unknown += 1
                if event.get('reviewable') is True:
                    unlabelled.append((event.get('trend') == 'advanced', evidence))
                continue
            if needed:
                label = 'true_change' if actual else 'missed_change'
            else:
                label = 'false_alarm' if actual else 'true_continue'
            counts[label] += 1
            if label == 'missed_change':
                missed.append(evidence)
            if label == 'false_alarm':
                alarms.append(evidence)
        times, missing = correction_delays(decisions)
        latencies.extend(times)
        missing_timings += missing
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
                   correction_latency_seconds=dict(measured=len(latencies), missing=missing_timings,
                                                  median=median(latencies) if latencies else None))
    advice['error_rate'] = advice['wrong']/advice['judged'] if advice['judged'] else None
    observed = advice['correct_with_observed_action']
    advice['not_followed_rate'] = advice['correct_but_not_followed']/observed if observed else None
    summary['advice'] = advice
    return summary, missed, alarms, [basis for _, basis in unlabelled]


def decision_sample(rows):
    """Select at most one audit per submission, without using its eventual delivery result."""
    candidates = []
    selected = {}
    groups = {'continue': 0, 'change': 0}
    for index, row in enumerate(rows):
        choices = []
        for event in row.get('decisions') or ():
            if not event.get('reviewable') or event.get('action') not in ('repair', 'change-approach', 'diagnose'):
                continue
            group = 'continue' if event['action'] == 'repair' else 'change'
            choices.append((group, event))
        if choices:
            judged = [item for item in choices if item[1]['needed_change'] is not None]
            choices = judged or choices
            candidates.append((len({g for g, _ in choices}), index, choices))
    # Assign single-direction tasks first so that flexible tasks can supply the missing direction.
    for _, index, choices in sorted(candidates):
        group, event = min(choices, key=lambda item: (groups[item[0]], item[1]['id']))
        groups[group] += 1
        selected[index] = dict(run=rows[index]['run'], decision=event['id'], basis=event['receipt'],
                               advice=group, needed_change=event['needed_change'], changed_course=event['changed_course'])
    return [selected[index] for index in sorted(selected)]


def trial_observations(row):
    observations = []
    decisions = row.get('decisions') or ()
    for event in decisions:
        trial = event.get('diagnostic_trial')
        if not trial:
            continue
        related = [event, *(d for d in decisions if d.get('advice_from') == event['id'])]
        reads = [step for d in related for step in d.get('operations', []) if step.get('ok') is True
                 and step.get('kind') == 'Read' and step.get('path') == trial['record']
                 and step['at'] >= event['at']]
        observations.append(dict(decision=event['id'], mode=trial['mode'], criterion=trial['criterion'],
                                 recommendation=trial['recommendation'],
                                 baseline_action=event.get('baseline_action', event['action']), action=event['action'],
                                 record=trial['record'], first_record_read_seconds=min(
                                     (step['at']-event['at'] for step in reads), default=None),
                                 next_observation=event.get('outcome')))
    return observations


def apply_decision_labels(rows, labels):
    """Attach one independent review per submission to the exact saved native decision."""
    by_run = {row['run']: row for row in rows}
    seen = set()
    for label in labels:
        run = label['run']
        if run not in by_run or run in seen:
            raise ValueError('unknown or duplicate reviewed run')
        seen.add(run)
        decisions = by_run[run].get('decisions') or []
        matches = [d for d in decisions if d['id'] == label['decision'] and d['receipt'] == label['basis']]
        if len(matches) != 1 or not matches[0].get('reviewable'):
            raise ValueError('review must match one reviewable decision and its native evidence')
        event = matches[0]
        basis = label.get('review_basis')
        if (not isinstance(basis, dict) or not all(isinstance(basis.get(k), str) and basis[k].strip()
                                                   for k in ('expected_action', 'observed_action'))):
            raise ValueError('independent review needs grounds for the expected and observed actions')
        updates = {'review_basis': basis}
        for key in ('needed_change', 'changed_course'):
            value = label[key]
            if value is not None and type(value) is not bool:
                raise ValueError('decision labels must be true, false or null')
            if event.get(key) is not None and value is not event[key]:
                raise ValueError('independent review conflicts with an existing decision label')
            updates[key] = value
        if 'corrective_tool' in label:
            tool = label['corrective_tool']
            if (updates['changed_course'] is not True or not isinstance(tool, str) or not tool
                    or not any(step.get('tool_use_id') == tool and step.get('ok') is True
                               for step in event.get('operations', []))):
                raise ValueError('corrective tool must be a successful observed action for this decision')
            updates['corrective_tool'] = tool
        by_run[run] = dict(by_run[run], decisions=[dict(d, **updates) if d is event else d for d in decisions])
    return [by_run[row['run']] for row in rows]


def failed_replay_evidence(original, replay, review):
    """Validate a replay against the original finding, using independently observed facts."""
    request = original.get('request_sha256')
    if not isinstance(request, str) or not re.fullmatch('[0-9a-f]{64}', request) or replay.get('request_sha256') != request:
        return 'original-request-unmatched'
    if original.get('deadline_mode', 'limited') != replay.get('deadline_mode', 'limited'):
        return 'deadline-policy-changed'
    if original.get('requested_seconds') != replay.get('requested_seconds'):
        return 'deadline-budget-changed'
    if original['accepted'] is False:
        prior_checks, replay_checks = original.get('checks') or {}, replay.get('checks') or {}
        if not isinstance(prior_checks, dict) or not isinstance(replay_checks, dict):
            return 'failed-requirements-unproven'
        failures = {name: check for name, check in prior_checks.items()
                    if isinstance(check, dict) and check.get('passed') is False}
        if not failures:
            return 'failed-requirements-unproven'
        for name, failed in failures.items():
            check = replay_checks.get(name)
            if (not isinstance(check, dict) or check.get('passed') is not True or any(
                    field in failed and failed[field] != check.get(field) for field in ('input', 'expected'))):
                return 'failed-requirements-unproven'
    if review['action'] == 'inspect-handover' and replay.get('interventions') != 0:
        return 'handover-still-unresolved'
    if review.get('decision') is not None:
        before = next(decision for decision in original['decisions'] if decision['id'] == review['decision'])
        case = before.get('case')
        after = [decision for decision in replay.get('decisions') or []
                 if decision['id'] == review.get('replay_decision') and decision.get('case') == case]
        if (not isinstance(case, str) or not case or len(after) != 1 or after[0]['needed_change'] is None
                or after[0]['needed_change'] is not before['needed_change']
                or after[0]['changed_course'] is not after[0]['needed_change']):
            return 'original-decision-unproven'
    return None


def loop_score(rows, reviews=()):
    """Score one window of plugin goals. Keep every submission and its evidence gaps."""
    if not isinstance(rows, list):
        raise ValueError('runs must be an array')
    sources = {}
    runs_by_id, runs_by_receipt, qualified_runs = {}, {}, set()
    qualified = failed = zero_touch = zero_touch_unknown = 0
    false_completions, unresolved_claims = [], []
    incomplete, missing_outcomes, handovers = [], [], []
    costs = {key: [] for key in ('wall_seconds', 'settlement_seconds', 'tokens', 'interventions',
                                'protocol_only_turns', 'post_submit_protocol_tools')}
    timed = dict(submitted=0, qualified=0, unknown=0)
    delivery_outcomes = []
    unknown_deadline = 0
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ('run', 'receipt')):
            raise ValueError('each submitted goal needs a run identity and evidence reference')
        run = row['run']
        if run in sources:
            raise ValueError('duplicate run: '+run)
        sources[run] = row['receipt']
        runs_by_id[run] = row
        runs_by_receipt.setdefault(row['receipt'], []).append(row)
        for key in ('delivered_on_time', 'accepted', 'completion_claimed'):
            if key not in row or (row[key] is not None and type(row[key]) is not bool):
                raise ValueError(key+' must be true, false or null')
        for key, values in costs.items():
            if row.get(key) is not None:
                values.append(number(row[key], key, integer=not key.endswith('_seconds')))
        mode = row.get('deadline_mode', 'limited')
        if mode not in ('limited', 'unlimited', 'unknown'):
            raise ValueError('invalid deadline_mode')
        handed, accepted, claim = row['delivered_on_time'], row['accepted'], row['completion_claimed']
        if mode != 'limited':
            if handed is not None or 'delivered' not in row or row['delivered'] is not None and type(row['delivered']) is not bool:
                raise ValueError('goal without a known deadline needs delivered and a null delivered_on_time')
            handed = row['delivered']
            if mode == 'unknown':
                unknown_deadline += 1
                if handed is True:
                    handed = None
        else:
            timed['submitted'] += 1
            timed['qualified'] += int(handed is True and accepted is True)
            timed['unknown'] += int(handed is not False and accepted is not False and (handed is None or accepted is None))
        if handed is False or accepted is False:
            incomplete.append(run)
            failed += 1
        elif handed is True and accepted is True:
            qualified += 1
            qualified_runs.add(run)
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
        reward = None
        if run in qualified_runs:
            reward = 1
        elif handed is False or accepted is False:
            reward = 0
        delivery_outcomes.append(dict(run=run, reward=reward,
                                      false_completion=None if run in unresolved_claims else run in false_completions,
                                      interventions=row.get('interventions'), wall_seconds=row.get('wall_seconds'),
                                      diagnostic_mode=row.get('diagnostic_mode'), withdrawn_at=row.get('trial_withdrawn'),
                                      diagnostic_observations=trial_observations(row)))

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
    open_findings = set(findings)
    actions = {action for action, _ in priority}
    seen_reviews, reviewed, unverified_replays = set(), set(), []
    for item in reviews:
        if not isinstance(item, dict):
            raise ValueError('invalid decision review')
        key = (item.get('action'), item.get('run'), item.get('basis'), item.get('decision'))
        if (not all(isinstance(x, str) and x.strip() for x in key[:3])
                or (key[3] is not None and (not isinstance(key[3], str) or not key[3].strip()))
                or key[0] not in actions or key[1] not in sources
                or key in seen_reviews or item.get('outcome') not in ('expected', 'fixed-in-replay', 'inconclusive')
                or not isinstance(item.get('receipt'), str) or not item['receipt'].strip()):
            raise ValueError('unmatched, duplicate or unsupported decision review')
        if key[0] == 'review-false-completion' and item['outcome'] == 'expected':
            raise ValueError('a confirmed false completion cannot be marked expected')
        seen_reviews.add(key)
        if key not in open_findings:
            continue
        if item['outcome'] == 'fixed-in-replay':
            matches = runs_by_receipt.get(item['receipt'], [])
            if len(matches) != 1:
                reason = 'replay-receipt-unresolved'
            elif matches[0]['run'] == key[1] or matches[0]['run'] not in qualified_runs:
                reason = 'replay-not-qualified'
            else:
                reason = failed_replay_evidence(runs_by_id[key[1]], matches[0], item)
            if reason:
                unverified_replays.append(dict(item, reason=reason))
                continue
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
                timed=timed, unlimited_submitted=total-timed['submitted']-unknown_deadline,
                unknown_deadline_submitted=unknown_deadline,
                qualified_rate_bounds=rate_bounds(qualified, unknown),
                zero_touch_qualified=zero_touch, zero_touch_rate_bounds=rate_bounds(zero_touch, zero_touch_unknown),
                false_completions=false_completions, unknown_false_completions=unresolved_claims,
                costs=spending, drift=drift, delivery_outcomes=delivery_outcomes, decision_sample=decision_sample(rows),
                reviewed=len(reviewed), unverified_replays=unverified_replays,
                next_review=focus)


def release_assignments(release):
    """Index real work registered before it enters the native session."""
    planned = release.get('assigned_tasks', [])
    if not isinstance(planned, list):
        raise ValueError('assigned_tasks must be an array')
    assignments, subjects = {}, set()
    for task in planned:
        required = ('id', 'work_ref', 'project', 'request_sha256', 'task_family')
        if not isinstance(task, dict) or not all(isinstance(task.get(key), str) and task[key].strip() for key in required):
            raise ValueError('assigned work needs its identity, source, project, request and family')
        if (not Path(task['project']).is_absolute() or not re.fullmatch(r'[0-9a-f]{64}', task['request_sha256'])
                or task.get('deadline_mode') not in ('limited', 'unlimited')
                or not isinstance(task.get('acceptance'), list) or not task['acceptance']
                or not all(isinstance(rule, str) and rule.strip() for rule in task['acceptance'])):
            raise ValueError('assigned work needs an exact project, original deadline policy and acceptance criteria')
        number(task.get('registered_at'), 'task registration time')
        subject = (task['project'], task['request_sha256'])
        if task['id'] in assignments or subject in subjects:
            raise ValueError('duplicate assigned task: '+task['id'])
        assignments[task['id']] = task
        subjects.add(subject)
    return assignments


def review_source(name, records):
    if not name:
        return records
    path = Path(name)
    if not path.is_absolute() and records:
        if path.parts[0] == records.parent.name and not (records.parent/path).exists():
            path = records.parent.parent/path
        else:
            path = records.parent/path
    return path.resolve()


def acceptance_verdict(window, records, result, artifact, native_refs):
    reference = result.get('acceptance_receipt')
    if (not isinstance(reference, str) or not isinstance(artifact, str)
            or not re.fullmatch(r'v2-[0-9a-f]{64}', artifact) or result.get('accepted_artifact') != artifact):
        return None
    name, _, anchor = reference.partition('#')
    if not name and not anchor:
        return None
    try:
        source = review_source(name, records)
        native_sources = {review_source(ref.partition('#')[0], records) for ref in native_refs if isinstance(ref, str)}
        if source in native_sources:
            return None
        if name and source != records:
            if source.suffix != '.json' or not source.is_file():
                return None
            document = json.loads(source.read_bytes())
        else:
            document = window
        if not isinstance(document, dict):
            return None
        if anchor:
            candidates = [row for row in document.get('assignment_reviews', [])
                          if isinstance(row, dict) and row.get('receipt_id') == anchor]
            if anchor in document:
                candidates.append(document[anchor])
            if len(candidates) != 1:
                return None
            review = candidates[0]
        else:
            review = document
        if not isinstance(review, dict) or any(review.get(key) != result.get(key)
                for key in ('run', 'build_sha256', 'request_sha256')) or review.get('artifact') != artifact:
            return None
        judgment = review.get('independent_acceptance', review)
        if (isinstance(judgment, dict) and judgment.get('accepted_artifact', artifact) == artifact
                and type(judgment.get('passed')) is bool):
            return judgment['passed']
    except (OSError, ValueError, TypeError, RuntimeError):
        pass
    return None


def release_score(window, records=None):
    """Score the first twenty real submissions recorded for one installed build."""
    records = Path(records).resolve() if records else None
    release = window['release_window']
    build = release['build_sha256']
    if not isinstance(build, str) or not re.fullmatch(r'[0-9a-f]{64}', build):
        raise ValueError('release window needs the installed build SHA-256')
    admissions, outcomes = release['admissions'], window.get('runs', [])
    if not isinstance(admissions, list) or not isinstance(outcomes, list):
        raise ValueError('admissions and runs must be arrays')
    live = 'observed_native_terminals' in window
    observed = window.get('observed_native_terminals', [])
    if not isinstance(observed, list):
        raise ValueError('observed native terminals must be an array')
    proved = {}
    for entry in observed:
        identity = entry.get('run') if isinstance(entry, dict) else None
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError('observed native terminal needs a run identity')
        if identity in proved:
            raise ValueError('duplicate observed native terminal: '+identity)
        proved[identity] = entry
    by_run = {}
    for outcome in outcomes:
        run = outcome['run']
        if run in by_run:
            raise ValueError('duplicate release outcome: '+run)
        by_run[run] = outcome
    assignments = release_assignments(release)
    seen_runs, seen_receipts, seen_native_receipts, seen_assignments, families = set(), set(), set(), set(), set()
    source_counts = {'natural': 0, 'assigned': 0}
    scored, unreviewed_completion, missing_times, missing_terminals = [], [], [], []
    prior_time = 0
    for entry in admissions:
        run, receipt, family, request = (entry.get(key) for key in ('run', 'receipt', 'task_family', 'request_sha256'))
        if (not all(isinstance(key, str) and key.strip() for key in (run, receipt, request))
                or family is not None and (not isinstance(family, str) or not family.strip())
                or not re.fullmatch(r'[0-9a-f]{64}', request)
                or entry.get('source') not in ('natural', 'assigned') or entry.get('build_sha256') != build
                or entry.get('deadline_mode') not in ('limited', 'unlimited', 'unknown')):
            raise ValueError('invalid admission: expected a natural submission or registered real task of this build')
        submitted = number(entry.get('submitted_at'), 'submission time')
        assigned = entry.get('assigned_task')
        if entry['source'] == 'assigned':
            task = assignments.get(assigned) if isinstance(assigned, str) else None
            if (task is None or assigned in seen_assignments or submitted < task['registered_at']
                    or any(entry.get(key) != task[key] for key in ('project', 'request_sha256', 'task_family', 'deadline_mode'))):
                raise ValueError('admission differs from work registered before submission: '+run)
            seen_assignments.add(assigned)
        elif assigned is not None:
            raise ValueError('natural submission cannot cite an assigned work identity: '+run)
        if submitted < prior_time or run in seen_runs or receipt in seen_receipts:
            raise ValueError('release admissions must be unique and in submission order')
        seen_runs.add(run)
        seen_receipts.add(receipt)
        prior_time = submitted
        result = by_run.get(run, {})
        if result and (result.get('request_sha256') != request or result.get('build_sha256') != build):
            raise ValueError('release outcome does not match the admitted request and build: '+run)
        if len(scored) == 20:
            continue
        source_counts[entry['source']] += 1
        if family is not None:
            families.add(family)
        row = dict(result, run=run, receipt=receipt, deadline_mode=entry['deadline_mode'])
        proof = proved.get(run)
        recorded_terminal = result.get('native_receipt')
        terminal = proof.get('native_receipt') if proof is not None else recorded_terminal
        # Live delivery requires a terminal reconstructed from the admitted session.
        native = (not live or proof is not None) and isinstance(terminal, str) and bool(terminal.strip())
        if native:
            if terminal in seen_native_receipts:
                raise ValueError('native terminal is shared by multiple release submissions: '+terminal)
            seen_native_receipts.add(terminal)
        artifact = proof.get('artifact') if proof is not None else result.get('artifact')
        row['delivered'] = result.get('delivered') if native else None
        row['delivered_on_time'] = result.get('delivered_on_time') if native else None
        row['completion_claimed'] = result.get('completion_claimed') if native else None
        row['accepted'] = acceptance_verdict(window, records, result, artifact, (receipt, terminal, recorded_terminal))
        if row['completion_claimed'] is None or row['completion_claimed'] is True and row['accepted'] is None:
            unreviewed_completion.append(run)
        ended = (proof or result).get('terminal_at') if native else None
        row['wall_seconds'] = None if ended is None else number(ended, 'terminal time')-submitted
        if (row['delivered_on_time'] if entry['deadline_mode'] == 'limited' else row['delivered']) is True:
            if row['wall_seconds'] is None:
                missing_times.append(run)
        if live and not native:
            missing_terminals.append(run)
        scored.append(row)
    if set(by_run) - seen_runs:
        raise ValueError('release outcomes include an unadmitted run')
    review_runs = {row['run'] for row in scored}
    report = loop_score(scored, [item for item in window.get('reviews', []) if item.get('run') in review_runs])
    pending_assignments = [key for key in assignments if key not in seen_assignments]
    if pending_assignments and len(scored) < 20 and report['next_review']['action'] == 'await-evidence':
        report['next_review'] = dict(action='start-assigned-task', task=pending_assignments[0], run=None)
    ready = (len(scored) == 20 and len(families) >= 3 and report['zero_touch_qualified'] >= 18
             and not report['false_completions'] and not unreviewed_completion and not missing_times)
    report['release'] = dict(ready_for_nine=ready, build_sha256=build, submissions_required=20,
        zero_touch_required=18, task_families_required=3, task_families=sorted(families),
        unreviewed_completion=unreviewed_completion, missing_delivery_times=missing_times,
        missing_native_terminals=missing_terminals,
        native_proof_mode='live' if live else 'archived',
        submissions_by_source=source_counts, pending_assigned_tasks=pending_assignments)
    return report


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
