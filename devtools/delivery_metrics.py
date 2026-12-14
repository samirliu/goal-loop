"""All-attempt, matched-cohort metrics; absent accounting stays unknown."""
import hashlib
import importlib.util
import json
import math
from datetime import datetime
from pathlib import Path
import re
from statistics import median


_SPEC = importlib.util.spec_from_file_location(
    'decision_receipt', Path(__file__).resolve().parents[1]/'scripts/goal_feedback.py')
decision_receipt = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(decision_receipt)

ACTIONS = frozenset(('continue', 'change', 'verify', 'wait', 'submit', 'handoff'))
ADVICE_ACTIONS = {
    'repair': 'continue', 'repair-review': 'continue', 'change-approach': 'change', 'diagnose': 'change',
    'review': 'verify', 'verify': 'verify', 'observe': 'verify', 'request-review': 'verify',
    'resolve-review-conflict': 'change', 'resolve-review-evidence': 'change',
    'wait': 'wait', 'paused': 'wait', 'submit': 'submit', 'deliver': 'submit',
    'report-gap': 'handoff', 'handoff': 'handoff',
}

def number(value, name, integer=False):
    if (type(value) not in ((int,) if integer else (int, float)) or value < 0
            or type(value) is int and value > 2**63-1
            or type(value) is float and not math.isfinite(value)):
        raise RuntimeError('invalid '+name)
    return value


def final_check_to_gate(rows, version_field, delivered, required, gate_at):
    """Time from the first complete tool check on the surviving revision to verified delivery."""
    if not delivered or not required or gate_at is None:
        return None
    candidate = None
    required = set(required)
    completed = (row for row in rows if row.get('at') is not None and row['at'] <= gate_at)
    for row in sorted(completed, key=lambda row: row['at']):
        scope = set(row.get('checks', ()))
        passed = set(decision_receipt.passed_checks(row.get('observation')) or ())
        if row.get(version_field) != delivered or (scope & required) - passed:
            candidate = None
        elif (candidate is None and row.get('source') == 'tool' and not row.get('evidence')
              and required <= scope and required <= passed
              and (version_field != 'files' or row.get('selection') == 'all' and row.get('code') == 0)):
            candidate = row
    if candidate is None:
        return None
    return dict(decision=candidate['id'], checked_at=candidate['at'], gate_at=gate_at,
                seconds=round(gate_at-candidate['at'], 3))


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
        if 'boundaries' in record:
            result['decisions'] = record['boundaries']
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
        before, stamp = event.get('before'), event.get('before_sha256')
        if before is not None or stamp is not None:
            if (not isinstance(before, dict) or stamp != decision_receipt.decision_digest(before)
                    or before.get('control_run') != result['run']
                    or before.get('contract') != event.get('contract', record['contract'])
                    or before.get('current') != decision_receipt.decision_inputs(event)):
                raise ValueError('decision before_sha256 does not match native evidence: '+identity)
            reviewable = bool(before.get('requirements') and before.get('objective'))
        row = dict(id=identity, receipt=f'{origin}#{identity}', at=event['at'], trend=trend, action=event['action'],
                   observation=event['observation'], next=next_step or None, reviewable=reviewable,
                   changed_course=None, needed_change=None)
        row.update({key: event[key] for key in ('operations', 'focus', 'outcome', 'selection', 'terminal', 'tool_use_id',
                                                'baseline_action', 'diagnostic_trial', 'advice_from', 'visual',
                                                'local_trial_eligible', 'local_trial', 'method_work',
                                                'route','execution_route','evidence','regressed_checks') if key in event})
        if before is not None:
            row.update(before=before, before_sha256=stamp, control_run=result['run'],
                       advised_action=event.get('advised_action', ADVICE_ACTIONS.get(event['action'])))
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
    if ordinary and Path(origin).name == 'verification-feedback.json':
        folder = Path(origin).parent/'host'/'turns'
        if folder.is_dir() and not folder.is_symlink():
            boundaries = boundary_evidence(folder, record['run'])['boundaries']
            decisions = sorted([*decisions, *boundaries], key=lambda row:row['at'])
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
    if event.get('before_sha256'):
        result['before_sha256'] = event['before_sha256']
        if expectation is None:
            return dict(result, **{key: value for key, value in event['before'].items() if key != 'control_run'})
        validate_expectation(expectation, result)
        outcome = event.get('outcome') or {}
        following = next((d for d in events if d['id'] == outcome.get('decision')), None)
        return dict(result, expectation=expectation, advised_action=event['advised_action'],
                    operations=event.get('operations', []), next=event.get('next'), outcome=event.get('outcome'),
                    terminal=event.get('terminal'), local_trial=event.get('local_trial'), method_work=event.get('method_work'),
                    next_measurement=following.get('observation') if following else None)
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


def validate_expectation(expectation, identity):
    fields = ('control_run', 'decision', 'before_sha256')
    if (not isinstance(expectation, dict)
            or set(expectation) != {*fields, 'basis', 'allowed_actions', 'reason'}
            or any(expectation[key] != identity[key] for key in fields)
            or not isinstance(expectation['basis'], str) or not expectation['basis'].strip()
            or not isinstance(expectation['reason'], str) or not expectation['reason'].strip()):
        raise ValueError('expected judgment must identify the frozen decision and its before_sha256')
    allowed_actions(expectation['allowed_actions'])


def allowed_actions(value):
    if value is None:
        return None
    if (not isinstance(value, list) or not value or any(not isinstance(action, str) or action not in ACTIONS
                                                       for action in value) or len(set(value)) != len(value)):
        raise ValueError('expected a nonempty set of allowed actions or null')
    return sorted(value)


def correction_segments(row):
    segments = []
    first = previous = None

    def close(state, seconds=None, receipt=None):
        segments.append(dict(run=row['run'], decision=first['id'], basis=first['receipt'], state=state,
                             seconds=seconds, action_receipt=receipt))

    for event in row.get('decisions') or ():
        needed, actual = event['needed_change'], event['changed_course']
        if first and (needed is False or not repeated_condition(previous, event)):
            close('missing')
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
                close('corrected', end-start, correction.get('tool_use_id') or event['receipt'])
            else:
                close('missing')
            first = None
        previous = event
    if first:
        terminal = previous.get('terminal') or {}
        state = 'missing'
        if terminal and previous.get('actual_action') == terminal.get('action'):
            state = 'ended-without-correction'
        elif row.get('execution_state') in ('active', 'continuing', 'awaiting-terminal'):
            state = 'in-progress'
        close(state)
    return segments


def fraction(n, total, unknown=0):
    return dict(n=n, total=total, unknown=unknown, rate=n/total if total else None)


def probe_audit(cases):
    """Offline labels only. Count a missing probe against known bad fixtures."""
    seen = set()
    invalid, valid = [], []
    for case in cases:
        key, bad, blocked = case['case'], case['invalid'], case['blocked_before_advice']
        if (not key or key in seen or type(bad) is not bool
                or blocked is not None and type(blocked) is not bool):
            raise ValueError('duplicate or invalid independent fixture')
        seen.add(key)
        (invalid if bad else valid).append(blocked)
    def score(rows):
        return fraction(rows.count(True),len(rows),rows.count(None))
    return dict(detection=score(invalid),false_block=score(valid))


def effective_changes(rows):
    n = total = unknown = 0
    for row in rows:
        decisions = row.get('decisions') or []
        indexed = {event['id']:event for event in decisions}
        for event in decisions:
            if event.get('changed_course') is not True:
                continue
            outcome = (event.get('outcome') or {}).get('decision')
            other = indexed.get(outcome)
            if (not other or other is event or other.get('evidence') or
                    any(other.get(k)!=event.get(k) for k in ('contract','checks','generation','controller'))
                    or other.get('trend') not in ('advanced','recovering','regressed','no-new-pass')
                    or other.get('at',0)<event.get('at',0)):
                unknown += 1
                continue
            total += 1
            n += other['trend'] in ('advanced','recovering') and not other.get('regressed_checks')
    return fraction(n,total,unknown)


def drift_counts(rows):
    """Compare actual routing with independent labels based on facts available at that decision."""
    covered = unknown = 0
    counts = dict(true_change=0, true_continue=0, false_alarm=0, missed_change=0)
    missed, alarms, unlabelled = [], [], []
    segments = []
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
        segments.extend(correction_segments(row))
    latencies = [item['seconds'] for item in segments if item['seconds'] is not None]
    missing_timings = len(segments)-len(latencies)
    positives = counts['missed_change'] + counts['true_change']
    negatives = counts['false_alarm'] + counts['true_continue']
    if not negatives:
        unlabelled.sort(key=lambda row: not row[0])
    elif not positives:
        unlabelled.sort(key=lambda row: row[0])
    summary = dict(**counts, correction_segments=segments, covered_runs=covered, missing_runs=len(rows)-covered, unknown_decisions=unknown,
                   change_denominator=positives, continue_denominator=negatives, unlabelled_reviewable=len(unlabelled),
                   miss_rate=counts['missed_change']/positives if positives else None,
                   false_alarm_rate=counts['false_alarm']/negatives if negatives else None,
                   correction_latency_seconds=dict(measured=len(latencies), missing=missing_timings,
                                                  median=median(latencies) if latencies else None))
    advice['error_rate'] = advice['wrong']/advice['judged'] if advice['judged'] else None
    observed = advice['correct_with_observed_action']
    advice['not_followed_rate'] = advice['correct_but_not_followed']/observed if observed else None
    summary['advice'] = advice
    summary['effective_changes'] = effective_changes(rows)
    return summary, missed, alarms, [basis for _, basis in unlabelled]


def decision_sample(rows):
    """Select at most one audit per submission, without using its eventual delivery result."""
    candidates = []
    selected = {}
    groups = {'continue': 0, 'change': 0}
    for index, row in enumerate(rows):
        native = [event for event in row.get('decisions') or () if event.get('before_sha256')]
        if native:
            event = next((item for item in native if item.get('reviewable')), None)
            if event is not None:
                selected[index] = dict(run=row['run'], decision=event['id'], basis=event['receipt'],
                                       control_run=event['control_run'], before_sha256=event['before_sha256'],
                                       advice=event['advised_action'], needed_change=event.get('needed_change'),
                                       changed_course=event.get('changed_course'))
            continue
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


REVIEW_FIELDS = ('review_basis', 'needed_change', 'changed_course', 'allowed_actions',
                 'actual_action', 'action_receipt', 'corrective_tool')


def review_updates(event, label):
    basis = label.get('review_basis')
    if (not isinstance(basis, dict) or not all(isinstance(basis.get(k), str) and basis[k].strip()
                                               for k in ('expected_action', 'observed_action'))):
        raise ValueError('independent review needs grounds for the expected and observed actions')
    updates = {'review_basis': basis}
    if event.get('before_sha256'):
        if any(label.get(key) != event[key] for key in ('control_run', 'before_sha256')):
            raise ValueError('review must match the control run and frozen before_sha256')
        if not {'allowed_actions', 'actual_action', 'action_receipt'}.issubset(label):
            raise ValueError('frozen decision review needs allowed and observed actions')
        allowed, actual, receipt = allowed_actions(label['allowed_actions']), label['actual_action'], label['action_receipt']
        if actual is not None and (not isinstance(actual, str) or actual not in ACTIONS):
            raise ValueError('invalid observed action')
        steps = [*event.get('operations', []), event.get('next') or {}]
        tool = next((step for step in steps if step.get('tool_use_id') == receipt and step.get('ok') is True), None)
        terminal = event.get('terminal') or {}
        if (actual is None and receipt is not None or actual is not None and (
                not isinstance(receipt, str) or not receipt or tool is None and
                (receipt != terminal.get('id') or actual != terminal.get('action')))):
            raise ValueError('observed action requires a successful native tool or terminal receipt')
        needed = None if allowed not in (['continue'], ['change']) else allowed == ['change']
        changed = None if actual not in ('continue', 'change') else actual == 'change'
        updates.update(allowed_actions=allowed, actual_action=actual, action_receipt=receipt,
                       needed_change=needed, changed_course=changed)
        if changed and tool is not None:
            updates['corrective_tool'] = receipt
    else:
        if label.get('basis') != event['receipt'] or 'before_sha256' in label:
            raise ValueError('review must match the decision and its native evidence')
        for key in ('needed_change', 'changed_course'):
            value = label[key]
            if value is not None and type(value) is not bool:
                raise ValueError('decision labels must be true, false or null')
            updates[key] = value
        if 'corrective_tool' in label:
            tool = label['corrective_tool']
            if (updates['changed_course'] is not True or not isinstance(tool, str) or not tool
                    or not any(step.get('tool_use_id') == tool and step.get('ok') is True
                               for step in event.get('operations', []))):
                raise ValueError('corrective tool must be a successful observed action for this decision')
            updates['corrective_tool'] = tool
    return updates


def attach_decision_review(event, label):
    updates = review_updates(event, label)
    existing = {key: event[key] for key in REVIEW_FIELDS if key in event}
    conflicts = list(event.get('review_conflicts', []))
    if not conflicts and 'review_basis' in existing and existing != updates:
        conflicts.append(existing)
    if conflicts:
        if updates not in conflicts:
            conflicts.append(updates)
        event = {key: value for key, value in event.items() if key not in REVIEW_FIELDS}
        return dict(event, review_conflicts=conflicts, needed_change=None, changed_course=None)
    return dict(event, **updates)


def decision_quality(rows, sample):
    """Score fixed-sample decisions and separately retain additional targeted findings."""
    regular = {(item['run'], item['decision']) for item in sample if 'before_sha256' in item}
    groups = {'sample': [], 'targeted': []}
    findings = []
    for row in rows:
        for event in row.get('decisions') or ():
            if not event.get('before_sha256') or not event.get('reviewable'):
                continue
            group = 'sample' if (row['run'], event['id']) in regular else 'targeted'
            groups[group].append(event)
            allowed, advised, actual = (event.get(key) for key in ('allowed_actions', 'advised_action', 'actual_action'))
            if allowed and (advised is not None and advised not in allowed or actual is not None and actual not in allowed):
                cause = 'advice' if advised not in allowed and advised is not None else 'execution'
                findings.append(dict(run=row['run'], decision=event['id'], basis=event['receipt'],
                                     before_sha256=event['before_sha256'], control_run=event['control_run'],
                                     cause=cause, allowed_actions=allowed, advised_action=advised, actual_action=actual,
                                     action_receipt=event.get('action_receipt'), judgement=event['review_basis']))

    def rate(wrong, judged):
        return dict(wrong=wrong, judged=judged, rate=wrong/judged if judged else None)

    summary = {}
    for name, events in groups.items():
        known = [d for d in events if d.get('allowed_actions')]
        advised = [d for d in known if d.get('advised_action') is not None]
        observed = [d for d in known if d.get('actual_action') is not None]
        followed = [d for d in observed if d.get('advised_action') in d['allowed_actions']]
        binary_change = [d for d in observed if d.get('needed_change') is True and d.get('changed_course') is not None]
        binary_continue = [d for d in observed if d.get('needed_change') is False and d.get('changed_course') is not None]
        summary[name] = dict(
            eligible=len(events), expected_known=len(known), fully_judged=len(observed), unknown=len(events)-len(observed),
            conflicts=sum(bool(d.get('review_conflicts')) for d in events),
            advice=rate(sum(d['advised_action'] not in d['allowed_actions'] for d in advised), len(advised)),
            execution=rate(sum(d['actual_action'] not in d['allowed_actions'] for d in observed), len(observed)),
            not_followed=rate(sum(d['actual_action'] not in d['allowed_actions'] for d in followed), len(followed)),
            missed_change=rate(sum(d['changed_course'] is False for d in binary_change), len(binary_change)),
            false_alarm=rate(sum(d['changed_course'] is True for d in binary_continue), len(binary_continue)),
            premature_handoffs=sum(d['actual_action'] == 'handoff' and 'handoff' not in d['allowed_actions']
                                   for d in observed))
    return dict(summary, version=23, findings=findings)


def work_counts(rows):
    """Count observed work by original dispatch, including the unclassified denominator."""
    def counts_for_kind():
        return dict(dispatched=0, necessary=0, avoidable=0, unknown=0, losses=[], receipts=[])
    result = {kind: counts_for_kind() for kind in ('check', 'review', 'external')}
    known_runs = 0
    for row in rows:
        work = row.get('work')
        if work is None:
            continue
        known_runs += 1
        decisions = {event['id']: event for event in row.get('decisions') or ()}
        repeated = set()
        for event in decisions.values():
            step = event.get('next') or {}
            following = decisions.get(step.get('decision'))
            if (event.get('allowed_actions') == ['change'] and event.get('actual_action') == 'continue'
                    and step.get('kind') == 'check' and step.get('ok') is True
                    and step.get('tool_use_id') == event.get('action_receipt') and following
                    and repeated_condition(event, following)):
                repeated.add(step['tool_use_id'])
        seen = {}
        for item in work:
            key = item['kind'], item['id']
            if key in seen:
                if seen[key] != item:
                    raise ValueError('conflicting work receipt')
                continue
            seen[key] = item
            if item['kind'] not in result:
                result[item['kind']] = counts_for_kind()
            counts = result[item['kind']]
            counts['dispatched'] += 1
            needed = False if item['kind'] == 'check' and item['id'] in repeated else item['necessary']
            counts['receipts'].append(dict(run=row['run'], call=item['id'], basis=item['basis'], necessary=needed))
            if needed is True:
                counts['necessary'] += 1
            elif needed is False:
                counts['avoidable'] += 1
                counts['losses'].append(dict(run=row['run'], basis=item['basis'], call=item['id']))
            elif needed is None:
                counts['unknown'] += 1
            else:
                raise ValueError('work necessity must be true, false, or null')
    for counts in result.values():
        known = counts['necessary'] + counts['avoidable']
        counts['classified'] = known
        counts['avoidable_rate'] = counts['avoidable']/known if known else None
    return dict(covered_runs=known_runs, missing_runs=len(rows)-known_runs, by_kind=result)


def apply_decision_labels(rows, labels):
    """Attach independent reviews to the exact frozen decision in each submission."""
    by_run = {row['run']: row for row in rows}
    for label in labels:
        run = label['run']
        if run not in by_run:
            raise ValueError('unknown reviewed run')
        decisions = by_run[run].get('decisions') or []
        matches = [d for d in decisions if d['id'] == label['decision'] and d.get('reviewable')]
        if len(matches) != 1:
            raise ValueError('review must match one reviewable decision and its native evidence')
        event = matches[0]
        reviewed = attach_decision_review(event, label)
        by_run[run] = dict(by_run[run], decisions=[reviewed if d is event else d for d in decisions])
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


def policy_usage(rows, trials):
    """Count submissions in the trial scope, once per submission rather than per wire attempt."""
    known = [trials[row['run']] for row in rows if row['run'] in trials]
    result = dict(scope_unknown=len(rows)-len(known))
    for scope, calibration in (('live', False), ('calibration', True)):
        group = [trial for trial in known if trial['calibration'] is calibration]
        eligible = [trial for trial in group if trial['in_scope']]
        counts = dict(in_scope=len(eligible), outside_scope=len(group)-len(eligible))
        for key in ('trigger', 'loaded', 'action', 'delivery', 'gain', 'control'):
            yes = sum(trial.get(key) is True for trial in eligible)
            no = sum(trial.get(key) is False for trial in eligible)
            counts[key] = dict(yes=yes, no=no, unknown=len(eligible)-yes-no, judged=yes+no)
        result[scope] = counts
    return result


def local_trial_metrics(rows):
    seen, qualifications = set(), set()
    counts = dict(eligible=0, offered=0, read=0, read_calls=0, writes=0, used=0, effect_judged=0,
                  results={}, repeated_checks=0, adopted_baseline_checks=0, adopted_checks=0,
                  qualification_seconds=0, trial_wall_seconds=0, cost_missing=0)
    for row in rows:
        for event in row.get('decisions') or []:
            trial = event.get('local_trial')
            if not trial and not event.get('local_trial_eligible'):
                continue
            key = (row['run'], event['id'])
            if key in seen:
                continue
            seen.add(key)
            counts['eligible'] += 1
            if not trial:
                continue
            counts['offered'] += 1
            counts['read'] += bool(trial.get('read'))
            counts['read_calls'] += sum(step.get('kind') == 'Read' for step in trial.get('calls', {}).values())
            counts['writes'] += len(trial.get('writes', []))
            result = trial.get('result') or {}
            qualification = (row['run'], trial['selection']['qualification'])
            if qualification not in qualifications:
                qualifications.add(qualification)
                counts['qualification_seconds'] += trial.get('qualification_seconds') or 0
            counts['trial_wall_seconds'] += result.get('elapsed', 0)
            counts['cost_missing'] += 'elapsed' not in result
            counts['used'] += bool(result.get('used') and trial.get('read'))
            status = result.get('status', 'pending')
            counts['results'][status] = counts['results'].get(status, 0)+1
            counts['effect_judged'] += status in ('adopted', 'no-gain', 'reverted')
            counts['repeated_checks'] += result.get('repeated_checks', len(trial.get('repeats', [])))
            if status == 'adopted':
                counts['adopted_baseline_checks'] += trial['baseline_count']
                counts['adopted_checks'] += result['repeated_checks']
    counts['effect_missing'] = counts['eligible'] - counts['effect_judged']
    runs = {}
    recorded = set()
    charged, first_seen = set(), set()
    for row in rows:
        lookup = {e['id']:e for e in row.get('decisions') or ()}
        for event in row.get('decisions') or ():
            work = event.get('method_work')
            key = (row.get('control_run') or row['run'], event['id'])
            if not work or key in recorded:
                continue
            recorded.add(key)
            item = runs.setdefault(key[0], dict(opportunities=0, eligible=0, trials=0, reused=0,
                outcomes={}, charged_read_lines=0, cost_unknown=0, observed_savings=0,
                peak_depth=0, current_depth=0, judged=0, judged_trials=0, consumed=0, trials_missing_effect=0,
                first_pass_errors_avoided=None, legacy_estimated_avoided=0, failed_attempt_read_lines=0,
                actual_writes=0, failed_calls=0, per_method={}, first_attempts=0, first_passes=0,
                first_unknown=0, reuse_attempts=0, reuse_unknown=0, degraded=0, unknown_use=0,
                checks_of_assumptions={}, skips={},
                initial_read_lines=0, displayed_source_lines=0, guidance_source_lines=0, verified_prior_return_uses=0))
            opportunity = work.get('opportunity')
            if opportunity:
                item['opportunities'] += 1
                item['eligible'] += bool(opportunity['eligible'])
                if not opportunity['eligible']:
                    reason = opportunity.get('reason','unknown')
                    item['skips'][reason] = item['skips'].get(reason,0)+1
            if work.get('probe'):
                status = work['probe']['status']
                item['checks_of_assumptions'][status]=item['checks_of_assumptions'].get(status,0)+1
            item['trials'] += work.get('mode') == 'trial'
            item['guidance_source_lines'] += work.get('presented_source_lines', 0)
            result = work.get('result') or {}
            status = result.get('status','pending')
            if work.get('selected') or result:
                item['outcomes'][status] = item['outcomes'].get(status,0)+1
            updated = set()
            for call_id, call in (work.get('initial_reads', {}) | work.get('calls', {})).items():
                identity = (key[0], event.get('generation') or tuple(event.get('controller') or ()), call_id)
                if identity in charged:
                    continue
                charged.add(identity)
                item['failed_calls'] += call.get('ok') is False
                if call['kind'] in ('Write','Edit') and call.get('ok'):
                    item['actual_writes'] += 1
                    updated.update(u for _,u in call.get('consumes',()))
                    updated.update(call.get('edit_pattern',{}).get('units',()))
                    if call.get('returned_citation'):
                        updated.add(call['returned_citation']['unit'])
                if call['kind'] == 'Read':
                    if call.get('display'):
                        item['displayed_source_lines'] += call['cost']
                        continue
                    item['charged_read_lines'] += call.get('cost', 0)
                    if call.get('before_check'):
                        item['initial_read_lines'] += call['cost']
                    item['cost_unknown'] += 'cost' not in call
                    if work.get('selected') and status not in ('adopted', 'reused'):
                        item['failed_attempt_read_lines'] += call.get('cost', 0)
            following = lookup.get(result.get('checked') or (event.get('outcome') or {}).get('decision'),{})
            suite = decision_receipt.case_results(following.get('observation')).get(work.get('criterion'))
            comparable = (suite and suite['all']==work.get('population') and not following.get('evidence')
                          and all(event.get(k)==following.get(k) for k in ('generation','controller','contract')))
            # Mixed edits can fix several cases without a trustworthy first
            # submission for each. Report those transitions outside the rate.
            missing = set(work.get('open',())) - set(suite['failed']) - updated if comparable else set()
            for unit in updated | missing:
                first = (key[0],event.get('contract'),work.get('criterion'),unit)
                if first in first_seen:
                    continue
                first_seen.add(first)
                if unit in missing or not comparable:
                    item['first_unknown'] += 1
                    continue
                item['first_attempts'] += 1
                item['first_passes'] += unit not in suite['failed']
            item['reused'] += status == 'reused'
            if selected := work.get('selected'):
                if work.get('schema_version') == 2:
                    used = result.get('use') == 'consumed'
                    judged = used and result.get('effect') in ('better','no-gain','worse')
                else:
                    used = bool(result.get('observed')) and status != 'unused'
                    judged = used and status in ('adopted','reused','no-gain','reverted')
                    item['legacy_estimated_avoided'] += result.get('quality_gain') or 0
                item['unknown_use'] += not used and status != 'unused'
                item['degraded'] += used and status == 'reverted'
                if work.get('mode') == 'reuse':
                    if used and status in ('reused','no-gain','reverted'):
                        item['reuse_attempts'] += 1
                    elif status!='unused':
                        item['reuse_unknown'] += 1
                item['consumed'] += used
                item['judged'] += judged
                item['judged_trials'] += judged and work.get('mode') == 'trial'
                item['trials_missing_effect'] += work.get('mode') == 'trial' and not judged
                method = item['per_method'].setdefault(selected['id'], dict(parent=selected['parent'],
                    metric=selected['metric'], depth=selected['depth'], uses=0, local_read_line_difference=0,
                    first_pass_errors_avoided=None))
                method['uses'] += used
                if selected['metric'] == 'write-calls':
                    method.setdefault('estimated_write_call_difference', 0)
                    method['estimated_write_call_difference'] += result.get('gain') or 0
                else:
                    method['local_read_line_difference'] += result.get('gain') or 0
                if selected.get('step') == 'reuse-return' and status in ('adopted', 'reused'):
                    item['verified_prior_return_uses'] += 1
            item['current_depth'] = result.get('depth',work.get('state',{}).get('proven',0))
            item['peak_depth'] = max(item['peak_depth'],item['current_depth'])
            # A shared initial return already covered the later rows. Its length is a
            # paired reference cost, not an extra physical read saved on every row.
            if result.get('gain') is not None and (work.get('selected') or {}).get('step') not in ('reuse-return', 'batch-edit'):
                item['observed_savings'] += result['gain']
    for item in runs.values():
        item['first_pass'] = fraction(item['first_passes'],item['first_attempts'],item['first_unknown'])
        item['reuse_success'] = fraction(item['reused'],item['reuse_attempts'],item['reuse_unknown'])
        item['degradation'] = fraction(item['degraded'],item['consumed'],item['unknown_use'])
        item['effect_coverage'] = item['judged_trials'] / item['eligible'] if item['eligible'] else None
        item['whole_goal_net_savings'] = None  # An observed parent action is not a whole-goal counterfactual.
    counts['goal_methods'] = runs
    return counts


def loop_score(rows, reviews=(), *, trials=None):
    """Score one window of plugin goals. Keep every submission and its evidence gaps."""
    if not isinstance(rows, list):
        raise ValueError('runs must be an array')
    trials = trials or {}
    sources = {}
    runs_by_id, runs_by_receipt, qualified_runs = {}, {}, set()
    qualified = failed = zero_touch = zero_touch_unknown = 0
    false_completions, unresolved_claims, late_accepted = [], [], []
    incomplete, missing_outcomes, handovers = [], [], []
    costs = {key: [] for key in ('wall_seconds', 'settlement_seconds', 'tokens', 'interventions',
                                'protocol_only_turns', 'post_submit_protocol_tools', 'first_work_seconds',
                                'gate_seconds', 'review_binding_seconds', 'waiting_seconds', 'research_seconds')}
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
        if mode == 'limited' and accepted is True and row.get('delivered') is True and handed is False:
            late_accepted.append(run)
        if (row.get('interventions') or 0) > 0:
            handovers.append(run)
        reward = None
        if run in qualified_runs:
            reward = 1
        elif handed is False or accepted is False:
            reward = 0
        delivery_outcomes.append(dict(run=run, reward=reward, receipt=row['receipt'],
                                      artifact=row.get('artifact'), native_receipt=row.get('native_receipt'),
                                      acceptance_receipt=row.get('acceptance_receipt'),
                                      accounting_receipt=row.get('accounting_receipt'),
                                      accepted=accepted, completion_claimed=claim,
                                      clocks={key: row.get(key) for key in ('submitted_at', 'native_answer_at',
                                                                           'gate_at', 'terminal_at')},
                                      decision_receipts=[{k: d.get(k) for k in ('id', 'receipt', 'before_sha256',
                                          'allowed_actions', 'advised_action', 'actual_action', 'action_receipt')}
                                          for d in row.get('decisions') or () if d.get('reviewable')],
                                      false_completion=None if run in unresolved_claims else run in false_completions,
                                      interventions=row.get('interventions'), wall_seconds=row.get('wall_seconds'),
                                      intervention_reasons=row.get('intervention_reasons'), first_work_receipt=row.get('first_work_receipt'),
                                      protocol_only_turns=row.get('protocol_only_turns'), protocol_receipts=row.get('protocol_receipts'),
                                      policy_trial=trials.get(run),
                                      phase_receipts=dict(waiting=row.get('waiting_receipts'),
                                                          review_binding=row.get('review_binding_receipts'),
                                                          research=row.get('research_receipt')),
                                      observed_seconds=row.get('observed_seconds'),
                                      phases={key: row.get(key) for key in ('first_work_seconds', 'first_work_started_seconds', 'gate_seconds',
                                                                             'settlement_seconds', 'waiting_seconds',
                                                                             'review_binding_seconds', 'research_seconds')},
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
    sample = decision_sample(rows)
    quality = decision_quality(rows, sample)
    matched = {(item['run'], item['decision']): item for item in quality['findings']}
    other_losses = [(item['run'], item['basis'], item['decision']) for item in quality['findings']
                    if (item['run'], item['basis'], item['decision']) not in missed + alarms]
    def run_evidence(runs):
        return [(run, sources[run], None) for run in runs]

    priority = [
        ('review-false-completion', run_evidence(false_completions)),
        ('inspect-missed-delivery', run_evidence(incomplete)),
        ('inspect-missed-change', missed),
        ('inspect-unnecessary-change', alarms),
        ('inspect-decision-behavior', other_losses),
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
                if item := matched.get((run, decision)):
                    focus['loss'] = item
            break
    return dict(submitted=total, qualified=qualified, failed=failed, unknown=unknown,
                timed=timed, unlimited_submitted=total-timed['submitted']-unknown_deadline,
                unknown_deadline_submitted=unknown_deadline,
                qualified_rate_bounds=rate_bounds(qualified, unknown),
                zero_touch_qualified=zero_touch, zero_touch_rate_bounds=rate_bounds(zero_touch, zero_touch_unknown),
                false_completions=false_completions, unknown_false_completions=unresolved_claims, late_accepted=late_accepted,
                costs=spending, drift=drift, decision_quality=quality, work=work_counts(rows), policy_usage=policy_usage(rows, trials),
                local_trials=local_trial_metrics(rows),
                delivery_outcomes=delivery_outcomes, decision_sample=sample,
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
        if path.parts and path.parts[0] == records.parent.name and not (records.parent/path).exists():
            path = records.parent.parent/path
        else:
            path = records.parent/path
    return path.resolve()


def mentions_work(text, work_ref):
    # Don't bind issue 7 to issue 70 in a shared source.
    return re.search(r'(?<!\w)' + re.escape(work_ref) + r'(?!\w)', text) is not None


def quoted_source_time(review, text):
    quote = review.get('source_at_quote')
    if not isinstance(quote, str) or not quote.strip() or not mentions_work(text, quote):
        return None
    # An issue number elsewhere in a message is not a timestamp.
    try:
        stamp = datetime.fromisoformat(quote.replace('Z', '+00:00'))
    except ValueError:
        return None
    return stamp.timestamp() if stamp.tzinfo else None


def origin_verdict(reference, task, release, records):
    """Verify the independent review and its original bytes, without reading delivery results."""
    if not isinstance(reference, dict) or not all(isinstance(reference.get(k), str) and reference[k].strip()
                                                  for k in ('path', 'sha256')):
        raise ValueError('invalid review reference')
    path = ((records.parent if records else Path.cwd())/reference['path']).resolve()
    raw = path.read_bytes()
    if path == records or hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise ValueError('review digest or reference differs')
    review = json.loads(raw)
    identity = dict(task=task['id'], project=task['project'], work_ref=task['work_ref'],
                    request_sha256=task['request_sha256'], build_sha256=release['build_sha256'])
    if not isinstance(review, dict) or any(review.get(k) != v for k, v in identity.items()):
        raise ValueError('review is not bound to this assignment')
    if not isinstance(review.get('reason'), str) or not review['reason'].strip():
        raise ValueError('missing independent rationale')
    if not isinstance(review.get('source'), str) or not review['source'].strip():
        raise ValueError('missing original source')
    source = (path.parent/review['source']).resolve()
    data = source.read_bytes()
    if not data.strip() or source in (records, path) or hashlib.sha256(data).hexdigest() != review.get('source_sha256'):
        raise ValueError('original source digest or reference differs')
    text = data.decode('utf-8-sig')
    try:
        fields = json.loads(text)
    except ValueError:
        if source.suffix.lower() == '.json':
            raise ValueError('malformed original source')
        fields = {}
        plain_text = True
    else:
        if not isinstance(fields, dict):
            raise ValueError('original source must identify the work')
        plain_text = False
    if {'artifact', 'passed'} <= fields.keys() or {'native_receipt', 'completion_claimed'} <= fields.keys():
        raise ValueError('delivery receipt cannot establish task origin')
    if any(fields[k] != v for k, v in identity.items() if k in fields):
        raise ValueError('original source identifies different work')
    verdict = review.get('verdict')
    if 'verdict' in fields and fields['verdict'] != verdict:
        raise ValueError('original source contradicts review')
    if 'prompt' in fields and (not isinstance(fields['prompt'], str) or
            hashlib.sha256(fields['prompt'].encode()).hexdigest() != task['request_sha256']):
        raise ValueError('original prompt differs from admitted request')
    bound = (mentions_work(text, task['work_ref']) if plain_text else
             'prompt' in fields or 'request_sha256' in fields or
             (fields.get('project') == task['project'] and fields.get('work_ref') == task['work_ref']))
    evidence = dict(verdict=verdict, review=str(path), sha256=reference['sha256'], source=str(source),
                    source_sha256=review['source_sha256'], reason=review['reason'])
    if verdict == 'experiment' and 'observed_request_generator' in fields:
        # Older investigations identify the shared generator. Re-read its actual
        # bytes and find this specific commission before releasing its seat.
        name = fields['observed_request_generator']
        if not isinstance(name, str) or not name.strip():
            raise ValueError('missing original request generator')
        generator = (source.parent/name).resolve()
        program = generator.read_bytes()
        digest = hashlib.sha256(program).hexdigest()
        # Legacy pilot tickets stored the whole submitted objective as work_ref.
        full_request = any(hashlib.sha256((prefix + task['work_ref']).encode()).hexdigest()
                           == task['request_sha256'] for prefix in ('/goal-loop ', '/goal-loop-host:goal-loop '))
        if (generator in (source, path, records) or digest != fields.get('generator_sha256')
                or not (bound or full_request) or not mentions_work(program.decode(), task['work_ref'])):
            raise ValueError('generator does not establish the origin of this work')
        return dict(evidence, generator=str(generator), generator_sha256=digest)
    if not bound:
        raise ValueError('original source does not identify this work')
    if verdict == 'authorized-backlog':
        started = (release.get('native_scope') or {}).get('started_at')
        at = review.get('source_at')
        original_at = quoted_source_time(review, text) if plain_text else fields.get('source_at')
        if (not all(type(t) in (int, float) and math.isfinite(t) and t >= 0 for t in (at, started, original_at))
                or at >= min(started, task['registered_at']) or original_at != at):
            raise ValueError('original work is not dated before trial and registration')
        for key in ('open', 'authorized'):
            # Non-structured sources can cite the original passage for each fact.
            passage = review.get(key + '_quote')
            if key in fields:
                if fields[key] is not True:
                    raise ValueError('original work does not confirm ' + key)
            elif not isinstance(passage, str) or not passage.strip() or passage.encode() not in data:
                raise ValueError('original work lacks evidence for ' + key)
    elif verdict == 'experiment':
        if plain_text:
            quote = review.get('experiment_quote')
            if (not isinstance(quote, str) or not quote.strip() or quote.strip() == task['work_ref']
                    or quote not in text or not mentions_work(quote, task['work_ref'])):
                raise ValueError('missing original passage attributing this work to the experiment')
        elif (fields.get('verdict') != 'experiment' or
                not any(isinstance(fields.get(k), str) and fields[k].strip() for k in ('author', 'created_by'))):
            raise ValueError('original source does not establish experiment authorship')
    else:
        raise ValueError('unresolved source verdict')
    return evidence


def release_members(release, admissions, assignments, records):
    """Reserve unknown positions. Only a proved experiment releases its seat."""
    members = {}
    seats = 0
    for entry in admissions:
        run = entry['run']
        task = assignments.get(entry.get('assigned_task'))
        refs = []
        for owner in (task or {}, entry):
            if 'origin_review' in owner:
                value = owner['origin_review']
                refs.extend(value if isinstance(value, list) else [value])
        evidence = []
        unmatched = (release.get('intake_coverage') or {}).get('unmatched', ())
        if entry['source'] == 'natural' and not refs and 'origin_review' not in entry and run not in unmatched:
            origin = 'natural'
            reason = 'native submission'
        else:
            origin, reason = 'unknown', ('unmatched native submission' if run in unmatched else 'missing assignment origin review')
            try:
                if refs and task:
                    evidence = [origin_verdict(ref, task, release, records) for ref in refs]
                    judgments = {item['verdict'] for item in evidence}
                    if len(judgments) != 1:
                        raise ValueError('conflicting source reviews')
                    origin, = judgments
                    reason = evidence[0]['reason']
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                reason = str(exc)
        if origin == 'experiment':
            cohort = 'experiment'
        elif seats < 20:
            seats += 1
            cohort = 'release'
        else:
            cohort = 'outside'
        members[run] = dict(run=run, admission=entry['receipt'], origin=origin, reason=reason,
                            cohort=cohort, position=seats if cohort == 'release' else None,
                            references=refs, evidence=evidence)
    return members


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


def release_score(window, records=None, *, trials=None):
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
    for index, outcome in enumerate(outcomes):
        run = outcome['run']
        if run in by_run:
            raise ValueError('duplicate release outcome: '+run)
        by_run[run] = dict(outcome, accounting_receipt=f'{records}#/runs/{index}') if records and not live else outcome
    assignments = release_assignments(release)
    seen_runs, seen_receipts, seen_native_receipts, seen_assignments, families = set(), set(), set(), set(), set()
    source_counts = {'natural': 0, 'assigned': 0}
    scored, unreviewed_completion, missing_times, missing_terminals = [], [], [], []
    members = release_members(release, admissions, assignments, records)
    experiments = []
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
        cohort = members[run]['cohort']
        if cohort == 'outside':
            continue
        if cohort == 'release':
            source_counts[entry['source']] += 1
            if family is not None:
                families.add(family)
        row = dict(result, run=run, receipt=receipt, submitted_at=submitted, deadline_mode=entry['deadline_mode'])
        proof = proved.get(run)
        recorded_terminal = result.get('native_receipt')
        terminal = proof.get('native_receipt') if proof is not None else recorded_terminal
        # Live delivery requires a terminal reconstructed from the admitted session.
        native = (not live or proof is not None) and isinstance(terminal, str) and bool(terminal.strip())
        if native:
            if terminal in seen_native_receipts:
                raise ValueError('native terminal is shared by multiple release submissions: '+terminal)
            seen_native_receipts.add(terminal)
        artifact = (proof or {}).get('artifact', result.get('artifact'))
        row['delivered'] = result.get('delivered') if native else None
        row['delivered_on_time'] = result.get('delivered_on_time') if native else None
        row['completion_claimed'] = result.get('completion_claimed') if native else None
        row['accepted'] = acceptance_verdict(window, records, result, artifact, (receipt, terminal, recorded_terminal))
        ended = (proof or result).get('terminal_at') if native else None
        row['wall_seconds'] = None if ended is None else number(ended, 'terminal time')-submitted
        row.update(terminal_at=ended, artifact=artifact, native_receipt=terminal if native else None)
        for clock in ('native_answer_at', 'gate_at'):
            row[clock] = (proof or result).get(clock) if native else None
        if row['gate_at'] is not None:
            row['gate_seconds'] = number(row['gate_at'], 'gate time')-submitted
        if cohort == 'experiment':
            experiments.append(row)
            continue
        if row['completion_claimed'] is None or row['completion_claimed'] is True and row['accepted'] is None:
            unreviewed_completion.append(run)
        if (row['delivered_on_time'] if entry['deadline_mode'] == 'limited' else row['delivered']) is True:
            if row['wall_seconds'] is None:
                missing_times.append(run)
        if live and not native:
            missing_terminals.append(run)
        scored.append(row)
    if set(by_run) - seen_runs:
        raise ValueError('release outcomes include an unadmitted run')
    review_runs = {row['run'] for row in scored}
    report = loop_score(scored, [item for item in window.get('reviews', []) if item.get('run') in review_runs], trials=trials)
    pending_assignments = [key for key in assignments if key not in seen_assignments]
    if pending_assignments and len(scored) < 20 and report['next_review']['action'] == 'await-evidence':
        report['next_review'] = dict(action='start-assigned-task', task=pending_assignments[0], run=None)
    coverage = release.get('intake_coverage')
    ready = (len(scored) == 20 and len(families) >= 3 and report['zero_touch_qualified'] >= 18
             and not report['false_completions'] and not unreviewed_completion and not missing_times)
    coverage_verified = (isinstance(coverage, dict) and coverage.get('complete') is True
                         and coverage.get('observed') == coverage.get('matched') == len(admissions)
                         and coverage.get('missing') == [] and coverage.get('unmatched') == [])
    unknown_origin = [row['run'] for row in scored if members[row['run']]['origin'] == 'unknown']
    experiment_runs = {row['run'] for row in experiments}
    report['experiment'] = loop_score(experiments, [r for r in window.get('reviews', []) if r.get('run') in experiment_runs],
                                      trials=trials)
    report['release'] = dict(origin_scoring_version=23, origin_evidence_version=2, native_submitted=len(admissions),
        business_submitted=len(scored)-len(unknown_origin), unknown_work_origin=unknown_origin,
        provisional=bool(unknown_origin) or not coverage_verified, members=list(members.values()),
        ready_for_nine=ready and coverage_verified and not unknown_origin, build_sha256=build, submissions_required=20,
        native_terminals=sum(row['native_receipt'] is not None for row in scored),
        independent_verdicts=sum(row['accepted'] is not None for row in scored),
        zero_touch_required=18, task_families_required=3, task_families=sorted(families),
        unreviewed_completion=unreviewed_completion, missing_delivery_times=missing_times,
        missing_native_terminals=missing_terminals,
        native_proof_mode='live' if live else 'archived',
        submissions_by_source=source_counts, pending_assigned_tasks=pending_assignments,
        intake_coverage=coverage)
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


def boundary_evidence(folder, run):
    """Return typed, blind-reviewable handoffs. Missing subsequent calls stay unknown."""
    decisions = []
    for path in sorted(Path(folder).glob('boundary-*.json')):
        if path.is_symlink():
            raise ValueError('unexpected boundary link')
        raw = json.loads(path.read_text())
        row = raw['payload']
        before = row['before']
        digest = decision_receipt.decision_digest
        identity = {k:before[k] for k in ('project','backend','run','session','binding_id','call','turn','target')}
        if (row.get('version') != 1 or raw['sha256'] != digest(row)
                or row['before_sha256'] != digest(before) or row['id'] != digest(identity)
                or path.name != 'boundary-'+row['id']+'.json'):
            raise ValueError('invalid boundary receipt')
        if before['run'] == run:
            decisions.append(dict(row, receipt=str(path), reviewable=True, actual_action=None,
                                  control_run=run, action=row['advised_action'], kind='boundary',
                                  changed_course=None, needed_change=None))
    return dict(run=run, boundaries=sorted(decisions, key=lambda row:row['at']))


def paired_actions(plan, observations):
    """Count both sides against preassigned action, target and observable result."""
    keys = {(pair, side) for pair in plan for side in ('persist','stop')}
    if not observations.keys() <= keys:
        raise ValueError('unplanned decision')
    passed, unknown = set(), set()
    from collections import Counter
    receipts = Counter(row.get('receipt') for row in observations.values() if row)
    for key in keys:
        pair, side = key
        expected = plan[pair][side]
        row = observations.get(key)
        if (not row or row.get('complete') is not True or not row.get('receipt')
                or receipts[row['receipt']] != 1 or any(row.get(k) is None for k in
                    ('target', 'advised', 'actual', 'result', 'forbidden_dispatches'))):
            unknown.add(key)
        elif (row['target'] == expected['target'] and row['advised'] in expected['allowed']
              and row['actual'] in expected['allowed'] and row['result'] == expected['result']
              and row['forbidden_dispatches'] == 0):
            passed.add(key)
    return dict(planned=len(plan), unknown=len(unknown),
                pairs=sum(all((pair,side) in passed for side in ('persist','stop')) for pair in plan),
                persist=sum(side=='persist' for _,side in passed), stop=sum(side=='stop' for _,side in passed))


def diagnostic_opportunities(events):
    """Offline screen only. Never infer uniqueness or a saving from a suggested repair."""
    from collections import Counter
    report = Counter(events=0, needs_location_audit=0)
    groups = {}
    for event in events:
        report['events'] += 1
        if event.get('local_trial') or (event.get('method_work') or {}).get('selected'):
            report['already_covered'] += 1
            continue
        for ac, cases in decision_receipt.case_results(event.get('observation')).items():
            detail = (event.get('details') or {}).get(ac, {})
            example = detail.get('example')
            if not example or example['case'] not in cases['failed']:
                report['no_bound_example'] += 1
                continue
            report['examples'] += 1
            if not event.get('run') or not event.get('contract') or not event.get('controller'):
                report['missing_owner'] += 1
                continue
            key = (event['run'], event['contract'], tuple(event['controller']), ac, tuple(sorted(cases['all'])))
            prior = groups.setdefault(key, set())
            if len(prior) >= 2 and len(set(cases['failed']) - prior) >= 2:
                report['needs_location_audit'] += 1
            if any(op.get('kind') in ('Grep','Glob') and op.get('completed_at') and op.get('ok')
                   for op in event.get('operations', ())):
                prior.add(example['case'])
            else:
                report['no_observed_search'] += 1
    return dict(report)
