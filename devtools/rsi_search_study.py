"""Blind, receipt-based proposer studies built on the plugin's search allocations."""
import time


class SearchStudy:
    def __init__(self, runs):
        self.runs = runs
        self.learning = runs.learning
        self.evidence = runs.evidence
        self.r = runs.r
        self.need = runs.need
        self.search = runs.learning.search

    def history(self, db, scope, plan, config):
        r, need, evidence = self.r, self.need, self.evidence
        reviewers = plan['reviewers']
        need(isinstance(reviewers, list) and len(reviewers) == 2, 'two independent blind reviewer keys required')
        keys = [self.reviewer_key(key) for key in reviewers]
        other = {self.reviewer_key(key) for key in config['witnesses'].values() if key is not None}
        need(len(set(keys)) == 2 and not other.intersection(keys), 'blind reviewers must use independent keys')
        archive = plan['history']
        need(isinstance(archive, list), 'missing historical retrieval index')
        known = {row['proposal']: row['evidence'] for row in db.execute(
            "SELECT q.proposal,q.evidence FROM qualification q JOIN proposal p ON p.id=q.proposal "
            "WHERE q.scope=? AND q.state='adopted' AND p.slot='H'", (scope,))}
        results = []
        for entry in archive:
            r.fields(entry, 'proposal signature', 'historical retrieval entry')
            proposed = entry['proposal']
            need(proposed in known, 'retrieval index contains a repeated or unqualified policy')
            r.identity(entry['signature'], r.SHA, 'historical failure signature')
            receipt = known.pop(proposed)
            packet = evidence.read(db, receipt, scope)
            verdict = evidence.judge_body(packet, config, 'gate-result', 'plan pairs')
            event = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                          ('qualified-'+verdict['plan'], 'gate-result'), 'historical qualification')
            result = r.decode(event['body'])
            need(result['proposal'] == proposed and result['evidence'] == receipt and result['passed'], 'historical gate differs')
            seconds = 0
            for pair in verdict['pairs']:
                ticket = pair['candidate']
                if isinstance(ticket, str):
                    run = evidence.verify_evaluation(db, scope, ticket)
                    need(run['grant']['proposal'] == proposed and run['passed'] is not None, 'historical receipt differs')
                    seconds += run['seconds']
                else:
                    need(config['mode'] == 'calibration', 'live archive requires actual historical receipt costs')
                    seconds += r.number(ticket['seconds'], 'historical qualification time')
            results.append(dict(entry, gain=result['wins']-result['losses'], seconds=seconds,
                                bundle=r.policy(db, proposed)['bundle'], gate=receipt))
        need(not known, 'historical retrieval index omitted adopted policies')
        return sorted(results, key=lambda item: (-item['gain'], item['seconds'], item['bundle'], item['proposal']))

    def reviewer_key(self, public):
        key = self.r.text(public, 'reviewer public key', 8192).strip().splitlines()
        self.need(len(key) >= 3 and key[0] == '-----BEGIN PUBLIC KEY-----' and key[-1] == '-----END PUBLIC KEY-----',
                  'reviewer expects a public PEM key')
        return self.r.sha(''.join(''.join(line.split()) for line in key[1:-1]))

    def event_id(self, phase, plan_id, group_id):
        return 'study-search-'+phase+'-'+self.r.digest((plan_id, group_id))

    def validation_cases(self, source):
        return [self.r.digest((source, 'case', number)) for number in (0, 1)]

    def context(self, db, scope, plan_id, group_id):
        plan, group, _ = self.evidence.study_search_record(db, scope, plan_id, group_id)
        setup, opened = self.evidence.study_search_setup(db, scope, plan_id, group_id)
        return plan, group, setup, opened

    def open(self, project, packet):
        r, need, evidence = self.r, self.need, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            config = r.descriptor(db, scope)
            opening = evidence.judge_body(packet, config, 'study-search-open', 'plan group development decoy')
            plan_id, group_id = opening['plan'], opening['group']
            plan, group, _ = evidence.study_search_record(db, scope, plan_id, group_id)
            enrollment = r.row(db, 'SELECT body FROM event WHERE id=?', ('study-'+plan_id,), 'study enrollment')
            index = r.decode(enrollment['body']).get('history')
            need(index is not None and 'reviewers' in plan, 'preregistered archive and reviewers required')
            includes_q = 'Q' in evidence.study_search_arms(plan['mode'], group['batch'])
            need((opening['decoy'] is not None) == includes_q, 'feedback control differs from study plan')
            signed, lengths = {}, []
            for role in ('development', 'decoy') if includes_q else ('development',):
                annotated = r.fields(opening[role], 'packet category signature', 'classified study feedback')
                r.identity(annotated['signature'], r.SHA, 'failure signature')
                r.text(annotated['category'], 'failure category', 512)
                receipt = evidence.judge_body(annotated['packet'], config, 'search-feedback',
                                              'plan group source check contract input expected actual')
                need((receipt['plan'], receipt['group'], receipt['source']) == (plan_id, group_id, group[role]),
                     'feedback is not from the enrolled source')
                facts = {key: r.text(receipt[key], key, 4096) for key in ('check', 'contract', 'input', 'expected', 'actual')}
                need(facts['expected'] != facts['actual'], 'expected a documented failure')
                signed[role] = annotated['packet']
                lengths.append(len(r.encode(facts).encode('utf-8')))
            if includes_q:
                development, decoy = opening['development'], opening['decoy']
                need(development['category'] == decoy['category'] and development['signature'] != decoy['signature']
                     and 4*max(lengths) <= 5*min(lengths), 'decoy must match category and length but change failure mechanism')
            validation = self.validation_cases(group['validation'])
            with r.write(db):
                self.runs.open_study(db, plan_id)
                event_id = self.event_id('open', plan_id, group_id)
                existing = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
                if existing:
                    saved = r.decode(existing['body'])
                    need(saved['evidence'] == r.digest(packet), 'conflicting study group opening')
                    return saved
                signature = opening['development']['signature']
                reference = next((entry['proposal'] for entry in index if entry['signature'] == signature
                                  and db.execute("SELECT 1 FROM qualification WHERE scope=? AND proposal=? AND state='adopted'",
                                                 (scope, entry['proposal'])).fetchone()), r.seed('H'))
                refs = {role: evidence.save(db, value, scope, None) for role, value in signed.items()}
                proof = evidence.save(db, packet, scope, None)
                value = dict(plan=plan_id, group=group_id, scope=scope, feedback=refs, reference=reference,
                             validation=validation, evidence=proof)
                r.event(db, event_id, 'study-search-opened', value)
                return value

    def recorded(self, db, phase, plan_id, group_id):
        row = db.execute('SELECT body, created FROM event WHERE id=?', (self.event_id(phase, plan_id, group_id),)).fetchone()
        return (self.r.decode(row['body']), row['created']) if row else (None, None)

    def choices(self, db, scope, plan_id, group, setup, plan):
        validation = dict(group, validation=setup['validation'])
        limits = self.r.allowance(self.r.descriptor(db, scope), 'selection', (180, 9000))
        return {arm: self.search.choose(db, scope, plan_id, validation, arm, setup['reference'], limits, plan['settings'])
                for arm in self.evidence.study_search_arms(plan['mode'], group['batch'])}

    def blind_material(self, db, plan, selected):
        material = {}
        for choice in selected.values():
            if choice['bundle'] not in plan['archive']:
                material[choice['bundle']] = self.r.policy(db, choice['proposal'])['body']
        return dict(archive=self.r.digest(plan['archive']), candidates=material)

    def review_archive(self, project, packet):
        r, evidence = self.r, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            signed = evidence.judge_body(packet, r.descriptor(db, scope), 'study-review-archive', 'plan')
            plan, _ = self.runs.plan_record(db, scope, signed['plan'])
            bundles = {}
            for content in plan['archive']:
                row = r.row(db, 'SELECT body FROM bundle WHERE digest=?', (content,), 'frozen archive bytes')
                policy = r.bundle(r.decode(row['body']), 'H')
                self.need(r.digest(policy) == content, 'archive bytes differ')
                bundles[content] = policy
        return dict(archive=r.digest(plan['archive']), bundles=bundles)

    def freeze(self, project, packet):
        r, need, evidence = self.r, self.need, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            command = evidence.judge_body(packet, r.descriptor(db, scope), 'study-search-freeze', 'plan group')
            plan_id, group_id = command['plan'], command['group']
            plan, group, setup, _ = self.context(db, scope, plan_id, group_id)
            frozen, _ = self.recorded(db, 'freeze', plan_id, group_id)
            if frozen:
                need(frozen['evidence'] == r.digest(packet), 'conflicting study search freeze')
                return self.blind_material(db, plan, frozen['selected'])
            selected = self.choices(db, scope, plan_id, group, setup, plan)
            with r.write(db):
                self.runs.open_study(db, plan_id)
                proof = evidence.save(db, packet, scope, None)
                r.event(db, self.event_id('freeze', plan_id, group_id), 'study-search-frozen',
                        dict(evidence=proof, selected=selected))
            return self.blind_material(db, plan, selected)

    def review(self, project, packet):
        r, need, evidence = self.r, self.need, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        raw = r.fields(packet.get('body'), 'v kind profile plan group candidate archive reviewer started at human_seconds novel class difference behavior',
                       'blind review')
        with r.catalog(reg['id']) as db:
            plan_id, group_id = raw['plan'], raw['group']
            plan, _, _, _ = self.context(db, scope, plan_id, group_id)
            public = next((key for key in plan['reviewers'] if self.reviewer_key(key) == raw['reviewer']), None)
            need(public is not None, 'reviewer differs from preregistration')
            body = evidence.trusted(packet, public, False)
            need(body['v'] == 1 and type(body['v']) is int and body['kind'] == 'study-blind-review'
                 and body['profile'] == scope, 'wrong blind-review envelope')
            frozen, chosen_at = self.recorded(db, 'freeze', plan_id, group_id)
            need(frozen is not None, 'study candidate must be frozen before blind review')
            candidates = self.blind_material(db, plan, frozen['selected'])
            need(body['candidate'] in candidates['candidates'] and body['archive'] == candidates['archive'],
                 'review refers to another candidate or archive')
            start, end = (r.number(body[key], key) for key in ('started', 'at'))
            human = r.number(body['human_seconds'], 'review human time')
            need(chosen_at <= start <= end <= time.time() and human <= end-start, 'invalid blind review time')
            need(type(body['novel']) is bool, 'blind review novelty flag must be boolean')
            if body['novel']:
                r.text(body['class'], 'novel behavior class', 512)
                difference = r.fields(body['difference'], 'trigger action result', 'observable difference')
                for name, value in difference.items():
                    r.text(value, name, 1024)
                r.identity(body['behavior'], r.SHA, 'behavior check identity')
            else:
                need(all(body[key] is None for key in ('class', 'difference', 'behavior')), 'unconfirmed novelty has no classification')
            event_id = 'study-blind-review-'+r.digest((plan_id, group_id, body['candidate'], body['reviewer']))
            with r.write(db):
                prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
                if prior:
                    need(r.decode(prior['body'])['evidence'] == r.digest(packet), 'conflicting blind review')
                    return r.digest(packet)
                self.runs.open_study(db, plan_id)
                need(self.recorded(db, 'seal', plan_id, group_id)[0] is None, 'blind reviews already sealed')
                ref = evidence.save(db, packet, scope, None)
                r.event(db, event_id, 'study-blind-reviewed', dict(evidence=ref, plan=plan_id, group=group_id))
            return ref

    def reviews(self, db, scope, plan_id, group_id, plan, frozen, chosen_at, cutoff):
        r, need, evidence = self.r, self.need, self.evidence
        decisions = {}
        for candidate in self.blind_material(db, plan, frozen['selected'])['candidates']:
            ballots = []
            receipts = []
            for public in plan['reviewers']:
                reviewer = self.reviewer_key(public)
                event_id = 'study-blind-review-'+r.digest((plan_id, group_id, candidate, reviewer))
                item = db.execute('SELECT body, created FROM event WHERE id=? AND kind=?',
                                  (event_id, 'study-blind-reviewed')).fetchone()
                if item is None:
                    need(cutoff >= chosen_at+300, 'both blind review positions must be resolved')
                    continue
                need(item['created'] <= cutoff, 'blind review came after the seal')
                ref = r.decode(item['body'])['evidence']
                body = evidence.trusted(evidence.read(db, ref, scope), public, False)
                need((body['candidate'], body['plan'], body['group'], body['profile'], body['reviewer'], body['archive']) ==
                     (candidate, plan_id, group_id, scope, reviewer, r.digest(plan['archive'])), 'blind vote assignment differs')
                receipts.append(dict(evidence=ref, reviewer=reviewer, human_seconds=body['human_seconds'],
                                     elapsed=body['at']-body['started'], novel=body['novel']))
                if body['novel'] and body['at']-body['started'] <= 300 and body['at'] <= chosen_at+300:
                    ballots.append({key: body[key] for key in ('class', 'difference', 'behavior')})
            agreed = len(ballots) == 2 and ballots[0] == ballots[1]
            decision = ballots[0] if agreed else dict.fromkeys(('class', 'difference', 'behavior'))
            decisions[candidate] = dict(decision, reviews=receipts, agreed=agreed)
        return decisions

    def physical(self, plan_id, group_id, reference, selected):
        r = self.r
        bundles = {}
        for arm, choice in selected.items():
            bundles.setdefault(choice['bundle'], []).append(arm)
        canonical = {}
        for bundle, roles in bundles.items():
            expected = 'reference' if bundle == reference else min(roles, key=lambda arm: r.digest((plan_id, group_id, bundle, arm)))
            canonical.update({arm: expected for arm in roles})
        return dict(canonical, reference='reference')

    def seal(self, project, packet):
        r, need, evidence = self.r, self.need, self.evidence
        reg = self.learning.project_registry(project)
        scope = reg['scope']
        with r.catalog(reg['id']) as db:
            command = evidence.judge_body(packet, r.descriptor(db, scope), 'study-search-seal', 'plan group')
            plan_id, group_id = command['plan'], command['group']
            plan, _, setup, _ = self.context(db, scope, plan_id, group_id)
            saved, _ = self.recorded(db, 'seal', plan_id, group_id)
            if saved:
                need(saved['evidence'] == r.digest(packet), 'conflicting study search seal')
                return saved
            frozen, chosen_at = self.recorded(db, 'freeze', plan_id, group_id)
            need(frozen is not None, 'seal requires frozen study candidates')
            cutoff = time.time()
            novelty = self.reviews(db, scope, plan_id, group_id, plan, frozen, chosen_at, cutoff)
            reference = r.policy(db, setup['reference'])['bundle']
            pins = self.physical(plan_id, group_id, reference, frozen['selected'])
            with r.write(db):
                saved, _ = self.recorded(db, 'seal', plan_id, group_id)
                if saved:
                    need(saved['evidence'] == r.digest(packet), 'conflicting study search seal')
                    return saved
                self.runs.open_study(db, plan_id)
                need(not db.execute("SELECT 1 FROM event WHERE kind='study-blind-reviewed' AND created>? "
                                    "AND json_extract(body,'$.plan')=? AND json_extract(body,'$.group')=? LIMIT 1",
                                    (cutoff, plan_id, group_id)).fetchone(), 'new blind review arrived during sealing')
                ref = evidence.save(db, packet, scope, None)
                value = dict(evidence=ref, frozen=frozen['evidence'], novelty=novelty, physical=pins, cutoff=cutoff)
                r.event(db, self.event_id('seal', plan_id, group_id), 'study-search-sealed', value)
            return value

    def test_order(self, plan_id, group_id, source, seal, mode):
        physical = set(seal['physical'].values())
        if mode == 'screen':
            return ['reference', *sorted(physical-{'reference'})]
        return sorted(physical, key=lambda arm: self.r.digest((plan_id, group_id, source, arm)))

    def screen_gate(self, db, scope, plan, group):
        first = self.runs.reservations(db, scope, plan, group['id'], 'reference')
        observations = []
        for entry in first:
            if entry['grant']['stage'] != 'test':
                continue
            ticket = entry['ticket']
            raw = db.execute('SELECT report FROM settlement WHERE ticket=?', (ticket,)).fetchone() if ticket else None
            if raw:
                value = self.r.decode(raw['report'])
                if value['complete_evidence'] and value['outcome'] is not None:
                    observations.append(value['outcome'])
        self.need(len(observations) == len(group['tests']), 'prescreen needs all reference outcomes first')
        self.need(observations.count(False) >= 5, 'reference already fixes the discovery result at zero')

    def grant(self, db, config, grant):
        r, need, evidence = self.r, self.need, self.evidence
        scope, plan_id, group_id, arm = (grant[key] for key in ('profile', 'plan', 'group', 'arm'))
        plan, group, setup, _ = self.context(db, scope, plan_id, group_id)
        self.runs.open_study(db, plan_id)
        frozen, _ = self.recorded(db, 'freeze', plan_id, group_id)
        seal, _ = self.recorded(db, 'seal', plan_id, group_id)
        source, stage = grant['source'], grant['stage']
        slots = self.runs.reservations(db, scope, plan_id, group_id)
        if stage == 'selection':
            available = evidence.study_search_arms(plan['mode'], group['batch'])
            need(arm in available and frozen is None and source in setup['validation'], 'selection position is not open')
            possible = {role: self.search.proposals(db, scope, plan_id, group_id, role, setup['reference'], verify=False)[0]
                        for role in available}
            proposal = possible[arm].get(grant['attempt'])
            limits = r.allowance(config, 'selection', (180, 9000))
        else:
            need(stage == 'test' and source in group['tests'] and seal is not None and grant['attempt'] == 0,
                 'held-out tasks require sealed choices and blind review')
            order = self.test_order(plan_id, group_id, source, seal, plan['mode'])
            need(arm in order, 'content already has a physical holdout position')
            if plan['mode'] == 'screen' and arm != 'reference':
                self.screen_gate(db, scope, plan_id, group)
            peers = [row for row in slots if row['grant']['stage'] == stage and row['grant']['source'] == source]
            roles = [row['grant']['arm'] for row in peers]
            earlier = order[:order.index(arm)]
            need(set(roles) == set(earlier) and all(row['ticket'] and db.execute(
                 'SELECT 1 FROM settlement WHERE ticket=?', (row['ticket'],)).fetchone() for row in peers),
                 'holdout position is out of the preregistered order')
            proposal = setup['reference'] if arm == 'reference' else frozen['selected'][arm]['proposal']
            limits = r.allowance(config, 'test', (360, 18_000))
        need(grant['proposal'] == proposal and (grant['seconds'], grant['tokens']) == limits,
             'proposer study policy or allowance differs')
        need(grant.get('settings') == plan['settings'], 'runtime settings differ from preregistration')
        need(grant['until'] <= time.time()+limits[0] and all(row['grant']['request'] == grant['request'] for row in slots
             if row['grant']['source'] == source), 'study attempts differ in request or time window')

    def proposal_ledger(self, db, scope, plan_id):
        r, evidence, need = self.r, self.evidence, self.need
        config = r.descriptor(db, scope)
        reserved_seconds, reserved_tokens = r.allowance(config, 'search', (120, 6000))
        rows = db.execute("SELECT id FROM ticket WHERE scope=? AND purpose='study-search' "
                          "AND json_extract(binding,'$.plan')=? ORDER BY created, id", (scope, plan_id))
        for row in rows:
            item = r.ticket(db, row['id'])
            binding = item['binding']
            result = db.execute('SELECT body FROM event WHERE id=? AND kind=?',
                                ('proposal-'+item['id'], 'proposal-finished')).fetchone()
            stamp = dict(kind='proposal', group=binding['group'], arm=binding['arm'], stage='search',
                         attempt=binding['attempt'], ticket=item['id'], session=item['session'],
                         seconds=None, tokens=None, human_seconds=0, evidence=None, attempts=None,
                         proposal=None, status='unsettled', reserved_seconds=reserved_seconds, reserved_tokens=reserved_tokens)
            if result:
                recorded = r.decode(result['body'])
                packet = evidence.read(db, recorded['evidence'], scope)
                report = evidence.analyze(item, config, packet)
                need(report['tokens'] == recorded['tokens'], 'proposal accounting differs')
                terminal = packet['body']['terminal']
                if terminal:
                    stamp['seconds'] = r.number(terminal['observed']-item['created'], 'proposal time')
                attempts = [{key: step[key] for key in ('id', 'upstream', 'sent', 'done', 'request', 'response', 'tokens')}
                            for step in report['attempts']]
                stamp.update(status='settled', attempts=attempts, tokens=report['tokens'], evidence=recorded['evidence'],
                             proposal=recorded['proposal'], error=recorded['error'])
            yield stamp

    def verify_seal(self, db, scope, plan_id, group, plan, setup, seal, sealed_at):
        r, evidence, need = self.r, self.evidence, self.need
        config = r.descriptor(db, scope)
        group_id = group['id']
        frozen, chosen_at = self.recorded(db, 'freeze', plan_id, group_id)
        need(frozen is not None and seal['frozen'] == frozen['evidence'] and chosen_at <= seal['cutoff'] <= sealed_at,
             'study search seal differs from selection')
        for stage, signed in (('freeze', frozen['evidence']), ('seal', seal['evidence'])):
            body = evidence.judge_body(evidence.read(db, signed, scope), config, 'study-search-'+stage, 'plan group')
            need((body['plan'], body['group']) == (plan_id, group_id), 'study seal refers to another selection')
        choices = self.choices(db, scope, plan_id, group, setup, plan)
        reference = r.policy(db, setup['reference'])['bundle']
        need(choices == frozen['selected'] and self.physical(plan_id, group_id, reference, choices) == seal['physical'],
             'actual selection or physical allocation differs')
        novelty = self.reviews(db, scope, plan_id, group_id, plan, frozen, chosen_at, seal['cutoff'])
        need(novelty == seal['novelty'], 'sealed novelty differs')
        return choices

    def summarize_group(self, db, scope, plan_id, plan, group, slots, proposals):
        r, need, evidence = self.r, self.need, self.evidence
        group_id = group['id']
        seal, sealed_at = self.recorded(db, 'seal', plan_id, group_id)
        if not seal:
            need(all(slot['grant']['stage'] != 'test' for slot, _ in slots), 'unsealed holdout was dispatched')
            return [], []
        setup, _ = evidence.study_search_setup(db, scope, plan_id, group_id)
        choices = self.verify_seal(db, scope, plan_id, group, plan, setup, seal, sealed_at)
        limits = r.allowance(r.descriptor(db, scope), 'test', (360, 18_000))
        choices['reference'] = dict(proposal=setup['reference'], bundle=r.policy(db, setup['reference'])['bundle'])
        indices = {}
        for slot, record in slots:
            grant = slot['grant']
            if grant['stage'] != 'test':
                continue
            arm, source = grant['arm'], grant['source']
            need(arm in choices and source in group['tests'] and grant['proposal'] == choices[arm]['proposal']
                 and sealed_at <= slot['issued'] and grant['attempt'] == 0 and
                 (grant['seconds'], grant['tokens']) == limits and grant.get('settings') == plan['settings'],
                 'test assignment differs from the seal')
            indices.setdefault(source, []).append((slot, record))
        test_runs = {}
        for source, peers in indices.items():
            peers.sort(key=lambda item: item[0]['issued'])
            order = self.test_order(plan_id, group_id, source, seal, plan['mode'])
            expected = [slot['grant']['arm'] for slot, _ in peers]
            need(expected == order[:len(expected)] and len({slot['grant']['request'] for slot, _ in peers}) == 1,
                 'holdout order or request differs')
            for slot, record in peers:
                test_runs[slot['grant']['arm'], source] = record
        baseline = [test_runs.get(('reference', source)) for source in group['tests']]
        screened = (plan['mode'] == 'screen' and all(run and run['passed'] is not None for run in baseline)
                    and sum(not run['passed'] for run in baseline) < 5)
        by_ticket = {run['ticket']: run for _, run in slots if run is not None}
        reviewed = [dict(review, group=group_id, candidate=bundle, kind='blind-review', seconds=0, tokens=0)
                    for bundle, novelty in seal['novelty'].items() for review in novelty['reviews']]
        final = []
        for arm, choice in choices.items():
            physical = seal['physical'][arm]
            tests = [test_runs.get((physical, source)) for source in group['tests']]
            verdicts = [None if run is None or run['passed'] is None else int(run['passed']) for run in tests]
            novelty = seal['novelty'].get(choice['bundle'], {})
            behavior = novelty.get('behavior')
            attribution = [None if run is None or behavior not in run['behavior_checks'] else int(run['behavior_checks'][behavior])
                           for run in tests]
            charges = [run for run in tests if run is not None]
            charges.extend(row for row in reviewed if row['candidate'] == choice['bundle'] and arm != 'reference')
            if arm != 'reference':
                charges.extend(row for row in proposals if row['arm'] == arm)
                charges.extend(by_ticket[ticket] for ticket in choice['ledger']['selection'])
            complete = all(run is not None for run in tests)
            amounts = {field: sum(row[field] for row in charges) if complete and all(row[field] is not None for row in charges)
                       else None for field in ('seconds', 'tokens', 'human_seconds')}
            first = min((slot['issued'] for slot, _ in slots if slot['grant']['stage'] == 'test'), default=sealed_at)
            critical = choice.get('critical', False) or any(run and run['critical'] for run in tests)
            final.append(dict(group=group_id, arm=arm, tests=verdicts, attribution=attribution, critical=critical,
                              candidate=choice['bundle'], frozen=sealed_at, opened=first,
                              screened_zero=bool(screened and arm != 'reference' and not complete),
                              receipt=r.digest((seal['evidence'], group_id, arm, [row['ticket'] if row else None for row in tests])),
                              **amounts, **{'class': novelty.get('class')}))
        return final, reviewed

    def positions(self, db, scope, plan_id, plan):
        groups = {group['id']: group for group in plan['groups'] if group['batch'] != 'delivery'}
        if not groups:
            return [], []
        ledger, positions = [], []
        grouped, proposed = {}, {}
        for slot in self.runs.reservations(db, scope, plan_id):
            group_id = slot['grant']['group']
            if group_id not in groups:
                continue
            run, record = self.runs.observed_execution(db, scope, slot)
            grouped.setdefault(group_id, []).append((slot, run))
            ledger.append(record)
        for row in self.proposal_ledger(db, scope, plan_id):
            proposed.setdefault(row['group'], []).append(row)
            ledger.append(row)
        for group_id, group in groups.items():
            rows, review = self.summarize_group(db, scope, plan_id, plan, group, grouped.get(group_id, ()),
                                                proposed.get(group_id, ()))
            positions.extend(rows)
            ledger.extend(review)
        return positions, ledger
