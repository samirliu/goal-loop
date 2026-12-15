"""Actual native calls and original verification at both single-goal entry points."""

from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import shutil
import importlib.util
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

import test_context_submit as ordinary
import test_desktop_delivery as registered

CASES = list('abcdef')
LINES = [f'{case} assign duty {index}' for index, case in enumerate(CASES)]
# Alternate direct assignments with derived, source-cited shift decisions.
DELIVERED = [
    line if index % 2 == 0 else f'{CASES[index]} shift {index // 2 + 1} [source.txt:{index+1}]'
    for index, line in enumerate(LINES)
]
CHECK = """from pathlib import Path
required = []
for position, original in enumerate(Path("source.txt").read_text().splitlines(), 1):
    case, _, _, number = original.split()
    if position % 2 == 0:
        required.append(f'{case} shift {int(number) // 2 + 1} [source.txt:{position}]')
    else:
        required.append(original)
actual = set(Path(TARGET).read_text().splitlines())
failed = [row.split()[0] for row in required if row not in actual]
print("GOAL_CASES all=a,b,c,d,e,f failed="+(",".join(failed) or "-"))
raise SystemExit(bool(failed))
"""


class GoalMethods(unittest.TestCase):
    def test_native_patch_and_bound_check_can_share_one_shell_return(self):
        entry = ordinary.ContextEntry()
        entry.setUp()
        self.addCleanup(entry.doCleanups)
        root = entry.f.project.resolve()
        entry.begin_review_session('Check the three voucher decisions.')
        entry.author(dict(context=entry.f.view()))
        (root/'source').write_text('a signed\nb signed\nc signed\n')
        target = root/'answer'
        target.write_text('a pending\nb pending\nc pending\n')
        (root/'check.py').write_text(
            'from pathlib import Path\nrows=Path("answer").read_text().splitlines()\n'
            'failed=[u for i,u in enumerate("abc",1) if f"{u} cleared [source:{i}]" not in rows]\n'
            'print("GOAL_CASES all=a,b,c failed="+(",".join(failed) or "-"))\nraise SystemExit(bool(failed))\n')
        self.assertEqual(entry.stamp(entry.f.view()).returncode,0)
        verify = entry.f.view()['verify_current']
        subprocess.run(shlex.split(verify), capture_output=True, check=False)
        ctx = registered.delivery.context
        session = json.loads(next((root/'.goal/evidence/host').glob('session-*.json')).read_text())['payload']
        native = dict(tool_use_id='source-call', session_id=session['session'], transcript_path='native.jsonl',
                      tool_name='Read', tool_input={'file_path':str(root/'source')})
        for phase in ('PreToolUse','PostToolUse'):
            ctx.ordinary_tool_event(root, session, dict(native, hook_event_name=phase, tool_response=(root/'source').read_text()))
        adapter = registered.delivery.host.module('goal_codex')
        receipt = root/'.goal/evidence/verification-feedback.json'
        for i, unit in enumerate('abc',1):
            old, new = f'{unit} pending', f'{unit} cleared [source:{i}]'
            cmd = f"apply_patch <<'PATCH'\n*** Begin Patch\n*** Update File: answer\n@@\n-{old}\n+{new}\n*** End Patch\nPATCH\n{verify}"
            if unit == 'b':
                cmd = cmd.replace('\n'+verify, '\ncat -n answer && '+verify+'; echo "RC=$?"')
            if unit == 'c':
                cmd += "; printf 'status: %d\\n' $?"
            self.assertIsNone(adapter.verification_tail(root, verify+'; echo "$OTHER"'))
            self.assertIsNone(adapter.verification_tail(root, verify+'; echo "RC=$?"; cat source'))
            shell = dict(native,tool_name='Bash', tool_use_id='patch-'+unit, tool_input={'command':cmd})
            pre = adapter.evidence_tool(root, dict(shell,hook_event_name='PreToolUse'))
            self.assertEqual(pre.get('enclosed_verification'),session['run'])
            ctx.ordinary_tool_event(root,session,pre)
            target.write_text(target.read_text().replace(old,new))
            checked = subprocess.run(shlex.split(verify),capture_output=True,text=True)
            current = json.loads(receipt.read_text())['observations'][-1]
            self.assertEqual(current.get('method_pending_return'),shell['tool_use_id'])
            output = 'Success. Updated the following files:\nM answer\n'+checked.stdout
            post = adapter.evidence_tool(root,dict(shell,hook_event_name='PostToolUse',tool_response=output,is_error=bool(checked.returncode)))
            self.assertIsNone(ctx.ordinary_tool_event(root,session,dict(post,tool_response='no native return')))
            reply = ctx.ordinary_tool_event(root,session,post)
            self.assertEqual(reply['decision'],current['id'])
            ctx.ordinary_tool_event(root,session,post)
        rows = json.loads(receipt.read_text())['observations']
        self.assertEqual([r['method_work']['result']['status'] for r in rows if r.get('method_work',{}).get('selected')],
                         ['adopted','reused'])

    def exercise(self, root, target, hook, verify, receipt):
        def native(name, call, inputs, response, write=None):
            event = dict(tool_name=name, tool_use_id=call, tool_input=inputs)
            result = hook('PreToolUse', **event)
            self.assertNotEqual(
                result.get('hookSpecificOutput', {}).get('permissionDecision'),
                'deny',
                result,
            )
            if write is not None:
                target.write_text(write)
            for _ in range(2):
                hook('PostToolUse', tool_response=response, **event)

        def latest():
            saved = json.loads(receipt.read_bytes())
            return (
                saved['observations']
                if 'observations' in saved
                else saved['payload']['decisions']
            )[-1]

        verify('initial')
        for i, case in enumerate(CASES):
            work = latest()['method_work']
            self.assertEqual(
                work.get('mode'),
                [None, 'trial', 'reuse', 'trial', 'reuse', 'reuse'][i],
                work,
            )
            if i == 0:
                native(
                    'Read',
                    'background',
                    {'file_path': str(root / 'notes.txt')},
                    (root / 'notes.txt').read_text(),
                )
            inputs = {'file_path': str(root / 'source.txt')}
            text = (root / 'source.txt').read_text()
            if work.get('selected', {}).get('depth') == 2:
                inputs.update(offset=i + 1, limit=1)
                text = LINES[i]
            native('Read', 'read-' + case, inputs, text)
            product = '\n'.join(DELIVERED[: i + 1]) + '\n'
            native(
                'Write',
                'write-' + case,
                {'file_path': str(target), 'content': product},
                'written',
                product,
            )
            verify('check-' + case)
        self.assertEqual(target.read_text().splitlines(), DELIVERED)
        data = json.loads(receipt.read_bytes())
        rows = data.get('observations') or data['payload']['decisions']
        self.assertEqual(rows[-2]['method_work']['result']['depth'], 2)
        for index in (1, 3, 5):
            used = rows[index]['method_work']['result']['observed']
            self.assertEqual((used['unit'], used['source_evidence']), (CASES[index], 'citation'))
        self.assertEqual(rows[-1]['open_checks'], [])
        from test_local_trial import metrics

        record = data.get('payload', data)
        decisions = metrics.decision_evidence(record, receipt.name)
        totals = metrics.local_trial_metrics([decisions])['goal_methods'][record['run']]
        self.assertEqual(
            (totals['trials'], totals['judged_trials'], totals['peak_depth']), (2, 2, 2)
        )
        self.assertEqual(totals['effect_coverage'], 1)
        self.assertIsNone(totals['whole_goal_net_savings'])

    def files(self, root, target):
        target.write_text('')
        (root / 'source.txt').write_text('\n'.join(LINES) + '\n')
        (root / 'notes.txt').write_text('irrelevant\n' * 10)
        (root / 'check.py').write_text(CHECK.replace('TARGET', repr(target.name)))

    def test_ordinary(self):
        entry = ordinary.ContextEntry()
        entry.setUp()
        self.addCleanup(entry.doCleanups)
        root = entry.f.project.resolve()
        entry.begin_review_session('Correct all six items in the answer.')
        entry.author(dict(context=entry.f.view()))
        target = root / 'answer'
        self.files(root, target)
        self.assertEqual(entry.stamp(entry.f.view()).returncode, 0)

        def verify(call):
            cmd = entry.f.view()['verify_current']
            result = subprocess.run(shlex.split(cmd), capture_output=True, text=True)
            self.assertIn(result.returncode, (0, 2), result.stderr)
            entry.native_hook(
                'PostToolUseFailure' if result.returncode else 'PostToolUse',
                tool_name='Bash',
                tool_input={'command': cmd},
                tool_use_id=call,
                tool_response={'stdout': result.stdout},
            )
            if call in ('initial', 'check-' + CASES[0], 'check-' + CASES[1]):
                stop = dict(last_assistant_message='The check found six open items.')
                self.assertEqual(
                    entry.native_hook('Stop', **stop).get('decision'), 'block'
                )
                self.assertEqual(
                    entry.native_hook('Stop', stop_hook_active=True, **stop), {}
                )

        self.exercise(
            root,
            target,
            entry.native_hook,
            verify,
            entry.f.state / 'evidence/verification-feedback.json',
        )
        (entry.f.state / 'work-plan.md').write_text(
            '- [x] T1 answer | owner=controller | files=answer\n'
        )
        view = entry.f.view()
        review = view['submissions']['close'].get('review')
        if review:
            requirement = 'Correct all six items in the answer.'
            judged = dict(
                requirement=requirement,
                criteria=['AC-1'],
                artifact='answer',
                verdict='PASS',
                counterexample=None,
                observation='All six rows match the original duty assignments.',
            )
            entry.native_review(review, dict(coverage=[judged]), 'six-coverage')
        result = subprocess.run(
            shlex.split(entry.f.view()['submissions']['close']['command']),
            input=json.dumps(
                dict(
                    progress='yes',
                    exit_signal='yes',
                    adversarial='clear',
                    adversarial_note='All six source facts verified.',
                )
            ),
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(
            json.loads(entry.f.execute(entry.f.view(), 'receipt').stdout)[
                'completion_verified'
            ]
        )

    def test_registered(self):
        entry = registered.DesktopDelivery()
        entry.setUp()
        self.addCleanup(entry.doCleanups)
        self.files(entry.root, entry.artifact)
        rule = dict(
            name='Original six cases',
            covers=[entry.objective],
            argv=[sys.executable, '-I', 'check.py'],
            inputs=['check.py', 'source.txt'],
        )
        registered.delivery.authorize(
            entry.root,
            dict(objective=entry.objective, files=[entry.artifact.name], checks=[rule]),
        )
        entry.hook('UserPromptSubmit', prompt=entry.prompt)
        user = entry.append(entry.session, 'user', dict(content=entry.prompt))
        cmd = shlex.join(
            registered.delivery.approved(entry.root, entry.objective)['checks'][0][
                'argv'
            ]
        )

        def verify(call):
            result = entry.run_check_tool(cmd, call)
            self.assertIn(result.returncode, (0, 1), result.stderr)

        self.exercise(
            entry.root,
            entry.artifact,
            entry.hook,
            verify,
            entry.root / registered.delivery.RECEIPT,
        )

        self.finish(entry, user)

    def test_two_generations_on_config_and_editorial_checkpoints(self):
        cases = Path(__file__).resolve().parents[1]/'devtools/live_cases'
        spec = importlib.util.spec_from_file_location('batch_audit', cases/'audit_batch_reuse.py')
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)
        for case in ('rollout', 'localization'):
            with self.subTest(case=case):
                entry = registered.DesktopDelivery()
                entry.setUp()
                self.addCleanup(entry.doCleanups)
                entry.artifact.unlink()
                shutil.copytree(cases/case/'project', entry.root, dirs_exist_ok=True)
                task = json.loads((cases/case/'task.json').read_text())
                task['checks'][0]['argv'][0] = sys.executable
                registered.delivery.authorize(entry.root, task)
                prompt = '/goal-loop-host:goal-loop '+task['objective']
                entry.hook('UserPromptSubmit', prompt=prompt)
                user = entry.append(entry.session, 'user', dict(content=prompt))
                name, labels, old, new = audit.CASES[case]
                target = entry.root/name
                cmd = shlex.join(registered.delivery.approved(entry.root, task['objective'])['checks'][0]['argv'])
                for stage, (_, remaining) in enumerate(audit.independent_versions(case)):
                    if stage:
                        text = ''.join(line.replace(old, new) if any(key in line for key in labels
                                       if key not in remaining) else line
                                       for line in target.read_text().splitlines(keepends=True))
                        args = dict(tool_name='Write', tool_use_id='write'+str(stage),
                                    tool_input=dict(file_path=str(target), content=text))
                        entry.hook('PreToolUse', **args)
                        target.write_text(text)
                        entry.hook('PostToolUse', tool_response='OK', **args)
                    observed = entry.run_check_tool(cmd, 'check'+str(stage))
                    self.assertEqual(observed.returncode, int(bool(remaining)), observed.stderr)
                    grade = subprocess.run([sys.executable,'-BI',cases/case/'grade.py',entry.root],
                                           capture_output=True)
                    self.assertEqual(grade.returncode == 0, not remaining)
                decisions = registered.delivery.current(entry.root)['decisions']
                works = [d['method_work'] for d in decisions if d.get('method_work', {}).get('result')]
                self.assertEqual([(w['result']['status'], w['result']['depth']) for w in works],
                                 [('adopted',0), ('reused',1), ('adopted',1), ('reused',2)])
                self.assertEqual(works[2]['selected']['parent'], works[1]['selected']['id'])
                self.finish(entry, user)

    def finish(self, entry, user):
        record = registered.delivery.current(entry.root)
        final = 'All assignments passed the original checks.'
        with patch.object(registered.delivery, 'launch'):
            self.assertEqual(
                registered.delivery.stop(
                    entry.root,
                    record,
                    dict(
                        session_id=entry.session,
                        transcript_path=str(entry.transcript(entry.session)),
                        last_assistant_message=final,
                        stop_hook_active=False,
                    ),
                ),
                {},
            )
        entry.append(
            entry.session,
            'assistant',
            dict(content=[dict(type='text', text=final)], stop_reason='end_turn'),
            parentUuid=user['uuid'],
        )
        entry.set_member(
            entry.session,
            'completed',
            completionResultId=str(uuid.uuid4()),
            result=final,
            completedAt=datetime.now(timezone.utc).isoformat(),
        )
        settled = entry.command('goal_delivery.py', 'settle', entry.root, record['run'])
        self.assertEqual(settled.returncode, 0, settled.stdout + settled.stderr)
        self.assertTrue(
            registered.delivery.current(entry.root)['gate']['completion_verified']
        )


class MethodEvidence(unittest.TestCase):
    """Exercise missing evidence at the write, independent check and reuse boundaries."""

    def setUp(self):
        import tempfile

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.product = self.root / 'answer'
        self.product.write_text('')
        self.methods = registered.delivery.context.method_module()
        self.rows = []
        self.cases = list('abcd')
        self.file = self.root / 'source'
        self.file.write_text('\n'.join(case + ' current' for case in self.cases) + '\n')

    def check(self, *, guards=True, expected=None, **extra):
        existing = self.product.read_text().splitlines()
        if expected is None:
            expected = {case: case + ' current' for case in self.cases}
        missing = [case for case in self.cases if expected[case] not in existing]
        event = dict(
            id=str(len(self.rows)),
            action='repair' if missing else 'review',
            checks=['AC-1', 'AC-2'],
            observation=dict(
                passed=['AC-2'] if guards else [],
                cases={'AC-1': dict(all=self.cases, failed=missing)},
            ),
            **extra,
        )
        self.advice = self.methods.decide(self.root, self.rows, event, ['answer']) or ''
        self.rows.append(event)
        return event.get('method_work', {})

    def tool(self, name, path, inputs=None, text=None, post=True):
        row = self.rows[-1]
        payload = dict(
            tool_use_id=path.name,
            tool_name=name,
            tool_input=dict(inputs or {}, file_path=str(path)),
        )
        self.methods.observe_tool(
            self.root, row, dict(payload, hook_event_name='PreToolUse'), path.name
        )
        if name == 'Write':
            path.write_text(inputs['content'])
        if post:
            response = path.read_text() if text is None else text
            self.methods.observe_tool(
                self.root,
                row,
                dict(payload, hook_event_name='PostToolUse', tool_response=response),
                path.name,
            )

    def write(self, content):
        self.tool('Write', self.product, dict(content=content))

    def batch_state(self, n):
        return ''.join(unit + (' current' if i < n else ' legacy') + '\n'
                       for i, unit in enumerate(self.cases))

    def batch_trial(self):
        self.cases = ['R-0'+str(i) for i in range(5)]
        self.product.write_text(self.batch_state(0))
        self.check()
        self.write(self.batch_state(1))
        return self.check()

    def test_batch_requires_two_verified_handoffs_to_prove_reuse(self):
        trial = self.batch_trial()
        self.assertEqual(trial['selected']['metric'], 'write-calls')
        self.write(self.batch_state(3))
        reuse = self.check()
        self.assertEqual(trial['result']['status'], 'adopted')
        self.assertEqual(reuse['selected']['id'], trial['selected']['id'])
        self.write(self.batch_state(5))
        self.check()
        self.assertEqual(reuse['result']['status'], 'reused')
        self.assertEqual(reuse['result']['depth'], 1)
        self.assertEqual(reuse['result']['gain'], 1)

    def wider_trial(self, size=11):
        self.cases = ['Row-'+str(i) for i in range(size)]
        self.product.write_text(self.batch_state(0))
        self.check()
        self.write(self.batch_state(1))
        first = self.check()
        self.write(self.batch_state(3))
        reuse = self.check()
        self.assertEqual(reuse['selected']['id'], first['selected']['id'])
        self.write(self.batch_state(5))
        next_work = self.check()
        self.assertEqual(reuse['result']['depth'], 1)
        return first['selected']['id'], next_work

    def test_wider_batch_priced_against_verified_parent(self):
        parent, trial = self.wider_trial()
        self.assertEqual(trial['selected']['parent'], parent)
        self.assertEqual(trial['selected']['depth'], 2)
        self.assertEqual(trial['selected']['baseline'], 2)
        self.write(self.batch_state(8))
        reuse = self.check()
        self.assertEqual(trial['result']['status'], 'adopted')
        self.assertEqual(trial['result']['depth'], 1)
        self.assertEqual(reuse['selected']['id'], trial['selected']['id'])
        self.write(self.batch_state(11))
        self.check()
        self.assertEqual(reuse['result']['status'], 'reused')
        self.assertEqual(reuse['result']['depth'], 2)
        self.assertEqual(reuse['result']['gain'], 1)

    def test_require_two_remaining_batches_and_withdraw_if_no_better(self):
        parent, work = self.wider_trial(10)
        self.assertEqual(work['selected']['id'], parent)
        self.assertEqual(work['mode'], 'reuse')
        self.rows.clear()
        parent, trial = self.wider_trial(13)
        self.write(self.batch_state(7))
        fallback = self.check()
        self.assertEqual(trial['result']['status'], 'no-gain')
        self.assertEqual(trial['result']['gain'], 0)
        self.assertEqual(fallback['selected']['id'], parent)
        self.assertEqual(fallback['mode'], 'reuse')
        self.assertIn(trial['selected']['id'], fallback['state']['closed'])

    def test_wider_batch_does_not_claim_regression_or_missing_write(self):
        for guards in (True, False):
            self.rows.clear()
            parent, trial = self.wider_trial()
            self.product.write_text(self.batch_state(8))
            after = self.check(guards=guards)
            self.assertNotIn('selected', after)
            self.assertEqual(trial['result']['status'], 'unproven' if guards else 'reverted')
            self.assertEqual(after['state']['proven'], 1)
            if not guards:
                self.assertEqual(trial['result']['affected'], ['answer'])
                self.assertNotIn('selected', self.check(guards=False))
                restored = self.check()
                self.assertEqual(restored['selected']['id'], parent)
                self.assertEqual(restored['mode'], 'reuse')
                self.assertIn(trial['selected']['id'], restored['state']['closed'])

    def test_batch_refuses_unobserved_or_drifted_edit(self):
        trial = self.batch_trial()
        self.write(self.batch_state(3))
        self.product.write_text(self.batch_state(3)+'extra\n')
        self.assertNotIn('selected', self.check())
        self.assertEqual(trial['result']['status'], 'unproven')

    def test_batch_regression_reverts_and_rechecks(self):
        trial = self.batch_trial()
        self.write(self.batch_state(3))
        self.assertNotIn('selected', self.check(guards=False))
        self.assertEqual(trial['result']['status'], 'reverted')
        self.assertEqual(trial['result']['affected'], ['answer'])

    def trial(self, *, overhead=8):
        noise = self.root / 'notes'
        noise.write_text('extra\n' * overhead)
        self.check()
        self.tool('Read', noise)
        self.tool('Read', self.file)
        self.write('a current\n')
        return self.check()

    def test_narrow_read_can_be_the_first_generation_when_the_parent_already_reads_the_right_file(
        self,
    ):
        self.check()
        self.tool('Read', self.file)
        self.write('a current\n')
        work = self.check()
        self.assertEqual(
            (work['selected']['depth'], work['selected']['step']), (1, 'read-line')
        )

    def test_same_cost_quality_trial_uses_the_correct_revision_on_a_new_unit(self):
        self.file.write_text(
            ''.join(f'{case} obsolete\n{case} current\n' if case!='b' else 'b current\nb obsolete\n' for case in self.cases)
        )
        self.check()
        self.tool('Read', self.file)
        self.write('a obsolete\n')
        self.check()
        self.tool('Read', self.file)
        self.write('a current\n')
        work = self.check()
        self.assertEqual(work['selected']['metric'], 'first-pass-errors')
        for count in (2, 3):
            self.tool('Read', self.file)
            self.write(''.join(case + ' current\n' for case in self.cases[:count]))
            self.check()
            result = self.rows[-2]['method_work']['result']
            self.assertTrue(result['first_pass_correct'])
            self.assertNotIn('quality_gain',result)
            self.assertEqual(result['gain'],0)
        self.assertEqual(result['depth'], 1)

    def test_derived_decisions_can_adopt_and_reuse_a_cited_revision(self):
        self.file.write_text(''.join(f'{c} archived quota 8\n{c} signed quota 2\n' if c!='c' else 'c signed quota 2\nc archived quota 8\n' for c in self.cases))
        expected = {c: f'{c} shortage [source:{2*i if c!="c" else 5}]' for i,c in enumerate(self.cases, 1)}
        self.check(expected=expected)
        self.tool('Read', self.file)
        self.write('a release [source:1]\n')
        self.check(expected=expected)
        self.tool('Read', self.file)
        self.write(expected['a']+'\n')
        work = self.check(expected=expected)
        self.assertEqual((work['selected']['step'], work['selected']['unit']), ('select-revision','b'))
        for count, status in ((2,'adopted'), (3,'reused')):
            self.tool('Read', self.file)
            self.write('\n'.join(expected[c] for c in self.cases[:count])+'\n')
            self.check(expected=expected)
            result = self.rows[-2]['method_work']['result']
            self.assertEqual((result['status'], result['observed']['source_evidence']), (status,'citation'))
        self.assertEqual(result['depth'], 1)

    def test_citation_alone_cannot_establish_which_source_was_used(self):
        for output in ('a approved [source:2]', 'a b approved [source:1]',
                       'a approved [elsewhere:1]', 'a approved [source:1] [source:2]'):
            with self.subTest(output=output):
                self.product.write_text('')
                self.rows.clear()
                self.check()
                self.tool('Read', self.file)
                self.write(output+'\n')
                self.assertIsNone(self.methods.use(self.root, self.rows[-1]['method_work'], 'a'))

    def test_duplicate_baseline_keeps_initial_reads_only_until_the_first_write(self):
        first = self.check(selection='all', controller='one')
        self.assertTrue(first['accept_initial_reads'])
        second = self.check(selection='1', controller='one')
        self.assertTrue(second['accept_initial_reads'])
        self.write('unverified attempt\n')
        self.assertNotIn('accept_initial_reads', self.check(selection='1',controller='one'))
        self.rows.clear()
        self.check(controller='one')
        self.assertNotIn('accept_initial_reads', self.check(controller='two'))

    def cached_trial(self, *, initial=False):
        expected = {case: f'{case} approved [source:{i}]' for i, case in enumerate(self.cases, 1)}
        self.check(expected=expected)
        if initial:
            inputs = dict(file_path=str(self.product), content=expected['a']+'\n')
            receipt = self.methods.initial_read(self.root, dict(tool_input=dict(file_path=str(self.file)),
                tool_use_id='initial-read', tool_response=self.file.read_text()))
            for phase in ('PreToolUse', 'PostToolUse'):
                if phase == 'PostToolUse':
                    self.product.write_text(inputs['content'])
                self.methods.observe_tool(self.root, self.rows[-1], dict(hook_event_name=phase,
                    tool_input=inputs, tool_name='Write', tool_use_id='write-a', _initial_method_reads=[receipt]), 'answer')
        else:
            self.tool('Read', self.file)
            self.write(expected['a']+'\n')
        work = self.check(expected=expected)
        self.assertEqual(work['selected']['step'], 'reuse-return')
        return expected

    def test_verified_prior_return_can_be_adopted_and_reused_without_a_second_read(self):
        expected = self.cached_trial(initial=True)
        for count in (2, 4):
            self.write('\n'.join(expected[c] for c in self.cases[:count])+'\n')
            self.check(expected=expected)
            result = self.rows[-2]['method_work']['result']
            self.assertEqual(result['observed']['read'], 'initial-read')
            self.assertEqual((result['gain'],result['observed']['fresh_read_lines']), (3,0))
        self.assertEqual((result['status'],result['depth'],result['checked_together']), ('reused',1,['c','d']))
        from test_local_trial import metrics

        totals = metrics.local_trial_metrics([dict(run='fixture', decisions=self.rows)])['goal_methods']['fixture']
        self.assertEqual((totals['initial_read_lines'], totals['charged_read_lines']), (4,4))
        self.assertEqual((totals['verified_prior_return_uses'], totals['observed_savings']), (2,0))
        self.assertEqual(totals['guidance_source_lines'], 2)

    def test_prior_return_cannot_claim_a_fresh_read_or_an_opaque_operation(self):
        for actual in ('fresh-read', 'opaque', 'changed-source', 'guard-regression'):
            with self.subTest(actual=actual):
                self.rows.clear()
                self.product.write_text('')
                self.file.write_text(''.join(c+' current\n' for c in self.cases))
                expected = self.cached_trial()
                if actual == 'fresh-read':
                    self.tool('Read', self.file)
                if actual == 'opaque':
                    self.tool('Grep', self.file)
                if actual == 'changed-source':
                    self.file.write_text('new version\n')
                self.write(expected['a']+'\n'+expected['b']+'\n')
                self.check(expected=expected, guards=actual != 'guard-regression')
                result = self.rows[-2]['method_work']['result']
                self.assertEqual(result['status'], {'fresh-read':'unused','guard-regression':'reverted'}.get(actual,'unproven'))
                self.assertFalse(result.get('gain'))

    def revision_sequence(self, *, reverse='bd', chosen=None, wrong=False):
        self.cases = list('abcde')
        lines = [f'{c} {value}' for c in self.cases for value in
                 (('current','obsolete') if c in reverse else ('obsolete','current'))]
        self.file.write_text('\n'.join(lines)+'\n')
        expected = {c:f"{c} approved [source:{lines.index(c+' current')+1}]" for c in self.cases}
        if chosen:
            expected.update(chosen)
        self.check(expected=expected)
        self.tool('Read', self.file)
        self.write('a rejected [source:1]\n')
        self.check(expected=expected)
        valid = []
        for unit in self.cases:
            if unit != 'a':
                self.assertNotIn('verify option', self.advice)
                self.assertNotIn('The verified row', self.advice)
            if unit < 'd' or not self.rows[-1]['method_work'].get('selected',{}).get('receipt'):
                self.tool('Read', self.file)
            valid.append('d rejected [source:8]' if wrong and unit=='d' else expected[unit])
            self.write('\n'.join(valid)+'\n')
            work = self.check(expected=expected)
            if unit=='d' and wrong:
                self.assertIn('d',work['open'])
                self.assertNotIn('verify option',self.advice)
                self.assertNotIn('source:8',self.advice)
                return
        self.assertEqual(self.rows[-1]['observation']['cases']['AC-1']['failed'],[])

    def test_complete_revision_comparison_can_be_parent_of_whole_return_reuse(self):
        self.revision_sequence()
        work = self.rows[-2]['method_work']
        self.assertEqual(work['selected']['step'],'reuse-return')
        self.assertEqual(work['presented_source_lines'],2)
        self.assertNotIn('rank',work['selected'])
        self.assertEqual(work['selected']['parent'],self.rows[-4]['method_work']['selected']['id'])
        self.assertEqual((work['result']['status'],work['result']['depth']),('reused',2))

    def test_inverted_source_order_cannot_recommend_old_ordinal(self):
        self.revision_sequence(reverse='d',wrong=True)

    def test_last_arrival_rule_keeps_all_candidates_in_original_order(self):
        self.revision_sequence(reverse='bd',chosen={'b':'b approved [source:4]', 'd':'d approved [source:8]'})

    def test_duplicate_candidates_and_missing_keys_never_suggest_one_line(self):
        self.file.write_text('a current\nb current\nb current\nc current\nd current\n')
        self.check()
        self.tool('Read',self.file)
        self.write('a current\n')
        self.check()
        self.assertNotIn('offset=2',self.advice)
        self.assertNotIn('offset=3',self.advice)

    def test_trial_scope_probe_and_separate_evidence(self):
        work = self.trial()
        self.assertEqual(work['probe']['status'],'supported')
        self.assertEqual(work['selected']['scope']['criterion'],'AC-1')
        self.assertTrue(work['selected']['falsifier'])
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        self.check()
        result = work['result']
        self.assertEqual((result['use'],result['effect'],result['comparison']),('consumed','better','local'))
        self.assertEqual(result['cost']['read_lines'],4)
        self.assertEqual(result['links'][0]['path'],'answer')

    def test_consistent_ordinal_does_not_establish_a_quality_improvement(self):
        self.revision_sequence(reverse='')
        for row in self.rows:
            work = row.get('method_work',{})
            if 'selected' in work:
                self.assertNotEqual(work['selected']['step'],'reuse-return')
                self.assertEqual(work['result']['depth'],0)
        self.assertEqual(self.rows[4]['method_work']['result']['effect'],'unknown')

    def test_observed_contradiction_invalidates_cached_dependency_not_only_child(self):
        self.revision_sequence(reverse='bd',wrong=True)
        parent = self.rows[-3]['method_work']['selected']
        result = self.rows[-2]['method_work']['result']
        self.assertEqual((result['status'],result['effect']),('reverted','worse'))
        self.assertIn(parent['id'],result['retired'])
        self.assertNotIn('selected',self.rows[-1]['method_work'])

    def test_late_return_is_charged_when_no_trial_budget_remains(self):
        work=self.trial()
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        event=dict(id='last', action='repair', checks=['AC-1','AC-2'],
                   observation=dict(passed=['AC-2'],cases={'AC-1':dict(all=self.cases,failed=['c','d'])}))
        self.assertIsNone(self.methods.decide(self.root,self.rows,event,['answer'],enabled=False))
        self.assertNotIn('method_work',event)
        self.assertEqual(work['result']['status'],'adopted')

    def test_reserved_method_cannot_replay_a_corrupt_index(self):
        self.cached_trial()
        row=self.rows[-1]
        row['method_work']['selected']['index']['b']['options'][0]['line']=999
        row['guidance']=self.advice
        self.assertIsNone(self.methods.guidance(self.root,row))

    def test_disallow_inheriting_unbound_advice_on_restore_or_changed_source(self):
        self.cached_trial()
        row = self.rows[-1]
        row['guidance'] = self.advice
        self.assertEqual(self.methods.guidance(self.root, row),self.advice)
        for schema in (None, 3):
            with patch.dict(row['method_work'],schema_version=schema):
                self.assertIsNone(self.methods.guidance(self.root, row))
        self.file.write_text('replacement')
        self.assertIsNone(self.methods.guidance(self.root, row))

    def test_partial_read_cannot_prove_uniqueness(self):
        self.file.write_text('a current\nb old\nc old\nd old\nb current\nc current\nd current\n')
        self.check()
        self.tool('Read', self.file, {'limit':4}, 'a current\nb old\nc old\nd old')
        self.write('a current\n')
        self.assertNotIn('selected',self.check())

    def test_existing_citation_and_unseen_source_line_do_not_establish_use(self):
        for initial, read_inputs, response in (
            ('a disputed [source:1]\n', {}, None),
            ('', {'offset': 2, 'limit': 1}, 'b current'),
        ):
            with self.subTest(initial=initial, read_inputs=read_inputs):
                self.product.write_text(initial)
                self.rows.clear()
                self.check()
                self.tool('Read', self.file, inputs=read_inputs, text=response)
                self.write('a approved [source:1]\n')
                self.assertIsNone(self.methods.use(self.root, self.rows[-1]['method_work'], 'a'))

    def test_wait_settles_prior_but_suppresses_a_second_proposal(self):
        work = self.trial()
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        self.check(before={'routing_inputs': {'in_flight': True}})
        latest = self.rows[-1]
        self.assertNotIn('method_work', latest)
        self.assertEqual(latest['method_outcome']['status'], 'adopted')
        self.assertEqual(latest['method_outcome']['method_id'], work['selected']['id'])
        self.assertEqual(latest['method_outcome']['decision'], self.rows[-2]['id'])
        self.assertFalse(self.advice)

    def test_gate_regression_retires_the_trial_and_requires_recheck(self):
        self.trial()
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        self.check(guards=False)
        result = self.rows[-2]['method_work']['result']
        self.assertEqual(self.rows[-1]['method_outcome']['affected'], ['answer'])
        self.assertNotIn('selected',self.rows[-1].get('method_work',{}))
        self.assertEqual(
            (result['status'], result['affected'], result['depth']),
            ('reverted', ['answer'], 0),
        )

    def test_return_without_consumer_or_current_source_cannot_establish_a_method(self):
        for mutation in ('missing-return', 'replacement-source', 'concurrent-output'):
            with self.subTest(mutation=mutation):
                self.product.write_text('')
                self.rows.clear()
                self.trial()
                self.tool('Read', self.file, post=mutation != 'missing-return')
                self.write('a current\nb current\n')
                if mutation == 'replacement-source':
                    self.file.write_text(self.file.read_text() + 'changed\n')
                if mutation == 'concurrent-output':
                    self.product.write_text(self.product.read_text() + 'concurrent\n')
                self.check()
                self.assertEqual(
                    self.rows[-2]['method_work']['result']['status'], 'unproven'
                )

    def test_absent_parent_reuse_does_not_authorize_a_child(self):
        self.cases = list('abcdef')
        self.file.write_text(''.join(case + ' current\n' for case in self.cases))
        self.trial()
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        work = self.check()
        self.assertEqual(work['mode'], 'reuse')
        self.tool('Read', self.file, post=False)
        self.write('a current\nb current\nc current\n')
        next_work = self.check()
        self.assertEqual(work['result']['status'], 'unproven')
        self.assertNotIn('opportunity', next_work)
        self.assertEqual(next_work['selected']['depth'], 1)

    def test_evidence_replay_cannot_settle_a_trial(self):
        self.trial()
        self.tool('Read', self.file)
        self.write('a current\nb current\n')
        self.check(evidence={'AC-1': 'prior'})
        self.assertNotIn('result', self.rows[-2]['method_work'])

    def test_break_even_and_last_unit_stay_with_normal_repair(self):
        self.cases = list('abc')
        self.file.write_text('a current\nb current\nc current\ncomment\n')
        work = self.trial(overhead=4)
        self.assertFalse(work['opportunity']['eligible'])
        self.assertNotIn('selected', work)


class IncrementalDesktop(unittest.TestCase):
    def test_changed_output_uses_only_new_observation_and_cold_rebuild_agrees(self):
        from copy import deepcopy

        delivery = registered.delivery
        record = dict(turn=dict(generation='current'), decisions=[])
        ids = ['AC-1']
        for i, observed in enumerate(([], None, [], ids)):
            record['decisions'].append(
                dict(
                    id=str(i),
                    generation='current',
                    at=i,
                    files={'out': str(i)},
                    source='tool',
                    checks=ids,
                    observation=observed,
                )
            )
            if i:
                with patch.object(
                    delivery,
                    'observation_series',
                    side_effect=AssertionError('full scan'),
                ):
                    warm = delivery.measured_feedback(record, ids)
            else:
                warm = delivery.measured_feedback(record, ids)
            rebuilt = deepcopy(record)
            for event in rebuilt['decisions']:
                event.pop('measurement_cache', None)
            self.assertEqual(warm, delivery.measured_feedback(rebuilt, ids))
