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


class DesktopTask(unittest.TestCase):
    def test_ordinary_permissions_fix_the_project_and_action(self):
        project = Path('/private/tmp/field/project')
        rules = live.ordinary_permissions(Path('/isolated/plugin'), project)
        self.assertIn('Bash(python3 -I /isolated/plugin/scripts/goal_context.py '
                      'submit /private/tmp/field/project * stamp)', rules)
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
