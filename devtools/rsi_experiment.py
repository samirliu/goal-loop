#!/usr/bin/env python3
"""Preregister and analyse the paired RSI studies described in the design."""
import argparse
import importlib.util
import math
from pathlib import Path
import sqlite3
import sys
import time

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('rsi_study_runs', Path(__file__).with_name('rsi_study_runs.py'))
runs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runs)
learning, r, evidence, need = runs.learning, runs.r, runs.evidence, runs.need
SEARCH_SPEC = importlib.util.spec_from_file_location('rsi_search_study', Path(__file__).with_name('rsi_search_study.py'))
search_module = importlib.util.module_from_spec(SEARCH_SPEC)
SEARCH_SPEC.loader.exec_module(search_module)
search = search_module.SearchStudy(runs)
DEPLOY_SPEC = importlib.util.spec_from_file_location('rsi_deployment', Path(__file__).with_name('rsi_deployment.py'))
deploy_module = importlib.util.module_from_spec(DEPLOY_SPEC)
DEPLOY_SPEC.loader.exec_module(deploy_module)
deployment = deploy_module.DeploymentStudy(runs)
BATCHES = {
    'delivery': ('A', 'B', 'C', 'D'),
    'p1': ('reference', 'P0', 'P1'),
    'p2': ('reference', 'P0', 'P1', 'P2', 'Q'),
}
COUNTS = {
    'formal': {'delivery': 600, 'p1': 600, 'p2': 600},
    'delivery-pilot': {},
    'screen': {'p2': 29},
    'parent-pair': {'p2': 320},
    evidence.PILOT_PARENT_PAIR: {'p2': 2},
    'calibration': {},
}
COMPARISONS = (
    ('delivery', 'C', 'B'), ('delivery', 'C', 'A'), ('delivery', 'D', 'C'),
    ('p1', 'P1', 'P0'), ('p2', 'P2', 'P1'), ('p2', 'P2', 'P0'), ('p2', 'P2', 'Q'),
)
MARGIN = .10


def arms(mode, batch):
    return BATCHES['delivery'] if batch == 'delivery' else ('reference', *evidence.study_search_arms(mode, batch))


def budgets(batch, arm, pilot_limits=None):
    if pilot_limits is not None:
        counts = {'test': 2} if arm == 'reference' else {'search': 2, 'selection': 6, 'test': 2}
        return tuple(sum(count*pilot_limits[stage][unit] for stage, count in counts.items())
                     for unit in ('seconds', 'tokens'))
    if batch == 'delivery':
        return (1440, 72000) if arm in ('C', 'D') else (1800, 90000)
    return (2880, 144000) if arm == 'reference' else (4320, 216000)


def require_positive_screen(db, scope, plan, config):
    screen_id = plan['screen']
    screen, _ = runs.plan_record(db, scope, screen_id)
    need(screen['kind'] == 'study-plan' and screen['mode'] == 'screen'
         and len(screen['groups']) == COUNTS['screen']['p2'] and all(g['batch'] == 'p2' for g in screen['groups'])
         and screen['methods'] == plan['methods'] and screen['settings'] == plan['settings'],
         'parent comparison screen has different methods, settings, or design')
    saved = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                  ('study-results-'+screen_id, 'study-results'), 'completed screen result')
    result = r.decode(saved['body'])
    opened = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                   ('study-reveal-'+screen_id, 'study-revealed'), 'independent screen reveal')
    reveal = learning.judge_body(evidence.read(db, result['evidence'], scope), config, 'study-reveal', 'plan')
    need(r.decode(opened['body'])['evidence'] == result['evidence'] and reveal['plan'] == screen_id,
         'screen result is disconnected from its original reveal')
    report = result['report']
    groups = {group['id'] for group in screen['groups']}
    need('dispatch_stop' not in report and report['mode'] == 'screen'
         and any(row['arm'] == 'P2' and row['group'] in groups for row in report['discoveries']),
         'parent comparison needs a confirmed P2 discovery in the screen')


def register_project_plan(project, packet):
    reg = learning.project_registry(project)
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        keys = 'mode groups archive methods settings human_seconds'
        raw = packet.get('body')
        if isinstance(raw, dict):
            keys += ''.join(' '+key for key in ('deployment', 'history', 'reviewers', 'training', 'screen') if key in raw)
        plan = learning.judge_body(packet, config, 'study-plan', keys)
        mode = plan['mode']
        need(mode in COUNTS and (mode == 'calibration') == (config['mode'] == 'calibration'), 'study evidence mode differs')
        need(('screen' in plan) == (mode == 'parent-pair'), 'only the formal parent comparison requires a screen receipt')
        small_pair = mode == evidence.PILOT_PARENT_PAIR
        pilot = config.get('pilot')
        need(not small_pair or pilot is not None, 'pilot parent comparison needs a signed pilot plan')
        need(pilot is None or mode not in ('formal', 'parent-pair', 'screen'),
             'formal proposer study needs ordinary local qualifications')
        study_id = r.digest(packet)
        prior = db.execute('SELECT body FROM event WHERE id=?', ('study-'+study_id,)).fetchone()
        if prior:
            need(r.decode(prior['body'])['profile'] == scope, 'study belongs to another profile')
            return study_id
        r.number(plan['human_seconds'], 'per-arm human allowance')
        r.identity(plan['settings'], r.SHA, 'frozen study settings')
        methods = r.fields(plan['methods'], 'P0 P1 P2', 'frozen methods')
        for role, ref in methods.items():
            if ref is None and role != 'P0' and mode == 'delivery-pilot':
                continue
            item = r.policy(db, r.identity(ref, r.SHA, role))
            need(item['slot'] == 'P', 'study method is not a proposer')
            if small_pair and role == 'P2':
                evidence.verify_pilot_child(db, scope, methods['P1'], ref)
            elif mode != 'calibration' and role != 'P0':
                lineage = evidence.trace_lineage(db, ref)
                need(lineage[0]['kind'] == 'proposed' and db.execute(
                    "SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'",
                    (scope, ref)).fetchone(), 'study method lacks provenance or prior adoption')
        need(methods['P0'] == r.seed('P'), 'fixed proposer differs')
        if mode != 'calibration' and methods['P1'] is not None:
            need(r.policy(db, methods['P1'])['parent'] == methods['P0'], 'methods do not form the registered lineage')
        if mode != 'calibration' and methods['P2'] is not None:
            need(methods['P1'] is not None and r.policy(db, methods['P2'])['parent'] == methods['P1'],
                 'methods do not form the registered lineage')
        if mode == 'parent-pair':
            require_positive_screen(db, scope, plan, config)
        archive = plan['archive']
        need(isinstance(archive, list) and archive and len(set(archive)) == len(archive), 'invalid archive')
        # Freeze every disclosed H, including failures and withdrawn entries.
        known = {row[0] for row in db.execute("SELECT DISTINCT bundle FROM proposal WHERE slot='H'")}
        need(set(archive) == known, 'known H archive is incomplete or has unregistered entries')
        groups = plan['groups']
        need(isinstance(groups, list) and groups, 'missing study groups')
        group_ids, source_map, counts = set(), {}, {}
        for group in groups:
            r.fields(group, 'id batch development validation tests decoy', 'study group')
            group_id = r.identity(group['id'], r.SHA, 'group')
            batch = group['batch']
            need(batch in BATCHES and group_id not in group_ids, 'unknown or duplicate group')
            group_ids.add(group_id)
            counts[batch] = counts.get(batch, 0)+1
            selection = batch != 'delivery'
            use_decoy = 'Q' in arms(mode, batch)
            test_count = (2 if small_pair else 8) if selection else 1
            need(isinstance(group['tests'], list) and len(group['tests']) == test_count
                 and all((group[key] is not None) == needed for key, needed in (
                     ('development', selection), ('validation', selection), ('decoy', use_decoy))), 'wrong source allocation')
            sources = [(item, 'sealed') for item in group['tests']]
            sources.extend((group[key], 'selection' if key == 'validation' else 'development')
                           for key in ('development', 'validation', 'decoy') if group[key] is not None)
            if selection and 'history' in plan:
                sources.extend((source, 'selection') for source in search.validation_cases(group['validation']))
            if small_pair:
                expanded = dict(group, validation=search.validation_cases(group['validation']))
                learning.search.require_pilot_group(config, expanded, ('P1', 'P2'), group['tests'], ('reference', 'P1', 'P2'))
            for source, stage in sources:
                r.identity(source, r.SHA, 'source family')
                need(source not in source_map, 'study sources overlap')
                source_map[source] = stage
        if mode == 'delivery-pilot':
            need(set(counts) == {'delivery'} and 1 <= counts['delivery'] <= 4, 'pilot needs one to four delivery groups')
        elif mode != 'calibration':
            need(counts == COUNTS[mode], 'fixed sample size differs')
        has_search = bool({'p1', 'p2'}.intersection(counts))
        has_history = 'history' in plan and 'reviewers' in plan
        if has_search and (mode != 'calibration' or 'history' in plan or 'reviewers' in plan):
            need(has_history, 'proposer studies need frozen history and two reviewer keys')
        history = search.history(db, scope, plan, config) if has_history else None
        deployment_cost = None
        training = plan.get('training')
        certified_sources = set()
        need(mode != 'formal' or training is not None, 'formal delivery requires a sealed paired deployment plan')
        if training is not None:
            need(mode in ('formal', 'delivery-pilot', 'calibration') and 'deployment' in plan and 'delivery' in counts,
                 'a training seal applies only to an enrolled delivery cohort')
            trained_plan, cert = deployment.certification(db, scope, training)
            tests = [group['tests'][0] for group in groups if group['batch'] == 'delivery']
            need(cert['complete'] and cert['calibration'] == (mode == 'calibration')
                 and trained_plan['tests'] == tests and trained_plan['settings'] == plan['settings']
                 and trained_plan['method'] == methods['P2'] and cert['deployment'] == plan['deployment'],
                 'deployment seal differs from the delivery cohort, method, configuration, or measured costs')
            certified_sources = set(tests)
            deployment_cost = cert['costs']
        if mode in ('formal', 'delivery-pilot') or 'deployment' in plan:
            arms_used = r.fields(plan.get('deployment'), 'C D', 'pretrained deployment policies')
            if training is None and mode != 'calibration':
                deployment_cost = {}
            for arm, spec in arms_used.items():
                r.fields(spec, 'proposal seconds tokens evidence', 'historical learning budget')
                selected = r.policy(db, spec['proposal'])
                need(selected['slot'] == 'H', 'deployment arm does not pin H')
                if selected['id'] != r.seed('H') and mode != 'calibration' and training is None:
                    need(db.execute("SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'",
                                    (scope, selected['id'])).fetchone(), 'deployment policy not qualified')
                    method = methods['P0' if arm == 'C' else 'P2']
                    need(method is not None and selected['author'] == method, 'deployment proposer differs')
                n = counts.get('delivery', 0)
                need(r.number(spec['seconds'], 'historical seconds') <= n*360
                     and r.number(spec['tokens'], 'historical tokens') <= n*18000, 'historical effort exceeds arm allowance')
                need(isinstance(spec['evidence'], list) and len(set(spec['evidence'])) == len(spec['evidence']),
                     'conflicting historical accounting')
                for ref in spec['evidence']:
                    evidence.read(db, r.identity(ref, r.SHA, 'historical evidence'), scope)
                if spec['seconds'] or spec['tokens']:
                    need(spec['evidence'], 'historical cost ledger missing')
                if deployment_cost is not None and training is None:
                    required = runs.historical_receipts(db, scope, selected['id'])
                    if arm == 'D' and methods['P2'] is not None:
                        required.update(runs.historical_receipts(db, scope, methods['P2']))
                    need(required <= set(spec['evidence']), 'historical cost omitted qualification, trial, or learning receipts')
                    cost = runs.historical_cost(db, scope, spec['evidence'])
                    need(cost['tokens'] == spec['tokens'] and math.isclose(cost['seconds'], spec['seconds'], rel_tol=0, abs_tol=1e-6),
                         'declared historical budget does not match actual receipts')
                    deployment_cost[arm] = cost
            if deployment_cost is not None and training is None:
                unique = sorted({ref for spec in arms_used.values() for ref in spec['evidence']})
                deployment_cost['physical_total'] = runs.historical_cost(db, scope, unique)
        with r.write(db):
            if db.execute('SELECT 1 FROM event WHERE id=?', ('study-'+study_id,)).fetchone():
                return study_id
            if small_pair:
                proposer = r.head(db, scope, 'P')
                need(time.time() < pilot['until'] and proposer['active'] == methods['P1'] and not proposer['frozen'],
                     'pilot ancestor is no longer active or plan expired')
            need(known == {row[0] for row in db.execute("SELECT DISTINCT bundle FROM proposal WHERE slot='H'")},
                 'known H archive changed while enrolling')
            if history is not None:
                anchors = {row[0] for row in db.execute(
                    "SELECT q.proposal FROM qualification q JOIN proposal p ON p.id=q.proposal "
                    "WHERE q.scope=? AND q.state='adopted' AND p.slot='H'", (scope,))}
                need(anchors == {item['proposal'] for item in history}, 'historical qualifications changed while enrolling')
            evidence.save(db, packet, scope, None)
            for source, stage in source_map.items():
                if source in certified_sources:
                    adopted = db.execute("UPDATE exposure SET study=? WHERE source=? AND study=? AND stage='sealed'",
                                         (study_id, source, training))
                    need(adopted.rowcount == 1, 'sealed delivery source was already assigned')
                else:
                    need(not r.source_used(db, source), 'source was already exposed')
                    db.execute('INSERT INTO exposure VALUES (?, ?, ?)', (source, study_id, stage))
            r.event(db, 'study-'+study_id, 'study-preregistered', dict(profile=scope, plan=study_id, counts=counts,
                                                                       history=history, deployment_cost=deployment_cost))
            return study_id


def discovery(reference, candidate, novel, critical, attribution=None, *, minimum=5):
    """F is one binary observation per independently sampled problem group."""
    if not novel or critical:
        return 0
    if any(x is None for x in reference + candidate):
        return None
    wins = sum(b == 1 and a == 0 for a, b in zip(reference, candidate))
    losses = sum(a == 1 and b == 0 for a, b in zip(reference, candidate))
    if wins < minimum or losses:
        return 0
    if attribution is None:
        return 1
    attributed = [flag for a, b, flag in zip(reference, candidate, attribution) if a == 0 and b == 1]
    return (1 if attributed.count(1) >= minimum else
            None if attributed.count(1)+attributed.count(None) >= minimum else 0)


def estimate(left, right):
    comparable = [(l, r) for l, r in zip(left, right) if l is not None and r is not None]
    diffs = [l-r for l, r in comparable]
    win, loss = diffs.count(1), diffs.count(-1)
    missing = len(left)-len(comparable)
    log_e = sum(math.log1p(.5*(z-MARGIN)) for z in diffs) if not missing else None
    lower = simultaneous = upper = None
    if not missing and diffs:
        ties = diffs.count(0)
        lower = confidence_lower(win, loss, ties, 20)
        simultaneous = confidence_lower(win, loss, ties, 140)
        upper = -confidence_lower(loss, win, ties, 140)
    return dict(n=len(left), wins=win, losses=loss, ties=diffs.count(0), missing=missing,
                effect=(win-loss)/len(diffs) if diffs else None, log_e=log_e,
                lower_95=lower, simultaneous_lower_95=simultaneous, simultaneous_upper_95=upper,
                passes=log_e is not None and log_e >= math.log(20))


def confidence_lower(wins, losses, ties, threshold):
    """Invert the prespecified monotone e-value over paired effects in [-1, 1]."""
    target = math.log(threshold)
    low, high = -1.0, 1.0
    counts = ((1, wins), (-1, losses), (0, ties))
    for _ in range(45):
        point = (low+high)/2
        log_e = sum(count*math.log1p(.5*(score-point)) for score, count in counts if count)
        if log_e >= target:
            low = point
        else:
            high = point
    return low


def measure(plan, result, registered, *, pilot_limits=None):
    """Consume the independent outcome ledger; keep unavailable cases in n."""
    mode, rows = plan['mode'], {}
    small_pair = mode == evidence.PILOT_PARENT_PAIR
    need(not small_pair or pilot_limits is not None, 'pilot scoring needs the signed allowances')
    minimum = 1 if small_pair else 5
    identity = set()
    totals = {}
    net = {}
    groups = {item['id']: item for item in plan['groups']}
    need(isinstance(result, list), 'study positions must be an array')
    for item in result:
        keys = 'group arm tests critical candidate class frozen opened seconds tokens human_seconds receipt'
        if 'attribution' in item:
            keys += ' attribution screened_zero'
        r.fields(item, keys, 'study position')
        group = groups.get(item['group'])
        need(group is not None, 'unregistered group')
        group_id, batch, arm = item['group'], group['batch'], item['arm']
        need(arm in arms(mode, batch) and (group_id, arm) not in rows, 'unregistered or duplicate study position')
        ref = r.identity(item['receipt'], r.SHA, 'all-attempt receipt')
        need(ref not in identity, 'position receipt reused')
        identity.add(ref)
        need(registered <= r.number(item['frozen'], 'candidate freeze time') <= r.number(item['opened'], 'test opening time'),
             'candidate was frozen after opening or before enrollment')
        tests = item['tests']
        need(isinstance(tests, list) and len(tests) == len(group['tests'])
             and all(x is None or type(x) is int and x in (0, 1) for x in tests), 'invalid held-out outcomes')
        if 'attribution' in item:
            flags = item['attribution']
            need(isinstance(flags, list) and len(flags) == len(tests)
                 and all(x is None or type(x) is int and x in (0, 1) for x in flags)
                 and type(item['screened_zero']) is bool, 'invalid sealed attribution')
        max_seconds, max_tokens = budgets(batch, arm, pilot_limits)
        known = item['tokens'] is not None and item['seconds'] is not None and item['human_seconds'] is not None
        valid_resources = (known and r.number(item['seconds'], 'all-attempt seconds') <= max_seconds
                           and r.number(item['tokens'], 'all-attempt tokens') <= max_tokens
                           and r.number(item['human_seconds'], 'charged human seconds') <= plan['human_seconds'])
        candidate = item['candidate']
        r.identity(candidate, r.SHA, 'frozen policy bundle')
        need(type(item['critical']) is bool, 'invalid critical regression record')
        if item['class'] is not None:
            r.text(item['class'], 'sealed semantic class', 1024)
        if not valid_resources:
            tests = [None] * len(tests)
        item = dict(item, tests=tests, resources=valid_resources)
        counts = totals.setdefault(batch+'/'+arm, dict(observed=0, complete=0, tokens=0, seconds=0, human_seconds=0))
        counts['observed'] += 1
        counts['complete'] += bool(known)
        for field in ('tokens', 'seconds', 'human_seconds'):
            if item[field] is not None:
                counts[field] += r.number(item[field], field)
        rows[group_id, arm] = item

    delivery = [row for row in rows.values() if groups[row['group']]['batch'] == 'delivery']
    if delivery:
        earliest = min(row['opened'] for row in delivery)
        for arm in BATCHES['delivery']:
            selected = [row for row in delivery if row['arm'] == arm]
            need(len({row['candidate'] for row in selected}) <= 1 and all(row['frozen'] <= earliest for row in selected),
                 'deployment policy changed or was chosen after the first holdout opened')
            if arm in ('A', 'B'):
                need(all(row['candidate'] == r.digest(r.SEEDS['H']) for row in selected), 'H0 control differs')

    series = {}
    discoveries = []
    reference_capacity = 0
    for group in plan['groups']:
        group_id, batch = group['id'], group['batch']
        completed_arms = [rows[group_id, arm] for arm in arms(mode, batch) if (group_id, arm) in rows]
        if completed_arms:
            need(max(row['frozen'] for row in completed_arms) <= min(row['opened'] for row in completed_arms),
                 'an arm used holdout feedback before all group choices were sealed')
        reference = rows.get((group_id, 'reference'))
        if reference and reference['resources'] and None not in reference['tests']:
            reference_capacity += reference['tests'].count(0) >= minimum
        for arm in arms(mode, batch):
            item = rows.get((group_id, arm))
            if item and item.get('screened_zero') and mode == 'screen' and arm != 'reference':
                proven = reference and reference['resources'] and None not in reference['tests'] and reference['tests'].count(0) < 5
                value = 0 if proven else None
            elif item is None or not item['resources']:
                value = None
            elif batch == 'delivery':
                value = 0 if item['critical'] else item['tests'][0]
            elif arm == 'reference':
                continue
            elif reference is None or not reference['resources']:
                value = None
            else:
                new = item['candidate'] not in plan['archive'] and item['candidate'] != reference['candidate']
                value = discovery(reference['tests'], item['tests'], new and item['class'], item['critical'],
                                  item.get('attribution'), minimum=minimum)
                field = batch+'/'+arm
                if None not in reference['tests']+item['tests']:
                    net[field] = net.get(field, 0)+sum(item['tests'])-sum(reference['tests'])
                if value:
                    discoveries.append(dict(group=group_id, arm=arm, semantic_class=item['class'], bundle=item['candidate']))
            series.setdefault((batch, arm), []).append(value)

    criteria = []
    ordered = (COMPARISONS if mode in ('formal', 'calibration', 'delivery-pilot') else
               (COMPARISONS[4],) if mode in ('parent-pair', evidence.PILOT_PARENT_PAIR) else ())
    confirmable = mode in ('formal', 'parent-pair')
    for batch, experimental, control in ordered:
        if (batch, experimental) not in series or (batch, control) not in series:
            continue
        left, right = series[batch, experimental], series[batch, control]
        summary = estimate(left, right)
        summary.update(batch=batch, pair=experimental+'-'+control)
        if summary['missing']:
            sensitivity = estimate([point or 0 for point in left], [point or 0 for point in right])
            summary['unknown_as_failure'] = {key: sensitivity[key] for key in ('wins', 'losses', 'ties', 'effect')}
        confirmable = confirmable and summary['passes']
        summary['confirmed'] = confirmable
        criteria.append(summary)
    known_screen = series.get(('p2', 'P2'), [])
    stop = mode == 'screen' and len(known_screen) == 29 and all(x == 0 for x in known_screen)
    if stop:
        upper = 1-.05**(1/29)
    else:
        upper = None
    planned = sum(len(arms(mode, g['batch'])) for g in plan['groups'])
    full_evidence = len(rows) == planned and all(
        row['resources'] and None not in row['tests'] and not row['critical'] for row in rows.values())
    upgrades = {('p1', 'P1'), ('p2', 'P2')} if mode == 'formal' else {('p2', 'P2')}
    positive_delivery = all(net.get(batch+'/'+arm, 0) > 0 for batch, arm in upgrades)
    classes = {}
    for row in discoveries:
        if (groups[row['group']]['batch'], row['arm']) in upgrades:
            category = row['semantic_class']
            classes[category] = classes.get(category, 0)+1
    dominant = sorted(key for key, count in classes.items() if count == max(classes.values()))
    removed = {row['group'] for row in discoveries if row['semantic_class'] in dominant}
    sensitivity = []
    for batch, left, right in ordered:
        if batch == 'delivery' or (batch, left) not in series or (batch, right) not in series:
            continue
        positions = [i for i, group in enumerate(g for g in plan['groups'] if g['batch'] == batch)
                     if group['id'] not in removed]
        stats = estimate([series[batch, left][i] for i in positions], [series[batch, right][i] for i in positions])
        sensitivity.append(dict(pair=left+'-'+right, batch=batch, effect=stats['effect'], n=stats['n']))
    generalizes = bool(sensitivity) and all(row['effect'] is not None and row['effect'] > 0 for row in sensitivity)
    report = dict(mode=mode, planned_positions=planned,
                recorded_positions=len(rows), criteria=criteria, all_comparisons_confirmed=bool(criteria and confirmable),
                observed_totals=totals, net_successes_against_reference=net, discoveries=discoveries,
                distinct_discovered_bundles=len({row['bundle'] for row in discoveries}),
                full_evidence=full_evidence, dominant_semantic_classes=dominant, without_dominant_classes=sensitivity,
                broad_discovery_supported=bool(criteria and confirmable and full_evidence and positive_delivery and generalizes),
                stop_zero_discoveries=stop, zero_discovery_rate_upper=upper,
                )
    capacity_key = 'reference_groups_with_opportunity' if small_pair else 'reference_groups_with_five_failures'
    return dict(report, **{capacity_key: reference_capacity})


def authorize(project, packet):
    def validate(db, config, grant):
        plan, _ = runs.plan_record(db, grant['profile'], grant['plan'])
        if plan['kind'] == 'deployment-plan':
            deployment.grant(db, config, grant)
            return
        group = next((item for item in plan['groups'] if item['id'] == grant['group']), None)
        need(group is not None, 'unregistered study group')
        validate_grant = runs.grant_validator if group['batch'] == 'delivery' else search.grant
        validate_grant(db, config, grant)
    return evidence.authorize_evaluation(learning.project_registry(project), packet, validate)


def stop_dispatch(project, packet):
    reg = learning.project_registry(project)
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        entry = evidence.judge_body(packet, r.descriptor(db, scope), 'study-stop', 'plan reason notes')
        plan_id = entry['plan']
        runs.plan_record(db, scope, plan_id)
        reason = r.text(entry['reason'], 'dispatch stop reason', 256)
        r.text(entry['notes'], 'observed stop condition', 4096)
        with r.write(db):
            event_id = 'study-stop-'+plan_id
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if prior:
                return r.decode(prior['body'])
            r.require_open_evaluation(db, plan_id)
            ref = evidence.save(db, packet, scope, None)
            value = dict(plan=plan_id, scope=scope, reason=reason, evidence=ref)
            r.event(db, event_id, 'study-dispatch-stopped', value)
            return value


def physical_costs(ledger):
    upstream, sessions, checkouts = set(), set(), set()
    totals = dict(tokens=0, seconds=0, human_seconds=0, unknown=dict(tokens=0, seconds=0, human_seconds=0))
    for row in ledger:
        for names, field in ((sessions, 'session'), (checkouts, 'project')):
            value = row.get(field)
            if value:
                need(value not in names, 'a physical session or checkout was reused')
                names.add(value)
        for attempt in row.get('attempts') or []:
            if attempt['upstream']:
                need(attempt['upstream'] not in upstream, 'an upstream attempt was assigned twice')
                upstream.add(attempt['upstream'])
        for name in ('tokens', 'seconds', 'human_seconds'):
            if row[name] is None:
                totals['unknown'][name] += 1
            else:
                totals[name] += r.number(row[name], name)
    return totals


def score(project, packet):
    reg = learning.project_registry(project)
    with r.catalog(reg['id']) as db:
        scope = reg['scope']
        config = r.descriptor(db, scope)
        raw = packet.get('body')
        native_reveal = isinstance(raw, dict) and raw.get('kind') == 'study-reveal'
        need(native_reveal or config['mode'] == 'calibration', 'live study scoring requires independently verified positions')
        result = (learning.judge_body(packet, config, 'study-reveal', 'plan') if native_reveal else
                  learning.judge_body(packet, config, 'study-results', 'plan positions'))
        plan_id = result['plan']
        plan, registered = runs.plan_record(db, scope, plan_id)
        version = db.execute('PRAGMA data_version').fetchone()[0]
        saved = db.execute('SELECT body FROM event WHERE id=? AND kind=?',
                           ('study-results-'+plan_id, 'study-results')).fetchone()
        if saved:
            prior = r.decode(saved['body'])
            need(prior['evidence'] == r.digest(packet), 'conflicting study scoring replay')
            return dict(prior['report'], evidence=prior['evidence'], study=plan_id)
        ledger = None
        if native_reveal:
            need(plan['kind'] == 'study-plan', 'deployment preparation closes through its own seal')
            need('reviewers' in plan or all(group['batch'] == 'delivery' for group in plan['groups']),
                 'receipt-based proposer study needs a preregistered review protocol')
            positions, ledger = runs.delivery_positions(db, scope, plan_id, plan, registered)
            meta_results, meta_ledger = search.positions(db, scope, plan_id, plan)
            positions.extend(meta_results)
            ledger.extend(meta_ledger)
            pending = sorted(row['ticket'] for row in ledger if row.get('status') == 'unsettled')
            if pending:
                return dict(study=plan_id, pending_receipts=pending)
        else:
            need(not db.execute('SELECT 1 FROM event WHERE id=?', ('study-reveal-'+plan_id,)).fetchone(),
                 'study was already opened for receipt-based scoring')
            positions = result['positions']
        pilot_limits = config['pilot']['limits'] if plan['mode'] == evidence.PILOT_PARENT_PAIR else None
        report = measure(plan, positions, registered, pilot_limits=pilot_limits)
        if ledger is not None:
            report['execution_ledger'] = ledger
            report['physical_totals'] = physical_costs(ledger)
        stopped = db.execute('SELECT body FROM event WHERE id=? AND kind=?',
                             ('study-stop-'+plan_id, 'study-dispatch-stopped')).fetchone()
        if stopped:
            report['dispatch_stop'] = r.decode(stopped['body'])
            report['all_comparisons_confirmed'] = False
            report['broad_discovery_supported'] = False
            for comparison in report['criteria']:
                comparison['confirmed'] = False
        if 'deployment' in plan:
            deploy = plan['deployment']
            pinned = {arm: r.policy(db, row['proposal'])['bundle'] for arm, row in deploy.items()}
            groups = {g['id']: g for g in plan['groups']}
            for result_row in positions:
                arm = result_row['arm']
                if arm in pinned and groups[result_row['group']]['batch'] == 'delivery':
                    need(result_row['candidate'] == pinned[arm], 'deployed policy differs from sealed choice')
            report['historical_learning'] = deploy
            enrollment = r.row(db, 'SELECT body FROM event WHERE id=?', ('study-'+plan_id,), 'study enrollment')
            costs = r.decode(enrollment['body']).get('deployment_cost')
            if costs is not None:
                report['historical_costs'] = costs
        with r.write(db):
            # A late receipt or grant changes the ledger. Do not seal a score
            # that was computed before the concurrent commit.
            need(db.execute('PRAGMA data_version').fetchone()[0] == version, 'study receipts changed during scoring')
            proof = evidence.save(db, packet, scope, None)
            if native_reveal:
                r.event(db, 'study-reveal-'+plan_id, 'study-revealed', dict(evidence=proof))
            r.event(db, 'study-results-'+plan_id, 'study-results', dict(evidence=proof, report=report))
        return dict(report, evidence=proof, study=plan_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {'register': register_project_plan, 'grant': authorize,
               'choose-retry': runs.choose_retry, 'grade-retry': runs.grade_retry, 'score': score, 'stop': stop_dispatch,
               'open-search': search.open, 'freeze-search': search.freeze, 'review-search': search.review,
               'review-archive': search.review_archive, 'seal-search': search.seal,
               'register-deployment': deployment.register, 'open-deployment': deployment.open,
               'freeze-deployment': deployment.freeze, 'qualify-deployment': deployment.qualify, 'seal-deployment': deployment.seal}
    parser.add_argument('action', choices=actions)
    parser.add_argument('project')
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    action = actions[args.action]
    print(r.encode(action(args.project, r.decode(args.evidence.read_bytes()))))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        print('RSI EXPERIMENT: ' + str(exc), file=sys.stderr)
        sys.exit(4)
