"""Translate native Codex inputs and receipts at the host boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys

MENTION = re.compile(r'^\s*(?:\$(?:goal-loop:)?goal-loop|\[\$(?:goal-loop:)?goal-loop\]\([^\n)]+\))(?=\s|$)')
PATCH_PATH = re.compile(r'^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$', re.M)
NAMED_SPAWN = ('collaboration.spawn_agent', 'collaborationspawn_agent')
SPAWN = ('spawn_agent', *NAMED_SPAWN)
# Codex CLI exposes wait_agent to the model and reports its qualified name to hooks.
NAMED_WAIT = ('collaboration.wait_agent', 'collaborationwait_agent')
WAIT = ('wait', 'wait_agent', 'multi_agent_v1wait_agent', *NAMED_WAIT,
        'collaboration.list_agents', 'collaborationlist_agents')
LITERAL = r"""(?:[\w./:+@%,=-]+|'[^'\n\x00]*'|"[^"$`\\!\n\x00]*")"""


def arguments(prompt):
    match = MENTION.match(prompt) if isinstance(prompt, str) else None
    return prompt[match.end():].strip() if match else None


def review_name(ticket):
    """A one-use named dispatch handle, independent of the private message transport."""
    return 'glr_' + hashlib.sha256(('goal-review-v1:' + ticket).encode()).hexdigest()[:28]


def private_spawn(name, tool):
    """Recognize the named transport. Its opaque message is never proof of authorization."""
    return (name in NAMED_SPAWN and isinstance(tool, dict)
            and set(tool) == {'task_name', 'fork_turns', 'message'} and tool['fork_turns'] == 'none'
            and isinstance(tool['task_name'], str) and re.fullmatch(r'glr_[0-9a-f]{28}', tool['task_name'])
            and isinstance(tool['message'], str)
            and re.fullmatch(r'gAAAA[A-Za-z0-9_-]{80,}={0,2}', tool['message']) is not None)


def child_task(root, payload):
    """Recover a named child's routing identity from its native session header only."""
    source, agent = payload.get('transcript_path'), payload.get('agent_id')
    if not isinstance(source, str) or not isinstance(agent, str) or not agent:
        return None
    profile = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').resolve()
    path = Path(source)
    try:
        if (not path.is_absolute() or path.is_symlink() or not path.resolve().is_relative_to(profile/'sessions')
                or not path.name.endswith('-'+agent+'.jsonl') or not path.is_file()):
            return None
        with path.open('rb') as stream:
            header = json.loads(stream.readline(256 * 1024))
        meta = header['payload']
        spawn = meta['source']['subagent']['thread_spawn']
        if (header['type'] == 'session_meta' and meta['id'] == agent and Path(meta['cwd']).resolve() == root
                and spawn['parent_thread_id'] == payload.get('session_id')
                and meta['agent_path'] == spawn['agent_path'] and isinstance(meta['agent_path'], str)):
            return meta['agent_path']
    except (KeyError, TypeError, ValueError, OSError):
        pass
    return None


def body(value):
    """Decode the native tool output, including a single text content block."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict) and 'text' in value[0]:
        value = value[0]['text']
    if isinstance(value, dict) and 'content' in value and not any(
            k in value for k in ('agent_id', 'status', 'exit_code', 'exitCode')):
        value = value['content']
        if isinstance(value, list):
            return body(value)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def shell_result(payload):
    """Keep command stdout verbatim, even when the business file itself is JSON."""
    result = payload.get('tool_response')
    if isinstance(result, dict):
        if result.get('session_id') is not None and result.get('exit_code') is None:
            return None
        code = result.get('exit_code', result.get('exitCode'))
        output = result.get('output', result.get('stdout', result.get('content')))
        failed = result.get('is_error') is True or result.get('isError') is True or (type(code) is int and code != 0)
        if isinstance(output, list) and len(output) == 1 and isinstance(output[0], dict):
            output = output[0].get('text')
        if not isinstance(output, str):
            return output, failed
        result = output
    else:
        failed = False
    if isinstance(result, str):
        meta, divider, output = result.partition('\nOutput:\n')
        if not divider:
            meta, divider, output = result.partition('\nFinal output:\n')
        if re.search(r'(?m)^Process running with session ID ', meta):
            return None
        code = re.search(r'(?m)^Process exited with code (\d+)\s*$', meta)
        return (output if divider and code else result), failed or bool(code and int(code[1]))
    return result, failed


def normalized(payload):
    name = payload.get('tool_name')
    if name in ('Bash', 'functions.exec_command', 'exec_command', 'shell_command'):
        inputs = payload.get('tool_input')
        if isinstance(inputs, dict):
            inputs = dict(inputs)
            if 'cmd' in inputs and 'command' not in inputs:
                inputs['command'] = inputs.pop('cmd')
            payload = dict(payload, tool_name='Bash', tool_input=inputs)
        if payload.get('hook_event_name') == 'PostToolUse':
            result = shell_result(payload)
            if result is None:
                return dict(payload, hook_event_name='CommandInFlight')
            output, failed = result
            payload = dict(payload, tool_response=output, is_error=failed)
            if failed:
                payload['hook_event_name'] = 'PostToolUseFailure'
    return payload


def patch_text(payload):
    if payload.get('tool_name') not in ('apply_patch', 'functions.apply_patch'):
        return ''
    patch = payload.get('tool_input')
    if isinstance(patch, dict):
        patch = patch.get('command', patch.get('input', patch.get('patch')))
    return patch if isinstance(patch, str) else ''


def patch_paths(payload):
    """Guard every declared target. A mixed shell patch is never proof of an edit."""
    source = patch_text(payload)
    if source:
        return PATCH_PATH.findall(source)
    tool = payload.get('tool_input')
    if payload.get('tool_name')!='Bash' or not isinstance(tool,dict):
        return []
    command = tool.get('command')
    if not isinstance(command,str) or 'apply_patch' not in command or '*** Begin Patch' not in command:
        return []
    base = Path(tool.get('workdir') or '.')
    paths = []
    # Keep tails, moves and multiple patches visible to the guard. The narrower
    # evidence_tool parser below alone decides if an operation is attributable.
    for line in command.splitlines():
        if match := re.match(r'\s*cd[ \t]+('+LITERAL+r')[ \t]*(?:&&|;|$)',line):
            base /= shlex.split(match[1])[0]
        if match := PATCH_PATH.fullmatch(line.strip()):
            paths.append(str(base/match[1].strip()))
    return paths


def business_patch(patch):
    """A work-plan checkbox can share the native edit with exactly one business file."""
    patch = patch.rstrip('\n')
    headers = list(PATCH_PATH.finditer(patch))
    if len(headers) != 2 or not patch.startswith('*** Begin Patch\n') or not patch.endswith('*** End Patch'):
        return patch
    for i, header in enumerate(headers):
        if header[0] != '*** Update File: .goal/work-plan.md':
            continue
        end = headers[1].start() if i == 0 else patch.rindex('*** End Patch')
        hunk = patch[header.end():end].strip('\n').splitlines()
        if hunk and hunk[0].startswith('@@') and all(line.startswith(('@@',' ','+','-')) for line in hunk):
            return patch[:header.start()]+patch[end:]
    return patch


def project_read(root, tool, inputs, *, allowed=None):
    """Permit canonical file reads for a ticketed reviewer using Codex's shell or image viewer."""
    if not isinstance(inputs, dict):
        return False
    listing = False
    if tool in ('view_image', 'functions.view_image'):
        names = [inputs.get('path')]
    elif tool == 'Bash':
        command = inputs.get('command')
        if not isinstance(command, str):
            return False
        try:
            argv = shlex.split(command)
        except ValueError:
            return False
        if not argv or (shlex.join(argv) != command.strip()
                        and not re.fullmatch(LITERAL+r'(?:[ \t]+'+LITERAL+r')*', command.strip())):
            return False
        if argv[0] in ('cat', '/bin/cat') and len(argv) > 1:
            # Ticketed readers may request line numbers on a single file.
            # Keep controller byte attribution in evidence_tool unchanged.
            names = argv[2:] if allowed is not None and len(argv) == 3 and argv[1] == '-n' else argv[1:]
        elif argv[0] in ('ls', '/bin/ls'):
            listing = True
            names = argv[2:] if argv[1:2] and argv[1] in ('-1', '-a', '-l', '-la', '-al') else argv[1:]
            names = names or ['.']
        else:
            return False
    else:
        return False
    cwd = Path(inputs.get('workdir') or root)
    return (cwd.is_absolute() and cwd.resolve().is_relative_to(root)
            and all(isinstance(n, str) and n and not n.startswith('-') and (cwd/n).resolve().is_relative_to(root)
                    and (allowed is None or allowed((cwd/n).resolve()))
                    and ((cwd/n).is_dir() if listing else (cwd/n).is_file()) for n in names))


def evidence_tool(root, payload):
    """Map unambiguous native operations to the existing byte-checked method observer."""
    name, inputs = payload.get('tool_name'), payload.get('tool_input')
    if name == 'Bash' and isinstance(inputs, dict):
        command = inputs.get('command')
        numbered = re.fullmatch(r'(?:/bin/)?cat[ \t]+-n[ \t]+('+LITERAL+r')', command.strip()) if isinstance(command, str) else None
        if numbered:
            plain = dict(inputs, command='cat '+numbered[1])
            if project_read(root, name, plain):
                path = Path(inputs.get('workdir') or root)/shlex.split(numbered[1])[0]
                translated = dict(payload, tool_name='Read', tool_input={'file_path':str(path)})
                if isinstance(payload.get('tool_response'), str):
                    lines = [re.fullmatch(r' *([0-9]+)\t(.*)', line) for line in payload['tool_response'].splitlines()]
                    if not all(match and int(match[1]) == i for i, match in enumerate(lines, 1)):
                        return payload
                    translated['tool_response'] = '\n'.join(match[2] for match in lines)
                return translated
    if name == 'Bash' and project_read(root, name, inputs):
        argv = shlex.split(inputs['command'])
        if len(argv) == 2 and argv[0] in ('cat', '/bin/cat'):
            path = Path(inputs.get('workdir') or root)/argv[1]
            return dict(payload, tool_name='Read', tool_input={'file_path': str(path)})
    patch = business_patch(patch_text(payload))
    if name == 'Bash' and isinstance(inputs, dict) and isinstance(inputs.get('command'), str):
        # A native shell patch supplies exact bytes only when expansion is impossible.
        cmd = inputs['command'].strip()
        cwd = Path(inputs.get('workdir') or root)
        cd = re.match(r'cd[ \t]+('+LITERAL+r')[ \t]*(?:&&|;|\n)\s*', cmd)
        if cd:
            cwd = cwd/shlex.split(cd[1])[0]
            cmd = cmd[cd.end():]
        heredoc = re.fullmatch(r"""apply_patch[ \t]+<<[ \t]*(?P<quote>['"]?)(?P<tag>[A-Za-z_][A-Za-z_0-9]*)(?P=quote)\n"""
                               r"(?P<body>\*\*\* Begin Patch\n.+?\n\*\*\* End Patch)\n(?P=tag)"
                               r"(?:\n(?P<tail>.*))?", cmd, re.S)
        if (heredoc and cwd.resolve() == root and '\n'+heredoc['tag']+'\n' not in heredoc['body']
                and (heredoc['quote'] or not re.search(r'[$`\\]', heredoc['body']))):
            product = business_patch(heredoc['body'])
            paths = PATCH_PATH.findall(product)
            tail = heredoc['tail'] or ''
            echo_product = re.match(r'cat[ \t]+(?:-n[ \t]+)?('+LITERAL+r')(?=$|\n|[ \t]*&&)', tail)
            if len(paths) == 1 and echo_product and root/shlex.split(echo_product[1])[0] == root/paths[0]:
                tail = re.sub(r'^(?:[ \t]*&&[ \t]*|\n)', '', tail[echo_product.end():])
            run = verification_tail(root, tail) if tail else None
            if len(paths) == 1 and (not tail or run):
                patch = product
                if run:
                    payload = dict(payload, enclosed_verification=run)
    paths = PATCH_PATH.findall(patch)
    lines = patch.splitlines()
    if len(paths) != 1 or len(lines) < 4 or lines[0] != '*** Begin Patch' or lines[-1] != '*** End Patch':
        return payload
    if lines[1].startswith('*** Add File: ') and all(line.startswith('+') for line in lines[2:-1]):
        content = ''.join(line[1:]+'\n' for line in lines[2:-1])
        return dict(payload, tool_name='Write', tool_input={'file_path': paths[0], 'content': content})
    if lines[1].startswith('*** Update File: ') and lines[2].startswith('@@'):
        hunk = lines[3:-1]
        if hunk and all(line.startswith((' ', '+', '-')) for line in hunk):
            old = ''.join(line[1:]+'\n' for line in hunk if not line.startswith('+'))
            new = ''.join(line[1:]+'\n' for line in hunk if not line.startswith('-'))
            if old and old != new:
                return dict(payload, tool_name='Edit',
                            tool_input={'file_path': paths[0], 'old_string': old, 'new_string': new})
    return payload


def verification_tail(root, tail):
    """Only the installed verifier on this project, optionally printing its exit status."""
    # Printing a literal label and $? leaves the verifier's recorded decision intact.
    # The exit code of echo/printf itself never establishes a successful business check.
    tail = re.sub(r""";[ \t]*(?:echo[ \t]+(?:"[\w .:=-]*\$\?"|[\w.:=-]*\$\?)"""
                  r"""|printf[ \t]+'[\w .:=-]*%[sd]\\n'[ \t]+\$\?)$""", '', tail)
    if not re.fullmatch(LITERAL+r'(?:[ \t]+'+LITERAL+r')+', tail):
        return None
    argv = shlex.split(tail)
    if (len(argv) in (6,7) and argv[1:5] == ['-I', str(Path(__file__).with_name('goal_context.py')),
                                             'verify', str(root)] and argv[6:] in ([], ['--auto'])
            and Path(argv[0]).resolve() == Path(sys.executable).resolve() and re.fullmatch('[0-9a-f]{32}', argv[5])):
        return argv[5]
    return None


def wait_results(payload):
    """Yield only explicit terminal states from a parent wait. A timeout or prose is not a return."""
    if payload.get('tool_name') not in WAIT or payload.get('agent_id'):
        return
    result = body(payload.get('tool_response'))
    if isinstance(result, dict):
        states = result.get('status', result.get('agentsStates', result.get('agents')))
    else:
        states = result
    if isinstance(states, list):
        pairs = ((row.get('agent_name'), row.get('agent_status')) for row in states if isinstance(row, dict))
    elif isinstance(states, dict):
        pairs = states.items()
    else:
        return
    for agent, state in pairs:
        if not isinstance(agent, str) or not isinstance(state, dict):
            continue
        if isinstance(state.get('completed'), str):
            yield agent, 'completed', state['completed']
        elif state.get('status') == 'completed' and isinstance(state.get('message'), str):
            yield agent, 'completed', state['message']
        else:
            for failure in ('errored', 'failed', 'interrupted', 'cancelled'):
                if failure in state or state.get('status') == failure:
                    yield agent, failure, None
                    break
