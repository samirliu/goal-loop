"""Post-delivery learning, trial qualification and rollback for policy bundles."""
import argparse
import importlib.util
import math
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('policy_evidence', HERE/'goal_policy_evidence.py')
evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence)
r = evidence.registry
need = r.need
judge_body = evidence.judge_body
SEARCH_SPEC = importlib.util.spec_from_file_location('policy_gate_search', HERE/'goal_policy_search.py')
search_module = importlib.util.module_from_spec(SEARCH_SPEC)
SEARCH_SPEC.loader.exec_module(search_module)
search = search_module.GateSearch(evidence)
metric_rules = r.metric_rules()
metrics = metric_rules.MetricLearning(evidence)
TRIAL_SECONDS = 7 * 24 * 3600
COST_AXES = {'wall_seconds': (5, .10), 'interventions': (1, 0), 'worker_seconds': (0, .10)}


def project_registry(project, scope=None, *, production=False):
    reg = r.configured(project)
    need(reg is not None, 'project has no policy registration')
    need('evaluation' not in reg, 'evaluation checkout has no production learning authority')
    if production or scope is not None and scope != reg['scope']:
        with r.catalog(reg['id']) as db:
            live = r.production_scope(db, r.descriptor(db, reg['scope']))
        need(live is not None and scope in (None, live), 'policy scope is outside the current registration')
        reg = dict(reg, scope=live)
    return reg


def for_project(db, reg, ticket_id):
    item = r.ticket(db, ticket_id)
    need(item['scope'] == reg['scope'] and item['binding']['project'] == reg['project'],
         'policy ticket belongs to another project or profile')
    return item


def allow_learning(project, seconds, tokens, attempts, expires, *, production=False):
    reg = project_registry(project, production=production)
    for amount in (seconds, tokens, attempts):
        need(type(amount) is int and 0 < amount < 2**31, 'learning allowance must be a positive integer')
    need(r.number(expires, 'learning expiry') > time.time(), 'learning allowance has expired')
    with r.catalog(reg['id']) as db, r.write(db):
        config = r.descriptor(db, reg['scope'])
        pilot = config.get('pilot')
        if pilot is not None:
            stages = [entry['stage'] for entry in pilot['positions'] if entry['stage'] in ('generation', 'search')]
            limits = [pilot['limits'][stage] for stage in stages]
            need(expires <= pilot['until'] and attempts <= len(limits)
                 and seconds <= sum(limit['seconds'] for limit in limits)
                 and tokens <= sum(limit['tokens'] for limit in limits), 'learning allowance exceeds the pilot plan')
        db.execute(
            'INSERT INTO learning_budget(scope, expires, seconds, tokens, attempts) VALUES (?, ?, ?, ?, ?) '
            'ON CONFLICT(scope) DO UPDATE SET seconds=excluded.seconds, tokens=excluded.tokens, '
            'attempts=excluded.attempts, expires=excluded.expires',
            (reg['scope'], expires, seconds, tokens, attempts),
        )
        r.event(db, uuid.uuid4().hex, 'learning-allowance',
                dict(scope=reg['scope'], expires=expires, seconds=seconds, tokens=tokens, attempts=attempts))
        return dict(r.row(db, 'SELECT * FROM learning_budget WHERE scope=?', (reg['scope'],), 'learning allowance'))


def record_feedback(project, packet):
    """Ingest a failed attempt and its eventual goal closure as separate facts."""
    reg = project_registry(project)
    with r.catalog(reg['id']) as db:
        item = r.ticket_in_project(db, reg, packet['body']['ticket'])
        scope = item['scope']
        config = r.descriptor(db, scope)
        body = evidence.feedback_body(packet, config)
        need(item['role'] == 'executor' and item['run'] == body['run'], 'feedback has the wrong business run')
        for key in ('source', 'artifact'):
            r.identity(body[key], r.SHA, key)
        for key in ('check', 'contract', 'input', 'expected', 'actual'):
            r.text(body[key], key, 4096)
        need(body['actual'] != body['expected'], 'the observed behaviour did not fail the check')
        failed, ended = (r.number(body[key], key) for key in ('failed', 'ended'))
        need(item['created'] <= failed <= ended <= time.time() and failed <= item['expires'],
             'feedback is outside the original attempt or goal is not yet closed')
        need(body['closure'] in ('delivered', 'ended'), 'turn end or pause does not end a goal')
        need(type(body['regression']) is bool, 'invalid regression flag')
        with r.write(db):
            prior = db.execute('SELECT id, scope FROM feedback WHERE source=?', (body['source'],)).fetchone()
            if prior is not None:
                need(prior['scope'] == scope and evidence.read(db, prior['id'], scope)['body'] == body,
                     'feedback source already used by a different failed observation')
                return prior['id']
            if 'pilot' in config:
                position = r.verify_pilot_origin(db, config, item)
                need(position['stage'] == 'delivery' and position['source'] == body['source'], 'pilot feedback source differs')
            if config['mode'] == 'live':
                evidence.verify_feedback_settlement(db, config, item, body)
            origin_ticket = item['id'] if 'pilot' in config else None
            need(not r.source_used(db, body['source'], origin_ticket=origin_ticket),
                 'feedback source already used or reserved for evaluation')
            ref = evidence.save(db, packet, scope, item['id'])
            measurement = metric_rules.feedback(r, db, item, body)
            if measurement is not None:
                r.event(db, 'measure-'+ref, 'development-measured',
                        dict(scope=scope, ticket=item['id'], feedback=ref, measurement=measurement))
            db.execute("INSERT INTO exposure VALUES (?, ?, 'development')", (body['source'], scope))
            state = 'await-regression' if body['regression'] else 'queued'
            db.execute('INSERT INTO feedback VALUES (?, ?, ?, ?, ?, ?)',
                       (ref, scope, item['run'], body['source'], ended, state))
            if body['regression']:
                active = r.head(db, scope, 'H')
                if (active['active'] != r.seed('H') and not active['frozen']
                        and active['active'] == item['frame']['proposal_id']
                        and active['epoch'] == item['frame']['epoch']):
                    db.execute("UPDATE head SET frozen=1, epoch=epoch+1 WHERE scope=? AND slot='H'", (scope,))
                    r.event(db, 'freeze-'+ref, 'production-counterexample',
                            dict(scope=scope, proposal=active['active'], feedback=ref, epoch=active['epoch']+1))
                    live = r.production_scope(db, config)
                    if live is not None and live != scope:
                        changed = db.execute("UPDATE head SET frozen=1, epoch=epoch+1 WHERE scope=? AND slot='H' "
                                             'AND active=? AND frozen=0', (live, active['active']))
                        if changed.rowcount:
                            r.event(db, 'deploy-freeze-'+ref, 'production-counterexample',
                                    dict(scope=live, proposal=active['active'], feedback=ref, origin=scope,
                                         epoch=r.head(db, live, 'H')['epoch']))
            # A trusted closure releases the run for scheduling. Native and
            # business result evidence are still collected independently.
            db.execute("UPDATE ticket SET phase='ended' WHERE id=? AND phase='prepared'", (item['id'],))
            return ref


def next_generation(db, scope, config, h, p, trial, now, seconds):
    method = p['trial'] if trial is not None else p['active']
    for job in db.execute("SELECT f.* FROM feedback f JOIN evidence e ON e.digest=f.id "
                          "WHERE f.scope=? AND f.state='queued' ORDER BY json_extract(e.body,'$.regression') DESC, f.observed, f.id",
                          (scope,)):
        observed = evidence.read(db, job['id'], scope)['body']
        origin = r.ticket(db, observed['ticket']) if 'pilot' in config or 'observations' in observed else None
        measurement = metric_rules.feedback(r, db, origin, observed)
        revision = None if trial is not None else evidence.method_revision(
            db, config, job['id'], observed, method, p['epoch'], now)
        targets = ('P', 'H') if revision is not None and p['trial'] is None else ('H',)
        plan = None
        if (trial is None and measurement is not None and measurement['misses']
                and measurement['version'] == r.head(db, scope, 'E')['active']):
            reserved = 'pilot' not in config or dict(origin['binding']['pilot_position'], stage='generation', arm='E',
                                                     attempt=0) in config['pilot']['positions']
            if reserved:
                plan = metrics.available_plan(db, scope, measurement, now+seconds)
                if plan is None:
                    continue
                targets = ('E',)
        for target in targets:
            position = None
            if 'pilot' in config:
                source = origin['binding']['pilot_position']
                position = dict(source, stage='generation', arm=target, attempt=0)
                if position not in config['pilot']['positions']:
                    continue
            parent = p['active'] if target == 'P' else measurement['version'] if target == 'E' else h['active']
            if target == 'P':
                used = db.execute("SELECT 1 FROM ticket WHERE scope=? AND role='proposer' AND purpose='learning' "
                                  "AND json_extract(binding,'$.target')='P' AND json_extract(binding,'$.active_p')=? "
                                  "AND json_extract(binding,'$.p_epoch')=?", (scope, method, p['epoch'])).fetchone()
                if used:
                    continue
            elif target == 'H':
                count = db.execute("SELECT count(*) FROM ticket WHERE scope=? AND role='proposer' AND purpose='learning' "
                                   "AND json_extract(binding,'$.parent')=? AND json_extract(frame,'$.proposal_id')=?",
                                   (scope, parent, method)).fetchone()[0]
                if position is None and count >= 2:
                    db.execute("UPDATE feedback SET state='attempts-exhausted' WHERE id=?", (job['id'],))
                    continue
            return job, observed, target, parent, revision if target == 'P' else None, position, measurement, plan
    return None


def reserve(project, *, managed=None):
    """Reserve and charge the next authorised background proposal before dispatch."""
    reg = project_registry(project, managed['registration']['scope'] if managed is not None else None)
    need(managed is None or reg == managed['registration'], 'background registration changed')
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        need(all(config['capabilities'][item] == 'supported'
                 for item in ('proposer', 'wire', 'raw_output', 'terminal', 'usage')),
             'this profile lacks verified proposal or accounting capabilities')
        need(config['mode'] == 'calibration' or all(config['witnesses'].values()), 'independent witnesses required')
        need(config['plugin'] == r.code_digest(), 'policy build changed')
        pilot = config.get('pilot')
        if pilot is not None and 'generation' not in pilot['limits']:
            return None
        seconds, tokens = r.allowance(config, 'generation', (120, 6000))
        with r.write(db):
            now = time.time()
            r.expire_trials(db, scope, now)
            if pilot is not None and now+seconds > pilot['until']:
                return None
            if not r.research_available(db, scope, now, seconds, tokens):
                return None
            busy = db.execute("SELECT 1 FROM ticket WHERE expires>? AND phase IN ('prepared','sending') "
                              "AND json_extract(binding,'$.project')=? LIMIT 1", (now, reg['project'])).fetchone()
            if busy:
                return None
            h, p = (r.head(db, scope, slot) for slot in ('H', 'P'))
            if h['frozen'] or p['frozen']:
                return None
            trial = db.execute("SELECT * FROM qualification WHERE scope=? AND proposal=? "
                               "AND state='qualified' AND expires>?", (scope, p['trial'], now)).fetchone()
            if p['trial'] is not None and trial is None:
                return None
            method = p['trial'] if trial is not None else p['active']
            scheduled = next_generation(db, scope, config, h, p, trial, now, seconds)
            if scheduled is None:
                return None
            job, observed, target, parent, revision, position, measurement, plan = scheduled
            body = r.policy(db, method)['body']
            feedback = {key: observed[key] for key in evidence.FAILURE_FACTS}
            previous = evidence.metric_context(revision[1] if revision else None, observed, measurement, target)
            prompt_version = {'H': evidence.EXECUTOR_PROMPT_VERSION, 'P': evidence.PROPOSAL_PROMPT_VERSION,
                              'E': evidence.METRIC_PROMPT_VERSION}[target]
            prompt = evidence.proposal_prompt(db, parent, target, feedback, previous, version=prompt_version)
            ticket_id = uuid.uuid4().hex
            scope_frame = dict(ticket=ticket_id, proposal_id=method, epoch=p['epoch'], bundle=body)
            binding = dict(project=reg['project'], scope=scope, active_h=h['active'], h_epoch=h['epoch'],
                           active_p=p['active'], p_epoch=p['epoch'], feedback=job['id'], trial_method=trial is not None,
                           parent=parent, target=target, prompt=prompt, prompt_version=prompt_version,
                           max_tokens=tokens)
            if target == 'E':
                binding['max_output_tokens'] = evidence.host.proposal_output_allowance(tokens, target)
            if revision is not None:
                binding['revision'] = revision[0]
            if position is not None:
                binding['pilot_position'] = position
            if measurement is not None:
                binding['metric'] = measurement
            if plan is not None:
                binding['metric_plan'] = plan
            if managed is not None:
                binding['service'] = managed['service']
            expiry = now+seconds
            if trial is not None and trial['expires'] < expiry:
                return None
            session = str(uuid.uuid4())
            db.execute('INSERT INTO ticket VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (ticket_id, scope, 'proposer', 'learning', ticket_id, session, job['id'], r.encode(binding),
                        r.encode(scope_frame), expiry, 'sending', now))
            r.charge_research(db, scope, seconds, tokens)
            db.execute("UPDATE feedback SET state='assigned' WHERE id=?", (job['id'],))
            if trial is not None:
                db.execute("UPDATE qualification SET state='generating' WHERE scope=? AND proposal=?", (scope, method))
            r.event(db, 'send-'+ticket_id, 'proposal-sending',
                    dict(ticket=ticket_id, feedback=job['id'], frame=scope_frame, binding=binding, expires=expiry))
            if plan is not None:
                r.event(db, 'metric-assigned-'+plan, 'metric-assigned', dict(scope=scope, ticket=ticket_id))
            if managed is not None:
                r.event(db, 'auto-'+ticket_id, 'background-dispatch',
                        dict(scope=scope, ticket=ticket_id, service=managed['service'], feedback=job['id']))
            allocation = dict(ticket=ticket_id, session=session, frame=scope_frame, prompt=prompt,
                              cutoff=expiry, profile=scope, model=config['model'], maximum_tokens=tokens, target=target)
            if 'max_output_tokens' in binding:
                allocation['max_output_tokens'] = binding['max_output_tokens']
            return allocation


def finish(project, ticket_id, packet):
    reg = project_registry(project, packet['body'].get('profile'))
    with r.catalog(reg['id']) as db:
        item = for_project(db, reg, ticket_id)
        need(item['role'] == 'proposer', 'expected proposer ticket')
        config = r.descriptor(db, item['scope'])
        report = evidence.analyze(item, config, packet)
        if item['purpose'] in ('gate-search', 'study-search'):
            return search.finish(db, item, packet, report)
        binding = item['binding']
        error, parsed = None, None
        try:
            parsed = evidence.parse_proposal_reply(db, item, report)
            if 'pilot' in config or any(key in binding for key in ('revision', 'service', 'metric')):
                evidence.verify_learning_source(db, item, config)
        except (ValueError, TypeError, KeyError) as exc:
            error = str(exc)
        with r.write(db):
            proof = evidence.save(db, packet, item['scope'], item['id'])
            event_id = 'proposal-'+ticket_id
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if prior:
                outcome = r.decode(prior['body'])
                need(outcome['evidence'] == proof, 'conflicting proposal replay')
                return outcome
            need(item['phase'] == 'sending', 'proposal was not allocated')
            h = r.head(db, item['scope'], 'H')
            if not evidence.current(db, item) or h['epoch'] != binding['h_epoch'] or h['frozen']:
                error = 'proposal dependency withdrawn or changed'
            if error is None and db.execute('SELECT 1 FROM bundle WHERE digest=?',
                                            (r.digest(parsed['bundle']),)).fetchone():
                error = 'proposal repeats disclosed policy content'
            outcome = dict(evidence=proof, proposal=None, error=error, tokens=report['tokens'])
            if error is None:
                outcome['proposal'] = evidence.save_proposal(db, item, parsed, proof)
            elif binding['trial_method']:
                db.execute("UPDATE qualification SET state='rejected' WHERE scope=? AND proposal=?",
                           (item['scope'], item['frame']['proposal_id']))
                db.execute("UPDATE head SET trial=NULL WHERE scope=? AND slot='P' AND trial=?",
                           (item['scope'], item['frame']['proposal_id']))
            r.event(db, event_id, 'proposal-finished', outcome)
            db.execute("UPDATE feedback SET state='processed' WHERE id=?", (binding['feedback'],))
            db.execute("UPDATE ticket SET phase='settled' WHERE id=?", (item['id'],))
            return outcome


def require_pilot_pair(config, stage, source, roles):
    pair = [r.pilot_position(config, stage, source=source, group=source, arm=arm, attempt=0) for arm in roles]
    need(all(pair) and pair[0]['request'] == pair[1]['request'], 'pair is outside the pilot plan')


def metric_receipt(project, packet):
    reg = project_registry(project, packet['body'].get('profile'))
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, reg['scope'])
        operation = metrics.enroll if packet['body']['kind'] == 'metric-plan' else metrics.qualify
        return operation(db, config, packet)


def register_gate(project, packet):
    reg = project_registry(project, packet['body'].get('profile'))
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        body = packet.get('body')
        meta = isinstance(body, dict) and 'groups' in body
        keys = 'proposal parent protocol sources groups reference' if meta else 'proposal parent protocol sources'
        if isinstance(body, dict) and 'cost' in body:
            keys += ' cost'
        if isinstance(body, dict) and 'behavior' in body:
            keys += ' behavior shadow'
        plan = judge_body(packet, config, 'gate-plan', keys)
        r.identity(plan['protocol'], r.SHA, 'frozen gate protocol')
        sources = plan['sources']
        pilot = config.get('pilot')
        groups = 2 if pilot is not None else 8
        need(isinstance(sources, list) and len(sources) == groups, f'expected {groups} independent qualification groups')
        for source in sources:
            r.identity(source, r.SHA, 'qualification source')
        need(len(set(sources)) == len(sources), 'reused qualification source')
        item = r.policy(db, plan['proposal'])
        need(item['slot'] in ('H', 'P'), 'expected an execution or method candidate')
        need((not meta or item['slot'] == 'P') and (item['slot'] == 'H' or meta or config['mode'] == 'calibration'),
             'live proposer gates require development, validation and held-out sources')
        if 'cost' in plan:
            rule = r.fields(plan['cost'], 'primary', 'cost qualification')
            need(item['slot'] == 'H' and isinstance(rule['primary'], str) and rule['primary'] in COST_AXES,
                 'cost qualification requires an executor candidate and a registered primary metric')
        if 'behavior' in plan:
            checks = r.fields(plan['behavior'], 'trigger action gain control', 'trial behavior')
            need(item['slot'] == 'H' and len(set(checks.values())) == len(checks),
                 'a behavior trial needs four distinct executor checks')
            for key in checks.values():
                r.identity(key, r.SHA, 'frozen behavior check')
        source_roles = search.source_roles(plan) if meta else dict.fromkeys(sources, 'gate')
        need(item['evidence'] is not None, 'qualification has no proposal evidence')
        origin = evidence.trace_lineage(db, item['id'])
        if 'behavior' in plan:
            # The judge compares instructions on a read-only replay of the
            # original loss. Only the parent's historical ticket was dispatched.
            shadow = r.fields(plan['shadow'], 'feedback parent_output candidate_output', 'shadow observation')
            proposal_ticket = r.ticket(db, origin[0]['ticket'])
            source = proposal_ticket['binding']['feedback']
            loss = evidence.read(db, source, scope)['body']
            prior = r.ticket(db, loss['ticket'])
            need(shadow['feedback'] == source and loss['run'] == prior['run']
                 and prior['frame']['proposal_id'] == plan['parent'], 'shadow observation differs from the parent run')
            for key in ('parent_output', 'candidate_output'):
                r.text(shadow[key], key, 4096)
            need(shadow['parent_output'].strip() != shadow['candidate_output'].strip(),
                 'shadow observation has no difference on the original facts')
        need(all(step['kind'] != 'qualification-draft' for step in origin), 'isolated search cannot qualify a production policy')
        need(config['mode'] == 'calibration' or all(step['kind'] in ('seed', 'proposed') for step in origin),
             'live qualification requires live proposal provenance')
        with r.write(db):
            plan_id = evidence.save(db, packet, scope, None)
            if db.execute('SELECT 1 FROM qualification_plan WHERE id=?', (plan_id,)).fetchone():
                return plan_id
            if pilot is not None:
                need(time.time() < pilot['until'], 'pilot plan expired')
                if meta:
                    for group in plan['groups']:
                        search.require_pilot_group(config, group, ('parent', 'candidate'), (group['test'],),
                                                   ('parent', 'candidate'))
                    archive = [row['bundle'] for row in db.execute(
                        "SELECT DISTINCT bundle FROM proposal WHERE slot='H' ORDER BY bundle")]
                    r.event(db, 'pilot-archive-'+plan_id, 'pilot-gate-archive', dict(bundles=archive))
                else:
                    for source in sources:
                        require_pilot_pair(config, 'gate', source, ('parent', 'candidate'))
            current = r.head(db, scope, item['slot'])
            need(plan['parent'] == current['active'] and item['parent'] == current['active'] and not current['frozen'],
                 'qualification parent differs')
            if meta:
                current_h = r.head(db, scope, 'H')
                need(plan['reference'] == current_h['active'] and not current_h['frozen'], 'proposer gate must pin the current H')
            for source, stage in source_roles.items():
                need(not r.source_used(db, source), 'qualification source already used')
                db.execute('INSERT INTO exposure VALUES (?, ?, ?)', (source, plan_id, stage))
            db.execute("INSERT INTO qualification_plan VALUES (?, ?, ?, ?, ?, 'open')",
                       (plan_id, scope, item['id'], plan_id, time.time()))
            return plan_id


def gate_grant(db, config, grant):
    if db.execute('SELECT 1 FROM event WHERE id=?', ('regression-'+grant['plan'],)).fetchone():
        regression_grant(db, config, grant)
        return
    plan = r.row(db, 'SELECT * FROM qualification_plan WHERE id=? AND scope=? AND state=?',
                 (grant['plan'], grant['profile'], 'open'), 'open qualification plan')
    body = evidence.read(db, plan['evidence'], grant['profile'])['body']
    item = r.policy(db, plan['proposal'])
    if item['slot'] == 'P':
        search.stage_grant(db, grant)
        return
    need(item['slot'] == 'H' and grant['stage'] == 'gate' and grant['group'] == grant['source']
         and grant['source'] in body['sources'] and grant['attempt'] == 0,
         'evaluation position is outside the executor qualification plan')
    seconds, tokens = r.allowance(config, 'gate', (360, 18_000))
    need(grant['arm'] in ('parent', 'candidate') and grant['seconds'] <= seconds and grant['tokens'] <= tokens,
         'qualification arm or allowance differs')
    expected = body['parent'] if grant['arm'] == 'parent' else item['id']
    need(grant['proposal'] == expected, 'qualification grant selected the wrong policy')


def authorize_gate(project, packet):
    return evidence.authorize_evaluation(project_registry(project, packet['body'].get('profile')), packet, gate_grant)


def seal_search(project, packet):
    return search.seal(project_registry(project, packet['body'].get('profile')), packet)


def h_comparison(db, scope, plan, source, base, changed, tickets, opened, base_role='parent'):
    config = r.descriptor(db, scope)
    stage = 'monitor' if base_role == 'baseline' and 'pilot' in config else 'gate'
    seconds, tokens = r.allowance(config, stage, (360, 18_000))
    runs = []
    for role, proposal, ticket_id in ((base_role, base, tickets[0]), ('candidate', changed, tickets[1])):
        run = evidence.verify_evaluation(db, scope, ticket_id)
        grant = run['grant']
        need(grant['plan'] == plan and grant['stage'] == stage and grant['group'] == source
             and grant['source'] == source and grant['arm'] == role and grant['attempt'] == 0
             and grant['proposal'] == proposal and grant['seconds'] <= seconds and grant['tokens'] <= tokens,
             'comparison receipt belongs to another position')
        need(run['issued'] >= opened and run['passed'] is not None, 'comparison evidence incomplete')
        runs.append(run)
    parent, candidate = runs
    need(all(parent['grant'][key] == candidate['grant'][key] for key in ('request', 'seconds', 'tokens')),
         'comparison arms differ in goal or allowance')
    need(parent['grant']['project'] != candidate['grant']['project'] and parent['session'] != candidate['session']
         and not set(parent['attempt_ids']).intersection(candidate['attempt_ids']), 'comparison executions are not independent')
    return parent, candidate


def qualification_rows(db, scope, plan, expect, pairs, calibration):
    need(isinstance(pairs, list) and len(pairs) == len(expect['sources']), 'missing paired outcomes')
    seen, receipts, upstream, checkouts, sessions = set(), set(), set(), set(), set()
    for pair in pairs:
        source = pair.get('source')
        need(source in expect['sources'] and source not in seen, 'unexpected or duplicate qualification group')
        seen.add(source)
        if not isinstance(pair.get('parent'), str):
            need(calibration and not {'groups', 'cost'}.intersection(expect), 'qualification requires isolated evaluation tickets')
            r.fields(pair, 'source parent candidate critical', 'qualification group')
            maximum = 360 if r.policy(db, plan['proposal'])['slot'] == 'H' else 1200
            for role in ('parent', 'candidate'):
                run = r.fields(pair[role], 'receipt passed finished seconds tokens human_seconds', 'qualification fixture')
                stamp = r.identity(run['receipt'], r.SHA, 'qualification wire and grader receipt')
                need(stamp not in receipts and type(run['passed']) is bool, 'duplicate or missing receipt')
                receipts.add(stamp)
                need(plan['created'] <= r.number(run['finished'], 'qualification finish') <= time.time()
                     and r.number(run['seconds'], 'qualification seconds') <= maximum
                     and r.number(run['tokens'], 'qualification tokens') <= maximum*50,
                     'qualification pre-registration, budget or timing differs')
                r.number(run['human_seconds'], 'human seconds')
            need(type(pair['critical']) is bool, 'invalid regression judgement')
            yield pair['parent'], pair['candidate'], pair['critical']
            continue
        r.fields(pair, 'source parent candidate', 'qualification group')
        if 'groups' in expect:
            parent, candidate = search.pair(db, scope, plan['id'], pair)
        else:
            parent, candidate = h_comparison(db, scope, plan['id'], source, expect['parent'], plan['proposal'],
                                             (pair['parent'], pair['candidate']), plan['created'])
        for run in (parent, candidate):
            ref, grant = run['ticket'], run['grant']
            need(ref not in receipts, 'qualification ticket reused')
            receipts.add(ref)
            ids = set(run['attempt_ids'])
            locations = run.get('checkout_ids', [grant['project']])
            conversations = run.get('session_ids', [run['session']])
            need(not upstream.intersection(ids) and not checkouts.intersection(locations)
                 and not sessions.intersection(conversations) and len(set(conversations)) == len(conversations),
                 'qualification executions are not independent')
            upstream.update(ids)
            checkouts.update(locations)
            sessions.update(conversations)
        yield parent, candidate, parent['critical'] or candidate['critical']


def cost_qualification(primary, pairs, pilot):
    def measures(run):
        cost = run['delivery_cost']
        return dict(wall_seconds=run['seconds'], worker_seconds=cost['worker_seconds'],
                    interventions=cost['interventions'])

    deltas, effective, critical, secondary_losses, receipts = [], [], False, set(), set()
    quality_equal = True
    for parent, candidate, regression in pairs:
        critical |= regression
        quality_equal &= bool(parent['passed'] and candidate['passed'])
        settings = parent['grant'].get('settings')
        need(settings is not None and settings == candidate['grant'].get('settings'), 'cost-gate runtime settings differ or are missing')
        need(parent.get('delivery_cost') is not None and candidate.get('delivery_cost') is not None,
             'cost qualification requires signed cost receipts for both arms')
        for run in (parent, candidate):
            receipt = run['delivery_cost']['receipt']
            need(receipt not in receipts, 'cost receipt reused')
            receipts.add(receipt)
        left, right = measures(parent), measures(candidate)
        for axis, (floor, fraction) in COST_AXES.items():
            actual = left[axis]-right[axis]
            threshold = max(floor, fraction*max(left[axis], right[axis]))
            sign = (1 if actual > 0 else -1) if actual and abs(actual) >= threshold else 0
            if axis == primary:
                deltas.append(actual)
                effective.append((sign, actual-threshold))
            elif sign < 0:
                secondary_losses.add(axis)
    wins, losses = (sum(sign == value for sign, _ in effective) for value in (1, -1))
    count = wins+losses
    p = sum(math.comb(count, i) for i in range(wins, count+1))/2**count
    median_margin = median(margin for _, margin in effective)
    passed = quality_equal and not critical and not secondary_losses and (
        wins == len(pairs) if pilot else median_margin >= 0 and p <= .05)
    return dict(primary=primary, wins=wins, losses=losses, ties=len(pairs)-count,
                median_saving=median(deltas), median_margin=median_margin, sign_p=p,
                secondary_losses=sorted(secondary_losses), both_qualified=quality_equal, passed=passed)


def qualify(project, packet):
    reg = project_registry(project, packet['body'].get('profile'))
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        pilot = config.get('pilot')
        result = judge_body(packet, config, 'gate-result', 'plan pairs')
        plan = r.row(db, 'SELECT * FROM qualification_plan WHERE id=? AND scope=?',
                     (result['plan'], scope), 'sealed gate plan')
        event_id = 'qualified-'+plan['id']
        ref = r.digest(packet)
        prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
        if prior:
            outcome = r.decode(prior['body'])
            need(ref == outcome['evidence'], 'conflicting qualification replay')
            return outcome
        expect = evidence.read(db, plan['evidence'], scope)['body']
        wins = losses = 0
        critical = False
        pairs = list(qualification_rows(db, scope, plan, expect, result['pairs'], config['mode'] == 'calibration'))
        for parent, candidate, regression in pairs:
            wins += candidate['passed'] and not parent['passed']
            losses += parent['passed'] and not candidate['passed']
            critical |= regression
        cost = cost_qualification(expect['cost']['primary'], pairs, pilot is not None) if 'cost' in expect else None
        with r.write(db):
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if prior:
                outcome = r.decode(prior['body'])
                need(ref == outcome['evidence'], 'conflicting qualification replay')
                return outcome
            item = r.policy(db, plan['proposal'])
            current = r.head(db, scope, item['slot'])
            now = time.time()
            expires = now+TRIAL_SECONDS
            if pilot is not None:
                need(now < pilot['until'], 'pilot plan expired')
                expires = min(expires, pilot['until'])
            qualified = cost['passed'] if cost is not None else wins >= (1 if pilot is not None else 2) and not losses and not critical
            passed = qualified and not current['frozen'] and current['active'] == item['parent']
            if 'groups' in expect:
                current_h = r.head(db, scope, 'H')
                passed &= current_h['active'] == expect['reference'] and not current_h['frozen']
            evidence.save(db, packet, scope, None)
            if passed:
                need(current['trial'] is None, 'another candidate already awaits trial')
                db.execute('INSERT INTO qualification VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (scope, item['id'], item['parent'], expect['protocol'], ref,
                            expires, 'qualified'))
                db.execute('UPDATE head SET trial=? WHERE scope=? AND slot=?', (item['id'], scope, item['slot']))
            elif item['slot'] == 'H' and item['author'] is not None and r.head(db, scope, 'P')['trial'] == item['author']:
                rejected = db.execute("UPDATE qualification SET state='rejected' WHERE scope=? AND proposal=? "
                                      "AND state='generating'", (scope, item['author']))
                if rejected.rowcount:
                    db.execute("UPDATE head SET trial=NULL WHERE scope=? AND slot='P'", (scope,))
            outcome = dict(proposal=item['id'], passed=bool(passed), wins=wins, losses=losses, critical=critical, evidence=ref)
            if cost is not None:
                outcome['cost'] = cost
            r.event(db, event_id, 'gate-result', outcome)
            db.execute("UPDATE qualification_plan SET state='closed' WHERE id=?", (plan['id'],))
            return outcome


def record_trial_effect(project, packet):
    """Accept an independent effect supplement without replacing the business settlement."""
    reg = project_registry(project, packet['body'].get('profile'))
    with r.catalog(reg['id']) as db, r.write(db):
        trial = for_project(db, reg, packet['body']['ticket'])
        config = r.descriptor(db, trial['scope'])
        body = evidence.trial_effect(packet, config, trial)
        plan = evidence.read(db, body['plan'], trial['scope'])['body']
        need(set(body['behavior_checks']) <= set(plan['behavior'].values()), 'trial effect check is not in the plan')
        ref = evidence.save(db, packet, trial['scope'], trial['id'])
        settled = db.execute('SELECT 1 FROM settlement WHERE ticket=?', (trial['id'],)).fetchone()
    result = dict(evidence=ref)
    if settled:
        result['adoption'] = activate(project, trial['id'])
    return result


def behavior_trial(db, trial, qualification, verified, config):
    plan_id = trial['binding']['behavior_plan']
    scope = trial['scope']
    result = evidence.read(db, qualification['evidence'], scope)['body']
    plan = evidence.read(db, plan_id, scope)['body']
    need(result['plan'] == plan_id and plan['proposal'] == trial['frame']['proposal_id']
         and plan['parent'] == trial['binding']['active_h'], 'trial behavior qualification changed')
    business = verified['business']
    if business is not None and business['critical']:
        return 'critical-regression'
    if verified['outcome'] is False:
        return 'delivery-failed'
    if verified['outcome'] is not True or not verified['complete_evidence'] or business is None:
        return 'pending'
    observed = dict(business.get('behavior_checks', {}))
    supplements = db.execute("SELECT digest FROM evidence WHERE ticket=? AND json_extract(body, '$.kind')='trial-effect'",
                             (trial['id'],)).fetchall()
    for row in supplements:
        body = evidence.trial_effect(evidence.read(db, row['digest'], scope), config, trial)
        if body['artifact'] != business['artifact']:
            continue
        for key, value in body['behavior_checks'].items():
            if key in observed and observed[key] is not value:
                return 'conflicting'
            observed[key] = value
    trigger, action, gain, control = (observed.get(plan['behavior'][key]) for key in ('trigger', 'action', 'gain', 'control'))
    if control is False or trigger is False and action is True:
        return 'control-regression'
    if trigger is False and action is False and control is True:
        return 'not-triggered'
    if trigger is True and action is False:
        return 'not-executed'
    if trigger is True and action is True and gain is False:
        return 'no-gain'
    return 'proved' if all(value is True for value in (trigger, action, gain, control)) else 'pending'


def activate(project, ticket_id):
    reg = project_registry(project)
    with r.catalog(reg['id']) as db:
        item = r.ticket(db, ticket_id)
        need(item['binding']['project'] == reg['project'], 'policy ticket belongs to another project or profile')
    reg = project_registry(project, item['scope'])
    verified = evidence.verify_delivery(reg['id'], ticket_id)
    with r.catalog(reg['id']) as db, r.write(db):
        trial = for_project(db, reg, ticket_id)
        need(trial['role'] == 'executor' and trial['purpose'] == 'trial', 'expected approved trial ticket')
        existing = db.execute('SELECT body FROM event WHERE id=?', ('activate-'+ticket_id,)).fetchone()
        if existing:
            return r.decode(existing['body'])
        scope = trial['scope']
        h, p = (r.head(db, scope, slot) for slot in ('H', 'P'))
        item = r.policy(db, trial['frame']['proposal_id'])
        qual = r.row(db, 'SELECT * FROM qualification WHERE scope=? AND proposal=?',
                     (scope, item['id']), 'trial qualification')
        proof = r.row(db, 'SELECT ticket FROM evidence WHERE digest=?', (item['evidence'],), 'proposal evidence')
        creator = r.ticket(db, proof['ticket'])
        method = creator['frame']['proposal_id']
        need(item['author'] == method, 'unverified trial author')
        passed = bool(verified['outcome'] and verified['complete_evidence'] and verified['policy_current']
                      and evidence.current(db, trial) and h['trial'] == item['id'] and h['active'] == item['parent']
                      and qual['state'] == 'trial' and qual['expires'] > time.time())
        joint = creator['scope'] == scope and creator['binding']['trial_method']
        config = r.descriptor(db, scope)
        if 'pilot' in config:
            position = r.verify_pilot_origin(db, config, trial)
            need(position['arm'] == ('P' if joint else 'H'), 'pilot trial method differs')
            passed &= time.time() < config['pilot']['until']
        if joint:
            row = db.execute('SELECT * FROM qualification WHERE scope=? AND proposal=?', (scope, method)).fetchone()
            passed &= bool(p['trial'] == method and p['active'] == creator['binding']['active_p'] and not p['frozen']
                           and row and row['state'] == 'generating' and row['expires'] > time.time())
        behavior = None
        if trial['binding'].get('behavior_plan'):
            behavior = behavior_trial(db, trial, qual, verified, config)
            live = (evidence.current(db, trial) and h['trial'] == item['id'] and h['active'] == item['parent']
                    and qual['state'] == 'trial' and qual['expires'] > time.time()
                    and ('pilot' not in config or time.time() < config['pilot']['until']))
            if behavior in ('pending', 'conflicting') and live:
                return dict(scope=scope, ticket=ticket_id, adopted=False, behavior=behavior)
            if not live:
                behavior = 'unproved' if qual['expires'] <= time.time() else 'stale'
            passed &= live and behavior == 'proved'
        if h['trial'] == item['id']:
            db.execute('UPDATE head SET trial=NULL WHERE scope=? AND slot=\'H\'', (scope,))
        if joint and p['trial'] == method:
            db.execute('UPDATE head SET trial=NULL WHERE scope=? AND slot=\'P\'', (scope,))
        for slot, prop in [('H', item['id'])] + ([('P', method)] if joint else []):
            db.execute('UPDATE qualification SET state=? WHERE scope=? AND proposal=?',
                       ('adopted' if passed else 'rejected', scope, prop))
            if passed:
                db.execute('UPDATE head SET active=?, epoch=epoch+1 WHERE scope=? AND slot=?', (prop, scope, slot))
        outcome = dict(scope=scope, ticket=ticket_id, H=item['id'] if passed else None, P=method if passed and joint else None,
                       adopted=passed, summary=dict(outcome=verified['outcome'], artifact=verified['business']['artifact']
                                                    if verified['business'] else None, tokens=verified['tokens']))
        if behavior is not None:
            outcome['behavior'] = behavior
        event_id = 'activate-'+ticket_id
        r.event(db, event_id, 'activate', outcome)
        if passed and 'pilot' in config:
            versions = {'H': item['id']}
            if joint:
                versions['P'] = method
            r.deploy_adoption(db, config, event_id, versions, outcome['summary'])
        return outcome


def regression_case(db, scope, slot, feedback):
    current = r.head(db, scope, slot)
    case = r.row(db, 'SELECT * FROM feedback WHERE id=? AND scope=?', (feedback, scope), 'verified regression')
    need(case['state'] == 'await-regression', 'regression must be reserved for counterexample verification')
    source = evidence.read(db, case['id'], scope)['body']
    source_ticket = r.ticket(db, source['ticket'])
    used = source_ticket['frame']['proposal_id'] if slot == 'H' else source_ticket['binding']['active_p']
    need(source_ticket['purpose'] != 'evaluation' and used == current['active'], 'the failed delivery did not use this proposal')
    need(current['active'] != r.seed(slot), 'there is no earlier policy')
    return current, r.qualified_ancestor(db, scope, slot, current['active'])


def register_regression(project, packet):
    reg = project_registry(project, packet['body'].get('profile'))
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        body = judge_body(packet, config, 'regression-plan', 'feedback source')
        source = r.identity(body['source'], r.SHA, 'new monitoring source')
        with r.write(db):
            plan_id = evidence.save(db, packet, scope, None)
            if db.execute('SELECT 1 FROM event WHERE id=?', ('regression-'+plan_id,)).fetchone():
                return plan_id
            if 'pilot' in config:
                need(time.time() < config['pilot']['until'], 'pilot plan expired')
                require_pilot_pair(config, 'monitor', source, ('baseline', 'candidate'))
            current, ancestor = regression_case(db, scope, 'H', body['feedback'])
            need(current['frozen'], 'production policy is not frozen')
            need(not r.source_used(db, source), 'monitoring source already used')
            db.execute("INSERT INTO exposure VALUES (?, ?, 'gate')", (source, plan_id))
            r.event(db, 'regression-'+plan_id, 'regression-preregistered',
                    dict(scope=scope, source=source, feedback=body['feedback'], candidate=current['active'],
                         baseline=ancestor, epoch=current['epoch']))
            return plan_id


def regression_plan(db, scope, plan):
    record = r.row(db, 'SELECT created, body FROM event WHERE id=? AND kind=?',
                   ('regression-'+plan, 'regression-preregistered'), 'sealed regression plan')
    body = r.decode(record['body'])
    need(body['scope'] == scope, 'regression belongs to another profile')
    return body, record['created']


def regression_grant(db, config, grant):
    plan, _ = regression_plan(db, grant['profile'], grant['plan'])
    current, ancestor = regression_case(db, grant['profile'], 'H', plan['feedback'])
    need(current['frozen'] and current['active'] == plan['candidate'] and current['epoch'] == plan['epoch']
         and ancestor == plan['baseline'], 'regression plan is stale')
    stage = 'monitor' if 'pilot' in config else 'gate'
    seconds, tokens = r.allowance(config, stage, (360, 18_000))
    need(grant['arm'] in ('baseline', 'candidate') and grant['stage'] == stage and grant['attempt'] == 0
         and grant['source'] == grant['group'] == plan['source'] and grant['proposal'] == plan[grant['arm']]
         and grant['seconds'] <= seconds and grant['tokens'] <= tokens, 'position is outside the monitoring pair')


def rollback(project, packet):
    """Accept a paired production counterexample and restore a qualified ancestor."""
    reg = project_registry(project, packet['body'].get('profile'))
    scope = reg['scope']
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, scope)
        with_tickets = isinstance(packet.get('body'), dict) and 'plan' in packet['body']
        need(with_tickets or config['mode'] == 'calibration', 'live withdrawal requires a verified monitoring pair')
        keys = 'plan baseline candidate' if with_tickets else 'baseline_passed candidate_passed'
        body = judge_body(packet, config, 'withdraw', 'slot proposal epoch feedback reason '+keys)
        slot = body['slot']
        need(slot in ('H', 'P') and type(body['epoch']) is int, 'invalid withdrawal slot or epoch')
        r.text(body['reason'], 'withdrawal reason', 2048)
        ref = r.digest(packet)
        prior = db.execute('SELECT body FROM event WHERE id=?', ('withdraw-'+ref,)).fetchone()
        if prior:
            return r.decode(prior['body'])
        if with_tickets:
            plan, opened = regression_plan(db, scope, body['plan'])
            need(slot == 'H' and plan['feedback'] == body['feedback'] and plan['candidate'] == body['proposal']
                 and plan['epoch'] == body['epoch'], 'withdrawal does not match monitoring plan')
            baseline, candidate = h_comparison(db, scope, body['plan'], plan['source'], plan['baseline'],
                                               plan['candidate'], (body['baseline'], body['candidate']), opened, 'baseline')
            need(baseline['passed'] and not candidate['passed'], 'monitoring did not confirm a regression')
        else:
            need(body['baseline_passed'] is True and body['candidate_passed'] is False,
                 'withdrawal requires a paired verified regression')
        with r.write(db):
            prior = db.execute('SELECT body FROM event WHERE id=?', ('withdraw-'+ref,)).fetchone()
            if prior:
                return r.decode(prior['body'])
            current, ancestor = regression_case(db, scope, slot, body['feedback'])
            need(body['proposal'] == current['active'] and body['epoch'] == current['epoch'], 'withdrawal epoch differs')
            if with_tickets:
                need(current['frozen'] and ancestor == plan['baseline'], 'monitoring baseline is no longer qualified')
                r.event(db, 'regression-closed-'+body['plan'], 'regression-confirmed', dict(evidence=ref))
            evidence.save(db, packet, scope, None)
            db.execute('UPDATE head SET active=?, epoch=epoch+1, trial=NULL, frozen=0 WHERE scope=? AND slot=?',
                       (ancestor, scope, slot))
            db.execute("UPDATE qualification SET state='withdrawn' WHERE scope=? AND proposal=?",
                       (scope, current['active']))
            db.execute("UPDATE feedback SET state='queued' WHERE id=?", (body['feedback'],))
            outcome = dict(scope=scope, slot=slot, from_proposal=current['active'], restored=ancestor,
                           feedback=body['feedback'], epoch=current['epoch']+1, evidence=ref)
            r.event(db, 'withdraw-'+ref, 'withdraw', outcome)
            live = r.production_scope(db, config)
            if live is not None and live != scope:
                projected = r.head(db, live, slot)
                if projected['active'] == current['active'] and projected['frozen']:
                    restored = r.qualified_ancestor(db, live, slot, projected['active'])
                    db.execute('UPDATE head SET active=?, epoch=epoch+1, trial=NULL, frozen=0 WHERE scope=? AND slot=?',
                               (restored, live, slot))
                    r.event(db, 'deploy-withdraw-'+ref, 'withdraw',
                            dict(scope=live, slot=slot, from_proposal=projected['active'], restored=restored,
                                 epoch=projected['epoch']+1, origin='withdraw-'+ref))
            return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    with_evidence = ('feedback', 'plan', 'grant', 'qualify', 'search-seal', 'regression-plan', 'rollback', 'finish',
                     'metric', 'trial-effect')
    for action in (*with_evidence, 'reserve', 'activate', 'allow'):
        command = commands.add_parser(action)
        command.add_argument('project')
        if action in ('finish', 'activate'):
            command.add_argument('ticket')
        if action in with_evidence:
            command.add_argument('evidence', type=Path)
        if action == 'allow':
            command.add_argument('--production', action='store_true')
            command.add_argument('--seconds', type=int, required=True)
            command.add_argument('--tokens', type=int, required=True)
            command.add_argument('--attempts', type=int, required=True)
            command.add_argument('--until', type=float, required=True)
    args = parser.parse_args()
    actions = {'feedback': record_feedback, 'plan': register_gate, 'grant': authorize_gate, 'qualify': qualify, 'search-seal': seal_search,
               'regression-plan': register_regression, 'rollback': rollback, 'finish': finish, 'reserve': reserve,
               'metric': metric_receipt, 'trial-effect': record_trial_effect,
               'activate': activate, 'allow': allow_learning}
    call = [args.project]
    if hasattr(args, 'ticket'):
        call.append(args.ticket)
    if hasattr(args, 'evidence'):
        call.append(r.decode(args.evidence.read_bytes()))
    if args.action == 'allow':
        result = allow_learning(args.project, args.seconds, args.tokens, args.attempts, args.until,
                                production=args.production)
    else:
        result = actions[args.action](*call)
    print(r.encode(result))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print('RSI LEARNING: ' + str(exc), file=sys.stderr)
        sys.exit(4)
