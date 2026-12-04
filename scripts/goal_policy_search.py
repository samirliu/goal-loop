"""Isolated searches for proposer qualification and preregistered studies."""
import time
import uuid


class GateSearch:
    def __init__(self, evidence):
        self.evidence = evidence
        self.r = evidence.registry
        self.need = self.r.need

    def source_roles(self, plan):
        r, need = self.r, self.need
        groups = plan['groups']
        need(isinstance(groups, list) and len(groups) == len(plan['sources']), 'missing proposer gate groups')
        ids, roles = [], {}
        for group in groups:
            r.fields(group, 'id development validation test', 'proposer gate group')
            ids.append(r.identity(group['id'], r.SHA, 'proposer gate group identity'))
            validation = group['validation']
            need(isinstance(validation, list) and len(validation) == 2, 'expected two validation sources')
            staged = [(group['development'], 'development'), (group['test'], 'sealed')]
            staged.extend((source, 'selection') for source in validation)
            for source, stage in staged:
                r.identity(source, r.SHA, 'independent proposer gate source')
                need(source not in roles, 'proposer gate sources overlap')
                roles[source] = stage
        need(ids == plan['sources'] and not set(ids).intersection(roles), 'proposer gate groups differ from plan')
        return roles

    def require_pilot_group(self, config, group, arms, tests, test_arms):
        stages = [('search', group['development'], arms, (0, 1))]
        stages.extend(('selection', source, arms, (0, 1, 2)) for source in group['validation'])
        stages.extend(('test', source, test_arms, (0,)) for source in tests)
        for stage, source, roles, attempts in stages:
            positions = [self.r.pilot_position(config, stage, group=group['id'], source=source, arm=role, attempt=attempt)
                         for role in roles for attempt in attempts]
            self.need(all(positions) and len({position['request'] for position in positions}) == 1,
                      'proposer group is outside the pilot plan')

    def context(self, db, scope, plan_id, group_id):
        r, need = self.r, self.need
        r.identity(plan_id, r.SHA, 'proposer gate plan')
        row = r.row(db, 'SELECT * FROM qualification_plan WHERE id=? AND scope=?',
                    (plan_id, scope), 'proposer gate plan')
        plan = self.evidence.read(db, row['evidence'], scope)['body']
        need('groups' in plan and r.policy(db, row['proposal'])['slot'] == 'P', 'expected a proposer gate')
        group = next((entry for entry in plan['groups'] if entry['id'] == group_id), None)
        need(group is not None, 'unknown proposer gate group')
        return row, plan, group

    def position(self, plan, group, arm, attempt):
        return self.r.digest((plan, group, arm, attempt))

    def assignment(self, db, scope, plan_id, group_id, arm):
        r, need, evidence = self.r, self.need, self.evidence
        if db.execute('SELECT 1 FROM event WHERE id=?', ('study-'+plan_id,)).fetchone():
            plan, group, _ = evidence.study_search_record(db, scope, plan_id, group_id)
            setup, _ = evidence.study_search_setup(db, scope, plan_id, group_id)
            need(arm in evidence.study_search_arms(plan['mode'], group['batch']), 'invalid proposer study arm')
            role = 'decoy' if arm == 'Q' else 'development'
            assignment = dict(purpose='study-search', reference=setup['reference'], source=group[role], feedback=setup['feedback'][role],
                              author=plan['methods']['P2' if arm == 'Q' else arm], seconds=120, tokens=6000,
                              settings=plan['settings'])
            if plan['mode'] == 'deployment-training':
                assignment['deployment'] = plan['until']
            if plan['mode'] == evidence.PILOT_PARENT_PAIR:
                assignment['pilot_parent'] = plan['methods']['P1']
                assignment['evaluation_only'] = arm == 'P2'
            return assignment
        enrolled, plan, group = self.context(db, scope, plan_id, group_id)
        need(arm in ('parent', 'candidate'), 'invalid proposer gate arm')
        author = plan['parent'] if arm == 'parent' else enrolled['proposal']
        return dict(purpose='gate-search', reference=plan['reference'], source=group['development'], feedback=None,
                    author=author, parent=plan['parent'], seconds=60, tokens=3000)

    def valid_dependencies(self, db, scope, assignment, h, p, config):
        if h['frozen'] or p['frozen']:
            return False
        if assignment['purpose'] == 'gate-search':
            return h['active'] == assignment['reference'] and p['active'] == assignment['parent']
        if 'pilot_parent' in assignment and p['active'] != assignment['pilot_parent']:
            return False
        if config['mode'] == 'calibration':
            return True
        for slot, key in (('H', 'reference'), ('P', 'author')):
            if slot == 'P' and assignment.get('evaluation_only'):
                continue
            ref = assignment[key]
            if ref != self.r.seed(slot) and not db.execute("SELECT 1 FROM qualification WHERE scope=? AND proposal=? "
                                                            "AND state='adopted'", (scope, ref)).fetchone():
                return False
        return True

    def reserve(self, reg, packet, arm, attempt):
        r, need, evidence = self.r, self.need, self.evidence
        need(type(attempt) is int and attempt in (0, 1), 'invalid proposer position')
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            config = r.descriptor(db, scope)
            body = evidence.judge_body(packet, config, 'search-feedback',
                                      'plan group source check contract input expected actual')
            fields = {key: r.text(body[key], key, 4096) for key in ('check', 'contract', 'input', 'expected', 'actual')}
            need(fields['expected'] != fields['actual'], 'proposer gate expected a demonstrated failure')
            need(config['plugin'] == r.code_digest() and all(config['capabilities'][key] == 'supported'
                 for key in ('proposer', 'wire', 'raw_output', 'terminal', 'usage')), 'proposer gate capabilities differ')
            need(config['mode'] == 'calibration' or all(config['witnesses'].values()), 'independent witnesses required')
            with r.write(db):
                r.require_dispatch(db, body['plan'])
                assignment = self.assignment(db, scope, body['plan'], body['group'], arm)
                need(body['source'] == assignment['source'] and assignment['feedback'] in (None, r.digest(packet)),
                     'feedback belongs to another group or arm')
                seconds, tokens = r.allowance(config, 'search', (assignment['seconds'], assignment['tokens']))
                pilot = config.get('pilot')
                frozen = None
                if pilot is not None:
                    frozen = r.pilot_position(config, 'search', group=body['group'], arm=arm, attempt=attempt,
                                              source=body['source'], request=r.digest(fields))
                    need(frozen is not None, 'search feedback or position is outside the pilot plan')
                pos = self.position(body['plan'], body['group'], arm, attempt)
                if db.execute('SELECT 1 FROM event WHERE id=?', ('search-attempt-'+pos,)).fetchone():
                    return None
                if attempt:
                    earlier = self.position(body['plan'], body['group'], arm, 0)
                    need(db.execute("SELECT e.id FROM event e JOIN ticket t ON t.id=json_extract(e.body,'$.ticket') "
                                    "WHERE e.id=? AND t.phase='settled'", ('search-attempt-'+earlier,)).fetchone(),
                         'earlier proposal is not settled')
                now = time.time()
                if pilot is not None and now+seconds > pilot['until']:
                    return None
                h, p = (r.head(db, scope, slot) for slot in ('H', 'P'))
                need(self.valid_dependencies(db, scope, assignment, h, p, config), 'proposer search dependencies changed')
                busy = db.execute("SELECT 1 FROM ticket WHERE scope=? AND expires>? "
                                  "AND phase IN ('prepared','sending')", (scope, now)).fetchone()
                if busy or not r.research_available(db, scope, now, seconds, tokens):
                    return None
                proof = evidence.save(db, packet, scope, None)
                if assignment['purpose'] == 'gate-search':
                    event = 'search-feedback-'+r.digest((body['plan'], body['group']))
                    r.event(db, event, 'search-feedback', dict(evidence=proof))
                author, reference = assignment['author'], assignment['reference']
                prompt_version = evidence.EXECUTOR_PROMPT_VERSION
                prompt = evidence.proposal_prompt(db, reference, 'H', fields, version=prompt_version)
                ticket, session = uuid.uuid4().hex, str(uuid.uuid4())
                expiry = now+seconds
                if 'deployment' in assignment:
                    r.deployment_reserve(db, body['plan'], pos, [arm], seconds, tokens, expiry)
                frame = dict(ticket=ticket, proposal_id=author, epoch=p['epoch'], bundle=r.policy(db, author)['body'])
                binding = dict(project=reg['project'], scope=scope, plan=body['plan'], group=body['group'], arm=arm,
                               attempt=attempt, feedback=proof, parent=reference, target='H',
                               prompt=prompt, prompt_version=prompt_version, max_tokens=tokens,
                               h_epoch=h['epoch'], p_epoch=p['epoch'])
                if 'settings' in assignment:
                    binding['settings'] = assignment['settings']
                if frozen is not None:
                    binding['pilot_position'] = frozen
                    r.event(db, 'pilot-search-'+scope+'-'+r.digest(frozen), 'pilot-search', dict(ticket=ticket))
                db.execute('INSERT INTO ticket VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           (ticket, scope, 'proposer', assignment['purpose'], ticket, session, pos, r.encode(binding),
                            r.encode(frame), expiry, 'sending', now))
                r.charge_research(db, scope, seconds, tokens)
                r.event(db, 'search-attempt-'+pos, 'search-sending', dict(ticket=ticket, binding=binding))
        return dict(ticket=ticket, session=session, frame=frame, prompt=prompt, cutoff=expiry,
                    profile=scope, model=config['model'], maximum_tokens=tokens)

    def finish(self, db, item, packet, report):
        r, need, evidence = self.r, self.need, self.evidence
        binding, scope = item['binding'], item['scope']
        candidate, error = None, None
        try:
            candidate = evidence.parse_proposal_reply(db, item, report)
        except (ValueError, TypeError, KeyError) as exc:
            error = str(exc)
        with r.write(db):
            ref = evidence.save(db, packet, scope, item['id'])
            event_id = 'proposal-'+item['id']
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if prior:
                outcome = r.decode(prior['body'])
                need(outcome['evidence'] == ref, 'conflicting proposal replay')
                return outcome
            r.require_open_evaluation(db, binding['plan'])
            need(item['phase'] == 'sending', 'proposal was not allocated')
            assignment = self.assignment(db, scope, binding['plan'], binding['group'], binding['arm'])
            config = r.descriptor(db, scope)
            need(assignment['purpose'] == item['purpose'], 'proposer search purpose differs')
            h, p = (r.head(db, scope, slot) for slot in ('H', 'P'))
            current_epochs = (h['epoch'], p['epoch']) == (binding['h_epoch'], binding['p_epoch'])
            if (not self.valid_dependencies(db, scope, assignment, h, p, config)
                    or (item['purpose'] == 'gate-search' or 'pilot_parent' in assignment) and not current_epochs):
                error = 'proposer search dependencies withdrew or changed'
            outcome = dict(evidence=ref, proposal=None, error=error, tokens=report['tokens'])
            if error is None:
                outcome['proposal'] = evidence.save_proposal(db, item, candidate, ref)
            r.event(db, event_id, 'proposal-finished', outcome)
            db.execute("UPDATE ticket SET phase='settled' WHERE id=?", (item['id'],))
            if item['purpose'] == 'study-search':
                terminal = packet['body']['terminal']
                evidence.observe_study_stop(db, binding['plan'], item, report, ref, binding['max_tokens'],
                                            terminal['observed'] if terminal else None)
                if 'deployment' in assignment:
                    evidence.deployment_spend(db, item['entry'], item, report, terminal, ref)
        return outcome

    def proposals(self, db, scope, plan, group, arm, reference, verify=True):
        r, need, evidence = self.r, self.need, self.evidence
        config = r.descriptor(db, scope)
        policies = {0: reference}
        disclosed = {r.policy(db, reference)['bundle']}
        ledger = []
        for attempt in (0, 1):
            pos = self.position(plan, group, arm, attempt)
            dispatched = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                               ('search-attempt-'+pos, 'search-sending'), 'reserved search attempt')
            sent = r.decode(dispatched['body'])
            item = r.ticket(db, sent['ticket'])
            need(item['scope'] == scope and item['purpose'] in ('gate-search', 'study-search') and sent['binding'] == item['binding']
                 and item['entry'] == pos, 'proposer search assignment differs')
            result = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                           ('proposal-'+item['id'], 'proposal-finished'), 'search proposal result')
            outcome = r.decode(result['body'])
            if verify:
                packet = evidence.read(db, outcome['evidence'], scope)
                report = evidence.analyze(item, config, packet)
                need(report['complete_evidence'] and len(report['attempts']) == 1 and report['status'] is not None
                     and report['tokens'] == outcome['tokens'] and 0 <= report['tokens'] <= item['binding']['max_tokens'],
                     'search proposal lacks known input, completion or cost')
                native = report['attempts'][0]
                end = packet['body']['terminal']['observed']
                need(item['created'] <= end <= item['expires'] and report['timely'] and native['upstream'],
                     'search proposal is outside its original window')
                ledger.append(dict(ticket=item['id'], evidence=outcome['evidence'], upstream=native['upstream'],
                                   session=item['session'], seconds=end-item['created'], tokens=report['tokens']))
            if outcome['proposal'] is None:
                if verify:
                    evidence.verify_search_author(db, item, config, item['frame']['proposal_id'])
                continue
            if verify:
                proof = evidence.trace_lineage(db, outcome['proposal'])[0]
                need(proof['ticket'] == item['id'] and proof['scope'] == scope and proof['kind'] == 'qualification-draft',
                     'proposal returned by another search attempt')
            else:
                proof = r.policy(db, outcome['proposal'])
            if proof['bundle'] not in disclosed:
                disclosed.add(proof['bundle'])
                policies[attempt+1] = outcome['proposal']
        return policies, ledger

    def choice_id(self, plan, group):
        return 'search-choice-'+self.r.digest((plan, group))

    def stage_grant(self, db, grant):
        r, need = self.r, self.need
        scope, plan_id, group_id, arm = (grant[key] for key in ('profile', 'plan', 'group', 'arm'))
        config = r.descriptor(db, scope)
        _, plan, group = self.context(db, scope, plan_id, group_id)
        need(arm in ('parent', 'candidate'), 'invalid proposer gate arm')
        seal = db.execute('SELECT body FROM event WHERE id=?', (self.choice_id(plan_id, group_id),)).fetchone()
        if grant['stage'] == 'selection':
            need(seal is None and grant['source'] in group['validation'], 'selection is not open for this source')
            # Both methods must finish proposing before any validation copy opens.
            other = 'parent' if arm == 'candidate' else 'candidate'
            self.proposals(db, scope, plan_id, group_id, other, plan['reference'], verify=False)
            pins, _ = self.proposals(db, scope, plan_id, group_id, arm, plan['reference'], verify=False)
            expected = pins.get(grant['attempt'])
            limits = r.allowance(config, 'selection', (120, 6000))
        else:
            need(seal is not None and grant['stage'] == 'test' and grant['source'] == group['test'] and grant['attempt'] == 0,
                 'held-out gate task requires sealed selections')
            expected = r.decode(seal['body'])['selected'][arm]['proposal']
            limits = r.allowance(config, 'test', (360, 18_000))
        need(grant['proposal'] == expected and (grant['seconds'], grant['tokens']) == limits,
             'proposer gate selection or allowance differs')
        paired = db.execute("SELECT body FROM evidence WHERE scope=? AND json_extract(body,'$.kind')='evaluation-grant' "
                            "AND json_extract(body,'$.plan')=? AND json_extract(body,'$.group')=? "
                            "AND json_extract(body,'$.source')=?", (scope, plan_id, group_id, grant['source']))
        need(all(r.decode(row['body'])['request'] == grant['request'] for row in paired),
             'paired proposer gates differ in goal')

    def verify_position(self, db, scope, plan, group, arm, stage, source, attempt):
        r = self.r
        expected = dict(plan=plan, group=group, arm=arm, stage=stage, source=source, attempt=attempt)
        pos = r.evaluation_position(expected)
        link = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                     ('evaluation-run-'+pos, 'evaluation-bound'), 'bound proposer gate evaluation')
        run = self.evidence.verify_evaluation(db, scope, r.decode(link['body'])['ticket'])
        self.need(all(run['grant'][key] == value for key, value in expected.items()) and run['passed'] is not None,
                  'proposer gate evaluation lacks matching evidence')
        return run

    def ranked_choices(self, db, scope, plan_id, group, role, reference, limits=(120, 6000), settings=None):
        r, need = self.r, self.need
        pins, attempts = self.proposals(db, scope, plan_id, group['id'], role, reference)
        rated = {}
        ledger = dict(proposals=attempts, selection=[])
        for position, proposal in pins.items():
            rows = [self.verify_position(db, scope, plan_id, group['id'], role, 'selection', source, position)
                    for source in group['validation']]
            need(all(row['grant']['proposal'] == proposal for row in rows), 'incorrect selection policy')
            need(all((row['grant']['seconds'], row['grant']['tokens']) == limits for row in rows),
                 'incorrect selection allowance')
            if settings is not None:
                need(all(row['grant'].get('settings') == settings for row in rows), 'selection runtime settings differ')
            rated[position] = dict(proposal=proposal, passed=sum(row['passed'] for row in rows),
                                   critical=any(row['critical'] for row in rows),
                                   tokens=sum(row['tokens'] for row in rows), seconds=sum(row['seconds'] for row in rows),
                                   bundle=r.policy(db, proposal)['bundle'])
            ledger['selection'].extend(row['ticket'] for row in rows)
        base = rated[0]
        eligible = [row for pos, row in rated.items() if pos and row['passed'] > base['passed'] and not row['critical']]
        eligible.sort(key=lambda row: (-row['passed'], row['tokens'], row['seconds'], row['bundle'], row['proposal']))
        return eligible, base, ledger

    def choose(self, db, scope, plan_id, group, role, reference, limits=(120, 6000), settings=None):
        ranked, base, ledger = self.ranked_choices(db, scope, plan_id, group, role, reference, limits, settings)
        return dict(ranked[0] if ranked else base, ledger=ledger)

    def pilot_change(self, db, plan_id, choice, change):
        r, need = self.r, self.need
        if change is None:
            return None
        r.fields(change, 'proposal difference behavior', 'pilot behavior change')
        archive = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                        ('pilot-archive-'+plan_id, 'pilot-gate-archive'), 'pilot gate archive')
        need(change['proposal'] == choice['proposal'] and choice['bundle'] not in r.decode(archive['body'])['bundles'],
             'pilot behavior change must belong to the selected new H')
        for name, value in r.fields(change['difference'], 'trigger action result', 'observable difference').items():
            r.text(value, name, 1024)
        return r.identity(change['behavior'], r.SHA, 'behavior check identity')

    def seal(self, reg, packet):
        r, evidence = self.r, self.evidence
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            config = r.descriptor(db, scope)
            pilot = config.get('pilot')
            keys = 'plan group change' if pilot is not None else 'plan group'
            packet_body = evidence.judge_body(packet, config, 'search-seal', keys)
            plan_id = packet_body['plan']
            _, plan, group = self.context(db, scope, plan_id, packet_body['group'])
            event_id = self.choice_id(plan_id, group['id'])
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            if prior:
                saved = r.decode(prior['body'])
                self.need(saved['evidence'] == r.digest(packet), 'conflicting search seal')
                return saved
            limits = r.allowance(config, 'selection', (120, 6000))
            selected = {arm: self.choose(db, scope, plan_id, group, arm, plan['reference'], limits)
                        for arm in ('parent', 'candidate')}
            if pilot is not None:
                self.pilot_change(db, plan_id, selected['candidate'], packet_body['change'])
            with r.write(db):
                r.require_open_evaluation(db, plan_id)
                if pilot is not None:
                    self.need(time.time() < pilot['until'], 'pilot plan expired')
                proof = evidence.save(db, packet, scope, None)
                value = dict(evidence=proof, selected=selected)
                r.event(db, event_id, 'search-sealed', value)
            return value

    def pair(self, db, scope, plan_id, pair):
        r, need, evidence = self.r, self.need, self.evidence
        r.fields(pair, 'source parent candidate', 'proposer gate group result')
        _, plan, group = self.context(db, scope, plan_id, pair['source'])
        config = r.descriptor(db, scope)
        pilot = config.get('pilot')
        seal = r.row(db, 'SELECT created, body FROM event WHERE id=? AND kind=?',
                     (self.choice_id(plan_id, group['id']), 'search-sealed'), 'sealed proposer choices')
        saved = r.decode(seal['body'])
        frozen = evidence.judge_body(evidence.read(db, saved['evidence'], scope), config, 'search-seal',
                                     'plan group change' if pilot is not None else 'plan group')
        need(frozen['plan'] == plan_id and frozen['group'] == group['id'], 'proposer search sealed another group')
        collected = []
        for arm in ('parent', 'candidate'):
            expected = self.choose(db, scope, plan_id, group, arm, plan['reference'],
                                   r.allowance(config, 'selection', (120, 6000)))
            need(expected == saved['selected'][arm], 'sealed proposer selection differs')
            run = self.verify_position(db, scope, plan_id, group['id'], arm, 'test', group['test'], 0)
            need(run['ticket'] == pair[arm] and run['grant']['proposal'] == expected['proposal']
                 and seal['created'] <= run['issued']
                 and (run['grant']['seconds'], run['grant']['tokens']) == r.allowance(config, 'test', (360, 18_000)),
                 'held-out proposer gate receipt differs')
            commits = [evidence.verify_evaluation(db, scope, tid) for tid in expected['ledger']['selection']]
            commits.append(run)
            physical = [up for row in commits for up in row['attempt_ids']]
            physical.extend(item['upstream'] for item in expected['ledger']['proposals'])
            need(len(set(physical)) == len(physical), 'proposer gate reused an upstream call')
            collected.append(dict(run, attempt_ids=physical, critical=run['critical'] or expected['critical'],
                                  checkout_ids=[row['grant']['project'] for row in commits],
                                  session_ids=[row['session'] for row in commits]+[p['session'] for p in expected['ledger']['proposals']]))
        need(collected[0]['grant']['request'] == collected[1]['grant']['request'], 'proposer gate goals differ')
        if pilot is not None:
            parent, candidate = collected
            behavior = self.pilot_change(db, plan_id, saved['selected']['candidate'], frozen['change'])
            if candidate['passed'] and not parent['passed']:
                candidate['passed'] = bool(behavior is not None and candidate['behavior_checks'].get(behavior) is True
                                           and parent['behavior_checks'].get(behavior) is False)
        return collected
