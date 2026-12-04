"""Derive the next repair from complete observations of the original exit checks."""
import re


STALL_LIMIT = 3


def exit_checks(contract):
    """Only decide mechanically when the entire contract has deterministic exit checks."""
    if re.search(r'^exit: *forge|^objective: *(?:minimize|maximize) |\bexternal:', contract, re.M):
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


def observation(ids, output, returncode=None):
    """None means unmeasured. An empty list means every named check actually failed."""
    verdicts = {}
    terminal = None
    for line in output.splitlines():
        if not line.startswith('GATE:'):
            continue
        match = re.fullmatch(r'GATE: VERIFY (AC-[0-9]+)\|(PASS|FAIL)\|.*', line)
        if terminal is not None:
            return None
        if match:
            if match[1] in verdicts:
                return None
            verdicts[match[1]] = match[2]
        else:
            terminal = line
    if not ids or verdicts.keys() != set(ids):
        return None
    passed = [key for key in ids if verdicts[key] == 'PASS']
    failures = len(ids) - len(passed)
    expected = (f'GATE: NO-GO reason=verify-failures:fail={failures} broken=0' if failures
                else f'GATE: VERIFY-OK checked={len(ids)}')
    if terminal != expected or (returncode is not None and returncode != (2 if failures else 0)):
        return None
    return passed


def evaluate(ids, observations):
    """Compare adjacent observations, keeping the best simultaneous pass count for this run."""
    previous = None
    best = None
    streak = measured = comparisons = advances = regressions = 0
    after_change = dict(measured=0, advanced=0, unknown=0)
    action, trend, open_ids, lost = 'observe', 'unmeasured', None, []
    for row in observations:
        follows_change = action == 'change-approach'
        if row is None:
            if follows_change:
                after_change['unknown'] += 1
            previous, streak = None, 0
            action, trend, open_ids, lost = 'observe', 'unmeasured', None, []
            continue
        passed = set(row)
        measured += 1
        open_ids = [key for key in ids if key not in passed]
        lost = [key for key in ids if previous is not None and key in previous and key not in passed]
        if previous is None:
            trend = 'baseline'
        else:
            comparisons += 1
            if lost:
                trend = 'regressed'
                regressions += 1
            elif len(passed) > best:
                trend = 'advanced'
                advances += 1
            else:
                trend = 'no-new-pass'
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
        previous = passed
        best = len(passed) if best is None else max(best, len(passed))
    return dict(action=action, trend=trend, open_checks=open_ids, regressed_checks=lost,
                no_gain_streak=streak, best_pass_count=best, total_checks=len(ids),
                observations=len(observations), measured=measured, comparisons=comparisons,
                advances=advances, regressions=regressions, after_change=after_change)


def ledger(state, contract, log):
    ids = exit_checks(contract)
    if not ids:
        return None
    rows = []
    for iteration in re.findall(r'^## iteration ([1-9][0-9]*)\s*$', log, re.M):
        raw = state/'evidence/raw'/(iteration+'.txt')
        rows.append(observation(ids, raw.read_text(errors='replace')) if raw.is_file() else None)
    return evaluate(ids, rows)
