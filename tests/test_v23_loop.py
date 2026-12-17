"""Isolated A/B calibration from real entry hooks and checks to the policy Inbox."""
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import shlex
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import uuid

import test_context_submit as ordinary
import test_desktop_delivery as desktop
import test_rsi_policy as policy


ROOT = Path(__file__).resolve().parents[1]
delivery = desktop.delivery
capture = delivery.host.module('goal_context')
r = policy.r


def cli(*args):
    return json.loads(subprocess.check_output([sys.executable, '-B', str(ROOT/'devtools/evaluate_delivery.py'),
                                                *map(str, args)], text=True))


class LoopIntegration(unittest.TestCase):
    def setUp(self):
        self.desktop = desktop.DesktopDelivery()
        self.desktop.setUp()
        self.addCleanup(self.desktop.doCleanups)
        self.registry = policy.Registry()
        self.registry.setUp()
        self.addCleanup(self.registry.doCleanups)
        self.registry.observation = self.messages
        self.entry_outputs = {}
        self.ordinary = ordinary.ContextEntry()
        self.ordinary.setUp()
        self.addCleanup(self.ordinary.doCleanups)
        self.inbox = self.registry.base/'inbox'
        self.inbox.mkdir()
        self.intake = self.registry.base/'intake'
        self.intake.mkdir()
        enrolled = patch.dict(os.environ, GOAL_LOOP_RELEASE_INTAKE=str(self.intake))
        enrolled.start()
        self.addCleanup(enrolled.stop)
        self.desktop.env['GOAL_LOOP_RELEASE_INTAKE'] = str(self.intake)
        self.rows = []
        self.labels = []

    def store(self, name, body):
        path = self.registry.base/name
        path.write_text(json.dumps(body))
        return path

    def register(self, project):
        registry = self.registry
        reg = r.register(project, policy.profile(policy.host.NATIVE), registry.registration['id'])
        registry.project, registry.registration = project, reg

    def entry_ticket(self, project, run, payload):
        key, = [row['id'] for row in r.status(project)['tickets'] if row['run'] == run]
        self.entry_outputs[key] = payload
        return self.registry.item(key)

    def test_fresh_run_leaves_project_policy_out_of_every_shortcut(self):
        rule = 'Read the source revision before reporting the result.'
        tools = [('Read', dict(file_path='answer')), ('Glob', dict(pattern='*.md')),
                 ('Grep', dict(path='.', pattern='revision')), ('Write', dict(file_path='.goal/goal.md', content='goal')),
                 ('Edit', dict(file_path='answer', old_string='before', new_string='after'))]
        for name, args in tools:
            with self.subTest(name=name):
                fixture = ordinary.ContextEntry()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                project, state = fixture.f.project.resolve(), fixture.f.state
                (project/'answer').write_text('before')
                self.register(project)
                r.stage_demo(project, policy.h(rule))
                fixture.native_hook('UserPromptSubmit', prompt='/goal-loop Inspect the source revision.')
                prompt, = (state/'evidence/host').glob('prompt-*.json')
                transcript = json.loads(prompt.read_bytes())['payload']['native_transcript']
                call = dict(tool_name=name, tool_input=args, tool_use_id='original', transcript_path=transcript)
                self.assertEqual(fixture.native_hook('PreToolUse', **call), {})
                run = json.loads((state/'runner.json').read_bytes())
                self.assertIsNone(run['deadline'])

                def returned(**override):
                    return fixture.native_hook('PostToolUse', **dict(call, **override), tool_response='ok')

                for changed in [dict(tool_use_id='parallel'), dict(agent_id='worker'),
                                dict(transcript_path=transcript+'-other'), dict(tool_input=dict(args, other='changed'))]:
                    self.assertNotIn('GOAL_LOOP_POLICY', json.dumps(returned(**changed)))
                if name == 'Write':
                    (state/'goal.md').write_text(args['content'])
                with ThreadPoolExecutor(2) as executor:
                    first, duplicate = list(executor.map(lambda _: returned(), range(2)))
                self.assertEqual(first, duplicate)
                self.assertNotIn('GOAL_LOOP_POLICY', json.dumps(first))
                self.assertEqual(r.status(project)['tickets'], [])
                if name == 'Write':
                    self.assertIn('Record the original objective', json.dumps(first))
                if name == 'Read':
                    subprocess.run([sys.executable, '-I', str(ROOT/'scripts/goal_commands.py'), 'pause',
                                    '--project', str(project)], check=True, capture_output=True)
                    self.assertEqual(returned(), {})

    def test_registered_desktop_with_old_project_policy_starts_goal_local(self):
        desk = self.desktop
        desk.env['HOME'] = os.environ['HOME']
        self.register(desk.root)
        delivery.authorize(desk.root, dict(objective=desk.objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[desk.objective], inputs=['check.py'],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'])]))
        r.stage_demo(desk.root, policy.h('Check the previous project revision.'))
        desk.hook('UserPromptSubmit', prompt=desk.prompt)
        record = delivery.current(desk.root)
        self.assertEqual(record['method_scope'], 'goal')
        for _ in range(2):
            result = desk.hook('PostToolUse', tool_name='Read', tool_input=dict(file_path=str(desk.artifact)),
                               tool_use_id='registered-read', tool_response=desk.artifact.read_text())
            self.assertNotIn('GOAL_LOOP_POLICY', json.dumps(result))
        self.assertEqual(r.status(desk.root)['tickets'], [])

    def test_failed_shortcut_keeps_explicit_entry_available(self):
        fixture = self.ordinary
        project = fixture.f.project.resolve()
        self.register(project)
        r.stage_demo(project, policy.h('Check the source revision.'))
        fixture.native_hook('UserPromptSubmit', prompt='/goal-loop Read a project file.')
        prompt, = (fixture.f.state/'evidence/host').glob('prompt-*.json')
        call = dict(tool_name='Read', tool_input={'file_path':'missing'}, tool_use_id='failed',
                    transcript_path=json.loads(prompt.read_bytes())['payload']['native_transcript'])
        self.assertEqual(fixture.native_hook('PreToolUse', **call), {})
        self.assertEqual(fixture.native_hook('PostToolUseFailure', **call), {})
        self.assertFalse(r.status(project)['tickets'])
        explicit = json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'),
                                                        'enter', str(project), '--context']))
        self.assertFalse(explicit.get('_rsi'))
        self.assertEqual(r.status(project)['tickets'], [])

    def native_entry(self, fixture, request):
        project = fixture.f.project.resolve()
        self.register(project)
        fixture.native_hook('UserPromptSubmit', prompt='/goal-loop '+request)
        # Resume a host binding written before goal-local methods were introduced.
        delivery.host.begin(project, 'claude', fixture.review_session, request=request)
        path, = (project/'.goal/evidence/host').glob('session-*.json')
        legacy = delivery.host.load(path)
        legacy.pop('method_scope', None)
        delivery.host.save(path, legacy)
        output = json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT/'scripts/goal_host.py'),
                                                    'enter', str(project), '--context']))
        return self.entry_ticket(project, output['host']['run'], output)

    def messages(self, ticket, *, reply=None):
        if ticket['role'] == 'proposer':
            return policy.evidence.envelope(self.registry.native_proposal(ticket, reply))
        packet = self.registry.native_executor(ticket)
        bootstrap, business = packet['body']['attempts']
        output = self.entry_outputs[ticket['id']]
        blocks = business['request']['messages'][0]['content']
        if carrier := ticket['binding'].get('carrier'):
            bootstrap['response']['content'] = [dict(type='tool_use', id=carrier['tool_use_id'], name='Read',
                                                     input=dict(file_path=carrier['file']))]
            text, context = output
            blocks[:] = [dict(type='tool_result', tool_use_id=carrier['tool_use_id'], content=text),
                         dict(type='text', text='<system-reminder>\nPostToolUse:Read hook additional context: '+
                              context+'\n</system-reminder>')]
        else:
            blocks[0]['content'] = r.encode(output)
        return packet

    def following_use(self, name, independent_judge=None):
        fixture = ordinary.ContextEntry()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.review_session = str(uuid.uuid4())
        item = self.native_entry(fixture, name)
        judgement = independent_judge(item) if independent_judge else self.registry.judge(item)
        packet = self.messages(item)
        self.store(name+'.json', packet)
        result = policy.evidence.settle(self.registry.project, item['id'], packet, judgement)
        self.assertTrue(result['loaded'])
        return item, result

    def restart_inbox(self, project, inbox):
        # A fresh interpreter has neither the previous Inbox's applied cache nor its DB connection.
        program = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import goal_policy_service as service
project, inbox = map(Path, sys.argv[2:])
print(service.r.encode(service.Inbox(inbox).receive(project, service.r.configured(project))))
"""
        return json.loads(subprocess.check_output(
            [sys.executable, '-I', '-c', program, str(ROOT/'scripts'), str(project), str(inbox)], text=True))

    def transitions(self, scope):
        with r.catalog(self.registry.registration['id']) as db:
            head = dict(r.head(db, scope, 'H'))
            events = [dict(id=row['id'], kind=row['kind'], body=r.decode(row['body'])) for row in db.execute(
                "SELECT id, kind, body FROM event WHERE kind IN ('activate','production-counterexample','withdraw') "
                "AND json_extract(body, '$.scope')=? ORDER BY created, id", (scope,))]
        return dict(head=head, events=events)

    def score(self, project, path, event, actual, tool, gate, output, expected):
        raw = path.read_bytes()
        record = (capture.verification_receipt(raw, strict=True) if path.name == 'verification-feedback.json'
                  else delivery.host.load(path))
        observer = self.witness.module('release_evidence', 'devtools')
        self.assertTrue(gate['completion_verified'])
        self.assertEqual(output.read_bytes(), expected)
        admissions = [delivery.host.load(p) for p in self.intake.glob('submission-*.json')]
        admission, = [row for row in admissions if row['project'] == str(project)]
        binding = delivery.host.load(self.intake/('binding-'+admission['submission']+'.json'))
        self.assertEqual(binding['control_run'], record['run'])
        submission = admission['submission']
        packet = cli('loop-decisions', path, '--decision', event)
        scope = {k: packet[k] for k in ('control_run', 'before_sha256', 'basis', 'decision')}
        self.assertNotIn('advised_action', packet)
        expected_file = self.store('expect-'+event+'.json', dict(scope, allowed_actions=['change'],
            reason='The same saved input still returns the same failing criterion. Inspect the concrete disagreement.'))
        observed_file = self.store('actual-'+event+'.json', dict(scope, run=submission, actual_action=actual,
            action_receipt=tool, reason='Read the authorized example.' if actual == 'change' else 'Repeated the same check.'))
        self.labels.extend(cli('loop-decisions', path, '--decision', event, '--expectation', expected_file,
                               '--observed', observed_file))
        self.rows.append(dict(cli('loop-decisions', path), run=submission, receipt=str(path), accepted=True,
                              deadline_mode='unlimited', delivered_on_time=None, delivered=True,
                              interventions=0, completion_claimed=True,
                              work=observer.observed_work(project/'.goal', path, record, delivery)))
        records = self.store('replay-window.json', dict(runs=self.rows))
        labels = self.store('judgements.json', self.labels)
        report = cli('loop-score', records, '--labels', labels)
        self.assertEqual(report, cli('loop-score', records, '--labels', labels))
        return report

    def business(self, item, gate, output, passed, behavior=None):
        values = dict(artifact=r.sha(output.read_bytes()), gate={key: gate[key] for key in
                      ('project', 'head', 'checks', 'completion_verified')}, check=passed, critical=False,
                      at=time.time(), human_seconds=0, ticket=item['id'], run=item['run'], session=item['session'])
        if behavior is not None:
            values['behavior_checks'] = behavior
        return self.registry.judgement('business', **values)

    def test_loss_changes_the_following_action_and_only_verified_effect_changes_the_next_pin(self):
        spec = importlib.util.spec_from_file_location('v23_witness', ROOT/'devtools/capture_rsi_feedback.py')
        self.witness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.witness)
        ordinary_entry = self.ordinary
        project = ordinary_entry.f.project.resolve()
        ticket = self.native_entry(ordinary_entry, 'deliver answer')
        ordinary_entry.author(dict(context=ordinary_entry.f.view()))
        contract = ordinary_entry.f.state/'goal.md'
        contract.write_text(contract.read_text().replace('\n## Approval',
            '\n- AC-2 | direct presence check of the same answer | check: `test -s answer` | expected: exit=0\n\n## Approval'))
        self.assertEqual(ordinary_entry.stamp(ordinary_entry.f.view()).returncode, 0)
        answer = project/'answer'
        answer.write_text('wrong')

        def measure(call):
            view = ordinary_entry.f.view()
            command = view['verify_current']
            ordinary_entry.native_hook('PreToolUse', tool_name='Bash', tool_use_id=call, tool_input=dict(command=command))
            observed = subprocess.run(shlex.split(command), capture_output=True, text=True)
            self.assertEqual(observed.returncode, 2, observed.stdout+observed.stderr)
            callback = dict(tool_name='Bash', tool_use_id=call, tool_input=dict(command=command),
                            tool_response=dict(stdout=observed.stdout))
            ordinary_entry.native_hook('PostToolUseFailure', **callback)
            ordinary_entry.native_hook('PostToolUseFailure', **callback)
            return json.loads(observed.stdout.split('CONTEXT: FEEDBACK ')[1])['decision']

        measure('a-first')
        decision = measure('a-repeated')
        measure('a-extra')
        ordinary_entry.native_hook('PreToolUse', tool_name='Read', tool_use_id='a-diagnose',
                                   tool_input=dict(file_path=str(answer)))
        self.assertEqual(answer.read_bytes(), b'wrong')
        ordinary_entry.native_hook('PostToolUse', tool_name='Read', tool_use_id='a-diagnose',
                                   tool_input=dict(file_path=str(answer)), tool_response='wrong')
        view, closing = ordinary_entry.f.request(expected_step='verify-current-revision')
        closing['checks_pass'] = 2
        Path(view['close_input']['path']).write_text(json.dumps(closing))
        view = ordinary_entry.f.view()
        review = view['submissions']['close']['review']
        judged = dict(requirement='deliver answer', criteria=['AC-1'], artifact='answer', verdict='PASS',
                      counterexample=None, observation='The saved bytes are exactly correct.')
        ordinary_entry.native_review(review, dict(coverage=[judged]), 'a-coverage')
        ordinary_entry.f.execute(ordinary_entry.f.view(), 'close')
        gate_a = json.loads(ordinary_entry.f.execute(ordinary_entry.f.view(), 'receipt').stdout)
        self.store('gate-A.json', gate_a)
        path_a = project/'.goal'/capture.VERIFICATION_FEEDBACK
        score_a = self.score(project, path_a, decision, 'continue', 'a-extra', gate_a, answer, b'correct')
        before = cli('loop-decisions', path_a, '--decision', decision)['current']
        self.assertEqual(before['observation'], ['AC-2'])
        self.assertEqual({key: measure['exit'] for key, measure in before['details'].items()}, {'AC-1': 1, 'AC-2': 0})
        self.assertEqual(score_a['qualified'], 1)
        self.assertEqual(score_a['next_review']['loss']['cause'], 'execution')
        self.assertEqual(score_a['work']['by_kind']['check']['avoidable'], 1)
        native = self.registry.observation(ticket)
        self.store('parent-use.json', native)
        self.store('score-A.json', score_a)
        policy.evidence.settle(project, ticket['id'], native, self.business(ticket, gate_a, answer, True))
        loss, _ = self.witness.decision_feedback_body(project, ticket['id'], score_a, path_a)
        self.assertEqual(json.loads(loss['input'])['decision'], decision)
        (self.inbox/'loss.json').write_text(r.encode(policy.evidence.envelope(loss)))
        first = policy.service.Inbox(self.inbox).receive(project, self.registry.registration)
        self.assertIn('loss.json', first['accepted'], first)
        self.assertEqual(first, policy.service.Inbox(self.inbox).receive(project, self.registry.registration))
        self.assertEqual(first, self.restart_inbox(project, self.inbox))
        policy.learning.allow_learning(project, 120, 6000, 1, time.time()+300)
        rule = 'When checks disagree about the same saved item, read the failing example before repeating verification.'
        candidate, _ = self.registry.propose('H', policy.h(rule), r.seed('P'))
        criteria = dict(trigger='two checks disagree on the same saved item', action=rule,
                        gain='one fewer redundant physical check',
                        control='the previously passing direct check and exact deliverable are preserved')
        facts = {name: r.digest(text) for name, text in criteria.items()}
        archived_loss = r.digest(policy.evidence.envelope(loss))
        shadow = dict(feedback=archived_loss,
            parent_output=score_a['next_review']['loss']['advised_action'],
            candidate_output=rule)
        with self.assertRaisesRegex(ValueError, 'no difference'):
            self.registry.qualify(candidate, behavior=facts, shadow=dict(shadow, candidate_output=shadow['parent_output']))
        plan = self.registry.qualify(candidate, behavior=facts, shadow=shadow)
        outside = self.registry.base/'unregistered-project'
        outside.mkdir()
        outside_entry = self.registry.entry(policy.host.NATIVE, project=str(outside))
        self.assertIsNone(self.registry.bind(outside_entry))
        with r.catalog(self.registry.registration['id']) as db:
            parent = r.seed('H')
            head = r.head(db, ticket['scope'], 'H')
            self.assertEqual((head['active'], head['trial']), (parent, candidate))
            self.assertEqual(ticket['frame']['proposal_id'], parent)
            self.assertIn(shadow['candidate_output'], r.policy(db, candidate)['body']['items'])
            self.assertIsNone(db.execute('SELECT id FROM ticket WHERE run=?', (outside_entry['run'],)).fetchone())
            candidate_tickets = db.execute("SELECT count(*) FROM ticket WHERE role='executor' AND scope=? "
                "AND json_extract(frame, '$.proposal_id')=?", (ticket['scope'], candidate)).fetchone()[0]
            self.assertEqual(candidate_tickets, 0)
            qualification = dict(db.execute('SELECT * FROM qualification WHERE scope=? AND proposal=?',
                                             (ticket['scope'], candidate)).fetchone())
            self.store('qualification.json', dict(plan=policy.evidence.read(db, plan, ticket['scope']),
                result=policy.evidence.read(db, qualification['evidence'], ticket['scope']), state=qualification,
                parent_ticket=ticket['id'], decision=decision, before_sha256=score_a['next_review']['loss']['before_sha256'],
                criteria=criteria, unregistered_run_without_ticket=outside_entry['run'],
                candidate_executor_tickets_before_trial=candidate_tickets))

        desk = self.desktop
        desk.env['HOME'] = os.environ['HOME']
        (desk.root/'check.py').write_text('from pathlib import Path\nimport os, sys\n'
            'value = Path(sys.argv[1]).read_bytes()\n'
            'passed = value == b\'print("fixed")\\n\' if os.getenv("GOAL_TRACE_PARENT") else bool(value)\n'
            'sys.exit(not passed)\n')
        delivery.authorize(desk.root, dict(objective=desk.objective, files=['cli.py'], checks=[
            dict(name='Preserve the explicit value', covers=[desk.objective], inputs=['check.py'],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'])]))
        self.register(desk.root)
        admitted = desk.hook('UserPromptSubmit', prompt=desk.prompt)
        current = delivery.current(desk.root)
        self.assertIsNotNone(current, admitted)
        current.pop('method_scope', None)
        delivery.host.save(desk.root/delivery.RECEIPT, current)
        initial = desk.artifact.read_text()
        read = desk.hook('PostToolUse', tool_name='Read', tool_input=dict(file_path=str(desk.artifact)),
                         tool_use_id='b-entry', tool_response=initial)
        context = read['hookSpecificOutput']['additionalContext']
        frame = json.loads(context.removeprefix(policy.host.READ_POLICY_PREFIX))
        trial = self.entry_ticket(desk.root, current['run'], (initial, context))
        self.assertEqual((trial['binding']['behavior_plan'], frame['proposal_id']), (plan, candidate))
        command = shlex.join(delivery.approved(desk.root, desk.objective)['checks'][0]['argv'])
        self.assertEqual(desk.run_check_tool(command, 'b-direct').returncode, 0)
        group = shlex.join(delivery.observe_argv(desk.root))
        desk.run_check_tool(group, 'b-group')
        repeated = delivery.current(desk.root)['decisions'][-1]
        conflict = repeated['diagnostic_trial']
        self.assertEqual(conflict['mode'], 'shadow')
        prior = delivery.host.load(desk.root/conflict['record'])
        self.assertEqual(prior['direct_exit'], 0)
        self.assertIn('AC-1|FAIL|', prior['gate_row'])
        self.assertIn(rule, frame['bundle']['items'])
        self.assertEqual(desk.artifact.read_bytes(), b'print("bad")\n')
        desk.hook('PreToolUse', tool_name='Read', tool_input=dict(file_path=str(desk.artifact)),
                  tool_use_id='b-read')
        desk.hook('PostToolUse', tool_name='Read', tool_input=dict(file_path=str(desk.artifact)),
                  tool_use_id='b-read', tool_response='print("bad")')
        write = dict(tool_name='Edit', tool_input=dict(file_path=str(desk.artifact),
                     old_string='print("bad")',new_string='print("fixed")'), tool_use_id='b-edit')
        self.assertNotEqual(desk.hook('PreToolUse', **write).get('hookSpecificOutput',{}).get('permissionDecision'), 'deny')
        desk.artifact.write_text('print("fixed")\n')
        desk.hook('PostToolUse', **write, tool_response=dict(success=True))
        self.assertEqual(desk.run_check_tool(group, 'b-fixed').returncode, 0)
        user = desk.append(desk.session, 'user', dict(content=desk.prompt))
        text = 'The repair is saved.'
        payload = dict(session_id=desk.session, transcript_path=str(desk.transcript(desk.session)),
                       last_assistant_message=text, stop_hook_active=False)
        with patch.object(delivery, 'launch'):
            delivery.stop(desk.root, delivery.current(desk.root), payload)
        desk.append(desk.session, 'assistant', dict(content=[dict(type='text', text=text)], stop_reason='end_turn'),
                    parentUuid=user['uuid'])
        desk.set_member(desk.session, 'completed', completionResultId=str(uuid.uuid4()),
                        completedAt=datetime.now(timezone.utc).isoformat(), result=text)
        finished = desk.command('goal_delivery.py', 'settle', desk.root, trial['run'])
        self.assertEqual(finished.returncode, 0, finished.stderr)
        final = delivery.current(desk.root)
        gate_b = final['gate']
        self.store('gate-B.json', gate_b)
        report = self.score(desk.root, desk.root/delivery.RECEIPT, repeated['id'], 'change', 'b-read',
                            gate_b, desk.artifact, b'print("fixed")\n')
        self.assertEqual(report['qualified'], 2)
        self.assertEqual(report['work']['by_kind']['check']['avoidable'], 1)
        source = next(row for row in final['decisions'] if row['id'] == repeated['id'])
        step = source['operations'][0]
        first_run, second_run = [row['run'] for row in self.rows]
        calls = report['work']['by_kind']['check']['receipts']
        redundant = {run: [c['call'] for c in calls if c['run'] == run and c['necessary'] is False]
                     for run in (first_run, second_run)}
        self.assertEqual(redundant, {first_run: ['a-extra'], second_run: []})
        self.assertEqual([c['call'] for c in calls if c['run'] == second_run and c['necessary'] is True],
                         ['b-direct', 'b-group', 'b-fixed'])
        control = subprocess.run([sys.executable, '-I', 'check.py', 'cli.py'], cwd=desk.root,
                                 env={k:v for k, v in os.environ.items() if k != 'GOAL_TRACE_PARENT'})
        behavior = {
            facts['trigger']: prior['files'] == repeated['files'] and prior['group_decision'] == repeated['id'],
            facts['action']: step['kind'] == 'Read' and step['path'] == desk.artifact.name and
                             step['tool_use_id'] == 'b-read' and step['ok'] is True,
            facts['gain']: len(redundant[first_run])-len(redundant[second_run]) == 1 and source['outcome']['open_checks'] == [],
            facts['control']: control.returncode == prior['direct_exit'] == 0 and desk.artifact.read_bytes() == b'print("fixed")\n',
        }
        self.assertTrue(all(behavior.values()), behavior)
        pristine = self.registry.base/'pristine-rsi'
        shutil.copytree(r.home(), pristine)
        inbox = self.registry.base/'trial-inbox'
        inbox.mkdir()
        (inbox/'host.json').write_text(r.encode(self.registry.observation(trial)))
        positive = self.business(trial, gate_b, desk.artifact, True, behavior)
        (inbox/'judge.json').write_text(r.encode(positive))
        result = policy.service.Inbox(inbox).receive(desk.root, self.registry.registration)
        self.assertEqual(result['accepted']['host.json']['adoption']['H'], candidate)
        adopted = self.transitions(trial['scope'])
        self.assertEqual([e['kind'] for e in adopted['events']], ['activate'])
        self.assertEqual(result, self.restart_inbox(desk.root, inbox))
        self.assertEqual(self.transitions(trial['scope']), adopted)
        first = delivery.host.load(next(self.intake.glob('submission-*.json')))
        window = self.store('trial-usage-window.json', dict(release_window=dict(
            admissions=[], build_sha256=first['build_sha256']), runs=[]))

        def usage(registry):
            score = cli('loop-score', window, '--intake', self.intake, '--policy-registry', registry)
            self.assertEqual(score['policy_usage']['live']['in_scope'], 0)
            group = score['policy_usage']['calibration']
            self.assertEqual(group['in_scope'], 1)
            seen, = [row['policy_trial'] for row in score['delivery_outcomes']
                     if (row['policy_trial'] or {}).get('in_scope')]
            self.assertEqual((seen['ticket'], seen['version'], seen['plan']), (trial['id'], candidate, plan))
            return group

        measured = usage(r.home())
        for stage in ('trigger', 'loaded', 'action', 'gain', 'control', 'delivery'):
            self.assertEqual(measured[stage], dict(yes=1, no=0, unknown=0, judged=1))
        # Each contrast changes exactly one fact from the indicated reference.
        variants = {}
        observations = {'proved': behavior}
        contrasts = [('not-executed', 'proved', 'action', False, 'not-executed'),
                     ('not-triggered', 'not-executed', 'trigger', False, 'not-triggered'),
                     ('off-trigger-intervention', 'proved', 'trigger', False, 'control-regression'),
                     ('pending', 'proved', 'gain', None, 'pending'),
                     ('no-gain', 'proved', 'gain', False, 'no-gain'),
                     ('control-regression', 'proved', 'control', False, 'control-regression')]
        contrast_receipts = {}
        for case, reference, fact, value, expected in contrasts:
            variant = self.registry.base/case
            alternate = variant/'.goal-loop/rsi'
            shutil.copytree(pristine, alternate)
            copied = observations[case] = dict(observations[reference])
            if value is None:
                del copied[facts[fact]]
            else:
                copied[facts[fact]] = value
            self.assertEqual([k for k in facts if copied.get(facts[k]) != observations[reference].get(facts[k])], [fact])
            with patch.dict(os.environ, HOME=str(variant)):
                branch = variant/'inbox'
                branch.mkdir()
                shutil.copy2(inbox/'host.json', branch/'host.json')
                packet = policy.evidence.envelope(dict(positive['body'], behavior_checks=copied))
                (branch/'judge.json').write_text(r.encode(packet))
                receipt = policy.service.Inbox(branch).receive(desk.root, self.registry.registration)
                self.assertIn('host.json', receipt['accepted'], receipt)
                judged = receipt['accepted']['host.json']
                self.assertTrue(judged['outcome'])
                self.assertEqual(judged['adoption']['behavior'], expected)
                self.assertFalse(judged['adoption']['adopted'])
                variants[case] = judged['adoption']
                state = self.transitions(trial['scope'])
                self.assertEqual(state['head']['active'], parent)
                trace = contrast_receipts[case] = dict(reference=reference, changed=fact, packet=packet,
                    host=r.digest(r.decode((branch/'host.json').read_bytes())), adoption=judged['adoption'], state=state)
                measured = usage(alternate)
                self.assertEqual(measured['loaded']['yes'], 1)
                self.assertEqual(measured['action']['no'], int(case in ('not-triggered', 'not-executed')))
                self.assertEqual(measured['trigger']['no'], int(case in ('not-triggered', 'off-trigger-intervention')))
                self.assertEqual(measured['gain']['unknown'], int(case == 'pending'))
                self.assertEqual(measured['gain']['no'], int(case == 'no-gain'))
                if case == 'pending':
                    late = self.registry.judgement('trial-effect', plan=plan, ticket=trial['id'], run=trial['run'],
                        session=trial['session'], artifact=r.sha(desk.artifact.read_bytes()),
                        receipt=r.digest(report['work']), behavior_checks={facts['gain']: True})
                    (branch/'effect.json').write_text(r.encode(late))
                    repaired = policy.service.Inbox(branch).receive(desk.root, self.registry.registration)
                    self.assertEqual(repaired['accepted']['effect.json']['adoption']['H'], candidate)
                    self.assertEqual(usage(alternate)['gain']['yes'], 1)
                    after_effect = self.transitions(trial['scope'])
                    self.assertEqual([e['kind'] for e in after_effect['events']], ['activate'])
                    self.assertEqual(after_effect['head']['epoch'], state['head']['epoch']+1)
                    restarted = self.restart_inbox(desk.root, branch)
                    self.assertEqual(restarted['accepted']['effect.json'], repaired['accepted']['effect.json'])
                    self.assertEqual(self.transitions(trial['scope']), after_effect)
                    trace.update(effect=late, after_effect=after_effect, restarted=restarted['accepted']['effect.json'])
        self.store('contrasts.json', contrast_receipts)

        # Monitor the same already-passing bytes with B's actual checker. The driver
        # injects a dropped newline under the candidate to exercise rollback.
        passing_bytes = desk.artifact.read_bytes()
        checker = desk.root/'check.py'
        monitor_input = dict(input_sha256=r.sha(passing_bytes), checker_sha256=r.sha(checker.read_bytes()),
                             requirement='Preserve the exact output of the already passing CLI.')
        observations = {}

        def judge_monitor(item):
            active = item['frame']['proposal_id']
            self.assertIn(active, (parent, candidate))
            project_dir = Path(item['binding']['project'])
            artifact = project_dir/'monitor-cli.py'
            artifact.write_bytes(passing_bytes)
            if active == candidate:
                artifact.write_bytes(passing_bytes.removesuffix(b'\n'))
            proc = subprocess.run([sys.executable, '-I', str(checker), str(artifact)], cwd=project_dir,
                                  env=dict(os.environ, GOAL_TRACE_PARENT='monitor'), capture_output=True, text=True)
            observed = observations[item['id']] = dict(monitor_input, ticket=item['id'], version=active,
                run=item['run'], output_hex=artifact.read_bytes().hex(), output_sha256=r.sha(artifact.read_bytes()),
                exit=proc.returncode, stdout=proc.stdout, stderr=proc.stderr, at=time.time())
            packet = self.registry.judge(item, passed=observed['exit'] == 0)
            packet['body']['artifact'] = observed['output_sha256']
            return packet

        following, use = self.following_use('verify-adopted', judge_monitor)
        self.assertEqual(use['proposal'], candidate)
        self.assertFalse(use['outcome'])
        failed = observations[following['id']]
        feedback = self.registry.judgement('feedback', ticket=following['id'], run=following['run'],
            source=r.digest(failed), artifact=failed['output_sha256'], check='exact output', contract=monitor_input['requirement'],
            input=monitor_input['input_sha256'], expected=passing_bytes.hex(), actual=failed['output_hex'],
            failed=failed['at'], ended=time.time(), closure='ended', regression=True)
        with r.catalog(self.registry.registration['id']) as db:
            policy.evidence.verify_feedback_settlement(db, r.descriptor(db, following['scope']), following, feedback['body'])
        regression_inbox = self.registry.base/'regression-inbox'
        regression_inbox.mkdir()
        (regression_inbox/'feedback.json').write_text(r.encode(feedback))
        regression = self.restart_inbox(self.registry.project, regression_inbox)['accepted']['feedback.json']
        self.register(desk.root)
        frozen = self.transitions(trial['scope'])
        head = frozen['head']
        self.assertTrue(head['frozen'])
        self.assertEqual(head['epoch'], adopted['head']['epoch']+1)
        monitor = r.digest(monitor_input)
        monitor_plan = policy.learning.register_regression(desk.root, self.registry.judgement(
            'regression-plan', feedback=regression, source=monitor))
        baseline, _ = self.registry.evaluation_run(self.registry.base/'baseline', monitor_plan, monitor,
                                                  'baseline', parent, independent_judge=judge_monitor)
        affected, _ = self.registry.evaluation_run(self.registry.base/'affected', monitor_plan, monitor,
                                                  'candidate', candidate, independent_judge=judge_monitor)
        self.assertEqual([observations[t]['exit'] for t in (baseline, affected)], [0, 1])
        self.assertEqual(observations[affected]['output_sha256'], failed['output_sha256'])
        self.store('monitor.json', dict(input=monitor_input, plan=monitor_plan, followup=following['id'],
            baseline=baseline, candidate=affected, receipts=observations, fault='drop final newline on candidate arm'))
        rollback = self.registry.judgement('withdraw', slot='H', proposal=candidate, epoch=head['epoch'],
                    feedback=regression, plan=monitor_plan, baseline=baseline, candidate=affected,
                    reason='An already passing requirement regressed under the adopted checklist.')
        (inbox/'withdraw.json').write_text(r.encode(rollback))
        response = policy.service.Inbox(inbox).receive(desk.root, self.registry.registration)
        self.assertEqual(response['accepted']['withdraw.json']['restored'], r.seed('H'))
        withdrawn = self.transitions(trial['scope'])
        self.assertEqual(withdrawn['head']['epoch'], head['epoch']+1)
        self.assertEqual([e['kind'] for e in withdrawn['events']], ['activate', 'production-counterexample', 'withdraw'])
        # Re-delivering the old, matching gain supplement after withdrawal cannot reactivate its candidate.
        (inbox/'old-effect.json').write_text(r.encode(contrast_receipts['pending']['effect']))
        replayed = self.restart_inbox(desk.root, inbox)
        self.assertEqual(replayed['accepted']['withdraw.json'], response['accepted']['withdraw.json'])
        self.assertEqual(replayed['accepted']['old-effect.json']['adoption'], result['accepted']['host.json']['adoption'])
        self.assertEqual(replayed['accepted']['host.json']['adoption'], result['accepted']['host.json']['adoption'])
        self.assertEqual(self.transitions(trial['scope']), withdrawn)
        _, after = self.following_use('verify-restored')
        self.assertEqual(after['proposal'], r.seed('H'))
        self.store('transitions.json', dict(adopted=adopted, frozen=frozen, withdrawn=withdrawn,
            replayed_old_adoption=replayed['accepted']['host.json']['adoption'],
            replayed_old_effect=replayed['accepted']['old-effect.json'],
            replayed_withdrawal=replayed['accepted']['withdraw.json']))
        if destination := os.environ.get('GOAL_LOOP_REPLAY_EVIDENCE'):
            archive = Path(tempfile.mkdtemp(prefix='v23-ab-', dir=destination))
            self.store('summary.json', dict(calibration=True, score=report, feedback=loss, trial=trial['id'],
                cases=variants, adopted_use=use, withdrawn_use=after))
            for path in self.registry.base.glob('*.json'):
                shutil.copy2(path, archive/path.name)
            for name, directory in [('A', project/'.goal'), ('B', desk.root/'.goal'), ('intake', self.intake),
                                    ('feedback-inbox', self.inbox), ('trial-inbox', inbox),
                                    ('regression-inbox', regression_inbox), ('registry', r.home())]:
                shutil.copytree(directory, archive/name)
            for name, artifact, checker in [('A', answer, project/'check.py'), ('B', desk.artifact, desk.root/'check.py')]:
                shutil.copy2(artifact, archive/name/artifact.name)
                shutil.copy2(checker, archive/name/'check.py')
            print('Calibration evidence', archive)
