"""Native (cc-haha Messages) and offline adapters for policy observations."""
import importlib.util
import os
from pathlib import Path
import re
import time

SPEC = importlib.util.spec_from_file_location('policy_registry', Path(__file__).with_name('goal_policy.py'))
registry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(registry)
need, digest = registry.need, registry.digest
NATIVE = 'cc-haha-messages'
REPLAY = 'offline-replay'
READ_POLICY_PREFIX = 'GOAL_LOOP_POLICY '
SDK_SYSTEM = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
BILLING_HEADER = re.compile(r'x-anthropic-billing-header: cc_version=[\w.]+; cc_entrypoint=cli; cch=[0-9a-f]+;')
DATE_CONTEXT = ("<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
                "# currentDate\nToday's date is YYYY-MM-DD.\n\n"
                "      IMPORTANT: this context may or may not be relevant to your tasks. You should not respond to"
                " this context unless it is highly relevant to your task.\n</system-reminder>\n\n")


def cc_haha_entry(host, context, origin, argv):
    if host['backend'] != 'claude':
        return None
    deadline, cap = host['deadline_epoch'], host['deadline_monotonic']
    if deadline is not None and cap is not None:
        deadline = min(deadline, time.time()+cap-time.monotonic())
    return dict(project=host['project'], run=host['run'], backend=host['backend'], session=host['session'],
                entry=digest(origin), deadline_epoch=deadline,
                ledger=context['binding']['head'], adapter=NATIVE,
                fresh=host['scope'] == 'host-prompt-entry' and context['next'] == 'author-contract-and-smoke'
                and context['binding']['artifact'] is None, argv=argv, origin_epoch=origin['epoch'],
                request_sha=registry.sha(host['request']) if host.get('request') else None)


def bind_entry(host, context, origin, argv, *, local_deadline):
    def resolve(config):
        adapt = ENTRY_ADAPTERS.get(config['adapter'])
        return adapt(host, context, origin, argv) if adapt else None

    return registry.bind(host['project'], resolve, local_deadline=local_deadline)


def bind_tool(host, ledger, origin, carrier, *, local_deadline):
    def resolve(config):
        entry = cc_haha_entry(host, dict(next=None, binding=dict(head=ledger)), origin, []) if config['adapter'] == NATIVE else None
        if entry is not None:
            entry.update(fresh=True, carrier=carrier)
        return entry

    return registry.bind(host['project'], resolve, local_deadline=local_deadline)


def read_policy_text(frame):
    data = registry.encode(frame).replace('<', '\\u003c').replace('>', '\\u003e')
    return READ_POLICY_PREFIX+data


def proposal_output_allowance(maximum_tokens, target=None):
    return min(5000 if target == 'E' else 3000, maximum_tokens//2)


def registered_output_allowance(reservation, maximum_tokens):
    if 'max_output_tokens' not in reservation:
        return proposal_output_allowance(maximum_tokens)
    recorded = reservation['max_output_tokens']
    allowed = proposal_output_allowance(maximum_tokens, reservation.get('target'))
    need(type(recorded) is int and recorded == allowed, 'registered proposer output allowance differs')
    return recorded


def cc_haha_research(program, endpoint, credential=None):
    from urllib.parse import urlsplit

    uri = urlsplit(endpoint)
    need(uri.hostname and not uri.username and not uri.password and not uri.query and not uri.fragment
         and (uri.scheme == 'https' or uri.scheme == 'http' and uri.hostname in ('localhost', '127.0.0.1', '::1')),
         'expected an authorized HTTPS or loopback research endpoint')
    key = credential if credential is not None else os.environ.get('ANTHROPIC_API_KEY')
    need(bool(key), 'research worker has no credentials for its registered route')

    def prepare(allocation, folder):
        output_tokens = registered_output_allowance(allocation, allocation['maximum_tokens'])
        args = [str(program), '--print', '--bare', '--tools', '', '--strict-mcp-config', '--setting-sources', '',
                '--no-session-persistence', '--disable-slash-commands', '--max-turns', '1', '--output-format', 'json',
                '--model', allocation['model'], '--session-id', allocation['session'],
                '--system-prompt', allocation['frame']['bundle']['text']]
        env = dict(PATH=os.environ.get('PATH', os.defpath), HOME=folder, TMPDIR=folder,
                   CLAUDE_CONFIG_DIR=str(Path(folder)/'config'), ANTHROPIC_API_KEY=key,
                   ANTHROPIC_BASE_URL=endpoint, CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output_tokens),
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_TELEMETRY='1')
        return args, env

    return prepare, registry.decode


def message_blocks(body, role, kind):
    return [b for m in body.get('messages', []) if m.get('role') == role
            if isinstance(m.get('content'), list) for b in m['content']
            if isinstance(b, dict) and b.get('type') == kind]


def tool_output(block):
    content = block.get('content')
    if isinstance(content, list) and len(content) == 1 and content[0].get('type') == 'text':
        content = content[0].get('text')
    if block.get('is_error') or not isinstance(content, str):
        return None
    try:
        obj = registry.decode(content)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def literal_entry(tool, argv):
    import shlex

    if tool.get('type') != 'tool_use' or tool.get('name') != 'Bash':
        return False
    tool_input = tool.get('input')
    command = tool_input.get('command') if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return False
    line, separator, rest = command.strip().partition('\n')
    if separator:
        prefix, mark, suffix = line.rpartition(" <<'")
        parts = rest.splitlines()
        if (not mark or not suffix.endswith("'") or not suffix[:-1].isidentifier()
                or not parts or parts[-1] != suffix[:-1] or suffix[:-1] in parts[:-1]):
            return False
        line = prefix
    try:
        args = shlex.split(line)
    except ValueError:
        return False
    # Flags and source path must match the execution that issued the ticket.
    # Accept normal shell quoting, including a quoted literal heredoc.
    # A different wrapper, substitution or additional command has no receipt.
    match = args == argv or (args[:1] == ['python3'] and args[1:] == argv[1:])
    return match and (line == shlex.join(args) or all(
        c not in line for c in ('$', '`', '\\', ';', '|', '&', '>', '<')))


def bootstrap_block(block, argv):
    kind = block.get('type')
    if kind in ('thinking', 'redacted_thinking'):
        return True
    if kind == 'text':
        return isinstance(block.get('text'), str) and not block['text'].strip()
    if kind != 'tool_use' or not isinstance(block.get('input'), dict):
        return False
    tool, args = block.get('name'), block['input']
    if tool == 'Skill':
        return args.get('skill') in ('goal-loop', 'goal-loop-host:goal-loop')
    if tool == 'Read' and len(argv) > 2 and isinstance(args.get('file_path'), str):
        source = Path(argv[2])
        if source.is_absolute() and source.parent.name == 'scripts' and source.name == 'goal_host.py':
            skill = source.parent.parent/'skills/goal-loop/SKILL.md'
            path = Path(args['file_path'])
            return path.is_absolute() and path.resolve() == skill.resolve()
    return False


def read_launch(block, ticket):
    """Match the native launch, including Read carriers from older desktop receipts."""
    carrier = ticket['binding']['carrier']
    name = carrier.get('tool_name', 'Read')
    args = block.get('input')
    if (block.get('type') != 'tool_use' or block.get('name') != name
            or block.get('id') != carrier['tool_use_id'] or not isinstance(args, dict)):
        return False
    target = args.get('path', '.') if name in ('Glob', 'Grep') else args.get('file_path')
    return (isinstance(target, str) and bool(target)
            and (Path(ticket['binding']['project'])/target).resolve() == Path(carrier['file']))


def read_slot(wire, launch, ticket):
    matches, frames = [], []
    name = ticket['binding']['carrier'].get('tool_name', 'Read')
    prefix = '<system-reminder>\nPostToolUse:'+name+' hook additional context: '+READ_POLICY_PREFIX
    for message in wire.get('messages', []):
        blocks = message.get('content')
        if message.get('role') != 'user' or not isinstance(blocks, list):
            continue
        local = [b for b in blocks if b.get('type') == 'tool_result' and b.get('tool_use_id') == launch]
        if local:
            matches.extend(local)
        for block in blocks:
            text = block.get('text')
            if block.get('type') == 'text' and isinstance(text, str) and text.startswith(prefix):
                try:
                    body = text.removeprefix(prefix).removesuffix('\n</system-reminder>')
                    # A first contract edit also carries the host's normal authoring instruction.
                    if name in ('Write', 'Edit'):
                        body, _, instruction = body.partition('\n')
                        if READ_POLICY_PREFIX in instruction:
                            return False
                    frame = registry.decode(body)
                except ValueError:
                    if local:
                        return False
                    continue
                if local:
                    if not text.endswith('\n</system-reminder>'):
                        return False
                    frames.append(frame)
                elif frame == ticket['frame']:
                    return False
    expected = [ticket['frame']] if ticket['frame']['bundle']['items'] else []
    return len(matches) == 1 and not matches[0].get('is_error') and frames == expected


def executor_slot(wire, launch, ticket):
    blocks = message_blocks(wire, 'user', 'tool_result')
    if not launch:
        return None
    if 'carrier' in ticket['binding']:
        return read_slot(wire, launch, ticket)
    exact = [item for item in blocks if item.get('tool_use_id') == launch]
    if len(exact) != 1 or not (obj := tool_output(exact[0])):
        return False
    host = obj.get('host')
    if not isinstance(host, dict) or host.get('run') != ticket['run'] or host.get('session') != ticket['session']:
        return False
    context = obj.get('context')
    binding = context.get('binding') if isinstance(context, dict) else None
    if not isinstance(binding, dict) or binding.get('head') != ticket['binding']['ledger']:
        return False
    frame = ticket['frame']
    if frame['bundle']['items']:
        return '_rsi' in obj and obj['_rsi'] == frame and sum(
            '_rsi' in (tool_output(item) or {}) for item in blocks) == 1
    return '_rsi' not in obj


def usage(response):
    raw = response.get('usage')
    if not isinstance(raw, dict) or not {'input_tokens', 'output_tokens'} <= raw.keys():
        return None
    parts = [raw.get(key, 0) for key in ('input_tokens', 'output_tokens', 'cache_creation_input_tokens',
                                         'cache_read_input_tokens')]
    need(all(type(n) is int and 0 <= n < 2**53 for n in parts), 'invalid Messages usage')
    return sum(parts)


def result_text(response):
    content = response.get('content')
    if response.get('stop_reason') != 'end_turn' or not isinstance(content, list) or not content:
        return None
    if any(not isinstance(block, dict) for block in content):
        return None
    *prefix, final = content
    if final.get('type') != 'text' or not isinstance(final.get('text'), str):
        return None
    if any(block.get('type') not in ('thinking', 'redacted_thinking') for block in prefix):
        return None
    return final['text']


def proposer_slot(request, ticket):
    system = request.get('system')
    parts = [b.get('text') for b in system if b.get('type') == 'text'] if isinstance(system, list) else [system]
    target = ticket['frame']['bundle']['text']
    if parts and isinstance(parts[0], str) and BILLING_HEADER.fullmatch(parts[0]):
        del parts[0]
    if parts[:1] == [SDK_SYSTEM]:
        del parts[0]
    user = [b.get('text') for b in message_blocks(request, 'user', 'text')]
    if user and isinstance(user[0], str) and re.sub(r'\b\d{4}-\d{2}-\d{2}\b', 'YYYY-MM-DD', user[0]) == DATE_CONTEXT:
        del user[0]
    binding = ticket['binding']
    output_limit = registered_output_allowance(binding, binding['max_tokens'])
    return (parts == [target] and user == [binding['prompt']] and len(request['messages']) == 1
            and not request.get('tools') and type(request.get('max_tokens')) is int
            and 0 < request['max_tokens'] <= output_limit)


def messages_archive(raw):
    wire = registry.fields(raw['wire'], 'request_sha256 response_sha256 response_type', 'original transport digests')
    for key in ('request_sha256', 'response_sha256'):
        if wire[key] is not None:
            registry.identity(wire[key], registry.SHA, key)
    need((wire['request_sha256'] is None) == (raw['request'] is None), 'original request digest differs from its availability')
    if wire['response_sha256'] is None:
        need(wire['response_type'] is None and raw['response'] is None, 'response has no original bytes')
    else:
        need(wire['response_type'] in ('json', 'sse', 'opaque') and (wire['response_type'] != 'opaque' or raw['response'] is None),
             'original response encoding differs')
    return wire


def messages_session(request, expected):
    metadata = (request or {}).get('metadata')
    user_id = metadata.get('user_id') if isinstance(metadata, dict) else None
    if not isinstance(user_id, str):
        return None
    try:
        identity = registry.decode(user_id)
    except ValueError:
        return None
    session = identity.get('session_id') if isinstance(identity, dict) else None
    return session == expected if isinstance(session, str) and session else None


def messages_observations(capture, ticket, config):
    output = []
    launch = None
    role = ticket['role']
    for raw in capture['attempts']:
        keys = 'id kind sent done request response upstream'
        registry.fields(raw, keys+' wire' if 'wire' in raw else keys, 'observed attempt')
        request = raw['request']
        response = raw['response'] or {}
        need((request is None or isinstance(request, dict)) and (raw['response'] is None or isinstance(raw['response'], dict)),
             'invalid observed Messages bodies')
        kind = raw['kind']
        complete = bool(raw['upstream'] and response.get('stop_reason'))
        early_activity = False
        if kind == 'bootstrap' and role == 'executor':
            calls = response.get('content', [])
            need(isinstance(calls, list) and all(isinstance(call, dict) for call in calls), 'invalid bootstrap content')
            argv = ticket['binding']['argv']
            if 'carrier' in ticket['binding']:
                entries = [call for call in calls if read_launch(call, ticket)]
                early_activity = any(call['type'] == 'tool_use' and call.get('name') not in ('Read', 'Glob', 'Grep')
                                     for call in calls)
            else:
                entries = [call for call in calls if literal_entry(call, argv)]
                early_activity = any(not bootstrap_block(call, argv) for call in calls if call not in entries)
            if complete and entries:
                need(launch is None and len(entries) == 1, 'entry tool launched twice')
                launch = registry.text(entries[0].get('id'), 'native launch tool ID')
            loaded = None
        elif request is not None and kind == 'business' and role == 'executor':
            loaded = executor_slot(request, launch, ticket)
        elif request is not None and kind == 'business' and role == 'proposer':
            loaded = proposer_slot(request, ticket)
        else:
            loaded = None
        attempt = dict(id=raw['id'], kind=kind, sent=raw['sent'], done=raw['done'], upstream=raw['upstream'],
                       request=digest(request) if request is not None else None, response=digest(response) if response else None,
                       loaded=loaded, complete=complete, tokens=usage(response), model=response.get('model') or (request or {}).get('model'),
                       raw_reply=result_text(response) if role == 'proposer' else None)
        if early_activity:
            attempt['activity_before_policy'] = True
        if kind in ('bootstrap', 'business'):
            session = messages_session(request, ticket['session'])
            if session is False or session is None and config['mode'] == 'live':
                attempt['session_match'] = session
        if 'wire' in raw:
            attempt['wire'] = messages_archive(raw)
        output.append(attempt)
    return output


def replay_observations(capture, ticket, _config):
    """Second wire format. Used for contract tests, not live promotion."""
    rows = []
    for native in capture['attempts']:
        registry.fields(native, 'native_id channel start finish sent body response', 'replay record')
        request, response = native['body'], native['response'] or {}
        kind = native['channel']
        if kind == 'business':
            expected = ticket['frame'] if ticket['role'] == 'proposer' or ticket['frame']['bundle']['items'] else None
            bound = request.get('goal') == ticket['run'] and request.get('conversation') == ticket['session']
            if ticket['role'] == 'proposer':
                bound = bound and request.get('prompt') == ticket['binding']['prompt']
            loaded = bound and request.get('attached_policy') == expected
        else:
            loaded = None
        rows.append(dict(id=native['native_id'], kind=kind, sent=native['start'], done=native['finish'],
                         upstream=response.get('receipt'), request=digest(request) if native['sent'] else None,
                         response=digest(response) if response else None, loaded=loaded,
                         complete=response.get('closed') is True, tokens=response.get('charged_tokens'),
                         model=request.get('model'), raw_reply=response.get('text')))
    return rows


def observe(capture, ticket, config):
    fields = 'v kind profile ticket run session attempts terminal coverage'
    fields += ''.join(' '+key for key in ('settings', 'fault', 'budget_breach') if key in capture)
    registry.fields(capture, fields, 'host witness')
    if 'settings' in capture:
        registry.identity(capture['settings'], registry.SHA, 'observed runtime settings')
    need(type(capture['v']) is int and capture['v'] == 1 and capture['kind'] == 'host',
         'unsupported host witness')
    need(all(capture[key] == ticket[key] for key in ('run', 'session'))
         and capture['profile'] == ticket['scope'] and capture['ticket'] == ticket['id'],
         'host evidence scope/session/ticket differs')
    need(type(capture['coverage']) is bool and isinstance(capture['attempts'], list), 'invalid capture coverage')
    terminal = capture['terminal']
    if terminal is not None:
        registry.fields(terminal, 'id status observed result', 'host terminal')
        registry.text(terminal['id'], 'terminal ID')
        need(terminal['status'] in ('success', 'failure', 'interrupted'), 'invalid terminal status')
        registry.number(terminal['observed'], 'terminal time')
    if 'fault' in capture:
        need(capture['fault'] in ('infrastructure', 'model-limit') and terminal is not None
             and terminal['status'] != 'success', 'invalid native failure classification')
    if 'budget_breach' in capture:
        need(capture['budget_breach'] is True, 'invalid transport budget observation')
    adapter = WIRE_ADAPTERS.get(config['adapter'])
    need(adapter is not None, 'unknown observation adapter')
    adapt, calibration_only = adapter
    need(not calibration_only or config['mode'] == 'calibration', 'observation adapter is calibration-only')
    attempts = adapt(capture, ticket, config)
    ids, requests = set(), set()
    previous = 0
    for attempt in attempts:
        call = registry.text(attempt['id'], 'attempt ID')
        need(call not in ids, 'duplicate physical attempt')
        ids.add(call)
        if attempt['upstream'] is not None:
            ab = registry.text(attempt['upstream'], 'upstream ID')
            need(ab not in requests, 'reused upstream ID')
            requests.add(ab)
        need(attempt['kind'] in ('bootstrap', 'business', 'auxiliary'), 'invalid attempt kind')
        sent = registry.number(attempt['sent'], 'send time')
        need(sent >= previous, 'attempts out of order')
        if attempt['kind'] == 'business':
            need(sent >= ticket['created'], 'business request predates its ticket')
            need(attempt['loaded'] is None or type(attempt['loaded']) is bool, 'invalid strategy observation')
        previous = sent
        if attempt['done'] is not None:
            need(registry.number(attempt['done'], 'response time') >= sent, 'response predates request')
        if attempt['tokens'] is not None:
            need(type(attempt['tokens']) is int, 'invalid token count')
            registry.number(attempt['tokens'], 'tokens')
    return attempts, terminal


ENTRY_ADAPTERS = {NATIVE: cc_haha_entry}
RESEARCH_ADAPTERS = {NATIVE: cc_haha_research}
WIRE_ADAPTERS = {NATIVE: (messages_observations, False), REPLAY: (replay_observations, True)}
