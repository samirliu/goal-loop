"""Read facts about a Goal Loop delivery from an admitted native transcript."""
import hashlib
import json
import math
from pathlib import Path
import re
import shlex


SHA256 = re.compile(r'[0-9a-f]{64}')
# The native answer may land just before the accepted Stop clock.
TOLERANCE = .002
SLASH = re.compile(r'<command-message>(goal-loop(?:-host:goal-loop)?)</command-message>\n'
                   r'<command-name>/\1</command-name>\n<command-args>(.*)</command-args>', re.S)
GO = re.compile(r'^GATE: GO digest=(v2-[0-9a-f]{64})\b', re.M)


def submit_package(command, project):
    words = shlex.shlex(command, posix=True, punctuation_chars=True)
    words.whitespace_split = True
    words.commenters = ''
    words.whitespace = ' \t'
    args = list(words)
    # Native callers sometimes concatenate stderr and retain the last lines.
    if args[-6:-1] == ['2', '>&', '1', '|', 'tail'] and re.fullmatch(r'-[1-9][0-9]*', args[-1]):
        del args[-6:]
    if len(args) == 10 and args[7] == '--auto':
        del args[7]
    if (len(args) != 9 or '\n' in command
            or not re.fullmatch(r'python3(?:\.\d+)?', Path(args[0]).name)
            or args[1] != '-I' or args[3:5] != ['submit', project] or not SHA256.fullmatch(args[5])
            or args[6:8] != ['deliver', '--review-note'] or not args[8].strip()):
        return None
    script = Path(args[2])
    if script.is_absolute() and script.parts[-2:] == ('scripts', 'goal_context.py'):
        return script.resolve().parents[1]


def gate_receipt(content, project, package):
    if not isinstance(content, str) or not content.strip():
        return None
    receipt = json.loads(content.strip().splitlines()[-1])
    if (receipt['version'] != 1 or receipt['project'] != project or receipt['completion_verified'] is not True
            or receipt['unresolved'] != [] or not SHA256.fullmatch(receipt['head'])):
        return None
    for name, opts in [('audit', []), ('gate', ['--check'])]:
        result = receipt['checks'][name]
        args = result['command']
        if (result['result'] != 0 or args[0] != 'bash' or args[2:] != [*opts, '--project', project]
                or Path(args[1]).resolve() != package/'scripts'/f'goal_{name}.sh'):
            return None
    artifacts = GO.findall(receipt['checks']['gate']['stdout'])
    if len(artifacts) == 1 and GO.findall(content) == artifacts:
        return artifacts[0], receipt['head']


def matches_build(package, build, names):
    # Hash install inventory as data. A path in a transcript never runs code.
    if json.loads((package/'assets/install-files.json').read_bytes()) != names:
        return False
    entries = []
    for name in sorted(names):
        path = (package/name).resolve(strict=True)
        if not path.is_relative_to(package):
            return False
        entries.append((name, hashlib.sha256(path.read_bytes()).hexdigest()))
    return hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode()).hexdigest() == build


def settlement_elapsed(admission, terminal, record):
    """Read the elapsed time from the accepted Stop clock to the settled Gate."""
    stop = record.get('stop')
    if not isinstance(stop, dict):
        return None
    at = stop.get('at')
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    submitted = admission['origin']['epoch']
    if not submitted <= at <= terminal['at']+TOLERANCE:
        return None
    elapsed = record['completed_at']-at
    return elapsed if elapsed >= 0 else None


def admitted_decisions(admission, native, metrics):
    """Bind the control run to its first native prompt independently of delivery status."""
    root = Path(admission['project'])
    folder = root/native.RECEIPT.parent
    session = admission['origin']['session']
    try:
        prompt = native.host.load(native.host.session_path(folder, 'claude', session, 'prompt'))
        binding = native.host.load(native.host.session_path(folder, 'claude', session))
        if (prompt.get('release_submission') != admission['submission']
                or prompt.get('native_transcript') != admission['native_transcript']
                or binding.get('project') != str(root) or binding.get('session') != session
                or hashlib.sha256(prompt['request'].encode()).hexdigest() != admission['request_sha256']):
            return {}
        record = native.current(root)
        if record is None:
            path = root/'.goal'/native.context.VERIFICATION_FEEDBACK
            record = native.context.verification_receipt(path.read_bytes(), strict=True)
        else:
            path = root/native.RECEIPT
        if record.get('run') != binding['run']:
            return {}
        extracted = metrics.decision_evidence(record, path)
        result = {k: extracted[k] for k in ('decisions',) if k in extracted}
        result.update({k: record[k] for k in ('diagnostic_mode', 'trial_withdrawn') if k in record})
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def registered_terminal(admission, native):
    """Read the registered desktop settlement and its native result."""
    try:
        project = Path(admission['project']).resolve(strict=True)
        record = native.current(project)
        if (not record or record['project'] != str(project) or record['state'] != 'completed'
                or record['entered'] != admission['origin']['epoch']):
            return None
        turn = record['turn']
        if (turn['session'] != admission['origin']['session'] or turn['transcript'] != admission['native_transcript']
                or hashlib.sha256(turn['prompt'].encode()).hexdigest() != admission['request_sha256']):
            return None
        terminal = native.terminal(project, record)
        gate = record['gate']
        if (not terminal or terminal != record['native'] or gate['completion_verified'] is not True
                or gate['project'] != str(project) or not SHA256.fullmatch(gate['head'])
                or gate['checks']['audit']['result'] != 0 or gate['checks']['gate']['result'] != 0
                or GO.findall(gate['checks']['gate']['stdout']) != [record['artifact']]
                or not admission['origin']['epoch'] <= terminal['at'] <= record['completed_at']):
            return None
        result = dict(native_receipt=f'{project/native.RECEIPT}#{terminal["result"]}',
                    terminal_at=record['completed_at'], artifact=record['artifact'], head=gate['head'],
                    native_answer_at=terminal['at'])
        elapsed = settlement_elapsed(admission, terminal, record)
        if elapsed is not None:
            result['settlement_seconds'] = elapsed
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None


def ordinary_terminal(admission, native, names):
    """Join an actual submit result and its final answer to the original prompt."""
    origin = admission['origin']
    project, session = admission['project'], origin['session']
    try:
        path = Path(admission['native_transcript'])
        if (not native.ID.fullmatch(session) or path.name != session+'.jsonl' or path != path.resolve()
                or path.parent.parent.name != 'projects'):
            return None
        rows = []
        with path.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'):
                    break
                row = json.loads(line)
                if (row.get('sessionId') == session and row.get('isSidechain') is False
                        and row.get('cwd') == project and row['type'] in ('user', 'assistant')):
                    rows.append(row)
        nodes = {row['uuid']: row for row in rows}
        if len(nodes) != len(rows):
            return None

        submitted = []
        for row in rows:
            if (row['type'] != 'user' or row.get('isMeta') or row.get('sourceToolAssistantUUID')
                    or abs(native.timestamp(row['timestamp'])-origin['epoch']) > 5):
                continue
            prompt = native.visible(row['message']['content'])
            expanded = SLASH.fullmatch(prompt)
            if expanded:
                prompt = '/'+expanded[1]+' '+expanded[2]
            if hashlib.sha256(prompt.encode()).hexdigest() == admission['request_sha256']:
                submitted.append(row)
        if len(submitted) != 1:
            return None
        original = submitted[0]
        for index in range(len(rows)-1, -1, -1):
            answer = rows[index]
            if (answer['type'] != 'assistant' or answer.get('isApiErrorMessage')
                    or answer['message'].get('stop_reason') != 'end_turn'
                    or not native.visible(answer['message']['content']).strip()
                    or not native.descends_from(answer, original, nodes)):
                continue
            # A tool result immediately upstream of the final reply ties the
            # observed artifact to the reply, including split reasoning rows.
            result_index = next((i for i in range(index-1, -1, -1) if rows[i].get('sourceToolAssistantUUID')), None)
            if result_index is None:
                return None
            result = rows[result_index]
            if (result['type'] != 'user' or not native.descends_from(answer, result, nodes)
                    or not native.descends_from(result, original, nodes)):
                return None
            if any(block.get('type') == 'tool_use' for row in rows[result_index+1:index+1] if row['type'] == 'assistant'
                   for block in row['message']['content'] if isinstance(block, dict)):
                return None
            call = nodes[result['sourceToolAssistantUUID']]
            if call['type'] != 'assistant' or not native.descends_from(result, call, nodes):
                return None
            returned = result['message']['content']
            if (not isinstance(returned, list) or len(returned) != 1 or returned[0].get('type') != 'tool_result'
                    or returned[0].get('is_error', False) is not False):
                return None
            [tool] = [block for block in call['message']['content']
                      if block.get('type') == 'tool_use' and block.get('name') == 'Bash'
                      and block.get('id') == returned[0].get('tool_use_id')]
            package = submit_package(tool['input']['command'], project)
            if package is None:
                return None
            receipt = gate_receipt(native.visible(returned[0]['content']), project, package)
            if receipt is None or not matches_build(package, admission['build_sha256'], names):
                return None
            artifact, head = receipt
            called, settled, ended = (native.timestamp(row['timestamp']) for row in (call, result, answer))
            if not origin['epoch'] <= called <= settled <= ended:
                return None
            return dict(native_receipt=f'{path}#{answer["uuid"]}', terminal_at=ended, artifact=artifact, head=head,
                        gate_result=result['uuid'], settlement_seconds=settled-called)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        # A current or archived transcript need not contain this completion path.
        return None
