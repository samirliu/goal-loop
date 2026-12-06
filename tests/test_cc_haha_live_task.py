import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'devtools'))
import cc_haha_live_task as live


class DesktopTask(unittest.TestCase):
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
