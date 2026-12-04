"""Isolated delivery arms and verified results for preregistered RSI studies."""
import importlib.util
from pathlib import Path
import time

SPEC = importlib.util.spec_from_file_location('rsi_study_judgements',
        Path(__file__).resolve().parents[1]/'scripts/goal_policy_learning.py')
learning = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(learning)
r, evidence, need = learning.r, learning.evidence, learning.need


def plan_record(db, scope, plan_id):
    r.identity(plan_id, r.SHA, 'study')
    event = r.row(db, 'SELECT created, body FROM event WHERE id=? AND kind=?',
                  ('study-'+plan_id, 'study-preregistered'), 'study enrollment seal')
    need(r.decode(event['body'])['profile'] == scope, 'study belongs to another profile')
    return evidence.read(db, plan_id, scope)['body'], event['created']


def reservations(db, scope, plan_id, group=None, arm=None):
    query = """SELECT e.digest, e.body, a.created, b.body AS bound
               FROM event a JOIN evidence e ON e.digest = json_extract(a.body,'$.grant')
               LEFT JOIN event b ON b.id='evaluation-run-'||substr(a.id,12)
               WHERE a.kind='evaluation-authorized' AND e.scope=? AND json_extract(e.body,'$.plan')=?"""
    rows = []
    for item in db.execute(query, (scope, plan_id)):
        grant = r.decode(item['body'])
        if (group is not None and grant['group'] != group) or (arm is not None and grant['arm'] != arm):
            continue
        rows.append(dict(grant=grant, ref=item['digest'], issued=item['created'],
                         ticket=r.decode(item['bound'])['ticket'] if item['bound'] else None))
    return sorted(rows, key=lambda item: tuple(item['grant'][key] for key in ('group', 'arm', 'attempt')))


def observed_execution(db, scope, slot):
    ticket = slot['ticket']
    run = evidence.verify_evaluation(db, scope, ticket) if ticket and db.execute(
        'SELECT 1 FROM settlement WHERE ticket=?', (ticket,)).fetchone() else None
    grant = slot['grant']
    stamp = dict(group=grant['group'], arm=grant['arm'], stage=grant['stage'], source=grant['source'],
                 attempt=grant['attempt'], grant=slot['ref'], ticket=ticket, kind='execution',
                 status='settled' if run else 'unsettled' if ticket else 'unbound')
    if run:
        need(run['grant'] == grant and run['issued'] == slot['issued'], 'evaluation position changed')
    for key in ('seconds', 'tokens', 'human_seconds', 'passed', 'host', 'judge', 'attempts'):
        stamp[key] = run[key] if run else None
    if run:
        stamp.update(session=run['session'], project=grant['project'])
    return run, stamp


def historical_receipts(db, scope, proposal):
    refs, visited = set(), set()
    pending = [proposal]
    config = r.descriptor(db, scope)

    def host_receipt(ticket_id):
        item = r.ticket(db, ticket_id)
        need(item['scope'] == scope, 'historical ticket is in another profile')
        if item['role'] == 'executor':
            report, _, _ = evidence.verify_settlement(db, item, config)
            refs.add(report['evidence']['host'])
        else:
            result = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                           ('proposal-'+ticket_id, 'proposal-finished'), 'historical proposal settlement')
            refs.add(r.decode(result['body'])['evidence'])

    while pending:
        policy_id = pending.pop()
        if policy_id is None or policy_id in visited:
            continue
        policy = r.policy(db, policy_id)
        ref, slot = policy['id'], policy['slot']
        if ref == r.seed(slot):
            continue
        visited.add(ref)
        origin = evidence.trace_lineage(db, ref)[0]
        need(origin['kind'] == 'proposed' and origin['scope'] == scope, 'historical deployment needs local production provenance')
        host_receipt(origin['ticket'])
        pending.extend((policy['parent'], policy['author']))
        qualified = r.row(db, 'SELECT evidence FROM qualification WHERE proposal=? AND scope=?',
                          (ref, scope), 'historical qualification')
        gate = evidence.judge_body(evidence.read(db, qualified['evidence'], scope), config, 'gate-result', 'plan pairs')
        for pair in gate['pairs']:
            for arm in ('parent', 'candidate'):
                host_receipt(pair[arm])
            if slot == 'P':
                match = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                              (learning.search.choice_id(gate['plan'], pair['source']), 'search-sealed'), 'historical proposer selection')
                for selection in r.decode(match['body'])['selected'].values():
                    for ticket in selection['ledger']['selection']:
                        host_receipt(ticket)
                    for attempt in selection['ledger']['proposals']:
                        host_receipt(attempt['ticket'])
        row = r.row(db, "SELECT body FROM event WHERE kind='activate' AND json_extract(body,'$.scope')=? "
                    "AND json_extract(body,?)=? ORDER BY created LIMIT 1", (scope, '$.'+slot, ref), 'historical trial adoption')
        decision = r.decode(row['body'])
        need(decision['adopted'] is True, 'historical policy has no accepted trial')
        host_receipt(decision['ticket'])
        if slot == 'P':
            pending.append(decision['H'])
    return refs


def historical_cost(db, scope, receipts):
    config = r.descriptor(db, scope)
    seen, upstream = set(), set()
    resources = dict(tokens=0, seconds=0, human_seconds=0)
    for ref in receipts:
        packet = evidence.read(db, ref, scope)
        need(packet['body'].get('kind') == 'host', 'historical cost requires a raw host receipt')
        item = r.ticket(db, packet['body']['ticket'])
        need(item['scope'] == scope and item['id'] not in seen, 'duplicate historical ticket or wrong profile')
        seen.add(item['id'])
        if item['role'] == 'executor':
            result, recorded, judge = evidence.verify_settlement(db, item, config)
            need(recorded == packet and judge is not None, 'historical executor lacks original settlement')
            end = judge['body']['at']
            resources['human_seconds'] += result['business']['human_seconds']
        else:
            row = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                        ('proposal-'+item['id'], 'proposal-finished'), 'historical proposer settlement')
            result = evidence.analyze(item, config, packet)
            need(r.decode(row['body'])['evidence'] == ref, 'historical proposal receipt differs')
            end = item['created']
        terminal = packet['body']['terminal']
        need(terminal is not None and result['tokens'] is not None and all(attempt['done'] is not None for attempt in result['attempts']),
             'historical attempt has unknown costs or termination')
        ids = {attempt['upstream'] for attempt in result['attempts']}
        need(None not in ids and not upstream.intersection(ids), 'historical attempts are incomplete or reused')
        upstream.update(ids)
        start = min(item['binding'].get('origin_epoch', item['created']), *(row['sent'] for row in result['attempts']))
        end = max(end, terminal['observed'], *(row['done'] for row in result['attempts']))
        need(start <= end <= time.time(), 'historical attempt timestamp differs')
        resources['seconds'] += end-start
        resources['tokens'] += result['tokens']
    return resources


def delivery_policy(plan, arm):
    if arm in ('A', 'B') or plan['mode'] == 'calibration' and 'deployment' not in plan:
        return r.seed('H')
    need(arm in ('C', 'D') and 'deployment' in plan, 'missing deployment policy')
    return plan['deployment'][arm]['proposal']


def delivery_limits(arm):
    return {'A': (1800, 90_000), 'B': (420, 21_000), 'C': (1440, 72_000), 'D': (1440, 72_000)}[arm]


def check_grant(plan, group, grant):
    need(group['batch'] == 'delivery' and grant['arm'] in ('A', 'B', 'C', 'D') and grant['stage'] == 'test'
         and grant['source'] == group['tests'][0], 'position is outside the preregistered delivery arms')
    arm = grant['arm']
    seconds, tokens = delivery_limits(arm)
    need(grant['proposal'] == delivery_policy(plan, arm) and grant['seconds'] == seconds and grant['tokens'] == tokens,
         'delivery policy or reserved allowance differs')
    need('original_seconds' in grant, 'delivery original deadline allowance missing')
    if plan['mode'] != 'calibration' or 'settings' in grant:
        need(grant.get('settings') == plan['settings'], 'runtime settings differ from preregistration')
    need(arm == 'B' or grant['attempt'] == 0, 'only the retry control permits another attempt')


def choice_id(plan, group):
    return 'retry-choice-'+r.digest((plan, group))


def open_study(db, plan):
    need(not db.execute('SELECT 1 FROM event WHERE id IN (?, ?)',
                        ('study-reveal-'+plan, 'study-results-'+plan)).fetchone(), 'study already revealed')


def grant_validator(db, config, grant):
    scope, plan_id, group_id = (grant[key] for key in ('profile', 'plan', 'group'))
    plan, registered = plan_record(db, scope, plan_id)
    open_study(db, plan_id)
    group = next((item for item in plan['groups'] if item['id'] == group_id), None)
    need(group is not None, 'unregistered study group')
    check_grant(plan, group, grant)
    previous = reservations(db, scope, plan_id, group_id)
    need(all(all(row['grant'][key] == grant[key] for key in ('request', 'original_seconds')) for row in previous),
         'paired goals or original allowances differ')
    need(registered <= time.time(), 'study enrollment time differs')
    now = time.time()
    need(grant['until'] <= now+min(grant['seconds'], grant['original_seconds']), 'position exceeds the original business window')
    if grant['arm'] == 'B':
        attempts = [row for row in previous if row['grant']['arm'] == 'B']
        need(not db.execute('SELECT 1 FROM event WHERE id=?', (choice_id(plan_id, group_id),)).fetchone(),
             'retry candidate already chosen')
        need(len(attempts) == grant['attempt'], 'retry attempts must be reserved in order')
        if attempts:
            need(all(row['ticket'] and db.execute('SELECT 1 FROM settlement WHERE ticket=?', (row['ticket'],)).fetchone()
                     for row in attempts), 'earlier retry has no settlement')
            limit = min(28*60, grant['original_seconds'])
            need(grant['until'] <= attempts[0]['issued']+limit, 'retry exceeds the shared execution window')


def authorize(project, packet):
    return evidence.authorize_evaluation(learning.project_registry(project), packet, grant_validator)


def retry_choice(db, scope, packet, config):
    choice = learning.judge_body(packet, config, 'study-retry-choice', 'plan group public at human_seconds')
    plan, _ = plan_record(db, scope, choice['plan'])
    group = next((item for item in plan['groups'] if item['id'] == choice['group']), None)
    need(group is not None and group['batch'] == 'delivery', 'unknown retry group')
    attempts = reservations(db, scope, choice['plan'], choice['group'], 'B')
    public = choice['public']
    need(isinstance(public, list) and len(public) == len(attempts) and 0 < len(public) <= 4,
         'retry choice must include every reserved attempt')
    ranking = []
    stamp = r.number(choice['at'], 'public selection time')
    r.number(choice['human_seconds'], 'public selection human time')
    for index, (row, review) in enumerate(zip(attempts, public)):
        r.fields(review, 'ticket passes', 'public retry checks')
        need(row['ticket'] and review['ticket'] == row['ticket'] and row['grant']['attempt'] == index,
             'retry ledger position differs')
        count = review['passes']
        need(type(count) is int and 0 <= count < 2**31, 'invalid public check count')
        run = evidence.verify_evaluation(db, scope, row['ticket'])
        need(run['passed'] is not None and run['artifact'] is not None, 'retry evidence incomplete')
        need(run['finished'] <= stamp <= time.time(), 'public selection precedes its trial results')
        ranking.append((-count, run['tokens'], run['artifact'], index, run))
    winner = min(ranking)[-1]
    return choice, winner


def choose_retry(project, packet):
    reg = learning.project_registry(project)
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        choice, winner = retry_choice(db, scope, packet, config)
        event_id = choice_id(choice['plan'], choice['group'])
        with r.write(db):
            open_study(db, choice['plan'])
            slots = reservations(db, scope, choice['plan'], choice['group'], 'B')
            need([row['ticket'] for row in slots] == [row['ticket'] for row in choice['public']],
                 'retry positions changed during selection')
            receipt = evidence.save(db, packet, scope, None)
            value = dict(plan=choice['plan'], group=choice['group'], receipt=receipt, ticket=winner['ticket'],
                         artifact=winner['artifact'])
            r.event(db, event_id, 'study-retry-chosen', value)
    return value


def retry_grade(db, scope, packet, config):
    body = learning.judge_body(packet, config, 'study-retry-grade',
                               'plan group ticket artifact started at check critical human_seconds')
    choice = r.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                   (choice_id(body['plan'], body['group']), 'study-retry-chosen'), 'sealed retry choice')
    chosen = r.decode(choice['body'])
    need(body['ticket'] == chosen['ticket'] and body['artifact'] == chosen['artifact'], 'private grader received another artifact')
    start, end = (r.number(body[key], key) for key in ('started', 'at'))
    need(choice['created'] <= start <= end <= time.time(), 'invalid retry grading time')
    need(type(body['check']) is bool and type(body['critical']) is bool, 'invalid private verdict')
    r.number(body['human_seconds'], 'private grading time')
    return body, chosen


def grade_retry(project, packet):
    reg = learning.project_registry(project)
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        body, chosen = retry_grade(db, scope, packet, r.descriptor(db, scope))
        with r.write(db):
            open_study(db, body['plan'])
            proof = evidence.save(db, packet, scope, body['ticket'])
            value = dict(choice=chosen['receipt'], receipt=proof)
            r.event(db, 'retry-grade-'+r.digest((body['plan'], body['group'])), 'study-retry-graded', value)
    return value


def delivery_positions(db, scope, plan_id, plan, registered):
    """Derive each row from physical executions and the optional private verdict."""
    config = r.descriptor(db, scope)
    issued = reservations(db, scope, plan_id)
    groups = {item['id']: item for item in plan['groups']}
    grouped = {}
    ledger, positions = [], []
    upstream, projects, sessions = set(), set(), set()
    for slot in issued:
        grant = slot['grant']
        group = groups.get(grant['group'])
        need(group is not None, 'unregistered evaluation group')
        if group['batch'] != 'delivery':
            continue
        check_grant(plan, group, grant)
        run, record = observed_execution(db, scope, slot)
        if run:
            ids = set(run['attempt_ids'])
            need(not upstream.intersection(ids) and grant['project'] not in projects and run['session'] not in sessions,
                 'delivery reused a physical call, checkout, or session')
            upstream.update(ids)
            projects.add(grant['project'])
            sessions.add(run['session'])
        ledger.append(record)
        grouped.setdefault((grant['group'], grant['arm']), []).append((slot, run))
    for (group, arm), slots in grouped.items():
        need([slot['grant']['attempt'] for slot, _ in slots] == list(range(len(slots))), 'noncontiguous trial attempts')
        runs = [run for _, run in slots if run is not None]
        opened = slots[0][0]['issued']
        settled = len(runs) == len(slots)
        complete = settled and all(run['passed'] is not None for run in runs)
        tokens, human, seconds = (sum(run[key] for run in runs) if settled and all(run[key] is not None for run in runs)
                                  else None for key in ('tokens', 'human_seconds', 'seconds'))
        passed = None
        critical = any(run['critical'] for run in runs)
        if arm == 'B':
            original = slots[0][0]['grant']['original_seconds']
            verdict = retry_result(db, scope, plan_id, group, opened, original, config)
            for charge in verdict['ledger']:
                ledger.append(dict(charge, group=group, arm=arm, tokens=0))
                seconds = seconds + charge['seconds'] if seconds is not None else None
                human = human + charge['human_seconds'] if human is not None else None
            critical |= verdict['critical']
            if complete:
                passed = verdict['passed']
        elif complete:
            passed = int(runs[0]['passed'])
        candidate = r.policy(db, delivery_policy(plan, arm))['bundle']
        positions.append(dict(group=group, arm=arm, tests=[passed], critical=critical, candidate=candidate,
                              frozen=registered, opened=opened, seconds=seconds, tokens=tokens, human_seconds=human,
                              receipt=r.digest([row['ref'] for row, _ in slots]), **{'class': None}))
    return positions, ledger


def retry_result(db, scope, plan_id, group, opened, original, config):
    selected = db.execute('SELECT body FROM event WHERE id=? AND kind=?',
                          (choice_id(plan_id, group), 'study-retry-chosen')).fetchone()
    result = dict(ledger=[], critical=False, passed=None)
    if selected is None:
        return result
    chosen = r.decode(selected['body'])
    public, winner = retry_choice(db, scope, evidence.read(db, chosen['receipt'], scope), config)
    need(chosen['ticket'] == winner['ticket'] and chosen['artifact'] == winner['artifact'], 'retry selection differs')
    result['ledger'].append(dict(kind='public-selection', receipt=chosen['receipt'], seconds=0,
                                 human_seconds=public['human_seconds']))
    recorded = db.execute('SELECT body FROM event WHERE id=? AND kind=?',
                          ('retry-grade-'+r.digest((plan_id, group)), 'study-retry-graded')).fetchone()
    if recorded is None:
        return result
    saved = r.decode(recorded['body'])
    need(chosen['receipt'] == saved['choice'], 'private grade refers to another public selection')
    final, _ = retry_grade(db, scope, evidence.read(db, saved['receipt'], scope), config)
    grading = final['at']-final['started']
    result['ledger'].append(dict(kind='private-grade', receipt=saved['receipt'], seconds=grading,
                                 human_seconds=final['human_seconds']))
    result['critical'] = final['critical']
    if (grading <= 120 and final['at'] <= opened+min(1800, original)
            and public['at'] <= opened+min(28*60, original)):
        result['passed'] = int(winner['passed'] and final['check'])
    return result
