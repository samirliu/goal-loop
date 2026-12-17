"""Qualified local diagnostic through both real check and acceptance paths."""
import json
import shlex
import subprocess
import sys
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import test_context_actions as ordinary
import test_desktop_delivery as registered
import test_improvement as fixture

improve = fixture.improve
metrics = fixture.module(ordinary.ROOT/'devtools/delivery_metrics.py', 'local_trial_metrics_test')


class LocalTrial(unittest.TestCase):
    def qualify(self, root, baseline, expected=None):
        case = fixture.policies.Evolution()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.root = root/'.goal/proposals'
        case.root.mkdir(exist_ok=True)
        protocol = case.protocol('diagnostic')
        raw = improve.diagnostic_input(baseline, 'AC-1')
        (protocol.parent/'development-0.json').write_bytes(raw)
        artifact = 'cli.py' if (root/'cli.py').exists() else 'answer'
        expected = expected or ('print("fixed")\n' if artifact == 'cli.py' else 'correct')
        output = dict(path='source.txt', sha256=improve.file_version(root, 'source.txt'),
                      repair=dict(path=artifact, sha256=improve.engine.digest(expected.encode())))
        (protocol.parent/'candidate.py').write_text(
            'import sys\n'
            'sys.stdin.read()\n'
            f'print({json.dumps(output)!r})\n')
        evidence = root/'.goal/evidence/local-trigger.json'
        evidence.write_bytes(improve.engine.encode(baseline))
        (root/improve.CONFIG).write_text(json.dumps(dict(version=1, consumer='tool', scope='diagnostic read',
            state='.goal/proposals/policy', protocol=protocol.relative_to(root).as_posix(),
            max_attempts=2, intent='improve', hypothesis='Inspect the original input before repeating a check.',
            trigger=dict(artifact=evidence.relative_to(root).as_posix(), sha256=improve.engine.digest(evidence.read_bytes()),
                         observation='Repeated check can be replaced with diagnosis.'),
            local_trial=dict(baseline=baseline['id'], criterion='AC-1', files=[artifact]))))
        def measured(program, grader, task, expected, seconds, deadline):
            result = subprocess.run([sys.executable, '-I', '-c', program.decode()], input=task,
                                    capture_output=True, check=True, timeout=2)
            return dict(ok=True, score=1, floor=True, horizon=True, regression=False,
                        elapsed=2 if b'print("baseline")' in program else 1,
                        output_sha256=improve.engine.digest(result.stdout)), result.stdout

        improve.initialize(root)
        with patch.object(improve.engine, 'trial', side_effect=measured):
            report = improve.evaluate(root)
        self.assertEqual(report['status'], 'enabled')

    def start_ordinary(self, expected=None, *, delivered=True):
        task = ordinary.ContextActions()
        task.setUp()
        self.addCleanup(task.doCleanups)
        task.project = task.project.resolve()
        task.state = task.project/'.goal'
        task.initialize()
        fixture.host.begin(task.project, 'claude', 'local-diagnostic')
        (task.project/'source.txt').write_text('correct')
        (task.project/'answer').write_text('wrong')
        task.execute(task.view(), 'verify', expected=2)
        receipt = task.state/'evidence/verification-feedback.json'
        baseline = json.loads(receipt.read_bytes())['observations'][-1]
        self.qualify(task.project, baseline, expected)
        view = task.view()
        command = view['actions']['verify']['command']
        fixture.host.hook(dict(cwd=str(task.project), session_id='local-diagnostic', tool_name='Bash',
            tool_use_id='diagnostic-check', tool_input=dict(command=command), hook_event_name='PreToolUse'), 'claude')
        check = task.execute(view, 'verify', expected=2)
        summary = next(json.loads(line.removeprefix('CONTEXT: FEEDBACK ')) for line in check.stdout.splitlines()
                       if line.startswith('CONTEXT: FEEDBACK '))
        self.assertIn('Read "source.txt" to diagnose AC-1', summary['instruction'])
        self.assertIn('Read "source.txt"', task.view()['local_trial']['next'])
        if delivered:
            fixture.host.hook(dict(cwd=str(task.project), session_id='local-diagnostic', tool_name='Bash',
                tool_use_id='diagnostic-check', tool_input=dict(command=command),
                hook_event_name='PostToolUseFailure', tool_response={'stdout':check.stdout}), 'claude')
            self.assertEqual(json.loads(receipt.read_bytes())['observations'][-1]['local_trial']['delivery']['call'],
                             'diagnostic-check')
        return task, receipt

    def action(self, task, kind, name, content=None, *, response=None, inputs=None):
        if response is None:
            response = (task.project/name).read_text() if kind == 'Read' else 'ok'
        tool_input = {'file_path':name, **(inputs or {})}
        if kind == 'Write' and content is not None:
            tool_input.setdefault('content', content)
        payload = dict(cwd=str(task.project), session_id='local-diagnostic', tool_name=kind,
                       tool_use_id='local-'+kind+'-'+name, tool_input=tool_input)
        fixture.host.hook(dict(payload, hook_event_name='PreToolUse'), 'claude')
        if content is not None:
            (task.project/name).write_text(content)
        event = dict(payload, hook_event_name='PostToolUse', tool_response=response)
        fixture.host.hook(event, 'claude')
        fixture.host.hook(event, 'claude')

    def ordinary_result(self, *, read, repeat=False, content='correct', expected=None):
        task, receipt = self.start_ordinary(expected)
        if read:
            self.action(task, 'Read', 'source.txt')
        if repeat:
            task.execute(task.view(), 'verify', expected=2)
        self.action(task, 'Write', 'answer', content)
        task.execute(task.view(), 'verify', expected=0 if content == 'correct' else 2)
        records = json.loads(receipt.read_bytes())['observations']
        choices = [row['local_trial'] for row in records if row.get('local_trial')]
        self.assertEqual(len(choices), 1)
        return task, choices[0]

    def test_qualified_diagnostic_for_an_open_sibling_cannot_displace_the_primary(self):
        task = ordinary.ContextActions()
        task.setUp()
        self.addCleanup(task.doCleanups)
        task.project = task.project.resolve()
        task.state = task.project/'.goal'
        (task.project/'detail.py').write_text(
            'from pathlib import Path\n'
            'bad = Path("answer").read_text() != "correct"\n'
            'if bad: print(\'GOAL_DIAG {"case":"b","expected":"correct","actual":"wrong"}\')\n'
            'print("GOAL_CASES all=b failed=" + ("b" if bad else "-"))\n'
            'raise SystemExit(bad)\n')
        task.initialize(extra_checks='- AC-2 | answer detail | check: `python3 detail.py` | expected: exit=0\n')
        fixture.host.begin(task.project, 'claude', 'local-diagnostic')
        (task.project/'source.txt').write_text('correct')
        (task.project/'answer').write_text('wrong')
        task.execute(task.view(), 'verify', expected=2)
        receipt = task.state/'evidence/verification-feedback.json'
        baseline = json.loads(receipt.read_bytes())['observations'][-1]
        self.qualify(task.project, baseline)
        reply = task.execute(task.view(), 'verify', expected=2)
        row = json.loads(receipt.read_bytes())['observations'][-1]
        self.assertEqual(row['focus']['criterion'], 'AC-2')
        self.assertEqual(row['execution_route']['target'], 'AC-2')
        self.assertNotIn('local_trial', row)
        self.assertNotIn('to diagnose AC-1', reply.stdout)

    def test_ordinary_actual_use_and_gain_continue_to_original_gate(self):
        task, trial = self.ordinary_result(read=True)
        result = trial['result']
        self.assertEqual((result['status'], result['repeated_checks']), ('adopted', 0))
        self.assertEqual(result['used']['tool_use_id'], 'local-Write-answer')
        self.assertEqual(len(trial['writes']), 1)
        state = task.state/'proposals/policy'
        self.assertEqual(improve.uses(task.project, state, improve.engine.enabled_policy(state)), [trial['decision']])
        evidence = metrics.decision_evidence(
            json.loads((task.state/'evidence/verification-feedback.json').read_bytes()), 'verification-feedback.json')
        counts = metrics.local_trial_metrics([evidence])
        self.assertEqual((counts['eligible'], counts['used'], counts['adopted_checks']), (1, 1, 0))
        (task.state/'work-plan.md').write_text('- [x] T1 answer | files=answer\n')
        outcome = subprocess.run(shlex.split(task.view()['submissions']['close']['command']),
            input=json.dumps(dict(progress='yes', exit_signal='yes', adversarial='clear',
                                 adversarial_note='Original checker compared actual answer bytes.')),
            capture_output=True, text=True, timeout=30)
        self.assertEqual(outcome.returncode, 0, outcome.stdout+outcome.stderr)
        self.assertIn('GATE: GO ', outcome.stdout)

    def test_ordinary_qualification_and_an_unrelated_edit_do_not_count_as_use(self):
        task, trial = self.ordinary_result(read=False)
        self.assertEqual(trial['result']['status'], 'unused')
        state = task.state/'proposals/policy'
        self.assertEqual(improve.uses(task.project, state, improve.engine.enabled_policy(state)), [])

    def test_unreturned_diagnostic_or_unrelated_read_text_cannot_promote_a_repair(self):
        for delivered in (False, True):
            with self.subTest(returned=delivered):
                task, receipt = self.start_ordinary(delivered=delivered)
                self.action(task, 'Read', 'source.txt', response='ok' if delivered else 'correct')
                self.action(task, 'Write', 'answer', 'correct')
                task.execute(task.view(), 'verify')
                rows = json.loads(receipt.read_bytes())['observations']
                trial = next(row['local_trial'] for row in rows if row.get('local_trial'))
                self.assertEqual(rows[-1]['open_checks'], [])
                self.assertNotIn('read', trial)
                self.assertNotEqual(trial['result']['status'], 'adopted')

    def test_successful_read_with_discarded_result_does_not_count_as_use(self):
        _, trial = self.ordinary_result(read=True, expected='candidate prediction')
        self.assertEqual(trial['read']['tool_use_id'], 'local-Read-source.txt')
        self.assertEqual(trial['result']['passed'], ['AC-1'])
        self.assertIsNone(trial['result']['used'])
        self.assertEqual(trial['result']['status'], 'unused')

    def test_ordinary_used_candidate_with_redundant_check_is_not_adopted(self):
        _, trial = self.ordinary_result(read=True, repeat=True)
        self.assertEqual((trial['result']['status'], trial['result']['repeated_checks']), ('no-gain', 1))

    def test_partial_read_cannot_credit_a_concurrent_write(self):
        task, receipt = self.start_ordinary()
        self.action(task, 'Read', 'source.txt', response='', inputs=dict(offset=99, limit=1))
        partial = json.loads(receipt.read_bytes())['observations'][-1]['local_trial']
        self.assertFalse(partial.get('calls'))
        self.action(task, 'Read', 'source.txt')
        self.action(task, 'Write', 'answer', 'correct', inputs=dict(content='different requested bytes'))
        task.execute(task.view(), 'verify')
        trial = next(row['local_trial'] for row in json.loads(receipt.read_bytes())['observations'] if row.get('local_trial'))
        self.assertTrue(trial.get('read'))
        self.assertIsNone(trial['result']['used'])
        self.assertEqual(trial['result']['status'], 'unproven')

    def test_write_outside_trial_scope_requires_fresh_attribution(self):
        task, receipt = self.start_ordinary()
        self.action(task, 'Read', 'source.txt')
        self.action(task, 'Write', 'source.txt', 'changed diagnostic input')
        self.action(task, 'Write', 'answer', 'correct')
        task.execute(task.view(), 'verify')
        trial = next(row['local_trial'] for row in json.loads(receipt.read_bytes())['observations'] if row.get('local_trial'))
        self.assertEqual(trial['result']['reason'], 'write-outside-trial-scope')

    def test_withdrawn_archive_stops_guidance_and_new_trial_receipts(self):
        task, receipt = self.start_ordinary()
        (task.state/'proposals/policy/enabled.json').unlink()
        self.assertIsNone(task.view()['local_trial']['next'])
        self.action(task, 'Read', 'source.txt')
        self.action(task, 'Write', 'answer', 'correct')
        task.execute(task.view(), 'verify')
        trial = next(row['local_trial'] for row in json.loads(receipt.read_bytes())['observations'] if row.get('local_trial'))
        self.assertFalse(trial.get('calls'))
        self.assertEqual(trial['result']['reason'], 'trial-binding-changed')

    def test_failed_original_check_reverts_to_repair_without_reoffering_candidate(self):
        task, trial = self.ordinary_result(read=True, content='still wrong', expected='still wrong')
        self.assertEqual(trial['result']['status'], 'reverted')
        self.assertIsNone(task.view()['local_trial']['next'])
        (task.project/'answer').write_text('wrong')
        result = task.execute(task.view(), 'verify', expected=2)
        self.assertNotIn('to diagnose AC-1 before another check', result.stdout)

    def test_adopted_method_is_reused_only_at_a_matching_later_decision(self):
        task, _ = self.ordinary_result(read=True)
        (task.project/'answer').write_text('wrong')
        task.execute(task.view(), 'verify', expected=2)
        records = json.loads((task.state/'evidence/verification-feedback.json').read_bytes())['observations']
        self.assertEqual(records[-1]['local_trial']['mode'], 'adopted-use')

    def test_paused_and_late_calls_cannot_supply_evidence_after_resume(self):
        task, receipt = self.start_ordinary()
        def manage(command, *args):
            result = subprocess.run([sys.executable, '-I', str(ordinary.ROOT/'scripts/goal_commands.py'), command,
                                     '--project', str(task.project), *args], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            return json.loads(result.stdout)

        payload = dict(cwd=str(task.project), session_id='local-diagnostic', tool_name='Read',
                       tool_use_id='old-read', tool_input={'file_path':'source.txt'})
        fixture.host.hook(dict(payload, hook_event_name='PreToolUse'), 'claude')
        self.assertEqual(manage('pause')['state'], 'paused')
        self.assertIsNone((task.view().get('local_trial') or {}).get('next'))
        fixture.host.hook(dict(payload, hook_event_name='PostToolUse', tool_response='ok'), 'claude')
        self.assertTrue(manage('resume', '--backend', 'claude', '--session', 'local-diagnostic')['resumed'])
        fixture.host.hook(dict(payload, hook_event_name='PostToolUse', tool_response='ok'), 'claude')
        task.execute(task.view(), 'verify', expected=2)
        rows = json.loads(receipt.read_bytes())['observations']
        trial = next(row['local_trial'] for row in rows if 'local_trial' in row)
        self.assertNotIn('read', trial)
        self.assertTrue(trial['calls']['old-read']['late'])
        self.assertEqual(trial['result']['reason'], 'controller-changed')
        self.assertEqual(rows[0]['run'], rows[-1]['run'])

    def test_registered_same_decision_preserves_authorization_and_records_adoption(self):
        task = registered.DesktopDelivery()
        task.setUp()
        self.addCleanup(task.doCleanups)
        (task.root/'source.txt').write_text('expected explicit value')
        task.hook('UserPromptSubmit', prompt=task.prompt)
        user = task.append(task.session, 'user', dict(content=task.prompt))
        group = shlex.join(registered.delivery.observe_argv(task.root))
        self.assertIn('AC-1|FAIL', task.run_check_tool(group).stdout)
        baseline = registered.delivery.current(task.root)['decisions'][-1]
        self.qualify(task.root, baseline)
        returned = task.run_check_tool(group, 'registered-diagnosis')
        self.assertIn('Read "source.txt" to diagnose AC-1', returned.stdout)
        task.hook('PostToolUseFailure', tool_name='Bash', tool_use_id='registered-diagnosis',
                  tool_input=dict(command=group), tool_response=dict(stdout=returned.stdout))
        self.assertEqual(registered.delivery.current(task.root)['decisions'][-1]['local_trial']['delivery']['call'],
                         'registered-diagnosis')
        for kind, name in (('Read', 'source.txt'), ('Write', 'cli.py')):
            payload = dict(tool_name=kind, tool_use_id='local-'+kind, tool_input={'file_path':name})
            if kind == 'Write':
                payload['tool_input']['content'] = 'print("fixed")\n'
            self.assertEqual(task.hook('PreToolUse', **payload), {})
            if kind == 'Write':
                task.artifact.write_text('print("fixed")\n')
            task.hook('PostToolUse', **payload, tool_response=(task.root/name).read_text() if kind == 'Read' else 'ok')
        checked = task.run_check_tool(group)
        self.assertEqual(checked.returncode, 0, checked.stdout+checked.stderr)
        self.assertIn('Local diagnostic trial adopted', checked.stdout)
        self.assertIn('Finish this turn with your final reply', checked.stdout)
        record = registered.delivery.current(task.root)
        final = 'The original checker verified the repair.'
        with patch.object(registered.delivery, 'launch'):
            self.assertEqual(registered.delivery.stop(task.root, record,
                dict(session_id=task.session, transcript_path=str(task.transcript(task.session)),
                     last_assistant_message=final, stop_hook_active=False)), {})
        task.append(task.session, 'assistant', dict(content=[dict(type='text', text=final)], stop_reason='end_turn'),
                    parentUuid=user['uuid'])
        task.set_member(task.session, 'completed', completionResultId=str(uuid.uuid4()), result=final,
                        completedAt=datetime.now(timezone.utc).isoformat())
        settled = task.command('goal_delivery.py', 'settle', task.root, record['run'])
        self.assertEqual(settled.returncode, 0, settled.stdout+settled.stderr)
        self.assertTrue(registered.delivery.current(task.root)['gate']['completion_verified'])
