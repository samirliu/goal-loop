#!/usr/bin/env python3
"""Freeze labeled metric controls and compare checks without disclosing the artifacts."""
import time

from capture_rsi_feedback import r

rules = r.metric_rules()


def groups(fixtures):
    r.need(isinstance(fixtures, list), 'expected a private metric fixture list')
    result = []
    for fixture in fixtures:
        r.fields(fixture, 'source artifacts', 'private metric group')
        r.identity(fixture['source'], r.SHA, 'metric source')
        labels = []
        for item in fixture['artifacts']:
            r.fields(item, 'artifact observations', 'metric artifact')
            r.identity(item['artifact'], r.SHA, 'artifact')
            labels.extend(rules.correct(row) for row in rules.observations(item['observations']))
        r.need(all(type(value) is bool for value in labels), 'private metric labels must be complete')
        result.append(dict(source=fixture['source'], commitment=r.digest(fixture), labels=labels))
    return result


def compare(fixtures, frozen, baseline, candidate):
    r.need(frozen == groups(fixtures), 'private metric labels or artifacts changed after enrollment')

    def measure(rule):
        start = time.perf_counter_ns()
        outcome = [[row['passed'] for item in fixture['artifacts']
                    for row in rules.evaluate(rule, item['observations'])] for fixture in fixtures]
        return outcome, time.perf_counter_ns()-start

    old, baseline_ns = measure(baseline)
    new, candidate_ns = measure(candidate)
    results = [dict(source=fixture['source'], baseline=before, candidate=after)
               for fixture, before, after in zip(fixtures, old, new, strict=True)]
    return dict(results=results, baseline_ns=baseline_ns, candidate_ns=candidate_ns)
