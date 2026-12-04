"""Paired preparation and evidence for frozen delivery-study policies."""
import time


PLAN_FIELDS = 'group feedback validation rounds tests method settings until prior human_seconds'
SELECTION_LIMITS = (180, 9000)
PROBE_LIMITS = (360, 18000)


class DeploymentStudy:
    def __init__(self, runs):
        self.runs = runs
        self.learning, self.r, self.evidence, self.need = runs.learning, runs.r, runs.evidence, runs.need
        self.search = self.learning.search

    def roles(self, plan):
        return ('C', 'D') if plan['method'] else ('C',)

    def record(self, db, scope, plan_id):
        r, need = self.r, self.need
        r.identity(plan_id, r.SHA, 'deployment plan')
        stored = r.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                       ('study-'+plan_id, 'study-preregistered'), 'preregistered deployment')
        seal = r.decode(stored['body'])
        plan = self.evidence.read(db, plan_id, scope)['body']
        need(seal['profile'] == scope and plan['kind'] == 'deployment-plan' and 'training' in seal,
             'expected a paired deployment plan for this profile')
        return plan, seal['training'], stored['created']

    def sources(self, plan, development):
        r, need = self.r, self.need
        need(isinstance(plan['validation'], list) and len(plan['validation']) == 2, 'expected two validation cases')
        need(isinstance(plan['rounds'], list) and len(plan['rounds']) == 2, 'expected two independent qualification rounds')
        need(isinstance(plan['tests'], list) and 1 <= len(plan['tests']) <= 600, 'missing frozen delivery targets')
        source_map = {development: 'development'}
        values = [(source, 'selection') for source in plan['validation']]
        for round in plan['rounds']:
            r.fields(round, 'gates trial', 'deployment qualification round')
            need(isinstance(round['gates'], list) and len(round['gates']) == 8, 'expected eight paired qualification sources')
            values.extend((source, 'gate') for source in round['gates'])
            values.append((round['trial'], 'trial'))
        values.extend((source, 'sealed') for source in plan['tests'])
        for source, stage in values:
            r.identity(source, r.SHA, 'deployment source')
            need(source not in source_map, 'deployment sources overlap')
            source_map[source] = stage
        del source_map[development]
        return source_map

    def feedback(self, db, scope, config, ref):
        r, evidence = self.r, self.evidence
        row = r.row(db, 'SELECT run, source FROM feedback WHERE id=? AND scope=?',
                    (ref, scope), 'recorded deployment feedback')
        report = evidence.feedback_body(evidence.read(db, ref, scope), config)
        ticket = r.ticket(db, report['ticket'])
        self.need(ticket['scope'] == scope and report['source'] == row['source'] and report['run'] == row['run']
                  and ticket['purpose'] != 'evaluation', 'expected feedback from a settled business delivery')
        settlement, _, _ = evidence.verify_settlement(db, ticket, config)
        self.need(settlement['complete_evidence'] and settlement['status'] is not None
                  and settlement['business'] is not None, 'development delivery is not verified')
        return report, settlement['evidence']['host']

    def register(self, project, packet):
        r, evidence, need = self.r, self.evidence, self.need
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            config = r.descriptor(db, scope)
            plan = evidence.judge_body(packet, config, 'deployment-plan', PLAN_FIELDS)
            plan_id = r.digest(packet)
            if db.execute('SELECT 1 FROM event WHERE id=?', ('study-'+plan_id,)).fetchone():
                self.record(db, scope, plan_id)
                return plan_id
            for key in ('group', 'feedback', 'settings'):
                r.identity(plan[key], r.SHA, key)
            until = r.number(plan['until'], 'deployment cutoff')
            human_seconds = r.number(plan['human_seconds'], 'per-arm deployment human allowance')
            need(time.time() < until, 'deployment plan already expired')
            feedback, host = self.feedback(db, scope, config, plan['feedback'])
            sources = self.sources(plan, feedback['source'])
            prior = r.fields(plan['prior'], 'C D', 'earlier learning receipts')
            previous = {}
            for arm, refs in prior.items():
                need(isinstance(refs, list) and len(set(refs)) == len(refs), 'duplicate or missing earlier receipts')
                previous[arm] = sorted(set(refs) | {host})
            if plan['method']:
                method = r.policy(db, r.identity(plan['method'], r.SHA, 'frozen P2'))
                need(method['slot'] == 'P', 'deployment method must be a proposer')
                if config['mode'] != 'calibration':
                    need(method['id'] != r.seed('P') and method['parent'] is not None,
                         'expected a second-generation proposer')
                    p1 = r.policy(db, method['parent'])
                    need(p1['parent'] == r.seed('P') and method['author'] == p1['id'] and db.execute(
                        "SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'", (scope, plan['method'])).fetchone(),
                         'deployment method lacks an adopted P1 to P2 lineage')
                    need(self.runs.historical_receipts(db, scope, plan['method']) <= set(previous['D']),
                         'earlier D spend omitted the P2 lineage')
            costs = {arm: self.runs.historical_cost(db, scope, refs) for arm, refs in previous.items()}
            seconds, tokens = len(plan['tests'])*360, len(plan['tests'])*18000
            need(all(cost['seconds'] <= seconds and cost['tokens'] <= tokens and cost['human_seconds'] <= human_seconds
                     for cost in costs.values()),
                 'earlier research already exceeds deployment allowance')
            training = dict(seconds=seconds, tokens=tokens, human_seconds=human_seconds, prior=costs, receipts=previous, until=until)
            with r.write(db):
                if db.execute('SELECT 1 FROM event WHERE id=?', ('study-'+plan_id,)).fetchone():
                    return plan_id
                for source, stage in sources.items():
                    need(not r.source_used(db, source), 'deployment source was already exposed')
                    db.execute('INSERT INTO exposure VALUES (?, ?, ?)', (source, plan_id, stage))
                evidence.save(db, packet, scope, None)
                r.event(db, 'study-'+plan_id, 'study-preregistered', dict(profile=scope, plan=plan_id, training=training))
        return plan_id

    def open(self, project, packet):
        r, evidence, need = self.r, self.evidence, self.need
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            config = r.descriptor(db, scope)
            command = evidence.judge_body(packet, config, 'study-search-open', 'plan group development decoy')
            plan_id = command['plan']
            plan, _, _ = self.record(db, scope, plan_id)
            need(command['group'] == plan['group'] and command['decoy'] is None, 'C and D require the same development source')
            declared = r.fields(command['development'], 'packet category signature', 'classified deployment feedback')
            source = evidence.judge_body(declared['packet'], config, 'search-feedback',
                                         'plan group source check contract input expected actual')
            original, _ = self.feedback(db, scope, config, plan['feedback'])
            need((source['plan'], source['group']) == (plan_id, plan['group']) and all(
                source[key] == original[key] for key in ('source', 'check', 'contract', 'input', 'expected', 'actual')),
                 'deployment feedback differs from the settled development case')
            with r.write(db):
                r.require_dispatch(db, plan_id)
                need(time.time() < plan['until'], 'deployment plan already expired')
                proof = evidence.save(db, packet, scope, None)
                ref = evidence.save(db, declared['packet'], scope, None)
                opened = dict(plan=plan_id, group=plan['group'], scope=scope, feedback={'development': ref},
                              reference=r.seed('H'), validation=plan['validation'], evidence=proof)
                r.event(db, 'study-search-open-'+r.digest((plan_id, plan['group'])), 'study-search-opened', opened)
            return opened

    def ranked(self, db, scope, plan_id, plan):
        r = self.r
        setup, _ = self.evidence.study_search_setup(db, scope, plan_id, plan['group'])
        group = {'id': plan['group'], 'validation': plan['validation']}
        selections = {}
        self.need(setup['reference'] == r.seed('H'), 'deployment must start from H0')
        for arm in self.roles(plan):
            ranked, base, ledger = self.search.ranked_choices(db, scope, plan_id, group, arm, setup['reference'],
                                                           SELECTION_LIMITS, plan['settings'])
            selections[arm] = dict(candidates=[item['proposal'] for item in ranked], base=base, ledger=ledger)
        return selections

    def freeze(self, project, packet):
        r, evidence = self.r, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            command = evidence.judge_body(packet, r.descriptor(db, scope), 'deployment-freeze', 'plan')
            plan_id = command['plan']
            plan, _, _ = self.record(db, scope, plan_id)
            frozen = self.ranked(db, scope, plan_id, plan)
            with r.write(db):
                r.require_dispatch(db, plan_id)
                value = dict(evidence=evidence.save(db, packet, scope, None), arms=frozen)
                r.event(db, 'deployment-ranked-'+plan_id, 'deployment-ranked', value)
            return value

    def saved_event(self, db, identity):
        saved = db.execute('SELECT body FROM event WHERE id=?', (identity,)).fetchone()
        return self.r.decode(saved['body']) if saved else None

    def gate_id(self, plan, arm, index):
        return 'deployment-gate-'+self.r.digest((plan, arm, index))

    def position(self, plan, group, arm, stage, source, attempt):
        return self.r.evaluation_position(dict(plan=plan, group=group, arm=arm, stage=stage, source=source, attempt=attempt))

    def trial_status(self, db, scope, plan_id, plan, arm, index, candidate, verify):
        r = self.r
        position = self.position(plan_id, plan['group'], arm, 'test', plan['rounds'][index]['trial'], index)
        row = db.execute("SELECT s.ticket, s.report FROM event e JOIN settlement s ON s.ticket=json_extract(e.body,'$.ticket') "
                         "WHERE e.id=?", ('evaluation-run-'+position,)).fetchone()
        if row is None:
            return 'pending', None
        if verify:
            observed = self.evidence.verify_evaluation(db, scope, row['ticket'])
            grant = observed['grant']
            self.need(self.r.evaluation_position(grant) == position and grant['proposal'] == candidate
                      and grant.get('settings') == plan['settings'] and (grant['seconds'], grant['tokens']) == PROBE_LIMITS,
                      'deployment trial differs from the passed candidate')
            result = observed['passed']
        else:
            report = r.decode(row['report'])
            result = report['outcome'] if report['complete_evidence'] and report['tokens'] <= PROBE_LIMITS[1] else None
        return ('unknown' if result is None else 'pass' if result else 'fail'), row['ticket']

    def progress(self, db, scope, plan_id, plan, ranked, arm, verify=False):
        if arm not in self.roles(plan):
            return dict(state='method-unavailable', index=None, proposal=self.r.seed('H'))
        for index, proposal in enumerate(ranked['arms'][arm]['candidates']):
            gate = self.saved_event(db, self.gate_id(plan_id, arm, index))
            pending = dict(index=index, proposal=proposal)
            if gate is None:
                return dict(pending, state='gate')
            if verify:
                stored = self.evidence.read(db, gate['evidence'], scope)
                config = self.r.descriptor(db, scope)
                body = self.evidence.judge_body(stored, config, 'deployment-gate-result', 'plan arm attempt')
                self.need((body['plan'], body['arm'], body['attempt']) == (plan_id, arm, index)
                          and dict(self.gate_verdict(db, scope, plan_id, plan, arm, index, proposal), evidence=gate['evidence']) == gate,
                          'deployment qualification does not match its signed receipts')
            if gate['passed']:
                status, receipt = self.trial_status(db, scope, plan_id, plan, arm, index, proposal, verify)
                if status != 'fail':
                    return dict(pending, state={'pending': 'trial', 'unknown': 'unknown', 'pass': 'trained'}[status], ticket=receipt)
        return dict(state='no-eligible-candidate', index=None, proposal=self.r.seed('H'))

    def grant(self, db, config, grant):
        r, need = self.r, self.need
        scope, plan_id, arm, index = (grant[key] for key in ('profile', 'plan', 'arm', 'attempt'))
        plan, _, _ = self.record(db, scope, plan_id)
        need(grant['group'] == plan['group'] and grant.get('settings') == plan['settings'], 'deployment assignment differs')
        if config['mode'] == 'live' and plan['method'] is not None:
            need(db.execute("SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'",
                            (scope, plan['method'])).fetchone(), 'registered P2 is no longer eligible')
        ranked = self.saved_event(db, 'deployment-ranked-'+plan_id)
        stage, source = grant['stage'], grant['source']
        roles = self.roles(plan)
        if stage == 'selection':
            need(ranked is None and arm in roles and source in plan['validation'], 'deployment selection is closed or mismatched')
            pins = {role: self.search.proposals(db, scope, plan_id, plan['group'], role, r.seed('H'), verify=False)[0]
                    for role in roles}
            proposal = pins[arm].get(index)
            limits, payers = SELECTION_LIMITS, [arm]
        else:
            need(ranked is not None and index < 2, 'deployment qualification requires a frozen selection')
            states = {role: self.progress(db, scope, plan_id, plan, ranked, role) for role in roles}
            need(all(value['index'] is None or value['index'] >= index or value['state'] == 'trained' for value in states.values()),
                 'another arm has not resolved the earlier qualification round')
            if stage == 'gate':
                eligible = [role for role, state in states.items() if state['state'] == 'gate' and state['index'] == index]
                need(source in plan['rounds'][index]['gates'] and eligible and (arm == 'reference' or arm in eligible),
                     'deployment qualification position differs from the ranked candidates')
                proposal = r.seed('H') if arm == 'reference' else states[arm]['proposal']
                # A shared baseline counts once physically and against each paired arm's allowance.
                payers = eligible if arm == 'reference' else [arm]
            else:
                need(stage == 'test' and arm in states and states[arm]['state'] == 'trial' and states[arm]['index'] == index
                     and source == plan['rounds'][index]['trial'], 'deployment trial requires a passed gate for this candidate')
                proposal, payers = states[arm]['proposal'], [arm]
            limits = PROBE_LIMITS
        need(grant['proposal'] == proposal and (grant['seconds'], grant['tokens']) == limits,
             'deployment policy or per-position allowance differs')
        for other in self.runs.reservations(db, scope, plan_id):
            if other['grant']['source'] == source:
                need(other['grant']['request'] == grant['request'], 'paired deployment inputs must match')
        need(grant['until'] <= time.time()+limits[0], 'deployment dispatch window exceeds its cap')
        r.deployment_reserve(db, plan_id, r.evaluation_position(grant), payers, *limits, grant['until'])

    def gate_verdict(self, db, scope, plan_id, plan, arm, index, candidate):
        need = self.need
        pairs, wins, losses, critical = [], 0, 0, False
        for source in plan['rounds'][index]['gates']:
            base = self.search.verify_position(db, scope, plan_id, plan['group'], 'reference', 'gate', source, index)
            changed = self.search.verify_position(db, scope, plan_id, plan['group'], arm, 'gate', source, index)
            need(base['grant']['proposal'] == self.r.seed('H') and changed['grant']['proposal'] == candidate
                 and base['grant']['request'] == changed['grant']['request'] and base['session'] != changed['session'],
                 'paired deployment gate position or input differs')
            need(all(run['grant'].get('settings') == plan['settings'] and (run['grant']['seconds'], run['grant']['tokens']) == PROBE_LIMITS
                     for run in (base, changed)), 'deployment gate settings or allowance differ')
            wins += changed['passed'] and not base['passed']
            losses += base['passed'] and not changed['passed']
            critical |= base['critical'] or changed['critical']
            pairs.append(dict(source=source, baseline=base['ticket'], candidate=changed['ticket']))
        return dict(proposal=candidate, passed=wins >= 2 and losses == 0 and not critical,
                    wins=wins, losses=losses, critical=critical, pairs=pairs)

    def qualify(self, project, packet):
        r, evidence, need = self.r, self.evidence, self.need
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            command = evidence.judge_body(packet, r.descriptor(db, scope), 'deployment-gate-result', 'plan arm attempt')
            plan_id, arm, index = (command[key] for key in ('plan', 'arm', 'attempt'))
            plan, _, _ = self.record(db, scope, plan_id)
            event_id = self.gate_id(plan_id, arm, index)
            prior = self.saved_event(db, event_id)
            if prior:
                need(prior['evidence'] == r.digest(packet), 'conflicting deployment gate replay')
                return prior
            ranked = self.saved_event(db, 'deployment-ranked-'+plan_id)
            need(ranked is not None and arm in self.roles(plan), 'deployment gate needs a frozen candidate')
            state = self.progress(db, scope, plan_id, plan, ranked, arm)
            need(state['state'] == 'gate' and type(index) is int and state['index'] == index, 'gate is not for the next candidate')
            result = self.gate_verdict(db, scope, plan_id, plan, arm, index, state['proposal'])
            with r.write(db):
                r.require_open_evaluation(db, plan_id)
                result['evidence'] = evidence.save(db, packet, scope, None)
                r.event(db, event_id, 'deployment-gate-result', result)
            return result

    def charges(self, db, plan_id):
        rows = db.execute("SELECT a.id, a.body, b.body AS measured FROM event a "
                          "LEFT JOIN event b ON b.id='deployment-actual-' || substr(a.id,19) "
                          "WHERE a.kind='deployment-charge' AND json_extract(a.body,'$.plan')=? ORDER BY a.id", (plan_id,))
        return [dict(position=row['id'].removeprefix('deployment-charge-'), reserved=self.r.decode(row['body']),
                     actual=self.r.decode(row['measured']) if row['measured'] else None) for row in rows]

    def summarize(self, db, scope, plan_id, plan, budget, charges, at):
        r, evidence, need = self.r, self.evidence, self.need
        config = r.descriptor(db, scope)
        stopped = self.saved_event(db, 'study-stop-'+plan_id)
        ranked = self.saved_event(db, 'deployment-ranked-'+plan_id)
        if ranked:
            opening = evidence.judge_body(evidence.read(db, ranked['evidence'], scope), config, 'deployment-freeze', 'plan')
            need(opening['plan'] == plan_id and self.ranked(db, scope, plan_id, plan) == ranked['arms'],
                 'frozen deployment selection differs')
        need(ranked is not None or stopped or at >= plan['until'], 'complete validation or reach the deployment cutoff')
        states, refs = {}, {arm: set(budget['receipts'][arm]) for arm in ('C', 'D')}
        for arm in ('C', 'D'):
            if ranked is not None:
                state = self.progress(db, scope, plan_id, plan, ranked, arm, verify=True)
            else:
                state = dict(state='gate' if arm in self.roles(plan) else 'method-unavailable', index=None, proposal=r.seed('H'))
            if state['state'] in ('gate', 'trial', 'unknown'):
                need(stopped or at >= plan['until'], 'complete both deployment qualification and trial paths before sealing')
                state = dict(state, state='stopped' if stopped else 'cutoff', proposal=r.seed('H'), next=state['state'])
            states[arm] = state
        unknown = []
        for row in charges:
            actual = row['actual']
            if actual is None or actual['tokens'] is None or actual['seconds'] is None:
                unknown.append(row)
                continue
            for arm in row['reserved']['payers']:
                refs[arm].add(actual['evidence'])
        costs, delivery = {}, {}
        for arm, receipts in refs.items():
            listed = sorted(receipts)
            cost = self.runs.historical_cost(db, scope, listed)
            costs[arm] = cost
            delivery[arm] = dict(proposal=states[arm]['proposal'], seconds=cost['seconds'], tokens=cost['tokens'], evidence=listed)
        costs['physical_total'] = self.runs.historical_cost(db, scope, sorted(refs['C'] | refs['D']))
        within = all(costs[arm][key] <= budget[key] for arm in ('C', 'D') for key in ('seconds', 'tokens', 'human_seconds'))
        return dict(arms=states, deployment=delivery, costs=costs, stop=stopped, unresolved=unknown,
                    dispatch=r.digest(charges), complete=within and not (unknown or stopped), calibration=config['mode'] == 'calibration')

    def seal(self, project, packet):
        r, evidence, need = self.r, self.evidence, self.need
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            command = evidence.judge_body(packet, r.descriptor(db, scope), 'deployment-seal', 'plan')
            plan_id = command['plan']
            plan, budget, _ = self.record(db, scope, plan_id)
            event_id = 'deployment-sealed-'+plan_id
            prior = self.saved_event(db, event_id)
            if prior:
                need(prior['evidence'] == r.digest(packet), 'conflicting deployment seal')
                return prior
            at = time.time()
            charges = self.charges(db, plan_id)
            outcome = self.summarize(db, scope, plan_id, plan, budget, charges, at)
            with r.write(db):
                r.require_open_evaluation(db, plan_id)
                need(charges == self.charges(db, plan_id) and outcome['stop'] == self.saved_event(db, 'study-stop-'+plan_id),
                     'deployment evidence changed before sealing')
                result = dict(outcome, evidence=evidence.save(db, packet, scope, None), at=at)
                r.event(db, event_id, 'deployment-certified', result)
            return result

    def certification(self, db, scope, plan_id):
        r, evidence, need = self.r, self.evidence, self.need
        plan, budget, started = self.record(db, scope, plan_id)
        enrolled = r.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                         ('deployment-sealed-'+plan_id, 'deployment-certified'), 'sealed paired deployment')
        cert = r.decode(enrolled['body'])
        command = evidence.judge_body(evidence.read(db, cert['evidence'], scope), r.descriptor(db, scope), 'deployment-seal', 'plan')
        need(command['plan'] == plan_id and started <= cert['at'] <= enrolled['created'], 'invalid deployment training chronology')
        replay = self.summarize(db, scope, plan_id, plan, budget, self.charges(db, plan_id), cert['at'])
        need(cert == dict(replay, evidence=cert['evidence'], at=cert['at']), 'certified deployment differs from receipts')
        return plan, cert
