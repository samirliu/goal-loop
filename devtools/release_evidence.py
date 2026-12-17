"""Read facts about a Goal Loop delivery from an admitted native transcript."""
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shlex
import sqlite3
from contextlib import closing


SHA256 = re.compile(r'[0-9a-f]{64}')
# The native answer may land just before the accepted Stop clock.
TOLERANCE = .002
SLASH = re.compile(r'<command-message>(goal-loop(?:-host:goal-loop)?)</command-message>\n'
                   r'<command-name>/\1</command-name>\n<command-args>(.*)</command-args>', re.S)
GO = re.compile(r'^GATE: GO digest=(v2-[0-9a-f]{64})\b', re.M)


def submit_package(command, project):
    if '\n' in command:
        # Use the checker's parser, never import code from a transcript path.
        spec = importlib.util.spec_from_file_location(
            'ordinary_claim', Path(__file__).resolve().parents[1]/'scripts/goal_ordinary.py')
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        args = parser.final_close(command)
        if (args and args[4] == project and Path(project).is_absolute()
                and re.fullmatch(r'python3(?:\.\d+)?', Path(args[0]).name)):
            script = Path(args[2])
            if script.is_absolute() and script.parts[-2:] == ('scripts','goal_context.py'):
                return script.resolve().parents[1]
        return
    words = shlex.shlex(command, posix=True, punctuation_chars=True)
    words.whitespace_split = True
    words.commenters = ''
    words.whitespace = ' \t'
    args = list(words)
    cwd = None
    if len(args) >= 3 and args[0] == 'cd' and args[2] == '&&':
        cwd = Path(args[1])
        if not cwd.is_absolute() or not cwd.is_dir() or cwd != cwd.resolve():
            return None
        del args[:3]
    # Native callers sometimes bound the display. gate_receipt still requires
    # both the original GO line and the complete matching audit/Gate receipt.
    if (args[-6:-2] == ['2', '>&', '1', '|'] and args[-2] in ('head', 'tail')
            and re.fullmatch(r'-[1-9][0-9]*', args[-1])):
        del args[-6:]
    if len(args) == 10 and args[7] == '--auto':
        del args[7]
    if (len(args) != 9 or '\n' in command
            or not re.fullmatch(r'python3(?:\.\d+)?', Path(args[0]).name)
            or args[1] != '-I' or args[3] != 'submit' or not SHA256.fullmatch(args[5])
            or args[6:8] != ['deliver', '--review-note'] or not args[8].strip()):
        return None
    script, target = Path(args[2]), Path(args[4])
    if cwd is not None:
        script, target = cwd/script, cwd/target
    if (script.is_absolute() and target.is_absolute() and target.resolve() == Path(project)
            and script.parts[-2:] == ('scripts', 'goal_context.py')):
        return script.resolve().parents[1]


def receipt_package(command, project):
    if '\n' in command:
        return
    args = shlex.split(command)
    if (len(args) != 5 or shlex.join(args) != command or args[1] != '-I'
            or args[3:] != ['receipt', project] or not re.fullmatch(r'python3(?:\.\d+)?', Path(args[0]).name)):
        return
    script = Path(args[2])
    if script.is_absolute() and script.parts[-2:] == ('scripts', 'goal_context.py'):
        return script.resolve().parents[1]


def gate_receipt(content, project, package, *, standalone=False):
    if not isinstance(content, str) or not content.strip():
        return None
    lines = content.strip().splitlines()
    if len(lines) > 1 and lines[-1] == 'Shell cwd was reset to '+project:
        lines.pop()
    receipt = json.loads(lines[-1])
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
    if len(artifacts) == 1 and (standalone or GO.findall(content) == artifacts):
        return artifacts[0], receipt['head']


def package_fingerprint(package, names):
    # Hash the installation as data, including packages that predate the fingerprint CLI.
    if not isinstance(names, list) or not names or not all(isinstance(name, str) and name for name in names):
        raise ValueError('invalid install inventory')
    if len(set(names)) != len(names):
        raise ValueError('duplicate install inventory entry')
    entries = []
    for name in sorted(names):
        path = (package/name).resolve(strict=True)
        if Path(name).is_absolute() or '..' in Path(name).parts or not path.is_relative_to(package):
            raise ValueError('escaping install inventory entry')
        entries.append((name, hashlib.sha256(path.read_bytes()).hexdigest()))
    return hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode()).hexdigest()


def matches_build(package, build, names):
    return (json.loads((package/'assets/install-files.json').read_bytes()) == names
            and package_fingerprint(package, names) == build)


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


def admitted_state(admission, native):
    """Locate the ledger belonging to the original submission, including after a clear."""
    root = Path(admission['project'])
    state = root/'.goal'
    states = [state]
    history = state/'history'
    if history.is_dir() and not history.is_symlink():
        states.extend(p for p in sorted(history.iterdir()) if p.is_dir() and not p.is_symlink())
    session = admission['origin']['session']
    backend = admission['origin'].get('backend', 'claude')
    for candidate in states:
        try:
            folder = candidate/'evidence/host'
            prompt = native.host.load(native.host.session_path(folder, backend, session, 'prompt'))
            binding = native.host.load(native.host.session_path(folder, backend, session))
            if (prompt.get('release_submission') == admission['submission']
                    and prompt.get('native_transcript') == admission['native_transcript']
                    and binding['project'] == str(root) and binding['session'] == session
                    and binding['run'] == admission.get('control_run', binding['run'])
                    and (backend != 'codex' or (prompt.get('codex_turn') == admission['native_event'].get('turn_id')
                         and prompt.get('build_sha256') == admission['build_sha256']))
                    and (prompt.get('raw_request_sha256') or hashlib.sha256(prompt['request'].encode()).hexdigest())
                    == admission['request_sha256']):
                return candidate, binding
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None, None


def admitted_decisions(admission, native, metrics):
    """Bind the control run to its first native prompt independently of delivery status."""
    try:
        state, binding = admitted_state(admission, native)
        if state is None:
            return {}
        path = state/'evidence/host/desktop-delivery.json'
        if path.is_file():
            record = native.host.load(path)
        else:
            path = state/native.context.VERIFICATION_FEEDBACK
            record = (native.context.verification_receipt(path.read_bytes(), strict=True) if path.is_file()
                      else dict(run=binding['run'], observations=[], source='ordinary-verify'))
        if record.get('run') != binding['run']:
            return {}
        extracted = metrics.decision_evidence(record, path)
        result = dict(control_run=extracted['run'])
        if 'write_origins' in extracted:
            result['write_origins'] = extracted['write_origins']
        if record.get('state'):
            result['execution_state'] = record['state']
        if 'decisions' in extracted:
            result['decisions'] = extracted['decisions']
            for control_path in sorted((state/'evidence/host').glob('control-decision-*.json')):
                control = native.host.load(control_path)
                if control['run'] == extracted['run']:
                    result['decisions'].extend(metrics.decision_evidence(control, control_path)['decisions'])
            result['decisions'].sort(key=lambda item: item['at'])
            result['work'] = observed_work(state, path, record, native)
            bindings = [item['binding_interval'] for item in result['work'] if item['kind'] == 'review']
            if bindings:
                result.update(review_binding_seconds=phase_seconds(bindings, native), review_binding_receipts=bindings)
        result.update({k: record[k] for k in ('diagnostic_mode', 'trial_withdrawn') if k in record})
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def observed_policy_trial(admission, native, registry_root=None):
    """Read the existing executor ticket and verify the original host and judge packets."""
    control = admission.get('control_run')
    if not control:
        return None
    project = admission['project']
    home = registry_root or Path.home()/'.goal-loop/rsi'
    binding = home/'bindings'/(hashlib.sha256(project.encode()).hexdigest()+'.json')
    if not binding.is_file():
        return None
    trial = None
    try:
        evidence = native.host.module('goal_policy_evidence')
        reg = evidence.decode(binding.read_bytes())
        if reg['project'] != project or not re.fullmatch(r'[0-9a-f]{32}', reg['id']):
            return None
        catalog = (home/'projects'/(reg['id']+'.sqlite3')).resolve(strict=True)
        with closing(sqlite3.connect(catalog.as_uri()+'?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            rows = db.execute("SELECT id FROM ticket WHERE run=? AND role='executor'", (control,)).fetchall()
            if len(rows) != 1:
                return None
            ticket = evidence.registry.ticket(db, rows[0]['id'])
            bound = ticket['binding']
            if (ticket['session'] != admission['origin']['session'] or bound['project'] != project
                    or bound['project_id'] != reg['id'] or bound['request_sha'] != admission['request_sha256']
                    or bound['run'] != control or bound['session'] != ticket['session'] or bound['scope'] != ticket['scope']
                    or ticket['frame']['ticket'] != ticket['id']):
                return None
            config = evidence.registry.descriptor(db, ticket['scope'])
            trial = dict(ticket=ticket['id'], control_run=control, version=ticket['frame']['proposal_id'],
                         basis=str(catalog)+'#'+ticket['id'], calibration=config['mode']=='calibration',
                         in_scope=ticket['purpose']=='trial')
            if not trial['in_scope'] or ticket['phase'] != 'settled':
                return trial
            report, _, _ = evidence.verify_settlement(db, ticket, config)
            trial.update(loaded=report['loaded'], host=report['evidence']['host'], judge=report['evidence']['judge'],
                         delivery=report['outcome'])
            if not bound.get('behavior_plan'):
                return trial
            plan = evidence.read(db, bound['behavior_plan'], ticket['scope'])['body']
            if plan['proposal'] != trial['version'] or plan['parent'] != bound['active_h']:
                raise ValueError('behavior plan differs from trial')
            business = report['business'] or {}
            checks = dict(business.get('behavior_checks', {}))
            trial.update(plan=bound['behavior_plan'], effects=[])
            for extra in db.execute("SELECT digest FROM evidence WHERE ticket=? AND json_extract(body, '$.kind')='trial-effect'",
                                    (ticket['id'],)):
                ref = extra['digest']
                effect = evidence.trial_effect(evidence.read(db, ref, ticket['scope']), config, ticket)
                if effect['artifact'] == business.get('artifact'):
                    trial['effects'].append(ref)
                    for key, value in effect['behavior_checks'].items():
                        checks[key] = value if checks.get(key, value) is value else None
            trial.update({name: checks.get(key) for name, key in plan['behavior'].items()})
            return trial
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as exc:
        if trial is not None:
            trial['evidence_gap'] = str(exc)
        return trial


def phase_seconds(intervals, native):
    spans = []
    for interval in intervals:
        start, end = interval['start'], interval['end']
        if (not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end))
                or not 0 <= start <= end):
            return None
        spans.append((start, end))
    return native.host.crew.union_length(spans) if spans else None


def observed_work(state, path, record, native):
    """Project physical local checks and independently launched native reviews."""
    work = []
    seen_checks = {}
    for event in record.get('decisions', record.get('observations', [])):
        call = event.get('tool_use_id')
        if (event.get('source') != 'tool' or not call or 'observation' not in event or event.get('evidence')
                or event.get('run', record['run']) != record['run']):
            continue
        key = event.get('work_key')
        previous = seen_checks.get(key) if key else None
        started = event.get('started')
        if (previous and started is not None and previous.get('started') is not None
                and previous['started'] <= started < previous.get('at', 0) and previous['observation'] is not None):
            necessary = False
        else:
            necessary = True if key and not previous and event['observation'] is not None else None
        if key:
            seen_checks[key] = event
        work.append(dict(kind='check', id=call, necessary=necessary, basis=f'{path}#{event["id"]}'))

    external = {}
    for span_path in sorted((state/'evidence/runtime').glob('*.json')):
        try:
            span = native.host.trace.read_record(span_path)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if (span['run'] == record['run'] and span['kind'] == 'measurement'
                and re.fullmatch(r'external:AC-[0-9]+', span['label'])):
            key = (span['label'], span['artifact'], span['contract_sha256'], span['command_sha256'])
            external.setdefault(key, []).append((span['started'], span_path, span))
    for spans in external.values():
        active_until = 0
        for at, span_path, span in sorted(spans):
            overlap = at < active_until
            work.append(dict(kind='external', id=span['id'], necessary=False if overlap else None, basis=str(span_path)))
            if span['finished'] is not None:
                active_until = max(active_until, span['finished'])

    reviewers = {}
    for ticket in sorted((state/'evidence/host').glob('attempt-*.json')):
        try:
            attempt = native.host.load(ticket)
            review = attempt.get('review')
            if (review and attempt['run'] == record['run'] and attempt.get('call_id')
                    and attempt.get('agent_id')):
                runtime = state/'evidence/runtime'/(attempt['trace']+'.json')
                span = native.host.trace.read_record(runtime) if runtime.is_file() else {}
                if span and span.get('run') != record['run']:
                    span = {}
                key = native.host.store._hash(native.host.store._encode(review))
                reviewers.setdefault(key, []).append((ticket, attempt, span))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    for attempts in reviewers.values():
        valid = []
        for ticket, attempt, span in sorted(attempts, key=lambda item: item[2].get('started') or 0):
            at = span.get('started')
            equivalent = at is not None and any(done <= at for done in valid)
            necessary = False if equivalent else (True if len(attempts) == 1 else None)
            result = attempt.get('review_result') or {}
            verified = result.get('bound_at') if result.get('verdicts') else result.get('recorded_at')
            interval = dict(start=span.get('finished'), end=verified, basis=str(ticket),
                            trace=str(state/'evidence/runtime'/(attempt['trace']+'.json')))
            work.append(dict(kind='review', id=attempt['call_id'], necessary=necessary, basis=str(ticket),
                             binding_interval=interval))
            observations = result.get('coverage', []) + result.get('verdicts', [])
            if verified is not None and observations and all(row.get('verdict') == 'PASS' for row in observations):
                valid.append(verified)
    return work


def codex_rows(path, native, *, command_events=False):
    """Read the root rollout only. Hooks and exported rollouts share a native turn id."""
    meta, turn = None, None
    with Path(path).open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            data = row.get('payload') or {}
            kind = row.get('type')
            if kind == 'session_meta':
                if meta or data.get('parent_thread_id') or not Path(path).name.endswith('-'+data['id']+'.jsonl'):
                    return
                meta = data
            elif not meta:
                return
            elif kind == 'event_msg' and data.get('type') == 'task_started':
                turn = data.get('turn_id') or (data.get('turn_attribution') or {}).get('turn_id')
            elif kind == 'turn_context':
                if turn and turn != data['turn_id']:
                    return
                turn = data['turn_id']
                meta = dict(meta, cwd=data['cwd'])
            elif turn and kind in ('response_item', 'event_msg'):
                if kind == 'response_item' and data.get('type') in ('task_complete', 'turn_aborted'):
                    continue  # Only a host lifecycle event can close a turn.
                if (command_events and kind == 'event_msg' and data.get('type') == 'item_completed'
                        and data.get('thread_id') == meta['id'] and data.get('turn_id') == turn
                        and data.get('item', {}).get('type') in ('CommandExecution', 'FileChange')):
                    yield dict(uuid=turn, session=meta['id'], cwd=meta['cwd'], timestamp=row['timestamp'],
                               data=data, native_item=True)
                    continue
                if kind == 'event_msg' and data.get('type') not in ('task_complete', 'turn_aborted'):
                    continue
                if kind == 'event_msg' and data.get('turn_id') != turn:
                    return
                yield dict(uuid=turn, session=meta['id'], cwd=meta['cwd'], timestamp=row['timestamp'], data=data)
                if kind == 'event_msg':
                    turn = None


def codex_request(row, native):
    data = row['data']
    if data.get('type') != 'message' or data.get('role') != 'user':
        return
    text = ''.join(item['text'] for item in data['content'] if item.get('type') == 'input_text')
    args = native.host.module('goal_codex').arguments(text)
    if args and native.host.module('goal_commands').prompt_action('/goal-loop '+args) is None:
        return hashlib.sha256(text.encode()).hexdigest()


def codex_exec_gate(event, admission, native, names, state, binding, opened, recorded):
    """Join a nested shell execution to the hook that accepted its actual tool ID."""
    item = event['item']
    project = admission['project']
    argv = item.get('command')
    if (item['type'] != 'CommandExecution' or item.get('source') != 'unified_exec_startup'
            or item.get('status') != 'completed'
            or type(item.get('exit_code')) is not int or item['exit_code'] != 0
            or item.get('cwd') not in (project, Path(project).as_uri())
            or not isinstance(argv, list) or len(argv) != 3
            or argv[0] not in ('/bin/zsh', '/bin/bash', '/bin/sh') or argv[1] not in ('-c', '-lc')
            or not isinstance(argv[2], str) or 'goal_context.py' not in argv[2]):
        return
    command = argv[2]
    standalone = receipt_package(command, project)
    package = standalone or (submit_package(command, project) if '|' not in command.partition('\n')[0] else None)
    if not package or not matches_build(package, admission['build_sha256'], names):
        return
    receipt = gate_receipt(item['aggregated_output'], project, package, standalone=bool(standalone))
    if not receipt:
        return
    artifact, head = receipt
    first, last = event['started_at_ms'], event['completed_at_ms']
    if (type(first) is not int or type(last) is not int
            or not (opened-TOLERANCE)*1000 <= first <= last <= (recorded+TOLERANCE)*1000):
        return
    accepted = native.host.load(state/'evidence/host'/('accepted-'+binding['run']+'.json'))
    at = accepted['at']
    if (not isinstance(item['id'], str) or not item['id'] or accepted['call'] != item['id']
            or accepted['backend'] != 'codex' or accepted['session'] != admission['origin']['session']
            or accepted['run'] != binding['run'] or accepted['build_sha256'] != admission['build_sha256']
            or (accepted['artifact'], accepted['head']) != receipt
            or type(at) not in (int, float) or not at >= last/1000-TOLERANCE):
        return
    return dict(artifact=artifact, head=head, gate_at=last/1000, gate_result=item['id'],
                settlement_seconds=(last-first)/1000, accepted_at=at)


def codex_terminal(admission, native, names):
    """Bind one successful foreground submit to its native command, result and final answer."""
    try:
        state, binding = admitted_state(admission, native)
        path = Path(admission['native_transcript'])
        turn = admission['native_event']['turn_id']
        project = admission['project']
        if state is None or not binding.get('codex_hooks') or path.resolve() != path:
            return None
        original = False
        pending = {}
        wrapper = nested = None
        gate = None
        later = False
        for row in codex_rows(path, native, command_events=True):
            if row['uuid'] != turn or row['session'] != admission['origin']['session'] or row['cwd'] != project:
                continue
            data = row['data']
            at = native.timestamp(row['timestamp'])
            kind = data.get('type')
            if request := codex_request(row, native):
                if original or request != admission['request_sha256']:
                    return None
                original = True
            elif not original:
                continue
            elif kind == 'turn_aborted':
                return dict(status='interrupted', terminal_at=at, native_receipt=f'{path}#{turn}')
            elif row.get('native_item'):
                # exec can display arbitrary text. Only the host's inner command
                # and the plugin's separate checksummed receipt establish a Gate.
                later = bool(gate or nested)
                if wrapper:
                    candidate = codex_exec_gate(data, admission, native, names, state, binding, wrapper[1], at)
                    if candidate:
                        if nested or (gate and candidate['gate_result'] == gate['gate_result']):
                            return None
                        nested, later = candidate, False
            elif kind in ('function_call', 'custom_tool_call'):
                later = bool(gate or nested)
                if kind == 'custom_tool_call' and data.get('name') == 'exec' and data.get('status') == 'completed':
                    if wrapper or at < admission['origin']['epoch'] or not data.get('call_id'):
                        return None
                    wrapper = data['call_id'], at
                elif data.get('name') in ('functions.exec_command', 'exec_command', 'shell_command'):
                    args = json.loads(data['arguments'])
                    command = args.get('cmd', args.get('command', ''))
                    # The native shell can echo the previous exit status. Bind
                    # both the literal suffix and its result, never a pipeline.
                    echo = re.search(r';\s*echo "([Ee][Xx][Ii][Tt])=\$\?"\s*$', command)
                    literal = command[:echo.start()] if echo else command
                    standalone = receipt_package(literal, project)
                    package = standalone
                    if not package and 'goal_context.py' in literal and '|' not in literal.partition('\n')[0]:
                        package = submit_package(literal, project)
                    if package:
                        pending[data['call_id']] = (at, package, echo[1] if echo else None, bool(standalone))
            elif kind == 'custom_tool_call_output' and wrapper and data.get('call_id') == wrapper[0]:
                if nested:
                    if nested.pop('accepted_at') > at+TOLERANCE:
                        return None
                    gate, nested = nested, None
                wrapper = None
            elif kind == 'function_call_output' and data['call_id'] in pending:
                call = data['call_id']
                started, package, echo, standalone = pending.pop(call)
                gate = None
                output = data['output']
                if not isinstance(output, str) or not re.search(r'(?m)^Process exited with code 0$', output.split('\nOutput:\n')[0]):
                    continue
                parsed = native.host.module('goal_codex').shell_result(dict(tool_response=output))
                if not parsed or parsed[1] or not matches_build(package, admission['build_sha256'], names):
                    continue
                result = parsed[0].rstrip()
                if echo:
                    result, _, status = result.rpartition('\n')
                    if status != echo+'=0':
                        continue
                receipt = gate_receipt(result, project, package, standalone=standalone)
                if receipt and admission['origin']['epoch'] <= started <= at:
                    artifact, head = receipt
                    gate = dict(artifact=artifact, head=head, gate_at=at, gate_result=call, settlement_seconds=at-started)
                    later = False
            elif kind == 'task_complete':
                if not gate or pending or wrapper or not (data.get('last_agent_message') or '').strip() or at < gate['gate_at']:
                    return None
                if later and not unchanged_since_gate(native, project, gate['artifact'], gate['head'], gate['gate_at']):
                    return None
                return dict(gate, terminal_at=at, native_answer_at=at, native_receipt=f'{path}#{turn}',
                            terminal_binding='unchanged-since-gate' if later else 'direct')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, native.store.StoreError):
        return None


def native_prompt_rows(path, native):
    if Path(path).name.startswith('rollout-'):
        for index, row in enumerate(codex_rows(path, native)):
            if request := codex_request(row, native):
                yield index, row, request
        return
    with Path(path).open('rb') as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            if (row.get('type') != 'user' or row.get('isMeta') or row.get('sourceToolAssistantUUID')
                    or row.get('isSidechain') is not False or not row.get('uuid')):
                continue
            text = native.visible(row['message']['content'])
            if expanded := SLASH.fullmatch(text):
                text = '/'+expanded[1]+' '+expanded[2]
            if not text.strip():
                continue
            match = re.match(r'^\s*/(?:goal-loop|goal-loop-host:goal-loop)\s+(\S.*)$', text, re.S)
            goal = bool(match and match[1].split()[0] not in ('status', 'pause', 'clear', 'check', 'recover',
                        'doctor', 'help', 'resume', 'continue', '继续'))
            yield offset, row, hashlib.sha256(text.encode()).hexdigest() if goal else None


def intake_coverage(scope, receipts, native):
    """Match original native user records by ID or by the position captured before append."""
    if scope is None:
        return dict(complete=None, observed=None, matched=None, rate=None, missing=[], unmatched=sorted(receipts))
    paths, projects = scope['transcripts'], {str(Path(p).resolve()) for p in scope['projects']}
    start, end = scope['started_at'], scope['observed_through']
    if not paths or not projects or not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or end < start:
        raise ValueError('native intake scope needs transcripts, projects and an observation interval')
    observed, positions = {}, {}
    for name in paths:
        path = Path(name).resolve(strict=True)
        positions[str(path)] = []
        for offset, row, request in native_prompt_rows(path, native):
            event = (str(path), row['uuid'])
            positions[str(path)].append((offset, event))
            at = native.timestamp(row['timestamp'])
            if request and row.get('cwd') in projects and start <= at <= end:
                observed[event] = request
    left = set(observed)
    unmatched = []
    for identity, receipt in receipts.items():
        path = receipt['native_transcript']
        native_event = receipt.get('native_event') or {}
        key = (path, native_event.get('turn_id'))
        offset = native_event.get('offset')
        if not native_event.get('turn_id') and type(offset) is int and offset >= 0:
            key = next((event for pos, event in positions.get(path, ()) if pos >= offset), None)
        if key in left and observed[key] == receipt['request_sha256']:
            left.remove(key)
        else:
            unmatched.append(identity)
    matched = len(observed)-len(left)
    return dict(complete=not left and not unmatched, observed=len(observed), matched=matched,
                rate=matched/len(observed) if observed else None,
                missing=[f'{path}#{event}' for path, event in sorted(left)], unmatched=sorted(unmatched))


def native_first_work(admission, native, until=None):
    """Count procedure-only tool turns and time a verified project action in the admitted native turn."""
    path = Path(admission['native_transcript'])
    session, submitted = admission['origin']['session'], admission['origin']['epoch']
    project = Path(admission['project']).resolve()
    started, turns, result, waits = {}, {}, {}, {}
    last = None
    try:
        goals = [(offset, row, digest) for offset, row, digest in native_prompt_rows(path, native) if digest]
        event = admission.get('native_event') or {}
        candidates = [(offset, row) for offset, row, digest in goals if row.get('sessionId') == session
                      and digest == admission['request_sha256'] and (row['uuid'] == event.get('turn_id')
                      or type(event.get('offset')) is int and offset >= event['offset']
                      or not event and abs(native.timestamp(row['timestamp'])-submitted) <= 5)]
        if not candidates or not event and len(candidates) != 1:
            return {}
        start = candidates[0][0]
        end = next((offset for offset, row, _ in goals if offset > start and row.get('sessionId') == session), None)
        with path.open('rb') as stream:
            stream.seek(start)
            while end is None or stream.tell() < end:
                line = stream.readline()
                if not line.endswith(b'\n'):
                    break
                row = json.loads(line)
                if (row.get('sessionId') != session or row.get('isSidechain') is not False
                        or not isinstance(row.get('message'), dict)):
                    continue
                at = native.timestamp(row['timestamp'])
                if at < submitted or until is not None and at > until:
                    continue
                last = max(at, last or at)
                content = row['message'].get('content')
                if not isinstance(content, list):
                    continue
                for item in content:
                    if item.get('type') == 'tool_use':
                        inputs = item.get('input') or {}
                        target = inputs.get('file_path', inputs.get('path', '.'))
                        name = item.get('name')
                        kind = 'other'
                        if name == 'wait_agent' or name == 'TaskOutput' and inputs.get('block', True) is True:
                            waits[item['id']] = dict(start=at, end=None, basis=f'{path}#{item["id"]}')
                        if name in ('Read', 'Edit', 'Write', 'Glob', 'Grep') and isinstance(target, str):
                            absolute = (Path(row.get('cwd', str(project)))/target).resolve()
                            if absolute.is_relative_to(project) and '.goal' not in absolute.relative_to(project).parts:
                                kind = 'business'
                        elif name == 'Bash' and isinstance(inputs.get('command'), str):
                            command = inputs['command']
                            if re.search(r'\bgoal_(?:context|commands|host)\.py[\x22\x27]?\s+(?:show|status|enter|begin)\b', command):
                                kind = 'procedure'
                            elif not re.search(r'\bgoal_\w+\.(?:py|sh)\b|(?:^|/)\.goal\b', command):
                                kind = 'business'
                        message = row['message'].get('id') or row['uuid']
                        turns.setdefault(message, []).append((kind, item['id']))
                        if kind == 'business':
                            started[item['id']] = at
                    elif item.get('type') == 'tool_result':
                        call = item.get('tool_use_id')
                        if call in waits and waits[call]['end'] is None:
                            waits[call]['end'] = at
                        if call in started and not item.get('is_error') and 'first_work_seconds' not in result:
                            result.update(first_work_seconds=at-submitted, first_work_started_seconds=started[call]-submitted,
                                          first_work_receipt=f'{path}#{call}')
        procedures = [f'{path}#{msg}' for msg, calls in turns.items() if all(kind == 'procedure' for kind, _ in calls)]
        if waits:
            result.update(waiting_receipts=list(waits.values()), waiting_seconds=phase_seconds(waits.values(), native))
        if turns:
            result.update(protocol_only_turns=len(procedures), protocol_receipts=procedures)
        if last is not None:
            result['observed_seconds'] = last-submitted
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def registered_terminal(admission, native):
    """Read the registered desktop settlement and its native result."""
    try:
        project = Path(admission['project']).resolve(strict=True)
        state, binding = admitted_state(admission, native)
        path = state/'evidence/host/desktop-delivery.json' if state is not None else project/native.RECEIPT
        record = native.host.load(path)
        if (not record or record['project'] != str(project) or record['state'] != 'completed'
                or record['entered'] != admission['origin']['epoch']):
            return None
        turn = record['turn']
        if turn['session'] != admission['origin']['session']:
            if state is None or record['run'] != binding['run']:
                return None
            resumed = native.host.load(native.host.session_path(state/'evidence/host', 'claude', turn['session']))
            if resumed['run'] != binding['run'] or resumed['project'] != str(project):
                return None
        elif (turn['transcript'] != admission['native_transcript']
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
        result = dict(native_receipt=f'{path}#{terminal["result"]}',
                    terminal_at=record['completed_at'], artifact=record['artifact'], head=gate['head'],
                    native_answer_at=terminal['at'], gate_at=record['completed_at'])
        elapsed = settlement_elapsed(admission, terminal, record)
        if elapsed is not None:
            result['settlement_seconds'] = elapsed
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None


def interrupted_terminal(admission, native):
    """Attribute a failed native session to its last recorded interruption, without asserting delivery."""
    try:
        state, binding = admitted_state(admission, native)
        if state is None:
            return None
        session = admission['origin']['session']
        transcript = Path(admission['native_transcript'])
        member = native.native_member(transcript, session)
        if not member or member.get('state') not in ('failed', 'stopped'):
            return None
        path = state/'evidence/host/desktop-delivery.json'
        if path.is_file():
            record = native.host.load(path)
            if (record['run'] != binding['run'] or record['turn']['session'] != session
                    or record['state'] == 'completed'):
                return None
        latest = None
        for row in native.native_rows(transcript):
            if (row.get('sessionId') == session and row.get('isSidechain') is False
                    and row.get('type') in ('assistant', 'user') and not row.get('isMeta')):
                latest = row
        if (not latest or latest['type'] != 'user' or not latest.get('uuid')
                or latest['message']['content'] != [dict(type='text', text='[Request interrupted by user]')]):
            return None
        ended = native.timestamp(latest['timestamp'])
        if ended >= admission['origin']['epoch']:
            return dict(native_receipt=f'{transcript}#{latest["uuid"]}', terminal_at=ended, status='interrupted')
    except (ValueError, TypeError, KeyError, OSError):
        return None


def unchanged_since_gate(native, project, artifact, head, settled):
    """Attest an older Gate only while its ledger and on-disk product still witness that delivery."""
    root = Path(project)
    state = root/'.goal'
    if native.store.verify_views(state) != head or (state/'store/commits/current').stat().st_ctime > settled:
        return False
    digest = native.gate(root, '--digest', None)
    if digest['result'] != 0 or digest['stdout'].strip() != artifact:
        return False

    def unreadable(error):
        raise error

    # Check directory metadata as well, to cover removals and renames. Reading
    # files or writing host memory outside the project leaves this witness intact.
    if root.stat().st_ctime > settled or (root/'.git').is_file():
        return False
    for folder, dirs, files in os.walk(root, onerror=unreadable):
        if Path(folder) == root and '.goal' in dirs:
            dirs.remove('.goal')
        if any((Path(folder)/name).lstat().st_ctime > settled for name in [*dirs, *files]):
            return False
    return True


def parallel_result(native, call, tool_id, replies, answer):
    if len(replies) != 1 or replies[0].get('parentUuid') != call['uuid']:
        return False
    reply = replies[0]
    blocks = reply['message']['content']
    return (isinstance(blocks, list) and len(blocks) == 1 and blocks[0].get('type') == 'tool_result'
            and blocks[0].get('tool_use_id') == tool_id
            and native.timestamp(call['timestamp']) <= native.timestamp(reply['timestamp']) <= native.timestamp(answer['timestamp']))


def submitted_gate(native, answer, original, nodes, project):
    """Walk this answer's native parent chain and account for every intervening tool call."""
    current = answer
    visited, returned = set(), set()
    returned_messages = set()
    by_call = {}
    for node in nodes.values():
        if node['type'] == 'user' and (source := node.get('sourceToolAssistantUUID')):
            by_call.setdefault(source, []).append(node)
    later_tools = False
    while current['uuid'] != original['uuid'] and current['uuid'] not in visited:
        visited.add(current['uuid'])
        blocks = current['message']['content']
        if current['type'] == 'user' and current.get('sourceToolAssistantUUID'):
            call = nodes[current['sourceToolAssistantUUID']]
            if call['type'] != 'assistant' or not isinstance(blocks, list):
                return None
            requested = {item['id']: item for item in call['message']['content'] if item.get('type') == 'tool_use'}
            for reply in blocks:
                if reply.get('type') != 'tool_result':
                    return None
                tool = requested[reply['tool_use_id']]
                returned.add(tool['id'])
                if call['message'].get('id'):
                    returned_messages.add(call['message']['id'])
                if tool.get('name') == 'Bash':
                    command = tool['input']['command']
                    if 'goal_context.py' not in command:
                        continue
                    standalone = receipt_package(command, project)
                    package = standalone or submit_package(command, project)
                    if package:
                        if (len(requested) != 1 or len(blocks) != 1 or reply.get('is_error', False) is not False
                                or not native.descends_from(current, call, nodes)):
                            return None
                        return call, current, reply, package, later_tools, command if standalone else None
        elif current['type'] == 'assistant' and isinstance(blocks, list):
            for block in blocks:
                if block.get('type') == 'tool_use':
                    if block['id'] not in returned:
                        # cc-haha can return tools from one assistant message on sibling branches.
                        # The bound call and its unique direct reply must both precede this answer.
                        if (current['message'].get('id') not in returned_messages
                                or not parallel_result(native, current, block['id'], by_call.get(current['uuid'], []), answer)):
                            return None
                    later_tools = True
        elif current['type'] == 'user' and not current.get('isMeta'):
            return None
        current = nodes[current['parentUuid']]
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
        project_dir = Path(project)
        anchors = {value for value in (project, admission.get('launcher')) if isinstance(value, str)}
        directories = dict.fromkeys(anchors, True)
        with path.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'):
                    break
                row = json.loads(line)
                if (row.get('sessionId') != session or row.get('isSidechain') is not False
                        or row.get('type') not in ('user', 'assistant')):
                    continue
                cwd = row.get('cwd')
                if not isinstance(cwd, str):
                    continue
                if cwd not in directories:
                    directory = Path(cwd)
                    directories[cwd] = directory.is_relative_to(project_dir) and directory.resolve() == directory
                if directories[cwd]:
                    rows.append(row)
        nodes = {row['uuid']: row for row in rows}
        if len(nodes) != len(rows):
            return None

        submitted = []
        for row in rows:
            if (row['cwd'] not in anchors or row['type'] != 'user' or row.get('isMeta') or row.get('sourceToolAssistantUUID')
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
            if (answer['cwd'] not in anchors or answer['type'] != 'assistant' or answer.get('isApiErrorMessage')
                    or answer['message'].get('stop_reason') != 'end_turn'
                    or not native.visible(answer['message']['content']).strip()
                    or not native.descends_from(answer, original, nodes)):
                continue
            gate = submitted_gate(native, answer, original, nodes, project)
            if gate is None:
                return None
            call, result, returned, package, later_tools, standalone = gate
            receipt = gate_receipt(native.visible(returned['content']), project, package, standalone=bool(standalone))
            if receipt is None or not matches_build(package, admission['build_sha256'], names):
                return None
            artifact, head = receipt
            called, settled, ended = (native.timestamp(row['timestamp']) for row in (call, result, answer))
            if not origin['epoch'] <= called <= settled <= ended:
                return None
            if standalone:
                # A read-only receipt command can be a status query. Only its
                # actual delivery claim can complete the original native turn.
                state, binding = admitted_state(admission, native)
                if not state:
                    return None
                accepted = native.host.load(state/'evidence/host'/('accepted-'+binding['run']+'.json'))
                if (accepted['backend'] != 'claude' or accepted['session'] != session
                        or accepted['run'] != binding['run'] or accepted['call'] != returned['tool_use_id']
                        or accepted['build_sha256'] != admission['build_sha256']
                        or (accepted['artifact'], accepted['head']) != receipt
                        or accepted['command'] != hashlib.sha256(standalone.encode()).hexdigest()
                        or not called-TOLERANCE <= accepted['at'] <= ended+TOLERANCE):
                    return None
            if later_tools and not unchanged_since_gate(native, project, artifact, head, settled):
                return None
            return dict(native_receipt=f'{path}#{answer["uuid"]}', terminal_at=ended, artifact=artifact, head=head,
                        gate_at=settled, native_answer_at=ended,
                        gate_result=result['uuid'], settlement_seconds=settled-called,
                        terminal_binding='unchanged-since-gate' if later_tools else 'direct')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, native.store.StoreError):
        # A current or archived transcript need not contain this completion path.
        return None
