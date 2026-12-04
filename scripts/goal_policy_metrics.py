"""Deterministic development checks over signed, public business observations."""
import json
import math
import re
import time

SURFACE = 'development.check'
FIELDS = {'compiled', 'exit', 'expected_exit', 'stdout', 'expected_stdout', 'true'}
JSON_MEMBER = r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})){0,64}"'
JSON_STEP = rf'\[({JSON_MEMBER}|[0-9]{{1,2}})\]'
PATH_STEP = re.compile(JSON_STEP)
JSON_PATH = re.compile(rf'(?P<root>stdout|expected_stdout)\.json'
                       rf'(?P<path>(?:{JSON_STEP}){{0,4}})(?P<length>\.length)?\Z')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def selector(value):
    require(isinstance(value, str), 'unapproved metric selector')
    if value in FIELDS:
        return
    match = JSON_PATH.fullmatch(value)
    require(match and (match['path'] or match['length']), 'unapproved metric selector')


def bundle(value):
    require(isinstance(value, dict) and set(value) == {'v', 'surface', 'checks', 'report'}
            and type(value['v']) is int and value['v'] == 1 and value['surface'] == SURFACE,
            'invalid development check bundle')
    checks, report = value['checks'], value['report']
    require(isinstance(checks, list) and 1 <= len(checks) <= 4 and isinstance(report, list) and 1 <= len(report) <= 8,
            'invalid number of development checks or measurements')
    for check in checks:
        require(isinstance(check, dict) and set(check) == {'left', 'right'}, 'expected a development equality check')
        selector(check['left'])
        selector(check['right'])
    for name in report:
        selector(name)
    require(len(set(report)) == len(report), 'duplicate metric selector')
    return value


def observations(rows):
    require(isinstance(rows, list) and 1 <= len(rows) <= 12, 'expected bounded public metric observations')
    roles = set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'role', 'compiled', 'exit', 'expected_exit', 'stdout', 'expected_stdout'},
                'invalid metric observation')
        role = row['role']
        require(isinstance(role, str) and 0 < len(role.encode()) <= 128 and role not in roles,
                'invalid public observation role')
        roles.add(role)
        require(type(row['compiled']) is bool and type(row['expected_exit']) is int
                and (type(row['exit']) is int or row['exit'] is None), 'invalid recorded compilation or exit status')
        for field in ('stdout', 'expected_stdout'):
            require(isinstance(row[field], str) and len(row[field].encode()) <= 1024, 'invalid recorded output')
    return rows


def correct(row):
    if not row['compiled']:
        return False
    if row['exit'] is None:
        return None
    return row['exit'] == row['expected_exit'] and row['stdout'] == row['expected_stdout']


def read(row, key):
    if key == 'true':
        return True
    if key in row:
        return row[key]
    match = JSON_PATH.fullmatch(key)
    try:
        value = json.loads(row[match['root']])
        for step in PATH_STEP.findall(match['path']):
            if step.startswith('"'):
                if not isinstance(value, dict):
                    return None
                value = value[json.loads(step)]
            else:
                if not isinstance(value, list):
                    return None
                value = value[int(step)]
        if match['length']:
            return len(value) if isinstance(value, list) else None
        if isinstance(value, str):
            value.encode('utf-8')
        elif type(value) not in (bool, int, float) or isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    except (ValueError, IndexError, KeyError, RecursionError):
        return None


def evaluate(rule, rows):
    bundle(rule)
    results = []
    for row in observations(rows):
        operations = []
        for check in rule['checks']:
            left, right = (read(row, check[k]) for k in ('left', 'right'))
            operations.append(None if left is None or right is None else type(left) is type(right) and left == right)
        passes = False if False in operations else None if None in operations else True
        results.append(dict(role=row['role'], passed=passes, values={name: read(row, name) for name in rule['report']}))
    return results


def feedback(r, db, item, observed):
    rows = observed.get('observations')
    if rows is None:
        return None
    version = item['binding'].get('development_check')
    require(version is not None and any(correct(row) is False for row in observations(rows)),
            'development measurements need a pinned check and a definite real failure')
    require(version == r.seed('E') or db.execute("SELECT 1 FROM event WHERE json_extract(body,'$.scope')=? "
            "AND created<=? AND ((kind='metric-result' AND json_extract(body,'$.adopted')=1 "
            "AND json_extract(body,'$.proposal')=?) OR (kind='deployment-adoption' AND json_extract(body,'$.E')=?))",
            (item['scope'], item['created'], version, version)).fetchone(),
            'development check was not adopted before the goal started')
    rule = r.policy(db, version)['body']
    result = evaluate(rule, rows)
    return dict(version=version, results=result, misses=[row['role'] for row, verdict in zip(rows, result)
                                                        if correct(row) is False and verdict['passed'] is True])


class MetricLearning:
    def __init__(self, evidence):
        self.evidence = evidence
        self.r = evidence.registry

    def enroll(self, db, config, packet):
        r, evidence = self.r, self.evidence
        scope = r.digest(config)
        body = evidence.judge_body(packet, config, 'metric-plan', 'parent groups max_ns until')
        parent = r.identity(body['parent'], r.SHA, 'metric parent')
        groups = body['groups']
        require(isinstance(groups, list) and 2 <= len(groups) <= 32, 'expected independent metric qualification groups')
        sources, all_labels = [], set()
        for group in groups:
            r.fields(group, 'source commitment labels', 'sealed metric group')
            sources.append(r.identity(group['source'], r.SHA, 'metric source'))
            r.identity(group['commitment'], r.SHA, 'sealed metric observations')
            labels = group['labels']
            require(isinstance(labels, list) and 1 <= len(labels) <= 12 and all(type(v) is bool for v in labels),
                    'expected frozen correct and defective controls')
            all_labels.update(labels)
        require(len(set(sources)) == len(sources) and all_labels == {True, False},
                'metric qualification needs independent sources with correct and defective controls')
        require(type(body['max_ns']) is int and 0 < body['max_ns'] <= 10**9, 'invalid metric cost bound')
        until = r.number(body['until'], 'metric qualification cutoff')
        require('pilot' not in config or until <= config['pilot']['until'], 'metric qualification exceeds the pilot plan')
        ref = r.digest(packet)
        reserved = {position['source'] for position in config.get('pilot', {}).get('positions', ())}
        with r.write(db):
            if db.execute('SELECT 1 FROM event WHERE id=?', ('metric-plan-'+ref,)).fetchone():
                return ref
            require(r.head(db, scope, 'E')['active'] == parent and time.time() < until, 'metric parent or cutoff changed')
            for source in sources:
                require(source not in reserved and not r.source_used(db, source), 'reused metric qualification source')
                db.execute('INSERT INTO exposure VALUES (?, ?, ?)', (source, ref, 'metric-qualification'))
            evidence.save(db, packet, scope, None)
            r.event(db, 'metric-plan-'+ref, 'metric-plan', dict(scope=scope, plan=ref, parent=parent, until=until))
        return ref

    def available_plan(self, db, scope, measurement, now):
        if measurement is None or not measurement['misses'] or measurement['version'] != self.r.head(db, scope, 'E')['active']:
            return None
        row = db.execute("SELECT json_extract(body,'$.plan') AS id FROM event e WHERE kind='metric-plan' "
                         "AND json_extract(body,'$.scope')=? AND json_extract(body,'$.parent')=? "
                         "AND json_extract(body,'$.until')>? "
                         "AND NOT EXISTS(SELECT 1 FROM event WHERE id='metric-assigned-'||substr(e.id,13)) "
                         "ORDER BY created LIMIT 1", (scope, measurement['version'], now)).fetchone()
        return row['id'] if row else None

    def qualify(self, db, config, packet):
        r, evidence = self.r, self.evidence
        scope = r.digest(config)
        result = evidence.judge_body(packet, config, 'metric-result', 'plan proposal results baseline_ns candidate_ns')
        plan_id = r.identity(result['plan'], r.SHA, 'metric plan')
        event_id = 'metric-result-'+plan_id
        proof = r.digest(packet)
        with r.write(db):
            existing = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if existing is not None:
                prior = r.decode(existing['body'])
                require(evidence.read(db, prior['evidence'], scope)['body'] == result, 'conflicting metric result')
                return prior
            plan = evidence.judge_body(evidence.read(db, plan_id, scope), config, 'metric-plan', 'parent groups max_ns until')
            assigned = r.decode(r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                                     ('metric-assigned-'+plan_id, 'metric-assigned'), 'metric assignment')['body'])
            proposal = r.policy(db, r.identity(result['proposal'], r.SHA, 'metric proposal'))
            require(proposal['slot'] == 'E' and proposal['parent'] == plan['parent'], 'wrong development check proposal')
            creator = r.row(db, 'SELECT ticket FROM evidence WHERE digest=?', (proposal['evidence'],), 'metric proposal evidence')
            require(creator['ticket'] == assigned['ticket'] and assigned['scope'] == scope, 'unassigned metric proposal')
            require(time.time() < plan['until'], 'metric qualification expired')
            stats = score(plan, result)
            passed = bool(stats['recovered'] and not stats['regressions'] and not stats['new_missing']
                          and result['candidate_ns'] <= plan['max_ns']
                          and r.head(db, scope, 'E')['active'] == plan['parent'])
            if passed:
                db.execute("UPDATE head SET active=?, epoch=epoch+1 WHERE scope=? AND slot='E'", (proposal['id'], scope))
            evidence.save(db, packet, scope, None)
            outcome = dict(scope=scope, proposal=proposal['id'], parent=plan['parent'], adopted=passed,
                           evidence=proof, **stats)
            r.event(db, event_id, 'metric-result', outcome)
            if passed and 'pilot' in config:
                r.deploy_adoption(db, config, event_id, {'E': proposal['id']})
        return outcome


def score(plan, result):
    for key in ('baseline_ns', 'candidate_ns'):
        require(type(result[key]) is int and 0 <= result[key] < 2**53, 'invalid metric evaluation cost')
    outcomes = result['results']
    require(isinstance(outcomes, list) and len(outcomes) == len(plan['groups']), 'metric result groups differ')
    old, new = ({key: 0 for key in ('false_positive', 'false_negative', 'missing')} for _ in range(2))
    recovered = regressions = new_missing = 0
    for group, observed in zip(plan['groups'], outcomes, strict=True):
        require(isinstance(observed, dict) and set(observed) == {'source', 'baseline', 'candidate'}
                and observed['source'] == group['source'], 'wrong metric qualification source')
        labels = group['labels']
        for key in ('baseline', 'candidate'):
            values = observed[key]
            require(isinstance(values, list) and len(values) == len(labels)
                    and all(type(v) is bool or v is None for v in values), 'incomplete metric qualification results')
        for truth, previous, candidate in zip(labels, observed['baseline'], observed['candidate'], strict=True):
            for stats, value in ((old, previous), (new, candidate)):
                stats['false_positive'] += truth and value is False
                stats['false_negative'] += not truth and value is True
                stats['missing'] += value is None
            recovered += not truth and previous is True and candidate is False
            regressions += (truth and candidate is not True) or (previous is truth and candidate is not truth)
            new_missing += previous is not None and candidate is None
    return dict(baseline=old, candidate=new, recovered=recovered, regressions=regressions, new_missing=new_missing)
