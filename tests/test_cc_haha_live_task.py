import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'devtools'))
import cc_haha_live_task as live
import release_evidence as evidence


class DesktopTask(unittest.TestCase):
    def test_ephemeral_provider_cleanup_includes_migration_copies_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve()
            folder = out/'home/.claude/cc-haha'
            folder.mkdir(parents=True)
            protected = ['providers.json.bak', 'providers.json.bak-before-migration-personal',
                         'other.json.bak-before-migration-1234567890123-abcdef']
            for name in protected + ['providers.json', 'settings.json',
                                     'providers.json.bak-before-migration-1797307023275-c75894',
                                     'settings.json.bak-before-migration-1797307023275-123abc']:
                (folder/name).write_text('fixture')
            live.remove_private_provider(out)
            live.remove_private_provider(out)
            self.assertEqual(sorted(f.name for f in folder.iterdir()), sorted(protected))

    def test_provider_cleanup_rejects_redirected_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve()
            private = out/'elsewhere/.claude/cc-haha'
            private.mkdir(parents=True)
            untouched = private/'providers.json.bak-before-migration-1797307023275-c75894'
            untouched.write_text('preserved')
            (out/'home').symlink_to(out/'elsewhere', target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'redirected'):
                live.remove_private_provider(out)
            self.assertEqual(untouched.read_text(), 'preserved')

    def test_explicit_provider_is_checked_even_when_a_model_is_unique(self):
        one = dict(name='First',id='one',models={'main':'shared'})
        two = dict(name='Second',id='two',models={'main':'shared'})
        with self.assertRaisesRegex(ValueError,'found 0'):
            live.selected_provider(dict(providers=[two]),'shared','First')
        with self.assertRaisesRegex(ValueError,'found 2'):
            live.selected_provider(dict(providers=[one,two]),'shared')
        self.assertEqual(live.selected_provider(dict(providers=[one,two]),'shared','second'),two)

    def test_review_role_requires_actual_dispatch_and_matching_response(self):
        retired = dict(phase='cancelled', outcome='cancelled', cancellation_basis='review-never-dispatched',
                       receipts=[], ready=None, agent_id=None, call_id=None)
        returned = dict(phase='returned', ready=True, agent_id='a', call_id='c')
        def check(rows, models=None):
            return live.review_roles_verified(rows, models or {'agent-a.jsonl':['review']}, 'review','main')
        self.assertTrue(check([retired, returned]))
        self.assertFalse(check([retired]))
        self.assertFalse(check([returned,dict(retired,call_id='started')]))
        self.assertFalse(check([returned,dict(retired,cancellation_basis=None)]))
        self.assertFalse(check([returned],{'agent-a.jsonl':['main']}))
        self.assertFalse(check([returned],{'agent-a.jsonl':['review'],'agent-b.jsonl':['review']}))

    def test_pin_review_roles_without_mutating_profile(self):
        original = dict(id="provider", models={"main": "other", "haiku": "flash", "custom": "other"})
        isolated = live.isolated_provider(original, "flash")
        self.assertEqual(isolated["id"], original["id"])
        self.assertEqual(set(isolated["models"]), {"main", "haiku", "sonnet", "opus", "fable", "custom"})
        self.assertEqual(set(isolated["models"].values()), {"flash"})
        self.assertEqual(original["models"], {"main": "other", "haiku": "flash", "custom": "other"})

    def test_final_check_latency_excludes_discarded_revisions_and_duplicate_checks(self):
        def check(at, files, passed, source='tool'):
            return dict(id=str(at), at=at, files=files, source=source, selection='all', code=0 if passed else 1,
                        checks=['AC-1'], observation={'passed':['AC-1'] if passed else []})
        rows = [check(1,'final',True), check(2,'draft',False), check(4,'final',True),
                check(5,'final',False), check(6,'final',True,'stop'), check(8,'final',True), check(9,'final',True)]
        measure = lambda rows: live.final_check_to_gate(rows, 'files', 'final', ['AC-1'], 13)
        self.assertEqual(measure(rows), dict(decision='8', checked_at=8, gate_at=13, seconds=5))
        self.assertIsNone(measure(rows[:4]))
        self.assertIsNone(measure(rows[:5]))
        self.assertEqual(measure([*reversed(rows), dict(rows[-1], at=7, evidence={'AC-1':'cached'})]),
                         measure(rows))
        self.assertIsNone(measure([dict(rows[-1], evidence={'AC-1':'cached'})]))

    def test_ordinary_close_requires_exact_run_contract_and_live_version(self):
        context = live.ev.load(ROOT/'scripts/goal_context.py')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root/'.goal'
            (state/context.VERIFICATION_FEEDBACK).parent.mkdir(parents=True)
            goal = '- AC-1 | usable | check: `true` | expected: exit=0\n'
            (state/'goal.md').write_text(goal)
            row = dict(source='tool', iteration=1, artifact='final', checks=['AC-1'], id='a',
                       at=5, observation=dict(passed=['AC-1']))
            receipt = dict(source='ordinary-verify', version=2, run='a'*32, observations=[row],
                           contract=context.store._hash(goal.encode()))
            receipt.update(sha256=context.store._hash(context.store._encode(receipt)))
            (state/context.VERIFICATION_FEEDBACK).write_text(json.dumps(receipt))
            end = dict(artifact='final', gate_at=12)
            self.assertEqual(live.ordinary_close(root, context, receipt['run'], end)['seconds'], 7)
            self.assertIsNone(live.ordinary_close(root, context, 'b'*32, end))
            self.assertIsNone(live.ordinary_close(root, context, receipt['run'], dict(end, artifact='other')))
            (state/'goal.md').write_text(goal+'changed')
            self.assertIsNone(live.ordinary_close(root, context, receipt['run'], end))

    def test_review_to_edit_waits_for_success_in_a_requested_file(self):
        attempts = [
            dict(id='r', call_id='review', review={'contract':'c', 'artifact':'original'},
                 review_result={'coverage': [{'requirement':'deliver', 'verdict':'FAIL'}]}),
            dict(id='p', call_id='passed', review={'contract':'c', 'artifact':'fixed'},
                 review_result={'coverage': [{'requirement':'deliver', 'verdict':'PASS'}]})]
        def result(call, error=False):
            return dict(type='tool_result', tool_use_id=call, is_error=error)
        def call(key, target):
            return dict(type='tool_use', id=key, name='Edit', input={'file_path': target})
        blocks = [result('review'), call('plan', '.goal/work-plan.md'), result('plan'),
                  call('denied', 'output'), result('denied', True), call('ok', 'output'), result('ok'), result('passed')]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            transcript = root/'native.jsonl'
            rows = [dict(timestamp=t, type='assistant' if b['type']=='tool_use' else 'user',
                         message={'content':[b]}) for t,b in enumerate(blocks)]
            for count, expected in [(5, (None, None)), (8, (3, 6))]:
                transcript.write_text(''.join(json.dumps(row)+'\n' for row in rows[:count]))
                interval, = live.review_repair_intervals(transcript, attempts, root, ['output'], float)
                self.assertEqual((interval['calls_to_edit'], interval['seconds_to_edit']), expected)
                self.assertEqual(interval['seconds_to_passing_review'], 7 if count == 8 else None)

    def test_display_filter_needs_the_full_original_gate_receipt(self):
        project = '/project'
        package = Path('/package').resolve()
        command = f"python3 -I {package}/scripts/goal_context.py submit {project} {'a'*64} deliver --review-note 'reviewed'"
        for suffix in ('', ' 2>&1 | head -40', ' 2>&1 | tail -20'):
            self.assertEqual(evidence.submit_package(command+suffix, project), package)
        for suffix in (' 2>&1 | head -40 other-file', ' 2>&1 | head -40 | cat', ' && echo GO'):
            self.assertIsNone(evidence.submit_package(command+suffix, project))
        digest = 'v2-'+'b'*64
        go = 'GATE: GO digest='+digest
        checks = {name: dict(command=['bash',str(package/'scripts'/f'goal_{name}.sh'),*opts,'--project',project],
                             result=0, stdout=go if name=='gate' else '')
                  for name,opts in [('audit',[]),('gate',['--check'])]}
        receipt = dict(version=1, project=project, completion_verified=True, unresolved=[], head='c'*64, checks=checks)
        self.assertEqual(evidence.gate_receipt(go+'\n'+json.dumps(receipt), project, package), (digest,receipt['head']))
        native = go+'\n'+json.dumps(receipt)+'\nShell cwd was reset to '+project
        self.assertEqual(evidence.gate_receipt(native, project, package), (digest,receipt['head']))
        with self.assertRaises(ValueError):
            evidence.gate_receipt(native+'-different', project, package)
        self.assertIsNone(evidence.gate_receipt(json.dumps(receipt), project, package))
        with self.assertRaises(ValueError):
            evidence.gate_receipt(go, project, package)

    def test_single_native_cd_binds_relative_script_and_target_to_the_actual_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            project = str(parent/'project')
            cmd = f"cd {parent} && python3 -I package/scripts/goal_context.py submit project {'a'*64} deliver --review-note checked 2>&1 | tail -30"
            self.assertEqual(evidence.submit_package(cmd, project), parent/'package')
            self.assertIsNone(evidence.submit_package(cmd, str(parent/'other')))
            self.assertIsNone(evidence.submit_package(cmd.replace('&&', '||'), project))
            self.assertIsNone(evidence.submit_package(cmd+' && pwd', project))

    def test_ordinary_permissions_fix_the_project_and_action(self):
        project = Path('/private/tmp/field/project')
        rules = live.ordinary_permissions(Path('/isolated/plugin'), project)
        self.assertIn('Bash(python3 -I /isolated/plugin/scripts/goal_context.py '
                      'submit /private/tmp/field/project * stamp)', rules)
        self.assertIn('Bash(python3 -I /isolated/plugin/scripts/goal_context.py '
                      'run /private/tmp/field/project * stamp --auto)', rules)
        self.assertIn('Bash(python3 -I /isolated/plugin/scripts/goal_host.py '
                      'ready /private/tmp/field/project *)', rules)
        self.assertTrue(all(str(project) in rule for rule in rules if rule.startswith('Bash(')))
        self.assertNotIn('Bash(*)', rules)
        status = live.status_permissions(Path('/isolated/plugin'), project)
        self.assertIn('Bash(python3 -I /isolated/plugin/scripts/goal_commands.py status --project '
                      '/private/tmp/field/project)', status)
        self.assertTrue(all(rule.endswith(' status --project '+str(project)+')') and '*' not in rule for rule in status))

    def test_ordinary_unsealed_files_and_unanswered_permission_are_separate_outcomes(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            project = out/'project'
            project.mkdir()
            (project/'answer.txt').write_text('finished')
            (out/'intake').mkdir()
            (out/'grade.py').write_text('from pathlib import Path\nimport sys\n'
                                        'assert (Path(sys.argv[1])/"answer.txt").read_text() == "finished"\n')
            (out/'authorization.json').write_text('{}')
            prompt = '/goal-loop-host:goal-loop deliver the answer'
            sha = live.hashlib.sha256(prompt.encode()).hexdigest()
            freeze = dict(entry_mode='ordinary', model='model', build='b'*64, installed=str(ROOT),
                          package=str(ROOT), files=['answer.txt'], prompt_sha256=sha, protected={},
                          grader=live.ev.sha(out/'grade.py'), authorization=live.ev.sha(out/'authorization.json'))
            live.ev.save(out/'freeze.json', freeze)
            pending = dict(at=12, direction='received', event=dict(type='permission_request', requestId='one', toolName='Bash'))
            (out/'native-ws.jsonl').write_text(json.dumps(dict(at=10,direction='sent',event=dict(type='user_message',content=prompt)))
                                               +'\n'+json.dumps(pending)+'\n')
            live.ev.save(out/'pending-request.json', pending)
            with patch.object(live, 'fingerprint', return_value=freeze['build']):
                result = live.collect(out, 'session')
            self.assertTrue(result['independent_pass'])
            self.assertIsNone(result['original_gate'])
            self.assertFalse(result['graded_delivery_bytes'])
            self.assertFalse(result['qualified'])
            self.assertEqual((result['state'], result['permission_requests'], result['extra_interventions']),
                             ('needs-intervention', 1, 0))
            (out/'interventions.jsonl').write_text('{"type":"permission_response","requestId":"one","allowed":true}\n')
            with patch.object(live, 'fingerprint', return_value=freeze['build']):
                resumed = live.collect(out, 'session')
            self.assertEqual((resumed['state'], resumed['pending_permissions'], resumed['extra_interventions']),
                             ('ended-without-verified-delivery', [], 1))
            with (out/'native-ws.jsonl').open('a') as stream:
                for at, event in [(13, dict(type='error', message='API Error: 429')),
                                  (14, dict(type='message_complete'))]:
                    stream.write(json.dumps(dict(at=at, direction='received', event=event))+'\n')
            turn = dict(session='session', taskSent=True, sawTerminal=True, reason='native-error-complete')
            self.assertFalse(live.failed_native_turn(dict(turn, session='other'), 'session'))
            self.assertFalse(live.failed_native_turn(dict(turn, sawTerminal=False), 'session'))
            self.assertFalse(live.failed_native_turn(dict(turn, reason='native-message-complete'), 'session'))
            live.ev.save(out/'native-turn.json', turn)
            with patch.object(live, 'fingerprint', return_value=freeze['build']):
                failed = live.collect(out, 'session')
            self.assertEqual(failed['state'], 'native-error')
            self.assertEqual(failed['failure_kind'], 'transient')
            self.assertTrue(failed['independent_pass'])
            self.assertFalse(failed['qualified'])
            self.assertIsNone(failed['native_answer_at'])
            self.assertEqual(failed['native_message_complete_at'], 14)
            path = out/'native-ws.jsonl'
            path.write_text(path.read_text().replace('API Error: 429', 'API Error: 429 已达到 Token Plan 用量上限。 (2056)'))
            with patch.object(live, 'fingerprint', return_value=freeze['build']):
                self.assertEqual(live.collect(out, 'session')['failure_kind'], 'quota')

    def test_only_native_errors_classify_resource_exhaustion(self):
        message = 'API Error: 429 已达到 Token Plan 用量上限。 (2056)'
        for kind in ('content_delta', 'api_retry', 'user_message', 'tool_result'):
            self.assertEqual(live.native_failure([dict(type=kind, message=message)]), 'unknown')
        self.assertEqual(live.native_failure([dict(type='error', message='API Error: 503')]), 'transient')
        self.assertEqual(live.native_failure([dict(type='error', code='insufficient_quota')]), 'quota')
        self.assertEqual(live.native_failure([dict(type='error', message='model_not_found')]), 'unsupported')
        self.assertEqual(live.native_failure([dict(type='error', message='unexpected', id='429')]), 'unknown')

    @unittest.skipUnless(shutil.which('bun'), 'desktop wire driver requires Bun')
    def test_live_operator_answers_on_original_socket_once_per_request(self):
        # Explicit decisions go to an isolated fake peer, with no model or host tools.
        server = """
import {writeFileSync} from 'node:fs'
const out = process.argv[2]
const request = id => ({type:'permission_request',requestId:id,toolUseId:'tool-'+id,toolName:'Bash'})
const peer = Bun.serve({hostname:'127.0.0.1',port:0,fetch(req,s){if(s.upgrade(req))return;return new Response('',{status:400})},
websocket:{open(ws){ws.send(JSON.stringify({type:'connected',sessionId:'fixture'}))},
message(ws,data){const m=JSON.parse(String(data));const send=x=>ws.send(JSON.stringify(x))
if(m.type==='set_runtime_config')send({type:'runtime_config_applied',providerId:'p',modelId:'M'})
if(m.type==='user_message')send(request('first'))
if(m.type==='permission_response' && m.requestId==='first' && m.allowed===true){
  send({type:'tool_result',toolUseId:'tool-first'});send(request('first'));send(request('second'))
}
if(m.type==='permission_response' && m.requestId==='second' && m.allowed===false)send({type:'message_complete'})
}}})
writeFileSync(out+'/port',String(peer.port))
"""
        def wait_for(predicate):
            until = time.monotonic()+8
            while time.monotonic() < until:
                if predicate():
                    return
                time.sleep(.025)
            self.fail('the isolated wire peer did not reach the expected state')

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            (out/'operator-replies').mkdir()
            live.ev.save(out/'freeze.json', dict(entry_mode='ordinary', await_permissions=True))
            live.ev.save(out/'session.json', dict(session='fixture'))
            live.ev.save(out/'turn-request.json', dict(prompt='task', model='M', provider='p', permissions='native',
                                                        awaitPermissions=True))
            (out/'peer.ts').write_text(server)
            with subprocess.Popen(['bun',out/'peer.ts',out]) as peer:
                try:
                    wait_for(lambda: (out/'port').exists())
                    port = (out/'port').read_text()
                    with subprocess.Popen(['bun',ROOT/'devtools/rsi_desktop_turn.ts','ws://127.0.0.1:'+port,
                                           'fixture',out,'unlimited']) as driver:
                        try:
                            def counts():
                                return live.interaction(live.journal(out/'native-ws.jsonl'),out)
                            wait_for(lambda: counts()['permission_requests']==1)
                            with self.assertRaises(ValueError):
                                live.queue_permission(out, 'wrong-session', 'first', 'grant')
                            with self.assertRaises(ValueError):
                                live.queue_permission(out, 'fixture', 'unknown', 'grant')
                            self.assertEqual(counts()['extra_interventions'], 0)
                            live.queue_permission(out, 'fixture', 'first', 'grant')
                            with self.assertRaises(ValueError):
                                live.queue_permission(out, 'fixture', 'first', 'deny')
                            wait_for(lambda: counts()['permission_requests']==2)
                            self.assertEqual(counts()['pending_permissions'], [dict(id='second',tool='Bash')])
                            live.queue_permission(out, 'fixture', 'second', 'deny')
                            self.assertEqual(driver.wait(timeout=8), 0)
                            self.assertEqual((counts()['extra_interventions'],counts()['pending_permissions']), (2,[]))
                            replies = live.journal(out/'interventions.jsonl')
                            self.assertEqual([(r['requestId'],r['allowed']) for r in replies], [('first',True),('second',False)])
                        finally:
                            if driver.poll() is None:
                                driver.terminate()
                finally:
                    peer.terminate()

    def test_after_pass_counts_unique_calls_only_inside_native_settlement(self):
        def message(at, kind, call, **data):
            return dict(at=at, direction='received', event=dict(type=kind, toolUseId=call, **data))

        def bash(at, call, command):
            return message(at, 'tool_use_complete', call, toolName='Bash', input=dict(command=command))

        def reply(at, call, content, failed=False):
            return message(at, 'tool_result', call, content=content, isError=failed)

        observe = 'python observe project all'
        passed = 'GATE: VERIFY-OK checked=1'
        rows = [bash(1, 'partial', 'python observe project 1'), reply(2, 'partial', passed),
                bash(3, 'pending', observe), reply(4, 'pending', passed+' pending=1'),
                bash(5, 'pass', 'cd project && '+observe), reply(6, 'pass', passed),
                reply(6, 'denied-before-dispatch', '', True),
                bash(7, 'late', 'status'), bash(7, 'late', 'status'), reply(8, 'late', '', True),
                bash(10, 'outside', 'status')]
        native = live.ev.load(ROOT/'scripts/goal_delivery.py')
        measure = lambda rows: live.after_registered_pass(rows, 9, {'pass', 'pending'}, native.report_pass)
        self.assertIsNone(measure(rows[:4]))
        self.assertEqual(measure(rows), dict(at=6, tool_use_id='pass', later_tools=1,
                                            later_tool_errors=1, later_results_without_call=1,
                                            later_errors_without_call=1, seconds_to_terminal=3))

    def test_intervention_count_keeps_external_replies_and_pending_requests_separate(self):
        events = [
            dict(direction='sent', event=dict(type='user_message')),
            dict(direction='received', event=dict(type='permission_request', requestId='one', toolName='Bash')),
            dict(direction='received', event=dict(type='permission_request', requestId='two', toolName='Edit')),
            dict(direction='received', event=dict(type='permission_request', requestId='child', toolName='Read',
                                                  toolUseId='reader')),
            dict(direction='received', event=dict(type='tool_result', toolUseId='review-ticket/reader')),
            dict(direction='sent', event=dict(type='permission_response', requestId='one')),
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'interventions.jsonl').write_text(
                '{"type":"permission_response","requestId":"one"}\n{"type":"user_message"}\n')
            counts = live.interaction(events, root)
        self.assertEqual(counts['extra_interventions'], 2)
        self.assertEqual(counts['pending_permissions'], [dict(id='two', tool='Edit')])

    @unittest.skipUnless(shutil.which('bun'), 'desktop wire driver requires Bun')
    def test_native_submission_checks_all_three_fingerprints_after_model_confirmation(self):
        # A loopback peer exercises the real driver handshake without inference.
        server = """
const root = process.argv[2]
let sends=0
const peer=Bun.serve({hostname:'127.0.0.1',port:0,fetch(req,s){if(s.upgrade(req))return;return new Response('',{status:400})},
websocket:{open(ws){ws.send(JSON.stringify({type:'connected',sessionId:'s'}))},
message(ws,raw){const e=JSON.parse(String(raw))
if(e.type==='set_runtime_config')ws.send(JSON.stringify({type:'runtime_config_applied',providerId:e.providerId,modelId:e.modelId}))
if(e.type==='user_message'){sends++;ws.send(JSON.stringify({type:'message_complete'}))}}}})
const proc=Bun.spawn(['bun',process.argv[3],'ws://127.0.0.1:'+peer.port,'s',root,'unlimited'])
await proc.exited;peer.stop(true);console.log(sends)
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'server.ts').write_text(server)
            locations = [root/name for name in ('source', 'marketplace', 'installed')]
            for path in locations:
                (path/'scripts').mkdir(parents=True)
                (path/'scripts/goal_install.py').write_text(
                    "from pathlib import Path\nimport json\nprint(json.dumps({'sha256':"
                    "(Path(__file__).resolve().parents[1]/'digest').read_text()}))\n")
            check = dict(python=sys.executable, source=str(locations[0]), marketplace=str(locations[1]),
                         installed=str(locations[2]), expected='new')
            (root/'turn-request.json').write_text(json.dumps(
                dict(pluginCheck=check, model='M', provider='p', prompt='one task')))
            for changed in (None, *locations):
                with self.subTest(changed=changed):
                    for path in locations:
                        (path/'digest').write_text('old' if path==changed else 'new')
                    count = subprocess.check_output(['bun', root/'server.ts', root,
                                                     ROOT/'devtools/rsi_desktop_turn.ts'], text=True, timeout=20)
                    actual = json.loads((root/'native-turn.json').read_bytes())
                    self.assertEqual(int(count), int(changed is None))
                    self.assertEqual(actual['taskSent'], changed is None)
                    self.assertEqual(actual['reason'], 'plugin-build-changed' if changed else 'native-message-complete')
