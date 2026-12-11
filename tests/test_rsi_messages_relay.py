from contextlib import closing
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
from pathlib import Path
import runpy
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
RELAY = ROOT/'devtools/rsi_messages_relay.py'
RECEIPT = ROOT/'devtools/rsi_messages_receipt.py'
SIGN = ROOT/'devtools/sign_rsi_evidence.py'
SUPERVISOR = ROOT/'devtools/run_rsi_supervisor.py'
FEEDBACK = ROOT/'devtools/capture_rsi_feedback.py'
SCRIPTS = ROOT/'scripts'
MODEL = 'claude-sonnet-4-5'
NATIVE = os.environ.get('GOAL_RSI_TEST_NATIVE')
LOCAL_KEY = 'fixture-local-route'
UPSTREAM_KEY = 'fixture-upstream-route'


class DesktopTerminal(unittest.TestCase):
    def test_terminal_requires_the_matching_native_end_turn_and_all_physical_attempts(self):
        observe = runpy.run_path(str(ROOT/'devtools/rsi_desktop_receipt.py'))['terminal']
        reply = 'Observed the requested output.'
        final = dict(id='attempt-2', kind='business', sent=20, done=24, upstream='req-2',
                     response=dict(id='message-2', stop_reason='end_turn', content=[dict(type='text', text=reply)]))
        transcript = [dict(event='native-row-2', at=24, within_ticket_deadline=True, message='message-2',
                           reply_sha256=hashlib.sha256(reply.encode()).hexdigest())]
        journal = [dict(direction='sent', at=10, event=dict(type='user_message', content='frozen prompt')),
                   dict(direction='received', at=25, event=dict(type='message_complete'))]
        expected = dict(id='native-row-2', status='success', observed=25, result=reply)
        self.assertEqual(observe(journal, [final], transcript, 'frozen prompt'), expected)
        self.assertIsNone(observe(journal, [final], [], 'frozen prompt'))
        self.assertIsNone(observe(journal, [final], transcript, 'a different prompt'))
        self.assertIsNone(observe(journal, [final], [dict(transcript[0], message='other')], 'frozen prompt'))
        self.assertIsNone(observe(journal, [final, dict(final, id='3', sent=26, done=None)], transcript, 'frozen prompt'))
        failure = dict(direction='received', at=24.5, event=dict(type='error'))
        self.assertIsNone(observe([journal[0], failure, journal[1]], [final], transcript, 'frozen prompt'))

    def test_attempt_cap_requires_the_same_native_failure_and_complete_physical_requests(self):
        observe = runpy.run_path(str(ROOT/'devtools/rsi_desktop_receipt.py'))['attempt_limit_terminal']
        message = 'API Error: 400 Received an HTML error response from the server.'
        finished = dict(kind='business', sent=20, done=24, upstream='req-1', response=dict(stop_reason='tool_use'))
        refusal = dict(at=25, reason='physical attempt limit reached')
        log = dict(stop=None, attempt_limit=1, refusals=[refusal])
        journal = [dict(direction='sent', at=10, event=dict(type='user_message', content='frozen')),
                   dict(direction='received', at=26, event=dict(type='error', transcriptMessageId='err', message=message)),
                   dict(direction='received', at=27, event=dict(type='message_complete'))]
        logged = [dict(event='err', at=26, text=message)]
        self.assertEqual(observe(journal, [finished], log, logged, 'frozen'),
                         dict(id='err', status='failure', observed=27, result=message))
        self.assertIsNone(observe(journal, [finished], log, [], 'frozen'))
        self.assertIsNone(observe(journal, [dict(finished, done=None)], log, logged, 'frozen'))
        wrong_reason = dict(log, refusals=[dict(refusal, reason='transport changed')])
        self.assertIsNone(observe(journal, [finished], wrong_reason, logged, 'frozen'))


def event(kind, **fields):
    return ('event: '+kind+'\ndata: '+json.dumps(dict(type=kind, **fields))+'\n\n').encode()


def stream_reply(complete=True, input_tokens=3, output_tokens=2, text='hi'):
    reply = (event('message_start', message=dict(id='fixture-message', type='message', role='assistant', model=MODEL,
                   content=[], stop_reason=None, stop_sequence=None,
                   usage=dict(input_tokens=input_tokens, output_tokens=0)))
             + event('content_block_start', index=0, content_block=dict(type='text', text=''))
             + event('content_block_delta', index=0, delta=dict(type='text_delta', text=text))
             + event('content_block_stop', index=0)
             + event('message_delta', delta={'stop_reason': 'end_turn', 'stop_sequence': None},
                     usage={'output_tokens': output_tokens}))
    return reply+event('message_stop') if complete else reply


class Relay(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.forwarded, self.responses = [], []
        owner = self

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers['content-length']))
                owner.forwarded.append((data, self.path, self.headers.get('x-api-key')))
                if self.path == '/v1/messages/count_tokens':
                    response, identity = b'{"input_tokens": 3}', None
                    content_type = 'application/json'
                else:
                    response, identity = owner.responses.pop(0)
                    content_type = 'text/event-stream'
                self.send_response(200)
                self.send_header('content-type', content_type)
                self.send_header('content-length', str(len(response)))
                if identity:
                    self.send_header('request-id', identity)
                self.end_headers()
                self.wfile.write(response)

        self.server = HTTPServer(('127.0.0.1', 0), Upstream)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def start_relay(self, budget=20, counter='import sys; sys.stdin.buffer.read(); print(7)', attempts=4, message_id=False):
        capture = self.directory/'capture'
        self.addCleanup(self.stop_relay)
        counter_flags = (['--count-upstream'] if counter is None
                         else ['--upper-bound', sys.executable, '-I', '-c', counter])
        self.proc = subprocess.Popen([sys.executable, '-I', str(RELAY), 'serve', str(capture),
            '--upstream', f'http://127.0.0.1:{self.server.server_port}/v1/messages', '--model', MODEL,
            '--tokens', str(budget), '--attempts', str(attempts), '--until', str(time.time()+30),
            *(['--message-id-fallback'] if message_id else []),
            *counter_flags], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(PATH=os.environ.get('PATH', os.defpath), GOAL_RSI_RELAY_CLIENT_KEY=LOCAL_KEY,
                     GOAL_RSI_RELAY_UPSTREAM_KEY=UPSTREAM_KEY), text=True)
        self.assertTrue(select.select([self.proc.stdout], [], [], 5)[0], 'relay failed to start')
        info = json.loads(self.proc.stdout.readline())
        self.capture = Path(info['archive'])
        self.port = int(info['endpoint'].rsplit(':', 1)[1])

    def stop_relay(self):
        if not hasattr(self, 'proc'):
            return
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        try:
            _, errors = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        self.assertEqual(proc.returncode, 0, errors)

    def post(self, data, key=LOCAL_KEY, *, authorization=None):
        headers = {}
        if key is not None:
            headers['x-api-key'] = key
        if authorization is not None:
            headers['Authorization'] = authorization
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            connection.request('POST', '/v1/messages?beta=true', body=data, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def command(self, *args, env=None):
        job = subprocess.run([sys.executable, '-I', *map(str, args)], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(job.returncode, 0, job.stderr)
        return json.loads(job.stdout)

    def write(self, name, body):
        path = self.directory/name
        path.write_text(json.dumps(body), encoding='utf-8')
        return path

    def test_reserves_before_send_and_archives_the_original_bytes(self):
        first, second = stream_reply(), stream_reply(output_tokens=1)
        self.responses.extend([(first, 'first-id'), (second, 'second-id')])
        self.start_relay()
        request = ('{ \n "model": "'+MODEL+'", "max_tokens": 6 }\n').encode()
        self.assertEqual(self.post(request, key='wrong')[0], 401)
        self.assertEqual(self.post(request), (200, first))
        self.assertEqual(self.post(request), (200, second))
        self.assertEqual(self.post(request.replace(b'6', b'12'))[0], 400)
        self.stop_relay()
        self.assertEqual(self.forwarded, [(request, '/v1/messages?beta=true', UPSTREAM_KEY)]*2)

        journal = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual(journal['spent'], 9)
        self.assertEqual([item['reserved'] for item in journal['attempts']], [13, 13])
        self.assertEqual([item['tokens'] for item in journal['attempts']], [5, 4])
        self.assertEqual(len(journal['refusals']), 1)
        meta = self.directory/'session.json'
        meta.write_text(json.dumps(dict(v=1, profile='a'*64, ticket='b'*32, run='fixture-run', session='fixture-session',
            coverage=True, terminal=None, kinds={'1': 'bootstrap', '2': 'business'})))
        manifest = self.capture/'index.json'
        manifest.write_text(json.dumps(self.command(RELAY, 'index', self.capture, meta)))
        replay = self.command(RECEIPT, manifest)
        self.assertEqual([item['upstream'] for item in replay['attempts']], ['first-id', 'second-id'])
        self.assertEqual([item['kind'] for item in replay['attempts']], ['bootstrap', 'business'])
        self.assertEqual((self.capture/'1-request.json').read_bytes(), request)
        self.assertEqual((self.capture/'1-response.bin').read_bytes(), first)

    def test_upstream_count_receives_model_input_before_the_original_request(self):
        reply = stream_reply()
        self.responses.append((reply, 'counted-id'))
        self.start_relay(budget=160, counter=None)
        input_body = dict(model=MODEL, messages=[dict(role='user', content='hello')], tools=[])
        request = json.dumps(dict(input_body, max_tokens=6, stream=True, metadata={'user_id': 'fixture'})).encode()
        self.assertEqual(self.post(request), (200, reply))
        self.stop_relay()
        count, generation = self.forwarded
        self.assertEqual((json.loads(count[0]), *count[1:]), (input_body, '/v1/messages/count_tokens', UPSTREAM_KEY))
        self.assertEqual(generation, (request, '/v1/messages?beta=true', UPSTREAM_KEY))
        record = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual(record['attempts'][0]['input_limit'], 131)
        self.assertEqual(record['spent'], 5)

    def test_desktop_bearer_uses_the_same_credential_and_allowance(self):
        response = stream_reply()
        self.responses.append((response, 'desktop-id'))
        self.start_relay(attempts=1)
        request = json.dumps(dict(model=MODEL, max_tokens=6)).encode()
        self.assertEqual(self.post(request, key=None, authorization='Bearer wrong')[0], 401)
        self.assertEqual(self.post(request, authorization='Bearer wrong')[0], 401)
        self.assertEqual(self.post(request, key=None, authorization='Bearer '+LOCAL_KEY), (200, response))
        self.stop_relay()
        self.assertEqual(self.forwarded, [(request, '/v1/messages?beta=true', UPSTREAM_KEY)])
        transport = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((len(transport['attempts']), transport['spent']), (1, 5))

    def test_incomplete_response_keeps_reservation_and_stops_dispatch(self):
        incomplete = stream_reply(complete=False)
        self.responses.append((incomplete, 'truncated-id'))
        self.start_relay(budget=50)
        request = json.dumps(dict(model=MODEL, max_tokens=6)).encode()
        self.assertEqual(self.post(request), (200, incomplete))
        self.assertEqual(self.post(request)[0], 400)
        self.stop_relay()
        journal = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((len(self.forwarded), journal['spent'], journal['stop']), (1, 13, 'unverified-attempt'))
        self.assertIsNone(journal['attempts'][0]['tokens'])

    def test_unknown_input_bound_refuses_before_opening_upstream(self):
        self.start_relay(counter='raise SystemExit(5)')
        request = json.dumps(dict(model=MODEL, max_tokens=6)).encode()
        self.assertEqual(self.post(request)[0], 400)
        self.stop_relay()
        journal = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((self.forwarded, journal['spent'], journal['attempts']), ([], 0, []))

    def test_capture_supports_a_frozen_desktop_allowance_above_probe_default(self):
        self.start_relay(budget=1_300_000, counter='import sys; sys.stdin.buffer.read(); print(50000)', attempts=1)
        self.responses.append((stream_reply(input_tokens=49_999), 'large-desktop-request'))
        task = json.dumps(dict(model=MODEL, max_tokens=1000, messages=[])).encode()
        self.assertEqual(self.post(task)[0], 200)
        self.stop_relay()
        ledger = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((ledger['tokens'], ledger['attempt_limit'], ledger['spent']), (1_300_000, 1, 50_001))

    def test_provider_usage_above_the_bound_stops_dispatch(self):
        self.responses.append((stream_reply(input_tokens=20), 'above-bound'))
        self.start_relay(budget=50)
        request = json.dumps(dict(model=MODEL, max_tokens=20)).encode()
        self.assertEqual(self.post(request)[0], 200)
        self.assertEqual(self.post(request)[0], 400)
        self.stop_relay()
        journal = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((len(self.forwarded), journal['spent'], journal['stop']),
                         (1, 27, 'reported-use-exceeded-bound'))
        self.assertEqual(journal['attempts'][0]['tokens'], 22)

    def test_provider_message_id_can_link_a_complete_response_and_reject_duplicates(self):
        self.responses.extend([(stream_reply(), None), (stream_reply(), None)])
        self.start_relay(message_id=True)
        request = json.dumps(dict(model=MODEL, max_tokens=3)).encode()
        self.assertEqual(self.post(request)[0], 200)
        self.assertEqual(self.post(request)[0], 200)
        self.assertEqual(self.post(request)[0], 400)
        self.stop_relay()
        journal = json.loads((self.capture/'transport.json').read_text())
        first, duplicate = journal['attempts']
        self.assertEqual((first['upstream_id_source'], first['raw']['upstream']), ('response-message', 'fixture-message'))
        self.assertEqual((duplicate['tokens'], journal['spent'], journal['stop']), (5, 15, 'unverified-attempt'))

    def business_goal(self, endpoint, build):
        project, registry_home = self.directory/'project', self.directory/'registry'
        project.mkdir()
        registry_home.mkdir()
        env = dict(PATH=os.environ.get('PATH', os.defpath), HOME=str(registry_home), ANTHROPIC_API_KEY=LOCAL_KEY)
        (project/'cli.py').write_text("import os\nprint(os.environ.get('NAME') or 'guest')\n")
        keys, witnesses = {}, {}
        for role in ('host', 'judge'):
            key = self.directory/(role+'.pem')
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                            '-out', str(key)], capture_output=True, check=True, timeout=8)
            keys[role] = key
            witnesses[role] = subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout'], text=True, timeout=3)
        profile = self.write('profile.json', dict(v=1, adapter='cc-haha-messages', backend='claude', route=endpoint,
            build=build, model=MODEL, permissions='b'*64,
            family='cli-compatibility', mode='live', witnesses=witnesses,
            capabilities={name: 'supported' for name in runpy.run_path(str(SCRIPTS/'goal_policy.py'))['CAPABILITIES']}))
        registered = self.command(SCRIPTS/'goal_policy.py', 'register', project, profile, env=env)
        session = str(uuid.uuid4())
        hook = dict(hook_event_name='UserPromptSubmit', cwd=str(project), session_id=session,
                    prompt='/goal-loop-host:goal-loop --time-budget=90 Preserve explicit empty values.')
        bridge = SCRIPTS/'goal_host.py'
        subprocess.run([sys.executable, '-I', str(bridge), 'hook', '--backend', 'claude'],
                       input=json.dumps(hook), text=True, env=env, capture_output=True, check=True, timeout=8)
        from test_rsi_policy import legacy_session
        legacy_session(project, [sys.executable, '-I', str(bridge)], seconds=90, env=env)
        entry = self.command(bridge, 'enter', project, '90', '--context', env=env)
        state = self.command(SCRIPTS/'goal_policy.py', 'status', project, env=env)
        [ticket] = state['tickets']
        self.assertEqual(ticket['run'], entry['host']['run'])
        case = self.write('case.json', dict(source='1'*64, program='cli.py', argv=[], environment={'NAME': ''},
                          exit=0, stdout='\n', check='empty-value', contract='An explicitly empty NAME stays empty.',
                          regression=False))
        return project, env, keys, registered, ticket, case, session

    def feedback_dirs(self):
        inbox, outbox = self.directory/'inbox', self.directory/'outbox'
        inbox.mkdir()
        outbox.mkdir()
        return inbox, outbox

    def signed_delivery_fixture(self, project, env, keys, registration, ticket, session, snapshot):
        registry = Path(env['HOME'])/'.goal-loop/rsi/projects'/(registration['id']+'.sqlite3')
        with closing(sqlite3.connect(registry)) as db:
            raw, stamp = db.execute('SELECT binding, created FROM ticket WHERE id=?', (ticket['id'],)).fetchone()
        binding = json.loads(raw)
        request = dict(model=MODEL, metadata=dict(user_id=json.dumps({'session_id': session})))
        begin = dict(type='tool_use', id='fixture-entry', name='Bash', input={'command': shlex.join(binding['argv'])})
        outcome = dict(type='tool_result', tool_use_id=begin['id'], content=json.dumps(dict(
            host=dict(run=ticket['run'], session=session), context=dict(binding=dict(head=binding['ledger'])))))
        final = 'The explicit empty value failed.'
        common = dict(sent=stamp, done=stamp)
        usage = dict(input_tokens=8, output_tokens=3)
        attempts = [dict(common, id='bootstrap', kind='bootstrap', request=request, upstream='fixture-executor-entry',
                         response=dict(content=[begin], stop_reason='tool_use', usage=usage)),
                    dict(common, id='business', kind='business', upstream='fixture-executor-turn',
                         request=dict(request, messages=[dict(role='user', content=[outcome])]),
                         response=dict(content=[dict(type='text', text=final)], stop_reason='end_turn', usage=usage))]
        identity = dict(v=1, profile=registration['scope'], ticket=ticket['id'], run=ticket['run'], session=session)
        host = dict(identity, kind='host', coverage=True, attempts=attempts,
                    terminal=dict(id='fixture-business-terminal', status='success', observed=stamp, result=final))
        gate = dict(project=str(project), head=binding['ledger'], completion_verified=False,
                    checks={'audit': {'result': 0}, 'gate': {'result': 2}})
        judge = dict(identity, kind='business', at=stamp, artifact=snapshot['artifact'], check=False,
                     gate=gate, critical=False, human_seconds=0)
        for role, body in (('host', host), ('judge', judge)):
            path = self.write(role+'-delivery-body.json', body)
            signed = self.command(SIGN, path, '--key', keys[role], env=env)
            self.write('inbox/delivery-'+role+'.json', signed)

    @unittest.skipUnless(shutil.which('openssl'), 'requires openssl')
    def test_recovery_uses_a_committed_gate_from_the_original_archive(self):
        project, env, keys, _, ticket, case, _ = self.business_goal('fixture', 'a'*64)
        inbox, outbox = self.feedback_dirs()
        ledger = project/'.goal'
        context = SCRIPTS/'goal_context.py'

        def view():
            return self.command(context, 'show', project, '--auto', env=env)

        template = view()['author_contract']['template']
        check = shlex.join([sys.executable, '-I', 'check.py'])
        (project/'check.py').write_text("import os, subprocess, sys\n"
            "result = subprocess.check_output([sys.executable, 'cli.py'], env=dict(os.environ, NAME=''))\n"
            "raise SystemExit(0 if result == b'\\n' else 1)\n")
        (ledger/'goal.md').write_text(template.replace('<outcome>', 'Preserve explicit empty values.')
            .replace('<yes/no statement>', 'An explicitly empty NAME prints an empty line').replace('<command>', check))
        plan = ledger/'work-plan.md'
        plan.write_text('- [ ] T1 Preserve CLI empty values | owner=controller | files=cli.py\n')
        argv = shlex.split(view()['submissions']['stamp']['command'])
        stamp = subprocess.run(argv, text=True, capture_output=True, env=env, cwd=project, timeout=35)
        self.assertEqual(stamp.returncode, 0, stamp.stdout+stamp.stderr)
        staged = self.command(FEEDBACK, 'capture', project, ticket['id'], case, '--outbox', outbox, env=env)
        (project/'cli.py').write_text("import os\nprint(os.environ.get('NAME', 'guest'))\n")
        plan.write_text('- [x] T1 Preserve CLI empty values | owner=controller | files=cli.py\n')
        close_args = ['bash', str(SCRIPTS/'goal_ctl.sh'), 'close-iteration', '--project', str(project),
                      '--task', 'T1', '--files', 'cli.py', '--progress', 'yes', '--exit-signal', 'yes']
        close = subprocess.run([*close_args, '--checks-pass', '1', '--checks-fail', '0',
                               '--checks-unverifiable', '0', '--no-gate'],
                               env=env, capture_output=True, text=True, timeout=35)
        self.assertEqual(close.returncode, 0, close.stdout+close.stderr)
        recover = (FEEDBACK, 'recover', project, outbox, inbox, '--key', keys['judge'])
        name = 'feedback-'+staged['id']+'.json'
        self.assertIn('awaiting a committed Gate GO', self.command(*recover, env=env)['pending'][name])
        verified = subprocess.run([*close_args, '--checks-from-verify', '--adversarial', 'clear', '--adversarial-note',
                                   'Independent fixture verified the empty value.'],
                                  env=env, capture_output=True, text=True, timeout=35)
        self.assertEqual(verified.returncode, 0, verified.stdout+verified.stderr)
        self.assertIn('GATE: GO', verified.stdout)
        self.command(SCRIPTS/'goal_commands.py', 'clear', '--project', project, env=env)
        recovered = self.command(*recover, env=env)
        self.assertFalse(recovered['pending'])
        body = json.loads((inbox/name).read_bytes())['body']
        self.assertEqual(body, dict(staged['snapshot'], closure='delivered', ended=body['ended']))

    @unittest.skipUnless(Path('/usr/bin/sandbox-exec').is_file() and shutil.which('openssl'),
                         'requires the macOS judge and openssl')
    def test_editable_delivery_captures_the_saved_failure_after_the_native_session_exits(self):
        project, env, keys, _, ticket, path, session = self.business_goal('fixture', 'a'*64)
        inbox, outbox = self.feedback_dirs()
        case = json.loads(path.read_bytes())
        case.update(environment={}, stdout='', public_roles=['explicit empty'], development_metrics=True,
                    public_checks=[dict(argv=[], environment={'NAME': ''}, exit=0, stdout='\n')])
        path.write_text(json.dumps(case))
        capture = (FEEDBACK, 'capture', project, ticket['id'], path, '--outbox', outbox,
                   '--delivered', '--protect', self.directory)
        cli = project/'cli.py'
        cli.write_text("import os\nprint(os.environ.get('NAME', 'guest'))\n")
        self.assertIsNone(self.command(*capture, env=env)['snapshot'])
        self.assertEqual(list(outbox.glob('*.json')), [])

        cli.write_text("print('changed but still wrong')\n")
        bridge = SCRIPTS/'goal_host.py'
        hook = dict(hook_event_name='SessionEnd', cwd=str(project), session_id=session)
        subprocess.run([sys.executable, '-I', str(bridge), 'hook', '--backend', 'claude'],
                       input=json.dumps(hook), text=True, env=env, capture_output=True, check=True, timeout=8)
        failure = self.command(*capture, env=env)['snapshot']
        self.assertEqual(failure['artifact'], hashlib.sha256(cli.read_bytes()).hexdigest())
        self.assertEqual(json.loads(failure['actual'])['example']['actual']['stdout'], 'changed but still wrong\n')
        self.assertEqual(failure['observations'][0]['expected_stdout'], '\n')
        recover = (FEEDBACK, 'recover', project, outbox, inbox, '--key', keys['judge'])
        self.assertFalse(self.command(*recover, env=env)['published'])
        self.command(bridge, 'end', project, '--backend', 'claude', '--session', session, env=env)
        self.assertEqual(len(self.command(*recover, env=env)['published']), 1)

    @unittest.skipUnless(NATIVE and shutil.which('openssl'), 'requires the installed cc-haha launcher and openssl')
    def test_signed_failure_dispatches_the_native_worker_and_archives_the_proposal(self):
        registry = runpy.run_path(str(SCRIPTS/'goal_policy.py'))
        h0, p0 = (registry['seed'](slot) for slot in ('H', 'P'))
        fallback = {'v': 1, 'surface': 'executor.checklist', 'items': ['Check empty values separately from missing values.']}
        expected = registry['encode'](dict(parent=h0, hypothesis='Keep the explicit empty value.', bundle=fallback))
        response = stream_reply(text=expected)
        self.responses.append((response, 'native-request'))
        self.start_relay(budget=6000, attempts=1)
        endpoint = f'http://127.0.0.1:{self.port}'
        project, env, keys, registered, ticket, case, session = self.business_goal(
            endpoint, hashlib.sha256(Path(NATIVE).read_bytes()).hexdigest())
        inbox, outbox = self.feedback_dirs()
        staged = self.command(FEEDBACK, 'capture', project, ticket['id'], case, '--outbox', outbox, env=env)
        snapshot = staged['snapshot']
        self.assertEqual(json.loads(snapshot['actual'])['stdout'], 'guest\n')
        recover = (FEEDBACK, 'recover', project, outbox, inbox, '--key', keys['judge'])
        pending = self.command(*recover, env=env)
        name = 'feedback-'+staged['id']+'.json'
        self.assertIn('awaiting a committed Gate GO', pending['pending'][name])
        self.command(SCRIPTS/'goal_commands.py', 'pause', '--project', project, env=env)
        self.assertEqual(self.command(*recover, env=env), pending)
        paused = subprocess.run([sys.executable, '-I', str(FEEDBACK), 'finalize', str(project),
                                 str(self.write('failure.json', snapshot))], capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(paused.returncode, 4)
        self.assertIn('awaiting a committed Gate GO', paused.stderr)
        self.command(SCRIPTS/'goal_commands.py', 'resume', '--project', project, '--session', session, '--backend', 'claude', env=env)
        (project/'cli.py').write_text("import os\nprint(os.environ.get('NAME', 'guest'))\n")
        self.assertEqual(self.command(FEEDBACK, 'capture', project, ticket['id'], case, '--outbox', outbox, env=env), staged)
        self.command(SCRIPTS/'goal_host.py', 'end', project, '--session', session, '--backend', 'claude', env=env)
        resumed = str(uuid.uuid4())
        self.command(SCRIPTS/'goal_commands.py', 'resume', '--project', project,
                     '--session', resumed, '--backend', 'claude', env=env)
        disconnected = dict(hook_event_name='SessionEnd', cwd=str(project), session_id=resumed)
        subprocess.run([sys.executable, '-I', str(SCRIPTS/'goal_host.py'), 'hook', '--backend', 'claude'],
                       input=json.dumps(disconnected), text=True, env=env, capture_output=True, check=True, timeout=8)
        self.assertEqual(self.command(*recover, env=env), pending)
        self.command(SCRIPTS/'goal_host.py', 'end', project, '--session', resumed, '--backend', 'claude', env=env)
        self.command(SCRIPTS/'goal_commands.py', 'clear', '--project', project, env=env)
        recovered = self.command(*recover, env=env)
        self.assertFalse(recovered['pending'])
        original = (inbox/name).read_bytes()
        ended = json.loads(original)['body']
        self.assertEqual(ended, dict(snapshot, closure='ended', ended=ended['ended']))
        (inbox/name).unlink()
        self.assertEqual(self.command(*recover, env=env), recovered)
        self.assertEqual((inbox/name).read_bytes(), original)
        waiting = self.command(SUPERVISOR, project, inbox, env=env)
        self.assertIn('settlement', waiting['pending'][name])
        self.signed_delivery_fixture(project, env, keys, registered, ticket, session, snapshot)
        self.command(SCRIPTS/'goal_policy_learning.py', 'allow', project, '--seconds', '120', '--tokens', '6000',
                     '--attempts', '1', '--until', str(time.time()+180), env=env)
        dispatched = self.command(SUPERVISOR, project, inbox, '--package', ROOT, '--dispatch', NATIVE, endpoint, env=env)
        self.assertFalse(dispatched['pending'])
        worker = dispatched['dispatched']
        self.assertEqual(worker['native_result']['result'], expected)
        self.stop_relay()
        journal = json.loads((self.capture/'transport.json').read_text())
        self.assertEqual((len(self.forwarded), journal['spent'], journal['stop']), (1, 5, None))
        [raw] = journal['attempts']
        self.assertEqual(raw['raw']['upstream'], 'native-request')
        self.assertEqual(raw['reserved'], 3007)
        self.assertEqual((self.capture/'1-request.json').read_bytes(), self.forwarded[0][0])
        self.assertEqual((self.capture/'1-response.bin').read_bytes(), response)
        observer = self.write('supervisor-result.json', dispatched)
        pending = self.command(RELAY, 'index-proposal', self.capture, project, observer, env=env)
        self.assertFalse(pending['coverage'])
        wrong_session = self.write('wrong-worker.json', dict(worker, session=str(uuid.uuid4())))
        refused = subprocess.run([sys.executable, '-I', str(RELAY), 'index-proposal', str(self.capture), str(project),
                                  str(wrong_session), '--complete-coverage'], env=env, text=True, capture_output=True, timeout=5)
        self.assertEqual(refused.returncode, 4)
        self.assertIn('differs from the observed session', refused.stderr)
        index = self.command(RELAY, 'index-proposal', self.capture, project, observer, '--complete-coverage', env=env)
        manifest = self.write('capture/index.json', index)
        body = self.command(RECEIPT, manifest, env=env)
        self.assertEqual(body['terminal']['status'], 'success')
        self.assertLessEqual(body['attempts'][0]['done'], body['terminal']['observed'])
        request = json.loads((self.capture/'1-request.json').read_bytes())
        native_id = json.loads(request['metadata']['user_id'])
        self.assertEqual(native_id['session_id'], worker['session'])
        request['metadata']['user_id'] = json.dumps(dict(native_id, session_id=str(uuid.uuid4())))
        self.write('capture/foreign-request.json', request)
        foreign = dict(index, attempts=[dict(index['attempts'][0], request_file='foreign-request.json')])
        changed = self.command(RECEIPT, self.write('capture/foreign-index.json', foreign), env=env)
        rejected = self.command(SIGN, self.write('foreign-body.json', changed), '--key', keys['host'], env=env)
        inspection = self.command(SCRIPTS/'goal_policy_evidence.py', 'inspect', project, worker['ticket'],
                                  self.write('foreign-proof.json', rejected), env=env)
        self.assertEqual((inspection['loaded'], inspection['reason']), (False, 'native-session-mismatch'))
        self.assertEqual(inspection['tokens'], 5)
        signed = self.command(SIGN, self.write('host-body.json', body), '--key', keys['host'], env=env)
        self.write('inbox/proposal.json', signed)
        finished = self.command(SUPERVISOR, project, inbox, env=env)
        self.assertFalse(finished['pending'])
        archived = finished['accepted']['proposal.json']
        self.assertIsNone(archived['error'])
        self.assertEqual(archived['tokens'], 5)
        lineage = self.command(SCRIPTS/'goal_policy_evidence.py', 'lineage', registered['id'], archived['proposal'], env=env)
        self.assertEqual((lineage[0]['parent'], lineage[0]['author'], lineage[0]['output']), (h0, p0, expected))
        self.assertEqual(lineage[0]['wire'], body['attempts'][0]['wire'])
        after = self.command(SCRIPTS/'goal_policy.py', 'status', project, env=env)
        self.assertEqual(after['heads'][0]['active'], h0)
        self.assertEqual(self.command(SUPERVISOR, project, inbox, env=env), finished)


if __name__ == '__main__':
    unittest.main()
