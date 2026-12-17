"""Host observations for independent reviews of ordinary native tasks."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import time


# Only look at project paths actually named by the request or the work plan.
NAME = re.compile(r'(?<![\w./:@~-])(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)+(?![\w/@-])')
PLAN = re.compile(r'^- \[[ x]\] T\d+\b[^\n]*?\bfiles[=:] *([^|\n]+)', re.M)

# Static text followed by the shell's actual last exit status, with no expansion
# other than $?. Keep the label so the native last line must match literally.
STATUS_ECHO = re.compile(r'(.+?);[ \t]*echo[ \t]+(?:"([A-Za-z0-9 _.:=-]*)\$\?"|([A-Za-z0-9_.:=-]*)\$\?)')


def local_name(name):
    return isinstance(name, str) and name and all(
        part and not part.startswith('.') for part in name.split('/')) and '\\' not in name and '\x00' not in name


def hashes(root, names, *, signatures=None, sizes=None, identities=None):
    result = {}
    # The native prompt hook also starts the user's task. Bound optional file I/O
    # even when the original request mentions a very large data set.
    remaining = 32 * 1024 * 1024
    remaining_lines = 256
    for name in sorted(set(names)):
        if not local_name(name):
            continue
        path = root/name
        try:
            info = path.lstat()
            if path.resolve() != path or not stat.S_ISREG(info.st_mode):
                result[name] = 'unobserved'
                continue
            if info.st_size > remaining:
                result[name] = 'unobserved-size'
                continue
            remaining -= info.st_size
            with path.open('rb') as stream:
                checksum = hashlib.sha256()
                left = info.st_size
                small = bytearray() if signatures is not None and remaining_lines and left <= 32768 else None
                while left and (chunk := stream.read(min(131072, left))):
                    checksum.update(chunk)
                    if small is not None:
                        small.extend(chunk)
                    left -= len(chunk)
                result[name] = 'unobserved-change' if left or stream.read(1) else checksum.hexdigest()
                if sizes is not None and result[name] != 'unobserved-change':
                    sizes[name] = info.st_size
                if identities is not None and result[name] != 'unobserved-change':
                    identities[name] = [info.st_dev, info.st_ino, info.st_ctime_ns]
                if small and b'\x00' not in small and result[name] != 'unobserved-change':
                    # Hash physical lines from the same read as the file digest.
                    lines = bytes(small).splitlines(keepends=True)
                    if len(lines) <= remaining_lines:
                        signatures[name] = [hashlib.sha256(line).hexdigest() for line in lines]
                        remaining_lines -= len(lines)
        except FileNotFoundError:
            result[name] = 'missing' if path.resolve(strict=False) == path else 'unobserved'
        except (OSError, RuntimeError):
            result[name] = 'unobserved'
    return result


# Match a complete literal before scanning prose for simple filenames.
QUOTED = re.compile(r"""`[^`\n]+`|"[^"\n]+"|(?<!\w)'[^'\n]+'(?!\w)|“[^”\n]+”|「[^」\n]+」|『[^』\n]+』|«[^»\n]+»|‘[^’\n]+’""")


def request_names(request):
    """Keep explicit multiword paths intact. Never infer an unquoted boundary from the filesystem."""
    names = []

    def collect(match):
        raw = match[0]
        name = raw[1:-1]
        prefix = request[max(0, match.start()-32):match.start()]
        command = re.search(r'(?:\b(?:run|execute|command)|运行|执行|命令)[:：]?\s*$', prefix, re.I)
        if raw[0] == '`' and command and re.match(r'\./[\w./-]+\s', name):
            return raw
        # Reject the whole invalid literal before looking for a suffix.
        # Otherwise "../draft notes.txt backup" nominates an unrelated notes.txt.
        if not local_name(name):
            return ' '
        if not re.search(r'\.[\w-]+$', name):
            return raw
        if ' ' not in name and (NAME.fullmatch(name) or not re.fullmatch(r'[\w/.+()-]+',name)):
            return raw
        if command or raw[0] == '`' and re.match(r'(?:python(?:3(?:\.\d+)?)?|node|bash|sh|zsh|ruby|perl|php)\s', name):
            return raw
        if len(name) < 256 and name == name.strip() and name.isprintable():
            names.append(name)
        return ' '

    plain = QUOTED.sub(collect, request)
    return [*NAME.findall(plain), *names]


def initial(root, request, *, signatures=None, identities=None):
    quoted = [name for name in re.findall(r'`([^`\n]+)`', request)
              if len(name) < 256 and local_name(name) and (root/name).is_file()]
    return hashes(root, [*request_names(request), *quoted], signatures=signatures, identities=identities)


def preserves_source(request):
    return bool(re.search(r'\b(?:preserve|retain|unchanged|keep|do not change)\b|保留|不变|不改|保持', request, re.I))


def project_files(root):
    """Complete names for a small business tree, or unknown. Never walk private trees."""
    pending, names, count, size = [root], [], 0, 0
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if path in (root/'.goal',root/'.git'):
                        continue
                    count += 1
                    name = path.relative_to(root).as_posix()
                    size += len(os.fsencode(name))
                    if (count>128 or size>4096 or not local_name(name) or not name.isprintable()
                            or entry.is_symlink()):
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        names.append(name)
                    else:
                        return None
    except (ValueError,OSError):
        return None
    return sorted(names)


def entry(root, request):
    # Do not collect line signatures for unrelated work. A full baseline is
    # never copied into the ledger, including for a preservation request.
    lines = {} if preserves_source(request) else None
    result = dict(initial_files=initial(root, request, signatures=lines))
    if re.search(r'\bonly\b|\bno (?:extra|other|additional)\b|只(?:能|允许)|仅|其他文件',request,re.I):
        if (names := project_files(root)) is not None:
            result['initial_inventory'] = names
    if lines:
        result['initial_lines'] = lines
    return result


def bind_review_files(root, header, record, names):
    # Compare two observations of the same named file. A shifted line
    # can be matched only when its exact bytes are unique on both sides.
    original = record.get('initial_lines') or {}
    current = {} if original else None
    versions = hashes(root, names, signatures=current)
    header['review_files'] = versions
    initial = record.get('initial_files') or {}
    same, shifted = {}, {}
    for name, lines in (current or {}).items():
        if (name not in original or versions[name] == initial.get(name)
                or not re.fullmatch('[a-f0-9]{64}', initial.get(name) or '')):
            continue
        matches = [n for n,(old,new) in enumerate(zip(original[name],lines),1) if old == new]
        if matches:
            same[name] = matches
        before, after = Counter(original[name]), Counter(lines)
        unique = {value:i for i,value in enumerate(original[name],1) if before[value] == after[value] == 1}
        pairs = [[unique[value],i] for i,value in enumerate(lines,1) if value in unique and unique[value] != i]
        if pairs:
            shifted[name] = pairs
    if same:
        header['same_lines'] = same
    if shifted:
        header['shifted_lines'] = shifted


def record_path(root, run):
    return root/'.goal/evidence/host'/('ordinary-process-'+run+'.json')


def scope_files(root, record, request):
    names = set(record['initial_files'] if record['initial_files'] is not None else request_names(request))
    plan = root/'.goal/work-plan.md'
    if plan.is_file() and not plan.is_symlink():
        for row in PLAN.findall(plan.read_text()):
            names.update(name.strip() for name in row.split(',') if local_name(name.strip()))
    return names


def check_source(root, request, command, *, draft_hint=False):
    if not isinstance(command, str) or not command.strip() or command.strip() != command:
        return None
    contract = root/'.goal/goal.md'
    if contract.is_file() and not contract.is_symlink():
        text = contract.read_text()
        # A draft may guide the controller to the mapped smoke command. Never
        # use it as a verified check source for review or attribution.
        approval = r'^approved: PENDING$' if draft_hint else r'^approved: [0-9a-f]{6,}'
        if re.search(approval, text, re.M):
            for identity, check in re.findall(r'^- (AC-\d+)\s*\|[^\n]*?\|\s*check:\s*`([^`\n]+)`', text, re.M):
                if check == command:
                    return identity
    # Exact quoted command, or an unquoted full command introduced in prose.
    if command not in request:
        return None
    literal = re.escape(command)
    # "Run CHECK once against the starter" is a common baseline instruction.
    # Require prose after the adverb so it cannot stand in for an omitted flag.
    boundary = (r'(?=$|[,;.!?。，；\n]|\s+(?:before|after|then|and)\b'
                r'|\s+(?:once|again)\s+(?:against|before|after|to)\b)')
    instruction = (
        r'(?:(?:\brun|\bexecute)\s+'
        r'(?:(?:the|this)\s+(?:(?:frozen|public|original|baseline|acceptance|registered)\s+){0,3}'
        r'(?:check|command)\s*:?\s+)?|运行\s*|执行\s*)')
    if ('`'+command+'`' in request or re.search(
            instruction+literal+boundary, request, re.I)):
        return 'original request'
    return None


def check_binding(root, request, native):
    if not isinstance(native, str):
        return None
    command_line = native
    # The desktop may show the original same-project cd prefix to the hook
    # while stripping it for native permissions. Match only the literal root.
    prefix = 'cd '+shlex.quote(str(root))+' && '
    if native.startswith(prefix):
        command_line = native[len(prefix):]
    # The outer shell exits with echo's status. Only its literal report of $?
    # can establish the original check's exit; an arbitrary suffix cannot.
    if wrapped := STATUS_ECHO.fullmatch(command_line):
        command = wrapped[1].rstrip()
        source = check_source(root, request, command) or check_source(root, request, native)
        if source:
            return dict(command=command, source=source, native_command=native, status_prefix=wrapped[2] or wrapped[3] or '')
        return None
    source = check_source(root, request, command_line)
    if not source:
        return None
    binding = dict(command=command_line, source=source)
    if command_line != native:
        binding['native_command'] = native
    return binding


def observation(root, session, payload, record, binding):
    """Native callback only. Record no stdout, file contents or unpaired check result."""
    event, name = payload['hook_event_name'], payload['tool_name']
    call = payload.get('tool_use_id')
    inputs = payload.get('tool_input') or {}
    if (not isinstance(call, str) or not call or not isinstance(inputs, dict)
            or payload.get('transcript_path') != session['review_transcript']
            or not isinstance(payload.get('cwd'), str) or Path(payload['cwd']).resolve() != root
            or payload.get('agent_id') is not None):
        return
    command = inputs.get('command')
    if name != 'Bash' and not isinstance(inputs.get('file_path'), str):
        return
    if any(e['tool_use_id'] == call and e.get('session', record['session']) == session['session'] for e in record['events']):
        return False
    names = scope_files(root, record, session['request'])
    response = payload.get('tool_response')
    response = response if isinstance(response, dict) else {}
    error = (event == 'PostToolUseFailure' or payload.get('is_error') or response.get('is_error')
             or response.get('isError') or response.get('success') is False or response.get('interrupted')
             or response.get('exitCode', 0) != 0 or response.get('exit_code', 0) != 0)
    if event == 'PostToolUse' and (payload.get('tool_response') is None or response.get('backgroundTaskId')
                                   or response.get('background_task_id')):
        return
    if name == 'Bash':
        # A run may span native sessions. Legacy call IDs belong to the
        # recording session, even when an ID itself looks like a JSON pair.
        if not record.get('scoped_pending'):
            record['pending'] = {json.dumps([record['session'], k]): v for k, v in record['pending'].items()}
            record['scoped_pending'] = True
        key = json.dumps([session['session'], call])
        pending = record['pending']
        if event == 'PreToolUse':
            if key not in pending:
                pending[key] = dict(binding, started=time.time(), before=hashes(root, names))
                return True
            return
        start = pending.get(key)
        # The host may echo either spelling of an actual updatedInput.
        # Do not infer an alias from a wrapper seen only in the result.
        if (not start or not isinstance(command, str)
                or command not in (start.get('native_command', start['command']), start.get('rewritten_from'))):
            return
        del pending[key]
        row = dict(start, type='check', after=hashes(root, names),
                   outcome='tool-error' if error else 'returned')
        row.pop('rewritten_from', None)
        if event == 'PostToolUseFailure' and 'status_prefix' not in start and not payload.get('is_interrupt'):
            # A native failure envelope may name the process exit. Never
            # extract it from arbitrary stdout, or convert a failure to PASS.
            detail = payload.get('error')
            if isinstance(detail, str) and (match := re.match(r'^Exit code ([1-9]\d{0,2})(?:\r?\n|$)', detail)):
                if int(match[1]) <= 255:
                    row['exit_code'] = int(match[1])
        if 'status_prefix' in start and not error:
            stdout = response.get('stdout')
            last_line = stdout.rstrip('\r\n').rsplit('\n', 1)[-1] if isinstance(stdout, str) else ''
            marker = re.fullmatch(re.escape(start['status_prefix'])+r'(0|[1-9][0-9]{0,2})', last_line)
            if marker and (code := int(marker[1])) <= 255:
                row.update(exit_code=code, outcome='tool-error' if code else 'returned')
            else:
                row['outcome'] = 'unknown'
    else:
        target = Path(payload['cwd'])/inputs['file_path']
        if target.is_relative_to(Path(payload['cwd'])):
            target = root/target.relative_to(Path(payload['cwd']))
        if not target.is_relative_to(root) or (relative := target.relative_to(root).as_posix()) not in names or error:
            return
        sha = hashes(root, [relative]).get(relative)
        if not sha or not re.fullmatch('[a-f0-9]{64}', sha):
            return
        row = dict(type='write', path=relative, sha256=sha)
    row.update(session=session['session'], tool_use_id=call, at=time.time())
    record['events'].append(row)
    record['basis'] = semantic_digest(record['events'])
    return True


def semantic_digest(events):
    # Ignore receipt IDs, elapsed time, and repeat observations of identical bytes.
    # A transition back to earlier file bytes is a new observed write.
    facts, seen, latest = [], set(), {}
    for row in events:
        if row['type'] == 'write':
            if latest.get(row['path']) == row['sha256']:
                continue
            latest[row['path']] = row['sha256']
            seen.clear()
            facts.append(['write', row['path'], row['sha256']])
        elif row['outcome'] != 'unknown':
            fact = [row[k] for k in ('command', 'before', 'after', 'outcome')]
            if 'exit_code' in row:
                fact.append(row['exit_code'])
            key = json.dumps(fact, sort_keys=True)
            if key not in seen:
                seen.add(key)
                facts.append(fact)
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest() if facts else None


def review_rows(record, scope):
    return [dict(type='binding', run=record['run'], session=record['session'], contract=scope['contract'],
                 artifact=scope['artifact'], initial_files=record['initial_files'],
                 scope='Named project files at prompt entry and check boundaries. A null baseline is unknown. Writes are successful native '
                       'Edit/Write returns. Shell and worker writes can be unobserved. Times are Unix seconds.'),
            *({key: event[key] for key in ('type','session','tool_use_id','at','path','sha256','started',
                                            'before','after','command','source','outcome','exit_code') if key in event}
              for event in record['events'] if event['type'] in ('write','check'))]
