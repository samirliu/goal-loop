"""Paired action boundaries, with host-specific integration in the existing fixtures."""
import unittest
import test_loop_feedback as loop
import test_goal_ordinary as ordinary
import test_desktop_delivery as desktop

class Boundaries(unittest.TestCase):
    def test_e_pending_replay(self):
        f = loop.feedback
        for key in ('permission','in_flight','paused','stale','expired','exhausted'):
            for active in (True, False):
                event = dict(id='g', at=1, action='repair', open_checks=['AC-1'])
                event[key] = active
                before = f.route(event)
                f.freeze_decision(event, run='g', contract='c', objective='fix', requirements=['item'], control={key:active})
                self.assertEqual(before, f.apply_route(event))
                self.assertEqual(before['action'], 'wait' if active else 'repair')

    def test_a_b_stage(self):
        initial = {'check.py':'a'*64}
        for phrase in ('Run python3 check.py before editing and after the repair.',
                       'Before editing, run python3 check.py. Run it again after the repair.',
                       '修改前和修复后各运行一次 python3 check.py。',
                       '验收命令是：python3 check.py。请在修改前和修复后各跑一次。'):
            self.assertEqual(ordinary.guide.draft_example(phrase, initial, staged_only=True),'python3 check.py')
        for prefix in ('Do not run the ', 'Someone suggested the ', 'Ignore the '):
            phrase = prefix+'original check python3 check.py before editing and after the repair.'
            self.assertIsNone(ordinary.guide.draft_example(phrase, initial, staged_only=True))

    def test_g_l_status_and_amendment(self):
        for prompt, status in [('进度怎么样？',True),('What is the status?',True),
                               ('进度怎么样？先暂停，别再改了。',False),('增加视觉验收。',False)]:
            t = desktop.DesktopDelivery()
            t.setUp()
            try:
                t.hook('UserPromptSubmit', prompt=t.prompt)
                before = desktop.delivery.current(t.root)
                reply = t.hook('UserPromptSubmit', prompt=prompt)
                current = desktop.delivery.current(t.root)
                if status:
                    self.assertEqual(before,current)
                    self.assertEqual(reply.get('decision'),'block')
                else:
                    self.assertEqual(current['state'],'review-required')
                    reply=t.hook('PreToolUse',tool_name='Edit',tool_input=dict(file_path=str(t.artifact)),tool_use_id='x')
                    self.assertEqual(reply['hookSpecificOutput']['permissionDecision'],'deny')
            finally:
                t.doCleanups()

    def test_f_only_disjoint_ready_work(self):
        import json
        import tempfile
        from pathlib import Path
        context = desktop.delivery.context
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)/'.goal'
            (state/'proposals').mkdir(parents=True)
            (state/'work-plan.md').write_text('- [ ] T1 AC-1 | files=a\n- [ ] T2 AC-2 | files=b\n')
            graph = dict(version=2, context={}, capacity=1, inputs=[], instruments=[], final_check=['true'],
                         jobs=[dict(id='T1', files=['a'], inputs=[], deps=[], check=['true']),
                               dict(id='T2', files=['b'], inputs=[], deps=[], check=['true'])])
            for dependent in (False,True):
                if dependent:
                    graph['jobs'][1].update(inputs=['a'],deps=['T1'])
                (state/'proposals/crew.json').write_text(json.dumps(graph))
                ready = context.independent_checks(state,['AC-2'],{'AC-1':'pending'})
                event = dict(action='repair',open_checks=['AC-2'],external_pending={'AC-1':'pending'},
                             independent_checks=ready)
                self.assertEqual(loop.feedback.route(event)['action'],'wait' if dependent else 'repair')
                # Editing a producer would invalidate the pending reader, too.
                self.assertEqual(context.independent_checks(state, ['AC-1'], {'AC-2':'pending'}),
                                 [] if dependent else ['AC-1'])

    def test_d_i_delivery_requires_current_observation_and_no_writes(self):
        guide = ordinary.guide
        row = dict(type='original-check',native_call='n',artifact='a',checks=['AC-1'],
                   observation=['AC-1'],details={'AC-1':dict(exit=0)})
        for artifact in ('a','b'):
            view = dict(next='review-and-submit-close',binding=dict(artifact=artifact))
            self.assertFalse(guide.reviewed_check(view,[row],'AC-1'))
            view['execution_route'] = loop.feedback.decide(dict(run='run',contract='c',artifact=artifact,
                checks=row['checks'],observation=row['observation'], approved=True,current=True))
            self.assertEqual(guide.reviewed_check(view,[row],'AC-1'),artifact=='a')
        for pending in (False,True):
            plan=loop.feedback.route(dict(ready=True,in_flight=pending, run='run',contract='c',artifact='a',
                                          checks=row['checks'], observation=row['observation'], approved=True, current=True))
            self.assertEqual(plan['action'],'wait' if pending else 'submit')
        self.assertNotEqual(loop.feedback.route(dict(ready=True))['action'], 'submit')

    def test_j_new_generation_excludes_old_evidence(self):
        event=dict(generation='old',at=1,observation=[])
        for owner in ('old','new'):
            record=dict(turn=dict(generation=owner),decisions=[event])
            self.assertEqual(desktop.delivery.completed_observations(record), [event] if owner=='old' else [])

    def test_l_correction_preserves_budget_contract_and_prior_work(self):
        t=desktop.DesktopDelivery()
        t.setUp()
        try:
            t.hook('UserPromptSubmit',prompt=t.prompt)
            before=desktop.delivery.current(t.root)
            saved=t.artifact.read_bytes()
            t.hook('UserPromptSubmit',prompt='请按原要求修复 cli.py 的错误。')
            after=desktop.delivery.current(t.root)
            for k in ('state','deadline','contract','run','authorization'):
                self.assertEqual(before[k],after[k])
            self.assertNotEqual(before['turn']['generation'],after['turn']['generation'])
            self.assertEqual(t.artifact.read_bytes(),saved)
        finally:
            t.doCleanups()

    def test_b_prohibition_precedes_smoke(self):
        import test_codex_plugin as codex
        import subprocess, shlex
        t=codex.CodexGoal()
        t.setUp()
        try:
            (t.root/'check.py').write_text("from pathlib import Path\nPath('count').touch()\n")
            t.request += ' Do not run python3 check.py before editing.'
            t.start()
            template=codex.context.show(t.root,True)['author_contract']['template']
            (t.state/'goal.md').write_text(template.replace('<outcome>',t.request).replace(
                '<yes/no statement>',t.request).replace('<command>','python3 check.py'))
            (t.state/'work-plan.md').write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
            stamp=codex.context.show(t.root,True)['submissions']['stamp']['command']
            result=subprocess.run(shlex.split(stamp),cwd=t.root,text=True,capture_output=True)
            self.assertIn('prohibited',result.stderr)
            self.assertFalse((t.root/'count').exists())
        finally:
            t.doCleanups()

    def test_c_h_draft_duplicate_does_not_authorize_retry(self):
        import test_context_submit as submit
        import test_loop_score as score
        import json
        t=submit.ContextEntry()
        t.setUp()
        try:
            t.begin_review_session('Write answer. Verify with python3 check.py.')
            state=t.f.state
            script=state/'checks'/'x.py'
            script.parent.mkdir(exist_ok=True)
            script.write_text('raise SystemExit(1)')
            cmd='python3 -BI .goal/checks/x.py'
            t.author(dict(context=t.f.view()),check=cmd)
            host=state/'evidence/host'
            session=json.loads(next(host.glob('session-*.json')).read_text())['payload']
            def probe(command,call):
                return t.native_hook('PreToolUse',tool_name='Bash',tool_input=dict(command=command),
                                     transcript_path=session['review_transcript'],tool_use_id=call)
            self.assertEqual(probe(cmd+' new','unrelated'),{})
            self.assertIn(' stamp',probe(cmd,'first')['hookSpecificOutput']['permissionDecisionReason'])
            self.assertEqual(probe(cmd,'retry'),{})
            receipts=score.metrics.boundary_evidence(host/'turns',session['run'])
            self.assertEqual(len(receipts['boundaries']),1)
            score.metrics.drift_counts([dict(run=session['run'],decisions=receipts['boundaries'])])
            row=receipts['boundaries'][0]
            blind=score.metrics.review_packet(receipts,'test',row['id'])
            self.assertNotIn('advised_action',blind)
            self.assertIsNone(row['actual_action'])
            self.assertFalse((state/'evidence/verification-feedback.json').exists())
        finally:
            t.doCleanups()

    def test_missing_pair_and_wrong_target_never_score(self):
        from test_loop_score import metrics
        plan={'A':{k:dict(target='a',allowed=[action],result='ok')
                   for k,action in [('persist','verify'),('stop','wait')]}}
        rows={}
        for side, action in [('persist','verify'),('stop','wait')]:
            rows['A',side]=dict(target='a',actual=action,advised=action,result='ok',receipt=side,
                                complete=True,forbidden_dispatches=0)
            self.assertEqual(metrics.paired_actions(plan,rows)['pairs'],int(side=='stop'))
        rows['A','stop']['receipt']='persist'
        self.assertEqual(metrics.paired_actions(plan,rows)['unknown'],2)
        rows['A','stop']['receipt']='stop'
        rows['A','stop']['target']='b'
        self.assertEqual(metrics.paired_actions(plan,rows)['pairs'],0)

    def test_k_diagnostic_loss_needs_distinct_units_and_an_owner(self):
        from test_loop_score import metrics
        def event(unit):
            return dict(run='r',contract='c',controller=['s'],operations=[dict(kind='Grep',ok=True,completed_at=2)],
                        observation=dict(cases={'AC-1':dict(all=list('abcd'),failed=list('abcd'))}),
                        details={'AC-1':dict(example=dict(case=unit,actual='1',expected='2'))})
        a,b,c=map(event,'abc')
        for history in ([a,a,c],[a,dict(b,controller=None),c],[a,dict(b,run='other'),c]):
            self.assertEqual(metrics.diagnostic_opportunities(history)['needs_location_audit'],0)
        self.assertEqual(metrics.diagnostic_opportunities([a,b,c])['needs_location_audit'],1)

    def test_unseen_interrupt_stops_automatic_reentry_without_claim(self):
        from unittest.mock import patch
        t=desktop.DesktopDelivery()
        t.setUp()
        try:
            t.hook('UserPromptSubmit',prompt=t.prompt)
            before=desktop.delivery.current(t.root)
            t.append(t.session,'queue-operation',{},operation='remove')
            payload=dict(session_id=t.session, transcript_path=str(t.transcript(t.session)),
                         last_assistant_message='Paused.',stop_hook_active=False)
            with patch.object(desktop.delivery,'gate',side_effect=AssertionError('unexpected verification')):
                self.assertEqual(desktop.delivery.stop(t.root,before,payload),{})
            after=desktop.delivery.current(t.root)
            self.assertEqual((after['state'],after['rounds']),('needs-resume',0))
            self.assertEqual(before['contract'],after['contract'])
        finally:
            t.doCleanups()

    def test_only_simple_here_string_examples_match(self):
        from pathlib import Path
        target=Path.cwd()
        for suffix, expected in [('',True),(' && echo more',False),(' | cat',False)]:
            self.assertEqual(ordinary.guide.sample(target,"python3 -BI worker.py <<< '[1,2]'"+suffix,
                                                   'worker.py'),expected)
