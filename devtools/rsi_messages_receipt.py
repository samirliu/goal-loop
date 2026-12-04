#!/usr/bin/env python3
"""Reconstruct a witness body from an authorized Messages capture archive."""
import argparse
import importlib.util
from pathlib import Path
import sys

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('registry',
        Path(__file__).resolve().parents[1]/'scripts/goal_policy.py')
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)


def frames(data):
    # Only whole, blank-line-terminated SSE records describe observed events.
    # A capture can end in the middle of a UTF-8 code point.
    text = data.decode('utf-8-sig', errors='surrogateescape')
    name, lines = None, []
    for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n')[:-1]:
        if not line:
            if lines:
                event = r.decode('\n'.join(lines).encode('utf-8'))
                r.need(isinstance(event, dict) and isinstance(event.get('type'), str)
                       and name in (None, 'message', event['type']), 'invalid SSE event')
                yield event
            name, lines = None, []
        elif not line.startswith(':'):
            key, _, value = line.partition(':')
            if key == 'event':
                name = value.removeprefix(' ')
            elif key == 'data':
                lines.append(value.removeprefix(' '))


DELTA_FIELDS = {'text_delta': 'text', 'thinking_delta': 'thinking', 'signature_delta': 'signature'}


def finish_block(block, arguments):
    if arguments:
        r.need(block.get('type') == 'tool_use' and not block.get('input'), 'ambiguous tool input')
        block['input'] = r.decode(''.join(arguments))
        r.need(isinstance(block['input'], dict), 'tool input must be an object')


def extend_block(block, arguments, delta):
    kind = delta.get('type')
    if kind == 'input_json_delta':
        r.need(block.get('type') == 'tool_use' and isinstance(delta.get('partial_json'), str), 'invalid tool input delta')
        arguments.append(delta['partial_json'])
    elif kind == 'citations_delta':
        r.need(block.get('type') == 'text' and isinstance(delta.get('citation'), dict), 'invalid text citation')
        block.setdefault('citations', []).append(delta['citation'])
    else:
        r.need(kind in DELTA_FIELDS, 'unsupported content block delta')
        field = DELTA_FIELDS[kind]
        expected = 'text' if kind == 'text_delta' else 'thinking'
        r.need(block.get('type') == expected and isinstance(block.get(field, ''), str)
               and isinstance(delta.get(field), str), 'invalid content block delta')
        block[field] = block.get(field, '')+delta[field]


def messages_stream(data):
    message = None
    blocks, inputs = [], {}
    final_usage = {}
    ended = False
    for event in frames(data):
        kind = event['type']
        if kind == 'ping':
            continue
        r.need(not ended, 'event follows message_stop')
        if kind == 'error':
            return dict(type='error', error=event['error'])
        if kind == 'message_start':
            draft = event['message']
            r.need(message is None and isinstance(draft, dict) and draft.get('content') == [], 'invalid message_start')
            message = draft
            continue
        r.need(message is not None, 'SSE event predates message_start')
        if kind.startswith('content_block_'):
            index = event['index']
            r.need(type(index) is int and index >= 0, 'invalid content index')
            if kind == 'content_block_start':
                r.need(index == len(blocks) and isinstance(event['content_block'], dict), 'invalid content_block_start')
                blocks.append(event['content_block'])
                inputs[index] = []
            elif kind == 'content_block_delta':
                r.need(index in inputs, 'delta targets a closed block')
                extend_block(blocks[index], inputs[index], event['delta'])
            elif kind == 'content_block_stop':
                r.need(index in inputs, 'invalid content_block_stop')
                finish_block(blocks[index], inputs.pop(index))
            else:
                raise ValueError('unsupported SSE content event')
        elif kind == 'message_delta':
            r.need(not inputs and isinstance(event['delta'], dict), 'invalid message_delta')
            for key in ('stop_reason', 'stop_sequence'):
                if key in event['delta']:
                    message[key] = event['delta'][key]
            if 'usage' in event:
                r.need(isinstance(event['usage'], dict), 'invalid cumulative usage')
                final_usage.update(event['usage'])
        elif kind == 'message_stop':
            r.need(not inputs and isinstance(message.get('stop_reason'), str) and message['stop_reason'], 'invalid message_stop')
            ended = True
        else:
            raise ValueError('unsupported SSE message event')
    if not ended:
        return None
    usage = dict(message.get('usage') or {})
    # The output count in message_start is provisional. Only the final
    # cumulative counter can make this attempt's usage complete.
    usage.pop('output_tokens', None)
    usage.update(final_usage)
    return dict(message, content=blocks, usage=usage)


def archive_bytes(folder, name):
    if name is None:
        return None
    r.text(name, 'archive filename', 4096)
    relative = Path(name)
    path = (folder/relative).resolve(strict=True)
    r.need(not relative.is_absolute() and path.is_relative_to(folder) and path.is_file(), 'archive body is outside its capture directory')
    return path.read_bytes()


def sha(data):
    return r.sha(data) if data is not None else None


def attempt(folder, raw):
    r.fields(raw, 'id kind sent done upstream request_file response_file response_type', 'capture attempt')
    request_body = archive_bytes(folder, raw['request_file'])
    response_body = archive_bytes(folder, raw['response_file'])
    encoding = raw['response_type']
    r.need(encoding in ('sse', 'json', 'opaque') if response_body is not None else encoding is None,
           'response encoding and archived bytes differ')
    request = r.decode(request_body) if request_body is not None else None
    response = (messages_stream(response_body) if encoding == 'sse' else
                r.decode(response_body) if encoding == 'json' else None)
    r.need(request is None or isinstance(request, dict), 'invalid archived Messages request')
    r.need(response is None or isinstance(response, dict), 'invalid archived Messages response')
    return dict({key: raw[key] for key in ('id', 'kind', 'sent', 'done', 'upstream')},
                request=request, response=response, wire=dict(request_sha256=sha(request_body),
                                                              response_sha256=sha(response_body), response_type=encoding))


def witness(index):
    index = Path(index).resolve(strict=True)
    captured = r.decode(index.read_bytes())
    fields = 'v profile ticket run session coverage terminal attempts'
    fields += ''.join(' '+key for key in ('settings', 'fault', 'budget_breach') if key in captured)
    r.fields(captured, fields, 'Messages capture index')
    r.need(type(captured['v']) is int and captured['v'] == 1 and type(captured['coverage']) is bool
           and isinstance(captured['attempts'], list), 'unsupported Messages capture index')
    return dict(captured, kind='host', attempts=[attempt(index.parent, row) for row in captured['attempts']])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture_index', type=Path)
    args = parser.parse_args()
    try:
        print(r.encode(witness(args.capture_index)))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print('RSI MESSAGES RECEIPT: ' + str(exc), file=sys.stderr)
        sys.exit(4)
