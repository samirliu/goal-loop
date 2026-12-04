#!/usr/bin/env python3
"""Run and verify the public baseline attached to a reserved desktop entry."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time


RECORD = '.goal-rsi-entry-baseline.json'
MARKER = 'PUBLIC_BASELINE_AT_ENTRY'


def context_for(report):
    return f'{MARKER} ' + json.dumps(report, ensure_ascii=False, separators=(',', ':'))


def verify(observation, command, starter, witness):
    if not isinstance(observation, dict) or not isinstance(observation.get('report'), dict):
        raise ValueError('invalid public baseline receipt')
    prefix = f'{MARKER} '
    context = observation.get('context')
    tool = observation.get('tool')
    if (not isinstance(tool, str) or not tool or observation.get('session') != witness['session']
            or observation.get('program_sha256') != starter or not isinstance(context, str)
            or not context.startswith(prefix) or json.loads(context[len(prefix):]) != observation['report']
            or type(observation.get('at')) not in (float, int)):
        raise ValueError('public baseline receipt differs from the reserved native session or starter')
    expected = f'<system-reminder>\nPostToolUse:Bash hook additional context: {context}\n</system-reminder>'
    for attempt in witness['attempts']:
        messages = (attempt['request'] or {}).get('messages', [])
        contents = [message['content'] for message in messages if isinstance(message['content'], list)]
        matches = [(message, block) for message in contents for block in message
                   if block.get('type') == 'tool_result' and block.get('tool_use_id') == tool]
        if not matches:
            continue
        calls = [block for message in contents for block in message
                 if block.get('type') == 'tool_use' and block.get('id') == tool]
        entry_result, reply = matches[0]
        attached = [block for block in entry_result if block.get('type') == 'text' and MARKER in block.get('text', '')]
        if (len(matches) == len(calls) == len(attached) == 1 and not reply.get('is_error')
                and calls[0]['name'] == 'Bash' and calls[0]['input'].get('command') == command
                and attached[0]['text'] == expected and observation['at'] <= attempt['sent']):
            return dict(observation, first_request=attempt['id'], request_sha256=attempt['wire']['request_sha256'])
        break
    raise ValueError('no matched public baseline in the first native request after entry')


def main():
    scripts, checkout, entry, starter = sys.argv[1:]
    root = Path(checkout).resolve(strict=True)
    sys.path.insert(0, scripts)
    import goal_host as host

    event = json.load(sys.stdin)
    if (event.get('hook_event_name') != 'PostToolUse'
            or event.get('tool_name') != 'Bash'
            or event.get('tool_input', {}).get('command') != entry
            or Path(event.get('cwd', '')).resolve() != root):
        return {}
    project, folder = host.folder(root)
    session = host.identity(event.get('session_id'))
    host.active(folder, project, session, 'claude')
    program = root/'cli.py'
    if sha256(program.read_bytes()).hexdigest() != starter:
        return {}
    try:
        stream = (root/RECORD).open('x')
    except FileExistsError:
        return {}
    with stream:
        command = ['python3', '-I', 'public-check.py', 'cli.py', 'public-checks.json']
        result = subprocess.run(command, cwd=root, capture_output=True, timeout=8)
        if result.returncode not in (0, 1) or sha256(program.read_bytes()).hexdigest() != starter:
            raise ValueError('the public checker did not return a read-only baseline')
        report = json.loads(result.stdout)
        context = context_for(report)
        json.dump(dict(at=time.time(), session=session, tool=event.get('tool_use_id'),
                       program_sha256=starter, exit=result.returncode, report=report,
                       context=context), stream, ensure_ascii=False)
        stream.write('\n')
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': context}}


if __name__ == '__main__':
    print(json.dumps(main(), ensure_ascii=False))
