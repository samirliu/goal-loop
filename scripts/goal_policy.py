#!/usr/bin/env python3
"""Project policy registry, independent of native host message formats."""
import argparse
import contextlib
from functools import lru_cache
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import quote_from_bytes
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ID = re.compile(r'[0-9a-f]{32}\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
SLOTS = {'H': 'executor.checklist', 'P': 'proposer.instructions', 'E': 'development.check'}
SEEDS = {
    'H': {'v': 1, 'surface': SLOTS['H'], 'items': []},
    'P': {'v': 1, 'surface': SLOTS['P'],
          'text': '读给定的失败反馈与父版本。提出一个可迁移、可在新任务上检验的单槽位修改。给出失败条件。'},
    'E': {'v': 1, 'surface': SLOTS['E'], 'checks': [{'left': 'compiled', 'right': 'true'}], 'report': ['compiled']},
}
CAPABILITIES = ('entry', 'executor', 'proposer', 'wire', 'raw_output', 'terminal', 'usage', 'cancel')
PILOT_STAGES = ('delivery', 'trial', 'generation', 'gate', 'search', 'selection', 'test', 'monitor')
PILOT_KEYS = ('stage', 'group', 'arm', 'attempt', 'source', 'request')
SCHEMA = """
CREATE TABLE IF NOT EXISTS bundle (
    digest TEXT PRIMARY KEY, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS proposal (
    id TEXT PRIMARY KEY, slot TEXT NOT NULL, parent TEXT REFERENCES proposal,
    author TEXT REFERENCES proposal, bundle TEXT NOT NULL REFERENCES bundle,
    evidence TEXT, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS profile (
    id TEXT PRIMARY KEY, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS head (
    scope TEXT NOT NULL REFERENCES profile, slot TEXT NOT NULL, epoch INTEGER NOT NULL,
    active TEXT NOT NULL REFERENCES proposal, trial TEXT REFERENCES proposal,
    frozen INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (scope, slot)
);
CREATE TABLE IF NOT EXISTS ticket (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES profile, role TEXT NOT NULL,
    purpose TEXT NOT NULL, run TEXT NOT NULL, session TEXT NOT NULL, entry TEXT NOT NULL,
    binding TEXT NOT NULL, frame TEXT NOT NULL, expires REAL NOT NULL,
    phase TEXT NOT NULL, created REAL NOT NULL, UNIQUE (role, run)
);
CREATE TABLE IF NOT EXISTS evidence (
    digest TEXT PRIMARY KEY, body TEXT NOT NULL, signature TEXT,
    scope TEXT NOT NULL REFERENCES profile, ticket TEXT REFERENCES ticket
);
CREATE TABLE IF NOT EXISTS settlement (
    ticket TEXT PRIMARY KEY REFERENCES ticket, evidence TEXT NOT NULL REFERENCES evidence,
    report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qualification (
    scope TEXT NOT NULL REFERENCES profile, proposal TEXT NOT NULL REFERENCES proposal,
    parent TEXT NOT NULL REFERENCES proposal, protocol TEXT NOT NULL, evidence TEXT NOT NULL REFERENCES evidence,
    expires REAL NOT NULL, state TEXT NOT NULL, PRIMARY KEY (scope, proposal)
);
CREATE TABLE IF NOT EXISTS event (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS exposure (
    source TEXT PRIMARY KEY, study TEXT NOT NULL, stage TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learning_budget (
    scope TEXT PRIMARY KEY REFERENCES profile, expires REAL NOT NULL,
    seconds INTEGER NOT NULL, tokens INTEGER NOT NULL, attempts INTEGER NOT NULL,
    used_seconds INTEGER NOT NULL DEFAULT 0, used_tokens INTEGER NOT NULL DEFAULT 0,
    used_attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY REFERENCES evidence, scope TEXT NOT NULL REFERENCES profile,
    run TEXT NOT NULL, source TEXT NOT NULL UNIQUE REFERENCES exposure,
    observed REAL NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qualification_plan (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES profile, proposal TEXT NOT NULL REFERENCES proposal,
    evidence TEXT NOT NULL REFERENCES evidence, created REAL NOT NULL, state TEXT NOT NULL
);
"""


class PolicyError(ValueError):
    pass


@lru_cache(maxsize=1)
def metric_rules():
    spec = importlib.util.spec_from_file_location('policy_metrics', HERE/'goal_policy_metrics.py')
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules


def need(condition, reason):
    if not condition:
        raise PolicyError(reason)


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        need(key not in obj, 'duplicate JSON field: ' + key)
        obj[key] = value
    return obj


def decode(data):
    def invalid(value):
        raise PolicyError('invalid JSON number: ' + value)

    return json.loads(data, object_pairs_hook=unique_keys, parse_constant=invalid)


def encode(value):
    # Policy bundle fields are fixed ASCII keys, integer v=1 and UTF-8
    # strings/arrays. This restricted schema has the same bytes as JCS.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def digest(value):
    return sha(encode(value))


def text(value, label, limit=256):
    need(isinstance(value, str) and value.strip() and '\0' not in value, 'invalid ' + label)
    need(len(value.encode('utf-8')) <= limit, label + ' too long')
    return value


def identity(value, pattern, label):
    need(isinstance(value, str) and pattern.fullmatch(value), 'invalid ' + label)
    return value


def fields(value, keys, label):
    need(isinstance(value, dict) and set(value) == set(keys.split()), 'invalid ' + label + ' fields')
    return value


def number(value, label):
    need(type(value) in (int, float) and 0 <= value < 2**53 and math.isfinite(value), 'invalid ' + label)
    return value


def bundle(value, slot):
    if slot == 'E':
        return metric_rules().bundle(value)
    fields(value, 'v surface ' + ('items' if slot == 'H' else 'text'), 'bundle')
    need(type(value['v']) is int and value['v'] == 1 and value['surface'] == SLOTS[slot],
         'invalid bundle version or slot')
    if slot == 'P':
        text(value['text'], 'proposal instructions', 2048)
    else:
        need(isinstance(value['items'], list) and len(value['items']) <= 8, 'invalid checklist')
        for item in value['items']:
            text(item, 'checklist item')
    return value


def seed(slot):
    return digest({'seed': slot, 'bundle': SEEDS[slot]})


def profile(value):
    fields(value, 'v adapter backend build route model permissions family capabilities mode witnesses', 'profile')
    need(type(value['v']) is int and value['v'] == 1 and value['mode'] in ('live', 'calibration'),
         'unsupported profile version or mode')
    for key in ('adapter', 'backend', 'route', 'model', 'family'):
        text(value[key], key)
    identity(value['build'], SHA, 'host build digest')
    identity(value['permissions'], SHA, 'permissions digest')
    needs = fields(value['capabilities'], ' '.join(CAPABILITIES), 'capabilities')
    need(all(val in ('supported', 'unsupported', 'unverified') for val in needs.values()), 'invalid capability')
    keys = fields(value['witnesses'], 'host judge', 'witnesses')
    for key in keys.values():
        if key is not None:
            need(text(key, 'public key', 8192).startswith('-----BEGIN PUBLIC KEY-----\n'), 'expected PEM public key')
    if value['mode'] == 'live' and keys['host'] is not None and keys['judge'] is not None:
        need(keys['host'].strip() != keys['judge'].strip(), 'host witness and business judge must be independent')
    return value


def verify_signature(packet, key, calibration=False):
    fields(packet, 'body signature', 'evidence envelope')
    body, signature = packet['body'], packet['signature']
    need(isinstance(body, dict), 'invalid evidence body')
    if signature is None and calibration:
        return body
    need(isinstance(key, str) and isinstance(signature, str), 'independent signed evidence required')
    need(len(signature) <= 8192, 'invalid signature size')

    import base64
    import subprocess
    import tempfile

    signature_bytes = base64.b64decode(signature, validate=True)
    with tempfile.TemporaryDirectory(prefix='goal-rsi-signature-') as folder:
        path = Path(folder)
        (path/'key.pem').write_text(key, encoding='utf-8')
        (path/'signature').write_bytes(signature_bytes)
        result = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', str(path/'key.pem'),
                                 '-signature', str(path/'signature')],
                                input=encode(body).encode(), capture_output=True, timeout=5)
    need(result.returncode == 0, 'evidence signature differs')
    return body


def save_evidence(db, packet, scope, ticket_id):
    ref = digest(packet)
    db.execute('INSERT OR IGNORE INTO evidence VALUES (?, ?, ?, ?, ?)',
               (ref, encode(packet['body']), packet['signature'], scope, ticket_id))
    return ref


def home():
    return Path.home()/'.goal-loop/rsi'


def binding_path(project):
    return home()/'bindings'/(sha(str(Path(project).resolve())) + '.json')


def configured(project):
    path = binding_path(project)
    if not path.is_file():
        return None
    need(not path.is_symlink(), 'symlink registration refused')
    value = decode(path.read_bytes())
    keys = 'project id scope'
    if isinstance(value, dict) and 'evaluation' in value:
        keys += ' evaluation'
    row = fields(value, keys, 'project registration')
    need(row['project'] == str(Path(project).resolve()), 'project registration differs')
    identity(row['id'], ID, 'project UUID')
    identity(row['scope'], SHA, 'profile digest')
    if 'evaluation' in row:
        identity(row['evaluation'], SHA, 'evaluation grant')
    return row


def private_dir(path):
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    need(path.is_dir() and not path.is_symlink() and path.stat().st_uid == os.getuid(),
         'invalid policy directory ownership')


def code_digest():
    # These are the release files relevant to this profile, observable also
    # from the installed package. Do not use a git ref to identify a build.
    names = ('goal_policy.py', 'goal_policy_host.py', 'goal_policy_evidence.py', 'goal_policy_learning.py',
             'goal_policy_metrics.py', 'goal_policy_search.py', 'goal_policy_service.py', 'goal_policy_worker.py',
             'goal_host.py', 'goal_commands.py', 'goal_context.py', 'goal_delivery.py', 'goal_python.py', 'goal_runner.py',
             'goal_gate.sh', 'goal_store.py', 'goal_ctl.sh')
    files = {name: sha((HERE/name).read_bytes()) for name in names}
    for name in ('VERSION', 'hooks/hooks.json', 'skills/goal-loop/SKILL.md'):
        files[name] = sha((HERE.parent/name).read_bytes())
    return digest(files)


def base_profile(value):
    return dict(profile(value), plugin=code_digest())


def validate_pilot(packet, config, root):
    need(config['mode'] == 'live' and all(config['witnesses'].values()), 'pilot requires independent live witnesses')
    body = verify_signature(packet, config['witnesses']['judge'])
    extra = ' previous' if 'previous' in body else ''
    fields(body, 'v kind project root base until limits positions'+extra, 'pilot-plan')
    need(type(body['v']) is int and body['v'] == 1 and body['kind'] == 'pilot-plan', 'invalid pilot plan version')
    identity(body['project'], ID, 'pilot project UUID')
    if extra:
        identity(body['previous'], SHA, 'previous pilot profile')
    need(body['root'] == str(root), 'pilot checkout differs')
    need(body['base'] == digest(config), 'pilot profile differs')
    number(body['until'], 'pilot deadline')
    limits, positions = body['limits'], body['positions']
    need(isinstance(limits, dict) and set(limits) <= set(PILOT_STAGES), 'invalid pilot stages')
    need(isinstance(positions, list) and positions, 'missing pilot positions')
    for limit in limits.values():
        fields(limit, 'seconds tokens', 'pilot allowance')
        need(type(limit['seconds']) is int and 0 < limit['seconds'] <= 90_000, 'invalid pilot seconds')
        need(type(limit['tokens']) is int and 0 < limit['tokens'] < 2**53, 'invalid pilot tokens')
    seen, origins, stages = set(), set(), set()
    sources, deliveries, generations = {}, set(), set()
    for position in positions:
        fields(position, ' '.join(PILOT_KEYS), 'pilot position')
        stage, attempt = position['stage'], position['attempt']
        need(stage in limits, 'pilot position has no allowance')
        stages.add(stage)
        for key in ('group', 'source', 'request'):
            identity(position[key], SHA, 'pilot '+key)
        text(position['arm'], 'pilot arm')
        need(type(attempt) is int and 0 <= attempt < 4, 'invalid pilot attempt')
        address = tuple(position[key] for key in PILOT_KEYS if key != 'request')
        need(address not in seen, 'duplicate pilot position')
        seen.add(address)
        source = position['source']
        purpose = 'delivery' if stage == 'generation' else stage
        assignment = (purpose, position['group'])
        need(sources.setdefault(source, assignment) == assignment, 'source reused across pilot stages or groups')
        origin = (source, position['group'], position['request'])
        if stage == 'delivery':
            deliveries.add(origin)
        elif stage == 'generation':
            need(attempt == 0 and position['arm'] in SLOTS, 'invalid pilot generation position')
            generations.add(origin)
        if stage in ('delivery', 'trial'):
            roles = ('active',) if stage == 'delivery' else ('H', 'P')
            need(attempt == 0 and position['arm'] in roles and position['request'] not in origins,
                 'invalid or duplicate pilot origin')
            origins.add(position['request'])
    need(stages == set(limits), 'pilot allowance has no position')
    need(generations <= deliveries, 'pilot generation differs from its delivery')
    return body


def pilot_position(config, stage, **expected):
    positions = config['pilot']['positions']
    hits = [position for position in positions if position['stage'] == stage
            and all(position[key] == value for key, value in expected.items())]
    need(len(hits) <= 1, 'ambiguous pilot position')
    return hits[0] if hits else None


def allowance(config, stage, default):
    pilot = config.get('pilot')
    if pilot is None:
        return default
    limit = pilot['limits'].get(stage)
    need(limit is not None, 'stage is outside the pilot plan')
    return limit['seconds'], limit['tokens']


@contextlib.contextmanager
def catalog(project_id, create=False):
    identity(project_id, ID, 'project UUID')
    base = home()/'projects'
    path = base/(project_id + '.sqlite3')
    if create:
        private_dir(base)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.close(fd)
    need(path.is_absolute() and path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid(),
         'missing or invalid project registry')
    # Percent-encode the POSIX path without loading urllib.request through Path.as_uri.
    uri = 'file://' + quote_from_bytes(os.fsencode(path)) + '?mode=rw'
    db = sqlite3.connect(uri, uri=True, timeout=.02, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA synchronous=FULL')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if create and version == 0:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + '\nPRAGMA user_version=1; COMMIT;')
            with write(db):
                for slot, body in SEEDS.items():
                    ref = put_bundle(db, body)
                    db.execute('INSERT OR IGNORE INTO proposal VALUES (?, ?, NULL, NULL, ?, NULL, 0)',
                               (seed(slot), slot, ref))
        need(db.execute('PRAGMA user_version').fetchone()[0] == 1, 'unsupported project registry version')
        yield db
    finally:
        db.close()


@contextlib.contextmanager
def write(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def put_bundle(db, value):
    ref = digest(value)
    db.execute('INSERT OR IGNORE INTO bundle VALUES (?, ?)', (ref, encode(value)))
    return ref


def project_root(project):
    root = Path(project).resolve(strict=True)
    data_dir = home().resolve()
    need(root.is_dir() and root != data_dir and root not in data_dir.parents, 'registry must be outside the project tree')
    return root


def publish_registration(value, exclusive=False):
    path = binding_path(value['project'])
    private_dir(path.parent)
    tmp = path.with_name('.' + uuid.uuid4().hex)
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as file:
            file.write(encode(value).encode())
            file.flush()
            os.fsync(file.fileno())
        if exclusive:
            try:
                os.link(tmp, path)
            except FileExistsError:
                need(configured(value['project']) == value, 'project already has another registration')
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def ensure_profile(db, scope, config):
    db.execute('INSERT OR IGNORE INTO profile VALUES (?, ?)', (scope, encode(config)))
    for slot, bundle in SEEDS.items():
        version = seed(slot)
        content = put_bundle(db, bundle)
        db.execute('INSERT OR IGNORE INTO proposal VALUES (?, ?, NULL, NULL, ?, NULL, 0)', (version, slot, content))
        db.execute('INSERT OR IGNORE INTO head VALUES (?, ?, 0, ?, NULL, 0)', (scope, slot, version))


def production_scope(db, config):
    if 'pilot' not in config:
        return digest(config)
    base = config['pilot']['base']
    return base if db.execute('SELECT 1 FROM profile WHERE id=?', (base,)).fetchone() else None


def deploy_adoption(db, config, origin, versions, summary=None):
    """Project an accepted study decision into the same runtime's live heads."""
    if 'pilot' not in config:
        return None
    base = {key: value for key, value in config.items() if key != 'pilot'}
    scope = digest(base)
    need(scope == config['pilot']['base'], 'study runtime profile differs')
    ensure_profile(db, scope, base)
    previous = {slot: head(db, scope, slot) for slot in versions}
    stable = all(item['active'] == policy(db, versions[slot])['parent'] and not item['trial'] and not item['frozen']
                 for slot, item in previous.items())
    if 'H' in versions:
        method = head(db, scope, 'P')
        stable &= not method['frozen'] and policy(db, versions['H'])['author'] == versions.get('P', method['active'])
    if not stable:
        event(db, 'deploy-'+origin, 'deployment-conflict',
              dict(scope=scope, origin=origin, current={slot: item['active'] for slot, item in previous.items()},
                   requested=versions))
        return None
    for slot, version in versions.items():
        db.execute('UPDATE head SET active=?, epoch=epoch+1 WHERE scope=? AND slot=?', (version, scope, slot))
    event(db, 'deploy-'+origin, 'deployment-adoption',
          dict(scope=scope, origin=origin, study=digest(config), summary=summary, **versions))
    return scope


def register(project, descriptor, project_id=None, *, pilot=None):
    root = project_root(project)
    existing = configured(root)
    if existing is not None:
        need('evaluation' not in existing, 'evaluation checkout cannot be registered for production')
        need(project_id in (None, existing['id']), 'existing project registration has another UUID')
        project_id = existing['id']
    fresh = project_id is None
    descriptor = base_profile(descriptor)
    if pilot is not None:
        plan = validate_pilot(pilot, descriptor, root)
        need(project_id in (None, plan['project']), 'pilot project UUID differs')
        project_id = plan['project']
        descriptor['pilot'] = plan
    project_id = project_id or uuid.uuid4().hex
    scope = digest(descriptor)
    continuing = pilot is not None and 'previous' in plan
    with catalog(project_id, create=(fresh or pilot is not None) and not continuing) as db, write(db):
        if pilot is not None:
            registered = db.execute('SELECT created FROM event WHERE id=?', ('pilot-'+scope,)).fetchone()
            need(registered is not None or plan['until'] > time.time(), 'pilot plan expired')
            previous = plan.get('previous')
            if previous is None:
                need(existing is None or existing['scope'] == scope, 'pilot requires a dedicated project')
                need(not db.execute('SELECT 1 FROM profile WHERE id NOT IN (?, ?)', (scope, plan['base'])).fetchone(),
                     'pilot requires a dedicated registry')
            elif registered is None:
                record = row(db, 'SELECT body FROM profile WHERE id=?', (previous,), 'previous pilot profile')
                old = decode(record['body'])
                need(digest(old) == previous and 'pilot' in old and old['pilot']['project'] == project_id
                     and (existing is None or existing['scope'] in (previous, old['pilot']['base']))
                     and old['witnesses']['judge'] == descriptor['witnesses']['judge'], 'pilot continuation has a different authority')
                need(not db.execute("SELECT 1 FROM ticket WHERE scope=? AND expires>? AND phase IN ('prepared','sending')",
                                    (previous, time.time())).fetchone(), 'previous pilot still has active work')
                for source in sorted({position['source'] for position in plan['positions']}):
                    need(not source_used(db, source), 'pilot source was already exposed')
            else:
                need(existing is None or existing['scope'] == scope, 'a past pilot cannot replace the current one')
        ensure_profile(db, scope, descriptor)
        if pilot is not None and registered is None:
            proof = save_evidence(db, pilot, scope, None)
            event(db, 'pilot-'+scope, 'pilot-preregistered', dict(scope=scope, plan=digest(plan), evidence=proof))
            if previous is not None:
                event(db, 'continue-'+scope, 'pilot-continuation', dict(scope=scope, previous=previous, evidence=proof))
    value = dict(project=str(root), id=project_id, scope=scope)
    publish_registration(value, exclusive=existing is None)
    return value


def row(db, query, args, label):
    value = db.execute(query, args).fetchone()
    need(value is not None, 'unknown ' + label)
    return value


def descriptor(db, scope):
    data = decode(row(db, 'SELECT body FROM profile WHERE id=?', (scope,), 'profile')['body'])
    need(digest(data) == scope, 'profile checksum differs')
    return data


def source_used(db, source, *, origin_ticket=None):
    """Count paid or reserved sources, including production positions without feedback."""
    if db.execute('SELECT 1 FROM exposure WHERE source=?', (source,)).fetchone():
        return True
    bound = db.execute("SELECT 1 FROM event WHERE kind='pilot-bound' AND json_extract(body,'$.position.source')=? "
                       "AND (? IS NULL OR json_extract(body,'$.ticket')<>?) LIMIT 1",
                       (source, origin_ticket, origin_ticket)).fetchone()
    return bound is not None


def head(db, scope, slot):
    return row(db, 'SELECT * FROM head WHERE scope=? AND slot=?', (scope, slot), 'policy head')


def policy(db, proposal_id):
    value = row(db, 'SELECT p.*, b.body FROM proposal p JOIN bundle b ON p.bundle=b.digest WHERE p.id=?',
                (proposal_id,), 'proposal')
    content = bundle(decode(value['body']), value['slot'])
    need(digest(content) == value['bundle'], 'bundle checksum differs')
    return dict(value) | {'body': content}


def adoption(db, scope, slot, version, before):
    return db.execute("SELECT id, body, created FROM event WHERE kind IN ('activate','deployment-adoption') "
                      "AND json_extract(body,'$.scope')=? AND json_extract(body,?)=? AND created<? "
                      'ORDER BY created DESC LIMIT 1', (scope, '$.'+slot, version, before)).fetchone()


def deployed_qualification(db, scope, slot, proposal, before):
    accepted = adoption(db, scope, slot, proposal, before)
    if accepted is None:
        return None
    detail = decode(accepted['body'])
    if 'origin' not in detail:
        return None
    original = row(db, "SELECT body, created FROM event WHERE id=? AND kind='activate'",
                   (detail['origin'],), 'deployment adoption')
    origin = decode(original['body'])
    need(origin['adopted'] and origin[slot] == proposal and origin['scope'] == detail['study']
         and original['created'] <= accepted['created'] and descriptor(db, origin['scope'])['pilot']['base'] == scope,
         'deployment adoption differs')
    return origin['scope']


def qualified_ancestor(db, scope, slot, proposal):
    ancestor = policy(db, proposal)['parent']
    while ancestor is not None and ancestor != seed(slot):
        if db.execute("SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'",
                      (scope, ancestor)).fetchone():
            return ancestor
        admitted = db.execute("SELECT created FROM event WHERE kind='deployment-adoption' "
                              "AND json_extract(body,'$.scope')=? AND json_extract(body,?)=? "
                              'ORDER BY created DESC LIMIT 1', (scope, '$.'+slot, ancestor)).fetchone()
        if admitted is not None and not db.execute(
                "SELECT 1 FROM event WHERE kind='withdraw' AND json_extract(body,'$.scope')=? "
                "AND json_extract(body,'$.from_proposal')=? AND created>=?",
                (scope, ancestor, admitted['created'])).fetchone():
            return ancestor
        ancestor = policy(db, ancestor)['parent']
    return seed(slot)


def ticket(db, ticket_id):
    identity(ticket_id, ID, 'ticket')
    item = dict(row(db, 'SELECT * FROM ticket WHERE id=?', (ticket_id,), 'ticket'))
    for key in ('frame', 'binding'):
        item[key] = decode(item[key])
    return item


def event(db, event_id, kind, payload):
    text(event_id, 'event id')
    body = encode(payload)
    existing = db.execute('SELECT kind, body FROM event WHERE id=?', (event_id,)).fetchone()
    if existing is not None:
        need(existing['kind'] == kind and existing['body'] == body, 'conflicting event replay')
        return False
    db.execute('INSERT INTO event VALUES (?, ?, ?, ?)', (event_id, kind, body, time.time()))
    return True


def evaluation_position(grant):
    return digest([grant[key] for key in ('plan', 'group', 'arm', 'stage', 'source', 'attempt')])


def require_open_evaluation(db, plan):
    need(not db.execute('SELECT 1 FROM event WHERE id IN (?, ?, ?, ?, ?)',
                        ('study-reveal-'+plan, 'study-results-'+plan, 'qualified-'+plan,
                         'regression-closed-'+plan, 'deployment-sealed-'+plan)).fetchone(), 'evaluation plan already closed')


def require_dispatch(db, plan):
    require_open_evaluation(db, plan)
    need(not db.execute('SELECT 1 FROM event WHERE id=?', ('study-stop-'+plan,)).fetchone(),
         'study dispatch stopped')


def deployment_reserve(db, plan, position, payers, seconds, tokens, until):
    """Count outstanding allocations at their cap until a measured settlement arrives."""
    enrolled = row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                   ('study-'+plan, 'study-preregistered'), 'approved deployment budget')
    budget = decode(enrolled['body'])['training']
    need(until <= budget['until'], 'allocation exceeds deployment cutoff')
    reservations = db.execute(
        "SELECT a.body, b.body AS actual FROM event a LEFT JOIN event b ON b.id='deployment-actual-' || substr(a.id,19) "
        "WHERE a.kind='deployment-charge' AND json_extract(a.body,'$.plan')=?", (plan,))
    spent = {arm: [budget['prior'][arm]['seconds'], budget['prior'][arm]['tokens']] for arm in payers}
    for entry in reservations:
        charge = decode(entry['body'])
        amount = decode(entry['actual']) if entry['actual'] else {}
        seconds_spent = amount.get('seconds')
        tokens_spent = amount.get('tokens')
        for arm in spent.keys() & set(charge['payers']):
            spent[arm][0] += charge['seconds'] if seconds_spent is None else seconds_spent
            spent[arm][1] += max(charge['tokens'], amount.get('known_tokens', 0)) if tokens_spent is None else tokens_spent
    need(spent and all(clock+seconds <= budget['seconds'] and usage+tokens <= budget['tokens']
                        for clock, usage in spent.values()), 'deployment allowance exhausted before dispatch')
    event(db, 'deployment-charge-'+position, 'deployment-charge',
          dict(plan=plan, payers=sorted(spent), seconds=seconds, tokens=tokens))


def deployment_actual(db, position, amount):
    if db.execute('SELECT 1 FROM event WHERE id=?', ('deployment-charge-'+position,)).fetchone():
        event(db, 'deployment-actual-'+position, 'deployment-actual', amount)


def research_available(db, scope, now, seconds, tokens):
    allowance = row(db, 'SELECT * FROM learning_budget WHERE scope=?', (scope,), 'learning allowance')
    return (allowance['expires'] >= now+seconds and allowance['used_attempts'] < allowance['attempts']
            and allowance['used_seconds']+seconds <= allowance['seconds']
            and allowance['used_tokens']+tokens <= allowance['tokens'])


def charge_research(db, scope, seconds, tokens):
    db.execute('UPDATE learning_budget SET used_seconds=used_seconds+?, used_tokens=used_tokens+?, '
               'used_attempts=used_attempts+1 WHERE scope=?', (seconds, tokens, scope))


def bound_evaluation(db, reg, entry, now):
    ref = reg['evaluation']
    record = row(db, 'SELECT * FROM evidence WHERE digest=? AND scope=?', (ref, reg['scope']), 'evaluation grant')
    grant = decode(record['body'])
    need(ref == digest(dict(body=grant, signature=record['signature'])), 'evaluation grant checksum differs')
    position = evaluation_position(grant)
    permit = row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                 ('evaluation-'+position, 'evaluation-authorized'), 'evaluation reservation')
    need(decode(permit['body']) == dict(grant=ref, project=reg['project'], scope=reg['scope']),
         'evaluation reservation differs')
    origin = number(entry.get('origin_epoch'), 'evaluation entry time')
    need(grant['project'] == reg['project'] and grant['profile'] == reg['scope']
         and entry.get('request_sha') == grant['request']
         and permit['created'] <= origin <= now < grant['until'], 'evaluation goal or deadline differs')
    need(entry['deadline_epoch'] is not None and entry['deadline_epoch'] <= min(origin+grant['seconds'], grant['until']),
         'original host deadline exceeds evaluation allowance')
    require_dispatch(db, grant['plan'])
    need(not db.execute('SELECT 1 FROM event WHERE id=?', ('evaluation-run-'+position,)).fetchone(),
         'evaluation position already bound')
    return grant['proposal'], position, grant.get('settings')


def expire_trials(db, scope, now):
    for slot in ('H', 'P'):
        current = head(db, scope, slot)
        if current['trial'] is None:
            continue
        qual = db.execute('SELECT state, expires FROM qualification WHERE scope=? AND proposal=?',
                          (scope, current['trial'])).fetchone()
        if qual is not None and qual['expires'] > now and qual['state'] in ('qualified', 'trial', 'generating'):
            continue
        db.execute('UPDATE head SET trial=NULL WHERE scope=? AND slot=?', (scope, slot))
        db.execute("UPDATE qualification SET state='expired' WHERE scope=? AND proposal=? "
                   "AND state IN ('qualified','trial','generating')", (scope, current['trial']))
        event(db, 'expire-'+scope+'-'+current['trial'], 'trial-expired',
              dict(scope=scope, proposal=current['trial']))


def stage_demo(project, content):
    """Install a hand-authored transport fixture in a calibration profile."""
    binding = configured(project)
    need(binding is not None, 'register a calibration profile first')
    bundle(content, 'H')
    need(bool(content['items']), 'empty demo')
    scope = binding['scope']
    with catalog(binding['id']) as db, write(db):
        need(descriptor(db, scope)['mode'] == 'calibration', 'demo requires a calibration profile')
        ref = put_bundle(db, content)
        parent = seed('H')
        proposal_id = digest({'scope': scope, 'demo': ref})
        db.execute('INSERT OR IGNORE INTO proposal VALUES (?, ?, ?, NULL, ?, NULL, ?)',
                   (proposal_id, 'H', parent, ref, time.time()))
        active = head(db, scope, 'H')
        if active['active'] != proposal_id or active['frozen']:
            db.execute('UPDATE head SET epoch=epoch+1, active=?, trial=NULL, frozen=0 WHERE scope=? AND slot=\'H\'',
                       (proposal_id, scope))
    return proposal_id


def pilot_origin(db, config, scope, entry, now):
    request = entry.get('request_sha')
    if request is None:
        return None
    position = (pilot_position(config, 'delivery', request=request)
                or pilot_position(config, 'trial', request=request))
    if position is None:
        return None
    origin = number(entry.get('origin_epoch'), 'pilot entry time')
    opened = row(db, 'SELECT created FROM event WHERE id=?', ('pilot-'+scope,), 'pilot registration')['created']
    limit = config['pilot']['limits'][position['stage']]
    if (not opened <= origin <= now or entry['deadline_epoch'] is None
            or entry['deadline_epoch'] > origin+limit['seconds']):
        return None
    return position


def verify_pilot_origin(db, config, item):
    binding, scope = item['binding'], item['scope']
    position = binding.get('pilot_position')
    need(position is not None and position == pilot_origin(db, config, scope, binding, item['created']),
         'ticket is outside the pilot plan')
    purpose = 'trial' if position['stage'] == 'trial' else 'active'
    _, tokens = allowance(config, position['stage'], None)
    record = row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                 ('pilot-run-'+scope+'-'+digest(position), 'pilot-bound'), 'pilot binding')
    need(item['role'] == 'executor' and item['purpose'] == purpose and binding['max_tokens'] == tokens
         and item['created'] < item['expires'] <= min(binding['deadline_epoch'], config['pilot']['until'])
         and decode(record['body']) == dict(ticket=item['id'], position=position), 'pilot ticket differs')
    return position


def bind(project, resolve_entry, *, local_deadline=None):
    reg = configured(project)
    if reg is None or local_deadline is not None and time.monotonic() >= local_deadline:
        return None
    scope = reg['scope']
    with catalog(reg['id']) as db:
        config = descriptor(db, scope)
        if any(config['capabilities'][item] != 'supported' for item in ('entry', 'executor')):
            return None
        entry = resolve_entry(config)
        if entry is None:
            return None
        keys = 'project run backend session entry deadline_epoch ledger fresh adapter argv'
        if 'origin_epoch' in entry or 'request_sha' in entry:
            keys += ' origin_epoch request_sha'
        if 'carrier' in entry:
            keys += ' carrier'
        fields(entry, keys, 'entry')
        if (entry['project'] != reg['project'] or config['backend'] != entry['backend']
                or config['adapter'] != entry['adapter'] or config['plugin'] != code_digest()):
            return None
        identity(entry['ledger'], SHA, 'entry ledger')
        text(entry['run'], 'run')
        text(entry['session'], 'native session')
        identity(entry['entry'], SHA, 'entry ID')
        need(isinstance(entry['argv'], list) and all(isinstance(arg, str) for arg in entry['argv']), 'invalid entry argv')
        if 'carrier' in entry:
            carrier = entry['carrier']
            need(isinstance(carrier, dict), 'invalid registered tool result')
            fields(carrier, 'tool_use_id file'+(' tool_name' if 'tool_name' in carrier else ''), 'registered tool result')
            name = carrier.get('tool_name', 'Read')
            need(name in ('Read', 'Glob', 'Grep', 'Write', 'Edit'), 'unsupported policy carrier')
            text(carrier['tool_use_id'], 'native tool ID')
            file = Path(text(carrier['file'], 'registered file', 4096))
            need(not entry['argv'] and entry['adapter'] == 'cc-haha-messages' and file.is_absolute() and file.resolve() == file
                 and (Path(reg['project']) in file.parents or name in ('Glob', 'Grep') and str(file) == reg['project']),
                 'invalid registered tool result scope')
        # The ticket field also serves as an upper bound for evidence. Keep
        # the business deadline absent in the binding for untimed goals.
        expires = 253402300799 if entry['deadline_epoch'] is None else number(entry['deadline_epoch'], 'deadline')
        now = time.time()
        if not entry['fresh'] or expires <= now or local_deadline is not None and time.monotonic() >= local_deadline:
            return None
        with write(db):
            existing = db.execute("SELECT * FROM ticket WHERE role='executor' AND run=?", (entry['run'],)).fetchone()
            if existing:
                # Only redelivery of the original ordinary native return can reuse its frame.
                # Acquisition and actual model consumption are still independently witnessed.
                if ('tool_name' in entry.get('carrier', {}) and existing['session'] == entry['session']
                        and existing['entry'] == entry['entry'] and existing['expires'] > now):
                    pinned = decode(existing['binding'])
                    if (pinned.get('carrier') == entry['carrier'] and pinned['project'] == reg['project']
                            and existing['scope'] in (scope, production_scope(db, config))):
                        frame = decode(existing['frame'])
                        return frame if frame['bundle']['items'] else None
                return None
            pilot = config.get('pilot')
            pilot_use = pilot_event = None
            if pilot is not None and 'evaluation' not in reg:
                if now < pilot['until']:
                    pilot_use = pilot_origin(db, config, scope, entry, now)
                    if pilot_use is not None and source_used(db, pilot_use['source']):
                        pilot_use = None
                if pilot_use is None:
                    live = production_scope(db, config)
                    if live is not None:
                        scope, config, pilot = live, descriptor(db, live), None
                    elif now >= pilot['until']:
                        return None
                else:
                    pilot_event = 'pilot-run-'+scope+'-'+digest(pilot_use)
            elif pilot is not None and now >= pilot['until']:
                return None
            if 'evaluation' not in reg:
                expire_trials(db, scope, now)
            chosen = head(db, scope, 'H')
            proposer = head(db, scope, 'P')
            position = None
            if 'evaluation' in reg:
                proposal, position, settings = bound_evaluation(db, reg, entry, now)
                purpose = 'evaluation'
            else:
                trial = db.execute('SELECT * FROM qualification WHERE scope=? AND proposal=?',
                                   (scope, chosen['trial'])).fetchone()
                eligible = (not chosen['frozen'] and trial is not None and trial['state'] == 'qualified'
                            and trial['expires'] > now
                            and not db.execute("SELECT 1 FROM ticket WHERE scope=? AND purpose='trial' "
                                               "AND json_extract(frame, '$.proposal_id')=?", (scope, chosen['trial'])).fetchone())
                if pilot is not None:
                    eligible = eligible and pilot_use is not None and pilot_use['stage'] == 'trial'
                    if eligible:
                        author = policy(db, chosen['trial'])['author']
                        eligible = author == (proposer['trial'] if pilot_use['arm'] == 'P' else proposer['active'])
                    if pilot_use is not None and pilot_use['stage'] == 'trial' and not eligible:
                        pilot_use = pilot_event = None
                    expires = min(expires, pilot['until'])
                if eligible:
                    expires = min(expires, trial['expires'])
                if chosen['frozen']:
                    proposal = qualified_ancestor(db, scope, 'H', chosen['active'])
                else:
                    proposal = chosen['trial'] if eligible else chosen['active']
                purpose = 'trial' if eligible else 'calibration' if config['mode'] == 'calibration' else 'active'
            plan = policy(db, proposal)
            ticket_id = uuid.uuid4().hex
            frame = dict(ticket=ticket_id, proposal_id=proposal, epoch=chosen['epoch'], bundle=plan['body'])
            binding = dict(entry, project_id=reg['id'], scope=scope,
                           active_h=chosen['active'], active_p=proposer['active'], p_epoch=proposer['epoch'])
            if purpose in ('active', 'calibration'):
                binding['development_check'] = head(db, scope, 'E')['active']
            if purpose == 'trial':
                gate_result = decode(row(db, 'SELECT body FROM evidence WHERE digest=?',
                                         (trial['evidence'],), 'trial qualification result')['body'])
                plan_id = gate_result['plan']
                gate_plan = decode(row(db, 'SELECT body FROM evidence WHERE digest=?',
                                       (plan_id,), 'trial qualification plan')['body'])
                if 'behavior' in gate_plan:
                    binding['behavior_plan'] = plan_id
            if position is not None:
                binding['evaluation'] = reg['evaluation']
                if settings is not None:
                    binding['settings'] = settings
            if pilot_use is not None:
                binding['pilot_position'] = pilot_use
                binding['max_tokens'] = pilot['limits'][pilot_use['stage']]['tokens']
            db.execute('INSERT INTO ticket VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (ticket_id, scope, 'executor', purpose, entry['run'], entry['session'], entry['entry'],
                        encode(binding), encode(frame), expires, 'prepared', now))
            if position is not None:
                event(db, 'evaluation-run-'+position, 'evaluation-bound', dict(ticket=ticket_id, grant=reg['evaluation']))
            if pilot_event is not None:
                event(db, pilot_event, 'pilot-bound', dict(ticket=ticket_id, position=pilot_use))
            if purpose == 'trial':
                db.execute("UPDATE qualification SET state='trial' WHERE scope=? AND proposal=?", (scope, proposal))
            need(local_deadline is None or time.monotonic() < local_deadline, 'policy binding timed out')
    if local_deadline is not None and time.monotonic() >= local_deadline:
        return None
    return frame if frame['bundle']['items'] else None


def status(project):
    reg = configured(project)
    if reg is None:
        return {'enabled': False}
    with catalog(reg['id']) as db:
        def recent_tickets(scope):
            return [dict(item) for item in db.execute(
                'SELECT id, run, role, purpose, phase, expires FROM ticket WHERE scope=? ORDER BY created DESC LIMIT 20',
                (scope,))]

        scope = reg['scope']
        config = descriptor(db, scope)
        live = production_scope(db, config) if 'pilot' in config and 'evaluation' not in reg else None
        metric = db.execute("SELECT * FROM head WHERE scope=? AND slot='E'", (scope,)).fetchone()
        result = dict(enabled=True, **reg, profile=config,
                    heads=[dict(item) | {'bundle': policy(db, item['active'])['body']}
                           for item in (head(db, scope, slot) for slot in ('H', 'P'))],
                    development_check=dict(metric) | {'bundle': policy(db, metric['active'])['body']} if metric else None,
                    learning=[dict(item) for item in db.execute('SELECT * FROM learning_budget WHERE scope=?', (scope,))],
                    tickets=recent_tickets(scope))
        if live is not None:
            result['production'] = dict(scope=live, heads=[dict(head(db, live, slot)) for slot in SLOTS],
                                        tickets=recent_tickets(live))
        return result


def ticket_in_project(db, reg, ticket_id):
    """Read back an authorized ticket without applying a later study's profile."""
    item = ticket(db, ticket_id)
    binding = item['binding']
    need(binding['project'] == reg['project'] and binding.get('project_id') in (None, reg['id']),
         'wrong project or host profile')
    if 'evaluation' in reg or item['purpose'] == 'evaluation':
        need(item['scope'] == reg['scope'] and item['purpose'] == 'evaluation'
             and binding.get('evaluation') == reg.get('evaluation'), 'wrong project or evaluation grant')
    elif item['scope'] != reg['scope']:
        config = descriptor(db, item['scope'])
        need(config['mode'] == 'live' and all(config['witnesses'].values()), 'wrong project or host profile')
    return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    register_args = commands.add_parser('register')
    register_args.add_argument('project')
    register_args.add_argument('profile', type=Path)
    register_args.add_argument('--project-id')
    register_args.add_argument('--pilot', type=Path)
    commands.add_parser('fingerprint').add_argument('profile', type=Path)
    for action in ('status', 'disable', 'demo'):
        command = commands.add_parser(action)
        command.add_argument('project')
        if action == 'demo':
            command.add_argument('bundle', type=Path)
    args = parser.parse_args()
    if args.action == 'register':
        pilot = decode(args.pilot.read_bytes()) if args.pilot is not None else None
        value = register(args.project, decode(args.profile.read_bytes()), args.project_id, pilot=pilot)
    elif args.action == 'fingerprint':
        value = dict(base=digest(base_profile(decode(args.profile.read_bytes()))))
    elif args.action == 'demo':
        value = stage_demo(args.project, decode(args.bundle.read_bytes()))
    elif args.action == 'disable':
        configured(args.project)
        binding_path(args.project).unlink(missing_ok=True)
        value = {'enabled': False}
    else:
        value = status(args.project)
    print(encode(value))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError) as exc:
        print('RSI: ' + str(exc), file=sys.stderr)
        sys.exit(4)
