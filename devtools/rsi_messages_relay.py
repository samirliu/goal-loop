#!/usr/bin/env python3
"""Bound and archive an isolated research session on an authorized Messages route."""
import argparse
from contextlib import suppress
from functools import partial
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
from hmac import compare_digest
import importlib.util
from ipaddress import ip_address, ip_network
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


receipt = load_module('rsi_archive', HERE/'rsi_messages_receipt.py')
adapter = load_module('rsi_wire', HERE.parent/'scripts/goal_policy_host.py')
r = receipt.r
LOOPBACK_IPS = ('127.0.0.1', '::1')
TAILSCALE_IPV4 = ip_network('100.64.0.0/10')
REQUEST_LIMIT = 2*1024*1024
RESPONSE_LIMIT = 32*1024*1024


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        stream.write(r.encode(value)+'\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Capture:
    def __init__(self, directory, model, tokens, attempts, until, counter, message_id_fallback):
        r.need(0 < tokens < 2**53 and 0 < attempts <= 512 and until > time.time(), 'invalid research allowance')
        self.deadline = time.monotonic() + until - time.time()
        self.model, self.tokens, self.attempt_limit = r.text(model, 'research model'), tokens, attempts
        self.directory, self.counter = directory, counter
        self.message_id_fallback = message_id_fallback
        self.data = dict(v=1, model=model, tokens=tokens, attempt_limit=attempts, until=until, closed=False, spent=0,
                         stop=None, attempts=[], refusals=[])
        self.directory.mkdir(mode=0o700)
        self.save()

    def remaining(self):
        remaining = self.deadline-time.monotonic()
        r.need(remaining > 0 and time.time() < self.data['until'], 'research deadline elapsed')
        return remaining

    def save(self):
        atomic_json(self.directory/'transport.json', self.data)

    def reject(self, reason):
        self.data['refusals'].append(dict(at=time.time(), reason=reason))
        self.save()

    def reserve(self, request_bytes):
        self.remaining()
        r.need(self.data['stop'] is None, 'research dispatch stopped')
        r.need(len(self.data['attempts']) < self.attempt_limit, 'physical attempt limit reached')
        request = r.decode(request_bytes)
        r.need(isinstance(request, dict) and request.get('model') == self.model, 'request model differs')
        output = request.get('max_tokens')
        r.need(type(output) is int and 0 < output <= self.tokens, 'invalid or excessive output allowance')
        upper = self.counter(request_bytes, min(10, self.remaining()))
        r.need(type(upper) is int and 0 < upper <= self.tokens, 'invalid or excessive input allowance')
        reserve = upper + output
        r.need(self.data['spent']+reserve <= self.tokens, 'request would exceed the research token allowance')
        self.remaining()
        attempt_id = str(len(self.data['attempts'])+1)
        body = attempt_id+'-request.json'
        raw = dict(id=attempt_id, sent=time.time(), done=None, upstream=None,
                   request_file=body, response_file=None, response_type=None)
        with (self.directory/body).open('wb') as stream:
            stream.write(request_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        attempt = dict(raw=raw, reserved=reserve, input_limit=upper, output_limit=output, tokens=None, http_status=None)
        self.data['attempts'].append(attempt)
        self.data['spent'] += reserve
        self.save()
        return attempt

    def settle(self, attempt, received_at, ids):
        raw = attempt['raw']
        raw['done'] = received_at
        response = {}
        try:
            normalized = receipt.attempt(self.directory, dict(raw, kind='business'))
            response = normalized['response'] or {}
            tokens = adapter.usage(response)
        except (ValueError, TypeError, OSError, KeyError):
            tokens = None
        if self.message_id_fallback and not ids and received_at is not None and response.get('type') == 'message':
            with suppress(ValueError):
                raw['upstream'] = r.text(response.get('id'), 'upstream message ID')
                attempt['upstream_id_source'] = 'response-message'
        attempt['tokens'] = tokens
        duplicate = any(item['raw']['upstream'] == raw['upstream'] for item in self.data['attempts'][:-1])
        if received_at is None or not raw['upstream'] or duplicate or tokens is None:
            self.data['stop'] = 'unverified-attempt'
        else:
            output = response['usage']['output_tokens']
            if tokens-output > attempt['input_limit'] or output > attempt['output_limit']:
                self.data['spent'] += max(0, tokens-attempt['reserved'])
                self.data['stop'] = 'reported-use-exceeded-bound'
            else:
                self.data['spent'] += tokens-attempt['reserved']
            if self.data['stop'] is None and response.get('model') != self.model:
                self.data['stop'] = 'response-model-differs'
        self.save()


def upstream_headers(request_headers, key):
    headers = {'content-type': 'application/json', 'accept-encoding': 'identity'}
    for name in ('accept', 'anthropic-version', 'anthropic-beta'):
        if name in request_headers:
            headers[name] = request_headers[name]
    if key:
        headers['x-api-key'] = key
    return headers


def command_bound(command, request_bytes, timeout):
    counted = subprocess.run(command, input=request_bytes, capture_output=True,
                             env={'PATH': os.environ.get('PATH', os.defpath)}, timeout=timeout)
    r.need(counted.returncode == 0 and len(counted.stdout) <= 32, 'independent input bound unavailable')
    return r.decode(counted.stdout)


def count_bound(target, key, request_bytes, timeout):
    # Count the fields used to render the model input. Generation controls,
    # streaming, and metadata are outside the count_tokens request schema.
    request = r.decode(request_bytes)
    counted = {field: request[field] for field in ('model', 'messages', 'system', 'tools',
               'tool_choice', 'thinking', 'mcp_servers', 'container', 'context_management') if field in request}
    cls = http.client.HTTPSConnection if target.scheme == 'https' else http.client.HTTPConnection
    conn = cls(target.hostname, target.port, timeout=timeout)
    try:
        conn.request('POST', target.path+'/count_tokens', r.encode(counted).encode(),
                     headers=upstream_headers({'anthropic-version': '2023-06-01'}, key))
        response = conn.getresponse()
        r.need(response.status == 200, 'upstream token count unavailable')
        total = r.decode(response.read(4097)).get('input_tokens')
        r.need(type(total) is int and total > 0, 'invalid upstream token count')
        return total+128
    except (http.client.HTTPException, AttributeError):
        raise r.PolicyError('upstream token count unavailable') from None
    finally:
        conn.close()


def is_tailnet_ip(host):
    with suppress(ValueError):
        return ip_address(host) in TAILSCALE_IPV4
    return False


def client_authorized(headers, key):
    credentials = headers.get_all('x-api-key', [])
    authorization = headers.get_all('authorization', [])
    if len(credentials) > 1 or len(authorization) > 1:
        return False
    if authorization:
        scheme, _, token = authorization[0].partition(' ')
        if scheme.casefold() != 'bearer':
            return False
        credentials.append(token)
    return bool(credentials) and all(compare_digest(value.encode(), key.encode()) for value in credentials)


def serve(capture, target, port, client_key, key):
    def encoding(headers):
        if headers.get('content-encoding', 'identity') != 'identity':
            return 'opaque'
        return {'text/event-stream': 'sse', 'application/json': 'json'}.get(headers.get_content_type(), 'opaque')

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(min(5, max(.001, capture.deadline-time.monotonic())))
            super().setup()

        def log_message(self, *args):
            pass

        def do_POST(self):
            path = urlsplit(self.path)
            if path.path != '/v1/messages' or path.query not in ('', 'beta=true'):
                self.send_error(404)
                return
            if not client_authorized(self.headers, client_key):
                self.send_error(401)
                return
            try:
                sizes = self.headers.get_all('content-length', [])
                r.need(len(sizes) == 1, 'expected one request length')
                length = int(sizes[0])
                r.need(0 < length <= REQUEST_LIMIT and 'transfer-encoding' not in self.headers
                       and self.headers.get('content-encoding', 'identity') == 'identity', 'unsupported request body')
                self.connection.settimeout(capture.remaining())
                data = self.rfile.read(length)
                r.need(len(data) == length, 'truncated request body')
                attempt = capture.reserve(data)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                # Use a fixed failure body. The counter's diagnostics and input stay with the observer.
                reason = str(exc) if isinstance(exc, r.PolicyError) else 'request could not be authorized'
                capture.reject(reason)
                self.send_error(400, 'request outside research allowance')
                return

            cls = http.client.HTTPSConnection if target.scheme == 'https' else http.client.HTTPConnection
            conn = cls(target.hostname, target.port, timeout=max(.001, capture.deadline-time.monotonic()))
            raw = attempt['raw']
            received_at, last_chunk_at = None, None
            ids = set()
            responding = False
            timer = None
            try:
                capture.remaining()
                upstream_path = target.path + ('?'+path.query if path.query else '')
                conn.connect()
                wire_socket = conn.sock

                def interrupt():
                    with suppress(OSError):
                        wire_socket.shutdown(socket.SHUT_RDWR)

                timer = threading.Timer(capture.remaining(), interrupt)
                timer.daemon = True
                timer.start()
                conn.request('POST', upstream_path, body=data, headers=upstream_headers(self.headers, key))
                response = conn.getresponse()
                attempt['http_status'] = response.status
                ids = set(response.headers.get_all('request-id', [])+response.headers.get_all('x-request-id', []))
                raw['upstream'] = next(iter(ids)) if len(ids) == 1 else None
                if raw['upstream']:
                    attempt['upstream_id_source'] = 'header'
                raw['response_file'] = raw['id']+'-response.bin'
                raw['response_type'] = encoding(response.headers)
                with (capture.directory/raw['response_file']).open('wb') as stream:
                    self.send_response_only(response.status)
                    for header in ('content-type', 'content-encoding', 'request-id', 'x-request-id', 'retry-after'):
                        if header in response.headers:
                            self.send_header(header, response.headers[header])
                    self.send_header('connection', 'close')
                    responding = True
                    self.end_headers()
                    total = 0
                    connected = True
                    while True:
                        capture.remaining()
                        chunk = response.read1(65536)
                        if not chunk:
                            if response.length in (None, 0) and time.monotonic() < capture.deadline:
                                received_at = last_chunk_at if last_chunk_at is not None else time.time()
                            break
                        last_chunk_at = time.time()
                        total += len(chunk)
                        r.need(total <= RESPONSE_LIMIT, 'response archive limit exceeded')
                        stream.write(chunk)
                        if connected:
                            try:
                                self.wfile.write(chunk)
                            except OSError:
                                connected = False
                    stream.flush()
                    os.fsync(stream.fileno())
            except (ValueError, OSError, http.client.HTTPException):
                if not responding:
                    try:
                        self.send_error(502, 'research response was not verified')
                    except OSError:
                        pass
            finally:
                if timer is not None:
                    timer.cancel()
                conn.close()
                capture.settle(attempt, received_at, ids)

    with HTTPServer(('127.0.0.1', port), Handler) as server:
        r.need(target.hostname not in LOOPBACK_IPS or target.port != server.server_port, 'relay cannot be its own upstream')
        capture.data['upstream_sha256'] = r.sha(target.geturl())
        if not is_tailnet_ip(target.hostname):
            capture.data['upstream_url'] = target.geturl()
        capture.data['endpoint'] = f'http://127.0.0.1:{server.server_port}'
        capture.save()
        print(r.encode(dict(endpoint=capture.data['endpoint'], archive=str(capture.directory))), flush=True)
        try:
            while time.monotonic() < capture.deadline:
                server.timeout = min(.2, max(0, capture.deadline-time.monotonic()))
                server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            capture.data['closed'] = True
            capture.save()


def closed_log(directory):
    log = r.decode((directory/'transport.json').read_bytes())
    r.need(log['v'] == 1 and log['closed'] is True, 'capture is still open or has an unsupported version')
    return log


def make_index(log, metadata):
    fields = 'v profile ticket run session coverage terminal kinds'
    fields += ''.join(' '+key for key in ('settings', 'fault') if key in metadata)
    r.fields(metadata, fields, 'native observation metadata')
    kinds = metadata['kinds']
    r.need(isinstance(kinds, dict) and set(kinds) == {item['raw']['id'] for item in log['attempts']}
           and all(kind in ('bootstrap', 'business', 'auxiliary') for kind in kinds.values()), 'attempt classification differs')
    index = dict({k: v for k, v in metadata.items() if k != 'kinds'},
                 attempts=[dict(item['raw'], kind=kinds[item['raw']['id']]) for item in log['attempts']])
    if log['stop'] == 'reported-use-exceeded-bound':
        index['budget_breach'] = True
    return index


def verify_executor_capture(log, capture, project, index):
    reg = r.configured(project)
    r.need(reg is not None, 'unknown project registration')
    with r.catalog(reg['id']) as db:
        item = r.ticket(db, index['ticket'])
        config = r.descriptor(db, reg['scope'])
        binding = item['binding']
        r.need(item['role'] == 'executor' and item['scope'] == reg['scope'] == index['profile']
               and binding['project'] == reg['project'] and item['run'] == index['run']
               and item['session'] == index['session'], 'capture metadata does not identify the original executor ticket')
        cap = None
        if item['purpose'] == 'evaluation':
            grant = r.row(db, 'SELECT body FROM evidence WHERE digest=? AND scope=?',
                          (binding['evaluation'], item['scope']), 'evaluation allowance')
            cap = r.decode(grant['body'])['tokens']
        elif 'pilot_position' in binding:
            r.verify_pilot_origin(db, config, item)
            cap = binding['max_tokens']
    r.need(config['adapter'] == adapter.NATIVE and log['endpoint'] == config['route']
           and log['model'] == config['model'] and log['until'] <= item['expires']
           and (cap is None or log['tokens'] == cap), 'capture route or allowance differs from the executor ticket')
    start = r.number(binding.get('origin_epoch'), 'executor entry time')
    for raw in index['attempts']:
        observed = receipt.attempt(capture.resolve(), raw)
        session = adapter.messages_session(observed['request'], item['session'])
        r.need(start <= raw['sent'] <= item['expires'] and session is not False,
               'capture contains sends outside the observed executor session')
        if session is None and raw['kind'] != 'auxiliary':
            index['coverage'] = False


def proposal_metadata(log, project, observed, coverage, settings):
    """Check the observer's worker output against its recorded ticket before signing."""
    if isinstance(observed, dict) and set(observed) == {'accepted', 'pending', 'dispatched'}:
        observed = observed['dispatched']
    r.fields(observed, 'ticket session native_result reason exit observed_at evidence', 'observed worker result')
    reg = r.configured(project)
    r.need(reg is not None, 'unknown project registration')
    with r.catalog(reg['id']) as db:
        item = r.ticket(db, observed['ticket'])
        r.need(item['role'] == 'proposer' and item['scope'] == reg['scope']
               and item['binding']['project'] == reg['project'] and item['session'] == observed['session'],
               'proposer ticket differs from the observed session')
        config = r.descriptor(db, item['scope'])
        event = r.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                      ('worker-'+item['id'], 'worker-terminal'), 'recorded worker result')
        r.need(r.decode(event['body']) == observed, 'worker output differs from the recorded terminal')

    r.need(log['endpoint'] == config['route'] and log['model'] == config['model']
           and log['tokens'] == item['binding']['max_tokens'] and log['attempt_limit'] == 1
           and log['until'] <= item['expires'], 'capture route or allowance differs from the proposer ticket')
    observed_at = r.number(observed['observed_at'], 'worker observation time')
    r.need(all(item['created'] <= row['raw']['sent'] <= observed_at for row in log['attempts']),
           'capture contains sends outside the observed worker session')
    terminal = None
    native = observed['native_result']
    if isinstance(native, dict) and native.get('type') == 'result':
        r.need(native.get('session_id') == item['session'], 'native terminal session differs')
        status = 'interrupted' if observed['reason'] else 'failure'
        result = native.get('result')
        if (observed['reason'] is None and observed['exit'] == 0 and native.get('subtype') == 'success'
                and native.get('is_error') is False and isinstance(result, str)):
            status = 'success'
        terminal = dict(id=r.text(native.get('uuid'), 'native terminal ID'), status=status,
                        observed=observed_at, result=result if isinstance(result, str) else None)
    metadata = dict(v=1, profile=item['scope'], ticket=item['id'], run=item['run'], session=item['session'],
                    coverage=coverage, terminal=terminal, kinds={row['raw']['id']: 'business' for row in log['attempts']})
    if settings is not None:
        metadata['settings'] = r.identity(settings, r.SHA, 'observed runtime settings')
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    relay = commands.add_parser('serve')
    relay.add_argument('directory', type=Path)
    relay.add_argument('--upstream', required=True)
    relay.add_argument('--port', type=int, default=0)
    relay.add_argument('--model', required=True)
    relay.add_argument('--tokens', type=int, required=True)
    relay.add_argument('--attempts', type=int, required=True)
    relay.add_argument('--until', type=float, required=True)
    relay.add_argument('--message-id-fallback', action='store_true',
                       help='use the complete provider message ID when the provider sends no request ID header')
    relay.add_argument('--tailnet', action='store_true', help='permit an explicitly authorized literal Tailnet peer')
    counters = relay.add_mutually_exclusive_group(required=True)
    counters.add_argument('--upper-bound', nargs=argparse.REMAINDER)
    counters.add_argument('--count-upstream', action='store_true')
    index = commands.add_parser('index')
    index.add_argument('directory', type=Path)
    index.add_argument('observed_session', type=Path)
    index.add_argument('--project', help='cross-check the capture against its executor registration and ticket')
    proposal = commands.add_parser('index-proposal')
    proposal.add_argument('directory', type=Path)
    proposal.add_argument('project')
    proposal.add_argument('observed_worker', type=Path)
    proposal.add_argument('--complete-coverage', action='store_true')
    proposal.add_argument('--observed-settings')
    args = parser.parse_args()
    if args.command == 'index':
        log = closed_log(args.directory)
        result = make_index(log, r.decode(args.observed_session.read_bytes()))
        if args.project is not None:
            verify_executor_capture(log, args.directory, args.project, result)
        print(r.encode(result))
        return
    if args.command == 'index-proposal':
        log = closed_log(args.directory)
        metadata = proposal_metadata(log, args.project, r.decode(args.observed_worker.read_bytes()),
                                     args.complete_coverage, args.observed_settings)
        print(r.encode(make_index(log, metadata)))
        return
    target = urlsplit(args.upstream)
    r.need(target.hostname and target.path.endswith('/v1/messages') and not target.username and not target.password
           and not target.query and not target.fragment
           and (target.scheme == 'https' or target.scheme == 'http' and
                (target.hostname in LOOPBACK_IPS or args.tailnet and is_tailnet_ip(target.hostname))),
           'invalid research destination')
    r.need(target.port is None or 0 < target.port <= 65535, 'invalid destination port')
    client_key = os.environ.get('GOAL_RSI_RELAY_CLIENT_KEY')
    key = os.environ.get('GOAL_RSI_RELAY_UPSTREAM_KEY')
    r.need(client_key and client_key != key
           and (target.scheme == 'http' and target.hostname in LOOPBACK_IPS or key),
           'expected distinct route credentials')
    counter = (partial(count_bound, target, key) if args.count_upstream
               else partial(command_bound, args.upper_bound))
    r.need(args.count_upstream or bool(args.upper_bound), 'independent input upper bound is required')
    until = r.number(args.until, 'research cutoff')
    capture = Capture(args.directory.resolve(), args.model, args.tokens, args.attempts, until,
                      counter, args.message_id_fallback)
    serve(capture, target, args.port, client_key, key)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print('RSI RESEARCH RELAY: ' + str(exc), file=sys.stderr)
        sys.exit(4)
