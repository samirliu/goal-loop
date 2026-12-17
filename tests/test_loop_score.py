import importlib.util
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


spec = importlib.util.spec_from_file_location('metrics', Path(__file__).resolve().parents[1]/'devtools/delivery_metrics.py')
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def run_row(name, **fields):
    row = dict(run=name, receipt='receipts/'+name, delivered_on_time=True, accepted=True,
               completion_claimed=True, interventions=0, wall_seconds=10, tokens=20)
    return dict(row, **fields)


def complete_coverage(count):
    return dict(complete=True, observed=count, matched=count, rate=1, missing=[], unmatched=[])


class LoopScore(unittest.TestCase):
    def direction_events(self):
        events = []
        for n, version in enumerate(('same','same','changed'),1):
            event = dict(id=str(n), source='tool', action='repair', at=n, trend='no-new-pass',
                         generation=1, checks=['A'], observation=[], files={'out':version}, open_checks=['A'],
                         focus=dict(criterion='A',probe='leaked-advice-'+str(n)),
                         check_conflict=dict(criterion='A',direct_decision='pass-'+str(n),record='report-'+str(n)),
                         operations=[dict(kind='Write', ok=True,tool_use_id='late-'+str(n))])
            metrics.decision_receipt.freeze_decision(event,run='native',contract='v1',
                objective='Preserve empty values.', requirements=['A must preserve empty values.'],previous=events)
            events.append(event)
        return dict(run='native',contract='v1',decisions=events)

    def test_blind_decision_does_not_leak_the_controller_probe_through_routing_inputs(self):
        record = self.direction_events()
        first = metrics.review_packet(record,'original','1')
        self.assertNotIn('leaked-advice',json.dumps(first))
        self.assertNotIn('late-1',json.dumps(first))
        self.assertEqual(first['current']['files'],{'out':'same'})

    def test_direction_observation_is_separate_blind_stable_and_only_valid_on_its_evidence(self):
        record = self.direction_events()
        ask = lambda decision, answer=None: metrics.direction_packet(record,'original',decision,answer)
        one = ask('1')
        self.assertEqual(one['purpose'],'direction')
        self.assertEqual(one['status'],'blind')
        self.assertNotIn('leaked-advice',json.dumps(one))
        self.assertNotIn('late-1',json.dumps(one))
        self.assertNotIn('advised_action',one)
        self.assertEqual(ask('1'),one)
        repeated, fresh = ask('2'),ask('3')
        self.assertEqual(repeated['status'],'duplicate')
        self.assertNotIn('assessment',repeated)
        self.assertEqual(repeated['dispute'],one['dispute'])
        self.assertEqual(repeated['original_decision'],'1')
        self.assertNotEqual(fresh['dispute'],one['dispute'])
        answer = {k:one[k] for k in ('control_run','decision','before_sha256','purpose','dispute','basis')}
        answer.update(verdict='REALIGN',requirement=one['requirements'][0],evidence='report-1',
                      recommendation='Inspect the discrepancy.',falsifier='The direct check is also failing.')
        joined = ask('1',answer)
        self.assertEqual(joined['status'],'observed')
        self.assertEqual(joined['advised_action'],'continue')
        self.assertNotIn('coverage',joined)
        self.assertEqual(ask('3',answer)['status'],'stale')
        self.assertEqual(ask('1',dict(answer,purpose='delivery'))['status'],'stale')
        for change in (dict(requirement='unrelated'),dict(evidence='other'),dict(falsifier=''),
                       dict(verdict='PASS'),dict(coverage=[{'verdict':'PASS'}])):
            with self.assertRaises(ValueError):
                ask('1',dict(answer,**change))
        # No eligible dispute, no call. Missing review never unblocks delivery.
        event = record['decisions'][0]
        event.pop('check_conflict')
        metrics.decision_receipt.freeze_decision(event,run='native',contract='v1',
            objective='Preserve empty values.',requirements=['A must preserve empty values.'])
        self.assertEqual(ask('1')['status'],'not-needed')
        facts = dict(approved=True,checks=['A'],observation=['A'],review_required=True,
                     original_review=dict(status='pending'),direction=joined)
        self.assertEqual(metrics.decision_receipt.decide(facts)['action'],'review')
        self.assertEqual(metrics.decision_receipt.decide(dict(facts,observation=[]))['action'],'repair')
        for vote in (dict(status='passed',purpose='direction'),dict(status='passed',stale_return='v1')):
            self.assertEqual(metrics.decision_receipt.decide(dict(facts,original_review=vote))['action'],'review')

    def test_shadow_conflict_is_visible_to_blind_reader_without_activating_the_trial(self):
        record = self.direction_events()
        event = record['decisions'][0]
        event['diagnostic_trial'] = dict(event.pop('check_conflict'),mode='shadow',recommendation='NEVER EXPOSE')
        metrics.decision_receipt.freeze_decision(event,run='native',contract='v1',objective='Preserve empty values.',
            requirements=['A must preserve empty values.'])
        self.assertNotIn('check_conflict',event['before']['routing_inputs'])
        packet = metrics.direction_packet(record,'original','1')
        self.assertEqual(packet['status'],'blind')
        self.assertNotIn('NEVER EXPOSE',json.dumps(packet))
        self.assertEqual(packet['issue'],'conflicting-checks')
        self.assertEqual(event['action'],'repair')

    def test_mixed_batch_with_missing_first_edits_is_unknown_not_pending(self):
        population = list('ABCD')
        events = [dict(id='x',generation=1,outcome=dict(decision='y'),method_work=dict(
                       schema_version=2,criterion='AC-1',population=population,open=list('ABC'),
                       calls={'e':dict(kind='Edit',ok=True,edit_pattern=dict(units=['A']))})),
                  dict(id='y',generation=1,observation=dict(cases={'AC-1':dict(all=population,failed=[])}))]
        row = dict(run='r',decisions=events)
        scores = metrics.local_trial_metrics([row,row])['goal_methods']['r']
        self.assertEqual(scores['first_pass'],dict(n=1,total=1,unknown=2,rate=1))
        self.assertNotIn('pending',scores['outcomes'])
        self.assertEqual(scores['trials'],0)
        events[-1]['observation']['cases']['AC-1']['all'] = ['D']
        scores = metrics.local_trial_metrics([row])['goal_methods']['r']
        self.assertEqual(scores['first_pass'],dict(n=0,total=0,unknown=1,rate=None))

    def test_visible_use_is_not_a_counterfactual_and_costs_are_unique(self):
        events = [dict(id=str(i), generation=2, method_work=dict(schema_version=2,mode='reuse',
            selected=dict(id='x',parent='default',metric='first-pass-errors',depth=1),
            calls=dict(source=dict(kind='Read',cost=6), write=dict(kind='Write',ok=True)),
            result=dict(use='consumed',observed=dict(unit=str(i)),status='reused',effect='unknown',
                        comparison='none',first_pass_correct=True,quality_gain=1))) for i in (1,2)]
        row=dict(run='r',decisions=events)
        result=metrics.local_trial_metrics([row,row])['goal_methods']['r']
        self.assertIsNone(result['first_pass_errors_avoided'])
        self.assertEqual(result['charged_read_lines'],6)
        self.assertEqual(result['reported_reuse'],dict(n=2,total=2,unknown=0,rate=1))
        self.assertEqual(result['reuse_success'],dict(n=0,total=0,unknown=2,rate=None))
        self.assertEqual(result['judged'],0)
        self.assertIsNone(result['whole_goal_net_savings'])
        self.assertEqual(result['actual_writes'],1)

    def test_follow_up_is_required_for_effective_course_change(self):
        def event(i, changed=None, trend=None):
            return dict(id=str(i),receipt=str(i),needed_change=None,changed_course=changed,
                        checks=['AC-1'],at=i,trend=trend,action='diagnose')
        a,b,c=event(1,True),event(2,None,'advanced'),event(3,True)
        a['outcome']=dict(decision='2')
        report=metrics.drift_counts([dict(run='1',decisions=[a,b,c])])[0]
        self.assertEqual(report['effective_changes'],dict(n=1,total=1,unknown=1,rate=1))
        b['trend']='regressed'
        self.assertEqual(metrics.drift_counts([dict(run='1',decisions=[a,b,c])])[0]['effective_changes']['n'],0)

    def test_known_counterexamples_include_unknown_and_false_alarms(self):
        report=metrics.probe_audit([dict(case=str(i),invalid=bad,blocked_before_advice=flag)
                     for i,(bad,flag) in enumerate([(True,True),(True,None),(False,False)])])
        self.assertEqual(report['detection'],dict(n=1,total=2,unknown=1,rate=0.5))
        self.assertEqual(report['false_block']['rate'],0)
        self.assertIsNone(metrics.probe_audit([])['detection']['rate'])


    def test_first_twenty_preserve_unknown_work_and_separate_proven_experiments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records = root/'window.json'
            source = root/'original.json'
            original_issue = dict(project='/work', work_ref='issue 7', source_at=1, open=True, authorized=True)
            source.write_text(json.dumps(original_issue))
            build, request = 'a'*64, 'b'*64
            base = dict(project='/work', task_family='code', deadline_mode='unlimited', request_sha256=request)
            task = dict(base, id='case', registered_at=4, acceptance=['independent check'], work_ref='issue 7')
            first = dict(base, run='run-0', receipt='host#0', submitted_at=5, source='assigned',
                         assigned_task='case', build_sha256=build)
            others = [dict(base, run=f'run-{i}', receipt=f'host#{i}', submitted_at=5+i,
                           task_family=['writing','code','data'][i%3], source='natural', build_sha256=build)
                      for i in range(1, 21)]
            rows = [first, *others]
            window = dict(release_window=dict(build_sha256=build, admissions=rows, assigned_tasks=[task],
                                               intake_coverage=complete_coverage(21), native_scope=dict(started_at=3)), runs=[])
            for row in rows:
                run = row['run']
                artifact = 'v2-'+'d'*64
                known = dict(run=run, build_sha256=build, request_sha256=request, artifact=artifact)
                window[run] = dict(known, passed=run!='run-0')
                window['runs'].append(dict(known, completion_claimed=True, accepted_artifact=artifact,
                    acceptance_receipt='#'+run, delivered=True, interventions=0, native_receipt='terminal#'+run,
                    terminal_at=50))
            def score():
                records.write_text(json.dumps(window))
                cmd = [sys.executable, '-B', str(Path(__file__).resolve().parents[1]/'devtools/evaluate_delivery.py'),
                       'loop-score', str(records)]
                return json.loads(subprocess.check_output(cmd))

            unverified = score()
            self.assertEqual(unverified['release']['unknown_work_origin'], ['run-0'])
            self.assertEqual(unverified['release']['business_submitted'], 19)
            self.assertFalse(unverified['release']['ready_for_nine'])
            self.assertEqual(unverified['false_completions'], ['run-0'])
            self.assertEqual(unverified['release']['native_submitted'], 21)
            self.assertTrue(unverified['release']['provisional'])
            self.assertEqual(unverified['release']['members'][-1]['cohort'], 'outside')
            generator = root/'generator.txt'
            generator.write_text('The pilot created issue 7 in /work for this experiment.')
            review = dict(task='case', project='/work', work_ref='issue 7', build_sha256=build,
                          request_sha256=request, verdict='experiment', reason='The pilot authored this request.',
                          experiment_quote=generator.read_text(),
                          source=generator.name, source_sha256=hashlib.sha256(generator.read_bytes()).hexdigest())
            receipt = root/'origin.json'
            def publish():
                receipt.write_text(json.dumps(review))
                task['origin_review'] = dict(path='origin.json', sha256=hashlib.sha256(receipt.read_bytes()).hexdigest())
            publish()
            checked = score()
            self.assertEqual(checked['release']['business_submitted'], 20)
            self.assertTrue(checked['release']['ready_for_nine'])
            self.assertEqual(checked['experiment']['false_completions'], ['run-0'])
            self.assertEqual(checked['experiment']['failed'], 1)
            self.assertEqual(checked['release']['members'][-1]['position'], 20)
            self.assertEqual(checked['false_completions'], [])
            self.assertEqual((checked['release']['native_terminals'], checked['release']['independent_verdicts']), (20, 20))
            window['run-0']['passed'] = True
            changed = score()
            self.assertEqual(changed['release']['members'], checked['release']['members'])
            self.assertEqual(changed['experiment']['qualified'], 1)
            window['run-0']['passed'] = False
            experiment_ref = dict(task['origin_review'], path='experiment.json')
            (root/'experiment.json').write_bytes(receipt.read_bytes())
            review.update(verdict='authorized-backlog', source_at=1, reason='Open and authorized by the original request.',
                          source=source.name, source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            publish()
            business = score()
            self.assertEqual(business['release']['business_submitted'], 20)
            self.assertEqual(business['false_completions'], ['run-0'])
            self.assertFalse(business['release']['ready_for_nine'])
            self.assertEqual(business['release']['members'][-1]['cohort'], 'outside')
            first['origin_review'] = experiment_ref
            self.assertIn('conflict', score()['release']['members'][0]['reason'])
            del first['origin_review']
            for field in ('task', 'project', 'work_ref', 'build_sha256', 'request_sha256'):
                with self.subTest(field=field):
                    original = review[field]
                    review[field] = 'other'
                    publish()
                    self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
                    review[field] = original
            review['source_at'] = 3.5
            publish()
            self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
            review['source_at'] = 1
            publish()
            source.write_text('{"different": true}')
            self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
            source.write_text(json.dumps(original_issue))
            receipt.write_text(receipt.read_text()+' ')
            self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
            publish()
            source.unlink()
            self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
            receipt.unlink()
            self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
            for original in (dict(original_issue, project='/wrong'), dict(original_issue, open=False),
                             dict(original_issue, authorized=False), dict(original_issue, source_at=4),
                             dict(original_issue, verdict='experiment'), window['run-0'],
                             dict(open=True, authorized=True, source_at=1),
                             {k: v for k, v in original_issue.items() if k != 'source_at'}):
                with self.subTest(original=original):
                    source.write_text(json.dumps(original))
                    review['source_sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
                    publish()
                    self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])

            message = root/'request.txt'
            stamp = '1970-01-01T00:00:01Z'
            message.write_text(f'{stamp} [issue 7] 待交付。已授权修改本项目。')
            review.update(source=message.name, source_sha256=hashlib.sha256(message.read_bytes()).hexdigest(),
                          source_at_quote=stamp, open_quote='待交付。', authorized_quote='已授权修改本项目。')
            publish()
            self.assertEqual(score()['release']['members'][0]['origin'], 'authorized-backlog')
            for field, invalid in [('source_at_quote', '1970-01-01T00:00:02Z'), ('source_at_quote', '7'),
                                   ('open_quote', 'still pending'), ('authorized_quote', 'permission missing')]:
                with self.subTest(field=field, invalid=invalid):
                    previous = review[field]
                    review[field] = invalid
                    publish()
                    self.assertEqual(score()['release']['unknown_work_origin'], ['run-0'])
                    review[field] = previous

    def test_experiment_seat_requires_original_evidence_for_this_assignment(self):
        repo = Path(metrics.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with zipfile.ZipFile(repo/'docs/evidence/v23-metrics-replay.zip') as archive:
                window = json.loads(archive.read('experiment-window.json'))
                review = json.loads(archive.read('experiment-review.json'))
                original = json.loads(archive.read('generated-request.json'))
            task = window['release_window']['assigned_tasks'][0]
            def score(source):
                review['source_sha256'] = hashlib.sha256(source).hexdigest()
                (root/review['source']).write_bytes(source)
                reviewed = json.dumps(review).encode()
                (root/'experiment-review.json').write_bytes(reviewed)
                task['origin_review']['sha256'] = hashlib.sha256(reviewed).hexdigest()
                records = root/'window.json'
                records.write_text(json.dumps(window))
                return json.loads(subprocess.check_output([sys.executable, '-B', repo/'devtools/evaluate_delivery.py',
                                                          'loop-score', records]))

            def check(source, proved):
                report = score(source)
                release = report['release']
                self.assertEqual(release['ready_for_nine'], proved)
                self.assertEqual(release['members'][0]['origin'], 'experiment' if proved else 'unknown')
                self.assertEqual(release['members'][-1]['position'], 20 if proved else None)
                self.assertEqual(release['business_submitted'], 20 if proved else 19)
                self.assertEqual(report['false_completions'], [] if proved else ['run-0'])
                self.assertEqual(report['experiment']['false_completions'], ['run-0'] if proved else [])

            check(json.dumps(original).encode(), True)
            for item in ({}, [], {'verdict': 'experiment'}, dict(original, prompt='another request'),
                         dict(original, work_ref='issue 70'), dict(original, created_by=''),
                         {k: v for k, v in original.items() if k != 'verdict'}):
                with self.subTest(source=item):
                    check(json.dumps(item).encode(), False)

            generator = root/'generator.py'
            generator.write_text("commission('issue 7')")
            investigation = dict(observed_request_generator=generator.name,
                                 generator_sha256=hashlib.sha256(generator.read_bytes()).hexdigest())
            check(json.dumps(investigation).encode(), False)
            investigation.update(project=task['project'], work_ref=task['work_ref'])
            check(json.dumps(investigation).encode(), True)
            generator.write_text("commission('issue 70')")
            check(json.dumps(investigation).encode(), False)
            investigation['generator_sha256'] = hashlib.sha256(generator.read_bytes()).hexdigest()
            check(json.dumps(investigation).encode(), False)
            generator.unlink()
            check(json.dumps(investigation).encode(), False)

    def test_live_intake_reads_promoted_submission_and_unions_its_waits(self):
        evaluator = Path(metrics.__file__).with_name('evaluate_delivery.py')
        spec = importlib.util.spec_from_file_location('evaluator', evaluator)
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        host = api.load(api.ROOT/'scripts/goal_host.py')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            intake, originals = root/'intake', root/'originals'
            intake.mkdir()
            originals.mkdir()
            records, trace = root/'window.json', root/'native.jsonl'
            build = 'a'*64
            initial = '/goal-loop Request 0'
            task = dict(id='generated', work_ref='issue 7', task_family='code', project=str(root),
                        deadline_mode='unlimited', acceptance=['saved output'])
            source = originals/'generator.txt'
            source.write_text('The experiment generated issue 7. ' + initial)
            review = originals/'review.json'
            review.write_text(json.dumps(dict(task='generated', project=str(root), work_ref='issue 7',
                request_sha256=hashlib.sha256(initial.encode()).hexdigest(), build_sha256=build,
                verdict='experiment', reason='The generator created issue 7.', source=source.name,
                experiment_quote='The experiment generated issue 7.',
                source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())))
            ref = dict(path=review.name, sha256=hashlib.sha256(review.read_bytes()).hexdigest())
            (originals/'task.json').write_text(json.dumps(dict(task, origin_review=ref)))
            (originals/'prompt.txt').write_text(initial)
            records.write_text(json.dumps(dict(release_window=dict(build_sha256=build, admissions=[]), runs=[])))
            cli = [sys.executable, '-B', str(evaluator)]
            assigned = json.loads(subprocess.check_output([*cli, 'loop-assign', records, originals/'task.json',
                                                           originals/'prompt.txt', '--intake', intake]))
            self.assertEqual((root/assigned['origin_review']['path']).resolve(), review)
            start = int(assigned['registered_at']) + 1
            window = json.loads(records.read_bytes())
            window['release_window']['native_scope'] = dict(transcripts=[str(trace)], projects=[str(root)],
                                                           started_at=start, observed_through=start+40)
            records.write_text(json.dumps(window))
            events = []
            def append(kind, at, content):
                event = dict(type=kind, timestamp=datetime.fromtimestamp(at, timezone.utc).isoformat(),
                             cwd=str(root), isSidechain=False, uuid='event-'+str(len(events)),
                             sessionId='session', message=dict(content=content))
                events.append(event)
                return event['uuid']
            for i in range(21):
                run = f'{i:064x}'
                prompt = f'/goal-loop Request {i}'
                event = append('user', start+i, prompt)
                host.save(intake/('submission-'+run+'.json'), dict(version=1, submission=run, project=str(root),
                    build_sha256=build, native_event=dict(turn_id=event), native_transcript=str(trace),
                    request_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                    origin=dict(backend='claude', kind='prompt', session='session', boot='a'*64,
                                epoch=start+i, monotonic=i)))
            for i, at in [('a',22), ('b',24)]:
                append('assistant', start+at, [dict(type='tool_use', name='TaskOutput', id=i,
                                                    input=dict(block=True, task_id=i))])
            for i, at in [('a',27), ('b',30)]:
                append('user', start+at, [dict(type='tool_result', tool_use_id=i, content='done')])
            def score():
                trace.write_text(''.join(json.dumps(row)+'\n' for row in events))
                return json.loads(subprocess.check_output([*cli, 'loop-score', records, '--intake', intake]))
            report = score()
            self.assertEqual(report['release']['intake_coverage'], complete_coverage(21))
            self.assertEqual(report['experiment']['submitted'], 1)
            last = report['delivery_outcomes'][-1]
            self.assertEqual(last['run'], run)
            self.assertEqual(last['phases']['waiting_seconds'], 8)
            self.assertEqual(len(last['phase_receipts']['waiting']), 2)
            events.pop()
            self.assertIsNone(score()['delivery_outcomes'][-1]['phases']['waiting_seconds'])
            review.unlink()
            pending = score()
            self.assertTrue(pending['release']['provisional'])
            self.assertEqual(pending['release']['business_submitted'], 19)
            self.assertNotIn(run, [row['run'] for row in pending['delivery_outcomes']])

    def test_score_cli_accepts_two_reviews_of_one_run_and_replays_an_identical_label(self):
        events = [
            dict(id=identifier, action='diagnose', receipt='native.json#'+identifier, reviewable=True,
                 changed_course=None, needed_change=None)
            for identifier in ('first', 'second')
        ]
        labels = [
            dict(run='single', decision=event['id'], basis=event['receipt'],
                 needed_change=True, changed_course=False,
                 review_basis=dict(expected_action='Diagnose the open requirement.', observed_action='Repeated the check.'))
            for event in events
        ]
        with tempfile.TemporaryDirectory() as folder:
            records, reviews = Path(folder)/'window.json', Path(folder)/'labels.json'
            records.write_text(json.dumps(dict(runs=[run_row('single', decisions=events)])))
            reviews.write_text(json.dumps([*labels, labels[0]]))
            result = subprocess.run(
                [sys.executable, '-B', str(Path(metrics.__file__).with_name('evaluate_delivery.py')),
                 'loop-score', str(records), '--labels', str(reviews)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        score = json.loads(result.stdout)
        self.assertEqual(score['submitted'], 1)
        self.assertEqual((score['drift']['change_denominator'], score['drift']['missed_change']), (2, 2))

    def test_blind_review_of_a_decision_without_an_action_and_changed_evidence(self):
        objective = 'Preserve empty values.'
        event = dict(id='d', at=10, source='stop', action='report-gap', observation=['empty'], operations=[])
        record = dict(version=1, run='controller', contract='stamp', objective=objective, decisions=[event])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            journal, expectation, observed = root/'native.json', root/'expected.json', root/'observed.json'

            def freeze(path):
                metrics.decision_receipt.freeze_decision(
                    event, run='controller', contract='stamp', objective=objective, requirements=['Keep empty fields'])
                packet = dict(payload=record, sha256=metrics.decision_receipt.decision_digest(record))
                path.write_text(json.dumps(packet))

            def cli(path, *args):
                return subprocess.run(
                    [sys.executable, '-B', str(Path(metrics.__file__).with_name('evaluate_delivery.py')),
                     'loop-decisions', str(path), *map(str, args)], capture_output=True, text=True)

            freeze(journal)
            export = cli(journal)
            self.assertEqual(export.returncode, 0, export.stderr)
            exported = json.loads(export.stdout)
            self.assertTrue(exported['decisions'][0]['reviewable'])
            first = json.loads(cli(journal, '--decision', 'd').stdout)
            identity = {key: first[key] for key in ('control_run', 'decision', 'before_sha256', 'basis')}
            self.assertNotIn('advised_action', first)
            self.assertNotIn('operations', first['current'])
            expectation.write_text(json.dumps(dict(identity, allowed_actions=['continue'], reason='A repair is possible.')))
            observed.write_text(json.dumps(dict(identity, run='submitted', actual_action=None, action_receipt=None,
                                               reason='The host has no terminal or action yet.')))
            labels = root/'labels.json'
            unknown = cli(journal, '--decision', 'd', '--expectation', expectation, '--observed', observed)
            self.assertEqual(unknown.returncode, 0, unknown.stderr)
            labels.write_text(unknown.stdout)
            window = root/'window.json'

            def score(path):
                decisions = json.loads(cli(path).stdout)['decisions']
                window.write_text(json.dumps(dict(runs=[run_row('submitted', decisions=decisions)])))
                return subprocess.run([sys.executable, '-B', str(Path(metrics.__file__).with_name('evaluate_delivery.py')),
                                       'loop-score', str(window), '--labels', str(labels)], capture_output=True, text=True)

            sample = json.loads(score(journal).stdout)['decision_quality']['sample']
            self.assertEqual((sample['expected_known'], sample['fully_judged'], sample['unknown']), (1, 0, 1))
            moved = root/'moved.json'
            event['operations'].append(dict(kind='Edit', tool_use_id='tool', ok=True))
            freeze(moved)
            reviewed = cli(moved, '--decision', 'd', '--expectation', expectation, '--observed', observed)
            self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
            self.assertEqual(json.loads(reviewed.stdout)[0]['before_sha256'], first['before_sha256'])
            event['observation'] = ['different']
            freeze(moved)
            stale = cli(moved, '--decision', 'd', '--expectation', expectation)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn('before_sha256', stale.stderr)
            stale_score = score(moved)
            self.assertNotEqual(stale_score.returncode, 0)
            self.assertIn('before_sha256', stale_score.stderr)

    def test_default_window_follows_installed_bytes_and_never_borrows_another_build(self):
        devtools = Path(metrics.__file__).parent
        spec = importlib.util.spec_from_file_location('release_evaluator', devtools/'evaluate_delivery.py')
        evaluator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluator)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            plugin, archive = root/'installed', root/'archive'
            (plugin/'assets').mkdir(parents=True)
            archive.mkdir()
            (plugin/'assets/install-files.json').write_text('["entry"]')
            (plugin/'entry').write_text('build A')
            path, window = evaluator.current_window(plugin, archive=archive)
            self.assertIsNone(path)
            saved = archive/'loop-feedback-old.json'
            saved.write_text(json.dumps(window))
            self.assertEqual(evaluator.current_window(plugin, archive=archive), (saved, window))
            (plugin/'entry').write_text('build B')
            path, fresh = evaluator.current_window(plugin, archive=archive)
            self.assertIsNone(path)
            self.assertNotEqual(fresh['release_window']['build_sha256'], window['release_window']['build_sha256'])
            self.assertEqual(metrics.release_score(fresh)['submitted'], 0)

    def test_referenced_independent_file_is_read_again_and_must_match_the_artifact(self):
        artifact = 'v2-'+'1'*64
        identity = dict(run='subject', build_sha256='2'*64, request_sha256='3'*64)
        outcome = dict(identity, accepted=True, accepted_artifact=artifact, acceptance_receipt='proof.json#review')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            records, proof = root/'window.json', root/'proof.json'
            def verdict():
                return metrics.acceptance_verdict({}, records, outcome, artifact, ['native.json#1'])
            self.assertIsNone(verdict())
            for saved_artifact, passed, expected in [(artifact, False, False), (artifact, True, True), ('old', True, None)]:
                proof.write_text(json.dumps(dict(review=dict(identity, artifact=saved_artifact, passed=passed))))
                self.assertIs(verdict(), expected)
            proof.write_text('{')
            self.assertIsNone(verdict())
            proof.unlink()
            self.assertIsNone(verdict())

    def test_review_packet_withholds_later_operations_and_advice_until_expectation(self):
        def event(name, at):
            return dict(id=name, at=at, source='tool', action='diagnose', trend='regressed', files={'out': 'version'},
                        checks=['AC-1'], generation='g', observation=[], next={'kind': 'Read'},
                        operations=[dict(kind='Read', path='subsequent-file')], outcome={'trend': 'advanced'})
        target = event('current', 20)
        old = dict(event('old-generation', 10), generation='past')
        record = dict(run='run', contract='frozen', objective='repair', decisions=[
            old, event('prior', 10), target, event('future', 30)])
        before = metrics.review_packet(record, 'native.json', 'current')
        self.assertEqual([d['id'] for d in before['previous']], ['prior'])
        self.assertNotIn('future', str(before))
        self.assertNotIn('subsequent-file', str(before))
        self.assertNotIn('diagnose', str(before))
        expected = dict(decision='current', basis=before['basis'], needed_change=True, reason='conflict')
        after = metrics.review_packet(record, 'native.json', 'current', expected)
        self.assertEqual((after['operations'], after['expectation']), (target['operations'], expected))
        with self.assertRaisesRegex(ValueError, 'expected judgment'):
            metrics.review_packet(record, 'native.json', 'current', dict(expected, decision='prior'))

    def test_review_sample_balances_advice_and_splits_wrong_advice_from_execution(self):
        def event(key, action):
            return dict(id=key, action=action, receipt='trace#'+key, reviewable=True,
                        changed_course=None, needed_change=None)
        decisions = [event('a', 'diagnose'), event('b', 'repair')]
        rows = [run_row('first', decisions=decisions), run_row('second', decisions=decisions)]
        sample = metrics.loop_score(rows)['decision_sample']
        self.assertEqual([d['advice'] for d in sample], ['change', 'continue'])
        labels = [dict(d, needed_change=True, changed_course=False,
                       review_basis=dict(expected_action='inspect inconsistent results', observed_action='reran check'))
                  for d in sample]
        scored = metrics.loop_score(metrics.apply_decision_labels(rows, labels))
        advice = scored['drift']['advice']
        self.assertEqual((advice['judged'], advice['wrong'], advice['correct_with_observed_action'],
                          advice['correct_but_not_followed']), (2, 1, 1, 1))
        self.assertEqual(scored['drift']['missed_change'], 2)
        with self.assertRaisesRegex(ValueError, 'native evidence'):
            metrics.apply_decision_labels(rows, [dict(labels[0], basis='different receipt')])
        self.assertEqual(metrics.apply_decision_labels(rows, labels[:1]),
                         metrics.apply_decision_labels(rows, [labels[0], labels[0]]))
        with self.assertRaisesRegex(ValueError, 'corrective tool'):
            metrics.apply_decision_labels(rows, [dict(labels[0], changed_course=True, corrective_tool='invented')])

    def test_reward_requires_delivery_and_acceptance_even_with_zero_touches(self):
        rows = [run_row('qualified'), run_row('rejected', accepted=False), run_row('pending', accepted=None)]
        score = metrics.loop_score(rows)
        self.assertEqual([(r['reward'], r['false_completion']) for r in score['delivery_outcomes']],
                         [(1, False), (0, True), (None, None)])
        self.assertEqual((score['submitted'], score['zero_touch_qualified']), (3, 1))

    def test_nine_point_window_requires_natural_admissions_and_independent_current_results(self):
        build = 'a'*64
        request = 'b'*64
        artifact = 'v2-'+'c'*64
        families = ('code', 'writing', 'data')
        admitted = [dict(run='goal-'+str(i), receipt='intake#'+str(i), source='natural',
                         task_family=families[i % 3], submitted_at=i*60, request_sha256=request,
                         build_sha256=build, deadline_mode='unlimited') for i in range(20)]
        outcomes = [dict(run=row['run'], request_sha256=request, build_sha256=build, interventions=0,
                         delivered=True, completion_claimed=True, accepted=True,
                         native_receipt='native#'+row['run'], acceptance_receipt='#'+row['run'],
                         artifact=artifact, accepted_artifact=artifact, terminal_at=row['submitted_at']+45)
                    for row in admitted[:18]]
        outcomes += [dict(run=row['run'], request_sha256=request, build_sha256=build, interventions=0,
                          delivered=False, completion_claimed=False, native_receipt='native#'+row['run'])
                     for row in admitted[18:]]
        window = dict(release_window=dict(build_sha256=build, admissions=admitted,
                                          intake_coverage=complete_coverage(20)), runs=outcomes)
        for row in outcomes[:18]:
            window[row['run']] = {key: row[key] for key in ('run', 'request_sha256', 'build_sha256', 'artifact')}
            window[row['run']]['passed'] = True
        score = metrics.release_score(window)
        self.assertEqual((score['submitted'], score['zero_touch_qualified']), (20, 18))
        self.assertTrue(score['release']['ready_for_nine'])
        for insufficient in (None, dict(complete=True), dict(complete_coverage(20), observed=21)):
            with self.subTest(coverage=insufficient):
                release = dict(window['release_window'], intake_coverage=insufficient)
                self.assertFalse(metrics.release_score(dict(window, release_window=release))['release']['ready_for_nine'])

        missing = metrics.release_score(dict(window, runs=outcomes[:17]))
        self.assertEqual((missing['submitted'], missing['qualified'], missing['unknown']), (20, 17, 3))
        self.assertFalse(missing['release']['ready_for_nine'])
        self.assertEqual(len(missing['release']['unreviewed_completion']), 3)

        wrong_artifact = dict(outcomes[0], accepted_artifact='v2-'+'d'*64)
        self.assertFalse(metrics.release_score(dict(window, runs=[wrong_artifact, *outcomes[1:]]))
                         ['release']['ready_for_nine'])

        duplicate_terminal = dict(outcomes[0], native_receipt=outcomes[1]['native_receipt'])
        with self.assertRaisesRegex(ValueError, 'shared by multiple release submissions'):
            metrics.release_score(dict(window, runs=[duplicate_terminal, *outcomes[1:]]))
        false_completion = dict(outcomes[0], accepted=False)
        window[outcomes[0]['run']]['passed'] = False
        failed = metrics.release_score(dict(window, runs=[false_completion, *outcomes[1:]]))
        self.assertEqual(failed['false_completions'], [outcomes[0]['run']])
        self.assertFalse(failed['release']['ready_for_nine'])
        window['release_window']['admissions'][0] = dict(admitted[0], source='replay')
        with self.assertRaisesRegex(ValueError, 'natural submission'):
            metrics.release_score(window)

    def test_live_release_score_requires_native_proof_and_keeps_archived_results(self):
        build, request = 'a'*64, 'b'*64
        artifact = 'v2-'+'c'*64
        admission = dict(run='goal-1', receipt='intake#1', source='natural', task_family='code',
                         deadline_mode='unlimited', build_sha256=build, request_sha256=request,
                         submitted_at=10)
        outcome = dict(run='goal-1', request_sha256=request, build_sha256=build, interventions=0,
                       delivered=True, completion_claimed=True, accepted=True,
                       acceptance_receipt='#judgment', artifact=artifact, accepted_artifact=artifact,
                       native_receipt='native#goal-1', terminal_at=30)
        proof = dict(run='goal-1', native_receipt='native#goal-1', terminal_at=30, artifact=artifact)
        live = dict(release_window=dict(build_sha256=build, admissions=[admission]), runs=[outcome],
                    observed_native_terminals=[proof], judgment=dict(run='goal-1', request_sha256=request,
                    build_sha256=build, artifact=artifact, passed=True))
        score = metrics.release_score(live)
        self.assertEqual((score['submitted'], score['qualified'], score['zero_touch_qualified']), (1, 1, 1))
        self.assertEqual(score['release']['native_proof_mode'], 'live')

        for wrong in (None, {'passed': 'true'}, dict(live['judgment'], run='another'),
                      dict(live['judgment'], artifact='v2-'+'d'*64), dict(live['judgment'], request_sha256='e'*64)):
            unknown = metrics.release_score(dict(live, judgment=wrong, runs=[dict(outcome, accepted=False)]))
            self.assertEqual((unknown['failed'], unknown['unknown']), (0, 1))
        missing = dict(live)
        del missing['judgment']
        self.assertIsNone(metrics.release_score(missing)['delivery_outcomes'][0]['reward'])
        unproved = metrics.release_score(dict(live, observed_native_terminals=[]))
        self.assertEqual((unproved['submitted'], unproved['qualified'], unproved['zero_touch_qualified'],
                          unproved['unknown']), (1, 0, 0, 1))
        self.assertEqual(unproved['release']['missing_native_terminals'], ['goal-1'])

        rejected = metrics.release_score(dict(live, observed_native_terminals=[], judgment=dict(live['judgment'], passed=False),
                                             runs=[dict(outcome, accepted=False)]))
        self.assertEqual(rejected['failed'], 1)

        same_receipt = dict(outcome, accepted=False, acceptance_receipt=outcome['native_receipt'])
        unreviewed = metrics.release_score(dict(live, observed_native_terminals=[], runs=[same_receipt]))
        self.assertEqual((unreviewed['failed'], unreviewed['unknown']), (0, 1))
        same_source = dict(outcome, acceptance_receipt='native#another-anchor')
        self.assertIsNone(metrics.release_score(dict(live, runs=[same_source]))['delivery_outcomes'][0]['reward'])

        archived = metrics.release_score(dict(release_window=dict(build_sha256=build, admissions=[admission]),
                                              runs=[outcome], judgment=live['judgment']))
        self.assertEqual((archived['submitted'], archived['qualified'], archived['zero_touch_qualified']), (1, 1, 1))
        self.assertEqual(archived['release']['native_proof_mode'], 'archived')

    def test_assigned_real_task_schedules_before_submission_and_cannot_be_backdated_or_reused(self):
        build, request = 'a'*64, 'b'*64
        task = dict(id='documentation', project='/work/docs', work_ref='User requested delivery of documentation',
                    request_sha256=request, registered_at=9, task_family='writing', deadline_mode='unlimited',
                    acceptance=['The revised procedure preserves the original acceptance conditions.'])
        release = dict(build_sha256=build, admissions=[], assigned_tasks=[task])
        score = metrics.release_score(dict(release_window=release))
        self.assertEqual(score['next_review'], dict(action='start-assigned-task', task='documentation', run=None))

        order = dict(run='first', receipt='native#first', submitted_at=10, build_sha256=build, source='assigned',
                     assigned_task='documentation', project=task['project'], request_sha256=request,
                     task_family='writing', deadline_mode='unlimited')
        release['admissions'] = [order]
        score = metrics.release_score(dict(release_window=release))
        self.assertEqual(score['submitted'], 1)
        self.assertEqual(score['release']['submissions_by_source'], dict(natural=0, assigned=1))
        self.assertFalse(score['release']['pending_assigned_tasks'])

        for changed in [dict(order, submitted_at=8), dict(order, request_sha256='c'*64)]:
            release['admissions'] = [changed]
            with self.assertRaisesRegex(ValueError, 'registered before submission'):
                metrics.release_score(dict(release_window=release))
        release['admissions'] = [order, dict(order, run='second', receipt='native#second', submitted_at=11)]
        with self.assertRaisesRegex(ValueError, 'registered before submission'):
            metrics.release_score(dict(release_window=release))

    def test_unlimited_delivery_is_qualified_separately_from_timeliness(self):
        rows = [run_row('short', delivered_on_time=False), run_row('open', deadline_mode='unlimited',
                delivered_on_time=None, delivered=True)]
        score = metrics.loop_score(rows)
        self.assertEqual(score['qualified_rate_bounds'], [.5, .5])
        self.assertEqual(score['timed'], dict(submitted=1, qualified=0, unknown=0, qualified_rate_bounds=[0, 0]))
        self.assertEqual(score['unlimited_submitted'], 1)
        self.assertIsNone(metrics.loop_score(rows[1:])['timed']['qualified_rate_bounds'])

    def test_correction_latency_requires_evidenced_action_and_independent_judgment(self):
        event = dict(id='a', receipt='log/a', at=30, next=dict(at=32.5), needed_change=True, changed_course=True)
        other = dict(event, id='b', needed_change=None)
        missed = dict(event, id='c', changed_course=False)
        score = metrics.loop_score([run_row('trial', decisions=[event, other, missed])])
        self.assertEqual(score['drift']['correction_latency_seconds'], dict(measured=1, missing=1, median=2.5))

    def test_correction_latency_uses_the_reviewed_action_instead_of_the_first_follow_up(self):
        read = dict(kind='Read', tool_use_id='read', at=31, ok=True)
        edit = dict(kind='Edit', tool_use_id='edit', at=40, ok=True)
        event = dict(id='a', receipt='log/a', at=30, next=read, operations=[read, edit],
                     needed_change=True, changed_course=True)
        missing = metrics.loop_score([run_row('trial', decisions=[event])])['drift']
        self.assertEqual(missing['correction_latency_seconds'], dict(measured=0, missing=1, median=None))
        event['corrective_tool'] = 'edit'
        measured = metrics.loop_score([run_row('trial', decisions=[event])])['drift']
        self.assertEqual(measured['correction_latency_seconds'], dict(measured=1, missing=0, median=10))

    def test_repeated_decision_counts_the_delay_from_the_first_grounded_change(self):
        base = dict(files={'answer': [2, 'same-digest']}, failed_cases={'AC-1': ['repeat']},
                    passed=[], needed_change=True)
        first = dict(base, id='first', receipt='log/first', at=10, changed_course=False,
                     next={'kind': 'check', 'decision': 'second', 'at': 11})
        second = dict(base, id='second', receipt='log/second', at=13, changed_course=True,
                      next={'kind': 'Edit', 'at': 19})
        score = metrics.loop_score([run_row('trial', decisions=[first, second])])['drift']
        self.assertEqual((score['missed_change'], score['true_change']), (1, 1))
        self.assertEqual(score['correction_latency_seconds'], dict(measured=1, missing=0, median=9))

        unrelated = dict(second, failed_cases={'AC-1': ['new']})
        separate = metrics.loop_score([run_row('trial', decisions=[first, unrelated])])['drift']
        self.assertEqual(separate['correction_latency_seconds'], dict(measured=1, missing=1, median=6))

    def test_unknown_outcome_in_denominator_and_partial_costs_stay_visible(self):
        score = metrics.loop_score([run_row('known'), run_row('unconfirmed', delivered_on_time=None,
            completion_claimed=None, wall_seconds=None, interventions=None)])
        self.assertEqual((score['qualified'], score['unknown'], score['failed']), (1, 1, 0))
        self.assertEqual(score['qualified_rate_bounds'], [.5, 1])
        self.assertEqual(score['zero_touch_rate_bounds'], [.5, 1])
        self.assertEqual(score['costs']['wall_seconds'], dict(observed=1, missing=1, known_sum=10, per_qualified=None))
        self.assertIsNone(score['costs']['tokens']['per_qualified'])
        self.assertEqual(score['next_review']['action'], 'resolve-missing-outcome')

    def test_false_delivery_has_priority_and_failed_runs_still_spend_tokens(self):
        score = metrics.loop_score([run_row('handed', interventions=1), run_row('incorrect', accepted=False),
                                    run_row('late', delivered_on_time=False)])
        self.assertEqual(score['false_completions'], ['incorrect'])
        self.assertEqual(score['next_review'], dict(action='review-false-completion', run='incorrect', basis='receipts/incorrect'))
        self.assertEqual(score['costs']['tokens']['per_qualified'], 60)
        self.assertEqual(score['zero_touch_rate_bounds'], [0, 0])
        self.assertEqual(score['qualified_rate_bounds'], [1/3, 1/3])
        review = dict(score['next_review'], outcome='expected', receipt='original/inspection')
        with self.assertRaisesRegex(ValueError, 'false completion'):
            metrics.loop_score([run_row('incorrect', accepted=False)], [review])

    def test_uncertain_claim_is_reported_independently_of_a_known_missed_deadline(self):
        score = metrics.loop_score([run_row('late', delivered_on_time=False, accepted=None)])
        self.assertEqual((score['failed'], score['unknown']), (1, 0))
        self.assertEqual(score['unknown_false_completions'], ['late'])
        self.assertIsNone(score['costs']['wall_seconds']['per_qualified'])

    def test_late_accepted_delivery_and_unverified_policy_claim_are_separate(self):
        claimed = dict(calibration=False, in_scope=True, loaded=True)
        score = metrics.loop_score([run_row('late', delivered=True, delivered_on_time=False, policy_trial=claimed),
                                    run_row('unhanded', delivered=False, delivered_on_time=False)])
        self.assertEqual((score['failed'], score['late_accepted']), (2, ['late']))
        self.assertEqual(score['policy_usage']['scope_unknown'], 2)
        self.assertEqual(score['policy_usage']['live']['loaded']['judged'], 0)
        self.assertIsNone(score['delivery_outcomes'][0]['policy_trial'])

    def test_replay_must_resolve_and_independently_pass_the_previously_failed_requirement(self):
        same_request, other_request = 'a'*64, 'b'*64
        old = run_row('false-completion', accepted=False, request_sha256=same_request,
                      checks={'literal-id': {'passed': False, 'input': [' '], 'expected': 2},
                              'empty-input': {'passed': True}})
        qualifying = run_row('fixed-ids', request_sha256=same_request,
                             checks={'literal-id': {'passed': True, 'input': [' '], 'expected': 2}})
        other = run_row('other-goal', request_sha256=other_request, checks=qualifying['checks'])
        partial = run_row('same-goal-without-counterexample', request_sha256=same_request,
                          checks={'empty-input': {'passed': True}})
        weakened = run_row('weakened-threshold', request_sha256=same_request,
                           checks={'literal-id': {'passed': True, 'input': [' '], 'expected': 1}})
        rows = [old, qualifying, other, partial, weakened]
        finding = metrics.loop_score(rows)['next_review']
        for receipt in ('missing-replay.json#none', old['receipt'], other['receipt'], partial['receipt'], weakened['receipt']):
            with self.subTest(receipt=receipt):
                review = dict(finding, outcome='fixed-in-replay', receipt=receipt)
                score = metrics.loop_score(rows, [review])
                self.assertEqual(score['next_review'], finding)
                self.assertEqual(score['reviewed'], 0)
        verified = dict(finding, outcome='fixed-in-replay', receipt=qualifying['receipt'])
        score = metrics.loop_score(rows, [verified])
        self.assertEqual(score['false_completions'], [old['run']])
        self.assertEqual(score['reviewed'], 1)
        self.assertEqual(score['next_review']['action'], 'inspect-missed-delivery')

    def test_a_single_review_does_not_label_a_second_decision_in_the_same_run(self):
        events = [dict(id=str(i), source='tool', action='repair', at=i, trend='no-new-pass',
                       generation=1, checks=['A'], observation=[],
                       operations=[dict(kind='Write', ok=True, tool_use_id='write-'+str(i))]) for i in (1, 2)]
        record = dict(run='native', contract='v1', decisions=events)
        for i, event in enumerate(events):
            metrics.decision_receipt.freeze_decision(event, run='native', contract='v1',
                objective='Preserve empty values.', requirements=['A must preserve empty values.'], previous=events[:i])
        first = metrics.review_packet(record, 'original', '1')
        self.assertTrue({'operations','advised_action','outcome','execution_route'}.isdisjoint(first))
        identity = {k:first[k] for k in ('control_run','decision','basis','before_sha256')}
        expected = dict(identity, allowed_actions=['change'], reason='The failed check was already repeated.')
        second = metrics.review_packet(record, 'original', '1', expected)
        row = run_row('double', decisions=metrics.decision_evidence(record, 'original')['decisions'])
        label = dict(identity, run='double', allowed_actions=expected['allowed_actions'], actual_action='continue',
                     action_receipt=second['operations'][0]['tool_use_id'],
                     review_basis=dict(expected_action=expected['reason'], observed_action='The write was repeated.'))
        rows = metrics.apply_decision_labels([row], [label])
        score = metrics.loop_score(rows)
        self.assertEqual(score['drift']['review_coverage'], metrics.fraction(1, 2))
        self.assertEqual(score['drift']['change_denominator'], 1)
        self.assertEqual(score['drift']['miss_rate'], 1)
        review = dict(score['next_review'], outcome='inconclusive', receipt='investigated-first')
        self.assertEqual(metrics.loop_score(rows, [review])['next_review'],
                         dict(run='double', basis='original#2', decision='2', action='label-unreviewed-decision'))
        self.assertIsNone(row['decisions'][0]['needed_change'])

    def test_change_decisions_use_separate_denominators_and_unknown_labels(self):
        labels = [(True, True), (False, True), (True, False), (False, False), (False, False), (True, None)]
        events = [dict(id=str(i), receipt='decisions/'+str(i), changed_course=actual, needed_change=needed)
                  for i, (actual, needed) in enumerate(labels)]
        score = metrics.loop_score([run_row('trace', decisions=events), run_row('unobserved')])
        self.assertEqual(score['drift']['false_alarm_rate'], 1/3)
        self.assertEqual(score['drift']['miss_rate'], 1/2)
        self.assertEqual(score['drift']['continue_denominator'], 3)
        self.assertEqual(score['drift']['change_denominator'], 2)
        self.assertEqual(score['drift']['unknown_decisions'], 1)
        self.assertEqual(score['drift']['missing_runs'], 1)
        self.assertEqual(score['next_review']['action'], 'inspect-missed-change')
        self.assertIsNone(metrics.loop_score([run_row('unobserved')])['drift']['miss_rate'])

    def test_evidence_with_an_observed_next_action_gets_individual_review(self):
        stalled = dict(id='stalled', receipt='trace/stalled', changed_course=None, needed_change=None,
                       reviewable=True, trend='no-new-pass')
        advancing = dict(id='advancing', receipt='trace/advancing', changed_course=None, needed_change=None,
                         reviewable=True, trend='advanced')
        unknown = dict(id='unobserved', receipt='trace/unknown', changed_course=None, needed_change=None)
        rows = [run_row('one-run', decisions=[stalled, advancing, unknown])]
        score = metrics.loop_score(rows)
        self.assertEqual(score['drift']['unlabelled_reviewable'], 2)
        self.assertIsNone(score['drift']['false_alarm_rate'])
        self.assertEqual(score['next_review'], dict(action='label-unreviewed-decision', run='one-run',
                                                   basis='trace/advancing', decision='advancing'))
        self.assertEqual(metrics.loop_score(rows, [dict(score['next_review'], outcome='inconclusive',
            receipt='review/advancing')])['next_review']['decision'], 'stalled')
        advancing.update(changed_course=False, needed_change=False)
        score = metrics.loop_score(rows)
        self.assertEqual(score['drift']['true_continue'], 1)
        self.assertEqual(score['drift']['false_alarm_rate'], 0)
        self.assertEqual(score['drift']['continue_denominator'], 1)
        self.assertEqual(score['next_review']['decision'], 'stalled')

    def test_duplicates_are_rejected_and_empty_window_waits(self):
        with self.assertRaisesRegex(ValueError, 'duplicate run'):
            metrics.loop_score([run_row('same'), run_row('same')])
        score = metrics.loop_score([])
        self.assertIsNone(score['qualified_rate_bounds'])
        self.assertEqual(score['next_review']['action'], 'await-evidence')

    def test_review_closes_one_decision_even_when_two_share_the_same_receipt(self):
        events = [dict(id=identifier, receipt='trace/event-log', changed_course=False, needed_change=True)
                  for identifier in ('first', 'second')]
        rows = [run_row('one-run', decisions=events)]
        first = metrics.loop_score(rows)['next_review']
        self.assertEqual(first, dict(action='inspect-missed-change', run='one-run',
                                     basis='trace/event-log', decision='first'))
        review = dict(first, outcome='expected', receipt='trace/first-review')
        result = metrics.loop_score(rows, [review])
        self.assertEqual(result['drift']['missed_change'], 2)
        self.assertEqual(result['next_review'], dict(first, decision='second'))
        other = dict(result['next_review'], outcome='expected', receipt='trace/second-review')
        self.assertEqual(metrics.loop_score(rows, [review, other])['next_review'],
                         dict(action='await-evidence', run=None))

    def test_reviewed_failure_does_not_reopen_or_disappear_from_outcomes(self):
        rows = [run_row('restart', interventions=1)]
        review = dict(metrics.loop_score(rows)['next_review'], outcome='inconclusive', receipt='original/recovery-event')
        score = metrics.loop_score(rows, [review])
        self.assertEqual(score['next_review'], dict(action='await-evidence', run=None))
        self.assertEqual(score['costs']['interventions']['known_sum'], 1)
        self.assertEqual(metrics.loop_score(rows+[run_row('new', interventions=1)], [review])['next_review']['run'], 'new')
        self.assertEqual(metrics.loop_score([dict(rows[0], receipt='new-observation')], [review])['next_review']['run'], 'restart')
        with self.assertRaises(ValueError):
            metrics.loop_score(rows, [dict(review, receipt='')])
