"""The same registry and verifier consume native and offline host evidence."""
import importlib.util
import base64
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT/'scripts'
SPEC = importlib.util.spec_from_file_location('rsi_learning', SCRIPTS/'goal_policy_learning.py')
learning = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(learning)
evidence = learning.evidence
host = evidence.host
r = learning.r
EVAL_SPEC = importlib.util.spec_from_file_location('rsi_experiment', ROOT/'devtools/rsi_experiment.py')
trial = importlib.util.module_from_spec(EVAL_SPEC)
EVAL_SPEC.loader.exec_module(trial)
SMOKE_SPEC = importlib.util.spec_from_file_location('rsi_desktop_smoke', ROOT/'devtools/rsi_desktop_smoke.py')
smoke = importlib.util.module_from_spec(SMOKE_SPEC)
SMOKE_SPEC.loader.exec_module(smoke)
WIRE_SPEC = importlib.util.spec_from_file_location('rsi_messages_receipt', ROOT/'devtools/rsi_messages_receipt.py')
wire = importlib.util.module_from_spec(WIRE_SPEC)
WIRE_SPEC.loader.exec_module(wire)
SERVICE_SPEC = importlib.util.spec_from_file_location('rsi_background', SCRIPTS/'goal_policy_service.py')
service = importlib.util.module_from_spec(SERVICE_SPEC)
SERVICE_SPEC.loader.exec_module(service)


def legacy_session(project, command, seconds=60, env=None):
    """Restore the pre-4.7 host binding for a historical evaluation."""
    subprocess.check_call([*command, 'enter', str(project), str(seconds)], stdout=subprocess.DEVNULL, env=env)
    path, = (project/'.goal/evidence/host').glob('session-*.json')
    spec = importlib.util.spec_from_file_location('legacy_goal_host', SCRIPTS/'goal_host.py')
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    session = adapter.load(path)
    session.pop('method_scope', None)
    adapter.save(path, session)


def profile(adapter=host.REPLAY, mode='calibration', witnesses=None):
    return dict(v=1, adapter=adapter, backend='claude', build='a'*64, route='fixture',
                model='fixture-model', permissions='b'*64, family='CLI compatibility',
                capabilities={name: 'supported' for name in r.CAPABILITIES}, mode=mode,
                witnesses=witnesses or {'host': None, 'judge': None})


def h(rule):
    return dict(v=1, surface='executor.checklist', items=[rule])


def method(rule):
    return dict(v=1, surface='proposer.instructions', text=rule)


class Registry(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        home = self.base/'home'
        home.mkdir()
        env = patch.dict(os.environ, HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.project = self.base/'project'
        self.project.mkdir()
        self.registration = r.register(self.project, profile())

    def item(self, ticket_id):
        with r.catalog(self.registration['id']) as db:
            return r.ticket(db, ticket_id)

    def test_messages_proposal_has_one_final_text_after_provider_thinking(self):
        thinking = dict(type='thinking', thinking='', signature='')
        reply = dict(type='text', text='{"parent":"example"}')
        self.assertEqual(host.result_text(dict(stop_reason='end_turn', content=[thinking, reply])), reply['text'])
        self.assertIsNone(host.result_text(dict(stop_reason='end_turn', content=[reply, reply])))
        self.assertIsNone(host.result_text(dict(stop_reason='end_turn', content=[dict(type='tool_use'), reply])))
        self.assertIsNone(host.result_text(dict(stop_reason='max_tokens', content=[thinking, reply])))

    def test_current_proposal_prompt_puts_the_required_parent_before_generated_fields(self):
        parent = r.seed('H')
        feedback = dict(check='explicit input')
        with r.catalog(self.registration['id']) as db:
            current = evidence.proposal_prompt(db, parent, 'H', feedback)
            previous = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=2))
            legacy = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=1))
            compact = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=3))
            transfer = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=4))
            contrast = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=5))
            bounded = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=6))
            brief = r.decode(evidence.proposal_prompt(db, parent, 'H', feedback, version=7))
            method_parent = r.seed('P')
            method_v2 = evidence.proposal_prompt(db, method_parent, 'P', feedback, version=2)
            method_v7 = evidence.proposal_prompt(db, method_parent, 'P', feedback, version=7)
            method_current = evidence.proposal_prompt(db, method_parent, 'P', feedback)
        self.assertIn(f'Copy parent {parent} exactly.', current.splitlines()[0])
        self.assertEqual(list(r.decode(current.splitlines()[1])), ['parent', 'hypothesis', 'bundle'])
        self.assertIn('at most 256 UTF-8 bytes', current)
        self.assertIn('one short action and its check', current)
        self.assertNotIn('literal inputs', compact['instruction'])
        self.assertIn('Omit the failed task\'s names, literal inputs and expected outputs.', transfer['instruction'])
        self.assertEqual(transfer['instruction'].splitlines()[-1], compact['instruction'].splitlines()[-1])
        self.assertIn('check comparing both cases', contrast['instruction'])
        self.assertIn('under 25 words and generic input roles', bounded['instruction'])
        self.assertIn('at most 256 UTF-8 bytes', brief['instruction'])
        self.assertEqual(brief['instruction'].splitlines()[-1], transfer['instruction'].splitlines()[-1])
        self.assertEqual(method_v2, method_v7)
        self.assertEqual(method_v2, method_current)
        self.assertIn('Include at most eight short H instructions.', previous['instruction'])
        self.assertIn('"parent":"'+parent+'"}', legacy['instruction'])
        self.assertIn('\nObserved development feedback:\n'+r.encode(legacy['feedback'])+'\n', current)
        self.assertTrue(current.endswith('\nCurrent executor checklist:\n'+r.encode(legacy['parent_bundle'])))

    def config(self, scope=None):
        with r.catalog(self.registration['id']) as db:
            return r.descriptor(db, scope or self.registration['scope'])

    def entry(self, adapter=host.REPLAY, **kw):
        return dict(dict(project=str(self.project), run=uuid.uuid4().hex, backend='claude', session=str(uuid.uuid4()),
                         entry=r.digest(uuid.uuid4().hex), deadline_epoch=time.time()+60, ledger='c'*64,
                         fresh=True, adapter=adapter, argv=['python3', '-I', '/plugin/goal_host.py', 'enter',
                                                            str(self.project), '60', '--context']), **kw)

    def bind(self, entry):
        return r.bind(entry['project'], lambda _: entry)

    def pilot_fixture(self, positions):
        pilot_root = self.base/'pilot'
        pilot_root.mkdir()
        keys = {}
        for role in ('host', 'judge'):
            key = self.base/(role+'-pilot.pem')
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256',
                            '-out', str(key)], check=True, capture_output=True)
            keys[role] = key
        public = {role: subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout'], text=True)
                  for role, key in keys.items()}
        config = profile(host.NATIVE, 'live', public)
        body = dict(v=1, kind='pilot-plan', project=uuid.uuid4().hex, root=str(pilot_root),
                    base=r.digest(dict(config, plugin=r.code_digest())), until=time.time()+600,
                    limits={position['stage']: dict(seconds=90, tokens=5000) for position in positions},
                    positions=positions)
        return pilot_root, config, body, keys

    def sign(self, key, body):
        signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(key)],
                                            input=r.encode(body).encode())
        return evidence.envelope(body, base64.b64encode(signature).decode())

    @unittest.skipUnless(shutil.which('openssl'), 'live pilot requires openssl')
    def test_signed_pilot_binds_each_authorized_business_position_once(self):
        source, request = r.digest('approved source'), r.sha('authorized task')
        position = dict(stage='delivery', group=source, arm='active', attempt=0, source=source, request=request)
        root, config, body, keys = self.pilot_fixture([position])
        packet = self.sign(keys['judge'], body)
        with self.assertRaisesRegex(ValueError, 'signature differs'):
            r.register(root, config, pilot=self.sign(keys['host'], body))
        with self.assertRaisesRegex(ValueError, 'pilot profile differs'):
            r.register(root, dict(config, model='another-model'), pilot=packet)
        other = self.base/'other'
        other.mkdir()
        with self.assertRaisesRegex(ValueError, 'pilot checkout differs'):
            r.register(other, config, pilot=packet)
        self.assertIsNone(r.configured(root))
        registration = r.register(root, config, pilot=packet)
        self.assertEqual(registration['id'], body['project'])
        self.assertEqual(r.register(root, config, pilot=packet), registration)

        entries = [self.entry(host.NATIVE, project=str(root), origin_epoch=time.time(), request_sha=sha)
                   for sha in (r.sha('unregistered task'), request, request)]
        for entry in entries:
            self.assertIsNone(self.bind(entry))  # H0 uses the original route.
        with r.catalog(registration['id']) as db:
            items = {item['run']: r.ticket(db, item['id']) for item in r.status(root)['tickets']}
            self.assertEqual(evidence.read(db, r.digest(packet), registration['scope']), packet)
        self.assertNotIn('pilot_position', items[entries[0]['run']]['binding'])
        binding = items[entries[1]['run']]['binding']
        self.assertEqual(binding['pilot_position'], position)
        self.assertEqual(binding['max_tokens'], 5000)
        self.assertNotIn('pilot_position', items[entries[2]['run']]['binding'])

        with patch.object(r.time, 'time', return_value=body['until']+1):
            late = self.entry(host.NATIVE, project=str(root), origin_epoch=time.time(), request_sha=request)
            self.assertIsNone(self.bind(late))
        self.assertNotIn(late['run'], {item['run'] for item in r.status(root)['tickets']})

    @unittest.skipUnless(shutil.which('openssl'), 'live pilot requires openssl')
    def test_signed_pilot_rejects_cross_stage_source_and_generation_without_its_delivery(self):
        source = r.digest('same upstream problem')
        delivery = dict(stage='delivery', group=source, arm='active', attempt=0, source=source,
                        request=r.sha('development task'))
        reused = dict(delivery, stage='trial', arm='H', request=r.sha('trial rephrased'))
        generation = dict(delivery, stage='generation', arm='H')
        root, config, body, keys = self.pilot_fixture([delivery, reused, generation])
        with self.assertRaisesRegex(ValueError, 'source reused across pilot stages'):
            r.register(root, config, pilot=self.sign(keys['judge'], body))
        limits = {stage: body['limits'][stage] for stage in ('delivery', 'generation')}
        orphan = dict(generation, request=r.sha('different task'))
        with self.assertRaisesRegex(ValueError, 'generation differs from its delivery'):
            r.register(root, config, pilot=self.sign(keys['judge'], dict(body, limits=limits, positions=[delivery, orphan])))
        allowed = r.register(root, config, pilot=self.sign(keys['judge'], dict(body, limits=limits,
                                                                               positions=[delivery, generation])))
        self.assertEqual(allowed['id'], body['project'])

    @unittest.skipUnless(shutil.which('openssl'), 'live pilot requires openssl')
    def test_signed_continuation_keeps_original_tickets_and_restarts_local_qualification(self):
        source, request = r.digest('old source'), r.sha('old task')
        slot = dict(stage='delivery', group=source, arm='active', attempt=0, source=source, request=request)
        root, config, body, keys = self.pilot_fixture([slot])
        initial = self.sign(keys['judge'], body)
        previous = r.register(root, config, pilot=initial)
        current = self.entry(host.NATIVE, project=str(root), origin_epoch=time.time(), request_sha=request)
        self.bind(current)
        old_ticket, = r.status(root)['tickets']
        new_source = r.digest('fresh source')
        new_slot = dict(slot, group=new_source, source=new_source, request=r.sha('new task'))
        continuation = self.sign(keys['judge'], dict(body, previous=previous['scope'], positions=[new_slot]))
        with self.assertRaisesRegex(ValueError, 'previous pilot still has active work'):
            r.register(root, config, pilot=continuation)
        with patch.object(r.time, 'time', return_value=old_ticket['expires']+1):
            replay = dict(new_slot, source=source, group=source)
            with self.assertRaisesRegex(ValueError, 'pilot source was already exposed'):
                r.register(root, config, pilot=self.sign(keys['judge'], dict(body, previous=previous['scope'], positions=[replay])))
            local = r.register(root, config, pilot=continuation)
            status = r.status(root)
        self.assertEqual(previous['id'], local['id'])
        self.assertNotEqual(previous['scope'], local['scope'])
        self.assertEqual(status['tickets'], [])
        self.assertEqual([head['active'] for head in status['heads']], [r.seed('H'), r.seed('P')])
        with r.catalog(local['id']) as db:
            self.assertEqual(r.ticket(db, old_ticket['id'])['scope'], previous['scope'])
            self.assertEqual(db.execute("SELECT count(*) FROM event WHERE kind='pilot-continuation'").fetchone()[0], 1)
        with self.assertRaisesRegex(ValueError, 'pilot requires a dedicated project'):
            r.register(root, config, pilot=initial)

    @unittest.skipUnless(shutil.which('openssl'), 'live pilot requires openssl')
    def test_signed_pilot_adoption_rollback_and_recursive_provenance(self):
        ids = ['A', 'B', 'C', 'D', 'B2', 'old', 'fresh', 'g1', 'g2', 'g3', 'g4', 'monitor']
        a, b, c, d, b2, old, fresh, g1, g2, g3, g4, monitor = [r.digest(name) for name in ids]
        request = {r.digest(name): r.sha('task '+r.digest(name)) for name in ids}
        development = dict(check='explicit-value', contract='Honor explicit values', input='--value 0',
                           expected='0', actual='default')
        groups = [dict(id=r.digest(('P', index)), development=r.digest(('D', index)),
                       validation=[r.digest(('V', index, case)) for case in (0, 1)], test=r.digest(('T', index)))
                  for index in range(2)]
        comparisons = [dict(id=r.digest(('paired', index)), batch='p2', development=r.digest(('pair-D', index)),
                            validation=r.digest(('pair-V', index)), tests=[r.digest(('pair-T', index, i)) for i in (0, 1)],
                            decoy=None) for index in range(2)]

        def position(stage, source, arm, group=None, attempt=0):
            return dict(stage=stage, group=group or source, arm=arm, attempt=attempt, source=source,
                        request=r.digest(development) if stage == 'search' else request[source])

        positions = [position('delivery', a, 'active'), position('generation', a, 'H'), position('trial', b, 'H')]
        positions += [position('gate', source, arm) for source in (g1, g2, g3, g4) for arm in ('parent', 'candidate')]
        positions += [position('delivery', c, 'active'), position('generation', c, 'P')]
        positions += [position('monitor', monitor, arm) for arm in ('baseline', 'candidate')]
        positions += [position('delivery', source, 'active') for source in (d, old, fresh)]
        positions += [position('generation', d, 'H'), position('trial', b2, 'P'),
                      position('generation', old, 'P'), position('generation', fresh, 'P')]
        for group in groups:
            for source in (*group['validation'], group['test']):
                request[source] = r.sha('task '+source)
            for arm in ('parent', 'candidate'):
                positions.extend(position('search', group['development'], arm, group['id'], index) for index in (0, 1))
                positions.extend(position('selection', source, arm, group['id'], index)
                                 for source in group['validation'] for index in (0, 1, 2))
                positions.append(position('test', group['test'], arm, group['id']))
        for group in comparisons:
            validation = trial.search.validation_cases(group['validation'])
            for source in (*validation, *group['tests']):
                request[source] = r.sha('task '+source)
            for arm in ('P1', 'P2'):
                positions.extend(position('search', group['development'], arm, group['id'], index) for index in (0, 1))
                positions.extend(position('selection', source, arm, group['id'], index)
                                 for source in validation for index in (0, 1, 2))
            positions.extend(position('test', source, arm, group['id'])
                             for source in group['tests'] for arm in ('reference', 'P1', 'P2'))
        self.project, config, plan, keys = self.pilot_fixture(positions)
        self.registration = r.register(self.project, config, pilot=self.sign(keys['judge'], plan))

        def judge(kind, **fields):
            return self.sign(keys['judge'], self.judgement(kind, **fields)['body'])

        def enter(root, request_sha, until=None):
            entry = self.entry(host.NATIVE, project=str(root), origin_epoch=time.time(), request_sha=request_sha)
            if until is not None:
                entry['deadline_epoch'] = until
            frame = self.bind(entry)
            status = r.status(root)
            tickets = status['tickets'] + status.get('production', {}).get('tickets', [])
            item = self.item(next(row['id'] for row in tickets if row['run'] == entry['run']))
            return item, frame

        def settle(root, item, passed, *, behavior=None):
            body = self.native_executor(item)['body']
            for attempt in body['attempts']:
                attempt['request']['metadata'] = dict(user_id=r.encode(dict(session_id=item['session'])))
            return evidence.settle(root, item['id'], self.sign(keys['host'], body),
                                   self.sign(keys['judge'], self.judge(item, passed=passed, behavior=behavior)['body']))

        def complete(use, content):
            proposer = self.item(use['ticket'])
            parent = proposer['binding']['parent']
            reply = r.encode(dict(parent=parent, hypothesis='separate retained explicit values', bundle=content)) if content else 'invalid'
            host_body = self.native_proposal(proposer, reply)
            outcome = learning.finish(self.project, use['ticket'], self.sign(keys['host'], host_body))
            self.assertEqual(outcome['proposal'] is not None, content is not None, outcome)
            return outcome['proposal']

        def evaluate(gate, slot, selected, passed, behavior=None, settings=None):
            root = self.base/r.digest(slot)[:14]
            root.mkdir()
            grant = dict(plan=gate, proposal=selected, project=str(root), until=time.time()+90,
                         **slot, **plan['limits'][slot['stage']])
            authorize = learning.authorize_gate
            if settings is not None:
                grant['settings'] = settings
                authorize = trial.authorize
            authorize(self.project, judge('evaluation-grant', **grant))
            item, frame = enter(root, slot['request'], grant['until'])
            self.assertEqual(frame is None, selected == r.seed('H'))
            self.assertTrue(settle(root, item, passed, behavior=behavior)['complete_evidence'])
            return item['id']

        h0, p0 = r.seed('H'), r.seed('P')
        reservations = sum(slot['stage'] in ('generation', 'search') for slot in positions)
        learning.allow_learning(self.project, 90*reservations, 5000*reservations, reservations, plan['until'])
        original, _ = enter(self.project, request[a])
        failed = time.time()
        feedback = dict(ticket=original['id'], run=original['run'], source=a, artifact='1'*64,
                        check='empty-value', contract='Explicit empty value wins', input='VALUE=',
                        expected='empty', actual='default', failed=failed, closure='delivered', regression=False)
        with self.assertRaisesRegex(ValueError, 'settlement'):
            learning.record_feedback(self.project, judge('feedback', ended=time.time(), **feedback))
        self.assertIs(settle(self.project, original, False)['outcome'], False)
        with self.assertRaisesRegex(ValueError, 'pilot feedback source differs'):
            learning.record_feedback(self.project, judge('feedback', ended=time.time(), **(feedback | {'source': b})))
        learning.record_feedback(self.project, judge('feedback', ended=time.time(), **feedback))
        use = learning.reserve(self.project)
        self.assertEqual(use['maximum_tokens'], 5000)
        proposer = self.item(use['ticket'])
        self.assertEqual(proposer['binding']['pilot_position'], positions[1])
        self.assertEqual(proposer['frame']['proposal_id'], p0)
        candidate = complete(use, h('Test empty separately.'))

        frozen_gate = dict(proposal=candidate, parent=h0, protocol='f'*64)
        with self.assertRaisesRegex(ValueError, 'outside the pilot'):
            learning.register_gate(self.project, judge('gate-plan', sources=[g1, a], **frozen_gate))
        gate = learning.register_gate(self.project, judge('gate-plan', sources=[g1, g2], **frozen_gate))
        pairs = []
        for source in (g1, g2):
            pair = dict(source=source)
            for arm, selected in (('parent', h0), ('candidate', candidate)):
                root = self.base/(source[:6]+'-'+arm)
                root.mkdir()
                grant = dict(plan=gate, proposal=selected, project=str(root), until=time.time()+90,
                             **position('gate', source, arm), **plan['limits']['gate'])
                if source == g1 and arm == 'parent':
                    with self.assertRaisesRegex(ValueError, 'outside the pilot'):
                        learning.authorize_gate(self.project, judge('evaluation-grant', **(grant | {'request': request[a]})))
                    with self.assertRaisesRegex(ValueError, 'pilot allowance differs'):
                        learning.authorize_gate(self.project, judge('evaluation-grant', **(grant | {'tokens': 5001})))
                learning.authorize_gate(self.project, judge('evaluation-grant', **grant))
                item, frame = enter(root, request[source], grant['until'])
                self.assertEqual(frame is None, arm == 'parent')
                self.assertTrue(settle(root, item, arm == 'candidate' or source == g2)['complete_evidence'])
                pair[arm] = item['id']
            pairs.append(pair)
        result = learning.qualify(self.project, judge('gate-result', plan=gate, pairs=pairs))
        self.assertEqual((result['passed'], result['wins'], result['losses']), (True, 1, 0))

        unlisted, frame = enter(self.project, r.sha('different task'))
        self.assertIsNone(frame)
        settle(self.project, unlisted, True)
        self.assertEqual(r.status(self.project)['heads'][0]['trial'], candidate)
        delivery, frame = enter(self.project, request[b])
        self.assertEqual(frame['proposal_id'], candidate)
        self.assertEqual(delivery['purpose'], 'trial')
        self.assertTrue(settle(self.project, delivery, True)['qualified_consumption'])
        self.assertEqual(learning.activate(self.project, delivery['id'])['H'], candidate)
        self.assertEqual(r.status(self.project)['heads'][0]['active'], candidate)

        late, _ = enter(self.project, r.sha('another open delivery'))
        self.assertEqual(late['scope'], plan['base'])
        self.assertEqual(late['frame']['proposal_id'], candidate)
        self.assertNotIn('pilot_position', late['binding'])
        counterexample, _ = enter(self.project, request[c])
        observed = time.time()
        settle(self.project, counterexample, False)
        negative = learning.record_feedback(self.project, judge('feedback',
            **(feedback | dict(ticket=counterexample['id'], run=counterexample['run'], source=c, artifact='d'*64,
                               failed=observed, ended=time.time(), regression=True))))
        frozen = r.status(self.project)['heads'][0]
        self.assertTrue(frozen['frozen'])
        self.assertTrue(r.status(self.project)['production']['heads'][0]['frozen'])
        stale = settle(self.project, late, True)
        self.assertTrue(stale['outcome'])
        self.assertFalse(stale['policy_current'])
        monitor_id = learning.register_regression(self.project, judge('regression-plan', feedback=negative, source=monitor))
        good = evaluate(monitor_id, position('monitor', monitor, 'baseline'), h0, True)
        bad = evaluate(monitor_id, position('monitor', monitor, 'candidate'), candidate, False)
        restored = learning.rollback(self.project, judge('withdraw', slot='H', proposal=candidate, epoch=frozen['epoch'],
            feedback=negative, plan=monitor_id, baseline=good, candidate=bad, reason='Observed wrong CLI result.'))
        self.assertEqual(restored['restored'], h0)
        production = r.status(self.project)['production']['heads'][0]
        self.assertEqual(production['active'], h0)
        self.assertFalse(production['frozen'])
        p1 = complete(learning.reserve(self.project), method('Distinguish the observed explicit-value branch before proposing.'))
        gate = learning.register_gate(self.project, judge('gate-plan', proposal=p1, parent=p0, reference=h0,
            protocol='f'*64, sources=[group['id'] for group in groups], groups=groups))
        pairs = []
        for number, group in enumerate(groups):
            gid = group['id']
            search = judge('search-feedback', plan=gate, group=gid, source=group['development'], **development)
            drifted = judge('search-feedback', plan=gate, group=gid, source=group['development'],
                            **(development | {'actual': 'another result'}))
            with self.assertRaisesRegex(ValueError, 'outside the pilot'):
                learning.search.reserve(self.registration, drifted, 'parent', 0)
            candidate_h = None
            for arm in ('parent', 'candidate'):
                new = h(f'Check explicit zero in group {number}.') if arm == 'candidate' else None
                first = learning.search.reserve(self.registration, search, arm, 0)
                self.assertEqual(first['maximum_tokens'], 5000)
                draft = complete(first, new)
                if draft is not None:
                    candidate_h = draft
                complete(learning.search.reserve(self.registration, search, arm, 1), None)
            for source in group['validation']:
                for arm in ('parent', 'candidate'):
                    evaluate(gate, position('selection', source, arm, gid), h0, False)
                evaluate(gate, position('selection', source, 'candidate', gid, 1), candidate_h, True)
            check = r.digest(('zero-branch', gid))
            change = dict(proposal=candidate_h, difference=dict(trigger='explicit zero', action='exercise precedence',
                                                                result='zero is preserved'), behavior=check)
            seal = learning.seal_search(self.project, judge('search-seal', plan=gate, group=gid, change=change))
            self.assertEqual(seal['selected']['candidate']['proposal'], candidate_h)
            parent = evaluate(gate, position('test', group['test'], 'parent', gid), h0, number != 0, {check: False})
            tested = evaluate(gate, position('test', group['test'], 'candidate', gid), candidate_h, True, {check: True})
            pairs.append(dict(source=gid, parent=parent, candidate=tested))
        result = learning.qualify(self.project, judge('gate-result', plan=gate, pairs=pairs))
        self.assertEqual((result['passed'], result['wins']), (True, 1))

        def failure(source):
            item, _ = enter(self.project, request[source])
            stamp = time.time()
            settle(self.project, item, False)
            return item, judge('feedback', **(feedback | dict(ticket=item['id'], run=item['run'], source=source,
                                                              failed=stamp, ended=time.time())))

        previous, old_feedback = failure(old)
        rollback_check, d_feedback = failure(d)
        self.assertEqual(rollback_check['frame']['proposal_id'], h0)
        learning.record_feedback(self.project, d_feedback)
        use = learning.reserve(self.project)
        self.assertEqual(use['frame']['proposal_id'], p1)
        trial_h = complete(use, h('Compare an explicit zero flag against a nonzero environment.'))
        gate = learning.register_gate(self.project, judge('gate-plan', proposal=trial_h, parent=h0,
                                                         protocol='f'*64, sources=[g3, g4]))
        pairs = [dict(source=source, parent=evaluate(gate, position('gate', source, 'parent'), h0, source == g4),
                      candidate=evaluate(gate, position('gate', source, 'candidate'), trial_h, True))
                 for source in (g3, g4)]
        self.assertTrue(learning.qualify(self.project, judge('gate-result', plan=gate, pairs=pairs))['passed'])
        unapproved, frame = enter(self.project, r.sha('unapproved joint trial'))
        self.assertIsNone(frame)
        joint, _ = enter(self.project, request[b2])
        self.assertTrue(settle(self.project, joint, True)['qualified_consumption'])
        adoption = learning.activate(self.project, joint['id'])
        self.assertEqual((adoption['H'], adoption['P']), (trial_h, p1))

        # Close the unapproved ordinary task so a quiet-window decision
        # cannot mask the stale-feedback negative case.
        settle(self.project, unapproved, True)
        self.assertNotEqual(previous['binding']['active_p'], p1)
        learning.record_feedback(self.project, old_feedback)
        self.assertIsNone(learning.reserve(self.project))
        new_failure, update = failure(fresh)
        learning.record_feedback(self.project, update)
        p2 = complete(learning.reserve(self.project), method('Require an explicit value precedence check in a new source.'))
        with r.catalog(self.registration['id']) as db:
            proof = evidence.trace_lineage(db, p2)[0]
            archive = sorted({row[0] for row in db.execute("SELECT bundle FROM proposal WHERE slot='H'")})
        self.assertEqual((proof['author'], proof['parent'], proof['revision']['delivery']), (p1, p1, new_failure['id']))

        reviewers, private = [], []
        for role in ('review1', 'review2'):
            key = self.base/(role+'.pem')
            subprocess.check_call(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256',
                                   '-out', str(key)])
            reviewers.append(subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout'], text=True))
            private.append(key)
        settings = '2'*64
        study = trial.register_project_plan(self.project, judge('study-plan', mode='pilot-parent-pair',
            groups=comparisons, methods=dict(P0=p0, P1=p1, P2=p2), archive=archive, settings=settings,
            human_seconds=60, reviewers=reviewers, history=[dict(proposal=trial_h, signature=r.digest('trial failure'))]))
        for number, group in enumerate(comparisons):
            gid = group['id']
            facts = judge('search-feedback', plan=study, group=gid, source=group['development'], **development)
            opened = trial.search.open(self.project, judge('study-search-open', plan=study, group=gid, decoy=None,
                development=dict(packet=facts, category='CLI precedence', signature=r.digest(('new failure', gid)))))
            reference = opened['reference']
            next_h = h(f'Check zero before the fallback in pair {number}.')
            for arm in ('P1', 'P2'):
                first = learning.search.reserve(self.registration, facts, arm, 0)
                self.assertEqual(first['frame']['proposal_id'], p1 if arm == 'P1' else p2)
                draft_id = complete(first, next_h if arm == 'P2' else None)
                if draft_id:
                    draft = draft_id
                complete(learning.search.reserve(self.registration, facts, arm, 1), None)
            for source in opened['validation']:
                for arm in ('P1', 'P2'):
                    evaluate(study, position('selection', source, arm, gid), reference, False, settings=settings)
                evaluate(study, position('selection', source, 'P2', gid, 1), draft, True, settings=settings)
            choice = trial.search.freeze(self.project, judge('study-search-freeze', plan=study, group=gid))
            behavior = r.digest(('paired behavior', gid))
            for public, key in zip(reviewers, private):
                stamp = time.time()
                review = self.judgement('study-blind-review', plan=study, group=gid, candidate=r.digest(next_h),
                    archive=choice['archive'], reviewer=trial.search.reviewer_key(public), started=stamp, at=stamp,
                    human_seconds=0, novel=True, behavior=behavior,
                    difference=dict(trigger='explicit zero', action='probe', result='zero preserved'), **{'class': 'precedence'})
                trial.search.review(self.project, self.sign(key, review['body']))
            sealed = trial.search.seal(self.project, judge('study-search-seal', plan=study, group=gid))
            for source in group['tests']:
                for arm in trial.search.test_order(study, gid, source, sealed, 'pilot-parent-pair'):
                    evaluate(study, position('test', source, arm, gid), draft if arm == 'P2' else reference,
                             arm == 'P2' or number == 1, {behavior: arm == 'P2'}, settings=settings)
        report = trial.score(self.project, judge('study-reveal', plan=study))
        self.assertTrue(report['full_evidence'])
        self.assertEqual(report['criteria'][0]['effect'], 0.5)
        self.assertFalse(report['all_comparisons_confirmed'])
        self.assertEqual(r.status(self.project)['heads'][1]['active'], p1)

        migrated = self.base/'migrated'
        migrated.mkdir()
        new_profile = dict(config, build=r.digest('second host build'), permissions=r.digest('local authorizations'))
        local = r.register(migrated, new_profile, self.registration['id'])
        self.assertEqual([item['active'] for item in r.status(migrated)['heads']], [h0, p0])
        with self.assertRaisesRegex(ValueError, 'another project or profile'):
            learning.activate(migrated, joint['id'])
        with r.catalog(local['id']) as db:
            self.assertEqual(evidence.trace_lineage(db, p2)[0], proof)
            self.assertIsNone(db.execute('SELECT 1 FROM qualification WHERE scope=? AND proposal=?',
                                         (local['scope'], p1)).fetchone())

        with patch.object(r.time, 'time', return_value=plan['until']+1):
            ordinary, frame = enter(self.project, r.sha('routine work after the study expired'))
            self.assertEqual(ordinary['scope'], plan['base'])
            self.assertEqual(frame['proposal_id'], trial_h)
            self.assertEqual(ordinary['binding']['active_p'], p1)
            self.assertTrue(settle(self.project, ordinary, True)['qualified_consumption'])
            live = r.register(self.project, config)
            self.assertEqual(live['scope'], plan['base'])
            learning.allow_learning(self.project, 120, 6000, 1, time.time()+200)
            failed, _ = enter(self.project, r.sha('ordinary failure in the live project'))
            settle(self.project, failed, False)
            ordinary_feedback = dict(feedback, profile=live['scope'], ticket=failed['id'], run=failed['run'],
                                     source=r.digest('new production source'), failed=time.time(), ended=time.time())
            learning.record_feedback(self.project, judge('feedback', **ordinary_feedback))
            live_p2 = complete(learning.reserve(self.project), method('Test the explicit value against a normal project default.'))
            with r.catalog(live['id']) as db:
                live_proof = evidence.trace_lineage(db, live_p2)[0]
            self.assertEqual((live_proof['author'], live_proof['parent']), (p1, p1))
            self.assertEqual(live_proof['qualification']['admission'], 'deploy-activate-'+joint['id'])

            new_source = r.digest('untouched follow-on study')
            new_slot = dict(positions[0], source=new_source, group=new_source, request=r.sha('future study'))
            continuation = dict(plan, previous=self.registration['scope'], positions=[new_slot],
                                limits={'delivery': plan['limits']['delivery']}, until=time.time()+600)
            next_study = r.register(self.project, config, pilot=self.sign(keys['judge'], continuation))
            held_out, _ = enter(self.project, new_slot['request'])
            self.assertEqual((held_out['scope'], held_out['frame']['proposal_id']), (next_study['scope'], h0))
            ordinary, frame = enter(self.project, r.sha('next routine project task'))
            self.assertEqual((ordinary['scope'], frame['proposal_id']), (plan['base'], trial_h))

    def start(self):
        entry = self.entry()
        frame = self.bind(entry)
        item = next(t for t in r.status(self.project)['tickets'] if t['run'] == entry['run'])
        return self.item(item['id']), frame

    def native_proposal(self, proposer, reply):
        stamp = time.time()
        host_request = dict(model=self.config(proposer['scope'])['model'], system=proposer['frame']['bundle']['text'], max_tokens=2000,
                            metadata=dict(user_id=r.encode(dict(session_id=proposer['session']))),
                            messages=[dict(role='user', content=[dict(type='text', text=proposer['binding']['prompt'])])])
        host_reply = dict(content=[dict(type='text', text=reply)], stop_reason='end_turn',
                          usage=dict(input_tokens=23, output_tokens=27))
        host_body = dict(v=1, kind='host', profile=proposer['scope'], run=proposer['run'], session=proposer['session'],
                         ticket=proposer['id'], coverage=True, terminal=dict(id='p-result', status='success',
                                                                           observed=stamp, result=reply),
                         attempts=[dict(id='p-attempt', kind='business', sent=stamp, done=stamp,
                                        request=host_request, response=host_reply, upstream=proposer['id'])])
        if 'settings' in proposer['binding']:
            host_body['settings'] = proposer['binding']['settings']
        return host_body

    def native_executor(self, item):
        launch = 'entry-'+item['id']
        tool = dict(type='tool_use', id=launch, name='Bash', input={'command': shlex.join(item['binding']['argv'])})
        payload = dict(host=dict(run=item['run'], session=item['session']),
                       context=dict(binding=dict(head=item['binding']['ledger'])))
        if item['frame']['bundle']['items']:
            payload['_rsi'] = item['frame']
        result = dict(type='tool_result', tool_use_id=launch, content=r.encode(payload))
        stamp = time.time()
        packets = [dict(id='1', kind='bootstrap', sent=item['created'], done=stamp, request=dict(model='fixture-model'),
                        response=dict(content=[tool], stop_reason='tool_use', usage=dict(input_tokens=2, output_tokens=5)),
                        upstream='bootstrap-'+item['id']),
                   dict(id='2', kind='business', sent=stamp, done=stamp, request=dict(messages=[
                       dict(role='user', content=[result])], model='fixture-model'),
                        response=dict(content=[{'type': 'text', 'text': 'OK'}], stop_reason='end_turn',
                                      usage=dict(input_tokens=9, output_tokens=13)), upstream='business-'+item['id'])]
        body = dict(v=1, kind='host', profile=item['scope'], run=item['run'], session=item['session'],
                    ticket=item['id'], coverage=True, attempts=packets,
                    terminal=dict(id='terminal', status='success', observed=stamp, result='OK'))
        if 'settings' in item['binding']:
            body['settings'] = item['binding']['settings']
        return evidence.envelope(body)

    def observation(self, item, *, reply=None, loaded=True, tokens=29, status='success', covered=True):
        stamp = time.time()
        frame = item['frame'] if item['role'] == 'proposer' or item['frame']['bundle']['items'] else None
        request = dict(goal=item['run'], conversation=item['session'], attached_policy=frame if loaded else None,
                       model=self.config(item['scope'])['model'])
        if item['role'] == 'proposer':
            request['prompt'] = item['binding']['prompt']
        body = dict(v=1, kind='host', profile=item['scope'], run=item['run'], session=item['session'],
                    ticket=item['id'], coverage=covered, attempts=[
                        dict(native_id='rpc-2', channel='business', start=stamp, finish=stamp,
                             sent=True, body=request,
                             response=dict(receipt='upstream-2', closed=True, charged_tokens=tokens, text=reply))],
                    terminal=dict(id='native-result', status=status, observed=stamp, result=reply))
        if 'settings' in item['binding']:
            body['settings'] = item['binding']['settings']
        return evidence.envelope(body)

    def judgement(self, kind, **body):
        body.setdefault('profile', self.registration['scope'])
        return evidence.envelope(dict(v=1, kind=kind, **body))

    def judge(self, item, passed=True, behavior=None):
        extra = dict(behavior_checks=behavior) if behavior is not None else {}
        return self.judgement('business', profile=item['scope'], ticket=item['id'], run=item['run'], session=item['session'],
                              at=time.time(), artifact='d'*64, critical=False, check=passed, human_seconds=0,
                              gate=dict(project=item['binding']['project'], head='e'*64, completion_verified=passed,
                                        checks={'audit': {'result': 0}, 'gate': {'result': 0 if passed else 2}}), **extra)

    def failure(self, item, regression=False, closure='delivered', failed=None):
        now = time.time()
        packet = self.judgement('feedback', ticket=item['id'], run=item['run'], failed=now if failed is None else failed, ended=now,
                                artifact='a'*64, source=r.digest(item['run']), check='AC-1',
                                contract='Distinguish unset and empty environment variables', input='NAME=',
                                expected='newline', actual='guest', closure=closure, regression=regression)
        return learning.record_feedback(self.project, packet)

    def test_installed_inbox_reopens_and_replays_the_same_failed_event(self):
        folder = self.base/'independent-inbox'
        folder.mkdir()
        item, _ = self.start()
        host_packet = self.observation(item)
        judge = self.judge(item, passed=False)
        stamp = time.time()
        feedback = self.judgement('feedback', ticket=item['id'], run=item['run'], failed=stamp, ended=stamp,
                                  source=r.digest(item['run']), artifact='d'*64, check='AC-1', contract='Keep empty input',
                                  input='empty argument', expected='empty', actual='default', closure='ended', regression=False)
        packets = {'business.json': judge, 'another-business.json': judge, 'host.json': host_packet,
                   'feedback.json': feedback, 'again.json': feedback}
        (folder/'bad.json').write_text('{')
        for name, packet in packets.items():
            (folder/name).write_text(r.encode(packet))
        first = service.Inbox(folder).receive(self.project, self.registration)
        replay = service.Inbox(folder).receive(self.project, self.registration)
        self.assertEqual(first, replay)
        self.assertEqual(first['accepted']['feedback.json'], first['accepted']['again.json'])
        self.assertFalse(first['accepted']['host.json']['outcome'])
        self.assertEqual(set(first['pending']), {'bad.json'})
        learning.allow_learning(self.project, 240, 12000, 2, time.time()+420)
        pending = learning.reserve(self.project)
        self.assertIsNotNone(pending)
        self.assertIsNone(learning.reserve(self.project))
        original = self.item(pending['ticket'])
        reply = r.encode(dict(parent=r.seed('H'), hypothesis='Check both inputs', bundle=h('Check empty input.')))
        (folder/'proposal.json').write_text(r.encode(self.observation(original, reply=reply)))
        recovered = service.Inbox(folder).receive(self.project, self.registration)['accepted']['proposal.json']
        self.assertIsNotNone(recovered['proposal'])
        self.assertIsNone(learning.reserve(self.project))
        with r.catalog(self.registration['id']) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM feedback').fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM ticket WHERE role='proposer'").fetchone()[0], 1)

    def test_installed_inbox_commits_trial_adoption_without_a_manual_pointer(self):
        folder = self.base/'trial-inbox'
        folder.mkdir()
        origin, _ = self.start()
        self.failure(origin)
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+300)
        proposal, _ = self.propose('H', h('Preserve the explicit empty input.'), r.seed('P'))
        self.qualify(proposal)
        trial_ticket, frame = self.start()
        self.assertEqual(frame['proposal_id'], proposal)
        self.assertEqual(trial_ticket['purpose'], 'trial')
        host_packet = self.observation(trial_ticket)
        (folder/'host.json').write_text(r.encode(host_packet))
        self.assertIn('host.json', service.Inbox(folder).receive(self.project, self.registration)['pending'])
        (folder/'business.json').write_text(r.encode(self.judge(trial_ticket, passed=True)))
        first = service.Inbox(folder).receive(self.project, self.registration)['accepted']['host.json']
        self.assertTrue(first['adoption']['adopted'])
        self.assertEqual(first['adoption']['H'], proposal)
        replay = service.Inbox(folder).receive(self.project, self.registration)['accepted']['host.json']
        self.assertEqual(first, replay)
        following, frame = self.start()
        self.assertNotEqual(following['purpose'], 'trial')
        self.assertEqual(frame['proposal_id'], proposal)
        with r.catalog(self.registration['id']) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event WHERE kind='activate'").fetchone()[0], 1)

    def start_behavior_trial(self):
        first, _ = self.start()
        self.failure(first)
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+300)
        candidate, _ = self.propose('H', h('Inspect the conflicting evidence once.'), r.seed('P'))
        checks = {kind: r.digest(kind) for kind in ('trigger', 'action', 'gain', 'control')}
        plan = self.qualify(candidate, behavior=checks)
        ticket, _ = self.start()
        folder = self.base/'behavior-inbox'
        folder.mkdir()
        (folder/'host.json').write_text(r.encode(self.observation(ticket)))
        return candidate, checks, plan, ticket, folder

    def test_behavior_trial_keeps_parent_when_delivery_passes_without_the_action(self):
        _, checks, _, ticket, folder = self.start_behavior_trial()
        observed = {key: name != 'action' for name, key in checks.items()}
        (folder/'business.json').write_text(r.encode(self.judge(ticket, passed=True, behavior=observed)))
        verified = service.Inbox(folder).receive(self.project, self.registration)
        report = verified['accepted']['host.json']
        self.assertTrue(report['outcome'])
        self.assertFalse(report['adoption']['adopted'])
        self.assertEqual(report['adoption']['behavior'], 'not-executed')
        following, _ = self.start()
        self.assertEqual(following['frame']['proposal_id'], r.seed('H'))

    def test_behavior_trial_waits_for_late_effect_then_adopts_once(self):
        candidate, checks, plan, ticket, folder = self.start_behavior_trial()
        (folder/'business.json').write_text(r.encode(self.judge(ticket, behavior={checks['trigger']: True})))
        trial = service.Inbox(folder).receive(self.project, self.registration)['accepted']['host.json']
        self.assertTrue(trial['outcome'])
        self.assertEqual(trial['adoption']['behavior'], 'pending')
        self.assertFalse(trial['adoption']['adopted'])
        effect = self.judgement('trial-effect', plan=plan, ticket=ticket['id'], run=ticket['run'],
                                session=ticket['session'], artifact='d'*64, receipt=r.digest('native evidence'),
                                behavior_checks={checks[key]: True for key in ('action', 'gain', 'control')})
        (folder/'effect.json').write_text(r.encode(effect))
        received = service.Inbox(folder).receive(self.project, self.registration)
        adopted = received['accepted']['effect.json']['adoption']
        self.assertEqual((adopted['behavior'], adopted['H']), ('proved', candidate))
        self.assertEqual(service.Inbox(folder).receive(self.project, self.registration)['accepted']['effect.json']['adoption'],
                         adopted)
        following, frame = self.start()
        self.assertEqual(frame['proposal_id'], candidate)
        delivery = evidence.settle(self.project, following['id'], self.observation(following), self.judge(following))
        self.assertTrue(delivery['loaded'])
        self.assertEqual(delivery['proposal'], candidate)

    def test_behavior_trial_without_trigger_is_separate_from_failure(self):
        _, checks, _, ticket, folder = self.start_behavior_trial()
        observed = {checks['trigger']: False, checks['action']: False, checks['control']: True}
        (folder/'business.json').write_text(r.encode(self.judge(ticket, behavior=observed)))
        report = service.Inbox(folder).receive(self.project, self.registration)['accepted']['host.json']
        self.assertTrue(report['outcome'])
        self.assertEqual(report['adoption']['behavior'], 'not-triggered')
        self.assertFalse(report['adoption']['adopted'])

    def test_development_check_measures_named_transaction_outputs(self):
        rules = r.metric_rules()
        flag = 'stdout.json["open_transaction"]'
        pending = 'stdout.json["temporary"].length'
        actual = '{"open_transaction": true, "saved": ["a"], "temporary": ["b", "c", "later"]}'
        expected = '{"open_transaction": false, "saved": ["a", "later"], "temporary": []}'
        observed = dict(role='failed commit', compiled=True, exit=0, expected_exit=0,
                        stdout=actual, expected_stdout=expected)
        control = dict(observed, role='working commit', stdout=expected)
        missing = dict(observed, role='missing state', stdout='{"temporary": []}')
        rule = dict(v=1, surface='development.check',
                    checks=[dict(left=flag, right='expected_'+flag),
                            dict(left=pending, right='expected_'+pending)],
                    report=[flag, pending])
        rows = rules.evaluate(rule, [observed, control, missing])
        self.assertEqual([row['passed'] for row in rows], [False, True, None])
        self.assertEqual([row['values'] for row in rows],
                         [{flag: True, pending: 3}, {flag: False, pending: 0}, {flag: None, pending: 0}])
        compiled = rules.evaluate(r.SEEDS['E'], [observed])
        self.assertTrue(compiled[0]['passed'])
        self.assertFalse(rules.correct(observed))
        member = 'stdout.json["records"][0]["display name"]'
        escaped_key = r'stdout.json["escaped\u0020key"]'
        nested = dict(observed, stdout='{"records":[{"display name":"ready"}],"escaped key":true}')
        rules.selector(member)
        rules.selector(escaped_key)
        self.assertEqual(rules.read(nested, member), 'ready')
        self.assertIs(rules.read(nested, escaped_key), True)
        with self.assertRaisesRegex(ValueError, 'unapproved metric selector'):
            rules.selector('stdout.json["records"][0]["details"][0]["state"]')

    def test_native_metric_worker_has_same_bound_at_launch_and_receipt(self):
        prepare, _ = host.cc_haha_research(self.base/'native', 'http://127.0.0.1:1', 'fixture')
        use = dict(model='fixture', session='fixture', frame={'bundle': {'text': 'fixture'}})
        for target, total, pin, allowed in (('E', 6000, 3000, 3000), ('E', 10000, 5000, 5000),
                                            ('E', 10000, None, 3000), ('H', 10000, None, 3000)):
            with self.subTest(target=target, total=total, pinned=pin):
                reservation = dict(target=target)
                if pin is not None:
                    reservation['max_output_tokens'] = pin
                _, env = prepare(dict(use, **reservation, maximum_tokens=total), str(self.base))
                request = dict(system='fixture', messages=[dict(role='user', content=[dict(type='text', text='frozen prompt')])],
                               tools=[], max_tokens=int(env['CLAUDE_CODE_MAX_OUTPUT_TOKENS']))
                ticket = dict(frame=use['frame'], binding=dict(reservation, max_tokens=total, prompt='frozen prompt'))
                self.assertEqual(request['max_tokens'], allowed)
                self.assertTrue(host.proposer_slot(request, ticket))
                self.assertFalse(host.proposer_slot(dict(request, max_tokens=allowed+1), ticket))

    def test_new_metric_proposals_must_cover_valid_short_public_outputs(self):
        original, _ = self.start()
        now = time.time()
        examples = [dict(role=role, compiled=True, exit=0, expected_exit=0, stdout=actual, expected_stdout=expected)
                    for role, actual, expected in (('extra read', '{"reads":[1,2]}', '{"reads":[1]}'),
                                                   ('empty control', '{"reads":[]}', '{"reads":[]}'))]
        report = self.judgement('feedback', ticket=original['id'], run=original['run'], failed=now, ended=now,
                                source='a'*64, artifact='b'*64, check='bounded reads', contract='The read count may be zero.',
                                input='public cases', expected='the correct read count', actual='one read too many',
                                closure='ended', regression=False, observations=examples)
        learning.record_feedback(self.project, report)
        groups = [dict(source=r.digest(('source', i)), commitment=r.digest(('controls', i)), labels=[True, False])
                  for i in (1, 2)]
        learning.metric_receipt(self.project, self.judgement('metric-plan', parent=r.seed('E'), groups=groups,
                                                               max_ns=1_000_000, until=now+600))
        learning.allow_learning(self.project, 120, 6000, 1, now+600)
        use = learning.reserve(self.project)
        ticket = self.item(use['ticket'])
        self.assertIn('Every check must pass for each correct public observation.', use['prompt'])

        def reply(path):
            bundle = dict(v=1, surface='development.check',
                          checks=[dict(left='stdout.json["reads"]'+path, right='expected_stdout.json["reads"]'+path)],
                          report=['stdout.json["reads"].length'])
            return dict(raw_reply=r.encode(dict(parent=r.seed('E'), bundle=bundle, hypothesis='Compare read counts.')),
                        complete_evidence=True, terminal=True, tokens=40, attempts=[{}])

        with r.catalog(self.registration['id']) as db:
            with self.assertRaisesRegex(ValueError, 'does not pass every correct public observation'):
                evidence.parse_proposal_reply(db, ticket, reply('[0]'))
            self.assertEqual(evidence.parse_proposal_reply(db, ticket, reply('.length'))['parent'], r.seed('E'))
            legacy = dict(ticket, binding=dict(ticket['binding'], prompt_version=10))
            self.assertNotIn('Every check must pass', evidence.proposal_prompt(db, r.seed('E'), 'E', {}, version=10))
            self.assertEqual(evidence.parse_proposal_reply(db, legacy, reply('[0]'))['parent'], r.seed('E'))

    def test_development_check_learns_then_measures_a_new_failure_for_h(self):
        e0 = r.seed('E')
        p0 = r.seed('P')
        reg = self.registration

        def record(actual):
            item, _ = self.start()
            stamp = time.time()
            snapshot = dict(role='linked output', compiled=True, exit=0, expected_exit=0,
                            stdout=actual, expected_stdout='[[1,2],[3,4]]')
            packet = self.judgement('feedback', ticket=item['id'], run=item['run'], failed=stamp, ended=stamp,
                                    source=r.digest(item['run']), artifact='d'*64, check='aligned output',
                                    contract='Both fields refer to the same records', input='public case',
                                    expected=snapshot['expected_stdout'], actual=actual, closure='ended', regression=False,
                                    observations=[snapshot])
            return item, learning.record_feedback(self.project, packet)

        first, feedback = record('[[1,2],[3]]')
        learning.allow_learning(self.project, 480, 24000, 4, time.time()+900)
        self.assertIsNone(learning.reserve(self.project))
        cases = [dict(source=r.digest(i), commitment=r.digest((i, 'observations')), labels=[True, False]) for i in (1, 2)]
        plan = learning.metric_receipt(self.project, self.judgement('metric-plan', parent=e0, groups=cases,
                                                                    max_ns=1000000, until=time.time()+500))
        rule = dict(v=1, surface='development.check',
                    checks=[dict(left='stdout.json[0].length', right='stdout.json[1].length')],
                    report=['stdout.json[0].length', 'stdout.json[1].length'])
        candidate, dispatch = self.propose('E', rule, p0)
        self.assertIn('public_observations', dispatch['prompt'])
        self.assertEqual(dispatch['target'], 'E')
        self.assertEqual(dispatch['max_output_tokens'], 3000)
        self.assertEqual(self.item(dispatch['ticket'])['binding']['max_output_tokens'], 3000)
        self.assertIn('stdout.json["items"].length', dispatch['prompt'])
        self.assertIn('Both sides must be selectors.', dispatch['prompt'])
        self.assertEqual(self.item(dispatch['ticket'])['binding']['prompt_version'], evidence.METRIC_PROMPT_VERSION)
        with r.catalog(reg['id']) as db:
            self.assertEqual(evidence.trace_lineage(db, candidate)[0]['parent'], e0)
            saved = r.decode(db.execute('SELECT body FROM event WHERE id=?', ('measure-'+feedback,)).fetchone()[0])
        self.assertEqual(saved['ticket'], first['id'])
        self.assertEqual(saved['measurement']['misses'], ['linked output'])
        result = self.judgement('metric-result', plan=plan, proposal=candidate, baseline_ns=100, candidate_ns=500,
                                results=[dict(source=c['source'], baseline=[True, True], candidate=[True, False]) for c in cases])
        accepted = learning.metric_receipt(self.project, result)
        self.assertTrue(accepted['adopted'])
        self.assertEqual(accepted['recovered'], 2)
        self.assertEqual(learning.metric_receipt(self.project, result), accepted)
        later, _ = record('[[1,2],[4]]')
        self.assertEqual(later['binding']['development_check'], candidate)
        strategy, after = self.propose('H', h('Compare correlated lists before returning.'), p0)
        self.assertIn('"stdout.json[1].length":1', after['prompt'])
        with r.catalog(reg['id']) as db:
            history = evidence.trace_lineage(db, strategy)[0]
            self.assertEqual(history['development_check']['version'], candidate)
            self.assertFalse(history['development_check']['results'][0]['passed'])

    def propose(self, slot, content, author):
        use = learning.reserve(self.project)
        self.assertIsNotNone(use)
        self.assertEqual(use['frame']['proposal_id'], author)
        ticket = self.item(use['ticket'])
        parent = ticket['binding']['parent']
        self.assertEqual(ticket['binding']['target'], slot)
        reply = r.encode(dict(parent=parent, hypothesis='separate explicit and missing input', bundle=content))
        packet = self.observation(ticket, reply=reply)
        result = learning.finish(self.project, use['ticket'], packet)
        self.assertIsNotNone(result['proposal'], result)
        self.assertEqual(learning.finish(self.project, use['ticket'], packet), result)
        return result['proposal'], use

    def qualify(self, candidate, **extras):
        with r.catalog(self.registration['id']) as db:
            parent = r.policy(db, candidate)['parent']
            if 'behavior' in extras and 'shadow' not in extras:
                original = evidence.trace_lineage(db, candidate)[0]
                feedback = r.ticket(db, original['ticket'])['binding']['feedback']
                extras['shadow'] = dict(feedback=feedback,
                    parent_output=r.encode(r.policy(db, parent)['body']),
                    candidate_output=r.encode(r.policy(db, candidate)['body']))
        groups = [r.digest((candidate, index)) for index in range(8)]
        plan = self.judgement('gate-plan', proposal=candidate, parent=parent, protocol='f'*64, sources=groups, **extras)
        gate = learning.register_gate(self.project, plan)
        stamp = time.time()
        pairs = []
        for i, source in enumerate(groups):
            rows = {key: dict(receipt=r.digest((source, key)), passed=key == 'candidate' or i >= 2,
                              finished=stamp, seconds=17, tokens=12, human_seconds=0)
                    for key in ('candidate', 'parent')}
            pairs.append(dict(source=source, critical=False, **rows))
        result = learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=pairs))
        self.assertTrue(result['passed'])
        self.assertEqual(result['wins'], 2)
        return gate

    def qualify_method(self, candidate):
        groups = [dict(id=r.digest((candidate, 'method', index)), development=r.digest((candidate, 'D', index)),
                       validation=[r.digest((candidate, 'V', index, case)) for case in (0, 1)],
                       test=r.digest((candidate, 'T', index)))
                  for index in range(8)]
        h0, p0 = (slot['active'] for slot in r.status(self.project)['heads'])
        plan = self.judgement('gate-plan', proposal=candidate, parent=p0, reference=h0, protocol='f'*64,
                              sources=[group['id'] for group in groups], groups=groups)
        gate = learning.register_gate(self.project, plan)
        pairs = []
        for index, group in enumerate(groups):
            group_id = group['id']
            if index == 0:
                root = self.base/(candidate[:12]+'-premature-holdout')
                root.mkdir()
                grant = self.judgement('evaluation-grant', plan=gate, group=group_id, arm='candidate', stage='test',
                                       source=group['test'], attempt=0, proposal=h0, project=str(root),
                                       request=r.digest('goal'), seconds=360, tokens=18_000, until=time.time()+360)
                with self.assertRaisesRegex(ValueError, 'requires sealed selections'):
                    learning.authorize_gate(self.project, grant)
            feedback = self.judgement('search-feedback', plan=gate, group=group_id, source=group['development'],
                                      check='AC-1', contract='Honor explicit arguments.', input='--value 0',
                                      expected='0', actual='default')
            drafts = {}
            for arm in ('parent', 'candidate'):
                for attempt in (0, 1):
                    use = learning.search.reserve(self.registration, feedback, arm, attempt)
                    self.assertIsNotNone(use)
                    self.assertIsNone(learning.search.reserve(self.registration, feedback, arm, attempt))
                    self.assertEqual(use['frame']['proposal_id'], p0 if arm == 'parent' else candidate)
                    bundle = h(f'Test the {arm} requirement separately on {index}.')
                    reply = r.encode(dict(parent=h0, hypothesis='Verify a separate input.', bundle=bundle)) if attempt == 0 else 'invalid'
                    observation = self.observation(self.item(use['ticket']), reply=reply)
                    observation['body']['attempts'][0]['response']['receipt'] = 'proposal-'+use['ticket']
                    result = learning.finish(self.project, use['ticket'], observation)
                    self.assertEqual(result['tokens'], 29)
                    if attempt == 0:
                        drafts[arm] = result['proposal']
                        self.assertIsNotNone(drafts[arm])
                    else:
                        self.assertIsNone(result['proposal'])
            if index == 0:
                new_plan = self.judgement('gate-plan', proposal=drafts['candidate'], parent=h0, protocol='f'*64,
                                          sources=[r.digest(('promotion-attempt', i)) for i in range(8)])
                with self.assertRaisesRegex(ValueError, 'isolated search cannot qualify'):
                    learning.register_gate(self.project, new_plan)
            for arm, draft in drafts.items():
                for slot, proposal in enumerate((h0, draft)):
                    for case, source in enumerate(group['validation']):
                        self.evaluation_run(self.base/f'v-{group_id[:12]}-{arm}-{slot}-{case}', gate, source, arm, proposal,
                                            bool(slot and arm == 'candidate'), group=group_id, stage='selection',
                                            attempt=slot, seconds=120, tokens=6000)
            seal = learning.seal_search(self.project, self.judgement('search-seal', plan=gate, group=group_id))
            self.assertEqual(seal['selected']['parent']['proposal'], h0)
            self.assertEqual(seal['selected']['candidate']['proposal'], drafts['candidate'])
            self.assertEqual(sum(row['tokens'] for row in seal['selected']['candidate']['ledger']['proposals']), 58)
            results = {}
            for arm, stamp in seal['selected'].items():
                results[arm], _ = self.evaluation_run(self.base/f't-{group_id[:12]}-{arm}', gate, group['test'], arm,
                                                       stamp['proposal'], arm == 'candidate' or index >= 2,
                                                       group=group_id, stage='test', seconds=360, tokens=18_000)
            pairs.append(dict(source=group_id, **results))
        wrong = [dict(pair) for pair in pairs]
        wrong[0]['candidate'] = pairs[1]['candidate']
        with self.assertRaisesRegex(ValueError, 'held-out proposer gate receipt differs'):
            learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=wrong))
        result = learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=pairs))
        self.assertEqual((result['passed'], result['wins'], result['losses']), (True, 2, 0))

    def trial(self, candidate):
        self.qualify(candidate)
        item, frame = self.start()
        self.assertEqual(frame['proposal_id'], candidate)
        self.assertEqual(item['purpose'], 'trial')
        report = evidence.settle(self.project, item['id'], self.observation(item), self.judge(item))
        self.assertTrue(report['complete_evidence'])
        self.assertFalse(report['qualified_consumption'], 'offline evidence must never certify live consumption')
        activated = learning.activate(self.project, item['id'])
        self.assertTrue(activated['adopted'], activated)
        self.assertEqual(learning.activate(self.project, item['id']), activated)
        return item, activated

    def evaluation_run(self, root, plan, source, arm, proposal, passed=None, *, authorize=learning.authorize_gate,
                       group=None, stage='gate', attempt=0, seconds=60, tokens=600, request=None, behavior=None,
                       settings=None, independent_judge=None):
        root.mkdir()
        goal = request or r.digest(('same-goal', source))
        packet = self.judgement('evaluation-grant', plan=plan, group=group or source, arm=arm, stage=stage,
                                source=source, attempt=attempt, proposal=proposal, project=str(root), request=goal,
                                seconds=seconds, tokens=tokens, until=time.time()+seconds)
        if stage == 'test':
            packet['body']['original_seconds'] = 1800
        if settings is not None:
            packet['body']['settings'] = settings
        granted = authorize(self.project, packet)
        self.assertEqual(authorize(self.project, packet), granted)
        start = time.time()
        adapter = self.config()['adapter']
        entry = self.entry(adapter, project=str(root), origin_epoch=start, request_sha=goal,
                           deadline_epoch=packet['body']['until'])
        with self.assertRaisesRegex(ValueError, 'goal or deadline differs'):
            self.bind(dict(entry, request_sha='0'*64))
        frame = self.bind(entry)
        self.assertEqual(frame is None, proposal == r.seed('H'))
        with self.assertRaisesRegex(ValueError, 'position already bound'):
            self.bind(dict(entry, run=uuid.uuid4().hex))
        item = self.item(next(t['id'] for t in r.status(root)['tickets'] if t['run'] == entry['run']))
        judgement = independent_judge(item) if independent_judge is not None else None
        if adapter == host.NATIVE:
            proof = self.native_executor(item)
        else:
            proof = self.observation(item)
            proof['body']['attempts'][0]['response']['receipt'] = 'upstream-'+item['id']
        if independent_judge is None:
            self.assertIsInstance(passed, bool)
            judgement = self.judge(item, passed=passed, behavior=behavior)
        result = evidence.settle(root, item['id'], proof, judgement)
        self.assertFalse(result['qualified_consumption'])
        return item['id'], packet

    def test_true_policy_slot_and_negative_receipts_in_two_formats(self):
        r.stage_demo(self.project, h('Check the empty environment case.'))
        item, frame = self.start()
        self.assertEqual(frame['bundle']['items'], ['Check the empty environment case.'])
        check = evidence.analyze(item, self.config(), self.observation(item, loaded=False), self.judge(item))
        self.assertEqual((check['loaded'], check['terminal'], check['reason']), (False, True, 'policy-slot-missing'))
        unknown = evidence.analyze(item, self.config(), self.observation(item, covered=False))
        self.assertIsNone(unknown['loaded'])
        self.assertIsNone(unknown['tokens'])
        wrong = self.observation(item)
        wrong['body']['session'] = 'another-session'
        with self.assertRaisesRegex(ValueError, 'scope/session/ticket'):
            evidence.analyze(item, self.config(), wrong)
        retry = self.observation(item)
        attempt = retry['body']['attempts'][0]
        retry['body']['attempts'].append(dict(attempt, native_id='rpc-3', response=None))
        check = evidence.analyze(item, self.config(), retry)
        self.assertEqual(len(check['attempts']), 2)
        self.assertIsNone(check['tokens'])

        native_scope = r.register(self.project, profile(adapter=host.NATIVE))['scope']
        r.stage_demo(self.project, h('Check the empty environment case.'))
        native_frame = self.bind(self.entry(host.NATIVE))
        native = self.item(native_frame['ticket'])
        self.assertEqual(native['frame']['bundle'], item['frame']['bundle'])
        self.assertNotEqual(native['scope'], item['scope'])
        self.assertEqual(native['scope'], native_scope)
        packet = self.native_executor(native)
        verified = evidence.analyze(native, self.config(native_scope), packet)
        self.assertEqual((verified['loaded'], verified['tokens']), (True, 29))
        partial = evidence.envelope(dict(packet['body'], coverage=False, attempts=packet['body']['attempts'][1:]))
        self.assertIsNone(evidence.analyze(native, self.config(native_scope), partial)['loaded'])
        packet['body']['attempts'][1]['request']['messages'][0]['content'][0]['tool_use_id'] = 'unrelated'
        flawed = evidence.analyze(native, self.config(native_scope), packet)
        self.assertFalse(flawed['loaded'])
        self.assertTrue(flawed['terminal'])
        with self.assertRaisesRegex(ValueError, 'wrong project or host profile'):
            evidence.settle(self.project, item['id'], self.observation(item))

    def test_native_policy_arrival_does_not_credit_an_earlier_business_action(self):
        self.registration = r.register(self.project, profile(adapter=host.NATIVE))
        r.stage_demo(self.project, h('Inspect explicitly empty inputs.'))
        entry = self.entry(host.NATIVE, argv=['python3', '-I', str(SCRIPTS/'goal_host.py'), 'enter',
                                            str(self.project), '60', '--context'])
        item = self.item(self.bind(entry)['ticket'])
        config, judge = self.config(), self.judge(item)
        packet = self.native_executor(item)
        boot, business = packet['body']['attempts']
        calls = boot['response']['content']
        calls.insert(0, dict(type='thinking', thinking='Select the goal entry tool.'))
        skill = dict(type='tool_use', id='load-skill', name='Read',
                     input={'file_path': str(ROOT/'skills/goal-loop/SKILL.md')})
        calls.insert(1, skill)
        clean = evidence.analyze(item, config, packet, judge)
        self.assertTrue(clean['complete_evidence'])
        self.assertTrue(clean['outcome'])
        breached = evidence.envelope(dict(packet['body'], budget_breach=True))
        over_budget = evidence.analyze(item, config, breached, judge)
        self.assertEqual((over_budget['tokens'], over_budget['reason']), (29, 'budget-breach'))
        self.assertTrue(over_budget['outcome'])
        self.assertFalse(over_budget['complete_evidence'])

        read_project = dict(skill, id='read-project', input={'file_path': str(self.project/'cli.py')})
        calls.append(read_project)
        parallel = evidence.analyze(item, config, packet, judge)
        self.assertEqual(parallel['activity_before_policy'], [boot['id']])
        self.assertEqual(parallel['reason'], 'activity-before-policy')
        self.assertTrue(parallel['loaded'])
        self.assertTrue(parallel['outcome'])
        self.assertFalse(parallel['complete_evidence'])
        calls.pop()

        earlier = dict(boot, id='earlier', upstream='earlier-upstream', response=dict(boot['response'], content=[read_project]))
        packet['body']['attempts'].insert(0, earlier)
        before = evidence.analyze(item, config, packet, judge)
        self.assertEqual(before['activity_before_policy'], ['earlier'])
        self.assertTrue(before['loaded'])
        self.assertFalse(before['complete_evidence'])
        packet['body']['attempts'].pop(0)

        boot['request']['model'] = 'different-bootstrap-model'
        drift = evidence.analyze(item, config, packet, judge)
        self.assertTrue(drift['loaded'])
        self.assertFalse(drift['model_match'])
        self.assertFalse(drift['complete_evidence'])
        boot['request']['model'] = config['model']

        missing_session = evidence.verify_host(packet['body'], item, dict(config, mode='live'))
        self.assertEqual((missing_session['loaded'], missing_session['reason']), (None, 'native-session-unverified'))
        self.assertEqual(missing_session['tokens'], 29)
        for attempt in (boot, business):
            attempt['request']['metadata'] = {'user_id': r.encode({'session_id': item['session']})}
        proven = evidence.verify_host(packet['body'], item, dict(config, mode='live'))
        self.assertTrue(proven['loaded'])
        business['request']['metadata']['user_id'] = r.encode({'session_id': 'different-native-session'})
        misrouted = evidence.analyze(item, config, packet, judge)
        self.assertEqual((misrouted['loaded'], misrouted['reason']), (False, 'native-session-mismatch'))
        self.assertTrue(misrouted['outcome'])
        business['request']['metadata']['user_id'] = r.encode({'session_id': item['session']})

        block = business['request']['messages'][0]['content'][0]
        tool = r.decode(block['content'])
        tool['context']['binding']['head'] = '0'*64
        block['content'] = r.encode(tool)
        misbound = evidence.analyze(item, config, packet, judge)
        self.assertFalse(misbound['loaded'])
        self.assertTrue(misbound['outcome'])

    def test_failure_learns_h_withdraws_and_proven_p1_proposes_p2(self):
        learning.allow_learning(self.project, 6000, 300000, 80, time.time()+9000)
        first, initial = self.start()
        self.assertIsNone(initial)
        with self.assertRaisesRegex(ValueError, 'does not end a goal'):
            self.failure(first, closure='turn-only')
        self.failure(first)  # Even though the final business status was delivered.
        h1, _ = self.propose('H', h('Test NAME unset and empty separately.'), r.seed('P'))
        self.trial(h1)
        third, pinned = self.start()
        self.assertEqual(pinned['proposal_id'], h1)
        negative = self.failure(third, regression=True)
        self.assertTrue(r.status(self.project)['heads'][0]['frozen'])
        self.assertIsNone(learning.reserve(self.project))
        root_state = r.status(self.project)
        monitor = r.digest('independent-monitoring-source')
        plan = learning.register_regression(self.project, self.judgement('regression-plan', feedback=negative, source=monitor))
        baseline, _ = self.evaluation_run(self.base/'monitor-baseline', plan, monitor, 'baseline', r.seed('H'), True)
        counterexample, _ = self.evaluation_run(self.base/'monitor-candidate', plan, monitor, 'candidate', h1, False)
        packet = self.judgement('withdraw', slot='H', proposal=h1, epoch=root_state['heads'][0]['epoch'],
                                feedback=negative, plan=plan, baseline=baseline, candidate=counterexample,
                                reason='Unneeded environment survey exhausted the budget')
        mismatch = evidence.envelope(dict(packet['body'], baseline=counterexample))
        with self.assertRaisesRegex(ValueError, 'another position'):
            learning.rollback(self.project, mismatch)
        withdrawn = learning.rollback(self.project, packet)
        self.assertEqual(withdrawn['restored'], r.seed('H'))
        self.assertEqual(learning.rollback(self.project, packet), withdrawn)
        report = evidence.settle(self.project, third['id'], self.observation(third), self.judge(third, passed=False))
        self.assertFalse(report['policy_current'])
        p1, generated = self.propose('P', method('Identify the affected input path before proposing coverage.'), r.seed('P'))
        self.assertIn('regression', r.decode(generated['prompt'])['previous'])
        self.qualify_method(p1)
        fourth, restored = self.start()
        self.assertIsNone(restored)
        self.failure(fourth)
        downstream, _ = self.propose('H', h('For env changes, probe missing, empty, explicit and zero values.'), p1)
        earlier, _ = self.start()
        failed_before_adoption = time.time()
        used, activated = self.trial(downstream)
        self.assertEqual(activated['P'], p1)
        self.failure(earlier, failed=failed_before_adoption)
        self.propose('H', h('Record the default environment value before checking an explicit one.'), p1)
        fresh, _ = self.start()
        self.failure(fresh)
        p2, used_p = self.propose('P', method('Require a new input combination before proposing one bounded check.'), p1)
        self.assertEqual(r.decode(used_p['prompt'])['previous']['source_h'], fresh['frame']['bundle'])
        with r.catalog(self.registration['id']) as db:
            chain = r.policy(db, p2)
            self.assertEqual((chain['parent'], chain['author']), (p1, p1))
            self.assertEqual(r.policy(db, p1)['author'], r.seed('P'))
            self.assertEqual(r.ticket(db, used_p['ticket'])['frame']['proposal_id'], p1)
            lineage = evidence.trace_lineage(db, p2)
            self.assertEqual(lineage[0]['qualification']['kind'], 'adopted')
            self.assertEqual(lineage[0]['tokens'], 29)
            self.assertEqual(r.decode(lineage[0]['output'])['bundle'], chain['body'])
            db.execute('UPDATE proposal SET author=? WHERE id=?', (r.seed('P'), p2))
            with self.assertRaisesRegex(ValueError, 'proposal origin differs'):
                evidence.trace_lineage(db, p2)
            db.execute('UPDATE proposal SET author=? WHERE id=?', (p1, p2))
        self.assertEqual(evidence.verify_delivery(self.registration['id'], used['id'])['tokens'], 29)

        self.qualify_method(p2)
        next_source, _ = self.start()
        self.failure(next_source)
        next_h, _ = self.propose('H', h('Compare the unset and explicit-zero outputs.'), p2)
        _, adoption = self.trial(next_h)
        self.assertEqual(adoption['P'], p2)
        next_failure, _ = self.start()
        self.failure(next_failure)
        p3, _ = self.propose('P', method('Verify the proposed observable difference in two independent cases.'), p2)
        with r.catalog(self.registration['id']) as db:
            proof = evidence.trace_lineage(db, p3)[0]
        self.assertEqual((proof['author'], proof['parent'], proof['revision']['delivery']), (p2, p2, next_failure['id']))
        regressed, _ = self.start()
        self.failure(regressed, regression=True)
        _, fallback = self.start()
        self.assertEqual(fallback['proposal_id'], downstream)

    def test_existing_cli_entry_defaults_and_same_run_only_offers_once(self):
        r.register(self.project, profile(adapter=host.NATIVE))
        r.stage_demo(self.project, h('Check the original default value.'))
        session = str(uuid.uuid4())
        python = [sys.executable, '-I', str(SCRIPTS/'goal_host.py')]
        prompt = dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(self.project),
                      prompt='/goal-loop-host:goal-loop Check CLI defaults.')
        subprocess.run([*python, 'hook', '--backend', 'claude'], input=r.encode(prompt), text=True, check=True,
                       capture_output=True)
        command = [*python, 'enter', str(self.project), '60', '--context']
        original = r.decode(subprocess.check_output(command))
        reentered = r.decode(subprocess.check_output(command))
        self.assertNotIn('_rsi', original)
        self.assertNotIn('_rsi', reentered)
        self.assertEqual(reentered['host']['run'], original['host']['run'])
        self.assertLessEqual(reentered['host']['deadline_monotonic'], original['host']['deadline_monotonic'])
        self.assertEqual(r.status(self.project)['tickets'], [])

    def test_entry_dispatches_by_registered_adapter_and_checks_its_backend(self):
        alternate = 'alternate-claude-fixture'
        self.registration = r.register(self.project, profile(adapter=alternate))
        candidate = r.stage_demo(self.project, h('Check the same case on a second host.'))
        entry = self.entry(alternate)
        native = {'backend': 'claude', 'project': str(self.project)}
        args = (native, {'binding': {'head': entry['ledger']}}, {'epoch': time.time()}, entry['argv'])

        self.assertIsNone(host.bind_entry(*args, local_deadline=None))
        self.assertEqual(r.status(self.project)['tickets'], [])

        def adapt(raw, context, origin, argv):
            self.assertEqual((raw, context, origin, argv), args)
            return entry

        with patch.dict(host.ENTRY_ADAPTERS, {alternate: adapt}):
            frame = host.bind_entry(*args, local_deadline=None)
        self.assertEqual(frame['proposal_id'], candidate)
        self.assertEqual(self.item(frame['ticket'])['scope'], self.registration['scope'])

        r.register(self.project, dict(profile(adapter=host.NATIVE), backend='codex'))
        r.stage_demo(self.project, h('A mismatched profile cannot offer this policy.'))
        wrong_backend = dict(native, backend='codex', run=uuid.uuid4().hex, session=entry['session'],
                             deadline_epoch=entry['deadline_epoch'], deadline_monotonic=time.monotonic()+60,
                             scope='host-prompt-entry')
        view = dict(binding=dict(head=entry['ledger'], artifact=None), next='author-contract-and-smoke')
        self.assertIsNone(host.bind_entry(wrong_backend, view, args[2], args[3], local_deadline=None))
        self.assertEqual(r.status(self.project)['tickets'], [])

    def test_sqlite_registry_keeps_path_characters_literal(self):
        home = self.base/'local #?mode=ro%é'
        home.mkdir()
        with patch.dict(os.environ, HOME=str(home)):
            self.registration = r.register(self.project, profile())
            rule = h('Check an explicitly empty value.')
            r.stage_demo(self.project, rule)
            ticket, frame = self.start()
            self.assertEqual(frame['bundle'], rule)
            self.assertEqual(ticket['scope'], self.registration['scope'])
        self.assertTrue((home/'.goal-loop/rsi/projects'/(self.registration['id']+'.sqlite3')).is_file())

    def test_desktop_transcript_proves_only_one_local_return_for_the_original_turn(self):
        self.registration = r.register(self.project, profile(adapter=host.NATIVE))
        r.stage_demo(self.project, h('Check empty flags.'))
        session = str(uuid.uuid4())
        request = '/goal-loop-host:goal-loop Check CLI defaults.'
        command = [sys.executable, '-I', str(SCRIPTS/'goal_host.py')]
        self.assertEqual(smoke.inspect(self.project, ROOT)['stage'], 'awaiting-prompt')
        prompt = dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(self.project), prompt=request)
        subprocess.run([*command, 'hook', '--backend', 'claude'], input=r.encode(prompt), text=True,
                       check=True, capture_output=True)
        self.assertEqual(smoke.inspect(self.project, ROOT)['stage'], 'hook-observed')
        legacy_session(self.project, command)
        args = [*command, 'enter', str(self.project), '60', '--context']
        output = r.decode(subprocess.check_output(args))
        ticket = self.item(output['_rsi']['ticket'])
        # Quantize the origin once. Rounding two epoch floats independently
        # can turn the fixture's exact 400 ms interval into 400.001 ms.
        start = datetime.fromtimestamp(ticket['created'], timezone.utc) - timedelta(milliseconds=80)

        def stamp(seconds):
            return (start+timedelta(seconds=seconds)).isoformat()

        def row(event, parent, kind, content, seconds, **fields):
            return dict(uuid=event, parentUuid=parent, sessionId=session, cwd=str(self.project), isSidechain=False,
                        timestamp=stamp(seconds), type=kind, message=dict(role=kind, content=content), **fields)

        log = self.base/'session.jsonl'
        queue = dict(type='queue-operation', operation='enqueue', content=request, sessionId=session, timestamp=stamp(0))
        sent = row('original', None, 'user', request, .01)
        launch = row('command', 'original', 'assistant', [dict(type='tool_use', id='entry-tool', name='Bash',
                     input={'command': shlex.join(args)})], .04)
        launch['message'].update(id='first-model-message', usage={'input_tokens': 20, 'output_tokens': 5})
        block = dict(type='tool_result', tool_use_id='entry-tool', content=r.encode(output))
        result = row('tool-result', 'command', 'user', [block], .14, sourceToolAssistantUUID='command')
        stream = row('partial-reply', 'tool-result', 'assistant', [dict(type='thinking', thinking='Working')], .21)
        stream['message'].update(id='second-model-message', usage={'input_tokens': 35, 'output_tokens': 3})
        reply = row('reply', 'tool-result', 'assistant', [dict(type='text', text='Done')], .40)
        reply['message'].update(id='second-model-message', stop_reason='end_turn',
                                usage={'input_tokens': 30, 'output_tokens': 6, 'cache_read_input_tokens': 5})
        follow_up = row('next-request', 'reply', 'user', 'Unrelated follow-up', .50)
        other_reply = row('other-reply', 'next-request', 'assistant', [dict(type='text', text='Another answer')], .90)
        other_reply['message'].update(id='later-model-message', stop_reason='end_turn',
                                      usage={'input_tokens': 500, 'output_tokens': 5})

        def observed(*results, tail='', expected=request):
            log.write_text(''.join(r.encode(entry)+'\n' for entry in (
                queue, sent, launch, *results, stream, reply, follow_up, other_reply))+tail)
            return smoke.inspect(self.project, ROOT, log, expected_goal=expected)

        earlier = observed(result, result, tail='{"pending"')
        proof = earlier['transcript']
        self.assertEqual(earlier['stage'], 'entry-return-observed')
        self.assertEqual(proof['matching_returns'], 1)
        self.assertTrue(proof['partial_last_line'])
        self.assertEqual(proof['entry_return']['queued_to_first_logged_text_ms'], 400)
        self.assertEqual([e['event'] for e in proof['entry_return']['logged_end_turn']], ['reply'])
        self.assertEqual(proof['logged_usage'], dict(messages_with_usage=2, tokens=66))
        self.assertTrue(earlier['goal']['matches_frozen_request'])
        self.assertTrue(earlier['goal']['host_active'])
        self.assertTrue(all(proof[key] is None for key in ('provider_request', 'provider_terminal', 'billed_tokens')))
        self.assertNotIn(request, r.encode(earlier))
        self.assertEqual(self.item(ticket['id'])['phase'], 'prepared')

        missing_frame = dict(output)
        missing_frame.pop('_rsi')
        dropped = dict(result, message=dict(result['message'], content=[dict(block, content=r.encode(missing_frame))]))
        negative = observed(dropped)
        self.assertEqual(negative['stage'], 'ticket-prepared')
        self.assertEqual(negative['transcript']['rejected_returns'], ['tool-result'])
        self.assertIsNone(observed(dict(result, sessionId='wrong-session'))['transcript']['entry_return'])
        self.assertIsNone(observed(result, dict(result, uuid='second-return'))['transcript']['entry_return'])

        subprocess.check_output([*command, 'enter', str(self.project), '45', '--context'])
        reentered = observed(result)
        self.assertEqual(reentered['goal']['deadline'], earlier['goal']['deadline'])
        self.assertEqual(reentered['ticket'], earlier['ticket'])
        self.assertEqual(reentered['stage'], 'entry-return-observed')
        subprocess.check_output([*command, 'end', str(self.project), '--session', session, '--backend', 'claude'])
        ended = observed(result, expected=request+' Additional text.')
        self.assertFalse(ended['goal']['matches_frozen_request'])
        self.assertFalse(ended['goal']['host_active'])

    def test_messages_capture_replays_raw_bytes_and_keeps_incomplete_usage_unknown(self):
        self.registration = r.register(self.project, profile(adapter=host.NATIVE))
        r.stage_demo(self.project, h('Test explicit empty flags.'))
        selected = self.entry(host.NATIVE)
        frame = self.bind(selected)
        item = self.item(frame['ticket'])
        native = self.native_executor(item)['body']
        manifest = {key: native[key] for key in ('v', 'profile', 'ticket', 'run', 'session', 'coverage', 'terminal')}
        attempts = manifest['attempts'] = []
        archive = self.base/'archive'
        archive.mkdir()
        path = archive/'index.json'

        def stream(events):
            return ''.join('event: '+row['type']+'\r\ndata: '+r.encode(row)+'\r\n\r\n' for row in events).encode()

        for raw in native['attempts']:
            request_file = raw['id']+'-request.json'
            response_file = raw['id']+'-response.sse'
            (archive/request_file).write_text(r.encode(raw['request']))
            attempts.append(dict({key: raw[key] for key in ('id', 'kind', 'sent', 'done', 'upstream')},
                                 request_file=request_file, response_file=response_file, response_type='sse'))
            response = raw['response']
            block = response['content'][0]
            if block['type'] == 'tool_use':
                started = dict(block, input={})
                text = r.encode(block['input'])
                chunks = [dict(type='input_json_delta', partial_json=part) for part in (text[:9], text[9:])]
            else:
                started = dict(type='text', text='')
                chunks = [dict(type='text_delta', text=part) for part in ('校验', '完成')]
            opening = dict(response, content=[], stop_reason=None, usage=dict(response['usage'], output_tokens=0))
            events = [dict(type='message_start', message=opening), dict(type='content_block_start', index=0, content_block=started)]
            events.extend(dict(type='content_block_delta', index=0, delta=part) for part in chunks)
            events.extend((dict(type='content_block_stop', index=0), dict(type='message_delta', delta={'stop_reason': response['stop_reason']},
                usage={'output_tokens': 1}), dict(type='message_delta', delta={'stop_reason': response['stop_reason']},
                usage={'output_tokens': response['usage']['output_tokens']}), dict(type='message_stop')))
            (archive/response_file).write_bytes(stream(events))

        def read():
            path.write_text(r.encode(manifest))
            return wire.witness(path)

        body = read()
        report = evidence.analyze(item, self.config(), evidence.envelope(body), self.judge(item))
        self.assertEqual((report['loaded'], report['tokens'], report['complete_evidence']), (True, 29, True))
        self.assertEqual(body['attempts'][1]['response']['content'][0]['text'], '校验完成')
        self.assertEqual(body['attempts'][0]['response']['content'], native['attempts'][0]['response']['content'])
        for original, converted in zip(attempts, report['attempts']):
            self.assertEqual(converted['wire']['request_sha256'], r.sha((archive/original['request_file']).read_bytes()))
            self.assertEqual(converted['wire']['response_sha256'], r.sha((archive/original['response_file']).read_bytes()))

        response = archive/attempts[1]['response_file']
        response.write_bytes(stream(events[:-1])+b'event: message_stop\ndata: {"type"')
        interrupted = read()
        self.assertIsNone(interrupted['attempts'][1]['response'])
        absent = evidence.analyze(item, self.config(), evidence.envelope(interrupted), self.judge(item))
        self.assertIsNone(absent['tokens'])
        self.assertFalse(absent['complete_evidence'])
        self.assertIsNotNone(absent['attempts'][1]['wire']['response_sha256'])

        no_usage = dict(type='message_delta', delta={'stop_reason': 'end_turn'})
        response.write_bytes(stream([*events[:-3], no_usage, events[-1]]))
        unknown = evidence.analyze(item, self.config(), evidence.envelope(read()), self.judge(item))
        self.assertTrue(unknown['terminal'])
        self.assertIsNone(unknown['tokens'])
        self.assertFalse(unknown['complete_evidence'])

        response.write_bytes(stream(events))
        attempts[1]['request_file'] = None
        missing = evidence.analyze(item, self.config(), evidence.envelope(read()), self.judge(item))
        self.assertIsNone(missing['loaded'])
        self.assertEqual(missing['tokens'], 29)
        self.assertFalse(missing['complete_evidence'])

        attempts[1]['request_file'] = '2-request.json'
        for missing_field in ('upstream', 'done'):
            with self.subTest(missing_retry_field=missing_field):
                metered_retry = dict(attempts[1], id='metered-retry', upstream='metered-retry-request')
                metered_retry[missing_field] = None
                attempts.append(metered_retry)
                unverified = evidence.analyze(item, self.config(), evidence.envelope(read()), self.judge(item))
                attempts.pop()
                self.assertTrue(unverified['loaded'])
                self.assertTrue(unverified['outcome'])
                self.assertEqual(unverified['attempts'][-1]['tokens'], 22)
                self.assertIsNone(unverified['tokens'])
                self.assertFalse(unverified['complete_evidence'])

        error = dict(type='error', error=dict(type='authentication_error', message='No accepted authorization'))
        (archive/'retry.json').write_text(r.encode(error))
        attempts.append(dict(attempts[1], id='retry', upstream='separate-retry-request', response_file='retry.json', response_type='json'))
        retried = evidence.analyze(item, self.config(), evidence.envelope(read()), self.judge(item))
        self.assertEqual(retried['attempts'][-1]['upstream'], 'separate-retry-request')
        self.assertEqual(retried['attempts'][-1]['wire']['response_sha256'], r.sha((archive/'retry.json').read_bytes()))
        self.assertIsNone(retried['tokens'])
        self.assertFalse(retried['complete_evidence'])

    @unittest.skipUnless(sys.platform == 'darwin' and Path('/usr/bin/python3').is_file(), 'requires macOS system Python')
    def test_mixed_macos_interpreters_keep_the_host_deadline_and_original_gate(self):
        system = '/usr/bin/python3'
        version = subprocess.check_output([system, '-I', '-c', 'import sys; print(int(sys.version_info >= (3, 10)))'],
                                          text=True, timeout=5)
        if version.strip() == '1':
            self.skipTest('system Python already uses a process-independent monotonic clock')
        env = dict(os.environ, PATH=os.pathsep.join(('/usr/bin', str(Path(sys.executable).parent), os.environ['PATH'])))
        bridge = str(SCRIPTS/'goal_host.py')
        for first, second in ((sys.executable, system), (system, sys.executable)):
            with self.subTest(hook=first, tool=second), tempfile.TemporaryDirectory(dir=self.base) as folder:
                project = Path(folder)
                r.register(project, profile(adapter=host.NATIVE))
                r.stage_demo(project, h('Verify missing and empty values separately.'))
                prompt = dict(hook_event_name='UserPromptSubmit', session_id=str(uuid.uuid4()), cwd=str(project),
                              prompt='/goal-loop-host:goal-loop Check CLI defaults.')
                subprocess.run([first, '-I', bridge, 'hook', '--backend', 'claude'], input=r.encode(prompt),
                               text=True, check=True, capture_output=True, env=env, timeout=12)
                entry = ['-I', bridge, 'enter', str(project), '60', '--context']
                original = r.decode(subprocess.check_output([second, *entry], env=env, timeout=12))
                repeated = r.decode(subprocess.check_output([first, *entry], env=env, timeout=12))
                self.assertEqual(original['host']['scope'], 'host-prompt-entry')
                self.assertNotIn('_rsi', original)
                self.assertNotIn('_rsi', repeated)
                self.assertEqual(repeated['host']['run'], original['host']['run'])
                self.assertLessEqual(repeated['host']['deadline_monotonic'], original['host']['deadline_monotonic'])
                if second == system:
                    final = r.decode(subprocess.check_output([
                        sys.executable, '-I', str(ROOT/'devtools/rsi_desktop_smoke.py'),
                        'scripted', str(project), str(ROOT), 'pass'], env=env, timeout=30))
                    self.assertTrue(final['gate']['completion_verified'])
                    self.assertTrue(final['independent_check']['passed'])

    def test_evaluation_distinguishes_infrastructure_and_interruption_from_model_failure(self):
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+600)
        production, _ = self.start()
        self.failure(production)
        child, _ = self.propose('H', h('Preserve explicit settings.'), r.seed('P'))
        sources = [r.digest(('fault', i)) for i in range(8)]
        plan = self.judgement('gate-plan', proposal=child, parent=r.seed('H'), protocol='f'*64, sources=sources)
        gate = learning.register_gate(self.project, plan)
        observe = self.observation
        for source, (status, fault, expected) in zip(sources, [
                ('failure', 'infrastructure', None), ('interrupted', None, None),
                ('failure', None, None), ('failure', 'model-limit', False)]):
            def observation(item):
                packet = observe(item, status=status)
                if fault:
                    packet['body']['fault'] = fault
                return packet
            with self.subTest(status=status, fault=fault), patch.object(self, 'observation', observation):
                ticket, _ = self.evaluation_run(self.base/source, gate, source, 'parent', r.seed('H'), False)
                result = subprocess.check_output([sys.executable, '-I', SCRIPTS/'goal_policy_evidence.py', 'verify',
                                                  self.registration['id'], ticket, '--evaluation'])
                self.assertIs(r.decode(result)['passed'], expected)

    def test_qualification_recomputes_pairs_from_reserved_runs(self):
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+600)
        production, _ = self.start()
        self.failure(production)
        child, _ = self.propose('H', h('Preserve empty environment values.'), r.seed('P'))
        groups = [r.digest(('isolated-gate', i)) for i in range(8)]
        plan = self.judgement('gate-plan', proposal=child, parent=r.seed('H'), protocol='f'*64, sources=groups)
        gate = learning.register_gate(self.project, plan)
        rows = []
        for i, group in enumerate(groups):
            parent, _ = self.evaluation_run(self.base/f'parent-{i}', gate, group, 'parent', r.seed('H'), i >= 2)
            child_ticket, packet = self.evaluation_run(self.base/f'child-{i}', gate, group, 'candidate', child, True)
            rows.append(dict(source=group, parent=parent, candidate=child_ticket))
        with self.assertRaisesRegex(ValueError, 'no production learning authority'):
            learning.reserve(self.base/'child-0')
        with self.assertRaisesRegex(ValueError, 'cannot be registered for production'):
            r.register(self.base/'child-0', profile())
        wrong = [dict(pair) for pair in rows]
        wrong[0]['parent'], wrong[0]['candidate'] = wrong[0]['candidate'], wrong[0]['parent']
        with self.assertRaisesRegex(ValueError, 'another position'):
            learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=wrong))
        replacement = self.base/'replacement-checkout'
        replacement.mkdir()
        changed = dict(packet['body'], tokens=599, project=str(replacement))
        with self.assertRaisesRegex(ValueError, 'conflicting evaluation reservation'):
            learning.authorize_gate(self.project, evidence.envelope(changed))
        result = learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=rows))
        self.assertEqual((result['passed'], result['wins'], result['losses']), (True, 2, 0))
        current = r.status(self.project)['heads'][0]
        self.assertEqual((current['active'], current['trial']), (r.seed('H'), child))

    def test_proposal_accepts_a_single_json_fence_and_retains_the_original_reply(self):
        learning.allow_learning(self.project, 240, 12000, 2, time.time()+600)
        parent = r.seed('H')
        for prefix in ('', 'Here is the proposal:\n'):
            execution, _ = self.start()
            self.failure(execution)
            allocation = learning.reserve(self.project)
            proposal = r.encode(dict(parent=parent, hypothesis='Explicit empty values are intentional.',
                                     bundle=h('Test an explicitly empty value separately from an unset value.')))
            original = prefix + '```json\n' + proposal + '\n```'
            packet = self.observation(self.item(allocation['ticket']), reply=original)
            result = learning.finish(self.project, allocation['ticket'], packet)
            if prefix:
                self.assertIsNone(result['proposal'])
                self.assertIsNotNone(result['error'])
            else:
                self.assertIsNotNone(result['proposal'], result)
                with r.catalog(self.registration['id']) as db:
                    event = evidence.trace_lineage(db, result['proposal'])[0]
                self.assertEqual((event['author'], event['parent'], event['output']), (r.seed('P'), parent, original))

    def test_migration_requalifies_the_original_proposal_in_the_new_profile(self):
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+600)
        production, _ = self.start()
        self.failure(production)
        child, _ = self.propose('H', h('Check that an explicit version overrides the environment.'), r.seed('P'))
        old_trial, _ = self.trial(child)
        old_scope = self.registration['scope']

        self.project = self.base/'new-host'
        self.project.mkdir()
        self.registration = r.register(self.project, profile(adapter=host.NATIVE), self.registration['id'])
        self.assertNotEqual(old_scope, self.registration['scope'])
        self.assertEqual(r.status(self.project)['heads'][0]['active'], r.seed('H'))
        with self.assertRaisesRegex(ValueError, 'another project or profile'):
            learning.activate(self.project, old_trial['id'])
        groups = [r.digest(('migration-gate', i)) for i in range(8)]
        plan = self.judgement('gate-plan', proposal=child, parent=r.seed('H'), protocol='f'*64, sources=groups)
        gate = learning.register_gate(self.project, plan)
        pairs = []
        for i, source in enumerate(groups):
            base, _ = self.evaluation_run(self.base/f'new-parent-{i}', gate, source, 'parent', r.seed('H'), i >= 2)
            candidate, _ = self.evaluation_run(self.base/f'new-candidate-{i}', gate, source, 'candidate', child, True)
            pairs.append(dict(source=source, parent=base, candidate=candidate))
        summary = learning.qualify(self.project, self.judgement('gate-result', plan=gate, pairs=pairs))
        self.assertTrue(summary['passed'])
        offered = self.bind(self.entry(host.NATIVE))
        item = self.item(offered['ticket'])
        evidence.settle(self.project, item['id'], self.native_executor(item), self.judge(item))
        activated = learning.activate(self.project, item['id'])
        self.assertEqual((activated['adopted'], activated['H'], activated['P']), (True, child, None))
        verified = evidence.verify_delivery(self.registration['id'], item['id'])
        self.assertEqual((verified['scope'], verified['lineage'][0]['scope']), (self.registration['scope'], old_scope))
        self.assertEqual(offered['bundle'], old_trial['frame']['bundle'])

    def test_delivery_reveal_counts_failed_retries_and_only_grades_the_frozen_choice(self):
        source = r.digest('delivery-source')
        group = r.digest('delivery-group')
        method_id = r.seed('P')
        plan = self.judgement('study-plan', mode='calibration',
                              groups=[dict(id=group, batch='delivery', development=None, validation=None,
                                           tests=[source], decoy=None)], archive=[r.digest(r.SEEDS['H'])],
                              methods=dict(P0=method_id, P1=method_id, P2=method_id), settings='3'*64, human_seconds=20)
        study = trial.register_project_plan(self.project, plan)
        results = {}
        for arm, index, passed in [('A', 0, False), ('B', 0, False), ('B', 1, True), ('C', 0, True), ('D', 0, True)]:
            seconds, tokens = trial.runs.delivery_limits(arm)
            ticket, _ = self.evaluation_run(self.base/f'{arm}-{index}', study, source, arm, r.seed('H'), passed,
                                            authorize=trial.runs.authorize, group=group, stage='test', attempt=index,
                                            seconds=seconds, tokens=tokens)
            results[arm, index] = ticket
        incomplete = self.judgement('study-retry-choice', plan=study, group=group, at=time.time(), human_seconds=1,
                                    public=[dict(ticket=results['B', 1], passes=99)])
        with self.assertRaisesRegex(ValueError, 'every reserved attempt'):
            trial.runs.choose_retry(self.project, incomplete)
        choice = self.judgement('study-retry-choice', plan=study, group=group, at=time.time(), human_seconds=1,
                                public=[dict(ticket=results['B', 0], passes=1), dict(ticket=results['B', 1], passes=4)])
        signed = trial.runs.choose_retry(self.project, choice)
        self.assertEqual(signed['ticket'], results['B', 1])
        stamp = time.time()
        grade = self.judgement('study-retry-grade', plan=study, group=group, ticket=results['B', 0], artifact='d'*64,
                               started=stamp, at=stamp, check=True, critical=False, human_seconds=2)
        with self.assertRaisesRegex(ValueError, 'another artifact'):
            trial.runs.grade_retry(self.project, grade)
        grade['body']['ticket'] = signed['ticket']
        trial.runs.grade_retry(self.project, grade)
        reveal = self.judgement('study-reveal', plan=study)
        report = trial.score(self.project, reveal)
        self.assertEqual((report['recorded_positions'], report['full_evidence']), (4, True))
        self.assertEqual(report['observed_totals']['delivery/B']['tokens'], 58)
        self.assertEqual(report['observed_totals']['delivery/B']['human_seconds'], 3)
        charged = [row for row in report['execution_ledger'] if row['arm'] == 'B']
        self.assertEqual([row['kind'] for row in charged], ['execution', 'execution', 'public-selection', 'private-grade'])
        self.assertEqual([(row['passed'], row['attempts'][0]['tokens']) for row in charged[:2]], [(False, 29), (True, 29)])
        self.assertEqual(report['criteria'][0]['pair'], 'C-B')
        self.assertEqual(report['criteria'][0]['ties'], 1)
        self.assertFalse(report['all_comparisons_confirmed'])
        self.assertEqual(report, trial.score(self.project, reveal))

    def test_native_evaluation_collects_original_receipts_before_sealing_missing_data(self):
        source, group = r.digest('native-delivery-source'), r.digest('native-delivery-group')
        self.registration = r.register(self.project, profile(adapter=host.NATIVE))
        method_id = r.seed('P')
        plan = self.judgement('study-plan', mode='calibration',
                              groups=[dict(id=group, batch='delivery', development=None, validation=None,
                                           tests=[source], decoy=None)], archive=[r.digest(r.SEEDS['H'])],
                              methods=dict(P0=method_id, P1=method_id, P2=method_id), settings='3'*64, human_seconds=20)
        study = trial.register_project_plan(self.project, plan)
        prompt = '/goal-loop-host:goal-loop Check the CLI default value.'
        request = r.sha(prompt)
        failed, _ = self.evaluation_run(self.base/'failed-retry', study, source, 'B', r.seed('H'), False,
                                        authorize=trial.runs.authorize, group=group, stage='test',
                                        seconds=420, tokens=21_000, request=request)
        native = self.base/'native-retry'
        native.mkdir()
        grant = self.judgement('evaluation-grant', plan=study, group=group, arm='B', stage='test',
                               source=source, attempt=1, proposal=r.seed('H'), project=str(native), request=request,
                               seconds=420, tokens=21_000, until=time.time()+420, original_seconds=1800)
        narrower = evidence.envelope(dict(grant['body'], original_seconds=60))
        with self.assertRaisesRegex(ValueError, 'original allowances differ'):
            trial.runs.authorize(self.project, narrower)
        trial.runs.authorize(self.project, grant)
        session = str(uuid.uuid4())
        entry = dict(hook_event_name='UserPromptSubmit', session_id=session, cwd=str(native), prompt=prompt)
        python = [sys.executable, '-I', str(SCRIPTS/'goal_host.py')]
        subprocess.run([*python, 'hook', '--backend', 'claude'], input=r.encode(entry), text=True, check=True,
                       capture_output=True)
        legacy_session(native, python)
        result = r.decode(subprocess.check_output([*python, 'enter', str(native), '60', '--context']))
        self.assertNotIn('_rsi', result)
        [reserved] = [row for row in r.status(native)['tickets'] if row['run'] == result['host']['run']]
        ticket = self.item(reserved['id'])
        self.assertEqual((ticket['purpose'], ticket['session'], ticket['binding']['request_sha']),
                         ('evaluation', session, request))
        self.assertLessEqual(ticket['expires']-ticket['binding']['origin_epoch'], 60)
        reveal = self.judgement('study-reveal', plan=study)
        self.assertEqual(trial.score(self.project, reveal), dict(study=study, pending_receipts=[ticket['id']]))
        with r.catalog(self.registration['id']) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM event WHERE id=?', ('study-reveal-'+study,)).fetchone())
        partial = self.native_executor(ticket)
        partial['body'].update(coverage=False, terminal=None, attempts=[])
        evidence.settle(native, ticket['id'], partial)
        with patch.object(trial, 'measure', side_effect=ValueError('unreadable receipt')):
            with self.assertRaisesRegex(ValueError, 'unreadable receipt'):
                trial.score(self.project, reveal)
        with r.catalog(self.registration['id']) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM event WHERE id=?', ('study-reveal-'+study,)).fetchone())
        measure = trial.measure

        def stop_during_scoring(*args, **kwargs):
            counted = measure(*args, **kwargs)
            trial.stop_dispatch(self.project, self.judgement('study-stop', plan=study, reason='accounting',
                                                               notes='The second run lacks a complete upstream receipt.'))
            return counted

        with patch.object(trial, 'measure', side_effect=stop_during_scoring):
            with self.assertRaisesRegex(ValueError, 'receipts changed during scoring'):
                trial.score(self.project, reveal)
        with r.catalog(self.registration['id']) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM event WHERE id=?', ('study-reveal-'+study,)).fetchone())
        report = trial.score(self.project, reveal)
        self.assertFalse(report['full_evidence'])
        self.assertEqual(report['observed_totals']['delivery/B']['complete'], 0)
        self.assertEqual((report['physical_totals']['tokens'], report['physical_totals']['unknown']['tokens']), (29, 1))
        self.assertEqual(report['dispatch_stop']['reason'], 'accounting')
        self.assertEqual([(row['ticket'], row['status'], row['tokens']) for row in report['execution_ledger']],
                         [(failed, 'settled', 29), (ticket['id'], 'settled', None)])
        self.assertEqual(report, trial.score(self.project, reveal))

    def test_live_profile_refuses_unsigned_host_and_judge(self):
        live = r.register(self.project, profile(adapter=host.NATIVE, mode='live'))
        self.bind(self.entry(host.NATIVE))
        item = self.item(r.status(self.project)['tickets'][0]['id'])
        with self.assertRaisesRegex(ValueError, 'independent signed evidence'):
            evidence.analyze(item, self.config(live['scope']), self.observation(item))

    def test_known_policy_content_does_not_count_as_a_new_production_proposal(self):
        prior = h('Verify the explicit flag.')
        r.stage_demo(self.project, prior)
        current = r.stage_demo(self.project, h('Verify the default value.'))
        learning.allow_learning(self.project, 120, 6000, 1, time.time()+600)
        item, _ = self.start()
        self.failure(item)
        use = learning.reserve(self.project)
        reply = r.encode(dict(parent=current, hypothesis='Change the selection rule.', bundle=prior))
        proof = self.observation(self.item(use['ticket']), reply=reply)
        result = learning.finish(self.project, use['ticket'], proof)
        self.assertEqual((result['proposal'], result['error'], result['tokens']),
                         (None, 'proposal repeats disclosed policy content', 29))
        with r.catalog(self.registration['id']) as db:
            self.assertEqual(evidence.read(db, result['evidence'])['body']['terminal']['result'], reply)
            self.assertEqual(r.head(db, self.registration['scope'], 'H')['active'], current)

    @unittest.skipUnless(shutil.which('openssl'), 'live witness signing requires openssl')
    def test_witness_signature_binds_exact_contents(self):
        private = self.base/'witness.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                        '-out', str(private)], capture_output=True, check=True)
        public = subprocess.check_output(['openssl', 'pkey', '-in', str(private), '-pubout']).decode()
        body = {'scope': 'live-profile', 'role': 'host', 'successful': True}
        signed = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(private)], check=True,
                                input=r.encode(body).encode(), capture_output=True).stdout
        packet = evidence.envelope(body, base64.b64encode(signed).decode())
        self.assertEqual(evidence.trusted(packet, public, False), body)
        packet['body']['successful'] = False
        with self.assertRaisesRegex(ValueError, 'signature differs'):
            evidence.trusted(packet, public, False)

    @unittest.skipUnless(shutil.which('openssl'), 'live witness signing requires openssl')
    def test_live_delivery_pilot_enrolls_before_p2_and_keeps_missing_data(self):
        key = self.base/'judge.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', str(key)],
                       capture_output=True, check=True)
        public = subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout']).decode()
        self.registration = r.register(self.project, profile(host.NATIVE, 'live', {'host': None, 'judge': public}))

        def signed(kind, **fields):
            packet = self.judgement(kind, **fields)
            signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(key)],
                                                input=r.encode(packet['body']).encode())
            return dict(packet, signature=base64.b64encode(signature).decode())

        h0, p0 = r.seed('H'), r.seed('P')
        deployment = {arm: dict(proposal=h0, seconds=0, tokens=0, evidence=[]) for arm in ('C', 'D')}
        group = dict(id=r.digest('pilot-group'), batch='delivery', development=None, validation=None,
                     tests=[r.digest('pilot-source')], decoy=None)
        plan = signed('study-plan', mode='delivery-pilot', groups=[group], archive=[r.digest(r.SEEDS['H'])],
                      methods=dict(P0=p0, P1=None, P2=None), settings='3'*64, human_seconds=20, deployment=deployment)
        study = trial.register_project_plan(self.project, plan)
        premature_parent = signed('study-plan', **dict({key: plan['body'][key] for key in
            ('groups', 'archive', 'methods', 'settings', 'human_seconds')}, mode='parent-pair'))
        with self.assertRaisesRegex(ValueError, 'requires a screen receipt'):
            trial.register_project_plan(self.project, premature_parent)
        with self.assertRaisesRegex(ValueError, 'independently verified positions'):
            trial.score(self.project, signed('study-results', plan=study, positions=[]))
        stopped = trial.stop_dispatch(self.project, signed('study-stop', plan=study, reason='grader-drift',
                                                            notes='The reviewer attested different validation settings.'))
        root = self.base/'stopped-live-position'
        root.mkdir()
        grant = signed('evaluation-grant', plan=study, group=group['id'], source=group['tests'][0], project=str(root),
                       arm='A', stage='test', attempt=0, proposal=h0, request='2'*64, seconds=1800, tokens=90000,
                       until=time.time()+60, original_seconds=1800, settings='3'*64)
        with self.assertRaisesRegex(ValueError, 'dispatch stopped'):
            trial.authorize(self.project, grant)
        report = trial.score(self.project, signed('study-reveal', plan=study))
        self.assertEqual(report['dispatch_stop'], stopped)
        self.assertEqual((report['planned_positions'], report['recorded_positions']), (4, 0))
        self.assertFalse(report['full_evidence'])
        self.assertFalse(report['all_comparisons_confirmed'])

    def test_screen_distinguishes_novelty_missing_data_and_known_success(self):
        ids = [r.digest(i) for i in range(29)]
        plan = dict(mode='screen', archive=['a'*64], human_seconds=5,
                    groups=[dict(id=group, batch='p2', tests=ids[:8]) for group in ids])
        rows = []
        for group in ids:
            for arm in ('reference', 'P2'):
                rows.append(dict(group=group, arm=arm, tests=[int(arm == 'P2')]*8, critical=False,
                                 candidate='a'*64, **{'class': 'known', 'receipt': r.digest([group, arm])},
                                 frozen=10, opened=11, seconds=1, tokens=20, human_seconds=1))
        report = trial.measure(plan, rows, 10)
        self.assertTrue(report['stop_zero_discoveries'])
        self.assertAlmostEqual(report['zero_discovery_rate_upper'], .0981446)
        self.assertEqual(report['net_successes_against_reference']['p2/P2'], 8*29)
        rows[-1]['tokens'] = None
        incomplete = trial.measure(plan, rows, 10)
        self.assertFalse(incomplete['stop_zero_discoveries'])
        rows[-1]['tokens'] = 20
        rows[-1]['candidate'] = 'b'*64
        novel = trial.measure(plan, rows, 10)
        self.assertFalse(novel['stop_zero_discoveries'])
        self.assertEqual(len(novel['discoveries']), 1)

    def test_parent_comparison_needs_a_completed_positive_screen_with_same_method_and_settings(self):
        scope = self.registration['scope']
        methods = dict(P0=r.seed('P'), P1='a'*64, P2='b'*64)
        with r.catalog(self.registration['id']) as db:
            config = r.descriptor(db, scope)

            def screen(name, found=None, **status):
                groups = [dict(id=r.digest(('screen group', name, i)), batch='p2') for i in range(29)]
                packet = self.judgement('study-plan', mode='screen', groups=groups, methods=methods,
                                        settings='c'*64, human_seconds=20)
                with r.write(db):
                    ref = evidence.save(db, packet, scope, None)
                    r.event(db, 'study-'+ref, 'study-preregistered', dict(profile=scope, plan=ref))
                    if found is not None:
                        reveal = evidence.save(db, self.judgement('study-reveal', plan=ref), scope, None)
                        r.event(db, 'study-reveal-'+ref, 'study-revealed', dict(evidence=reveal))
                        discoveries = [dict(arm='P2', group=groups[0]['id'], bundle='d'*64,
                                            semantic_class='counting')] if found else []
                        report = dict(mode='screen', discoveries=discoveries, **status)
                        r.event(db, 'study-results-'+ref, 'study-results', dict(evidence=reveal, report=report))
                return dict(screen=ref, methods=methods, settings='c'*64)

            with self.assertRaisesRegex(ValueError, 'completed screen result'):
                trial.require_positive_screen(db, scope, screen('in progress'), config)
            with self.assertRaisesRegex(ValueError, 'confirmed P2 discovery'):
                trial.require_positive_screen(db, scope, screen('zero discoveries', False, stop_zero_discoveries=True), config)
            with self.assertRaisesRegex(ValueError, 'confirmed P2 discovery'):
                trial.require_positive_screen(db, scope, screen('stopped', True, dispatch_stop={}), config)
            positive = screen('confirmed', True, full_evidence=False)
            trial.require_positive_screen(db, scope, positive, config)
            for field, value in (('settings', 'e'*64), ('methods', dict(methods, P2='e'*64))):
                with self.assertRaisesRegex(ValueError, 'different methods, settings'):
                    trial.require_positive_screen(db, scope, dict(positive, **{field: value}), config)

    @unittest.skipUnless(shutil.which('openssl'), 'blind witness signing requires openssl')
    def test_proposer_study_balances_feedback_freezes_choices_and_charges_shared_runs_once(self):
        known = h('Check previously reported precedence.')
        fresh = h('Exercise a zero flag before the fallback path.')
        r.stage_demo(self.project, known)
        private_keys, public_keys = [], []
        for index in range(2):
            key = self.base/f'review-{index}.pem'
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', str(key)],
                           capture_output=True, check=True)
            private_keys.append(key)
            public_keys.append(subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout']).decode())
        plan_group = dict(id=r.digest('paired group'), batch='p2', development=r.digest('D input'),
                          validation=r.digest('V source'), decoy=r.digest('decoy'), tests=[r.digest(('T', i)) for i in range(8)])
        group = plan_group['id']
        h0, p0 = r.seed('H'), r.seed('P')
        archive = [r.digest(r.SEEDS['H']), r.digest(known)]
        plan = trial.register_project_plan(self.project, self.judgement(
            'study-plan', mode='calibration', groups=[plan_group], archive=archive, methods=dict(P0=p0, P1=p0, P2=p0),
            history=[], reviewers=public_keys, settings='3'*64, human_seconds=600))
        learning.allow_learning(self.project, 960, 48000, 8, time.time()+3600)
        feedback = {}
        for role, flag in (('development', 'a'), ('decoy', 'b')):
            witness = self.judgement('search-feedback', plan=plan, group=group, source=plan_group[role],
                                     check='AC-1', contract='Check values.', input=f'--{flag} 0', expected='zero', actual='skip')
            feedback[role] = dict(packet=witness, category='CLI precedence', signature=r.digest(flag))
        opened = trial.search.open(self.project, self.judgement('study-search-open', plan=plan, group=group, **feedback))
        self.assertEqual(opened['reference'], h0)
        with self.assertRaisesRegex(ValueError, 'another group or arm'):
            learning.search.reserve(self.registration, feedback['development']['packet'], 'Q', 0)
        roles = ('P0', 'P1', 'P2', 'Q')
        for arm in roles:
            expected = feedback['decoy' if arm == 'Q' else 'development']['packet']
            for attempt in (0, 1):
                reservation = learning.search.reserve(self.registration, expected, arm, attempt)
                self.assertEqual(reservation['maximum_tokens'], 6000)
                facts = {key: expected['body'][key] for key in evidence.FAILURE_FACTS}
                self.assertIn('\nObserved development feedback:\n'+r.encode(facts)+'\n', reservation['prompt'])
                candidate = known if arm == 'P1' else fresh
                reply = 'invalid' if attempt or arm == 'P0' else r.encode(
                    dict(parent=h0, hypothesis='Try the input precedence.', bundle=candidate))
                ticket = self.item(reservation['ticket'])
                proof = self.observation(ticket, reply=reply)
                proof['body']['attempts'][0]['response']['receipt'] = 'proposer-'+ticket['id']
                if arm == 'P2' and attempt == 0:
                    drifted = evidence.envelope(dict(proof['body'], settings='4'*64))
                    rejected = evidence.analyze(ticket, self.config(), drifted)
                    self.assertEqual((rejected['settings_match'], rejected['complete_evidence'], rejected['tokens']), (False, False, 29))
                accepted = learning.finish(self.project, ticket['id'], proof)
                self.assertEqual(bool(accepted['proposal']), not attempt and arm != 'P0')
        premature = self.base/'holdout-premature'
        premature.mkdir()
        bad = self.judgement('evaluation-grant', plan=plan, group=group, arm='reference', stage='test',
                             source=plan_group['tests'][0], attempt=0, proposal=h0, project=str(premature),
                             request=r.digest('T goal'), seconds=360, tokens=18000, until=time.time()+360)
        with self.assertRaisesRegex(ValueError, 'require sealed choices'):
            trial.authorize(self.project, bad)
        with r.catalog(self.registration['id']) as db:
            pins = {arm: learning.search.proposals(db, self.registration['scope'], plan, group, arm, h0)[0] for arm in roles}
        for arm, positions in pins.items():
            for position, proposal in positions.items():
                for case, key in enumerate(opened['validation']):
                    self.evaluation_run(self.base/f'select-{arm}-{position}-{case}', plan, key, arm, proposal, position > 0,
                                        authorize=trial.authorize, group=group, stage='selection', attempt=position,
                                        seconds=180, tokens=9000, settings='3'*64)
        freeze = self.judgement('study-search-freeze', plan=plan, group=group)
        blind_material = trial.search.freeze(self.project, freeze)
        self.assertEqual(blind_material['candidates'], {r.digest(fresh): fresh})
        blind_history = trial.search.review_archive(self.project, self.judgement('study-review-archive', plan=plan))
        self.assertEqual(blind_history, dict(archive=blind_material['archive'], bundles={archive[0]: r.SEEDS['H'], archive[1]: known}))
        seal_packet = self.judgement('study-search-seal', plan=plan, group=group)
        with self.assertRaisesRegex(ValueError, 'both blind review positions'):
            trial.search.seal(self.project, seal_packet)
        behavior = r.digest('zero-case behavior')
        for private, public in zip(private_keys, public_keys):
            stamp = time.time()
            review = self.judgement('study-blind-review', plan=plan, group=group, candidate=r.digest(fresh),
                                    archive=blind_material['archive'], reviewer=trial.search.reviewer_key(public),
                                    started=stamp, at=stamp, human_seconds=0, novel=True, behavior=behavior,
                                    difference=dict(trigger='explicit zero', action='use zero', result='no fallback'),
                                    **{'class': 'explicit zero precedence'})
            signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(private)],
                                                input=r.encode(review['body']).encode())
            review['signature'] = base64.b64encode(signature).decode()
            trial.search.review(self.project, review)
        sealed = trial.search.seal(self.project, seal_packet)
        self.assertEqual(sealed['physical']['P2'], sealed['physical']['Q'])
        self.assertEqual(sealed['physical']['P0'], 'reference')
        for index, source in enumerate(plan_group['tests']):
            for arm in trial.search.test_order(plan, group, source, sealed, 'calibration'):
                proposal = h0 if arm == 'reference' else pins[arm][1]
                passed = arm != 'reference' or index >= 6
                proved = {behavior: True} if arm in ('P2', 'Q') and index < 5 else None
                self.evaluation_run(self.base/f'test-{index}-{arm}', plan, source, arm, proposal, passed,
                                    authorize=trial.authorize, group=group, stage='test', seconds=360, tokens=18000,
                                    behavior=proved, settings='3'*64)
        report = trial.score(self.project, self.judgement('study-reveal', plan=plan))
        self.assertTrue(report['full_evidence'])
        self.assertFalse(report['all_comparisons_confirmed'])
        self.assertEqual({row['arm'] for row in report['discoveries']}, {'P2', 'Q'})
        self.assertEqual(report['net_successes_against_reference']['p2/P1'], 6)
        self.assertEqual(report['physical_totals']['tokens'], 46*29)
        self.assertEqual(sum(row['stage'] == 'test' for row in report['execution_ledger'] if 'stage' in row), 24)

    def test_paired_delivery_training_replays_qualification_and_charges_all_attempts(self):
        h0, p0 = r.seed('H'), r.seed('P')
        settings = '3'*64
        item, _ = self.start()
        feedback_id = self.failure(item)
        original_judge = self.judge(item, False)
        original_judge['body']['human_seconds'] = 2
        evidence.settle(self.project, item['id'], self.observation(item), original_judge)
        with r.catalog(self.registration['id']) as db:
            feedback = evidence.read(db, feedback_id, self.registration['scope'])['body']
        group = r.digest('paired deployment')
        validation = [r.digest(('validation', index)) for index in range(2)]
        rounds = [dict(gates=[r.digest(('gate', turn, index)) for index in range(8)], trial=r.digest(('trial', turn)))
                  for turn in range(2)]
        tests = [r.digest(('unseen delivery', index)) for index in range(3)]
        plan_packet = self.judgement('deployment-plan', group=group, feedback=feedback_id, validation=validation,
                                     rounds=rounds, tests=tests, method=p0, settings=settings, until=time.time()+3600,
                                     prior={'C': [], 'D': []}, human_seconds=60)
        with self.assertRaisesRegex(ValueError, 'earlier research already exceeds deployment allowance'):
            trial.deployment.register(self.project, evidence.envelope(dict(plan_packet['body'], human_seconds=1)))
        plan = trial.deployment.register(self.project, plan_packet)
        self.assertEqual(trial.deployment.register(self.project, plan_packet), plan)
        seal = self.judgement('deployment-seal', plan=plan)
        with self.assertRaisesRegex(ValueError, 'complete validation'):
            trial.deployment.seal(self.project, seal)
        matched = {key: feedback[key] for key in ('source', 'check', 'contract', 'input', 'expected', 'actual')}
        feedback_packet = self.judgement('search-feedback', plan=plan, group=group, **matched)
        witness = dict(packet=feedback_packet, category='CLI compatibility', signature=r.digest('empty flag'))
        open_packet = self.judgement('study-search-open', plan=plan, group=group, development=witness, decoy=None)
        wrong = evidence.envelope(dict(feedback_packet['body'], input='--another-flag'))
        bad_open = evidence.envelope(dict(open_packet['body'], development=dict(witness, packet=wrong)))
        with self.assertRaisesRegex(ValueError, 'differs from the settled development case'):
            trial.deployment.open(self.project, bad_open)
        opened = trial.deployment.open(self.project, open_packet)
        self.assertEqual(opened['reference'], h0)
        self.assertEqual(opened['validation'], validation)
        learning.allow_learning(self.project, 480, 24000, 4, time.time()+3600)
        candidates = {
            'C': [h('Check the empty option.'), None],
            'D': [h('Exercise empty and unset inputs.'), h('Verify the fallback independently.')],
        }
        prompts = set()
        for arm, suggestions in candidates.items():
            for attempt, bundle in enumerate(suggestions):
                reservation = learning.search.reserve(self.registration, feedback_packet, arm, attempt)
                prompts.add(reservation['prompt'])
                facts = {key: matched[key] for key in evidence.FAILURE_FACTS}
                self.assertIn('\nObserved development feedback:\n'+r.encode(facts)+'\n', reservation['prompt'])
                self.assertEqual(reservation['frame']['proposal_id'], p0)
                reply = (r.encode(dict(parent=h0, hypothesis='Preserve explicit input.', bundle=bundle))
                         if bundle else 'invalid')
                ticket = self.item(reservation['ticket'])
                self.assertEqual(ticket['binding']['parent'], h0)
                host_packet = self.observation(ticket, reply=reply)
                host_packet['body']['attempts'][0]['response']['receipt'] = 'proposer-'+ticket['id']
                self.assertEqual(bool(learning.finish(self.project, ticket['id'], host_packet)['proposal']), bool(bundle))
        self.assertEqual(len(prompts), 1)
        with r.catalog(self.registration['id']) as db:
            pins = {arm: learning.search.proposals(db, self.registration['scope'], plan, group, arm, h0)[0] for arm in candidates}

        def execute(arm, source, proposal, passed, stage, index=0):
            return self.evaluation_run(self.base/f'{stage}-{arm}-{index}-{source}', plan, source, arm, proposal, passed,
                                       authorize=trial.authorize, group=group, stage=stage, attempt=index,
                                       seconds=180 if stage == 'selection' else 360,
                                       tokens=9000 if stage == 'selection' else 18000, settings=settings)

        for arm, policies in pins.items():
            for index, proposal in policies.items():
                for case, source in enumerate(validation):
                    execute(arm, source, proposal, index == 1 or index == 2 and case == 0, 'selection', index)
        frozen = trial.deployment.freeze(self.project, self.judgement('deployment-freeze', plan=plan))
        self.assertEqual(frozen['arms']['D']['candidates'], [pins['D'][1], pins['D'][2]])

        def qualify(index, enrolled):
            for source in rounds[index]['gates']:
                execute('reference', source, h0, False, 'gate', index)
                for arm in enrolled:
                    execute(arm, source, pins[arm][index+1], True, 'gate', index)
            for arm in enrolled:
                result = trial.deployment.qualify(self.project, self.judgement('deployment-gate-result', plan=plan,
                                                                              arm=arm, attempt=index))
                self.assertEqual((result['wins'], result['losses'], result['passed']), (8, 0, True))

        qualify(0, ['C', 'D'])
        with self.assertRaisesRegex(ValueError, 'trial requires a passed gate'):
            execute('D', tests[0], pins['D'][1], True, 'test')
        with self.assertRaisesRegex(ValueError, 'complete both deployment qualification and trial paths'):
            trial.deployment.seal(self.project, seal)
        execute('C', rounds[0]['trial'], pins['C'][1], True, 'test')
        execute('D', rounds[0]['trial'], pins['D'][1], False, 'test')
        qualify(1, ['D'])
        execute('D', rounds[1]['trial'], pins['D'][2], True, 'test', 1)
        certificate = trial.deployment.seal(self.project, seal)
        self.assertTrue(certificate['complete'])
        self.assertEqual(certificate['arms']['D']['index'], 1)
        self.assertEqual({name: row['proposal'] for name, row in certificate['deployment'].items()},
                         {'C': pins['C'][1], 'D': pins['D'][2]})
        self.assertEqual(certificate['costs']['C']['tokens'], 24*29)
        self.assertEqual(certificate['costs']['D']['tokens'], 43*29)
        self.assertEqual(certificate['costs']['physical_total']['tokens'], 58*29)
        self.assertEqual([certificate['costs'][arm]['human_seconds'] for arm in ('C', 'D', 'physical_total')], [2, 2, 2])
        production, _ = self.start()
        self.assertEqual(production['frame']['proposal_id'], h0)

        with r.catalog(self.registration['id']) as db:
            archive = [row[0] for row in db.execute("SELECT DISTINCT bundle FROM proposal WHERE slot='H' ORDER BY bundle")]
        groups = [dict(id=r.digest(('delivery', index)), batch='delivery', development=None, validation=None,
                       tests=[source], decoy=None) for index, source in enumerate(tests)]
        final = self.judgement('study-plan', groups=groups, mode='calibration', archive=archive, human_seconds=0,
                               methods=dict(P0=p0, P1=p0, P2=p0), settings=settings, deployment=certificate['deployment'])
        with self.assertRaisesRegex(ValueError, 'already exposed'):
            trial.register_project_plan(self.project, final)
        final['body']['training'] = plan
        forged = evidence.envelope(dict(final['body'], deployment=dict(certificate['deployment'], D=certificate['deployment']['C'])))
        with self.assertRaisesRegex(ValueError, 'deployment seal differs'):
            trial.register_project_plan(self.project, forged)
        study = trial.register_project_plan(self.project, final)
        self.assertEqual(trial.register_project_plan(self.project, final), study)
        with self.assertRaisesRegex(ValueError, 'already assigned'):
            trial.register_project_plan(self.project, evidence.envelope(dict(final['body'], human_seconds=1)))
        report = trial.score(self.project, self.judgement('study-reveal', plan=study))
        self.assertEqual(report['historical_costs']['physical_total']['tokens'], 58*29)
        self.assertFalse(report['all_comparisons_confirmed'])

    def test_deployment_seal_preserves_cost_observed_before_a_stop(self):
        item, _ = self.start()
        feedback_id = self.failure(item)
        evidence.settle(self.project, item['id'], self.observation(item), self.judge(item, False))
        with r.catalog(self.registration['id']) as db:
            feedback = evidence.read(db, feedback_id, self.registration['scope'])['body']
        group = r.digest('stopped deployment')
        plan = trial.deployment.register(self.project, self.judgement(
            'deployment-plan', group=group, feedback=feedback_id, validation=[r.digest(('V', i)) for i in range(2)],
            rounds=[dict(gates=[r.digest(('G', n, i)) for i in range(8)], trial=r.digest(('canary', n))) for n in range(2)],
            tests=[r.digest('unseen')], method=None, settings='3'*64, until=time.time()+3600, prior={'C': [], 'D': []}, human_seconds=60))
        matched = {key: feedback[key] for key in ('source', 'check', 'contract', 'input', 'expected', 'actual')}
        witness = self.judgement('search-feedback', plan=plan, group=group, **matched)
        trial.deployment.open(self.project, self.judgement('study-search-open', plan=plan, group=group, decoy=None,
                              development=dict(packet=witness, category='CLI compatibility', signature=r.digest('empty flag'))))
        learning.allow_learning(self.project, 480, 24000, 4, time.time()+3600)
        allocation = learning.search.reserve(self.registration, witness, 'C', 0)
        with self.assertRaisesRegex(ValueError, 'invalid proposer study arm'):
            learning.search.reserve(self.registration, witness, 'D', 0)
        proof = self.observation(self.item(allocation['ticket']), covered=False)
        proof['body']['terminal'] = None
        learning.finish(self.project, allocation['ticket'], proof)
        trial.stop_dispatch(self.project, self.judgement('study-stop', plan=plan, reason='missing raw receipt', notes='Partial coverage.'))
        cert = trial.deployment.seal(self.project, self.judgement('deployment-seal', plan=plan))
        self.assertFalse(cert['complete'])
        self.assertEqual(cert['arms']['C']['state'], 'stopped')
        self.assertEqual(cert['arms']['D']['state'], 'method-unavailable')
        self.assertEqual(cert['costs']['physical_total']['tokens'], 29)
        self.assertEqual(len(cert['unresolved']), 1)
        self.assertEqual(cert['unresolved'][0]['actual'],
                         dict(evidence=r.digest(proof), seconds=None, tokens=None, known_tokens=29))

    def test_study_cannot_reuse_holdout_source_across_registrations(self):
        method_id = r.seed('P')
        group = dict(id='1'*64, batch='delivery', development=None, validation=None, tests=['2'*64], decoy=None)
        plan = self.judgement('study-plan', mode='calibration', groups=[group], archive=[r.digest(r.SEEDS['H'])],
                              methods=dict(P0=method_id, P1=method_id, P2=method_id), settings='3'*64, human_seconds=5)
        first = trial.register_project_plan(self.project, plan)
        self.assertEqual(first, trial.register_project_plan(self.project, plan))
        group['id'] = '4'*64
        with self.assertRaisesRegex(ValueError, 'already exposed'):
            trial.register_project_plan(self.project, plan)


if __name__ == '__main__':
    unittest.main()
