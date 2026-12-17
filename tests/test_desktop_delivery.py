"""The installed hook and original Gate meet at the durable native result."""
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid


SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
SPEC = importlib.util.spec_from_file_location('desktop_delivery', SCRIPTS/'goal_delivery.py')
delivery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(delivery)


class OutcomeBinding(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(generation=4, id=key, checks=[key], action='repair', at=1)
                     for key in ('AC-1', 'AC-2')]
        self.record = dict(decisions=self.rows)

    def returned(self, key, checks, **extra):
        event = dict(generation=4, at=2, kind='check', decision=key, tool_use_id='call-'+key, **extra)
        outcome = dict(id=key, generation=4, checks=checks, at=3, trend='advanced', files={}, open_checks=[])
        return delivery.next_action(self.record, event, outcome)

    def test_earlier_check_returns_first_and_duplicate_does_not_consume_another_operation(self):
        first, second = self.rows
        self.assertIs(self.returned('x', ['AC-1'], predecessor='AC-1'), first)
        self.returned('x', ['AC-1'], predecessor='AC-1')
        self.assertEqual(first['outcome']['decision'], 'x')
        self.assertEqual(len(first['operations']), 1)
        self.assertNotIn('outcome', second)
        self.assertIs(self.returned('y', ['AC-2'], predecessor='AC-2'), second)
        self.assertEqual(second['outcome']['decision'], 'y')

    def test_reverse_return_order_and_closed_origin_do_not_move_an_outcome(self):
        for key in ('AC-2', 'AC-1'):
            self.returned(key+'-done', ['AC-1', 'AC-2'], predecessor=key)
        self.returned('stale', ['AC-1'], predecessor='AC-1')
        self.assertEqual([d['outcome']['decision'] for d in self.rows], ['AC-1-done', 'AC-2-done'])
        self.assertEqual([len(d['operations']) for d in self.rows], [1, 1])

    def test_ambiguous_missing_origin_mismatched_coverage_or_unknown_id_never_uses_recency(self):
        self.assertIsNone(self.returned('x', ['AC-1', 'AC-2']))
        self.assertIsNone(self.returned('y', ['AC-2'], predecessor='AC-1'))
        self.assertIsNone(self.returned('z', ['AC-1'], predecessor='superseded'))
        self.assertTrue(all('operations' not in r and 'outcome' not in r for r in self.rows))


class DesktopDelivery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='goal-desktop-delivery-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base/'project'
        self.root.mkdir()
        self.config = self.base/'home/.claude'
        self.project = self.config/'projects/work'
        self.project.mkdir(parents=True)
        self.native_state = self.config/delivery.DESKTOP
        self.native_state.parent.mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(self.config.parent), CLAUDE_CONFIG_DIR=str(self.config))
        patch_env = patch.dict(os.environ, HOME=self.env['HOME'], CLAUDE_CONFIG_DIR=self.env['CLAUDE_CONFIG_DIR'])
        patch_env.start()
        self.addCleanup(patch_env.stop)
        self.artifact = self.root/'cli.py'
        self.artifact.write_text('print("bad")\n')
        (self.root/'check.py').write_text('from pathlib import Path\nimport sys\n'
            'sys.exit(0 if Path(sys.argv[1]).read_text().splitlines()[0] == \'print("fixed")\' else 1)\n')
        self.objective = 'Repair cli.py to keep the explicit value.'
        self.prompt = '/goal-loop-host:goal-loop '+self.objective
        self.session = str(uuid.uuid4())
        self.old_result = str(uuid.uuid4())
        self.set_member(self.session, 'running', completionResultId=self.old_result)
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))

    def transcript(self, session):
        return self.project/(session+'.jsonl')

    def set_member(self, session, state, **fields):
        members = json.loads(self.native_state.read_text())['members'] if self.native_state.exists() else {}
        members[session] = dict(sessionId=session, rootSessionId=session, state=state, stopped=state=='stopped', **fields)
        self.native_state.write_text(json.dumps(dict(members=members)))

    def hook(self, kind, *, session=None, **fields):
        use = session or self.session
        return delivery.host.hook(dict(hook_event_name=kind, cwd=str(self.root), session_id=use,
            transcript_path=str(self.transcript(use)), **fields), 'claude')

    def append(self, session, kind, message, **fields):
        point = datetime.now(timezone.utc).isoformat()
        row = dict(type=kind, cwd=str(self.root), sessionId=session, isSidechain=False, uuid=str(uuid.uuid4()),
                   timestamp=point, message=message, **fields)
        with self.transcript(session).open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        return row

    def command(self, name, *args):
        return subprocess.run([sys.executable, '-I', str(SCRIPTS/name), *map(str, args)],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=18)

    def test_bound_model_cannot_archive_or_patch_the_stamped_goal(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        ledger = self.root/'.goal'
        original = (ledger/'goal.md').read_bytes()
        commands = delivery.host.module('goal_commands')
        clear = commands.command('clear', self.root, 'claude', self.session)
        resume = commands.command('resume', self.root, 'claude', self.session)
        ordinary_close = shlex.join([sys.executable,'-I',str(SCRIPTS/'goal_context.py'),'run',
                                     str(self.root),'0'*64,'close'])
        patch = "apply_patch <<'PATCH'\n*** Begin Patch\n*** Delete File: .goal/goal.md\n*** End Patch\nPATCH"
        for call, command in enumerate([clear, 'cd '+shlex.quote(str(self.root))+' && '+clear+' | head -10',
                                        patch, resume, ordinary_close]):
            with self.subTest(command=command):
                result = self.hook('PreToolUse', tool_use_id='archive-'+str(call),
                                   tool_name='Bash', tool_input=dict(command=command))
                self.assertEqual(result.get('hookSpecificOutput',{}).get('permissionDecision'), 'deny', result)
        self.assertEqual((ledger/'goal.md').read_bytes(), original)
        self.assertFalse((ledger/'history').exists())

    def test_status_reports_failed_native_turn_and_leaves_authorized_work_resumable(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        before = delivery.current(self.root)
        active = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(active['state'], 'active')
        self.assertNotIn('resume', active['next'])
        self.set_member(self.session, 'failed', result='API Error: 429')
        status = self.command('goal_commands.py', 'status', '--project', self.root)
        self.assertEqual(status.returncode, 0, status.stderr)
        view = json.loads(status.stdout)
        self.assertEqual((view['state'], view['next'], view['completion_verified']),
                         ('needs-resume', delivery.RESUME_WORK, False))
        self.assertEqual(view['delivery']['native_session_state'], 'failed')
        self.assertEqual(delivery.current(self.root), before)
        self.set_member(self.session, 'running')
        self.hook('UserPromptSubmit', prompt=delivery.RESUME)
        self.assertEqual(delivery.current(self.root)['turn']['generation'], before['turn']['generation'])
        self.assertEqual(delivery.dashboard(self.root, before, None, False)['worker']['state'], 'running')

    def test_exact_objective_and_uncovered_follow_up(self):
        other = str(uuid.uuid4())
        self.set_member(other, 'running')
        extra = self.prompt+' Also visually inspect the UI.'
        ordinary = self.hook('UserPromptSubmit', session=other, prompt=extra)
        self.assertIn('Ordinary Goal Loop entry', ordinary['hookSpecificOutput']['additionalContext'])
        self.assertFalse((self.root/'.goal/runner.json').exists())
        accepted = self.hook('UserPromptSubmit', prompt=self.prompt)
        instructions = accepted['hookSpecificOutput']['additionalContext']
        self.assertIn('approved checks', instructions)
        self.assertIn(f'Project directory: {self.root}', instructions)
        self.assertIn('with offset 1 and limit 80', instructions)
        denied = self.hook('PreToolUse', tool_name='Write', tool_input={'file_path': 'check.py'})
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
        self.hook('UserPromptSubmit', prompt='Also require a visual review of the output.')
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['state'], 'review-required')
        self.assertEqual(status['delivery']['unresolved'], ['Also require a visual review of the output.'])
        self.assertFalse(status['completion_verified'])

    def test_entry_and_review_require_the_controller_decision_even_if_old_fields_survive(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        record = delivery.current(self.root)
        self.assertTrue(delivery.context.feedback.permits(record.get('entry_decision'), 'implement'))
        record.pop('entry_decision')
        delivery.host.save(self.root/delivery.RECEIPT, record)
        attempt = self.hook('PreToolUse', tool_use_id='no-plan', tool_name='Edit', tool_input={'file_path':'cli.py'})
        self.assertEqual(attempt['hookSpecificOutput']['permissionDecision'], 'deny')
        cmd = shlex.join(delivery.observe_argv(self.root))
        denied = self.hook('PreToolUse', tool_use_id='lost', tool_name='Bash', tool_input=dict(command=cmd))
        self.assertEqual(denied.get('hookSpecificOutput',{}).get('permissionDecision'), 'deny')
        with patch.object(delivery,'gate',side_effect=AssertionError('checker without a decision')):
            with self.assertRaisesRegex(ValueError,'decision'):
                delivery.observe(self.root,'all',record['turn']['generation'],'lost')
            self.assertEqual(delivery.stop(self.root, delivery.current(self.root), dict(session_id=self.session,
                transcript_path=str(self.transcript(self.session)), last_assistant_message='Saved.')), {})
        latest = delivery.current(self.root)
        self.assertFalse(latest.get('decisions'))
        self.assertEqual(latest['state'],'needs-resume')
        self.assertEqual(self.command('goal_commands.py', 'status', '--project', self.root).returncode, 0)
        record['decisions'] = [dict(source='tool', at=1, observation=['AC-1'], generation=record['turn']['generation'],
                                    action='request-review', review_request={'prepare_review':'expired'})]
        self.assertFalse(delivery.review_request(record))

    def test_missing_registered_output_allows_initial_creation_without_a_failing_preflight(self):
        self.artifact.unlink()
        self.hook('UserPromptSubmit', prompt=self.prompt)
        plan = delivery.current(self.root)['entry_decision']
        self.assertTrue(delivery.context.feedback.permits(plan, 'implement'))
        self.assertEqual(self.hook('PreToolUse', tool_use_id='new-file', tool_name='Write',
                                   tool_input={'file_path':'cli.py'}), {})
        self.artifact.write_text('print("fixed")\n')
        self.hook('PostToolUse',tool_use_id='new-file',tool_name='Write',tool_input={'file_path':'cli.py'})
        self.assertIn('Finish this turn', self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).stdout)

    def test_every_registered_write_keeps_its_original_decision_before_next_measurement(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        initial = delivery.current(self.root)['entry_decision']
        write = dict(tool_name='Write', tool_use_id='first', tool_input=dict(file_path=str(self.artifact)))
        self.assertEqual(self.hook('PreToolUse', **write), {})
        start = delivery.current(self.root)['write_calls']['first']
        self.assertEqual(start['execution_route'], initial)
        self.assertEqual(start['step'], initial['steps'][0])
        self.assertEqual(self.hook('PreToolUse', **write)['hookSpecificOutput']['permissionDecision'], 'deny')
        self.artifact.write_text('print("other")\n')
        pending = self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.assertEqual(pending.returncode,75,pending.stdout+pending.stderr)
        self.assertIn('write',pending.stdout)
        self.hook('PostToolUse', **write, tool_response=dict(success=True))
        self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.hook('PostToolUse', **write, tool_response=dict(success=True))
        record = delivery.current(self.root)
        self.assertEqual(len(record['initial_writes']),1)
        self.assertEqual(record['initial_writes'][0]['decision_id'],initial['decision_id'])
        self.assertNotIn('next',record['decisions'][-1])
        second = dict(write,tool_use_id='second')
        self.assertEqual(self.hook('PreToolUse', **second), {})
        self.hook('PostToolUse', **second, tool_response=dict(success=True))
        record = delivery.current(self.root)
        latest = record['decisions'][-1]
        self.assertEqual(latest['next']['effect_id'], latest['execution_route']['steps'][0]['effect_id'])
        self.assertEqual(record['write_calls']['second']['execution_route'],latest['execution_route'])

    def test_registered_unpaired_or_changed_native_return_is_not_a_controller_write(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        write = dict(tool_name='Edit', tool_input=dict(file_path=str(self.artifact)))
        self.assertEqual(self.hook('PreToolUse', **write)['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.hook('PreToolUse', tool_use_id='changed', **write), {})
        self.hook('PostToolUse',tool_use_id='absent', **write)
        self.hook('PostToolUse',tool_use_id='changed',tool_name='Write',tool_input=write['tool_input'])
        record = delivery.current(self.root)
        self.assertFalse(record['initial_writes'])
        self.assertEqual(set(record['unattributed']), {'absent','changed'})

    def test_recover_lost_write_response_requires_matching_native_result_and_fresh_gate(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        command = shlex.join(delivery.observe_argv(self.root))
        write = dict(tool_name='Write',tool_input={'file_path':str(self.artifact)})
        self.assertEqual(self.hook('PreToolUse',tool_use_id='failed', **write), {})
        self.hook('PostToolUseFailure',tool_use_id='failed',**write)
        self.assertEqual(self.hook('PreToolUse',tool_use_id='lost', **write), {})
        self.artifact.write_text('print("fixed")\n')
        self.append(self.session, 'assistant', dict(content=[dict(type='tool_use', id='lost',
                    name='Write', input=write['tool_input'])]))
        self.append(self.session,'user',dict(content=[dict(type='tool_result',tool_use_id='unrelated',content='ok')]))
        recover = lambda: json.loads(self.command('goal_commands.py','recover','--project', self.root).stdout)
        self.assertFalse(recover().get('reconciled_writes'))
        self.assertEqual(self.run_check_tool(command).returncode,75)
        self.assertEqual(self.hook('Stop',last_assistant_message='Saved.'),{})
        self.assertEqual(delivery.current(self.root)['state'],'active')
        self.append(self.session,'user',dict(content=[dict(type='tool_result', tool_use_id='lost', content='ok')]))
        self.assertEqual(recover()['reconciled_writes'],['lost'])
        self.assertFalse(recover().get('reconciled_writes'))
        record = delivery.current(self.root)
        self.assertEqual(record['write_calls']['failed']['phase'],'failed')
        self.assertEqual(record['write_calls']['lost']['phase'],'reconciled')
        self.assertFalse(record['initial_writes'])
        self.assertIn('Finish this turn',self.run_check_tool(command).stdout)

    def test_wait_for_native_result_then_recover_once_and_invalidate_modified_delivery(self):
        self.check_native_settlement()

    def pending_submission(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        self.artifact.write_text('print("fixed")\n')
        self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        with patch.object(delivery, 'launch'):
            delivery.stop(self.root, delivery.current(self.root), dict(session_id=self.session,
                transcript_path=str(self.transcript(self.session)), last_assistant_message='Saved.'))
        record = delivery.current(self.root)
        self.assertEqual(record['state'], 'awaiting-terminal')
        return record

    def test_a_valid_old_repair_decision_does_not_authorize_current_writes(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        record = delivery.current(self.root)
        event = record['decisions'][-1]
        self.assertEqual(event['execution_route']['action'],'repair')
        write = dict(tool_name='Write',tool_input=dict(file_path=str(self.artifact)))
        self.assertEqual(self.hook('PreToolUse', tool_use_id='approved-write', **write), {})
        for change in (dict(generation='earlier'),dict(id='old'),dict(run='another'),dict(contract='different'),
                       dict(scope_revision='earlier')):
            with self.subTest(change=change):
                event['execution_route'] = delivery.context.feedback.decide(dict(event,**change))
                self.assertTrue(delivery.context.feedback.permits(event['execution_route'],'repair'))
                delivery.host.save(self.root/delivery.RECEIPT, record)
                result = self.hook('PreToolUse', tool_use_id=str(uuid.uuid4()), **write)
                self.assertEqual(result.get('hookSpecificOutput',{}).get('permissionDecision'),'deny')
                self.assertEqual(self.hook('PreToolUse', tool_name='Read',tool_input=write['tool_input']), {})

    def test_publication_change_after_real_gate_reopens_for_a_new_operation(self):
        self.check_native_settlement(change_after_gate=True)

    def test_missing_or_changed_stop_decision_cannot_submit_legacy_action(self):
        record = self.pending_submission()
        verified = delivery.gate(self.root, '--verify', 10)
        latest = record['decisions'][-1]
        self.assertEqual(latest['action'], 'submit')
        route = latest.pop('execution_route')
        native = dict(at=time.time(), result='terminal')
        with patch.object(delivery, 'gate', return_value=verified), patch.object(delivery, 'terminal', return_value=native), \
                patch.object(delivery.subprocess, 'run', side_effect=AssertionError('unexpected Gate submit')):
            for changed in [None, dict(route, target='another')]:
                if changed:
                    latest['execution_route'] = changed
                delivery.host.save(self.root/delivery.RECEIPT, record)
                delivery.settle_owned(self.root, record['run'])
                self.assertNotEqual(delivery.current(self.root)['state'], 'completed')

    def test_gate_refusal_is_bound_to_evidence_and_does_not_repeat_on_recover(self):
        record = self.pending_submission()
        verified = delivery.gate(self.root, '--verify', 10)
        refusal = dict(completion_verified=False, head='refused', unresolved=['gate'],
                       checks=dict(gate=dict(stdout='GATE: NO-GO reason=missing-coverage', result=2)))
        with patch.object(delivery, 'gate', return_value=verified), \
             patch.object(delivery, 'terminal', return_value=dict(at=time.time(), result='terminal')), \
             patch.object(delivery.subprocess, 'run', return_value=subprocess.CompletedProcess(
                 [], 2, stdout=json.dumps(refusal)+'\n', stderr='')) as submit:
            for _ in range(2):
                delivery.settle_owned(self.root, record['run'])
            self.assertEqual(submit.call_count, 1)
        refused = delivery.current(self.root)
        self.assertEqual(refused['state'], 'needs-resume')
        self.assertEqual(refused['gate_refusal']['receipt'], refusal)
        refused = delivery.update(self.root, refused, state='active')
        same = self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.assertNotIn('Finish this turn', same.stdout)
        self.artifact.write_text('print("fixed")\n# corrected the missing item\n')
        self.assertIn('Finish this turn', self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).stdout)

    def test_registered_goal_without_seconds_runs_checks_and_settles(self):
        delivery.authorize(self.root, dict(objective=self.objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective], reuse=True, argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.check_native_settlement(unlimited=True)

    def exercise_stages(self, scope):
        clause = 'First verify cli.py separately, then verify notice.txt.'
        objective = self.objective + ' ' + clause
        names = ['cli.py', 'notice.txt']
        checks = [dict(name='Verify '+name, argv=[sys.executable, '-I', 'check.py', name],
                       inputs=['check.py'], covers=[objective]) for name in names]
        stages = [dict(check=i, files=[name]) for i, name in enumerate(names, 1)]
        manifest = dict(objective=objective, files=names+['notes.md'], checks=checks,
                        ordered_stages=dict(requirement=clause, scope=scope, stages=stages))
        delivery.authorize(self.root, manifest)
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        commands = [shlex.join(c['argv']) for c in delivery.approved(self.root, objective)['checks']]
        def guard(name):
            args = dict(tool_use_id=str(uuid.uuid4()), tool_name='Write', tool_input=dict(file_path=str(self.root/name)))
            reply = self.hook('PreToolUse', **args)
            if not reply:
                self.hook('PostToolUseFailure', **args)
            return reply.get('hookSpecificOutput', {}).get('permissionDecisionReason')
        self.assertIsNone(guard('cli.py'))
        self.assertIsNone(guard('notes.md'))
        (self.root/'notes.md').write_text('Supporting notes.\n')
        self.assertIn(commands[0], guard('notice.txt'))
        self.assertIn(commands[0], self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).stderr)
        self.assertNotEqual(self.run_check_tool(commands[0]).returncode, 0)
        self.assertIn(commands[0], guard('notice.txt'))
        self.artifact.write_text('print("fixed")\n')
        self.assertEqual(self.run_check_tool(commands[0]).returncode, 0)
        plan = delivery.current(self.root)['decisions'][-1]['execution_route']
        self.assertEqual((plan['action'], plan['target'], plan['expected_observation']['criterion']),
                         ('finish-stage', 'AC-2', 'AC-2'))
        self.assertIsNone(guard('notice.txt'))
        self.artifact.write_text('print("fixed")\n# revised\n')
        self.assertIn(commands[0], guard('notice.txt'))
        self.assertEqual(self.run_check_tool(commands[0]).returncode, 0)
        (self.root/'notice.txt').write_text('print("fixed")\n')
        self.assertEqual(self.run_check_tool(commands[1]).returncode, 0)
        record = delivery.current(self.root)
        self.assertEqual(set(record['stage_passes']), {'1', '2'})
        last = record['decisions'][-1]
        authority = last['verification_plan']
        self.assertEqual((authority['target'],authority['expected_observation']['criterion']), ('AC-2','AC-2'))
        self.assertEqual(authority['check_scope'],dict(selection='2',checks=['AC-2']))
        self.assertEqual(last['origin_decision'],authority['decision_id'])
        self.assertEqual(last['check_step'], next(s for s in authority['steps'] if s['kind']=='verify'))
        from test_local_trial import metrics
        evidence = metrics.decision_evidence(record, delivery.RECEIPT)
        exported = evidence['decisions'][-1]
        self.assertEqual(exported['origin_decision'],authority['decision_id'])
        self.assertEqual(exported['check_step'],last['check_step'])
        self.assertEqual(exported['verification_plan'],authority)
        self.assertEqual({item['call'] for item in evidence['write_origins']},set(record['write_calls']))
        self.assertNotIn(str(self.transcript(self.session)),json.dumps(evidence['write_origins']))
        group = shlex.join(delivery.observe_argv(self.root))
        self.assertIn('Finish this turn', self.run_check_tool(group).stdout)
        self.artifact.write_text('print("fixed")\n# repair\n')
        record = delivery.current(self.root)
        history = delivery.freeze_review_history(self.root, record, 'reviewed-artifact')
        rows = [json.loads(line) for line in (self.root/history).read_text().splitlines()]
        marked = [row['decision'] for row in rows if row.get('initial_handoff_completed')]
        self.assertEqual(marked, [record['initial_handoff']] if scope == 'initial' else [])
        if scope == 'initial':
            self.assertIsNone(guard('notice.txt'))
        else:
            self.assertIn(commands[0], guard('notice.txt'))
            self.assertEqual(self.run_check_tool(commands[0]).returncode, 0)
            self.assertIn(commands[1], self.run_check_tool(group).stderr)
            self.assertEqual(self.run_check_tool(commands[1]).returncode, 0)
            self.assertIn('Finish this turn', self.run_check_tool(group).stdout)

    def test_settlement_reuse_requires_latest_real_group_on_identical_files(self):
        files = {'one.txt': [420, 'a'], 'two.txt': [420, 'b']}
        ids = ['AC-1', 'AC-2']
        rule = dict(checks=[{'reuse': True}, {'reuse': True}])
        report = dict(result=0, stdout='GATE: VERIFY-OK checked=2\n', stderr='')
        group = dict(id='group', generation='turn', at=1, source='tool', selection='all', code=0,
                     files=files, checks=ids, observation=ids, verification_report=report)
        record = dict(turn=dict(generation='turn'), decisions=[group])
        self.assertEqual(delivery.settlement_report(record, rule, files), ('group', report))
        self.assertIsNone(delivery.settlement_report(record, dict(checks=[{'reuse': True}, {}]), files))
        self.assertIsNone(delivery.settlement_report(record, rule, dict(files, extra=None)))
        single = dict(group, id='single', at=2, selection='1', checks=ids[:1], observation=ids[:1])
        self.assertIsNone(delivery.settlement_report(dict(record, decisions=[group, single]), rule, files))
        self.assertIsNone(delivery.settlement_report(dict(record, turn=dict(generation='resumed')), rule, files))

    def test_recurring_source_question_needs_distinct_reviews_versions_and_pinned_quote(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        record = delivery.current(self.root)
        rule = delivery.approved(self.root, self.objective)
        question = dict(id='source-question', source='check.py', quote='splitlines()[0]',
                        readings=['Use only the first line.', 'Apply the rule to every line.'])
        attempts = []
        for i in range(delivery.context.feedback.STALL_LIMIT+1):
            files = dict(record['last_files']) if i == delivery.context.feedback.STALL_LIMIT else {'cli.py': [420, str(i)]}
            attempts.append(dict(id=str(i), agent_id='reader-'+str(i), run=record['run'], session=self.session,
                review=dict(contract=record['contract'], artifact='version-'+str(i)),
                phase='returned', review_index=dict(files=files, generation=record['turn']['generation'],
                                                    authorization=record['authorization']),
                review_result=dict(coverage=[dict(verdict='PASS')], ambiguities=[question], recorded_at=i)))
        ticket = attempts[-1]
        def gap(rows):
            return delivery.recurring_ambiguities(self.root, rule, rows, ticket)
        self.assertIsNone(gap(attempts[1:]))
        self.assertIsNone(gap([dict(attempts[0], agent_id=ticket['agent_id']), *attempts[1:]]))
        self.assertIsNone(gap([dict(attempts[0], review_index=ticket['review_index']), *attempts[1:]]))
        different = dict(attempts[0]['review_result'], ambiguities=[dict(question, quote='import sys')])
        self.assertIsNone(gap([dict(attempts[0], review_result=different), *attempts[1:]]))
        failed = dict(attempts[0]['review_result'], coverage=[dict(verdict='FAIL')])
        self.assertIsNone(gap([dict(attempts[0], review_result=failed), *attempts[1:]]))
        self.assertEqual(gap(attempts)['issues'], ['source-question'])
        with patch.object(delivery.host, 'attempts', return_value=attempts):
            outcome = delivery.review_return(self.root, ticket, ticket['review_result'])
        self.assertEqual(outcome['next'], 'report-gap')
        self.assertEqual(len(outcome['evidence']), len(attempts))
        guarded = self.hook('PreToolUse', tool_name='Edit', tool_input=dict(file_path=str(self.artifact)))
        self.assertIn('source-question', guarded['hookSpecificOutput']['permissionDecisionReason'])
        question['quote'] = 'This sentence does not occur in the input.'
        self.assertIsNone(gap(attempts))

    def test_external_decision_requires_a_sourced_unfixable_gap_and_passing_checks(self):
        clause = 'Resolve the documented source decision.'
        objective = self.objective + ' ' + clause
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        self.artifact.write_text('print("fixed")\n')
        group = shlex.join(delivery.observe_argv(self.root))
        self.assertEqual(self.run_check_tool(group).returncode, 0)
        self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)
        prep = delivery.current(self.root)['stop']['prepare_review']
        ticket = json.loads(self.run_check_tool(prep).stdout)
        native = dict(prompt=ticket['header'], subagent_type=ticket['role'])
        self.hook('PreToolUse', tool_name='Agent', tool_input=native, tool_use_id='source-review')
        ready = dict(command=ticket['ready_command'])
        self.hook('PreToolUse', tool_name='Bash', tool_input=ready, agent_id='source-reader')
        subprocess.run(shlex.split(ready['command']), env=self.env, check=True, capture_output=True)
        row = dict(requirement=clause, criteria=[], verdict='UNVERIFIABLE', artifact='check.py',
                   observation='The owner must choose one reading.', counterexample=None)
        gap = dict(id='source', source='check.py', quote='splitlines()[0]', requirement=clause,
                   readings=['First line only.', 'Every line.'], decision_needed='Owner must choose the input scope.',
                   why_conditional_fails='One unconditional scope must be applied to the delivered decision.')
        msg = self.hook('PostToolUse', tool_name='Agent', tool_input=native, tool_use_id='source-review',
            tool_response=dict(agentId='source-reader', status='completed',
                               content=json.dumps(dict(coverage=[row], ambiguities=[gap]))))
        self.assertIn('"report-gap"', msg['hookSpecificOutput']['additionalContext'])
        saved = delivery.current(self.root)['review_gap']
        self.assertEqual(saved['questions'], [gap])
        self.assertEqual(len(saved['receipts']), 1)
        path = self.root/'.goal/evidence/host'
        _, attempt = delivery.host.get(path, ticket['ticket'])
        rule = delivery.approved(self.root, objective)
        for change in (dict(decision_needed=''), dict(requirement='another requirement'), dict(quote='absent from source')):
            updated = dict(attempt, review_result=dict(attempt['review_result'], ambiguities=[dict(gap, **change)]))
            self.assertIsNone(delivery.recurring_ambiguities(self.root, rule, [updated], updated))
        earlier = dict(attempt, id='first', review_result=dict(attempt['review_result'], recorded_at=0,
                                                                coverage=[dict(row, verdict='FAIL')]))
        self.assertIsNone(delivery.recurring_ambiguities(self.root, rule, [earlier, attempt], attempt))

    def dispatch_coverage_report(self, command, call, report, *, inspect_scope=False):
        folder = self.root/'.goal/evidence/host'
        prepared = self.run_check_tool(command)
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        ticket = json.loads(prepared.stdout)
        agent = dict(prompt=ticket['header'], subagent_type=ticket['role'])
        invitation = self.hook('PreToolUse', tool_name='Agent', tool_input=agent, tool_use_id=call)
        prompt = invitation['hookSpecificOutput']['updatedInput']['prompt']
        self.assertIn('An omission in a supplied test is a test limitation', prompt)
        self.assertIn('unless test coverage itself was requested', prompt)
        ready = dict(command=ticket['ready_command'])
        self.hook('PreToolUse', tool_name='Bash', tool_input=ready, agent_id=call)
        subprocess.run(shlex.split(ready['command']), env=self.env, check=True, capture_output=True)
        if inspect_scope:
            row = delivery.host.get(folder, ticket['ticket'])[1]
            prior = row['supplement']['ticket'].split(':')[0]
            report_path = folder/('review-return-'+prior+'.json')
            self.assertTrue(report_path.is_file())
            alias = self.root/'prior.txt'
            alias.symlink_to(report_path)
            for target in [self.artifact, self.root/'check.py', self.root/row['review_history'],
                           self.root/'.goal/goal.md', folder/('review-dispatch-'+row['id']+'.json')]:
                self.assertEqual(self.hook('PreToolUse', tool_name='Read', agent_id=call,
                                          tool_input=dict(file_path=str(target))), {})
            with tempfile.TemporaryDirectory(dir=self.root) as business:
                for tool, args in [('Glob', dict(path=business, pattern='**/*.py')),
                                   ('Grep', dict(path=business, pattern='approved')),
                                   ('Grep', dict(path='check.py', pattern='assert'))]:
                    self.assertEqual(self.hook('PreToolUse', tool_name=tool, agent_id=call,
                                               tool_input=args), {})
            for tool, args in [('Read',dict(file_path=str(report_path))),
                               ('Read',dict(file_path=str(alias))),
                               ('Read',dict(file_path='.goal/loop-log.md')),
                               ('Read',dict(file_path=str(folder/('attempt-'+prior+'.json')))),
                               ('Grep',dict(path=str(self.root),pattern='verdict')),
                               ('Glob',dict(path=str(self.root),pattern='**/*')),
                               ('Glob',dict(pattern='*.json')),
                               ('Glob',dict(path='.',pattern='*/**/review-return-*')),
                               ('Glob',dict(path='.goal/goal.md',pattern='**/*')),
                               ('Glob',dict(pattern='.goal/evidence/host/*.json'))]:
                with self.subTest(tool=tool,inputs=args):
                    reply = self.hook('PreToolUse',tool_name=tool,tool_input=args,agent_id=call)
                    self.assertEqual(reply.get('hookSpecificOutput',{}).get('permissionDecision'),'deny')
            alias.unlink()
        observed = self.hook('PostToolUse', tool_name='Agent', tool_input=agent, tool_use_id=call,
                  tool_response=dict(agentId=call, status='completed', content=json.dumps(report)))
        handoff = json.loads(observed['hookSpecificOutput']['additionalContext'].removeprefix('CONTEXT: REVIEW '))
        return delivery.host.get(folder, ticket['ticket'])[1], handoff

    def test_ambiguity_in_an_otherwise_passing_review_gets_one_targeted_supplement(self):
        clause = 'Independently confirm the printed value.'
        objective = self.objective+' '+clause
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        self.artifact.write_text('print("fixed")\n')
        measured = self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.assertEqual(measured.returncode, 0)
        self.assertIn(delivery.review_request(delivery.current(self.root))['prepare_review'], measured.stdout)
        self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)
        record = delivery.current(self.root)
        command = record['stop']['prepare_review']
        observation = dict(requirement=clause, criteria=[], verdict='PASS', artifact='cli.py',
                           observation='The saved program prints exactly one line.', counterexample=None)
        product = dict(observation, requirement=self.objective, criteria=['AC-1'])
        ambiguity = dict(id='line-scope', source='check.py', quote='splitlines()[0]',
                         readings=['Check the first line.', 'Check every line.'])
        review, next_step = self.dispatch_coverage_report(command, 'initial-reader',
            dict(coverage=[product, observation], ambiguities=[ambiguity]))
        self.assertEqual((next_step['next'], next_step['next_command']), ('request-review', command))
        questions = review['supplement_needed']['items']
        self.assertEqual(list(questions), ['A1'])
        original = dict(coverage=[product, observation], ambiguities=[ambiguity])
        with self.assertRaisesRegex(ValueError, 'specific decision'):
            delivery.context.quality.apply_supplement(review['review'], original, questions,
                {'A1':dict(kind='unverified', row=dict(observation, verdict='UNVERIFIABLE'))})
        unresolved, _ = delivery.context.quality.apply_supplement(review['review'], original, questions,
            {'A1':dict(kind='unverified', row=dict(observation, verdict='UNVERIFIABLE'),
                       decision_needed='Choose a scope for multiline output.',
                       why_conditional_fails='Different scopes would produce different outcomes.')})
        self.assertEqual(unresolved['ambiguities'][0]['requirement'], clause)
        self.assertEqual(unresolved['coverage'][-1]['verdict'], 'UNVERIFIABLE')
        resolved = dict(observation, observation='The program prints one line only, so first-line and '
                        'every-line readings get the same fixed value.')
        supplemented, handoff = self.dispatch_coverage_report(command, 'ambiguity-reader',
            dict(answers={'A1':dict(kind='resolved', row=resolved)}), inspect_scope=True)
        self.assertEqual(handoff['next'], 'submit')
        self.assertEqual(supplemented['review_result']['ambiguities'], [])
        self.assertEqual(len(supplemented['review_result']['coverage']), 3)
        self.assertEqual(supplemented['review']['artifact'], review['review']['artifact'])
        self.assertEqual(delivery.current(self.root)['decisions'], record['decisions'])

    def test_unquoted_review_row_returns_bound_repair_and_accepts_one_corrected_row(self):
        clause = 'Confirm the printed value independently.'
        objective = self.objective+' '+clause
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        self.artifact.write_text('print("fixed")\n')
        self.assertEqual(self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).returncode, 0)
        self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)
        command = delivery.current(self.root)['stop']['prepare_review']
        valid = dict(requirement=clause, criteria=[], verdict='PASS', artifact='cli.py',
                     counterexample=None, observation='The saved program prints fixed.')
        good = dict(valid, requirement=self.objective, criteria=['AC-1'])
        first, retry = self.dispatch_coverage_report(command, 'wrong-quote', dict(coverage=[
            good, valid, dict(valid, requirement='A paraphrase which the requester never wrote.')]))
        self.assertEqual((retry['next'], retry['next_command']), ('request-review', command))
        self.assertEqual(list(first['supplement_needed']['items']), ['R3'])
        corrected, handoff = self.dispatch_coverage_report(command, 'correct-quote', dict(answers={'R3':valid}))
        self.assertEqual(len(corrected['review_result']['coverage']), 3)
        self.assertEqual(handoff['next'], 'submit')
        self.artifact.write_text('print("another revision")\n')
        self.assertNotIn('next_command', delivery.review_retry(self.root, first, 'obsolete'))

    def test_review_scope_excludes_previous_judgments_and_unrelated_metadata(self):
        host = delivery.host
        marker = "OTHER_REVIEW_SAYS_PASS_X914"
        self.artifact.write_text("original facts")
        previous = dict(id="previous", run="run", review=dict(contract="contract", artifact="before"),
                        review_index=dict(files={}), review_result=dict(recorded_at=1,
                        ambiguities=[dict(id='A1', source='cli.py', quote='facts', readings=[marker])],
                        coverage=[dict(verdict='FAIL', artifact='cli.py', requirement='print value',
                                       observation=marker, counterexample=marker)]))
        record = dict(run='run', contract='contract', turn=dict(generation=3), authorization='auth',
                      objective='Please print value')
        rule = dict(files=['cli.py'],checks=[dict(argv=['checker'],inputs=[])])
        index = delivery.review_index(self.root, record, rule, [previous])
        self.assertNotIn(marker, str(index))
        self.assertIn('print value', str(index['retry']))
        scope = dict(artifact='after',contract='contract',request=record['objective'],brief='Please print value',
                     coverage=True, criteria=['AC-1'], criterion_titles={'AC-1':'print value'})
        row = dict(review=scope, review_index=index, id='id', nonce='nonce', project=str(self.root),
                   run='run', session='s', backend='claude', review_kind='revision',
                   deadline_epoch=None, deadline_monotonic=None, self_assessment=marker)
        host.bind_review_inputs(self.root,row)
        for codex in (True,False):
            if codex:
                row['codex_hooks']=True
            else:
                row.pop('codex_hooks',None)
            host.bind_review_inputs(self.root,row)
            self.assertNotIn(marker,str(host.response(row)))
        row['review']['brief']+=marker
        with self.assertRaisesRegex(ValueError, 'binding'):
            host.response(row)
        row['review']['brief']='Please print value'
        self.artifact.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'source'):
            host.validate_review_inputs(self.root,row)
        events = [dict(type='write', path='cli.py', sha256='hash', notes=marker),
                  dict(type='check', command='python check.py', source='AC-1', outcome='returned', votes=marker)]
        history=host.history.review_rows(dict(run='run', session='s',initial_files={},events=events),scope)
        self.assertNotIn(marker,str(history))
        self.assertIn('python check.py',str(history))

    def test_incomplete_native_review_preserves_findings_through_targeted_supplement(self):
        clause = 'Independently confirm the printed value.'
        objective = self.objective+' '+clause
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        self.artifact.write_text('print("fixed")\n')
        self.assertEqual(self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).returncode, 0)
        self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)
        command = delivery.current(self.root)['stop']['prepare_review']
        folder = self.root/'.goal/evidence/host'

        def dispatch(call, report):
            return self.dispatch_coverage_report(command, call, report)[0]

        observed = dict(requirement=clause, criteria=[], verdict='PASS', artifact='cli.py', observation='Prints fixed.')
        qualified = dict(observed, counterexample=None,
                         observation="The value 'fixed' is only defensible as 'temporarily fixed'.")
        incomplete = {key: value for key, value in observed.items() if key != 'observation'}
        parent = dispatch('original', dict(coverage=[incomplete, qualified], findings=['The claim lacks a source.'],
                                           discoveries=['The check omits a boundary.']))
        self.assertEqual(parent['supplement_needed']['items']['R2']['as_written']['claim'], 'fixed')
        scope = parent['review']
        def status():
            return delivery.context.quality.coverage_status(self.root, scope['contract'], scope['artifact'], scope['iteration'])
        self.assertEqual(status()['supplements'], [parent['id']])
        raw = folder/('review-return-'+parent['id']+'.json')
        saved = raw.read_bytes()
        answers = {'R1': {'observation': observed['observation']}, 'R2': dict(observed, counterexample=None,
                   observation="cli.py prints the exact literal 'fixed' unconditionally."),
                   'findings-1': dict(kind='unverified',
                   row=dict(observed, verdict='UNVERIFIABLE', observation='No source establishes that claim.', counterexample=None)),
                   'discoveries-1': dict(kind='checker-gap', row=dict(observed, counterexample=None))}
        rejected = dispatch('partial', dict(answers={'R1': answers['R1']}))
        self.assertNotIn('review_result', rejected)
        self.assertEqual(status()['status'], 'pending')
        malformed = dict(answers)
        key = 'discoveries-1'
        malformed[key] = dict(answers[key], row=dict(answers[key]['row'], artifact=str(self.artifact)+' (source)'))
        invalid = dispatch('malformed-path', dict(answers=malformed))
        self.assertEqual(parent['review_kind'],'initial')
        self.assertEqual(rejected['review_kind'],'supplement')
        self.assertEqual(invalid['review_kind'],'format-retry')
        self.assertNotIn('temporarily fixed',delivery.host.response(invalid)['prompt'])
        self.assertEqual(invalid['supplement_feedback']['attempt'], rejected['id'])
        self.assertNotIn('review_result', invalid)
        self.assertEqual(status()['status'], 'pending')
        child = dispatch('supplement', dict(answers=answers))
        self.assertEqual(child['supplement_feedback']['attempt'], invalid['id'])
        self.assertIn('project-relative file', child['supplement_feedback']['reason'])
        instruction = delivery.host.response(child)['prompt']
        self.assertIn('ONE project-relative file path', instruction)
        self.assertIn(child['supplement_feedback']['reason'], instruction)
        self.assertEqual(child['review_result']['supplements'], parent['id'])
        self.assertEqual({d['id']: d['kind'] for d in child['review_result']['dispositions']},
                         {'findings-1': 'unverified', 'discoveries-1': 'checker-gap'})
        self.assertEqual(status()['status'], 'unverifiable')
        self.assertEqual(raw.read_bytes(), saved)

    def test_ordered_initial_handoff(self):
        self.exercise_stages('initial')

    def test_ordered_handoff_with_revisions(self):
        self.exercise_stages('including-repairs')

    def test_pause_refuses_dispatch_of_a_prepared_review(self):
        objective = self.objective + ' Review the wording independently.'
        manifest = dict(objective=objective, files=['cli.py'], checks=[dict(name='Explicit value',
            covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])])
        delivery.authorize(self.root, manifest)
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop ' + objective)
        self.artifact.write_text('print("fixed")\n')
        # Supply a real passing receipt. Stop may legitimately request verification
        # first if the opportunistic preflight exceeds its hook budget under load.
        checked = self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.assertEqual(checked.returncode, 0, checked.stderr)
        stop = self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)
        self.assertEqual(stop.get('decision'), 'block', stop)
        prepared = self.run_check_tool(delivery.current(self.root)['stop']['prepare_review'])
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        ticket = json.loads(prepared.stdout)
        pause = self.command('goal_commands.py', 'pause', '--project', self.root)
        self.assertEqual(json.loads(pause.stdout)['state'], 'paused')
        dispatch = self.hook('PreToolUse', tool_name='Agent', tool_use_id='late-review',
                             tool_input=dict(prompt=ticket['header'], subagent_type=ticket['role']))
        self.assertEqual(dispatch.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny', dispatch)
        attempt = delivery.host.get(self.root / '.goal/evidence/host', ticket['ticket'])[1]
        self.assertIsNone(attempt['call_id'])

    def test_review_can_cite_early_edit_and_check_after_live_receipt_advances(self):
        clause = 'Independently confirm the edit preceded the check.'
        objective = self.objective + ' ' + clause
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop ' + objective)
        self.artifact.write_text('print("fixed")\n')
        write = dict(tool_name='Write', tool_input={'file_path': str(self.artifact)})
        self.hook('PostToolUse', tool_use_id='sidechain-edit', agent_id='other', **write)
        self.hook('PostToolUse', tool_use_id='unowned-edit', tool_name='Write', tool_input={'file_path':'check.py'})
        self.hook('PostToolUseFailure', tool_use_id='failed-edit', **write)
        self.assertEqual(self.hook('PreToolUse', tool_use_id='first-business-edit', **write), {})
        for _ in range(2):
            self.hook('PostToolUse', tool_use_id='first-business-edit', **write)
        check = shlex.join(delivery.approved(self.root, objective)['checks'][0]['argv'])
        self.assertEqual(self.run_check_tool(check, 'stage-check').returncode, 0)
        self.assertEqual(self.hook('Stop', last_assistant_message='Saved.', stop_hook_active=False)['decision'], 'block')
        command = delivery.current(self.root)['stop']['prepare_review']
        prepared = self.run_check_tool(command)
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        ticket = json.loads(prepared.stdout)
        folder = self.root/'.goal/evidence/host'
        _, attempt = delivery.host.get(folder, ticket['ticket'])
        citation = attempt['review_history']
        history = self.root/citation
        original = history.read_bytes()
        self.assertEqual(original.count(b'first-business-edit'), 1)
        self.assertIn(b'stage-check', original)
        for ignored in (b'sidechain-edit', b'unowned-edit', b'failed-edit'):
            self.assertNotIn(ignored, original)
        repeated = self.run_check_tool(command)
        self.assertEqual(json.loads(repeated.stdout)['ticket'], ticket['ticket'])
        agent = dict(prompt=ticket['header'], subagent_type=ticket['role'])
        native = self.hook('PreToolUse', tool_name='Agent', tool_input=agent, tool_use_id='review-history')
        self.assertIn(citation, native['hookSpecificOutput']['updatedInput']['prompt'])
        ready = dict(command=ticket['ready_command'])
        self.hook('PreToolUse', tool_name='Bash', tool_input=ready, agent_id='historian')
        subprocess.run(shlex.split(ready['command']), env=self.env, check=True, capture_output=True)
        row = dict(requirement=clause, criteria=[], verdict='PASS', artifact=citation,
                   observation='The saved primary edit precedes the registered check.', counterexample=None)
        self.hook('PostToolUse', tool_name='Agent', tool_input=agent, tool_use_id='review-history',
                  tool_response=dict(agentId='historian', status='completed', content=json.dumps(dict(coverage=[row]))))
        scope = attempt['review']
        def status():
            return delivery.context.quality.coverage_status(
                self.root, scope['contract'], scope['artifact'], scope['iteration'])['status']
        self.assertEqual(status(), 'passed')
        receipt = self.root/delivery.RECEIPT
        before_read = receipt.read_bytes()
        self.hook('PostToolUse', tool_name='Read', tool_use_id='later-inspection',
                  tool_input={'file_path': str(self.artifact)})
        self.assertNotEqual(receipt.read_bytes(), before_read)
        self.assertEqual(history.read_bytes(), original)
        self.assertEqual(status(), 'passed')
        history.write_bytes(original + b'\n')
        self.assertEqual(status(), 'pending')

    def test_uncovered_request_uses_native_review_then_repairs_before_settlement(self):
        self.exercise_repaired_review(defer=False)

    def test_final_review_remains_available_when_the_repaired_revision_needs_a_foreground_check(self):
        self.exercise_repaired_review(defer=True)

    def test_ignored_final_check_cannot_request_another_turn_or_count_as_progress(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        limit = delivery.context.feedback.STALL_LIMIT + 1
        previous = dict(files=delivery.host.crew.scope_digest(self.root, ['cli.py']),
                        review=dict(artifact='earlier', status='failed'))
        first = delivery.update(self.root, delivery.current(self.root), idle_rounds=limit, stop=previous)
        self.artifact.write_text('print("revised")\n')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Saved.', stop_hook_active=False)
        with (patch.object(delivery, 'gate', side_effect=subprocess.TimeoutExpired('gate', 1.6)) as gate,
              patch.object(delivery, 'launch') as launch):
            request = delivery.stop(self.root, first, payload)
            self.assertIn(shlex.join(delivery.observe_argv(self.root)), request['reason'])
            self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+request['reason']), isMeta=True)
            current = delivery.current(self.root)
            self.assertEqual(current['idle_rounds'], limit)
            self.assertFalse(current.get('final_review'))
            self.assertEqual(delivery.stop(self.root, current, dict(payload, stop_hook_active=True)), {})
            gate.assert_called_once()
            launch.assert_called_once()
        self.assertEqual(delivery.current(self.root)['state'], 'awaiting-terminal')

    def exercise_repaired_review(self, *, defer):
        evidence = SCRIPTS.parent/'docs/evidence'
        archive = json.loads((evidence/'loop-feedback-diagnostic-pilot-0618f126.json').read_text())
        original = archive['independent-review']
        rejected = original['raw_business_review']
        corrected, = json.loads((evidence/original['corrected_historical_labels']).read_text())
        clause = 'Use only facts available before the decision to explain the expected action.'
        objective = 'Deliver a loadable decision review. '+clause
        prompt = '/goal-loop-host:goal-loop '+objective
        artifact = self.root/'decision-review.json'
        checker = self.root/'check.py'
        checker.write_text('import json; json.load(open("decision-review.json"))\n')
        delivery.authorize(self.root, dict(objective=objective, files=[artifact.name], checks=[
            dict(name='Loadable review', covers=['Deliver a loadable decision review.'],
                 argv=[sys.executable, '-I', checker.name], inputs=[checker.name])]))
        self.hook('UserPromptSubmit', prompt=prompt)
        user = self.append(self.session, 'user', dict(content=prompt))
        self.assertEqual(self.hook('PreToolUse', tool_use_id='initial-write', tool_name='Write',
                                   tool_input=dict(file_path=str(artifact))), {})
        artifact.write_text(json.dumps(rejected))
        self.hook('PostToolUse',tool_use_id='initial-write',tool_name='Write',tool_input=dict(file_path=str(artifact)))
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Saved.', stop_hook_active=False)

        def stop(*, defer=False):
            result = self.stop_after_check(payload, defer=defer)
            if result.get('decision') == 'block':
                self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+result['reason']), isMeta=True)
                payload['stop_hook_active'] = True
            return result

        def review(call, verdict, example):
            command = delivery.current(self.root)['stop']['prepare_review']
            prepared = self.run_check_tool(command)
            self.assertEqual(prepared.returncode, 0, prepared.stderr)
            ticket = json.loads(prepared.stdout)
            index = delivery.host.get(self.root/'.goal/evidence/host', ticket['ticket'])[1]['review_index']
            self.assertEqual(index['checks'][0]['inputs'], [checker.name])
            if verdict == 'PASS':
                self.assertIn(artifact.name, index['retry']['changed'])
                self.assertTrue(index['retry']['findings'])
            else:
                self.assertNotIn('retry', index)
            agent = dict(prompt=ticket['header'], subagent_type=ticket['role'])
            bound = self.hook('PreToolUse', tool_name='Agent', tool_input=agent, tool_use_id=call)
            assigned = bound['hookSpecificOutput']['updatedInput']['prompt']
            self.assertIn(clause, assigned)
            self.assertNotIn('goal_delivery.py check', assigned)
            self.assertIn(checker.name, assigned)
            ready = dict(command=ticket['ready_command'])
            worker = dict(agent_id=call+'-agent')
            self.assertEqual(self.hook('PreToolUse', tool_name='Bash', tool_input=ready, **worker), {})
            subprocess.run(shlex.split(ready['command']), env=self.env, check=True, capture_output=True)
            denied = self.hook('PreToolUse', tool_name='Write', tool_input=dict(file_path=str(self.artifact)), **worker)
            self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
            basis = json.loads(artifact.read_text())['review_basis']['expected_action']
            leaks = [path for path in original['checks']['later_operations_present_in_expected'] if path in basis]
            self.assertEqual(verdict, 'FAIL' if leaks else 'PASS')
            row = dict(requirement=clause, criteria=[], verdict=verdict, artifact=artifact.name,
                       observation='Compared the expected-action rationale with the prior decision evidence.',
                       counterexample=example)
            captured = self.hook('PostToolUse', tool_name='Agent', tool_input=agent, tool_use_id=call,
                tool_response=dict(agentId=worker['agent_id'], status='completed', content=json.dumps(dict(coverage=[row]))))
            message = captured['hookSpecificOutput']['additionalContext']
            self.assertTrue(message.startswith('CONTEXT: REVIEW '), message)
            handoff = json.loads(message.removeprefix('CONTEXT: REVIEW '))
            self.assertEqual(handoff['next'], 'repair-review' if verdict == 'FAIL' else 'submit')
            if verdict == 'PASS':
                self.assertIn('Finish this turn', handoff['instruction'])
            else:
                plan = handoff['execution_route']
                self.assertTrue((plan['target'] or '').startswith('request:'), plan)
                self.assertEqual(plan['expected_observation']['criterion'], plan['target'])
                self.assertEqual(plan['expected_observation']['expected'], example['expected'])
                self.assertTrue(plan['target'].endswith(f":{prompt.index(clause)}:{len(prompt)}"))
            return handoff['reviewed_artifact']

        group = shlex.join(delivery.observe_argv(self.root))
        with patch.object(delivery, 'launch') as launch:
            pending = self.run_check_tool(group)
            self.assertIn('GATE: VERIFY-OK checked=1', pending.stdout)
            self.assertNotIn('Finish this turn', pending.stdout)
            self.assertIn('foreground Agent', stop()['reason'])
            bad = review('bad', 'FAIL', dict(subject='expected_action', expected='prior facts only',
                                             actual='names the subsequent read of devtools/release_evidence.py'))
            blocked = self.run_check_tool(group).stdout
            self.assertNotIn('Finish this turn', blocked)
            self.assertIn('devtools/release_evidence.py', blocked)
            self.assertIn('same files', blocked)
            current = delivery.current(self.root)
            self.assertEqual(current['decisions'][-1]['execution_route']['action'], 'repair-review')
            target = current['review_decision']['execution_route']['target']
            self.assertEqual(current['decisions'][-1]['execution_route']['target'], target)
            self.assertNotIn('prepare_review', delivery.review_request(current))
            reason = stop()['reason']
            stopped = delivery.current(self.root)
            self.assertEqual(stopped['stop']['decision'], stopped['decisions'][-1]['id'])
            self.assertEqual(stopped['decisions'][-1]['execution_route']['target'], target)
            self.assertIn(bad, reason)
            self.assertIn('devtools/release_evidence.py', reason)
            artifact.write_text(json.dumps(corrected))
            # A repaired revision due for review at the idle limit gets one real ticket.
            current = delivery.current(self.root)
            delivery.update(self.root, current, idle_rounds=delivery.context.feedback.STALL_LIMIT+1)
            self.assertIn('final review', stop(defer=defer)['reason'])
            good = review('good', 'PASS', None)
            final_review = delivery.current(self.root)['final_review']
            self.assertEqual(final_review['artifact'], good)
            self.assertTrue(final_review['ready'])
            polished = self.hook('PreToolUse', tool_name='Edit', tool_input=dict(file_path=str(artifact)))
            self.assertIn('Finish this turn', polished['hookSpecificOutput']['permissionDecisionReason'])
            self.assertNotEqual(bad, good)
            self.assertIn('Finish this turn', self.run_check_tool(group).stdout)
            before = delivery.current(self.root)['decisions'][-1]['before']
            self.assertEqual(before['control']['original_review']['status'], 'passed')
            self.assertEqual(before['control']['original_review']['artifact'], good)
            self.assertEqual(stop(), {})
            launch.assert_called_once()
        answer = self.append(self.session, 'assistant', dict(content='Saved.', stop_reason='end_turn'), parentUuid=user['uuid'])
        self.set_member(self.session, 'completed', completionResultId=answer['uuid'], completedAt=answer['timestamp'], result='Saved.')
        live = delivery.current(self.root)
        delivery.settle_owned(self.root, live['run'])
        final = delivery.current(self.root)
        self.assertEqual(final['state'], 'completed', final.get('last_error'))

    def test_verified_fixed_suite_progress_past_twelve_stops(self):
        (self.root/'check.py').write_text(
            'import sys\nfrom pathlib import Path\n'
            'cases = list(map(str, range(14)))\n'
            'failed = cases[:int(Path(sys.argv[1]).read_text())]\n'
            'print("GOAL_CASES all="+",".join(cases)+" failed="+(",".join(failed) or "-"))\n'
            'sys.exit(bool(failed))\n')
        delivery.authorize(self.root, dict(objective=self.objective, files=['cli.py'], checks=[
            dict(name='Fixed suite', covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'],
                 inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        user = self.append(self.session, 'user', dict(content=self.prompt))
        command = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Saved.', stop_hook_active=False)
        with patch.object(delivery, 'launch') as launch:
            for count in range(14, -1, -1):
                self.artifact.write_text(str(count))
                self.assertEqual(self.run_check_tool(command).returncode, int(count > 0))
                reply = delivery.stop(self.root, delivery.current(self.root), payload)
                if count == 0:
                    self.assertEqual(reply, {})
                    break
                self.assertEqual(reply.get('decision'), 'block', count)
                launch.assert_not_called()
                self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+reply['reason']), isMeta=True)
                payload['stop_hook_active'] = True
            launch.assert_called_once()
        live = delivery.current(self.root)
        self.assertEqual(live['rounds'], 14)
        answer = self.append(self.session, 'assistant', dict(content='Saved.', stop_reason='end_turn'), parentUuid=user['uuid'])
        self.set_member(self.session, 'completed', completionResultId=answer['uuid'], completedAt=answer['timestamp'], result='Saved.')
        delivery.settle_owned(self.root, live['run'])
        self.assertEqual(delivery.current(self.root)['state'], 'completed')

    def check_native_settlement(self, unlimited=False, change_after_gate=False):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        if unlimited:
            self.assertIsNone(delivery.current(self.root)['deadline'])
            rule = delivery.approved(self.root, self.objective)
            observed = self.run_check_tool(shlex.join(rule['checks'][0]['argv']))
            self.assertEqual(observed.returncode, 1, observed.stdout+observed.stderr)
            self.assertIn('repair the saved artifact', observed.stdout)
            self.assertNotIn('Finish this turn', observed.stdout)
        user = self.append(self.session, 'user', dict(content=self.prompt))
        self.artifact.write_text('print("fixed")\n')
        group = shlex.join(delivery.observe_argv(self.root))
        verified = self.run_check_tool(group, 'saved-group-pass')
        self.assertEqual(verified.returncode, 0, verified.stdout+verified.stderr)
        self.assertIn('GATE: VERIFY-OK checked=1', verified.stdout)
        self.assertIn('Finish this turn with your final reply', verified.stdout)
        observation = delivery.current(self.root)
        self.assertEqual(observation['decisions'][-1]['action'], 'submit')
        self.assertEqual(observation['decisions'][-1]['before']['pending'], [])
        self.assertEqual(observation['state'], 'active')
        self.assertIn('Finish this turn', self.run_check_tool(group, 'saved-group-pass').stdout)
        self.assertEqual(delivery.current(self.root), observation)
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='The repair is saved.', stop_hook_active=False)
        with patch.object(delivery, 'launch') as launch:
            self.assertEqual(delivery.stop(self.root, delivery.current(self.root), payload), {})
            self.assertEqual(delivery.stop(self.root, delivery.current(self.root), payload), {})
            self.assertEqual(launch.call_count, 1)
        pending = delivery.current(self.root)
        self.assertEqual(pending['rounds'], 0)
        self.assertEqual(pending['state'], 'awaiting-terminal')
        stopped = pending['decisions'][-1]
        self.assertEqual(stopped['action'],'submit')
        self.assertEqual(stopped['execution_route']['reason_code'],'gate-ready')
        self.assertEqual(stopped['route'],'settle')
        self.assertNotIn('terminal',stopped)
        self.assertIsNone(delivery.terminal(self.root, pending))
        answer = self.append(self.session, 'assistant', dict(content=[dict(type='text', text=payload['last_assistant_message'])],
                                                               stop_reason='end_turn'), parentUuid=user['uuid'])
        when = datetime.now(timezone.utc).isoformat()
        self.set_member(self.session, 'completed', completionResultId=self.old_result, completedAt=when,
                        result=payload['last_assistant_message'])
        self.assertIsNone(delivery.terminal(self.root, pending))
        self.set_member(self.session, 'completed', completionResultId=str(uuid.uuid4()), completedAt=when,
                        result=payload['last_assistant_message'])
        self.assertEqual(delivery.terminal(self.root, pending)['assistant'], answer['uuid'])
        if change_after_gate:
            real_run = subprocess.run
            def revise(command, *args, **kwargs):
                done = real_run(command, *args, **kwargs)
                if 'commit' in command and done.returncode == 0:
                    self.artifact.write_text('print("fixed")\n# user change after approval\n')
                return done
            with patch.object(delivery.subprocess,'run',side_effect=revise):
                delivery.settle_owned(self.root, pending['run'])
            first = delivery.current(self.root)
            self.assertEqual(first['state'],'needs-resume',first.get('last_error'))
            saved = first['superseded_closes'][-1]
            self.assertTrue(saved['gate']['completion_verified'])
            self.assertEqual(saved['operation'],first['close_operation'])
            self.assertIn('user change',self.artifact.read_text())
            delivery.settle_owned(self.root, pending['run'])
            self.assertEqual(delivery.current(self.root),first)
            self.set_member(self.session,'running')
            self.hook('UserPromptSubmit',prompt=delivery.RESUME)
            self.assertEqual(delivery.current(self.root)['state'],'active')
            user = self.append(self.session, 'user', dict(content=delivery.RESUME))
            self.assertIn('Finish this turn', self.run_check_tool(group, 'new-version').stdout)
            with patch.object(delivery,'launch'):
                self.assertEqual(delivery.stop(self.root,delivery.current(self.root),payload),{})
            self.append(self.session,'assistant',dict(content=[dict(type='text',text=payload['last_assistant_message'])],
                        stop_reason='end_turn'),parentUuid=user['uuid'])
            self.set_member(self.session,'completed',completionResultId=str(uuid.uuid4()),
                            completedAt=datetime.now(timezone.utc).isoformat(),result=payload['last_assistant_message'])
            delivery.settle_owned(self.root, pending['run'])
            second = delivery.current(self.root)
            self.assertEqual(second['state'],'completed',second.get('last_error'))
            self.assertNotEqual(second['close_operation'],saved['operation'])
            self.assertEqual(second['superseded_closes'][-1],saved)
            self.assertEqual((self.root/'.goal/loop-log.md').read_text().count('## iteration '),2)
            return
        for _ in range(2):
            resumed = self.command('goal_delivery.py', 'settle', self.root, pending['run'])
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
        result = delivery.current(self.root)
        self.assertEqual(result['state'], 'completed', result.get('last_error'))
        self.assertTrue(result['gate']['completion_verified'])
        self.assertEqual(result['verification_source'], observation['decisions'][-1]['id'] if unlimited else 'fresh')
        self.assertTrue({'native_wait', 'verification', 'original_close', 'publication_check'} <= result['settlement_seconds'].keys())
        self.assertTrue(all(seconds >= 0 for seconds in result['settlement_seconds'].values()))
        self.assertEqual((self.root/'.goal/loop-log.md').read_text().count('## iteration '), 1)
        # The digest must become stale even when the checked behavior stays the same.
        self.artifact.write_text('print("fixed")\n# unrelated change\n')
        observed = self.command('goal_commands.py', 'status', '--project', self.root)
        self.assertEqual(json.loads(observed.stdout)['state'], 'stale')
        observed = self.command('goal_commands.py', 'check', '--project', self.root)
        self.assertNotEqual(observed.returncode, 0)
        self.assertFalse(json.loads(observed.stdout)['completion_verified'])

    def test_resume_in_running_desktop_session_preserves_generation_and_feedback(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        before = delivery.current(self.root)
        reply = self.hook('UserPromptSubmit', prompt=delivery.RESUME)
        self.assertEqual(delivery.current(self.root), before)
        self.assertEqual(reply['decision'], 'block')
        self.assertTrue(json.loads(reply['reason'])['resumed'])

    def test_management_prompt_does_not_cancel_its_own_registered_desktop_session(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        cli = self.command('goal_commands.py', 'clear', '--project', self.root)
        self.assertEqual(cli.returncode, 3)
        self.assertEqual(json.loads(cli.stdout)['cancellation_pending'][0]['session'], self.session)

        prefix = '/goal-loop-host:goal-loop '
        paused = self.hook('UserPromptSubmit', prompt=prefix+'pause')
        self.assertEqual(paused['decision'], 'block')
        self.assertEqual(json.loads(paused['reason'])['cancellation_pending'], [])
        resumed = self.hook('UserPromptSubmit', prompt=prefix+'resume')
        self.assertTrue(json.loads(resumed['reason'])['resumed'])
        cleared = self.hook('UserPromptSubmit', prompt=prefix+'clear')
        self.assertEqual(cleared['decision'], 'block')
        self.assertIn('Archived ', cleared['reason'])
        self.assertFalse((self.root/'.goal/runner.json').exists())
        self.assertEqual(len(list((self.root/'.goal/history').glob('*/runner.json'))), 1)
        self.assertEqual(self.artifact.read_text(), 'print("bad")\n')
        for command in ('continue', '继续', 'resume --run', 'check'):
            with self.subTest(command=command):
                reply = self.hook('UserPromptSubmit', prompt=prefix+command)
                self.assertEqual(reply['decision'], 'block')
                self.assertIn('no active goal', reply['reason'])


    def test_three_empty_automatic_rounds_and_resume_keep_original_run(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        before = delivery.current(self.root)
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Still working.', stop_hook_active=False)
        failure = dict(result=2, stdout='GATE: VERIFY AC-1|FAIL|exit=1\n',
                       stderr='GATE: NO-GO reason=verify-failures:fail=1 broken=0\n')
        with patch.object(delivery, 'gate', return_value=failure), patch.object(delivery, 'launch'):
            reply = delivery.stop(self.root, before, payload)
            for index in range(3):
                self.assertEqual(reply['decision'], 'block')
                if index == 1:
                    self.assertIn('Change approach', reply['reason'])
                elif index == 2:
                    self.assertIn('Isolate one failing example', reply['reason'])
                duplicate = delivery.stop(self.root, delivery.current(self.root), payload)
                self.assertEqual(duplicate, reply)
                self.assertEqual(len(delivery.observation_history(delivery.current(self.root), ['AC-1'])), index + 1)
                self.artifact.write_text(f'print("bad")\n# edit {index}\n')
                self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+reply['reason']), isMeta=True)
                reply = delivery.stop(self.root, delivery.current(self.root), dict(payload, stop_hook_active=True))
        current = delivery.current(self.root)
        self.assertEqual(reply, {})
        self.assertEqual(current['empty'], 3)
        self.assertEqual(current['rounds'], 3)
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['loop_feedback']['action'], 'report-gap')
        self.assertEqual(status['loop_feedback']['comparisons'], 3)
        self.set_member(self.session, 'stopped')
        resumed_session = str(uuid.uuid4())
        self.set_member(resumed_session, 'running')
        result = self.hook('UserPromptSubmit', session=resumed_session, prompt=delivery.RESUME)
        self.assertEqual(result['decision'], 'block')
        self.assertTrue(json.loads(result['reason'])['resumed'])
        after = delivery.current(self.root)
        self.assertEqual((before['run'], before['deadline']), (after['run'], after['deadline']))
        self.assertEqual(after['turn']['session'], resumed_session)
        self.assertEqual(after['objective'], before['objective'])
        self.assertEqual(delivery.observation_history(after, ['AC-1']), [])
        work = self.hook('UserPromptSubmit', session=resumed_session, prompt=delivery.RESUME+' --run')
        self.assertIn('Continue the saved goal', work['hookSpecificOutput']['additionalContext'])
        self.assertEqual(delivery.current(self.root)['turn']['prompt'], delivery.RESUME+' --run')

    def test_unmeasurable_final_check_cannot_confirm_an_exhausted_business_repair(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        record = delivery.current(self.root)
        failed = dict(result=2, stdout='GATE: VERIFY AC-1|FAIL|exit=1\n',
                      stderr='GATE: NO-GO reason=verify-failures:fail=1 broken=0\n')
        stopped = delivery.update(self.root, record, state='awaiting-terminal', empty=3,
            stop=dict(files=record['last_files'], preflight=failed))
        broken = dict(result=2, stdout='GATE: VERIFY AC-1|BROKEN|checker unavailable\n',
                      stderr='GATE: NO-GO reason=verify-failures:fail=0 broken=1\n')
        with patch.object(delivery, 'gate', return_value=broken), patch.object(delivery, 'terminal', return_value={'result': 'saved'}):
            delivery.settle_owned(self.root, stopped['run'])
        final = delivery.current(self.root)
        self.assertEqual(final['state'], 'needs-resume')
        self.assertEqual(final['verified'], broken)

    def run_check_tool(self, command, call=None):
        payload = dict(tool_name='Bash', tool_input=dict(command=command), tool_use_id=call or uuid.uuid4().hex)
        hook = self.hook('PreToolUse', **payload).get('hookSpecificOutput', {})
        self.assertNotEqual(hook.get('permissionDecision'), 'deny', hook)
        argv = shlex.split(hook.get('updatedInput', payload['tool_input'])['command'])
        return subprocess.run(argv, cwd=self.root, env=self.env, capture_output=True, text=True, timeout=20)

    def stop_after_check(self, payload, *, defer=False):
        """Follow the real foreground path if the opportunistic preflight ran out of time."""
        record = delivery.current(self.root)
        if defer:
            with patch.object(delivery, 'gate', side_effect=subprocess.TimeoutExpired('gate', 1.6)) as verify:
                reply = delivery.stop(self.root, record, payload)
            verify.assert_called_once()
            self.assertEqual(reply.get('decision'), 'block', reply)
            self.assertTrue(delivery.current(self.root)['stop'].get('verification_requested'))
        else:
            reply = delivery.stop(self.root, record, payload)
        if reply.get('decision') != 'block' or not delivery.current(self.root)['stop'].get('verification_requested'):
            return reply
        command = shlex.join(delivery.observe_argv(self.root))
        self.assertIn(command, reply['reason'])
        self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+reply['reason']), isMeta=True)
        payload['stop_hook_active'] = True
        checked = self.run_check_tool(command)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn('GATE: VERIFY', checked.stdout)
        return delivery.stop(self.root, delivery.current(self.root), payload)

    def test_registered_permissions_match_the_native_rewritten_check(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        evaluator = SCRIPTS.parent/'devtools/evaluate_delivery.py'
        response = self.command(evaluator, 'loop-desktop-permissions', SCRIPTS.parent, self.root, '1')
        self.assertEqual(response.returncode, 0, response.stderr)
        rules = json.loads(response.stdout)['allow']
        self.assertEqual(len(rules), 6)
        approved = delivery.approved(self.root, self.objective)['checks'][0]
        for command in (shlex.join(approved['argv']), shlex.join(delivery.observe_argv(self.root))):
            hook = self.hook('PreToolUse', tool_name='Bash', tool_input=dict(command=command), tool_use_id='native-test')
            argv = hook['hookSpecificOutput']['updatedInput']['command']
            self.assertEqual(shlex.split(argv)[0], sys.executable)
            self.assertTrue(any(fnmatchcase(argv, rule[5:-1]) for rule in rules))
        self.assertNotIn('Bash(*)', rules)

    def test_group_pass_dispatches_review_without_a_stop_and_rejects_stale_files(self):
        objective = self.objective+' Confirm the printed value independently.'
        delivery.authorize(self.root, dict(objective=objective, files=['cli.py'], checks=[
            dict(name='Prints', covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'],
                 inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt='/goal-loop-host:goal-loop '+objective)
        self.artifact.write_text('print("fixed")\n')
        group = self.run_check_tool(shlex.join(delivery.observe_argv(self.root)))
        self.assertEqual(group.returncode, 0, group.stderr)
        record = delivery.current(self.root)
        self.assertEqual(record['rounds'], 0)
        command = delivery.review_request(record)['prepare_review']
        self.assertIn(command, group.stdout)
        dispatch = self.run_check_tool(command)
        self.assertEqual(dispatch.returncode, 0, dispatch.stderr)
        detail = json.loads(dispatch.stdout)
        self.assertEqual(set(detail), {'role','header'})
        ticket, = delivery.host.attempts(delivery.host.folder(self.root)[1])
        self.assertEqual(ticket['execution_route'],delivery.work_plan(record))
        self.assertEqual(ticket['effect_id'],delivery.work_plan(record)['steps'][0]['effect_id'])
        self.assertEqual(json.loads(self.run_check_tool(command).stdout), detail)
        self.artifact.write_text('print("changed")\n')
        self.assertNotEqual(self.run_check_tool(command).returncode, 0)


    def test_registered_check_can_initialize_its_own_project_under_the_gate(self):
        (self.root/'check.py').write_text('from pathlib import Path\n'
            'import subprocess, sys, tempfile\n'
            'with tempfile.TemporaryDirectory() as project:\n'
            '    subprocess.run(["bash", sys.argv[1], "init", "--project", project], check=True)\n'
            '    assert (Path(project)/".goal/state.rec").is_file()\n')
        argv = [sys.executable, '-I', 'check.py', str(SCRIPTS/'goal_ctl.sh')]
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[
            dict(name='Initialize an independent test workspace', argv=argv, inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        check = delivery.approved(self.root, self.objective)['checks'][0]
        direct = self.run_check_tool(shlex.join(check['argv']))
        self.assertEqual(direct.returncode, 0, direct.stdout+direct.stderr)
        whole = delivery.gate(self.root, '--verify', 15)
        self.assertTrue(delivery.report_pass(whole), whole)

    def test_repeated_check_returns_guidance_before_stop_and_records_the_next_edit(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        rule = delivery.approved(self.root, self.objective)
        command = shlex.join(rule['checks'][0]['argv'])
        first = self.run_check_tool(command)
        second = self.run_check_tool(command, 'native-check-2')
        self.assertEqual((first.returncode, second.returncode), (1, 1))
        self.assertIn('Change approach', second.stdout + second.stderr)
        self.assertEqual(delivery.current(self.root)['rounds'], 0)
        for _ in range(10):
            duplicate = self.run_check_tool(command, 'native-check-2')
            self.assertEqual(duplicate.returncode, second.returncode)
            self.assertIn('Change approach', duplicate.stdout)
        self.hook('PostToolUse', tool_name='Edit', tool_input=dict(file_path=str(self.artifact)),
                  tool_use_id='missing-start', tool_response=dict(filePath=str(self.artifact)))
        missing = delivery.current(self.root)
        self.assertNotIn('next', missing['decisions'][-1])
        self.assertIn('missing-start', missing['unattributed'])
        self.hook('PreToolUse', tool_name='Edit', tool_input=dict(file_path=str(self.artifact)),
                  tool_use_id='native-edit-1')
        self.artifact.write_text('print("fixed")\n')
        self.hook('PostToolUse', tool_name='Edit', tool_input=dict(file_path=str(self.artifact)),
                  tool_use_id='native-edit-1', tool_response=dict(filePath=str(self.artifact)))
        decisions = delivery.current(self.root)['decisions']
        self.assertEqual(len(decisions), 2)
        self.assertNotEqual(decisions[0]['id'], decisions[1]['id'])
        self.assertEqual(decisions[1]['next']['tool_use_id'], 'native-edit-1')
        evaluator = SCRIPTS.parent/'devtools/evaluate_delivery.py'
        exported = self.command(evaluator, 'loop-decisions', self.root/delivery.RECEIPT)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        first, second = json.loads(exported.stdout)['decisions']
        self.assertTrue(first['reviewable'])
        self.assertTrue(second['reviewable'])
        self.assertEqual((second['id'], second['next']['kind']), (decisions[-1]['id'], 'Edit'))
        self.assertEqual((second['changed_course'], second['needed_change']), (None, None))

    def test_registration_invalidates_an_observation_if_files_change_during_its_check(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        generation = delivery.current(self.root)['turn']['generation']
        def change(*args):
            self.artifact.write_text('print("fixed")\n')
            return dict(stdout='old', stderr=''), [], 1
        with patch.object(delivery, 'run_observation', side_effect=change):
            self.assertEqual(delivery.observe(self.root, '1', generation, 'before-change'), 75)
        stale, = delivery.current(self.root)['decisions']
        self.assertEqual(stale['action'], 'wait')
        self.assertIsNone(stale['observation'])
        self.assertEqual(stale['phase'], 'invalidated')
        self.assertIn('Finish this turn', self.run_check_tool(shlex.join(delivery.observe_argv(self.root))).stdout)

    def test_recover_an_already_returned_check_never_replays_the_external_operation(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        generation = delivery.current(self.root)['turn']['generation']
        with patch.object(delivery, 'freeze_check_decision', side_effect=RuntimeError('interrupted settlement')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted settlement'):
                delivery.observe(self.root, '1', generation, 'one')
        pending, = delivery.current(self.root)['decisions']
        with patch.object(delivery, 'run_observation', side_effect=AssertionError('double send')):
            self.assertEqual(delivery.observe(self.root, '1', generation, 'one'), 1)
            self.assertEqual(delivery.observe(self.root, '1', generation, 'one'), 1)
        returned, = delivery.current(self.root)['decisions']
        self.assertEqual((returned['id'], returned['phase'], returned['action']), (pending['id'], 'settled', 'repair'))

    def test_unknown_check_cannot_be_reissued_by_changing_its_tool_id(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        generation = delivery.current(self.root)['turn']['generation']
        with patch.object(delivery, 'run_observation', side_effect=RuntimeError('lost worker')) as send:
            with self.assertRaisesRegex(RuntimeError, 'lost worker'):
                delivery.observe(self.root, '1', generation, 'one')
            self.assertEqual(delivery.observe(self.root, '1', generation, 'two'), 75)
            self.assertEqual(send.call_count, 1)
        row, = delivery.current(self.root)['decisions']
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['delivery']['pending_checks'], [dict(id=row['id'], phase='claimed')])

    def test_command_recovery_settles_only_the_original_registered_receipt_once(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        generation = delivery.current(self.root)['turn']['generation']
        with patch.object(delivery, 'freeze_check_decision', side_effect=RuntimeError('interrupted settlement')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted settlement'):
                delivery.observe(self.root, '1', generation, 'one')
        pending, = delivery.current(self.root)['decisions']
        for expected in ([pending['id']], []):
            recovery = self.command('goal_commands.py', 'recover', '--project', self.root)
            self.assertEqual(recovery.returncode, 0, recovery.stderr)
            self.assertEqual(json.loads(recovery.stdout).get('reconciled_checks', []), expected)
            settled, = delivery.current(self.root)['decisions']
            self.assertEqual((settled['phase'], settled['result_hash']), ('settled', pending['result_hash']))

    def test_equivalent_concurrent_checks_share_the_in_flight_observation(self):
        started = self.base/'checks-started'
        release = self.base/'release-check'
        (self.root/'check.py').write_text(
            'from pathlib import Path\nimport os, time\n'
            'if os.getenv("GOAL_TRACE_PARENT"): raise SystemExit(0)\n'
            f'with Path({str(started)!r}).open("a") as stream: stream.write("started\\n")\n'
            f'while not Path({str(release)!r}).exists(): time.sleep(.02)\n'
            'raise SystemExit(1)\n')
        delivery.authorize(self.root, dict(objective=self.objective, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective],
                 argv=[sys.executable, '-I', 'check.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        command = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        group = shlex.join(delivery.observe_argv(self.root))
        hook = self.hook('PreToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id='first-check')
        argv = shlex.split(hook['hookSpecificOutput']['updatedInput']['command'])
        with subprocess.Popen(argv, cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as first:
            try:
                until = time.monotonic() + 5
                while not started.exists() and first.poll() is None and time.monotonic() < until:
                    time.sleep(.02)
                self.assertTrue(started.exists())
                second = self.run_check_tool(command, 'another-check')
                self.assertEqual(second.returncode, 75, second.stdout + second.stderr)
                self.assertIn('in flight', second.stdout)
                open_check, = delivery.current(self.root)['decisions']
                with patch.object(delivery, 'gate', side_effect=AssertionError('extra preflight')), \
                     patch.object(delivery, 'launch', side_effect=AssertionError('early settlement')):
                    live = delivery.current(self.root)
                    payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                                   last_assistant_message='Saved.')
                    self.assertEqual(delivery.stop(self.root, live, payload), {})
                    self.assertEqual(delivery.current(self.root), live)
                verified = self.run_check_tool(group)
                self.assertIn('GATE: VERIFY-OK checked=1', verified.stdout)
                self.assertNotIn('Finish this turn', verified.stdout)
                self.assertEqual(delivery.current(self.root)['decisions'][-1]['before']['pending'],
                                 [dict(kind='check', id=open_check['id'])])
            finally:
                release.touch()
                first.communicate(timeout=10)
        self.assertEqual(first.returncode, 1)
        self.assertEqual(started.read_text().splitlines(), ['started'])
        ready = self.run_check_tool(group, 'new-group-pass')
        self.assertIn('Finish this turn', ready.stdout)
        failure = self.run_check_tool(command)
        self.assertEqual(failure.returncode, 1)
        stale = self.run_check_tool(group, 'new-group-pass')
        self.assertNotIn('Finish this turn', stale.stdout)

    def test_conflict_trial_uses_actual_direct_pass_and_can_be_withdrawn_in_turn(self):
        (self.root/'check.py').write_text(
            'import os, sys\n'
            'print("different group result" if os.getenv("GOAL_TRACE_PARENT") else "direct pass")\n'
            'sys.exit(int(bool(os.getenv("GOAL_TRACE_PARENT"))))\n')
        rule = dict(objective=self.objective, files=['cli.py'], diagnostic_trial=True,
            checks=[dict(name='Explicit value', covers=[self.objective], argv=[sys.executable, '-I', 'check.py'], inputs=['check.py'])])
        delivery.authorize(self.root, rule)
        self.hook('UserPromptSubmit', prompt=self.prompt)
        single = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        group = shlex.join(delivery.observe_argv(self.root))
        def conflict():
            self.assertEqual(self.run_check_tool(single).returncode, 0)
            return self.run_check_tool(group)

        response = conflict()
        live = delivery.current(self.root)
        passed, failed = live['decisions'][-2:]
        trial = failed['diagnostic_trial']
        self.assertEqual((trial['mode'], failed['action']), ('active', 'diagnose'))
        self.assertIn(trial['record'], response.stdout)
        receipt = delivery.host.load(self.root/trial['record'])
        self.assertEqual((receipt['files'], receipt['direct_decision'], receipt['group_decision']),
                         (failed['files'], passed['id'], failed['id']))
        self.assertIn('AC-1|FAIL|exit=1', receipt['gate_row'])
        # Observe the conflicting native measurements without dispatching
        # another reader or exposing the controller's suggested probe.
        source = self.root/delivery.RECEIPT
        command = [sys.executable,'-B',SCRIPTS.parent/'devtools/evaluate_delivery.py',
                   'loop-decisions',source,'--direction','--decision',failed['id']]
        snapshot = source.read_bytes()
        packet = json.loads(subprocess.check_output(command,timeout=15))
        self.assertEqual(packet['status'],'blind')
        self.assertEqual(packet['issue'],'conflicting-checks')
        self.assertIn(trial['record'],packet['evidence_refs'])
        self.assertNotIn('probe',json.dumps(packet))
        self.assertNotIn('advised_action',packet)
        self.assertEqual(json.loads(subprocess.check_output(command,timeout=15)),packet)
        self.assertEqual(snapshot,source.read_bytes())
        self.hook('PreToolUse', tool_name='Read', tool_input=dict(file_path=str(self.root/trial['record'])),
                  tool_use_id='trace-read')
        self.hook('PostToolUse', tool_name='Read', tool_input=dict(file_path=str(self.root/trial['record'])),
                  tool_use_id='trace-read')
        self.assertTrue(delivery.current(self.root)['decisions'][-1]['operations'][-1]['ok'])
        for _ in range(2):
            withdrawal = self.command('goal_delivery.py', 'withdraw-trial', self.root, live['run'])
            self.assertEqual(withdrawal.returncode, 0, withdrawal.stderr)
        shadow = conflict()
        latest = delivery.current(self.root)['decisions'][-1]
        self.assertEqual(latest['diagnostic_trial']['mode'], 'shadow')
        self.assertNotIn(latest['diagnostic_trial']['record'], shadow.stdout)
        self.assertNotIn('baseline_action', latest)
        self.assertEqual(self.run_check_tool(single).returncode, 0)
        self.artifact.write_text('another revision\n')
        self.run_check_tool(group)
        self.assertNotIn('diagnostic_trial', delivery.current(self.root)['decisions'][-1])

    def test_stop_keeps_the_in_turn_stall_decision_without_recounting_the_check(self):
        self.hook('UserPromptSubmit', prompt=self.prompt)
        command = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        for index in range(4):
            result = self.run_check_tool(command) if index % 2 else self.run_check_tool(
                shlex.join(delivery.observe_argv(self.root)))
            self.assertIn(result.returncode, (0, 1), result.stderr)
        before = delivery.current(self.root)
        self.assertEqual(before['decisions'][-1]['action'], 'report-gap')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='The same check failed.', stop_hook_active=False)
        with patch.object(delivery, 'launch') as launch:
            self.assertEqual(delivery.stop(self.root, before, payload), {})
        after = delivery.current(self.root)
        self.assertEqual((after['decisions'][-1]['action'], after['rounds']), ('report-gap', 0))
        launch.assert_called_once()
        status = json.loads(self.command('goal_commands.py', 'status', '--project', self.root).stdout)
        self.assertEqual(status['loop_feedback']['comparisons'], 1)

    def test_group_progress_continues_through_conflicting_direct_pass(self):
        (self.root/'check.py').write_text('import os, sys\nfrom pathlib import Path\n'
            'cases = list("abcd")\n'
            'fail = cases[:int(Path("cli.py").read_text())] if os.getenv("GOAL_TRACE_PARENT") else []\n'
            'print("GOAL_CASES all=a,b,c,d failed=" + (",".join(fail) or "-"))\n'
            'sys.exit(bool(fail))\n')
        self.artifact.write_text('4')
        delivery.authorize(self.root, dict(objective=self.objective, files=['cli.py'], diagnostic_trial=True,
            checks=[dict(name='Fixed suite', argv=[sys.executable, '-I', 'check.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        single = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        group = shlex.join(delivery.observe_argv(self.root))
        self.run_check_tool(group)
        for failures in (2, 1):
            self.artifact.write_text(str(failures))
            self.assertEqual(self.run_check_tool(single).returncode, 0)
            response = self.run_check_tool(group)
            event = delivery.current(self.root)['decisions'][-1]
            self.assertEqual((event['action'], event['diagnostic_trial']['recommendation']), ('repair', 'repair'))
            self.assertIn('Verified progress', response.stdout)
            self.assertNotIn(event['diagnostic_trial']['record'], response.stdout)

    def test_stop_keeps_the_stall_on_the_only_open_criterion_of_a_larger_contract(self):
        (self.root/'guard.py').write_text('import sys\nsys.exit(0)\n')
        approved = delivery.approved(self.root, self.objective)
        main = dict(name='Explicit value', argv=approved['checks'][0]['argv'], inputs=['check.py'])
        guard = dict(name='Guard', argv=[sys.executable, '-I', 'guard.py'], inputs=['guard.py'])
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[main, guard]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        main, guard = delivery.approved(self.root, self.objective)['checks']
        self.assertEqual(self.run_check_tool(shlex.join(guard['argv'])).returncode, 0)
        for _ in range(4):
            self.assertEqual(self.run_check_tool(shlex.join(main['argv'])).returncode, 1)
        before = delivery.current(self.root)
        self.assertEqual(before['decisions'][-1]['action'], 'report-gap')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='The only open criterion still fails.', stop_hook_active=False)
        with patch.object(delivery, 'launch'), patch.object(delivery, 'gate') as verify:
            self.assertEqual(delivery.stop(self.root, before, payload), {})
        verify.assert_not_called()
        after = delivery.current(self.root)
        self.assertEqual((after['decisions'][-1]['action'], after['rounds']), ('report-gap', 0))

    def test_stop_allows_repair_when_a_new_artifact_reduces_the_fixed_failure_set(self):
        self.exercise_measured_progress(defer=False)

    def test_foreground_check_preserves_comparison_with_the_previous_fixed_failure_set(self):
        self.exercise_measured_progress(defer=True)

    def exercise_measured_progress(self, *, defer):
        checker = self.root/'check.py'
        checker.write_text('from pathlib import Path\nimport sys\n'
                           'cases = list("abcdefgh")\n'
                           'fails = cases[:int(Path(sys.argv[1]).read_text())]\n'
                           'print("GOAL_CASES all=" + ",".join(cases) + " failed=" + ",".join(fails))\n'
                           'sys.exit(bool(fails))\n')
        self.artifact.write_text('8')
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], diagnostic_trial=True,
            checks=[dict(name='Fixed suite', argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        command = shlex.join(delivery.observe_argv(self.root))
        for _ in range(4):
            self.assertIn('AC-1|FAIL|', self.run_check_tool(command).stdout)
        self.artifact.write_text('4')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Four previously failing cases are fixed.', stop_hook_active=False)
        reply = self.stop_after_check(payload, defer=defer)
        self.assertEqual(reply.get('decision'), 'block')
        self.assertIn('Verified progress', reply['reason'])
        after = delivery.current(self.root)
        self.assertEqual((after['decisions'][-1]['action'], after['empty']), ('repair', 0))
        self.append(self.session, 'user', dict(content='Stop hook feedback:\n'+reply['reason']), isMeta=True)
        self.artifact.write_text('8')
        with patch.object(delivery, 'gate', wraps=delivery.gate) as verify:
            reply = self.stop_after_check(dict(payload, stop_hook_active=True), defer=defer)
        if defer:
            verify.assert_not_called()
        else:
            verify.assert_called_once()
        self.assertIn('Restore the previously passing evidence', reply['reason'])

    def test_stalled_check_reuses_case_evidence_across_tool_entries_only_on_current_inputs(self):
        (self.root/'check.py').write_text('import json, pathlib, sys\n'
            'actual = pathlib.Path(sys.argv[1]).read_text().strip()\n'
            'print("Checker executed")\n'
            'print("GOAL_DIAG " + json.dumps(dict(case="bad-value", expected="fixed", actual=actual)))\n'
            'print("GOAL_CASES all=bad-value failed=bad-value")\n'
            'sys.exit(7)\n')
        self.artifact.write_text('old value\n')
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'],
                 inputs=['check.py'], reuse=True)]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        aggregate = shlex.join(delivery.observe_argv(self.root))
        single = shlex.join(delivery.approved(self.root, self.objective)['checks'][0]['argv'])
        self.assertIn('AC-1|FAIL|', self.run_check_tool(aggregate).stdout)
        repeated = self.run_check_tool(aggregate)
        self.assertIn('Change approach', repeated.stdout)
        self.assertIn('expected "fixed"', repeated.stdout)
        self.assertIn('got "old value"', repeated.stdout)
        cached = self.run_check_tool(single)
        self.assertEqual(cached.returncode, 7, cached.stderr)
        self.assertIn('Reused registered check', cached.stdout)
        self.assertNotIn('Checker executed', cached.stdout)
        record = delivery.current(self.root)
        self.assertEqual(record['decisions'][-1]['evidence'], {'AC-1': record['decisions'][-2]['id']})
        self.assertEqual(len(delivery.observation_history(record, ['AC-1'])), 2)
        self.artifact.write_text('new value\n')
        fresh = self.run_check_tool(single)
        self.assertEqual(fresh.returncode, 7, fresh.stderr)
        self.assertIn('Checker executed', fresh.stdout)
        self.assertIn('got "new value"', fresh.stdout)

    def test_slow_preflight_requests_original_check_and_reuses_it_only_on_current_files(self):
        checker = self.root/'check.py'
        checker.write_text('import time\nfrom pathlib import Path\nimport sys\n'
                           'if "# slow" in Path(sys.argv[1]).read_text(): time.sleep(2)\n'
                           'sys.exit(0 if "fixed" in Path(sys.argv[1]).read_text() else 1)\n')
        delivery.authorize(self.root, dict(objective=self.objective, seconds=90, files=['cli.py'], checks=[
            dict(name='Explicit value', covers=[self.objective], argv=[sys.executable, '-I', 'check.py', 'cli.py'], inputs=['check.py'])]))
        self.hook('UserPromptSubmit', prompt=self.prompt)
        self.artifact.write_text('print("bad")\n# slow\n')
        payload = dict(session_id=self.session, transcript_path=str(self.transcript(self.session)),
                       last_assistant_message='Saved.', stop_hook_active=False)
        with patch.object(delivery, 'launch') as launch:
            reply = delivery.stop(self.root, delivery.current(self.root), payload)
            self.assertEqual(reply.get('decision'), 'block')
            self.assertIn('Run the registered checks', reply['reason'])
            self.append(self.session, 'user', dict(content='Stop hook feedback:\n' + reply['reason']), isMeta=True)
            observed = self.run_check_tool(shlex.join([sys.executable, '-I', str(SCRIPTS/'goal_delivery.py'),
                                                      'observe', str(self.root), 'all']))
            self.assertIn('AC-1|FAIL|', observed.stdout, observed.stderr)
            payload.update(last_assistant_message='Still failing.', stop_hook_active=True)
            with patch.object(delivery, 'gate', side_effect=AssertionError('reran the current check at Stop')):
                reply = delivery.stop(self.root, delivery.current(self.root), payload)
            self.assertEqual(reply.get('decision'), 'block')
            self.assertIn('repair the saved artifact', reply['reason'])
            self.assertNotEqual(delivery.current(self.root)['state'], 'needs-resume')
            launch.assert_not_called()
            self.append(self.session, 'user', dict(content='Stop hook feedback:\n' + reply['reason']), isMeta=True)
            self.artifact.write_text('print("fixed")\n')
            payload['last_assistant_message'] = 'Fixed.'
            with patch.object(delivery, 'gate', wraps=delivery.gate) as verify:
                self.assertEqual(self.stop_after_check(payload), {})
            verify.assert_called_once()
            self.assertEqual(delivery.current(self.root)['state'], 'awaiting-terminal')
            launch.assert_called_once()


if __name__ == '__main__':
    unittest.main()
