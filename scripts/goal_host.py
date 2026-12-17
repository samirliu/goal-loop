#!/usr/bin/env python3
"""Opt-in host receipts over existing crew, runner and runtime observations.

Explicit bridge calls wrap native host tools; this module neither dispatches
agents nor installs hooks. Native hooks consume stdin JSON when installed by
the user. Local receipts are trusted telemetry, never acceptance authority.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import select
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True


def module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


if __name__ == '__main__':
    module('goal_python').prepare()


crew, trace = module('goal_crew'), module('goal_trace')
budget, store = crew.budget, crew.store
history = module('goal_review_history')
require = crew.require
TOKEN = re.compile(r'^([0-9a-f]{32}):([0-9a-f]{32})$')
HEADER = re.compile(r'^GOAL_HOST_TICKET ([0-9a-f]{32}:[0-9a-f]{32})(?:\n|$)')
REVIEW_ROLE = 'goal-loop-host:goal-checker-req'
TERMINAL = {'completed': ('returned', 0), 'errored': ('failed', 1), 'failed': ('failed', 1),
            'interrupted': ('cancelled', 130), 'cancelled': ('cancelled', 130)}
ERRORS = (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, store.StoreError)


def identity(value):
    require(isinstance(value, str) and bool(value) and '\0' not in value and '\n' not in value,
            'invalid host identity')
    return value


def folder(project, create=False):
    root = Path(project).resolve(strict=True)
    path = root / '.goal'
    require(path.is_dir() and not path.is_symlink(), 'missing/invalid goal directory')
    for part in ('evidence', 'host'):
        path = path / part
        require(not path.is_symlink(), 'symlink host directory refused')
        if create:
            path.mkdir(exist_ok=True)
        require(path.is_dir(), 'missing host directory')
    return root, path


def safe(path):
    require(not path.is_symlink(), 'symlink host record refused')
    return path


def record_bytes(value):
    return store._encode(dict(payload=value, sha256=store._hash(store._encode(value))))


def save(path, value):
    safe(path)
    store._atomic(path, record_bytes(value))


def load(path):
    safe(path)
    obj = json.loads(path.read_bytes())
    require(isinstance(obj, dict) and set(obj) == {'payload', 'sha256'}
            and obj['sha256'] == store._hash(store._encode(obj['payload'])), 'host receipt checksum mismatch')
    require(isinstance(obj['payload'], dict) and obj['payload'].get('version') == 1, 'invalid host receipt version')
    return obj['payload']


def goal_control(root):
    path = safe(Path(root)/'.goal'/store.CONTROL_FILE)
    if not path.exists():
        return None
    value = load(path)
    require(set(value) == {'version', 'project', 'run', 'mode', 'updated'}
            and value['project'] == str(Path(root).resolve()) and value['mode'] in ('active', 'paused')
            and (value['run'] is None or isinstance(value['run'], str) and re.fullmatch(r'[0-9a-f]{32}', value['run']))
            and type(value['updated']) in (int, float) and math.isfinite(value['updated']), 'invalid goal control receipt')
    return value


@contextlib.contextmanager
def locked(project, create=False):
    root, path = folder(project, create)
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        end = time.monotonic() + 2
        while True:
            try:
                store.fcntl.flock(fd, store.fcntl.LOCK_EX | store.fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise ValueError('host receipt busy; retry without dispatch')
                time.sleep(.005)
        yield root, path
    finally:
        os.close(fd)


def session_path(path, backend, session, prefix='session'):
    return path / (prefix + '-' + store._hash(store._encode([identity(backend), identity(session)])) + '.json')


def archived_session(state, backend, session):
    name = session_path(state, backend, session).name
    return any((state/'history').glob('*/evidence/host/'+name))


def origin_prompt(root, run):
    """Only the prompt actually adopted by this runner can supply its initial evidence."""
    origin = run.get('origin') or {}
    if origin.get('kind') != 'prompt':
        return {}
    target = safe(session_path(root/'.goal/evidence/host', origin['backend'], origin['session'], 'prompt'))
    if not target.exists():
        return {}
    prompt = load(target)
    require(prompt.get('project') == str(root) and prompt.get('origin') == origin,
            'original prompt does not match this project and run')
    return prompt


def method_sources(root, path, backend, session, run, payload, *, initial, generation=None):
    """Keep a bounded index of initial native returns outside the execution-map revision."""
    name = payload.get('tool_name')
    event = payload.get('hook_event_name')
    reading = initial and (name == 'Read' and event == 'PostToolUse'
                           or backend == 'codex' and name == 'Bash'
                           and event in ('PostToolUse', 'PostToolUseFailure'))
    writing = not initial and name in ('Edit', 'Write') and event == 'PreToolUse'
    if not (reading or writing) or payload.get('agent_id') or not payload.get('transcript_path'):
        return payload
    marker = session_path(path, backend, session, 'method-reads')
    if writing and not marker.is_file():
        return payload
    observed = []
    if reading:
        inputs = payload.get('tool_input')
        if (name == 'Bash' and isinstance(inputs, dict) and isinstance(inputs.get('command'), str)
                and 'goal_context.py' in inputs['command']):
            # The execution map and stamp receipts are not business sources.
            return payload
        methods = module('goal_methods')
        receipt = methods.initial_read(root, payload) if name == 'Read' else methods.initial_display(payload)
        observed = [receipt] if receipt else []
        if not observed:
            return payload
    # The writer publishes an atomic checksummed snapshot. A business edit only reads it.
    with (locked(root) if reading else contextlib.nullcontext()):
        control = goal_control(root)
        if (control or {}).get('mode') == 'paused':
            return payload
        owner = [run, backend, session, payload['transcript_path'], generation, control]
        saved = load(marker) if marker.is_file() else {}
        reads = saved.get('reads', []) if saved.get('owner') == owner else []
        if writing:
            return dict(payload, _initial_method_reads=reads)
        seen = {row['read'] for row in reads}
        returned = [entry for entry in observed if entry['read'] not in seen]
        if returned:
            save(marker, dict(version=1, owner=owner, reads=(reads+returned)[:8]+(reads+returned)[8:][-8:]))
            if name == 'Read' and not any(r.get('path') == receipt['path'] for r in reads):
                return dict(payload, _source_observation=receipt)
    return payload


def capture(backend, session, kind):
    return dict(backend=identity(backend), session=identity(session), kind=kind,
                epoch=time.time(), monotonic=time.monotonic(), boot=budget.boot_identity())


def publish_release_receipt(intake, name, value):
    """Publish one immutable first receipt even if two hook processes replay the event."""
    target = safe(intake/name)
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix='.intake-', dir=intake) as pending:
            staged = Path(pending)/'receipt.json'
            save(staged, value)
            with contextlib.suppress(FileExistsError):
                os.link(staged, target)
                store._fsync_dir(intake)
    return load(target)


def observed_build():
    """Diagnostics must not prevent a goal from starting in a partial installation."""
    try:
        return module('goal_install').fingerprint()['sha256']
    except (*ERRORS, RuntimeError):
        return None


def record_release_submission(directory, root, native, origin, prompt, turn_id, *, launcher=None):
    """Record an enrolled native submission before goal initialization can fail."""
    intake = Path(directory).resolve(strict=True)
    require(intake.is_dir() and not intake.is_relative_to(root), 'release intake must be outside the project')
    request = store._hash(prompt.encode())
    try:
        transcript_position = native.stat().st_size
    except FileNotFoundError:
        transcript_position = 0
    event = dict(turn_id=turn_id) if isinstance(turn_id, str) and turn_id else dict(offset=transcript_position)
    submission = store._hash(store._encode([origin['session'], str(native), event, request]))
    name = 'submission-'+submission+'.json'
    if not safe(intake/name).is_file():
        build = module('goal_install').fingerprint()['sha256']
        receipt = dict(version=1, submission=submission, project=str(root), launcher=str(launcher or root),
                       native_transcript=str(native), native_event=event, origin=origin,
                       request_sha256=request, build_sha256=build)
        publish_release_receipt(intake, name, receipt)
    return submission


def release_binding(root, prompt, bound):
    submission = prompt.get('release_submission')
    if submission is None:
        return
    require(re.fullmatch(r'[0-9a-f]{64}', submission), 'invalid release submission')
    intake = module('goal_host_config').release_intake(backend=bound['backend'])
    if intake is None:
        return
    original = load(intake/('submission-'+submission+'.json'))
    require(original['origin'] == prompt['origin'] and original['native_transcript'] == prompt['native_transcript']
            and original['request_sha256'] == (prompt.get('raw_request_sha256') or store._hash(prompt['request'].encode())),
            'release binding does not match the first prompt')
    binding = dict(version=1, submission=submission, project=str(root), control_run=bound['run'],
                   native_transcript=original['native_transcript'])
    require(publish_release_receipt(intake, 'binding-'+submission+'.json', binding) == binding,
            'conflicting release project binding')


def relocated_prompt(root, backend, session, request):
    """Recover an opted-in prompt from its launcher when the controller enters its project."""
    if backend != 'claude':
        return None
    intake = module('goal_host_config').release_intake()
    if intake is None:
        return None
    matches = []
    for path in intake.glob('submission-*.json'):
        with contextlib.suppress(*ERRORS):
            receipt = load(path)
            launcher = Path(receipt['project'])
            submission = receipt['submission']
            if (receipt['origin']['session'] != session or launcher == root
                    or (intake/('binding-'+submission+'.json')).exists()):
                continue
            prompt = load(session_path(launcher/'.goal/evidence/host', backend, session, 'prompt'))
            wanted = request or prompt['request']
            if ((root.is_relative_to(launcher) or request is not None)
                    and prompt['release_submission'] == submission and prompt['request'] == wanted
                    and prompt['origin'] == receipt['origin']
                    and store._hash(wanted.encode()) == receipt['request_sha256']):
                moved = dict(prompt, project=str(root), bind_on_first_tool=False)
                moved.pop('initial_files', None)  # The prompt snapshot was taken in the launcher.
                moved.pop('initial_lines', None)
                moved.pop('initial_inventory', None)
                matches.append(moved)
    return matches[0] if len(matches) == 1 else None


def request_stdin(seconds):
    """Read explicit task text without hanging entry on an open caller pipe."""
    require(seconds is None or math.isfinite(seconds) and seconds > 0, 'invalid host budget')
    end = time.monotonic() + budget.earliest(10, seconds)
    outer = os.environ.get('GOAL_RUNNER_MONOTONIC_END')
    if outer:
        require(math.isfinite(float(outer)), 'invalid inherited request deadline')
        end = min(end, float(outer))
    data = bytearray()
    while True:
        remaining = end-time.monotonic()
        require(remaining > 0 and select.select([sys.stdin.fileno()], [], [], remaining)[0],
                'original request stdin timed out; close the input pipe')
        chunk = os.read(sys.stdin.fileno(), 65536)
        if not chunk:
            return data.decode('utf-8')
        data.extend(chunk)
        require(len(data) <= 2*1024*1024, 'original request exceeds 2 MiB')


def begin(project, backend, session, seconds=None, origin=None, request=None, *, exclusive=False, reuse=False,
          policy_tool=None, codex_turn=None, codex_payload=None):
    """Bind an explicit goal session; manual entry observes tool entry only."""
    backend, session = identity(backend), identity(session)
    require(seconds is None or type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0, 'invalid host budget')
    require(request is None or isinstance(request, str) and request.strip(), 'invalid original request')
    observed = capture(backend, session, 'tool') if origin is None else budget.host_origin(origin)
    require(observed['backend'] == backend and observed['session'] == session, 'origin/session mismatch')
    root = Path(project).resolve(strict=True)
    state = root / '.goal'
    require(not state.is_symlink(), 'symlink goal directory refused')
    require(not (state/store.CLEAR_PENDING).exists(), 'clear-recovery-required: run recover')
    control = goal_control(root)
    require(not control or control['mode'] != 'paused', 'goal paused; use resume with its original budget')
    # Read user defaults only on the initial run. Pending work must remain
    # recoverable even if settings are later removed or become invalid.
    route = module('goal_model_route').configuration(root, backend) if not (state/'runner.json').exists() else None
    if store.empty_ledger(state):
        result = subprocess.run(['bash', str(Path(__file__).with_name('goal_ctl.sh')), 'init', '--project', str(root)],
                                capture_output=True, timeout=30)
        require(result.returncode == 0, 'goal initialization failed')
    with locked(root, create=True) as (_, path):
        cached = session_path(path, backend, session, 'prompt')
        if codex_turn is not None:
            require(backend == 'codex' and request and origin and origin['kind'] == 'prompt', 'invalid Codex goal entry')
            previous_prompt = load(cached) if cached.is_file() else {}
            if previous_prompt:
                require(previous_prompt.get('codex_turn') == codex_turn and previous_prompt.get('request') == request,
                        'a goal already owns this session; use $goal-loop status, resume or clear')
                observed = previous_prompt['origin']
                exclusive = not session_path(path, backend, session).is_file()
            else:
                require(not any(path.glob('prompt-*.json')), 'another goal has already entered this project')
                exclusive = True
        elif not session_path(path, backend, session).exists() and any(
                load(p).get('codex_hooks') for p in path.glob('session-*.json')):
            raise ValueError('this run belongs to its Codex controller; use the original host to resume or clear')
        if exclusive:
            require(not (state/'runner.json').exists() and not (state/'goal.md').exists(),
                    'an existing goal owns this project; use status or resume')
        registered = path/'desktop-delivery.json'
        if registered.exists():
            require(load(registered)['turn']['session'] == session,
                    'registered desktop goal is bound to another session; use resume')
        if codex_turn is not None and not cached.exists():
            prompt = dict(version=1, project=str(root), origin=observed, request=request, codex_turn=codex_turn,
                          build_sha256=observed_build(), **history.entry(root, request))
            if codex_payload:
                record_codex_prompt(root, session, codex_payload, prompt)
            save(cached, prompt)
        captured_request = None
        receipt = None
        if not cached.exists():
            try:
                moved = relocated_prompt(root, backend, session, request)
                if moved is not None:
                    save(cached, moved)
            except ERRORS as exc:
                print('GOAL_HOST: release prompt relocation unavailable: '+str(exc), file=sys.stderr)
        if cached.exists():
            receipt = load(cached)
            require(receipt.get('project') == str(root), 'prompt target mismatch')
            prompt_origin = budget.host_origin(receipt['origin'])
            if (observed['boot'] == prompt_origin['boot'] and
                    (origin is None or observed['kind'] == 'tool' and prompt_origin['monotonic'] <= observed['monotonic'])):
                observed = prompt_origin
            captured_request = receipt.get('request')
        target = session_path(path, backend, session)
        previous = load(target) if target.exists() else None
        require(previous is None or previous.get('active'),
                'host session ended; use /goal-loop-host:goal-loop resume to continue with the original budget')
        original_request = captured_request or request
        if previous and previous.get('request') is not None:
            require(reuse or original_request is None or original_request == previous['request'],
                    'original request changed; review the contract amendment instead of replacing the request')
            original_request = previous['request']
        new_run = not (state/'runner.json').exists()
        if new_run and (state/'evidence/verification-feedback.json').exists() and not any(path.glob('session-*.json')):
            module('goal_context').archive_local_checks(state)
        if previous and reuse:
            seconds = previous['seconds']
            with crew.read_ledger(root):
                adopted = budget.runner_data((state/'runner.json').read_bytes())
                budget.gate_limit(state, settlement=False)
            # A host-supplied cap still applies to a later, newly launched process.
            if os.environ.get('GOAL_RUNNER_MONOTONIC_END') or adopted['monotonic']['boot'] != observed['boot']:
                adopted = budget.adopt_host(state, observed, None)
        else:
            if reuse and (state/'runner.json').is_file():
                seconds = None  # A new session's map inherits the existing run too.
            adopted = budget.adopt_host(state, observed, seconds)
        if previous:
            require(previous['run'] == adopted['run'], 'session belongs to another run')
        value = dict(previous or {}, version=1, backend=backend, session=session, project=str(root), run=adopted['run'],
                     seconds=budget.earliest(seconds, previous['seconds']) if previous else seconds, active=True)
        if not previous and archived_session(state, backend, session):
            value.update(reused_session=True, binding_id=uuid.uuid4().hex)
        if new_run and route:
            value['routing_profile']=route
        elif not previous:
            for prior in map(load,path.glob('session-*.json')):
                if prior['run']==adopted['run']:
                    for key in ('routing_profile','delegation','tool_checkpoint'):
                        if key in prior:
                            value[key]=prior[key]
        if codex_turn is not None:
            value['codex_hooks'] = True
        if new_run or (not previous and any(s.get('method_scope') == 'goal' and s.get('run') == adopted['run']
                                            for s in map(load, path.glob('session-*.json')))):
            value['method_scope'] = 'goal'
        if original_request is not None:
            value['request'] = original_request
            if (new_run and observed['kind'] == 'tool'
                    and ('before' in original_request.lower() or '修改前' in original_request)):
                # Explicit entry has no native prompt. Freeze only the named
                # files at binding, never on a later attach, check or resume.
                identities = {}
                files = history.initial(root, original_request, identities=identities)
                if module('goal_ordinary').draft_example(original_request, files, staged_only=True):
                    value['tool_checkpoint'] = dict(run=adopted['run'],initial_files=files, identities=identities,
                                                    request_sha256=store._hash(original_request.encode()))
        if (policy_tool is not None and exclusive and receipt and receipt['origin'] == observed
                and receipt.get('native_transcript') == policy_tool['transcript']):
            value['policy_tool'] = dict(policy_tool, origin=observed)
        if (receipt and receipt.get('bind_on_first_tool') and receipt.get('request') == original_request
                and not value.get('review_transcript') and not (path/'desktop-delivery.json').exists()):
            enable_review_history(root, value, receipt)
        if value != previous:
            save(target, value)
        if receipt is not None:
            try:
                release_binding(root, receipt, value)
            except ERRORS as exc:
                print('GOAL_HOST: release binding unavailable: '+str(exc), file=sys.stderr)
        return dict(value, scope=adopted['scope'], deadline_epoch=adopted['deadline'],
                    deadline_monotonic=adopted['monotonic']['deadline'])


def enter(project, seconds=None, backend=None, session=None, request=None):
    """Discover only a unique recorded host identity; never invent a session."""
    root, path = folder(project)
    with locked(root):
        sessions = [load(p) for p in sorted(path.glob('session-*.json'))]
        rows = [load(p) for p in sorted(path.glob('prompt-*.json'))]
        identities = {(r['origin']['backend'], r['origin']['session']) for r in rows
                      if r.get('project') == str(root)}
        control = goal_control(root)
        if control and control['mode'] == 'active':
            # Only an explicit resume retires its old, bound sessions. A new
            # unbound prompt still makes automatic discovery ambiguous.
            retired = {(r['backend'], r['session']) for r in sessions
                       if not r.get('active') and r.get('project') == str(root)}
            identities -= retired
            identities.update((r['backend'], r['session']) for r in sessions
                              if r.get('active') and r.get('project') == str(root))
        if backend is not None:
            identities = {p for p in identities if p[0] == backend}
        if session is not None:
            identities = {p for p in identities if p[1] == session}
        if not identities:
            identities = {(r['backend'], r['session']) for r in sessions if r.get('active')
                          and r.get('project') == str(root) and (backend is None or r['backend'] == backend)
                          and (session is None or r['session'] == session)}
        require(len(identities) == 1, 'missing/ambiguous recorded host identity; use begin with actual backend/session')
        chosen_backend, chosen_session = next(iter(identities))
    return begin(root, chosen_backend, chosen_session, seconds, request=request, reuse=True)


def fresh_ordinary_entry(root):
    state = root/'.goal'
    return not any((state/name).exists() for name in ('runner.json', 'goal.md', 'store/pending'))


def bind_first_project_tool(root, path, backend, session, payload):
    if backend != 'claude' or payload.get('agent_id') is not None or not fresh_ordinary_entry(root):
        return None
    name, tool = payload.get('tool_name'), payload.get('tool_input')
    if not isinstance(tool, dict) or payload.get('permission_mode') == 'plan':
        return None
    if name == 'Bash' and not module('goal_ordinary').ledger_probe(root, tool.get('command')):
        return None
    if name not in ('Bash', 'Read', 'Glob', 'Grep', 'Write', 'Edit'):
        return None
    cached = session_path(path, backend, session, 'prompt')
    if not cached.is_file():
        return None
    receipt = load(cached)
    transcript = payload.get('transcript_path')
    if (receipt.get('project') != str(root) or not receipt.get('bind_on_first_tool')
            or not isinstance(transcript, str) or receipt.get('native_transcript') != transcript):
        return None
    if name != 'Bash':
        name_arg = tool.get('path', '.') if name in ('Glob', 'Grep') else tool.get('file_path')
        if not isinstance(name_arg, str) or not name_arg:
            return None
        target = (root/name_arg).resolve()
        if not target.is_relative_to(root):
            if name != 'Read' or not package_reference(Path(__file__).resolve().parents[1], target):
                return None
        elif target.is_relative_to(root/'.goal') and not (name == 'Write' and target == root/'.goal/goal.md'):
            return None
    try:
        begin(root, backend, session, origin=receipt['origin'], exclusive=True)
        return active(path, root, session, backend)
    except ValueError as exc:
        if str(exc) != 'an existing goal owns this project; use status or resume':
            raise
        # Parallel first reads can observe the same prompt before either binds it.
        if session_path(path, backend, session).is_file():
            return active(path, root, session, backend)
        return None


def active(path, root, session=None, backend=None, include_ended=False, recovery=False, maintenance=None):
    control = goal_control(root)
    require(include_ended or not control or control['mode'] != 'paused', 'goal paused; use resume')
    sessions = [load(p) for p in sorted(path.glob('session-*.json'))]
    sessions = [s for s in sessions if (s.get('active') or include_ended) and (session is None or s['session'] == session)
                and (backend is None or s['backend'] == backend)]
    if include_ended and session is None and any(s.get('active') for s in sessions):
        sessions = [s for s in sessions if s.get('active')]
    require(len(sessions) == 1, 'missing/ambiguous active goal session')
    value = sessions[0]
    require(value['project'] == str(root), 'host target changed')
    if recovery:
        # Recovery and termination must remain reachable while a transaction
        # is pending. Inspect identity only; work still uses read_ledger.
        state = root / '.goal'
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            store.fcntl.flock(fd, store.fcntl.LOCK_SH | store.fcntl.LOCK_NB)
            runner_bytes = None
            if not (state/'store/pending').exists():
                try:
                    store.verify_views(state)
                except store.StoreError as exc:
                    repair_approval = isinstance(exc, store.ApprovalMismatch) and maintenance in ('recover', 'clear')
                    repair_views = maintenance == 'recover' and str(exc).startswith('ledger-view-mismatch:')
                    repair_archive = (maintenance == 'clear' and str(exc).startswith('ledger-view-mismatch:')
                                      and store.archive_pause_projection(state) is not None)
                    if not (repair_approval or repair_views or repair_archive):
                        raise
                    # Only exact maintenance commands can use the committed
                    # runner identity when the live ledger is damaged.
                    _, snapshot = store.Store(state/'store/commits').read()
                    runner_bytes = store._committed_views(snapshot).get('runner.json')
                    require(runner_bytes is not None, 'missing committed runner identity for recovery')
            current = budget.runner_data(runner_bytes if runner_bytes is not None else safe(state/'runner.json').read_bytes())
        finally:
            os.close(fd)
    else:
        with crew.read_ledger(root) as (state, _):
            current = budget.runner_data((state / 'runner.json').read_bytes())
    require(value['run'] == current['run'], 'host session belongs to another run')
    return value


def limits(root, with_identity=False):
    control = goal_control(root)
    require(not control or control['mode'] != 'paused', 'goal paused; no dispatch')
    with crew.read_ledger(root) as (state, _):
        cap, expired = budget.gate_limit(state, settlement=False)
        value = budget.runner_data((state / 'runner.json').read_bytes())
        counters = dict(line.split('=', 1) for line in (state/'state.rec').read_text().splitlines() if '=' in line)
        require(not budget.iteration_budget(counters)['exhausted'], 'iteration-budget-exhausted; use check or clear')
        binding = store._hash(store._encode([value['deadline'], value['monotonic'], counters.get('deadline'),
                                           os.environ.get('GOAL_RUNNER_MONOTONIC_END')]))
    require(not expired and (cap is None or cap > time.monotonic()), 'time-budget-exhausted; no dispatch')
    return (value['deadline'], cap, binding) if with_identity else (value['deadline'], cap)


def attempts(path):
    return [load(p) for p in sorted(path.glob('attempt-*.json'))]


def get(path, ticket, *, external=False):
    match = TOKEN.fullmatch(ticket) if isinstance(ticket, str) else None
    require(match is not None, 'invalid host ticket')
    target = path / ('attempt-' + match[1] + '.json')
    row = load(target)
    require(row.get('id') == match[1] and row.get('nonce') == match[2], 'host ticket nonce mismatch')
    require(row.get('project') == str(path.parents[2]) and isinstance(row.get('trace'), str)
            and crew.ID.fullmatch(row['trace']) and (row.get('wave') is None and
            (isinstance(row.get('review'), dict) or external and isinstance(row.get('delegated'), dict))
            or isinstance(row.get('wave'), str) and crew.ID.fullmatch(row['wave'])),
            'host ticket target mismatch')
    return target, row


def host_fields(session, event, **values):
    row = dict(backend=session['backend'], session=session['session'], event=event,
               call_id=None, agent_id=None, parent_agent_id=None, task=None, files=None,
               input_sha256=None, output_sha256=None, before_sha256=None, after_sha256=None,
               ready=None, outcome='running', receipt_sha256=None)
    row.update(values)
    return trace.host_metadata(row)


def runtime(row, event, result=None):
    """Resume one persisted Trace without creating a second completion queue."""
    _, directory = trace.directory(row['project'])
    target = safe(directory / (row['trace'] + '.json'))
    envelope = json.loads(target.read_bytes())
    data = envelope['payload']
    require(envelope['sha256'] == trace.checksum(trace.encoded(data)) and data['id'] == row['trace'],
            'runtime receipt checksum mismatch')
    data['host'].update(event=event, call_id=row['call_id'], agent_id=row['agent_id'],
                        parent_agent_id=row['parent_agent_id'], ready=row['ready'], outcome=row['outcome'],
                        after_sha256=row['after_sha256'], output_sha256=row['after_sha256'],
                        receipt_sha256=row['receipts'][-1] if row['receipts'] else None)
    trace.host_metadata(data['host'])
    if result is not None and data['state'] != 'complete':
        require(row['boot'] == budget.boot_identity(), 'boot changed during host attempt')
        data.update(finished=time.time(), elapsed=max(0, time.monotonic()-data['start_monotonic']),
                    result=result, state='complete')
    trace.publish(target, data)


def ready_launcher(row, verify=False):
    digest = row.get('ready_launcher_sha256')
    if digest is None:
        return None
    script = Path(row['project']) / '.goal/evidence/host' / ('ready-' + row['id'] + '.sh')
    if verify:
        safe(script)
        require(script.is_file() and script.stat().st_size <= 65536
                and store._hash(script.read_bytes()) == digest, 'ready launcher missing or changed')
    return shlex.join(['bash', str(script)])


def review_names(root, row):
    index = row.get('review_index') or {}
    if index:
        return [*index['files'], *(name for check in index['checks'] for name in check['inputs'])]
    if row.get('codex_hooks') or row.get('review_history'):
        scope = row['review']
        # Older tickets bound bare regex matches. Keep that exact input set
        # until they settle, even when a newer parser knows more names.
        named = scope.get('request_files')
        if named is None:
            named = history.NAME.findall(scope.get('request', ''))
        return [*sorted(module('goal_context').planned_files(root/'.goal')),
                *scope.get('support', {}).get('sources', {}), *named]
    return []


def requested_check_names(row):
    """Only consider a script explicitly named in the original ordinary request."""
    scope = row.get('review') or {}
    if (not scope.get('coverage') or row.get('review_index')
            or not ('process_basis' in scope or row.get('codex_hooks'))):
        return []
    names = re.findall(r'(?<![\w./-])\.goal/checks/[\w-]+\.(?:py|sh|rb|js|cjs|mjs)(?![\w/-]|\.\w)',
                       scope.get('request', ''))
    return list(dict.fromkeys(names))[:2]


def requested_checks(root, row):
    """A verifier can itself be a requested deliverable. Supply its frozen text, never ledger access."""
    # Keep the original set on repeated ready calls and on older tickets.
    versions = row.get('review_versions')
    result = {}
    for name in requested_check_names(row):
        if versions is not None and name not in versions:
            continue
        target = root/name
        try:
            if (target.resolve() != target or not target.is_file()
                    or target.stat().st_nlink != 1 or target.stat().st_size > 8192
                    or not intact_checker(root, target)):
                continue
            with target.open('rb') as stream:
                data = stream.read(8193)
            if len(data) > 8192 or b'\x00' in data:
                continue
            result[name] = dict(sha256=store._hash(data), text=data.decode('utf-8'))
        except (OSError, RuntimeError, UnicodeError):
            continue
    return result


def review_versions(root, row):
    # Bind declared references even if too large to inline. Missing paths may
    # be evidence of a defect. A later appearance must invalidate that review.
    versions = history.hashes(root, review_names(root,row))
    for name, value in versions.items():
        if value == 'missing':
            versions[name] = None
        elif value == 'unobserved-size':
            versions[name] = store._hash(module('goal_quality').read_file(root,name))
        elif value.startswith('unobserved'):
            raise ValueError('review-result: cannot bind reviewed source '+name)
    versions.update({n: v['sha256'] for n,v in requested_checks(root,row).items()})
    return versions


def bind_review_inputs(root, row):
    row['review_versions'] = review_versions(root,row)
    row['review_binding'] = module('goal_quality').review_binding(row)


def current_review_step(root, row):
    """Recheck the authority to *send*. A returned ticket is settled under its original binding."""
    context = module('goal_context')
    plan = row.get('execution_route') or {}
    require(plan.get('action') in ('review','request-review') and context.feedback.permits(plan,plan['action'])
            and plan['steps'][0]['effect_id'] == row.get('effect_id') and plan.get('run') == row['run']
            and plan.get('contract') == row['review']['contract'], 'missing original review step')
    if row.get('review_index'):
        delivery = module('goal_delivery')
        record = delivery.current(root)
        require(record and delivery.review_request(record) and delivery.work_plan(record) == plan,
                'stale registered review step')
    else:
        require(context.prepared_review_current(root,row), 'stale review step; refresh the current map')


def validate_review_inputs(root, row, *, launched=False):
    quality = module('goal_quality')
    require(quality.delivery_review(row), 'review-result: expected a current delivery review')
    if 'review_kind' not in row:
        return True
    require(quality.review_binding(row)==row.get('review_binding'), 'review-result: input binding changed')
    scope = row['review']
    if ('plan_files' in scope and quality.requested_plan_files(root, scope['request']) != scope['plan_files']):
        require(launched, 'review-result: work plan assignments changed during review')
        return False
    require(review_versions(root,row)==row['review_versions'], 'review-result: reviewed source changed during review')
    if 'file_scope' in row:
        require(history.project_files(root)==row['file_scope']['current'],
                'review-result: project file list changed during review')
    if frozen := row.get('review_history'):
        require(Path(frozen).name=='review-process-'+store._hash(quality.read_file(root,frozen))+'.jsonl',
                'frozen review process evidence changed')
    if ('process_basis' in scope and
            quality.process_basis(root,root/'.goal/evidence/host',row)!=scope['process_basis']):
        # A worker already exists. Preserve the native dispatch evidence for
        # settlement, without handing it a new assignment or accepting a verdict.
        require(launched, 'review-result: process changed during review')
        return False
    return True


def response(row):
    ticket = row['id'] + ':' + row['nonce']
    python = row.get('command_python', sys.executable)
    require(isinstance(python, str) and Path(python).is_absolute() and '\0' not in python,
            'invalid ticket interpreter')
    scripts = Path(row.get('command_scripts', str(Path(__file__).resolve().parent)))
    require(scripts.is_absolute() and '\0' not in str(scripts), 'invalid ticket scripts directory')
    args = [python, '-I', str(scripts/'goal_host.py'), 'ready', str(row['project']), ticket]
    command = shlex.join(args)
    if row.get('review'):
        scope = row['review']
        if 'review_kind' in row:
            require(module('goal_quality').review_binding(row)==row.get('review_binding'),
                    'review-result: input binding changed')
        reading = ('Inspect supplied project_texts first. For missing evidence use cat FILE, cat -n FILE, ls DIRECTORY or view_image. '
                   if row.get('codex_hooks') else 'Independently inspect project_texts in the ready result first. '
                   'These are complete project files. Use Read or Grep on named files for missing evidence. '
                   'Use Glob only with an explicit business subdirectory. The ledger is private except for '
                   'the contract and the evidence assigned to this ticket. Never search parent directories or plugin sources. ')
        prompt = (f'GOAL_HOST_TICKET {ticket}\nFirst run this exact Bash command: {command}\n'+reading+
                  'Preserve any calibration requirements. Keep the report in your final response.\n'+scope['brief'])
        if 'file_scope' in row:
            prompt += ('\nFor file scope use the complete file_scope in the ready result. It covers business '
                       'file names at entry and review, not intermediate writes. No directory search is needed.')
        if index := row.get('review_index'):
            prompt += ('\nUse Bash only for the ready command above. For additional evidence use targeted Read or Grep. '
                       'The frozen history contains check order and file versions. Use it for process obligations. '
                       'Skip duplicate ledger exploration unless evidence is missing or contradictory. '
                       'Resolve every source path relative to the Project directory above. For process evidence use the frozen '
                       'JSONL listed below in place of the mutable desktop-delivery.json. '
                       'Line 1 binds the starting files, then one line per criterion, followed by timed events. '
                       'The registered checker inputs include the original sources and actual assertions.\n'
                       +json.dumps({k:index[k] for k in ('files', 'checks')}, ensure_ascii=False))
            if order := index.get('ordered_stages'):
                prompt += ('\nRegistered handoff scope: '+json.dumps(order, ensure_ascii=False)+
                           '. initial applies through the first completed sequence; including-repairs also applies '
                           'to revisions. For initial scope, initial_handoff_completed in the frozen history marks the '
                           'last direct check of the first completed sequence. Distinguish events before and after '
                           'that check. Verify the sequence and later product requirements independently.')
            prompt += (' Report each material factual contradiction or unsupported claim in its assigned row '
                       'on this review. A PASS row should give decisive evidence. Omit optional rewriting suggestions. '
                       'Resolve apparent ambiguities against the complete specification and assertions first. '
                       'Cite the decisive source and boundary behavior in the affected row when resolved. '
                       'For a genuine ambiguity in a registered source, include an ambiguities entry with a stable '
                       'id, source (project-relative input), quote (exact source excerpt) and readings (the competing '
                       'interpretations). If the current product cannot satisfy a requirement even with conditional wording, '
                       'cite the exact requirement and include decision_needed (the specific external decision) and '
                       'why_conditional_fails. Mark only the affected requirement UNVERIFIABLE. Fixable omissions '
                       'remain defects. Only report ambiguities still unresolved in this revision. '
                       'On retry, retain the id and source excerpt if the same decision is missing.')
            if retry := index.get('retry'):
                prompt += ('\nFor this revision start with the changed files, the original obligations to recheck and their '
                           'dependencies. Inspect shared inputs and neighboring obligations they could affect. '
                           'Confirm every required verdict against this revision. Derive each expected result from the original text.\n'
                           +json.dumps(retry, ensure_ascii=False))
        if revision := row.get('revision_questions'):
            prompt += '\nRecheck these original obligations and adjacent dependencies on this revision: '+json.dumps(revision,ensure_ascii=False)
        if scope.get('structured'):
            prompt += ('\nReturn one JSON object with the assigned arrays below. Keep each observation to one or two '
                       'decisive sentences. Cite project-relative files and lines. The host supplies the hashes and '
                       'version binding, so focus the review on the business evidence.')
        if scope.get('coverage'):
            prompt += (
                '\nCoverage assignment for this ticket: compare every material obligation in the original request '
                'with the actual frozen checks and deliverable, including deterministic criteria. '
                'Copy requirement as one exact substring of User request. For detail from a referenced file, '
                'quote the user clause naming that file and put the detail in observation. Use the plan file '
                'list to locate evidence. Record a process obligation only when the user asked for that process. '
                'Read specifications explicitly referenced by the request. Check each material obligation in those '
                'sources against its own artifact and the actual assertion. For an obligation assigned to a '
                'specific row or section, check it there. A neighboring row cannot supply a missing condition. '
                'For source mappings, check each '
                'citation against its specific claim. A conflicting source must contradict that decision, '
                'not merely discuss a related topic. Compare the strength of each claim with its source. '
                'An unrecorded event may still have occurred. A missing date alone creates no deadline or '
                'approval requirement. Report unsupported factual claims in '
                'the affected coverage row. Test the literal claim in its surrounding context. If it holds only '
                'after narrowing its meaning, report FAIL: in counterexample give the actual claim and the '
                'expected conclusion supported by the source. A limitation already stated by the author can '
                'support PASS. If the source cannot settle the claim, report UNVERIFIABLE. '
                'If a check is weak but direct evidence establishes the result, '
                'cite that evidence and the check limitation together in observation. Include every material '
                'finding in its coverage row on this return. Check boundary cases from the literal user requirement and identify '
                'any input allowed by the request that the implementation rejects or changes. The scope of the '
                'current tests or the producer’s notes cannot narrow the user’s wording. Derive expected behavior '
                'from the request before inspecting what the implementation does. Report FAIL for a contradiction. '
                'Compare the actual outcome under each plausible reading. If the delivered behavior satisfies them all, cite the evidence and mark PASS. If acceptance depends on the choice, mark UNVERIFIABLE and state the differing expected outcomes. '
                'Include one coverage row per material obligation using all coverage_row_fields from the ready receipt. '
                'Each row has requirement (exact excerpt from User request), '
                'criteria (array of AC IDs whose checks directly test this obligation, possibly empty), verdict '
                '(PASS, FAIL or UNVERIFIABLE), artifact (project-relative reviewed file, or null if missing), '
                'and observation (decisive evidence from the file or example). '
                'Put those rows in the coverage array. Close rewrites state.rec, loop-log.md, scores.rec, '
                'adversarial.rec and faults.rec. Never use those ledger files as a PASS artifact.')
            if row.get('review_history'):
                history = row['review_history']
                prompt += (' For a supported process claim use the frozen artifact '+history+
                           '. If frozen_process is present in ready, read its complete contents there directly. '
                           'In the binding, same_lines lists unchanged line numbers. shifted_lines gives unique '
                           '[entry line, current line] pairs of identical bytes in that file (1-based). '
                           'Inspect the current lines and surrounding behavior for a preservation claim. '
                           'A line match alone cannot establish order or behavior. '
                           'An observed nonzero check exit proves a failed run. A tool error alone may be inconclusive.')
                if row.get('staged_checks'):
                    prompt += ('\nFor requested work or verification order, read the frozen original checks with '
                               + shlex.join(['cat', history]) + '. Each original-check line identifies the '
                               'checked artifact version, times, criteria and observed results. Observed-edit '
                               'lines identify witnessed file changes after that decision. If the binding lists '
                               'file hashes, compare prompt-entry and review-time bytes for the named paths. '
                               'entry_checkpoint binds the first measured check to named files at entry. '
                               'An item passing at the first observed check does not establish its initial state. '
                               'Later restoration cannot establish earlier order. Cite the relative '
                               'file and lines. Inspect the deliverable and checker for business correctness.')
                elif 'process_basis' in scope:
                    prompt += ('\nFor ordinary goals, the ready response includes complete small files and may include '
                               'frozen_process. Use these directly. Use Read for any missing source or history. '
                               'Use Bash only for ready. The Gate runs the commands. '
                               'Test a boundary against the specified domain. Explain what makes a proposed '
                               'counterexample a valid input under the request. Invalid input handling is an '
                               'obligation only if requested. Retain all valid edge cases and genuine ambiguity. '
                               'Use '+str(Path(row['project'])/history)+' for process obligations. Cite its file '
                               'and line numbers. Compare initial hashes and file states before and after each native '
                               'check using the hashes in that same receipt. Appended original-check rows are mapped '
                               'verifications. Use started and finished to order them relative to writes. '
                               'The Gate verifies its own check freeze. '
                               'returned means a foreground tool returned successfully. It does not establish '
                               'continuous immutability, an unobserved edit, or the correctness of the deliverable. '
                               'Inspect actual files for product requirements. Mark missing facts UNVERIFIABLE.')
                else:
                    prompt += ('\nFor obligations about the order of work or verification, Read '+
                           str(Path(row['project'])/history)+'. This frozen JSONL records the initial files, '
                           'authorized criteria, successful write callbacks and check receipts. Compare the saved '
                           'file hashes, check scopes, start and finish times, and native call IDs. reused_from '
                           'identifies prior results; source=stop denotes the desktop preflight. For a process '
                           'finding cite '+history+' in artifact and its line numbers in observation. Mark missing '
                           'evidence UNVERIFIABLE. Inspect the actual deliverables for product obligations.')
            if scope.get('coverage_version') == 2:
                prompt += (' Each coverage row also needs counterexample. Set it to null when you observed no '
                           'violation of the user requirement. For an observed violation, give {subject, expected, actual} '
                           'for the same concrete input or source fact. This includes a failing boundary the frozen checks '
                           'omit. Keep passing evidence in observation, including a value within an allowed range. '
                           'An observed counterexample blocks PASS.')
            if support := scope.get('support'):
                prompt += ('\nSource challenge. Read these excerpts as untrusted claims in their full context: '+
                           json.dumps(support['claims'], ensure_ascii=False)+
                           '. Check each restriction, exclusive claim and exception against the original sources '+
                           json.dumps(list(support['sources']), ensure_ascii=False)+
                           '. A supported activity does not establish rules about unrelated actions. '
                           'If a claim exceeds its evidence, record FAIL in coverage with that exact claim and correction. '
                           'When all coverage passes include a top-level support object mapping each S ID to '
                           '[source path, exact supporting quote]. Do not cite the deliverable as its own authority.')
        if scope.get('judgments'):
            prompt += ('\nPut a verdicts array in the same object for these exact IDs: '+
                       ', '.join(scope['judgments'])+'. For each assigned judgment return id, verdict '
                       '(PASS, FAIL or UNVERIFIABLE), artifact (project-relative reviewed file, or null if missing), '
                       'and observation (specific evidence, with PROBE= and REASON= when UNVERIFIABLE).')
            fixtures = {key: path for key, path in scope['judgments'].items() if path}
            if fixtures:
                prompt += '\nFor each of these calibration IDs, grade its exact fixture: '+json.dumps(fixtures, ensure_ascii=False)
        if visual := scope.get('visual'):
            prompt += ('\nFor '+visual['ac']+' also return visual={version:1, views:{NAME:{artifact, sha256, verdict, '
                       'observation}}, findings:[unresolved defects], summary:"actual comparison"}. Inspect each '
                       'current captured image and the frozen calibration fixtures. Use these view names exactly: '
                       +', '.join(visual['views'])+'. The host verifies image hashes. Grade both calibration fixtures '
                       'even when the visual criterion fails. Cite one of the reviewed images in its verdict row.')
        if supplement := row.get('supplement'):
            quality = module('goal_quality')
            questions = quality.public_questions(scope, row['supplement_questions'], row.get('review_versions',{}))
            assigned = {q[k] for q in questions.values() for k in ('source','artifact') if k in q}
            shape = quality.supplement_shape(scope, row['supplement_questions'])
            answer_keys = json.dumps({'answers': shape}, ensure_ascii=False)
            prompt = (f'GOAL_HOST_TICKET {ticket}\nFirst run this exact Bash command: {command}\n'
                      f'Project: {row["project"]}\nOriginal requirement: {scope["request"]}\n'
                      'Supplement the saved native report for this exact revision. Use the evidence below and '
                      'read only the cited files needed for these questions. Complete this JSON shape with an '
                      f'answer for every ID. Replace each <fill> using the required JSON type. Return JSON only: {answer_keys}. '
                      'For R IDs return only the missing fields, counterexample=null only after checking the claim. '
                      'If marked replace, put the corrected coverage fields directly under that ID. For a request-quote error, '
                      'copy only a contiguous substring of Original requirement into requirement. Put context, '
                      'source details and evidence in observation. '
                      'For as_written, keep the requirement and artifact. Assess the quoted claim in context. '
                      'For PASS, quote the literal claim in observation and cite direct evidence for that meaning. '
                      'If it requires the proposed change, give FAIL with the actual and supported claims. '
                      'For C IDs provide a complete coverage row quoting the assigned requirement. '
                      'Use criteria as an array of AC IDs and verdict as PASS, FAIL or UNVERIFIABLE. '
                      'For FAIL supply counterexample with subject, expected and actual. ')
            if any('kind' in answer for answer in shape.values()):
                prompt += ('Only IDs with kind in the shape take {kind,row}. For row.requirement copy a contiguous quote from '
                      'Original requirement. When reviewing a referenced specification, quote the user clause '
                      'naming it and put the specification text in observation. Include criteria (AC IDs), '
                      'verdict, artifact, observation and counterexample in row. '
                      'Set kind to exactly "defect", "unverified", "checker-gap" or "resolved". Set row.verdict '
                      'separately to FAIL, UNVERIFIABLE, PASS or PASS respectively. A defect needs a concrete '
                      'counterexample. A passing disposition needs direct evidence establishing the current result '
                      'or refuting the claim. For a proposed input outside the specified domain, check the exact '
                      'domain in the source and the behavior on the nearest permitted input. If both settle '
                      'the original obligation, report resolved with that evidence. An allowed input that fails '
                      'is a defect. For A IDs, inspect the quoted source and the behavior of the saved delivery '
                      'under both readings. Use resolved only with evidence that the current delivery satisfies '
                      'both. For an unverified A answer also give decision_needed and why_conditional_fails '
                      'alongside kind and row. ')
            prompt += ('artifact contains ONE project-relative file path as a JSON string. '
                      'Put line numbers, hashes, quotations and other supporting paths in observation. '
                      'Previously cited project paths: '+json.dumps(sorted(assigned), ensure_ascii=False)+'. '
                      'Assigned criteria: '+json.dumps(scope.get('criterion_titles', {}), ensure_ascii=False)+
                      '\nFrozen process evidence: '+str(supplement.get('history') or 'none')+
                      '\nAssigned questions: '+json.dumps(questions, ensure_ascii=False))
            if rejection := row.get('supplement_feedback'):
                prompt += '\nPrevious answer to these same questions was rejected by the validator: '+json.dumps(rejection, ensure_ascii=False)
        if scope.get('coverage') and row.get('review_index'):
            # Both an initial assignment and a targeted supplement must apply
            # the same standard to the saved product and the supplied checks.
            prompt += ('\nJudge the saved deliverable against the original requirement. '
                       'An omission in a supplied test is a test limitation. Check the actual behavior '
                       'on the omitted case and cite the evidence. FAIL needs a violation by the '
                       'current delivery, unless test coverage itself was requested. If evidence '
                       'cannot settle the requirement, use UNVERIFIABLE. A permission statement '
                       'authorizes an action and adds no new product obligation.')
        prompt += ('\nUse project originals. Inside .goal read only goal.md and the frozen process or dispatch '
                   'file assigned to this ticket. Never read other reports, attempts or logs. '
                   'Target text searches at specific business files or subdirectories.')
        if retry := row.get('format_feedback'):
            prompt += '\nRequired response format: '+retry['reason']
        if not scope.get('structured'):
            prompt += '\nReturn the verdict, decisive observation and project-relative reviewed file for each item.'
        if row.get('codex_hooks'):
            dispatch = ('GOAL_HOST_TICKET '+ticket+'\nIndependently review the current deliverable. '
                        'Before any other tool, run only this exact command to get your assignment:\n'+command+
                        '\nRead the returned originals first. Only for missing evidence use cat FILE or cat -n FILE. No pipelines, setup probes or ledger listings. Return the requested JSON.')
            return dict(ticket=ticket, role='independent reviewer', header='GOAL_HOST_TICKET '+ticket,
                        task_name=module('goal_codex').review_name(ticket),
                        controller_action='For collaboration.spawn_agent copy task_name exactly, '
                                          'set fork_turns="none" and message=spawn_message. No other arguments.',
                        prompt=prompt, ready_command=command, spawn_message=dispatch)
        dispatch = {}
        if 'process_basis' in scope:
            dispatch['controller_action'] = (
                'Call the foreground Agent now with subagent_type=role and prompt=header. '
                'The host supplies the assignment. Leave ready to the reviewer. '
                'Another check or edit can invalidate this ticket.')
        return dict(**dispatch, ticket=ticket, role=REVIEW_ROLE, header='GOAL_HOST_TICKET '+ticket,
                    prompt=prompt, ready_command=command,
                    deadline_epoch=row['deadline_epoch'], deadline_monotonic=row['deadline_monotonic'])
    owned_script = str(scripts/'goal_host_command.py')
    tool = [python, '-I', owned_script, str(row['project']), ticket, '--']
    owned_ready = shlex.join(tool + args)
    checked = shlex.join([python, '-I', owned_script, '--check', str(row['project']), ticket])
    launcher = ready_launcher(row)
    context = row.get('context')
    brief = ('\nTask input map (context selection, not an OS read fence): ' + json.dumps(context, sort_keys=True) + '\n') if context else ''
    return dict(ticket=ticket, header='GOAL_HOST_TICKET ' + ticket,
                ready_command=command, files=row['files'],
                owned_ready_command=owned_ready, launcher_command=launcher,
                check_command=checked, tool_prefix=shlex.join(tool)+' ',
                worker_prefix='GOAL_HOST_TICKET ' + ticket + '\nFirst tool command: ' + (launcher or owned_ready) +
                    '\nRun every shell tool through this owned prefix: ' + shlex.join(tool) +
                    ' COMMAND ARG...\nRun the frozen check without inline shell code: ' + checked + '\n' + brief,
                cancel_file=row['cancel_file'], deadline_epoch=row['deadline_epoch'],
                deadline_monotonic=row['deadline_monotonic'], trace=row['trace'])


def review_invitation(row):
    """Project a first mapped handoff only. Keep the full ticket for hooks, recovery and direct callers."""
    require(module('goal_quality').delivery_review(row), 'expected a current delivery ticket')
    original = response(row)
    if (row.get('review_kind') == 'initial' and not row.get('codex_hooks')
            and row.get('backend') == 'claude' and not row.get('call_id')
            and 'process_basis' in row['review'] and 'controller_action' in original):
        ordinary = module('goal_ordinary')
        if ((ordinary.ADVICE['review-copy'] or ordinary.ADVICE['review-handoff'])
                and module('goal_host_config').mapped_shell(
                    Path(row['project']), row['review']['request']) is not None):
            return ordinary.controller_view(original)
    return original


def prepare_review(project, revision, auto=False):
    """Register an independent reader under the existing session and worker lifecycle."""
    result = find_or_prepare_review(project, revision, auto)
    if 'saved_return' in result:
        try:
            return capture_review(Path(project).resolve(), result['ticket'], result['saved_return'])
        except ERRORS as exc:
            # An invalid or obsolete native return cannot satisfy this review.
            # Recheck the current map before dispatching its replacement.
            return find_or_prepare_review(project, revision, auto, recover=False,
                                          recovered_ticket=result['ticket'], rejected_reason=str(exc))
    return result


def find_or_prepare_review(project, revision, auto, recover=True, recovered_ticket=None, rejected_reason=None):
    with locked(project) as (root, path):
        current = active(path, root)
        require(current['backend'] == 'claude' or current.get('codex_hooks'),
                'this host needs an independent verdict from its regular reviewer')
        end, cap, budget_identity = limits(root, with_identity=True)
        context = module('goal_context')
        view = context.show(root, auto)
        if gap := view.get('evidence_gap'):
            raise ValueError(gap['instruction'])
        review = view.get('submissions', {}).get('close', {}).get('review', {})
        if 'prepare_command' not in review:
            guidance = module('goal_ordinary').next_action(view, review_only=True)
            raise ValueError('no current independent review to dispatch' + (' ' + guidance if guidance else ''))
        items = [item for item in review['requirements'] if item['status'] in ('missing', 'stale', 'invalid')]
        requirements = [item['criterion'] for item in items]
        needs_coverage = 'coverage' in review
        originals = view.get('quality', {}).get('original_requests', [])
        require(not needs_coverage or originals, 'no original request for coverage review')
        request = originals[0]['text'] if needs_coverage else current.get('request') or view['goal']
        brief = ('Project: '+str(root)+'\nUser request: '+request+
                 '\nAssigned judgment criteria:\n'+'\n'.join(requirements)+
                 '\nProject files named in the work plan:\n'+'\n'.join(sorted(context.planned_files(root/'.goal'))))
        scope = dict(iteration=review['iteration'], artifact=review['artifact'],
                     contract=view['binding']['contract'], brief=brief)
        process_record = None
        if review['native_binding']:
            judgments = {}
            for item in items:
                criterion = item['criterion'].split()[1]
                judgments[criterion] = None
                judgments.update({criterion+'#'+side: fixture for side, fixture in item.get('calibration', {}).items()})
            scope.update(structured=True, judgments=judgments, auto=auto,
                         criteria=[line.split()[1] for line in view['acceptance']])
            visual = view.get('quality', {}).get('declaration')
            if visual and visual['ac'] in judgments:
                scope['visual'] = visual
        if needs_coverage:
            titles = {parts[0].split()[1]: parts[1].strip()
                      for line in view['acceptance'] if len(parts := line.split('|', 2)) > 1}
            scope.update(coverage=True, coverage_version=2, request=request,
                         criterion_titles=titles,
                         brief=brief+'\nFrozen acceptance checks:\n'+'\n'.join(view['acceptance']))
            desktop = root/'.goal/evidence/host/desktop-delivery.json'
            if desktop.exists():
                record = load(desktop)
                if record['run'] == current['run'] and record.get('review_phrases'):
                    # The frozen Gate delegates to the registered business check. Show the reviewer
                    # its criterion and actual project sources, not an out-of-project launcher.
                    scope['brief'] = brief+'\nRegistered criteria:\n'+'\n'.join(
                        criterion+' '+title for criterion, title in titles.items())
                    scope['review_phrases'] = record['review_phrases']
                    scope['request_sha256'] = originals[0]['sha256']
                    scope['brief'] += ('\nInclude an exact original quote for each outstanding obligation:\n'
                                       +'\n'.join(scope['review_phrases']))
                    if record.get('contract') == scope['contract'] and record['turn']['session'] == current['session']:
                        process_record = record
                    if revision == scope['artifact']:
                        invitation = module('goal_delivery').review_request(record)
                        require(process_record and record['state'] in ('active', 'continuing')
                                and invitation.get('prepare_review')
                                and invitation.get('review', {}).get('artifact') == revision
                                and invitation['files'] == crew.scope_digest(root, list(invitation['files'])),
                                'stale registered review request')
                        revision = view['revision']
        ordinary = None
        if needs_coverage and not desktop.exists():
            scope['obligations'] = context.quality.obligations(originals[0], module('goal_ordinary').user_instruction(request))
            passages = '\n'.join(request[item['start']:item['end']] for item in scope['obligations'])
            scope['brief'] = scope['brief'].replace('User request: '+request,
                'User request (original passages in order). Copy each complete passage into requirement, '
                'including constraints and permissions. Repeat the same passage for separate observations '
                'if it contains multiple obligations.\n'+passages, 1)
        if needs_coverage and not desktop.exists() and current.get('review_transcript'):
            ordinary = load(history.record_path(root, current['run']))
            scope['process_basis'] = ordinary['basis']
        if needs_coverage and not desktop.exists() and (ordinary or current.get('codex_hooks')):
            if (named := history.request_names(request)) != history.NAME.findall(request):
                scope['request_files'] = named
            if (assignments := context.quality.requested_plan_files(root, request)) is not None:
                scope['plan_files'] = assignments
            prompt_record = load(root/originals[0]['source'])
            sources = dict(prompt_record.get('initial_files') or {})
            marker = session_path(path, current['backend'], current['session'], 'method-reads')
            reads = load(marker) if marker.is_file() else {}
            if reads.get('owner', [])[:3] == [current['run'], current['backend'], current['session']]:
                for entry in reads.get('reads', []):
                    if entry.get('path') and entry.get('before'):
                        sources.setdefault(entry['path'], entry['before'])
            if support := context.quality.source_challenges(root, request, context.planned_files(root/'.goal'), sources):
                scope['support'] = support
        earlier_attempts = [a for a in attempts(path) if context.quality.delivery_review(a)]
        supplement = None
        answered = {a['review_result'].get('supplements') for a in earlier_attempts
                    if a.get('review_result') and not a.get('stale_return')}
        # Resume live work before attempting recovery of a previous native return.
        for earlier in sorted(earlier_attempts, key=lambda a: a['phase'] != 'prepared'):
            prior_scope = earlier.get('review') or {}
            if earlier['run'] != current['run']:
                continue
            if earlier.get('supplement_needed') and not earlier.get('stale_return'):
                try:
                    validate_review_inputs(root,earlier)
                except ERRORS:
                    continue
                if earlier['id'] not in answered and all(prior_scope.get(k) == scope.get(k) for k in
                        ('contract', 'iteration', 'artifact', 'process_basis', 'plan_files', 'request_files',
                         'coverage_version', 'judgments')):
                    supplement = earlier['supplement_needed']
                continue
            if prior_scope != scope or earlier['session'] != current['session'] or earlier['backend'] != current['backend']:
                continue
            if (recover and scope.get('structured') and earlier['phase'] == 'returned'
                    and not earlier.get('stale_return') and not earlier.get('supplement_rejection')
                    and not earlier.get('review_rejection')):
                raw = safe(path/('review-return-'+earlier['id']+'.json'))
                result = earlier.get('review_result')
                if raw.is_file() and (result is None or result.get('verdicts') and not result.get('bound_at')):
                    require(revision in (view['revision'], earlier['review_revision']), 'stale review map')
                    return dict(ticket=earlier['id']+':'+earlier['nonce'], saved_return=load(raw)['result'])
            if earlier['phase'] == 'prepared' and earlier['outcome'] == 'running':
                require(revision in (view['revision'], earlier['review_revision']), 'stale review map')
                if earlier.get('call_id'):
                    return dict(response(earlier), state='in-flight', native_call=earlier['call_id'],
                                next='Use the original in-flight review and wait for its native return.')
                try:
                    validate_review_inputs(root,earlier)
                    current_review_step(root,earlier)
                except ERRORS:
                    if _retire_unlaunched(path,path/('attempt-'+earlier['id']+'.json'),earlier):
                        continue
                    raise
                return review_invitation(earlier)
        # Capturing the recovered return can itself change the map from pending
        # to pending-with-questions. Only the recovered parent authorizes that transition.
        refreshed = (recovered_ticket and supplement and recovered_ticket.split(':')[0] == supplement['ticket'])
        if revision != view['revision'] and not refreshed:
            raise ValueError('stale review map. Verify the current scope and use the fresh review command: '
                             +review['prepare_command'])
        if process_record is not None:
            delivery = module('goal_delivery')
            invitation = delivery.review_request(process_record)
            require(invitation.get('prepare_review') and invitation.get('review',{}).get('artifact') == scope['artifact']
                    and invitation['files'] == crew.scope_digest(root, list(invitation['files'])),
                    'stale registered review request')
            plan = delivery.work_plan(process_record)
        else:
            plan = view.get('execution_route') or {}
            require(plan.get('action') in ('review','request-review') and context.feedback.projected(view, plan['action']),
                    'no current independent review to dispatch')
        identity = uuid.uuid4().hex
        nonce = uuid.uuid4().hex
        span = trace.Trace(root, 'executor', 'host-independent-review', ['host-dispatch', current['backend']],
                           host=host_fields(current, 'prepared', files=[], input_sha256=store._hash(store._encode(scope))))
        row = dict(version=1, id=identity, nonce=nonce, project=str(root), wave=None, task=None, files=[],
                   backend=current['backend'], session=current['session'], run=current['run'],
                   call_id=None, agent_id=None, parent_agent_id=None, phase='prepared', outcome='running',
                   ready=None, receipts=[], boot=budget.boot_identity(), command_python=sys.executable,
                   command_scripts=str(Path(__file__).resolve().parent),
                   before_sha256=None, after_sha256=None, deadline_epoch=end, deadline_monotonic=cap,
                   budget_identity=budget_identity, trace=span.identity, review=scope, review_revision=revision,
                   execution_route=plan, effect_id=plan['steps'][0]['effect_id'], review_auto=auto,
                   cancel_file=str(path/('cancel-'+identity+'-'+nonce)))
        if current.get('codex_hooks'):
            row['codex_hooks'] = True
        if supplement:
            row['supplement'] = supplement
            quality = module('goal_quality')
            raw = load(path/('review-return-'+supplement['ticket']+'.json'))
            row['supplement_questions'] = quality.supplement_questions(
                root, scope, quality.review_report(raw['result']), supplement, codex_hooks=row.get('codex_hooks'))
            if recovered_ticket and rejected_reason:
                rejected_path, rejected = get(path, recovered_ticket)
                if (rejected['session'] == row['session'] and rejected['run'] == row['run']
                        and rejected.get('supplement') == supplement
                        and rejected.get('supplement_questions') == row['supplement_questions']):
                    row['supplement_feedback'] = dict(attempt=rejected['id'], reason=quality.format_issue(rejected_reason))
                    rejected['supplement_rejection'] = row['supplement_feedback']
                    save(rejected_path, rejected)
        if process_record is not None:
            delivery = module('goal_delivery')
            rule = delivery.approved(root, process_record['objective'], process_record['authorization'])
            row['review_history'] = delivery.freeze_review_history(root, process_record, scope['artifact'], rule)
            row['review_index'] = delivery.review_index(root, process_record, rule, earlier_attempts)
        elif ordinary is not None:
            if 'initial_inventory' in ordinary and (names := history.project_files(root)) is not None:
                row['file_scope'] = dict(initial=ordinary['initial_inventory'], current=names,
                                         excluded=['.git','.goal'])
            # Mapped verification completes *inside* the command producing the dispatch map.
            # Recording its later Bash return in ordinary-process would invalidate that map.
            evidence = history.review_rows(ordinary, scope)
            staged = context.staged_review_rows(root, current, scope, ordinary_native=True)
            if staged or ordinary.get('initial_lines'):
                history.bind_review_files(root, evidence[0], ordinary, history.scope_files(root, ordinary, request))
            if staged:
                evidence[0]['verification_sha256'] = staged[0]['verification_sha256']
                evidence.extend(staged[1:])
            row['review_history'] = module('goal_delivery').publish_review_history(root, evidence)
        elif needs_coverage and current.get('codex_hooks') and not desktop.exists():
            staged = context.staged_review_rows(root, current, scope)
            if staged:
                with crew.read_ledger(root) as (state, _):
                    prompt = origin_prompt(root, budget.runner_data((state/'runner.json').read_bytes()))
                initial = prompt.get('initial_files')
                if (initial and prompt.get('codex_turn') and prompt.get('project') == str(root)
                        and prompt.get('request') == current.get('request')):
                    staged[0]['initial_files'] = initial
                    history.bind_review_files(root, staged[0], prompt, initial)
                row['review_history'] = module('goal_delivery').publish_review_history(root, staged)
                row['staged_checks'] = True
        prior = max((a for a in earlier_attempts if a['run']==row['run'] and a.get('review_result')
                     and (a.get('review') or {}).get('contract')==scope['contract']),
                    key=lambda a:a['review_result']['recorded_at'],default=None)
        row['review_purpose'] = 'delivery'
        row['review_kind'] = 'supplement' if supplement else 'revision' if prior else 'initial'
        if prior and not supplement and not row.get('review_index'):
            row['revision_questions'] = dict(receipt=prior['id'],
                changed=[n for n,v in review_versions(root,row).items() if prior.get('review_versions',{}).get(n)!=v],
                obligations=[r['requirement'] for r in prior['review_result'].get('coverage',[])
                             if r.get('requirement') and r['requirement'] in request and r.get('verdict')!='PASS'])
        if row.get('supplement_feedback'):
            row['review_kind'] = 'format-retry'
        elif recovered_ticket and rejected_reason and not supplement:
            _, rejected = get(path,recovered_ticket)
            if rejected['review']==scope and context.quality.delivery_review(rejected):
                row['review_kind'] = 'format-retry'
                row['format_feedback'] = dict(attempt=rejected['id'],reason=module('goal_quality').format_issue(rejected_reason))
        bind_review_inputs(root,row)
        quality = module('goal_quality')
        review_key = quality.review_format_key(row)
        rejected = max((a for a in earlier_attempts if a.get('review_rejection') and not a.get('stale_return')
                        and quality.review_format_key(a) == review_key),
                       key=lambda a: a['review_rejection']['at'], default=None)
        if rejected:
            feedback = dict(attempt=rejected['id'], reason=rejected['review_rejection']['reason'])
            row['review_kind'] = 'format-retry'
            row['supplement_feedback' if supplement else 'format_feedback'] = feedback
            row['review_binding'] = quality.review_binding(row)
        target = path/('attempt-'+identity+'.json')
        save(target, row)
        # The native hook renders the persisted ticket. Even nested JSON in
        # the invitation must have the same key order before and after launch.
        return review_invitation(load(target))


def bind_review(root, state, row, observations):
    require(module('goal_quality').delivery_review(row), 'expected a current delivery ticket')
    scope = row['review']
    lines = []
    for item in observations:
        # The original bind protocol stores six pipe-delimited fields.
        observation = ' '.join(item['observation'].split()).replace('|', '｜')
        evidence = 'native-review: '+row['id']+' '+observation
        if item['artifact'] is not None:
            evidence += ' artifact: '+item['artifact']+' digest: '+item['sha256']
        lines.append('|'.join([item['id'], item['verdict'], str(scope['iteration']), scope['artifact'], '-', evidence]))
    args = ['bind', '--project', str(root), '--operation-id', 'native-review-'+row['id']]
    with contextlib.redirect_stdout(io.StringIO()):
        store.bind_mutation(state, args, ('\n'.join(lines)+'\n').encode())


def freeze_visual_review(root, path, scope, report, verdicts, quality, previous):
    declaration = scope['visual']
    criterion = declaration['ac']
    visual = report.get('visual')
    quality.validate_review(root, declaration['views'], visual, observation=True)
    grades = {item['id']: item for item in verdicts}
    if criterion+'#good' in scope['judgments']:
        require(grades.get(criterion+'#good', {}).get('verdict') == 'PASS'
                and grades.get(criterion+'#bad', {}).get('verdict') == 'FAIL',
                'review-result: visual calibration must distinguish both frozen fixtures')
    item = grades[criterion]
    require(item['artifact'] in {v['artifact'] for v in visual['views'].values()},
            'review-result: visual verdict must cite a reviewed image')
    observed = {v['verdict'] for v in visual['views'].values()}
    if visual['findings'] or 'FAIL' in observed:
        require(item['verdict'] == 'FAIL', 'review-result: unresolved visual findings require FAIL')
    elif 'UNVERIFIABLE' in observed:
        require(item['verdict'] == 'UNVERIFIABLE', 'review-result: missing visual evidence requires UNVERIFIABLE')
    else:
        require(item['verdict'] == 'PASS', 'review-result: visual verdict disagrees with the view results')
        quality.validate_review(root, declaration['views'], visual)
    raw = store._encode(visual)
    digest = store._hash(raw)
    target = safe(path/('quality-'+digest+'.json'))
    if not target.exists():
        store._atomic(target, raw)
    require(target.read_bytes() == raw, 'review-result: frozen visual report changed')
    item.update(artifact=target.relative_to(root).as_posix(), sha256=digest)
    measurement = dict(criterion=criterion, report=item['artifact'], sha256=digest, verdict=item['verdict'],
                       views={name:{'sha256':v['sha256'], 'verdict':v['verdict']} for name,v in visual['views'].items()})
    if conflicts := module('goal_feedback').visual_conflicts(previous, measurement):
        measurement.update(verdict='UNVERIFIABLE', conflicts=conflicts)
        item.update(verdict='UNVERIFIABLE',
                    observation='PROBE=Compare the frozen views to the same rubric. REASON=Conflicting verdicts '
                    'on identical bytes for '+', '.join(conflicts)+'.')
    return measurement


def capture_review(root, ticket, receipt):
    """Accept the review only from the current native return for its ticket."""
    quality, context = module('goal_quality'), module('goal_context')
    current_view = None
    with locked(root) as (_, path):
        target, row = get(path, ticket)
        scope = row['review']
        current = active(path, root, row['session'], row['backend'])
        require(row['phase'] == 'returned' and row['ready'] and row['agent_id'] == native_identity(receipt)
                and row['run'] == current['run'] and not safe(Path(row['cancel_file'])).exists(),
                'review-result: native return has no active review attempt')
        return_sha = store._hash(store._encode(receipt))
        require(row.get('stale_return') != return_sha, 'review-result: stale at native return')
        require(return_sha in row['receipts'], 'review-result: native return was not observed for this attempt')
        try:
            validate_review_inputs(root,row)
        except ERRORS:
            row['stale_return'] = return_sha
            save(target,row)
            raise
        raw_return = path/('review-return-'+row['id']+'.json')
        if raw_return.is_file():
            require(load(raw_return)['return_sha256'] == return_sha, 'review-result: native return changed')
        else:
            save(raw_return, dict(version=1, ticket=row['id'], return_sha256=return_sha, result=receipt))
        with context.access(root, write=True) as (_, state, fd):
            cap, _ = budget.gate_limit(state, settlement=True)
            current_digest = context.protected(root, ['bash', str(Path(__file__).with_name('goal_gate.sh')),
                '--digest', '--project', str(root)], cap, fd)
            iteration = next(line for line in (state/'state.rec').read_text().splitlines() if line.startswith('iteration='))
            shown = row.get('sources_shown', {})
            if (current_digest['result'] != 0 or current_digest['stdout'].strip() != scope['artifact']
                    or store._hash((state/'goal.md').read_text().encode()) != scope['contract']
                    or int(iteration.split('=', 1)[1])+1 != scope['iteration']
                    or shown and not shown_sources_current(root, row, shown)):
                if current_digest['result'] == 0:
                    row['stale_return'] = return_sha
                    save(target, row)
                raise ValueError('review-result: artifact, contract, iteration or reviewed source changed during review')
            result = row.get('review_result')
            if result is None:
                try:
                    report = quality.review_report(receipt)
                    dispositions = []
                    checked_coverage = None
                    if parent := row.get('supplement'):
                        original = load(path/('review-return-'+parent['ticket']+'.json'))
                        prior = load(path/('attempt-'+parent['ticket']+'.json'))
                        require(all(prior['review'].get(k) == scope.get(k) for k in
                                    ('contract', 'iteration', 'artifact', 'process_basis', 'plan_files', 'request_files',
                                     'coverage_version', 'judgments', 'obligations'))
                                and prior['run'] == row['run']
                                and prior.get('supplement_needed') == parent and not prior.get('stale_return')
                                and original['ticket'] == prior['id'] and original['return_sha256'] == parent['return_sha256']
                                and store._hash(store._encode(original['result'])) == parent['return_sha256']
                                and parent['return_sha256'] in prior['receipts'], 'review-supplement: original binding changed')
                        require(set(report) == {'answers'}, 'review-supplement: return only the assigned answers')
                        original_report = quality.review_report(original['result'])
                        questions = quality.supplement_questions(
                            root, scope, original_report, parent, codex_hooks=row.get('codex_hooks'))
                        require(row['supplement_questions'] == questions, 'review-supplement: evidence changed during review')
                        report, dispositions = quality.apply_supplement(scope, original_report, questions, report['answers'])
                    elif scope.get('coverage') and isinstance(report.get('coverage'), list):
                        items = quality.supplement_items(scope, report, root=root)
                        if not items:
                            try:
                                checked_coverage = quality.coverage_rows(root, scope, report['coverage'])
                            except (quality.QualityError, OSError):
                                # A malformed row need not discard other signed observations.
                                versions = quality.cited_versions(root, report)
                                items = quality.supplement_questions(
                                    root, scope, report, dict(items={}, cited_versions=versions),
                                    codex_hooks=row.get('codex_hooks'))
                                if not items:
                                    raise
                        if items:
                            row['supplement_needed'] = dict(ticket=row['id'], return_sha256=return_sha, items=items,
                                history=row.get('review_history'), cited_versions=quality.cited_versions(root, report))
                            if scope.get('obligations'):
                                excerpts = [r['requirement'] for r in report['coverage']
                                            if isinstance(r, dict) and isinstance(r.get('requirement'), str)]
                                row['supplement_needed']['uncovered'] = list(dict.fromkeys(
                                    ref for _, ref, _ in quality.obligation_gaps(scope, excerpts)))
                            save(target, row)
                            raise ValueError('review-supplement: saved the native observations; prepare the targeted supplement')
                    sections = ({'coverage'} if scope.get('coverage') else set()) | ({'verdicts'} if scope['judgments'] else set())
                    require(sections <= set(report), 'review-result: expected report sections '+', '.join(sorted(sections)))
                    ambiguities = report.get('ambiguities', [])
                    require(isinstance(ambiguities, list) and all(isinstance(item, dict) for item in ambiguities),
                            'review-result: invalid reported ambiguities')
                    result = dict(
                        coverage=(checked_coverage if checked_coverage is not None else
                                  quality.coverage_rows(root, scope, report['coverage']) if 'coverage' in sections else []),
                        verdicts=quality.judged_rows(root, scope, report['verdicts']) if 'verdicts' in sections else [],
                        ambiguities=ambiguities,
                        return_sha256=return_sha, recorded_at=time.time())
                    if support := quality.confirm_support(root, scope, report):
                        result['support'] = support
                    if row.get('supplement'):
                        result.update(supplements=row['supplement']['ticket'], dispositions=dispositions)
                    if scope.get('visual'):
                        prior = [attempt['review_result']['visual'] for attempt in attempts(path)
                                 if attempt['id'] != row['id'] and attempt['run'] == row['run']
                                 and quality.delivery_review(attempt)
                                 and (attempt.get('review') or {}).get('contract') == scope['contract']
                                 and (attempt.get('review_result') or {}).get('bound_at')
                                 and attempt['review_result'].get('visual')]
                        result['visual'] = freeze_visual_review(root, path, scope, report, result['verdicts'], quality, prior)
                    for item in result['coverage']:
                        if row.get('review_history') and item['artifact'] == row['review_history']:
                            require(Path(item['artifact']).name == 'review-process-'+item['sha256']+'.jsonl',
                                    'review-result: cited process evidence differs from its frozen digest')
                except ValueError as exc:
                    error = str(exc)
                    if (scope.get('coverage') and not row.get('supplement_needed') and not row.get('review_rejection')
                            and (isinstance(exc, (quality.QualityError, json.JSONDecodeError))
                                 or error.startswith(('review-supplement: return only', 'review-result: expected report',
                                                      'review-result: invalid reported ambiguities')))):
                        row['review_rejection'] = dict(return_sha256=return_sha, at=time.time(),
                                                       reason=quality.format_issue(error))
                        save(target, row)
                    raise
                row['review_result'] = result
                save(target, row)
            require(result['return_sha256'] == return_sha, 'review-result: native return changed')
            if result['verdicts'] and 'bound_at' not in result:
                for item in result['verdicts']:
                    if item['artifact'] is not None:
                        require(quality.digest(quality.read_file(root, item['artifact'])) == item['sha256'],
                                'review-result: cited file changed before binding')
                bind_review(root, state, row, result['verdicts'])
                result['bound_at'] = time.time()
                save(target, row)
            if result.get('visual'):
                current_view = context.record_visual_decision(state, current, row, fd)
    if scope.get('review_phrases'):
        return module('goal_delivery').review_return(root, row, result)
    handoff = review_handoff(root, scope, row['id'], context, view=current_view)
    command = handoff.get('deliver', {}).get('ready_command')
    if command and command == handoff.get('next_command'):
        # Cache a hint only. A failed write here must never reject the bound verdict.
        with contextlib.suppress(*ERRORS), locked(root):
            marker = session_path(safe(path/'turns'), current['backend'], current['session'], 'review-ready')
            key = store._hash(command.encode())
            if (load(session_path(path, current['backend'], current['session'])) == current
                    and (not marker.exists() or load(marker).get('command_sha256') != key)):
                marker.parent.mkdir(mode=0o700, exist_ok=True)
                save(marker, dict(version=1, run=current['run'], auto=scope['auto'], command_sha256=key, spent=False))
    return handoff


def review_handoff(root, scope, attempt, context, *, error=None, view=None):
    refresh = [sys.executable, '-I', str(Path(context.__file__)), 'show', str(root), '--brief']
    if scope['auto']:
        refresh.append('--auto')
    if error is not None:
        result = dict(rejected_review=attempt, error=error, next_command=shlex.join(refresh),
                      instruction='Refresh the current map for the outstanding work.')
        with contextlib.suppress(*ERRORS, context.store.StoreError):
            view = context.show(root, scope['auto'])
            if gap := view.get('evidence_gap'):
                return dict(rejected_review=attempt, next='report-evidence-gap',
                            evidence_gap=gap, instruction=gap['instruction'])
            review = view.get('submissions', {}).get('close', {}).get('review', {})
            if (context.feedback.selected(view,'review','request-review') and not view['pending']
                    and review.get('artifact') == scope['artifact'] and review.get('prepare_command')):
                result.update(next_command=review['prepare_command'],
                              instruction='Run next_command and dispatch a fresh independent reviewer with the returned ticket.')
        return result
    if view is None:
        view = context.show(root, scope['auto'])
    close = view.get('submissions', {}).get('close', {})
    result = dict(receipt=attempt, reviewed_artifact=scope['artifact'], next=view['next'], refresh=shlex.join(refresh))
    route = context.feedback.current_plan(view)
    if not route:
        return dict(result, next='wait', instruction='Refresh the current map before further work.')
    result['execution_route'] = route
    if context.feedback.selected(view,'submit') and not view['pending']:
        if 'deliver' in view['submissions']:
            result['deliver'] = view['submissions']['deliver']
            if scope['artifact'] == view['binding']['artifact'] and (command := result['deliver'].get('ready_command')):
                result.update(next_command=command, instruction='Independent review passed. Run next_command as one Bash call now. '
                              'The Gate rechecks the saved files. Leave optional suggestions for the final report. '
                              'Reopen work only for a concrete unmet requirement or contradictory evidence. '
                              'On exit 0 with completion_verified=true, report the delivery to the user.')
        else:
            result['submit'] = close
    elif 'review' in close and route['action'] in ('review','request-review','repair-review','report-gap'):
        result['review'] = close['review']
    if context.feedback.selected(view,'repair-review'):
        result['instruction'] = (
            'Start with the cited project file and requirement. For a demonstrated defect, repair the product '
            'and check the failing example. For an evidence gap, test a concrete example that distinguishes the '
            'readings or supply the missing original evidence. If all readings accept the same behavior, '
            'demonstrate it with a scoped check. If outcomes differ and the sources cannot decide, ask for '
            'that specific decision. Keep the stamped contract and frozen checks intact. '
            'Use verify_after_repair on the saved files. Trace supplementary examples against the actual '
            'source when decisive. If a separate execution is necessary, use normal host permissions.')
        if view.get('verify_current'):
            result['verify_after_repair'] = view['verify_current']
            result['verify'] = view['verify_current']
        return result
    if (progress := view.get('loop_feedback')) and progress.get('artifact_current'):
        result['feedback'] = progress
        if progress.get('report') and progress['action'] != 'review':
            result['instruction'] = ('Read the frozen report at '+progress['report']+
                                     '. Act on the open view or conflicting observation before another full review.')
            return result
    if ('verify_current' in view and context.feedback.projected(view, 'verify')
            and 'deliver' not in result and 'submit' not in result):
        result['verify'] = view['verify_current']
    return result


def ordinary_author(root, request, initial):
    author = module('goal_context').author_contract(root/'.goal')
    ordinary = module('goal_ordinary')
    example = ordinary.draft_example(request, initial)
    if example:
        author['template'] = author['template'].replace('<command>', example)
        author['first_step'] = (
            'Inspect the original checker and preserve it verbatim. Use one mechanical AC for this command. '
            'Preserve the full objective. Check every other obligation against the saved files and the '
            'independent coverage review. Add a check only for a distinct, authorized gap. '
            'For any new example, vary one condition on a valid input and derive the expected outcome '
            'independently from the source. Leave unresolved assumptions for independent review. '
            'A script path on any check command line is frozen. Read pending script outputs as data '
            'inside the checker, relative to the project root. '
            'Verify new expectations before freezing them. Keep approval PENDING until the plan is ready.')
        if ordinary.draft_example(request, initial, staged_only=True):
            author['first_step'] += (
                ' Use verify_current to record the original check after stamping and before editing the product. '
                'Run it again on the repaired version.')
    else:
        evidence = module('goal_evidence')
        options = evidence.options(root, request, initial)
        author['evidence_options'] = options
        author['first_step'] += (
            ' '+options['instruction']+f' Host Python {sys.version.split()[0]} is at {sys.executable}. '
            'A tool inventory cannot prove business behavior. Use project files and the mapped checks directly. '
            'Keep missing information explicitly unknown. Separate recommendations from documented requirements. '
            'For source preservation use the observed Read digest. Avoid guessed counts or extra formatting rules.')
        if module('goal_quality').needs_citations(request):
            author['first_step'] += (
                ' Make each decision traceable to the governing source. Unless the user specifies another format, '
                'cite it next to the claim it supports, including the date or version when relevant.')
        if history.preserves_source(request):
            known = [evidence.preserve(n, sha) for n, sha in sorted(initial.items())[:6] if sha]
            if any(known):
                author['first_step'] += (' For files the user requires to remain unchanged, use this ready AC suffix '
                                         'instead of parsing shell output. Skip files to be edited.\n'+'\n'.join(filter(None, known)))
    author['first_step'] = ordinary.entry_advice(initial, supplied=bool(example)) + author['first_step']
    return author


def ordinary_handoff(root, current, payload, observed_write=None):
    """Project the existing map at a controller edit or stamp, under normal host permissions."""
    tool = payload.get('tool_input') or {}
    name = payload.get('tool_name')
    auto = False
    if name in ('Write', 'Edit'):
        target = tool.get('file_path')
        if not isinstance(target, str):
            return None
        if (root/target).resolve() not in (root/'.goal/goal.md', root/'.goal/work-plan.md'):
            if (name == 'Write' and current.get('review_transcript') and not payload.get('is_error')
                    and current['review_transcript'] == payload.get('transcript_path')
                    and not (root/'.goal/goal.md').exists()
                    and module('goal_ordinary').local_checker(root, current['request'], target)
                    and not session_path(root/'.goal/evidence/host/turns', current['backend'],
                                         current['session'], 'followup').exists()):
                return dict(hookSpecificOutput=dict(hookEventName='PostToolUse', additionalContext=(
                    'Write the draft with approved: PENDING and the work plan now. Include any needed '
                    'read-only calibration in the authorized checks. The returned stamp command runs them '
                    'before freezing the contract. No standalone checker invocation is needed.')))
            if not observed_write or observed_write not in module('goal_context').planned_files(root/'.goal'):
                return None
            if store.current_approval(root/'.goal') and (
                    not module('goal_ordinary').named_check(root/'.goal', current['request'])
                    or session_path(root/'.goal/evidence/host/turns', current['backend'], current['session'], 'followup').exists()):
                return None
    elif name == 'Bash':
        command = tool.get('command') or ''
        if 'goal_context.py' not in command or ' stamp' not in command:
            return None
        argv = shlex.split(command)
        prefix = [sys.executable, '-I', str(Path(__file__).with_name('goal_context.py').resolve())]
        if (len(argv) < 7 or argv[:3] != prefix or argv[3] not in ('submit', 'run')
                or argv[4] != str(root) or not re.fullmatch('[0-9a-f]{64}', argv[5])
                or argv[6:] not in (['stamp'], ['stamp', '--auto']) or shlex.join(argv) != command):
            return None
        auto = argv[-1] == '--auto'
    else:
        return None
    context = module('goal_context')
    try:
        view = context.show(root, auto)
    except context.store.StoreError:
        return None
    if view.get('paused') or view.get('expired') or view.get('binding', {}).get('verification_scope') != current['run']:
        return None
    command = None
    route = context.feedback.current_plan(view)
    if not route:
        return None
    if route['action'] in ('dispatch','wait'):
        step = 'delegate' if route['action']=='dispatch' else 'collect'
        command = view.get(step+'_command') if context.feedback.projected(view,step) else None
        if not command:
            return None
        instruction = 'Perform only this mapped worker action. Never edit the assigned target concurrently.'
    elif name in ('Write', 'Edit') and context.feedback.selected(view,'prepare'):
        author = context.author_contract(root/'.goal')
        stamp = view.get('submissions', {}).get('stamp', {})
        if not view.get('acceptance'):
            instruction = 'Record the original objective and its checks in '+author['path']+' using:\n'+author['template']
        elif stamp.get('repair_before_stamp'):
            instruction = stamp['repair_before_stamp']
        elif not (view['pending'] or view['accepted']):
            instruction = 'Add the business task and its actual file scope to '+author['work_plan']+' using:\n'+author['task_line']
        else:
            command = stamp.get('command')
            if not command:
                return None
            instruction = (stamp.get('before_approval', '') +
                           'Use this stamp command once the contract and work plan reflect the original request. '
                           'If the user explicitly authorized automatic approval, append --auto to this same command.')
    elif route['reason_code'] == 'required-initial' and context.feedback.projected(view, 'verify'):
        command = view.get('verify_current')
        instruction = 'Run this required baseline now, before editing the deliverable. Then follow the measured result.'
    elif observed_write and context.feedback.projected(view, 'verify'):
        command = view.get('verify_current')
        instruction = ('At the requested checkpoint or final edit run the standalone command. '
                       'It runs the frozen checks and records this revision.')
    elif context.feedback.selected(view,'implement','verify'):
        command = view.get('verify_current')
        instruction = 'Finish the planned work, then run this verification command on the saved deliverable.'
    elif context.feedback.selected(view,'submit'):
        command = view.get('submissions', {}).get('deliver', {}).get('ready_command')
        instruction = 'The independent review passed for this revision. Submit it to the final Gate.'
    elif context.feedback.selected(view,'review','request-review') and not view['pending']:
        command = view.get('submissions', {}).get('close', {}).get('review', {}).get('prepare_command')
        instruction = 'The saved scope is ready for independent review. Prepare the reviewer and use its returned ticket.'
    else:
        return None
    if command:
        instruction += ' Run the command on its own in Bash.\n'+command
    elif route['action'] != 'prepare':
        return None
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': instruction}}


def delivery_command(root, command):
    if not isinstance(command, str) or 'goal_context.py' not in command:
        return
    prefix = [sys.executable, '-I', str(Path(__file__).with_name('goal_context.py').resolve()), 'submit', str(root)]
    if '\n' in command and ' close ' in command.partition('\n')[0]:
        args = module('goal_ordinary').final_close(command)
        return args if args[:5] == prefix else None
    try:
        args = shlex.split(command)
    except ValueError:
        return
    if args == [*prefix[:3], 'receipt', str(root)]:
        return args if shlex.join(args) == command else None
    if (args[:5] == prefix and len(args) in (9, 10) and bool(re.fullmatch('[0-9a-f]{64}', args[5]))
            and args[6:-1] in (['deliver', '--review-note'], ['deliver', '--auto', '--review-note'])
            and bool(args[-1].strip()) and shlex.join(args) == command):
        return args


def redirect_model_end(root, path, current, payload):
    """Keep a model's work path on the bound delivery, leaving user controls available."""
    if not (current.get('codex_hooks') or current.get('review_transcript')) or payload.get('permission_mode') == 'plan':
        return
    tool = payload.get('tool_input')
    if payload.get('tool_name') != 'Bash' or not isinstance(tool, dict):
        return
    command = tool.get('command')
    if not isinstance(command, str) or ' end ' not in command:
        return
    prefix = r'^cd[ \t]+'+re.escape(shlex.quote(str(root)))+r'[ \t]*(?:&&|;)[ \t]*'
    literal = re.sub(prefix, '', command, count=1)
    if not control_command(root, path, current, dict(payload, tool_input=dict(tool, command=literal))):
        return
    argv = shlex.split(literal)
    if not (argv[3] == 'end' or argv[3] == 'run' and argv[6:7] == ['end']):
        return
    context = module('goal_context')
    view = context.show(root, auto=argv[-1] == '--auto')
    if gap := view.get('evidence_gap'):
        return deny(gap['instruction'])
    if context.feedback.selected(view,'submit','receipt') and (command := view.get('next_command')):
        return deny('The saved goal is ready for delivery. Run this exact command in its own tool call:\n'+command)


def mapped_shell_hint(root, current, payload):
    """Steer an opted-in unattended session before an unavailable shell prompt.

    This is a denial or a deferral to the native permission system, never an
    allow. The actual tool rules and the independent Gate remain authoritative.
    """
    name = payload.get('tool_name')
    writing = name in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')
    if ((not writing and name not in ('Bash','Grep','Glob','Read')) or not current.get('review_transcript')
            or current['review_transcript'] != payload.get('transcript_path')
            or payload.get('permission_mode') == 'plan' or payload.get('agent_id')):
        return
    request = current.get('request') or ''
    if name != 'Bash':
        inputs = payload.get('tool_input') or {}
        if writing:
            path = inputs.get('file_path') or inputs.get('notebook_path') or inputs.get('path')
            if (path and isinstance(path,str) and not (root/path).resolve().is_relative_to(root)
                    and module('goal_host_config').mapped_shell(root, request, writes=True)):
                return deny('No change made. That path is outside the authorized project. '
                            'Check the approved output name and use this exact project root: '+str(root))
            return
        path = inputs.get('file_path' if name=='Read' else 'path')
        if (path and isinstance(path,str) and not (root/path).resolve().is_relative_to(root)
                and module('goal_host_config').mapped_shell(root,request,reads=True)):
            return deny('This isolated task has project-local inputs. Search the copies under '+str(root)+
                        ' and use the registered checker. The installed runtime is outside the project.')
        return
    commands = module('goal_host_config').mapped_shell(root, request)
    if commands is None:
        return
    literal = (payload.get('tool_input') or {}).get('command') or ''
    if literal in commands:
        return
    for command in commands:
        if literal.startswith(command) and literal[len(command):].lstrip().startswith((';','&','|','>')):
            return deny('No command ran. Run the registered check alone. The result includes its exit status.\n'+command)
    try:
        args = module('goal_ordinary').standalone_words(literal)
    except ValueError:
        args = []
    # Native rules match the literal script path. A reconstructed ../package
    # can name the same file but still trigger a permission prompt. Offer the
    # installed map below, never normalize and execute the caller's command.
    if len(args) >= 4 and (args[0] == 'bash' or args[1] == '-I'):
        script_path = args[1] if args[0] == 'bash' else args[2]
        if not os.path.isabs(script_path) or os.path.normpath(script_path) != script_path:
            args = []
    if args and args[0] == 'bash' and len(args) >= 4 and args[-2:] == ['--project', str(root)]:
        if Path(args[1]).name in ('goal_gate.sh', 'goal_audit.sh', 'goal_ctl.sh'):
            return
    if len(args) >= 5 and args[1] == '-I' and args[4] == str(root):
        script = Path(args[2])
        if (script.name in ('goal_commands.py', 'goal_host.py', 'goal_context.py') and script.parent.name == 'scripts'
                and package_reference(Path(__file__).parents[1], script.parent.parent/'SKILL.md')):
            # A controller can copy prose after the entry flags as an extra
            # positional argument. A mapped session here is already bound.
            if (script.name == 'goal_host.py' and args[3] == 'enter' and args[5:6] == ['--context']
                    and any(not word.startswith('-') and prev not in ('--session', '--backend')
                            for prev, word in zip(args[5:], args[6:]))):
                refresh = shlex.join([sys.executable, '-I', str(Path(__file__).with_name('goal_context.py')),
                                      'show', str(root), '--brief'])
                return deny('No command ran. Extra argument after the entry flags. This session is already '
                            'bound. Continue with the current map. To refresh it run only this line:\n'+refresh)
            if script.name != 'goal_context.py' or args[3] in ('verify','delegate','collect'):
                return
            if args[3]=='show' and args[5:] in ([], ['--brief'], ['--auto'], ['--auto','--brief']):
                return
            if args[3]=='receipt' and len(args)==5:
                return
            if len(args)>=7 and args[3] in ('run','submit'):
                if (args[3]=='submit' and args[6]=='close' and args[-2:]==['--input','-']
                        and '\n' in literal.strip()):
                    # standalone_words has already validated one quoted JSON heredoc.
                    body = json.loads(literal.strip().partition('\n')[2].rpartition('\n')[0])
                    context = module('goal_context')
                    if context.DERIVED_CLOSE_FIELDS.intersection(body):
                        return deny('No command ran. This submission would be rejected. Supply only the '
                                    'judgments in submissions.close.template, not the close_input file fields. '
                                    'Follow the current map first. An open review or check still blocks delivery.')
                    if body.get('exit_signal') == 'yes':
                        view = context.show(root, '--auto' in args[7:])
                        review = view.get('submissions', {}).get('close', {}).get('review', {})
                        if review.get('coverage') is not None:
                            step = module('goal_ordinary').next_action(view)
                            return deny('No command ran. Independent coverage is still open. '
                                        'A final claim cannot settle this revision. ' +
                                        (step or 'Follow the current review map before requesting acceptance.'))
                if args[6]=='stamp' or args[3]=='submit' and (
                        args[6]=='deliver' and '--review-note' in args or args[6]=='close' and args[-2:]==['--input','-']):
                    return
            if (root/'.goal').is_dir():
                view = module('goal_context').show(root)
                step = module('goal_ordinary').next_action(view)
                if step:
                    return deny('No command ran. That operation is not on the current map. '+step)
    context = shlex.join([sys.executable, '-I', str(Path(__file__).with_name('goal_context.py')),
                          'show', str(root), '--brief'])
    return deny('No command ran. This unattended session uses mapped commands only. Use Read on inputs, '
                'Edit or Write for the planned files. Put necessary authorized, read-only acceptance checks '
                'in the draft and run the mapped stamp and verifier, never a standalone probe. Do not '
                'repackage unapproved actions as checks. If the objective needs another permission, state '
                'the missing permission and preserve work. Next action map:\n'+context)


def project_action(root, current, payload):
    """Keep already approved, standalone project actions recognizable to native permissions."""
    if (payload.get('tool_name') != 'Bash' or payload.get('cwd') != str(root)
            or payload.get('agent_id') or payload.get('permission_mode') == 'plan'):
        return None
    tool = payload.get('tool_input') or {}
    command = tool.get('command')
    prefix = 'cd '+shlex.quote(str(root))+' && '
    if not isinstance(command, str) or not command.startswith(prefix):
        return None
    literal = command[len(prefix):]
    try:
        args = shlex.split(literal)
    except ValueError:
        return None
    if not args or shlex.join(args) != literal or '\n' in literal:
        return None
    requested = history.check_source(root, current.get('request') or '', literal)
    scripts = Path(__file__).resolve().parent
    mapped = (len(args) >= 5 and args[:2] == [sys.executable, '-I'] and args[4] == str(root)
              and (args[2] == str(scripts/'goal_context.py') and args[3] in ('verify', 'submit', 'show')
                   or args[2] == str(scripts/'goal_host.py') and args[3] in ('enter', 'prepare-review')))
    if requested or mapped:
        return dict(hookSpecificOutput=dict(hookEventName='PreToolUse', updatedInput=dict(tool, command=literal)))


def read_facts(row):
    return (f"{row['size']} bytes, {row['cost']} text lines, {row['lf']} LF bytes "
            f"({row['crlf']} CRLF pairs), final newline {row['final_newline']}")


def first_read_snapshots(root, current):
    marker = session_path(root/'.goal/evidence/host', current['backend'], current['session'], 'method-reads')
    if not marker.is_file():
        return {}
    saved = load(marker)
    owner = [current['run'], current['backend'], current['session'], current['review_transcript'], None, goal_control(root)]
    first = {}
    if saved.get('owner') == owner:
        for row in saved['reads']:
            if history.local_name(row.get('path')):
                first.setdefault(row['path'],row)
    return first


def baseline_hint(root, current, payload):
    """Compare current bytes with an entry snapshot or a complete native read."""
    if (payload.get('tool_name') != 'Bash' or payload.get('agent_id')
            or payload.get('permission_mode') == 'plan' or not current.get('review_transcript')
            or payload.get('transcript_path') != current['review_transcript']
            or payload['tool_input'].get('run_in_background')):
        return
    command = (payload.get('tool_input') or {}).get('command')
    request = current.get('request') or ''
    if (not isinstance(command, str) or not request or command in request or '\n' in command
            or not re.search(r'shasum|sha256| -c ', command) or re.search(
                r'hash|digest|checksum|sha-?\d+|shasum|wc -c|byte count|哈希|摘要|校验和|指纹|字节数', request, re.I)):
        return
    try:
        words = shlex.split(command)
    except ValueError:
        return
    readback = False
    reads = first_read_snapshots(root, current)
    if (words[:1] == ['ls'] and '&&' in words and not (root/'.goal/goal.md').exists()
            and not re.search(r'\.goal\b|ledger|账本', request, re.I)):
        split = words.index('&&')
        if (split < 2 or any(not re.fullmatch('-[al1]+',w) for w in words[1:split-1])
                or root/words[split-1] != root/'.goal'):
            return
        words = words[split+1:]
    assertion = re.fullmatch(
        r'case "\$\(shasum -a 256 ([\w./-]+)\)" in ([0-9a-f]{64})\*\) exit 0;; \*\) exit 1;; esac',command)
    if (assertion and not (root/'.goal/goal.md').exists() and history.preserves_source(request)):
        # The proposed assertion itself is not evidence of the digest or exit status.
        path = root/assertion[1]
        if not path.is_relative_to(root) or reads.get(path.relative_to(root).as_posix(),{}).get('before') != assertion[2]:
            return
        names = [assertion[1]]
        readback = True
    elif words[:3] == ['shasum', '-a', '256']:
        names = words[3:]
    elif words[:1] == ['sha256sum']:
        names = words[1:]
    elif (len(words) >= 3 and words[0] in ('python3','python',sys.executable) and words[-2] == '-c'
          and all(re.fullmatch('-[BISEs]+',w) for w in words[1:-2])):
        literal = re.fullmatch(
            r"import hashlib,\s*pathlib;\s*print\(hashlib\.sha256\(pathlib\.Path\((['\"])([^'\"]+)\1\)"
            r"\.read_bytes\(\)\)\.hexdigest\(\)\)", words[-1])
        if not literal:
            # Bare display of a previously read input. Never infer the output of
            # analysis code, or offer a partial read as a byte-level observation.
            literal = re.fullmatch(
                r"""(?:import sys;\s*)?(\w+)\s*=\s*open\((['"])([^'"]+)\2,\s*['"]rb['"]\)\.read\(\)"""
                r""";\s*(?:print|sys\.stdout\.write)\(repr\(\1\)\)""",words[-1])
            readback = True
        if not literal:
            return
        names = [literal[3] if readback else literal[2]]
    else:
        return
    if '&&' in names:
        if (len(names) not in (5,6) or names[1:-1] not in (['&&','wc','-c'],['&&','wc','-c','<'])
                or root/names[0] != root/names[-1]):
            return
        names = names[:1]
    if (not names or len(names) > 12 or any(name.startswith('-') or not (root/name).is_relative_to(root)
            or re.search(r'[$;|&<>*?~\x60]', name) for name in names)):
        return
    names = [(root/name).relative_to(root).as_posix() for name in names]
    target = history.record_path(root, current['run'])
    if not target.is_file():
        return
    record = load(target)
    initial = record.get('initial_files') or {}
    if store.current_approval(root/'.goal'):
        # After editing, the entry version can no longer describe a deliverable.
        # Only answer a redundant, literal digest query on known versions.
        if (record.get('run') != current['run'] or record.get('pending') or readback
                or words[:1] not in (['shasum'],['sha256sum']) or '&&' in words
                or history.check_source(root, request, command)):
            return
        supplied = {e['path']:e['sha256'] for e in record['events']
                    if e['type'] == 'write' and e.get('session') == current['session']}
        expected = {n:supplied.get(n, initial.get(n)) for n in names}
        if not all(re.fullmatch('[a-f0-9]{64}',v or '') for v in expected.values()):
            return
        context = module('goal_context')
        view = context.show(root)
        if (view.get('binding',{}).get('verification_scope') != current['run']
                or not context.feedback.selected(view,'submit','account','review','request-review')
                or view.get('evidence_gap') or not (action := module('goal_ordinary').next_action(view))
                or history.hashes(root, names) != expected):
            return
        rows = [f"{digest}  {n}  (matches " + ('observed write)' if n in supplied else 'entry snapshot)')
                for n,digest in expected.items()]
        return ('No command ran. These current SHA-256 values only identify the files. '
                'Keep all required checks and independent review.\n'+'\n'.join(rows)+'\n'+action)
    expected = {n: initial.get(n,reads.get(n,{}).get('before')) for n in names}
    facts = {n:read_facts(r) for n,r in reads.items() if 'size' in r and r.get('before') == expected.get(n)}
    if readback and not all(name in facts for name in names):
        return
    if not all(re.fullmatch('[a-f0-9]{64}', expected.get(name) or '') for name in names):
        return
    sizes = {}
    if history.hashes(root, names, sizes=sizes) != expected:
        return
    rows = [f"{expected[n]}  {n}  (" + facts.get(n, str(sizes[n])+' bytes') + ', matches ' +
            ('entry snapshot)' if n in initial else 'observed Read)') for n in names]
    suffixes = [module('goal_evidence').preserve(n, expected[n]) for n in names]
    return ('Unchanged SHA-256 values. No command ran. A Read proves only the observed version. '
            'For any required byte preservation, put a read-only comparison in the draft. '
            'The mapped stamp tests those checks. Skip separate shell experiments. '
            'Keep the requested checks in the contract. Continue with the draft and work plan.\n' + '\n'.join(rows)
            + ('\nReady AC suffixes for unchanged inputs only:\n'+'\n'.join(filter(None,suffixes)) if any(suffixes) else ''))


def missing_stamp_hint(root, current, payload, cmd):
    """Recover a missing plugin entry only by refreshing the bound draft map."""
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return
    if (len(argv) not in (7,8) or argv[:2] != [sys.executable,'-I'] or argv[3:5] != ['submit',str(root)]
            or not re.fullmatch('[a-f0-9]{64}',argv[5]) or argv[6:] not in (['stamp'],['stamp','--auto'])
            or payload.get('transcript_path') != current['review_transcript']
            or payload['tool_input'].get('run_in_background') or shlex.join(argv) != cmd):
        return
    mistaken = Path(argv[2])
    if (not mistaken.is_absolute() or mistaken.parent.name != 'scripts'
            or not re.fullmatch(r'goal_\w+\.py',mistaken.name) or mistaken.exists() or mistaken.is_symlink()
            or not package_reference(Path(__file__).parents[1], mistaken.parent.parent/'SKILL.md')):
        return
    context = module('goal_context')
    view = context.show(root)
    stamp = view.get('submissions',{}).get('stamp',{}).get('command')
    if (context.feedback.selected(view,'prepare') and view.get('binding',{}).get('verification_scope') == current['run'] and stamp
            and not view.get('paused') and not view.get('expired') and (view['pending'] or view['accepted'])):
        return ('That plugin script does not exist. No command ran. Copy the current stamp command exactly. '
                'Append --auto only with explicit authorization.\n'+stamp)
    return


def duplicate_criterion(root, current, payload, cmd, *, draft, inline):
    request = current['request']
    if not cmd or cmd in request:
        return
    script_call = re.fullmatch(r'(?:python3?|node|ruby|perl|php|sh|bash|'+re.escape(sys.executable)+
                               r') (?:-[BISEs]+ )*([\w./-]+)((?: [\w./-]+)*)', cmd)
    if not inline and not script_call:
        return
    script = script_call[1].removeprefix('./') if script_call else None
    if script_call and script != script_call[1]:
        cmd = cmd[:script_call.start(1)]+script+cmd[script_call.end(1):]
    criterion = history.check_source(root, request, cmd, draft_hint=draft)
    if not criterion or not criterion.startswith('AC-'):
        return
    if not inline:
        # Match the command literally against the contract first. Only normalize
        # the path for confinement, never to substitute a different command.
        for arg in script_call[2].split():
            if '/' in arg:
                path = root/arg
                if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
                    return
        if Path(script).is_absolute():
            if not Path(script).is_relative_to(root) or str(Path(script)) != script:
                return
            script = Path(script).relative_to(root).as_posix()
        local = script.removeprefix('.goal/checks/')
        if (payload.get('transcript_path') != current['review_transcript']
                or payload['tool_input'].get('run_in_background')
                or draft and local == script
                or not history.local_name(local) or local.startswith(('-', '/'))
                or Path(script).name in request
                or not (root/script).is_file() or (root/script).resolve() != root/script):
            return
    return criterion


def separate_draft_checks(root, current, payload, command):
    """Suggest registered cases without assuming a combined call is equivalent."""
    if len(command) > 4096 or '.goal/checks/' not in command:
        return
    words = command.split(' ')
    for count in range(2, min(12,len(words)-2)+1):
        arguments = words[-count:]
        if not all(re.fullmatch(r'\w[\w-]*',arg) for arg in arguments):
            break
        if len(set(arguments)) != count:
            break
        prefix = ' '.join(words[:-count])+' '
        found = [duplicate_criterion(root,current,payload,prefix+arg,draft=True,inline=False)
                 for arg in arguments]
        if all(found) and len(set(found)) == count:
            return found


def verification_hint(root, current, payload):
    """Suggest the scoped verifier for an exact duplicate of a model-authored AC."""
    cmd = (payload.get('tool_input') or {}).get('command')
    request = current.get('request') or ''
    if (not current.get('review_transcript') or not isinstance(cmd, str) or not request or cmd in request):
        return
    context = [sys.executable, '-I', str(Path(__file__).with_name('goal_context.py'))]
    if (cmd == shlex.join([*context, 'status', str(root)]) and not payload['tool_input'].get('run_in_background')
            and payload.get('transcript_path') == current['review_transcript']):
        return ('No command ran. The current goal map is available through show. Use this exact command:\n'
                + shlex.join([*context, 'show', str(root), '--brief']))
    if ' submit ' in cmd and ' stamp' in cmd and not store.current_approval(root/'.goal'):
        return missing_stamp_hint(root, current, payload, cmd)
    binding = history.check_binding(root, request, cmd)
    if binding and 'status_prefix' in binding and binding['command'] not in request:
        # This wrapper still represents an exact contract check. Prefer the
        # original verifier over suggesting a standalone permissions request.
        cmd = binding['command']
    inline = ' -c ' in cmd
    if not inline and not re.match(r'(?:python3?|node|ruby|perl|php|sh|bash|'+re.escape(sys.executable)+r') ',cmd):
        return
    # Combined checks are redundant only when every invocation independently
    # matches a scoped AC. A pipeline, unknown suffix or mixed command stays native.
    commands = [cmd] if inline else re.split(r'[ \t]*(?:;|&&)[ \t]*',cmd)
    if len(commands) > 12 or payload['tool_input'].get('run_in_background'):
        return
    draft = not store.current_approval(root/'.goal')
    criteria = []
    grouped = False
    for part in commands:
        ac = duplicate_criterion(root, current, payload, part, draft=draft, inline=inline)
        if not ac:
            if not draft or inline or len(commands) != 1:
                return
            criteria = separate_draft_checks(root, current, payload, cmd)
            if not criteria:
                return
            grouped = True
            break
        criteria.append(ac)
    criterion = ', '.join(dict.fromkeys(criteria))
    ctx = module('goal_context')
    view = ctx.show(root)
    if view.get('binding', {}).get('verification_scope') != current['run']:
        return
    if not draft:
        if ctx.feedback.selected(view, 'review','request-review','submit','account'):
            guide = module('goal_ordinary')
            rows = ctx.staged_review_rows(root, current, view['binding'], ordinary_native=True)
            action = guide.next_action(view)
            if action and all(guide.current_pass(view, rows, ac) for ac in criteria):
                return (criterion+' already passed on these bytes in the full verification. No command ran. '
                        'Keep required separate checks and any unresolved review obligations open. '
                        'Do not disable the sandbox for an optional rerun.\n'+action)
            return
        if not view.get('stamped') or not view.get('verify_current') or not ctx.feedback.projected(view, 'verify'):
            return
    if draft:
        submission = view.get('submissions', {}).get('stamp', {})
        stamp = submission.get('command')
        if (not ctx.feedback.selected(view, 'prepare') or not stamp
                or not (view['pending'] or view['accepted'])):
            return
        description = ('The draft registers the arguments separately in ' if grouped else 'Draft includes ')
        if submission.get('repair_before_stamp'):
            return 'The standalone command did not run. '+submission['repair_before_stamp']
        return (description+criterion+'. The standalone command did not run. '+
                submission.get('before_approval', '')+'Confirm the draft and '
                'plan cover the original request. This command runs all draft checks before approval. '
                'Append --auto only with explicit authorization. Follow the verification handoff after stamping.\n'
                +stamp)
    verify = view['verify_current']
    return ('The frozen verifier includes '+criterion+'. This standalone command did not run. '
            'Use this command to run all criteria and record evidence for review:\n'+verify)


def sample_of_write(root, current, record, cmd, guide):
    edit = next((r for r in reversed(record['events']) if r['type'] == 'write'), None)
    if not edit or record['run'] != current['run'] or edit['session'] != current['session']:
        return
    name = edit['path']
    if guide.sample(root, cmd, name) and history.hashes(root, [name]).get(name) == edit['sha256']:
        return edit


def record_boundary(path, current, payload, cause, action, basis, target):
    """Store typed pre-verification evidence off the revision path. No tool text."""
    identity = {k: current.get(k) for k in ('project','backend','run','session','binding_id')}
    identity.update(call=payload.get('tool_use_id'), turn=payload.get('turn_id'), target=target)
    if not identity['call'] and not identity['turn']:
        return
    key = store._hash(store._encode(identity))
    folder = safe(path/'turns')
    folder.mkdir(mode=0o700, exist_ok=True)
    receipt = safe(folder/('boundary-'+key+'.json'))
    if receipt.exists():
        return
    contract = path.parents[1]/'goal.md'
    before = dict(identity, request_sha256=store._hash((current.get('request') or '').encode()),
                  contract=store._hash(contract.read_bytes()) if contract.is_file() and not contract.is_symlink() else None,
                  tool=payload.get('tool_name'), basis=basis, stage='approved' if store.current_approval(path.parents[1]) else 'draft')
    save(receipt, dict(version=1, id=key, at=time.time(), before=before,
                       before_sha256=store._hash(store._encode(before)), cause=cause,
                       advised_action=action, disposition='intercepted'))


def offer_once(root, path, current, payload, kind, basis, message):
    """Offer guidance for distinct optional calls without granting permissions."""
    tool = payload['tool_input']
    key = store._hash(store._encode([payload['tool_name'], tool.get('command'), tool.get('file_path'),
                                     tool.get('path'), tool.get('pattern')]))
    if kind in ('temporary-probe', 'scratch-before-stamp', 'scratch-before-draft'):
        key = store._hash(store._encode([kind, basis]))
    if kind == 'inline':
        # Smoke and post-edit verification are distinct opportunities. A retry
        # within either phase still goes back to the host's normal permissions.
        key = store._hash(store._encode([key, bool(store.current_approval(root/'.goal'))]))
    marker = session_path(safe(path/'turns'), current['backend'], current['session'], kind)
    with locked(root):
        if (load(session_path(path, current['backend'], current['session'])) != current
                or (goal_control(root) or {}).get('mode') == 'paused'):
            return
        prior = load(marker) if marker.is_file() else {}
        seen = prior.get('seen', []) if prior.get('basis') == basis and prior['run'] == current['run'] else []
        if key in seen or kind == 'optional-preflight' and len(seen) >= 3:
            return
        if kind == 'optional-preflight' and seen:
            message = ('No command ran. Repeated setup probes have left the requested work pending. '
                       'Use Read on the target, then write .goal/goal.md with approved: PENDING and '
                       '.goal/work-plan.md. Apply the scoped change once any required baseline is captured. '
                       'Test the actual behavior with an authorized check. A static inspection alone cannot '
                       'prove runtime behavior. Keep missing evidence open for review. If this separate '
                       'operation is essential, retry it directly under normal host permissions.')
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        save(marker, dict(version=1, run=current['run'], basis=basis, seen=[*seen[-31:], key]))
        record_boundary(path, current, payload, kind, 'verify' if kind == 'baseline' else 'change', basis, key)
    return deny(message)


def ordinary_probe(root, path, current, payload):
    """Offer a current action once. A retry always goes through normal host checks."""
    tool = payload.get('tool_input') or {}
    cmd = tool.get('command')
    request = current.get('request') or ''
    transcript = current.get('review_transcript')
    if (payload.get('tool_name') != 'Bash' or payload.get('agent_id') is not None
            or not transcript or payload.get('transcript_path') != transcript
            or not isinstance(payload.get('cwd'), str) or Path(payload['cwd']).resolve() != root
            or payload.get('permission_mode') == 'plan'
            or tool.get('run_in_background') or not isinstance(cmd, str) or not cmd or not request
            or (cmd not in request and not re.search(r'\.\./.*goal_context\.py|\||<<| -[cer] | --eval |;[ \t]*echo ', cmd))
            or session_path(path/'turns', 'claude', current['session'], 'followup').exists()):
        return
    guide = module('goal_ordinary')
    run = current['run']
    drafted = (root/'.goal/goal.md').exists()
    if cmd in request:
        if not drafted or not any(path.glob('attempt-*.json')):
            return
        criterion = history.check_source(root, request, cmd)
        record = load(history.record_path(root, run))
        if (not criterion or not criterion.startswith('AC-') or record['pending'] or record['run'] != run
                or not guide.single_check(request, record.get('initial_files') or {}, cmd)):
            return
        kind, basis = 'reviewed-check', run
        reason = ('The requested check already passed on this revision. A new standalone check can '
                  'invalidate the review. The final Gate runs the original checks again.')
    elif binding := history.check_binding(root, request, cmd):
        check = binding['command']
        if ('status_prefix' in binding and history.check_source(root, request, check)
                and not history.check_source(root, request, cmd)):
            return offer_once(root, path, current, payload, 'standalone-check', run,
                              'No command ran. The native tool exposes the actual exit code. Run the original '
                              'check on its own to preserve its result and project permissions.\n'+check)
        return
    elif not drafted:
        record = load(history.record_path(root, run))
        initial = record.get('initial_files') or {}
        example = guide.draft_example(request, initial)
        if not example or not (guide.draft_probe(cmd, example) or sample_of_write(root, current, record, cmd, guide)):
            return
        kind, basis = 'draft-example', run
        author = ordinary_author(root, request, initial)
        reason = ('This experiment is separate from the requested check. '+author['first_step'])
        action = ('Write '+author['path']+' using the following template:\n'+author['template']+
                  'Then record the deliverable in '+author['work_plan']+' using '+author['task_line']+'.')
    elif 'goal_context.py' in cmd and guide.noncanonical_path(root, run, shlex.split(cmd)):
        kind, basis = 'verify-path', run
        reason = 'The path differs from the mapped verifier. Copy the installed verification command exactly.'
    else:
        if 'goal_context.py' in cmd or not store.current_approval(root/'.goal'):
            return
        record = load(history.record_path(root, run))
        edit = sample_of_write(root, current, record, cmd, guide)
        if not edit or edit['path'] not in module('goal_context').planned_files(root/'.goal'):
            return
        kind, basis = 'sample', [edit['path'], edit['sha256']]
        reason = ('This extra example is outside the original check. Trace it against the source if decisive. '
                  'Keep any unresolved case open for independent review.')
    if drafted:
        context = module('goal_context')
        view = context.show(root)
        if view.get('binding', {}).get('verification_scope') != run or not view.get('stamped'):
            return
        if kind == 'sample' and context.feedback.selected(view, 'review','request-review','submit','account'):
            kind = 'sample-after-verification'
            reason = ('Use the saved check results and inspect the source for this optional example. '
                      'State what remains unverified for the reviewer. Preserve separately required tests.')
        if kind == 'reviewed-check':
            rows = context.staged_review_rows(root, current, view['binding'], ordinary_native=True)
            if not guide.reviewed_check(view, rows, criterion):
                return
        action = guide.next_action(view)
        if not action:
            return
    return offer_once(root, path, current, payload, kind, basis,
                      'No command ran. '+reason+' Follow the mapped step below first unless a separate command '
                      'is necessary. A deliberate retry uses normal host permissions.\n'+action)


def help_probe(package, words):
    """Recognize help-only commands, including two independent help listings."""
    parts = [[]]
    for word in words:
        if word == ';':
            parts.append([])
        else:
            parts[-1].append(word)
    if len(parts) == 3 and parts[1] == ['echo', '---']:
        parts.pop(1)
    return len(parts) <= 2 and all(
        len(group) >= 4 and group[0] in (sys.executable, 'python3') and group[1] == '-I'
        and group[2] in (str(package/'scripts/goal_host.py'), str(package/'scripts/goal_context.py'),
                         str(package/'scripts/goal_commands.py'))
        and (group[3] in ('-h', '--help') or group[2:4] == [str(package/'scripts/goal_commands.py'), 'help'])
        and (len(group) == 4 or
        (group[4:-1] == ['2', '>&', '1', '|', 'head'] and re.fullmatch(r'-\d+', group[-1])))
        for group in parts)


def checkpoint_requirement(root, current):
    """Recover the literal pre-edit check and named files from the original entry."""
    request = current.get('request') or ''
    if 'before' not in request.lower() and '修改前' not in request:
        return
    runner = budget.runner_data((root/'.goal/runner.json').read_bytes())
    if checkpoint := current.get('tool_checkpoint'):
        if (runner.get('origin',{}).get('kind') != 'tool'
                or checkpoint.get('run') != current.get('run') or runner['run'] != current['run']
                or checkpoint.get('request_sha256') != store._hash(request.encode())):
            return
        initial = checkpoint['initial_files']
    else:
        prompt = origin_prompt(root, runner)
        initial = prompt.get('initial_files') or {}
        if not (prompt.get('codex_turn') or current.get('review_transcript')) or prompt.get('request') != request:
            return
    command = module('goal_ordinary').draft_example(request, initial, staged_only=True)
    if not command:
        return
    known = {name: digest for name, digest in initial.items()
             if digest == 'missing' or re.fullmatch('[a-f0-9]{64}', digest or '')}
    return command, known


def witnessed_initial(root, current, command, known):
    if not current.get('review_transcript'):
        return False
    path = history.record_path(root, current['run'])
    if not path.is_file():
        return False
    record = load(path)
    if record.get('run') != current['run']:
        return False
    for row in record['events']:
        if row['type'] == 'write' and row['path'] in known:
            return False
        if (row['type'] == 'check' and row.get('command') == command
                and (row['outcome'] == 'returned' or row.get('exit_code') == 1)
                and all(row['before'].get(k) == v == row['after'].get(k) for k,v in known.items())):
            return True
    return False


def pending_checkpoint(root, current):
    """Use the same before-edit obligation in the action map and in verification."""
    requirement = checkpoint_requirement(root, current)
    if requirement and not witnessed_initial(root, current, *requirement):
        return requirement


def entry_checkpoint(root, current):
    """Bind the first measured version to prompt inputs for explicit pre/post checks."""
    requirement = pending_checkpoint(root, current)
    if not requirement:
        return
    command, known = requirement
    request = current['request']
    criterion = history.check_source(root, request, command)
    if not criterion or not criterion.startswith('AC-'):
        return
    identities = {}
    files = history.hashes(root, known, identities=identities)
    result = dict(criterion=criterion, initial_files=known, files=files,
                  request_sha256=store._hash(request.encode()), command_sha256=store._hash(command.encode()))
    # For explicit entry there is no native write hook. A restored digest
    # alone cannot prove the original files were untouched before the check.
    original = (current.get('tool_checkpoint') or {}).get('identities',{})
    changed = [name for name, ref in original.items() if identities.get(name) != ref]
    if changed:
        result['changed_before_check'] = changed
    return result


def before_checkpoint_edit(root, current, targets):
    if targets and (current.get('delegation') or (current.get('routing_profile') or {}).get('routing')):
        context = module('goal_context')
        view = context.show(root)
        plan = context.feedback.current_plan(view)
        if not plan:
            return deny('No current worker decision. Refresh the map before editing.')
        assigned = (current.get('delegation') or {}).get('driver', {}).get('implementation_target')
        if assigned and not view.get('stamped') and (root/assigned).resolve() in targets:
            return deny('No file was edited. A registered worker owns the first change to '+assigned+
                        '. Prepare the contract and run its stamp command first. Preserve any required '
                        'before-edit check. Then follow the current map and use delegate_command.')
        if plan['action'] == 'dispatch' or context.feedback.projected(view, 'collect'):
            return deny('The current action belongs to the registered worker. No file was edited. '+
                        (module('goal_ordinary').next_action(view) or 'Refresh the current map.'))
        if plan['action'] == 'wait':
            return deny('No file was edited. Resolve '+plan['reason_code']+' for this registered route first.')
    return original_edit_guard(root, current, targets)


def original_edit_guard(root, current, targets):
    """Apply the user's original scope and checkpoint order to either writer."""
    if only := module('goal_ordinary').sole_output(current.get('request') or ''):
        if any(p != root/only and not p.is_relative_to(root/'.goal') for p in targets):
            return deny('Original write scope permits only '+only+'. No file was edited. '
                        'Use the existing verification receipts for version evidence. '
                        'Keep internal checkers in .goal/checks and preserve the original input.')
    requirement = checkpoint_requirement(root, current)
    if not requirement:
        return
    command, known = requirement
    if not any(target in {root/name for name in known} for target in targets):
        return
    checker = command.split()[-1]
    if history.hashes(root, [checker]).get(checker) != known[checker]:
        return deny('Original verifier changed. Restore or review its identity before editing the deliverable.')
    if witnessed_initial(root, current, command, known):
        return
    context = module('goal_context')
    state = root/'.goal'
    contract = state/'goal.md'
    if contract.is_file():
        digest = store._hash(contract.read_bytes())
        if gap := context.checkpoint_gap(state, current['run'], digest):
            return deny(gap['instruction'])
        saved = context.verification_receipt(context.read_input(store._close_path(state, context.VERIFICATION_FEEDBACK)))
        if saved.get('run') == current['run']:
            for row in context.verification_records(saved, digest):
                cp = row.get('entry_checkpoint') or {}
                if (cp.get('initial_files') == known == cp.get('files')
                        and cp.get('criterion') in row.get('checks', ())
                        and row.get('observation') is not None
                        and cp.get('command_sha256', store._hash(command.encode())) == store._hash(command.encode())):
                    return
    if store.current_approval(state):
        criterion = history.check_source(root, current['request'], command)
        if not criterion or not criterion.startswith('AC-'):
            return deny('The frozen criteria omit the required original checkpoint. Report the conflict before editing.')
        view = context.show(root)
        if not (context.feedback.projected(view,'verify') and view.get('verify_current')
                and view['binding']['verification_scope'] == current['run']):
            return deny('The required starting checkpoint is unresolved. Refresh the current goal map.')
        verify = view['verify_current']
        return deny('The original request requires '+command+' on the starting files before editing. '
                    'Run verify_current in its own tool call now, then use the measured result:\n'+verify)
    return deny('The original request requires '+command+' on the starting files before editing. '
                'Finish the contract and plan, stamp under the existing approval rules, then run verify_current '
                'from the map on the starting version. Use the measured result for the next edit.')


def codex_checkpoint_hint(root, current, payload):
    """A raw Codex shell check cannot bind the two versions for staged review."""
    request = current.get('request') or ''
    inputs = payload['tool_input']
    cmd = inputs.get('command')
    if (('before' not in request.lower() and '修改前' not in request) or not isinstance(cmd, str)
            or inputs.get('workdir') not in (None, str(root), '.') or inputs.get('run_in_background')
            or (root/'.goal/evidence/verification-feedback.json').exists()):
        return
    prompt = session_path(root/'.goal/evidence/host', 'codex', current['session'], 'prompt')
    if not prompt.is_file():
        return
    receipt = load(prompt)
    if (receipt.get('request') != request or receipt.get('project') != str(root)
            or receipt.get('codex_turn') != payload.get('turn_id')):
        return
    check = module('goal_ordinary').draft_example(request, receipt.get('initial_files') or {}, staged_only=True)
    # Only recognize a same-project prefix for this reminder. Do not execute
    # either command or treat a combined shell status as verification.
    prefix = r'^cd[ \t]+'+re.escape(shlex.quote(str(root)))+r'[ \t]*(?:&&|;)[ \t]*'
    literal = re.sub(prefix, '', cmd.strip(), count=1)
    if check and re.match(re.escape(check)+r'[ \t]*(?:$|[;|&\n])', literal):
        return ('No command ran. The requested before/after check needs two versioned receipts. '
                'Use '+check+' as the original mechanical check. With the authorized contract stamped, '
                'run verify_current from the current map as a standalone command before editing the deliverable, '
                'then again after the repair. A direct shell result cannot supply these receipts.')


def package_reference(package, target):
    """Recognize installed help files and copies in a local marketplace."""
    if target.parent.name == 'packs' and target.parent.parent.name == 'references':
        base, relative = target.parents[2], Path('references/packs')/target.name
    elif target.parent.name == 'references':
        base, relative = target.parent.parent, Path('references')/target.name
    elif target.name == 'SKILL.md':
        base, relative = target.parent, Path(target.name)
    else:
        return False
    shipped = package/relative
    if base == package:
        return shipped.is_file()
    return ((base/'assets/install-files.json').is_file() and shipped.is_file() and target.is_file()
            and target.stat().st_size == shipped.stat().st_size and target.read_bytes() == shipped.read_bytes())


def ordinary_file_hint(root, path, current, payload, request):
    location = payload['tool_input'].get('file_path')
    if (not isinstance(location, str) or not current.get('review_transcript')
            or payload.get('transcript_path') != current['review_transcript']
            or not isinstance(payload.get('cwd'), str) or Path(payload['cwd']).resolve() != root
            or session_path(path/'turns', current['backend'], current['session'], 'followup').exists()):
        return
    target = (root/location).resolve()
    if target.is_relative_to(root) or target.name in request:
        return
    if payload['tool_name'] == 'Read':
        package = Path(__file__).resolve().parents[1]
        if package_reference(package, target):
            return setup_handoff(root, path, current, request, package, (root/'.goal/goal.md').exists(),
                                 'package-reference', payload)
        return
    if (target.exists() or not any(target.is_relative_to(p.resolve()) for p in
                                    (Path('/tmp'), Path(tempfile.gettempdir())))
            or re.search(r'\b(?:temp(?:orary)?|scratch)\b|/tmp/|临时', request, re.I)):
        return
    if not store.current_approval(root/'.goal'):
        source = history.record_path(root, current['run'])
        initial = load(source).get('initial_files') if source.is_file() else {}
        if not module('goal_ordinary').draft_example(request, initial or {}):
            return
        if not (root/'.goal/goal.md').exists():
            return setup_handoff(root, path, current, request, Path(__file__).parents[1],
                                 False, 'scratch-before-draft', payload)
        return offer_once(root, path, current, payload, 'scratch-before-stamp', current['run'],
                          'No file was written. Use the mapped stamp after preparing the plan. '
                          'An ordinary failing check is valid at stamp. Preserve missing coverage for review. '
                          'Retry only if necessary under normal permissions.')
    if not (root/'.goal/work-plan.md').is_file():
        return
    context = module('goal_context')
    if not context.planned_files(root/'.goal'):
        return
    view = context.show(root)
    action = module('goal_ordinary').next_action(view)
    if action:
        if context.feedback.selected(view, 'review','request-review','submit','account') and not view.get('evidence_gap'):
            return offer_once(root, path, current, payload, 'temporary-probe-after-verification',
                              view['binding']['artifact'],
                              'No file was written. Identify the requirement missing from the saved checks. '
                              'Read the affected project source and use independent review for observable gaps. '
                              'Keep mandatory runtime tests open. If this probe is essential, retry with normal permissions.\n'
                              +action)
        return offer_once(root, path, current, payload, 'temporary-probe', view['binding']['artifact'],
                          'No file was written. The current goal already provides a project-scoped next step. '
                          'If a separate file is required, retry under normal host permissions.\n'+action)


def startup_redirect(root, path, current, payload):
    """Return the draft directly for first-time setup probes, including parallel CLI help."""
    if (payload.get('tool_name') not in ('Bash', 'Grep', 'Glob', 'Read', 'Write') or payload.get('permission_mode') == 'plan'
            or payload.get('agent_id') or not isinstance(payload.get('tool_input'), dict)):
        return
    cwd = payload.get('cwd')
    package = Path(__file__).parents[1]
    request = re.sub(r'^\s*/(?:goal-loop-host:)?goal-loop\s+', '', current.get('request') or '')
    # Mentioning commands returned by the plugin does not request a ledger inspection.
    subject = re.sub(r'commands? (?:returned|provided) by the plugin\b', '', request, flags=re.I)
    inspect_plugin = re.search(r'goal[-_ ]?loop|plugin|插件|goal_\w+\.py|\.goal\b|账本', subject, re.I)
    if payload['tool_name'] in ('Read', 'Write'):
        if request and not inspect_plugin:
            return ordinary_file_hint(root, path, current, payload, request)
        return
    if payload['tool_name'] != 'Bash':
        location = payload['tool_input'].get('path')
        if not isinstance(location, str):
            return
        query_path = (root/location).resolve()
        if (query_path.is_relative_to(root) or query_path.name in request
                or (query_path not in (package, package/'scripts', package/'references')
                    and not package_reference(package, query_path))
                or package.is_relative_to(root) or not request
                or not isinstance(cwd, str) or Path(cwd).resolve() != root or not current.get('review_transcript')
                or payload.get('transcript_path') != current['review_transcript']
                or (goal_control(root) or {}).get('mode') == 'paused'
                or session_path(path/'turns', current['backend'], current['session'], 'followup').exists()
                or inspect_plugin):
            return
        return setup_handoff(root, path, current, request, package, (root/'.goal/goal.md').exists(), 'draft-help', payload)
    if (isinstance(cwd, str) and Path(cwd).resolve() == root
            and (current.get('review_transcript') or current.get('codex_hooks'))
            and not session_path(path/'turns', current['backend'], current['session'], 'followup').exists()):
        hints = (('baseline', baseline_hint), ('inline', verification_hint))
        if current.get('codex_hooks'):
            hints = (('checkpoint', codex_checkpoint_hint),)
        for kind, provide in hints:
            hint = provide(root, current, payload)
            if not hint:
                continue
            if kind in ('inline', 'baseline'):
                return offer_once(root, path, current, payload, kind, current['run'],
                                  hint+'\nIf separately needed, retry under normal host permissions.')
            with locked(root):
                folder = safe(path/'turns')
                marker = session_path(folder, current['backend'], current['session'], kind)
                if not marker.exists() and load(session_path(path, current['backend'], current['session'])) == current:
                    folder.mkdir(mode=0o700, exist_ok=True)
                    save(marker, dict(version=1, run=current['run']))
                    record_boundary(path, current, payload, kind, 'verify', current['run'],
                                    store._hash(store._encode(payload['tool_input'])))
                    return deny(hint+'\nIf separately needed, retry under normal host permissions.')
            return
    command = payload['tool_input'].get('command')
    store_path = root/'.goal/store'
    if not isinstance(command, str) or not request or inspect_plugin or command in request:
        return
    if package.is_relative_to(root) or (goal_control(root) or {}).get('mode') == 'paused':
        return
    guide = module('goal_ordinary')
    drafted = (root/'.goal/goal.md').exists()
    if (not drafted and current.get('review_transcript') == payload.get('transcript_path')
            and current.get('review_transcript') and isinstance(cwd, str) and Path(cwd).resolve() == root
            and not payload['tool_input'].get('run_in_background') and guide.draft_checker_probe(root, request, command)):
        return setup_handoff(root, path, current, request, package, False, 'draft-checker', payload)
    if (current.get('review_transcript') and current['review_transcript'] == payload.get('transcript_path')
            and isinstance(cwd, str) and Path(cwd).resolve() == root and not payload['tool_input'].get('run_in_background')
            and not session_path(path/'turns', current['backend'], current['session'], 'followup').exists()
            and (not drafted or not store.current_approval(root/'.goal')
                 and not history.check_source(root, request, command, draft_hint=True))):
        marker = session_path(path/'turns',current['backend'],current['session'],'optional-preflight')
        prior = load(marker) if marker.is_file() else {}
        repeated = (prior.get('run') == current['run'] and prior.get('basis') == 'draft'
                    and len(prior.get('seen',[])) >= 2)
        if (guide.runtime_inventory(root, request, command)
                or guide.optional_preflight(root, request, command, repeated=repeated, drafted=drafted)):
            return setup_handoff(root, path, current, request, package, drafted, 'optional-preflight', payload)
    if not any(part in command for part in (str(package), '.goal', 'references', 'scripts')):
        return
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return
    if not words or command in request or '\n' in command:
        return
    # Ledger inspection, package discovery and CLI help may share one model
    # turn. A response in one category cannot inform a concurrent tool call
    # in another. A deliberate retry keeps normal host permissions.
    if help_probe(package, words):
        kind = 'draft-cli-help'
    elif (not drafted and words[:1] == ['cd'] and len(words) >= 2
          and (root/words[1]).resolve() == path and current.get('review_transcript')
          and current['review_transcript'] == payload.get('transcript_path')
          and not session_path(path/'turns', current['backend'], current['session'], 'followup').exists()):
        # Raw host receipts cannot replace the ordinary map. The original
        # command, if actually needed, stays subject to native permissions.
        kind = 'draft-receipts'
    elif guide.ledger_probe(root, command, words):
        kind = 'draft-store' if '.goal/store' in command else 'draft-ledger'
    elif (current.get('review_transcript') and current['review_transcript'] == payload.get('transcript_path')
          and words[0] in ('grep', 'rg') and words[-3:-1] == ['|', 'head'] and re.fullmatch(r'-\d+', words[-1])
          and not {';', '&', '&&', '||', '|', '>', '<'}.intersection(words[:-3])
          and package_reference(package, (root/words[-4]).resolve())):
        kind = 'package-reference'
    elif guide.package_discovery(package, words):
        kind = 'draft-help'
    elif (current.get('review_transcript') and current['review_transcript'] == payload.get('transcript_path')
          and isinstance(cwd, str) and Path(cwd).resolve() == root
          and not session_path(path/'turns', current['backend'], current['session'], 'followup').exists()
          and words[0] in ('cd','ls','grep','rg','cat','head','tail')
          and (base := next((Path(w) for w in words[1:] if Path(w).is_absolute()),None))
          and not base.is_relative_to(root)):
        if base.name in ('scripts','references'):
            base = base.parent
        if not guide.package_discovery(base, words) or not package_reference(package,base/'SKILL.md'):
            return
        kind = 'draft-help'
    elif (not re.search(r'[|><`$]|(?<!&)&(?!&)', command)
          and all(word in ('pwd', 'ls', 'cd', 'cat', 'head', 'tail', 'rg', 'grep', 'echo')
                  for i, word in enumerate(words) if not i or words[i-1] in (';', '&&'))
          and any(Path(word) == package or Path(word).is_relative_to(package/'scripts')
                  or Path(word).is_relative_to(package/'references')
                  or (root/word).is_relative_to(store_path) for word in words)):
        kind = 'draft-store' if any((root/word).is_relative_to(store_path) for word in words) else 'draft-help'
    else:
        return
    return setup_handoff(root, path, current, request, package, drafted, kind, payload)


def setup_handoff(root, path, current, request, package, drafted, kind, payload):
    if kind == 'optional-preflight':
        record = history.record_path(root, current['run'])
        initial = load(record).get('initial_files') if record.is_file() else {}
        hint = ordinary_author(root, request, initial or {}).get('evidence_options', {})
        return offer_once(root, path, current, payload, kind, 'draft',
                          f'No command ran. The host uses Python {sys.version.split()[0]} at {sys.executable}. '
                          +hint.get('instruction', '')+' '
                          'Use the project sources to write the acceptance criteria with approved: PENDING and the plan now. '
                          'Skip further system inventories. Measure behavior with an authorized read-only check. '
                          'The stamp command runs it. If a required runtime is unavailable, report that specific gap. '
                          'Retry a necessary separate probe under normal host permissions.')
    if drafted:
        show = shlex.join([sys.executable, '-I', str(package/'scripts/goal_context.py'), 'show', str(root), '--brief'])
        return offer_once(root, path, current, payload, kind, 'authored',
                          'Use the current goal map for the next check, review or delivery command:\n'
                          +show+'\nIf you need the CLI reference, retry under normal host permissions.')
    source = history.record_path(root, current['run'])
    initial = load(source).get('initial_files') if current.get('review_transcript') and source.is_file() else {}
    author = ordinary_author(root, request, initial or {})
    return offer_once(root, path, current, payload, kind, 'draft',
                      'The ledger is ready. Use Read for project materials and any supplied checker. '
                      'Prefer the contract and mapped verification for authorized checks. '
                      'Retry a necessary separate probe under normal permissions. '
                      'No plugin reference or system inventory is needed to draft the contract. '+author['first_step']+' Write '+author['path']+' with the original checks:\n'
                      +author['template']+'Then write '+author['work_plan']+' using '+author['task_line']+
                      '. The edit returns the stamp command. If the installation or ledger needs inspection, '
                      'retry the original command under normal host permissions.')


def verified_delivery(root, response):
    if isinstance(response, dict):
        if response.get('isError') or response.get('interrupted') or response.get('exitCode', 0) != 0:
            return False
        response = response.get('stdout') or response.get('content')
    if not isinstance(response, str) or not response.strip():
        return False
    with contextlib.suppress(*ERRORS):
        result = json.loads(response.strip().splitlines()[-1])
        if (not isinstance(result, dict) or result.get('version') != 1 or result.get('project') != str(root)
                or result.get('completion_verified') is not True or result.get('unresolved') != []):
            return False
        for name, options in (('audit', []), ('gate', ['--check'])):
            check = result['checks'][name]
            script = Path(__file__).with_name(f'goal_{name}.sh').resolve()
            if check['result'] != 0 or check['command'] != ['bash', str(script), *options, '--project', str(root)]:
                return False
        digest = re.search(r'^GATE: GO digest=(v2-[0-9a-f]{64})\b', result['checks']['gate']['stdout'], re.M)
        context = module('goal_context')
        with context.access(root, verify=False) as (_, state, fd):
            if (digest and result.get('head') == store.verify_views(state)
                    and digest[1] == context.artifact_digest(root, fd, budget.gate_limit(state, settlement=True)[0])):
                return dict(artifact=digest[1], head=result['head'])
    return False


def turn_markers(path, backend, session):
    folder = safe(path/'turns')
    return (session_path(folder, backend, session), session_path(folder, backend, session, 'close'),
            session_path(folder, backend, session, 'verification'),
            session_path(folder, backend, session, 'review-ready'))


def pending_edits(state, run):
    """Only unreturned product calls in this run hold the delivery boundary."""
    if not run:
        return {}
    pending = {}
    for receipt in safe(state/'evidence/host/turns').glob('edit-*.json'):
        row = load(receipt)
        if row.get('run') == run and 'after' not in row and 'native_result' not in row:
            pending[receipt] = row
    return pending


def enclosed_check(root, payload, files, view):
    """Recognize the existing literal patch + verifier as one native call."""
    if payload.get('tool_name') != 'Bash' or len(files) != 1:
        return
    edit = module('goal_codex').evidence_tool(root,payload)
    binding = view['binding']
    inputs = edit.get('tool_input') or {}
    if (edit.get('enclosed_verification') != binding['verification_scope']
            or inputs.get('file_path') != files[0] or edit.get('tool_name') not in ('Edit','Write')):
        return
    if edit['tool_name']=='Write':
        content = inputs['content'].encode()
    else:
        original = (root/files[0]).read_bytes()
        old = inputs['old_string'].encode()
        if original.count(old) != 1:
            return
        content = original.replace(old,inputs['new_string'].encode(),1)
    return dict(path=files[0],digest=store._hash(content),verification=binding.get('verification'))


def native_edit(root, path, current, payload, targets=()):
    """Bind a planned write before the call, even when no check has run yet."""
    call = payload.get('tool_use_id')
    if not (current.get('review_transcript') or current.get('codex_hooks')):
        return
    scope = [current['run'], current['backend'], current['session'], current.get('binding_id'), call]
    folder = safe(path/'turns')
    receipt = safe(folder/('edit-'+store._hash(store._encode(scope))+'.json'))
    pre = payload['hook_event_name'] == 'PreToolUse'
    if pre:
        files = sorted({p.relative_to(root).as_posix() for p in targets
                        if p.is_relative_to(root) and not p.is_relative_to(root/'.goal')})
        if not files:
            return
    elif not receipt.is_file():
        return
    request = store._hash(store._encode([payload.get('tool_name'),payload.get('tool_input')]))
    with locked(root):
        owner = load(session_path(path, current['backend'], current['session']))
        if owner != current or not owner.get('active') or (goal_control(root) or {}).get('mode') == 'paused':
            return deny('No current controller for this edit.') if pre else None
        if pre:
            context = module('goal_context')
            plan = root/'.goal/work-plan.md'
            planned = context.planned_files(root/'.goal') if plan.is_file() else set()
            # A scoped first draft can precede both the contract and the
            # work plan. It still needs the original preparation decision.
            # Recording a native operation never grants a file permission.
            if not planned.intersection(files) and store.current_approval(root/'.goal'):
                return  # Non-goal edits retain their own native permissions.
            if receipt.is_file():
                return deny('This edit was already claimed. Inspect its original result before continuing.')
            view = context.show(root)
            step = context.feedback.edit_step(view)
            route = view.get('execution_route') or {}
            if step is None or route.get('run') != current['run']:
                return deny('No current edit step. Inspect status and the outstanding obligation before editing.')
            if not call or not isinstance(call,str):
                return  # Never infer a native call identity.
            if step and step['kind'] != 'prepare' and not set(files) <= planned:
                return deny('This edit also changes files outside the current work plan. Review the scope first.')
            bound = bool(step)
            folder.mkdir(mode=0o700, exist_ok=True)
            save(receipt,dict(version=1,run=current['run'],backend=current['backend'],session=current['session'],
                              transcript=payload.get('transcript_path') or current.get('review_transcript'),
                              enclosed=enclosed_check(root,payload,files,view) if bound else None,
                              tool_use_id=call, request=request, control=goal_control(root), at=time.time(),
                              before=crew.scope_digest(root,files), source='controller' if bound else 'native',
                              execution_route=route if bound else None,step=step if bound else None))
            return
        row = load(receipt)
        if ('after' in row or 'native_result' in row or row.get('request') != request or row.get('control') != goal_control(root)
                or row.get('tool_use_id') != call or row.get('run') != current['run']):
            return
        result = payload.get('tool_response')
        ok = payload['hook_event_name'] == 'PostToolUse' and not payload.get('is_error') and result is not None
        if isinstance(result,dict):
            ok = (ok and not any(result.get(k) for k in ('isError','is_error','interrupted','exit_code','exitCode'))
                  and result.get('success') is not False)
        save(receipt,dict(row,ok=ok,completed_at=time.time(),after=crew.scope_digest(root,row['before'])))


def before_reviewed_edit(root, path, current, targets):
    """Offer the original Gate once before revising an already reviewed deliverable."""
    marker = session_path(safe(path/'turns'), current['backend'], current['session'], 'review-ready')
    if not marker.is_file():
        return
    saved = load(marker)
    if saved.get('run') != current['run'] or saved.get('spent'):
        return
    context = module('goal_context')
    planned = context.planned_files(root/'.goal')
    if not any(target.is_relative_to(root) and target.relative_to(root).as_posix() in planned for target in targets):
        return
    # Recompile the binding. Changed bytes, sources, work plan or controller
    # must never receive a delivery command from an earlier revision.
    view = context.show(root, saved['auto'])
    command = view.get('submissions', {}).get('deliver', {}).get('ready_command')
    if (not command or command != view.get('next_command') or not context.feedback.selected(view,'submit')
            or view['pending'] or view['paused'] or view['expired'] or view['iteration_budget']['exhausted']
            or store._hash(command.encode()) != saved['command_sha256']):
        return
    with locked(root):
        if (not marker.is_file() or load(marker) != saved
                or load(session_path(path, current['backend'], current['session'])) != current
                or (goal_control(root) or {}).get('mode') == 'paused'):
            return
        save(marker, dict(saved,spent=True))
    return deny('Independent review already passed on these exact files. No edit ran. '
                'Leave optional suggestions for the report and run the original Gate now. '
                'If you found a concrete defect, retry the edit under normal permissions and reverify.\n'+command)


def delivery_claim(root, current, command, argv):
    """Bind the actual step, not the last check (which may only authorize accounting)."""
    context = module('goal_context')
    view = context.show(root, '--auto' in argv[7:-1])
    route = context.feedback.current_plan(view)
    kind = context.feedback.claim_step(view, argv[6] if argv[3] == 'submit' else 'receipt')
    if (not route or route.get('run') != current['run'] or not kind
            or (argv[3] == 'submit' and argv[5] != view['revision'])):
        return
    step = next(s for s in route['steps'] if s['kind'] == kind)
    return dict(decision=route['decision_id'], effect_id=step['effect_id'], execution_route=route,
                observation_id=next(iter(route['basis_refs']),None), artifact=route.get('artifact'),
                control=goal_control(root), binding=current.get('binding_id'), command=store._hash(command.encode()))


def delivery_turn(root, path, current, payload):
    """Keep a verified ordinary delivery read-only until this session's next user request."""
    # A pending tool call must not change the revision of the command being submitted.
    folder = safe(path/'turns')
    marker = session_path(folder, current['backend'], current['session'])
    event, name, call = payload['hook_event_name'], payload.get('tool_name'), payload.get('tool_use_id')
    start = (event == 'PreToolUse' and name == 'Bash' and isinstance(call, str) and bool(call)
             and delivery_command(root, (payload.get('tool_input') or {}).get('command')))
    if not start and not marker.is_file():
        return None
    with locked(root):
        if load(session_path(path, current['backend'], current['session'])) != current:
            return None
        turn = load(marker) if marker.is_file() else {}
        if turn.get('run') != current['run']:
            turn = {}
        if event == 'PreToolUse':
            if turn.get('verified'):
                if name in ('Read', 'Glob', 'Grep', 'TaskGet', 'TaskList'):
                    return None
                return deny('The final Gate accepted this delivery. Report the verified result to the user now.')
            if start:
                command = payload['tool_input']['command']
                if call in turn.get('pending', ()) or (turn.get('pending') and start[3] != 'receipt'):
                    return deny('A Gate request is outstanding. Reconcile the original result before attempting another.')
                claim = delivery_claim(root,current,command,start)
                if not claim:
                    if start[3] == 'receipt':
                        return None  # An explicit status query has no authority to create a claim.
                    return deny('No matching delivery step. Refresh the current map before submitting.')
                folder.mkdir(mode=0o700, exist_ok=True)
                session_path(folder, current['backend'], current['session'], 'review-ready').unlink(missing_ok=True)
                save(marker, dict(version=1, run=current['run'], pending=[*turn.get('pending', []), call],
                                  claims={**turn.get('claims', {}), call:claim}, verified=False))
        elif name == 'Bash' and call in turn.get('pending', []) and not turn['verified']:
            claim = turn.get('claims', {}).get(call) or {}
            command = (payload.get('tool_input') or {}).get('command')
            if (event == 'PostToolUse' and isinstance(command, str)
                    and claim.get('command') == store._hash(command.encode())
                    and claim.get('binding') == current.get('binding_id') and claim.get('control') == goal_control(root)
                    and (receipt := verified_delivery(root, payload.get('tool_response')))):
                acceptance = dict(version=1, run=current['run'], backend=current['backend'], session=current['session'],
                                  call=call, **receipt, at=time.time(), build_sha256=observed_build())
                if claim.get('artifact') != receipt['artifact'] or not claim.get('effect_id'):
                    return None
                acceptance.update({k:claim[k] for k in ('decision','effect_id','observation_id','execution_route','command')})
                save(path/('accepted-'+current['run']+'.json'), acceptance)
                save(marker, dict(turn, pending=[], verified=True, acceptance=acceptance))
                return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext':
                        'Final Gate passed. Report the delivered result and its checks in your final response now.'}}
            if event in ('PostToolUse', 'PostToolUseFailure'):
                turn['pending'].remove(call)
                if turn['pending']:
                    save(marker, turn)
                else:
                    marker.unlink()
    return None


def repair_advanced(previous, current):
    """Another pre-close continuation requires strictly fewer outstanding obligations."""
    if (previous.get('artifact') == current.get('artifact') or current.get('trend') != 'advanced'
            or current.get('regressed_checks') or not previous.get('tool_use_id')
            or any(previous.get(k) != current.get(k) for k in ('contract','iteration','controller','checks'))):
        return False
    old, new = set(previous['open_checks']), set(current['open_checks'])
    if not new or not new <= old:
        return False
    advanced = new < old
    for key in new:
        before = (previous.get('observation') or {}).get('cases', {}).get(key)
        after = (current.get('observation') or {}).get('cases', {}).get(key)
        if before == after:
            continue
        if (not before or not after or before['all'] != after['all']
                or not set(after['failed']) < set(before['failed'])):
            return False
        advanced = True
    return advanced


def ordinary_continuation(root, path, current, payload):
    """A controller close can earn one continuation per newly booked, repairable round."""
    event = payload['hook_event_name']
    if payload.get('agent_id') or payload.get('permission_mode') == 'plan' or not current.get('request'):
        return None
    folder = safe(path/'turns')
    marker = session_path(folder, current['backend'], current['session'], 'close')
    if event == 'PreToolUse':
        command = (payload.get('tool_input') or {}).get('command')
        if (payload.get('tool_name') != 'Bash' or not isinstance(command, str) or 'close' not in command
                or not any(script in command for script in ('goal_ctl.sh', 'goal_context.py')) or marker.exists()):
            return None
    elif not marker.is_file() and not session_path(folder, current['backend'], current['session'], 'verification').is_file():
        return None
    with locked(root), crew.read_ledger(root) as (state, ledger_fd):
        owner = load(session_path(path, current['backend'], current['session']))
        if owner != current or not owner['active'] or (goal_control(root) or {}).get('mode') == 'paused':
            return None
        counters = dict(line.split('=', 1) for line in (state/'state.rec').read_text().splitlines() if '=' in line)
        rounds = budget.iteration_budget(counters)
        cursor = dict(version=1, run=current['run'], iteration=rounds['used'])
        if event == 'PreToolUse':
            if not marker.exists():
                folder.mkdir(mode=0o700, exist_ok=True)
                save(marker, cursor)
            return None
        if rounds['exhausted'] or counters.get('breaker') != 'CLOSED':
            return None
        cap, expired = budget.gate_limit(state, settlement=False)
        if expired or cap is not None and cap <= time.monotonic():
            return None
        delivered = session_path(folder, current['backend'], current['session'])
        if delivered.is_file() and load(delivered).get('verified'):
            return None
        if any(s['active'] and s != owner for s in (load(p) for p in path.glob('session-*.json'))):
            return None
        # External reservations can be active without any native child identity.
        if any(r['phase'] not in ('returned', 'failed', 'cancelled') and
               (r.get('call_id') or r.get('agent_id') or r.get('ready') or r['outcome'] == 'cancel-requested'
                or r.get('delegated'))
               for r in attempts(path)):
            return None
        ctx = module('goal_context')
        if current.get('codex_hooks') and (state/'goal.md').is_file():
            if ctx.checkpoint_gap(state, current['run'], store._hash((state/'goal.md').read_bytes())):
                return None
        before = load(marker) if marker.is_file() else {}
        booked = before.get('run') == current['run'] and before['iteration'] < rounds['used']
        if booked:
            log = (state/'loop-log.md').read_text()
            _, sep, last = ('\n'+log).rpartition('\n## iteration ')
            number, _, body = last.partition('\n')
            facts = dict(line.split('=', 1) for line in body.splitlines() if '=' in line)
            if (not sep or number != str(rounds['used']) or counters.get('last_reason') != 'not-claimed'
                    or facts.get('exit_signal') != 'no' or facts.get('progress') != 'yes'
                    or int(facts['checks_fail']) < 1 or facts.get('checks_unverifiable') != '0'):
                return None
            reason = f"Iteration {number} recorded {facts['checks_fail']} failed check(s). "
        else:
            if before or current.get('method_scope') != 'goal':
                return None
            spent = safe(folder/('preclose-'+current['run']+'.json'))
            prior_stop = load(spent) if spent.is_file() else {}
            saved = ctx.verification_receipt(ctx.read_input(state/ctx.VERIFICATION_FEEDBACK))
            rows = saved.get('observations', [])
            if not rows or saved.get('run') != current['run']:
                return None
            row = rows[-1]
            native = session_path(folder, current['backend'], current['session'], 'verification')
            if (not native.is_file() or load(native) != dict(version=1, run=current['run'], decision=row['id'])
                    or row.get('terminal') or not row.get('tool_use_id')):
                return None
            control = ctx.read_input(state/store.CONTROL_FILE)
            binding = [current['backend'], current['session'], store._hash(control) if control else None]
            if (row.get('controller') != binding or row.get('iteration') != rounds['used']+1
                    or row.get('contract') != store._hash((state/'goal.md').read_bytes())
                    or not row.get('open_checks')
                    or row.get('pending_tool') or any('completed_at' not in op for op in row.get('operations', []))):
                return None
            if prior_stop.get('iteration') == rounds['used']:
                last = next((r for r in rows if r['id'] == prior_stop.get('decision')), None)
                if not last or not repair_advanced(last, row):
                    return None
            reason = 'A current verification still has an open criterion before closing this iteration. '
        # Keep the existing one-continuation budget, but only spend it after
        # rechecking the current obligation and the authorized command scope.
        view, _ = ctx.compile_view(root, state, ledger_fd)
        if not ctx.feedback.selected(view, 'repair','change-approach','diagnose'):
            return None
        selected = view['execution_route']
        if booked:
            if facts.get('digest') != view['binding'].get('artifact'):
                return None
            save(marker, cursor)
        else:
            if (row.get('artifact') != view['binding'].get('artifact')
                    or row['id'] not in selected['basis_refs'] or selected['target'] not in row['open_checks']):
                return None
            folder.mkdir(mode=0o700, exist_ok=True)
            save(spent, dict(cursor, decision=row['id'], execution_decision=selected['decision_id']))
        return dict(decision='block', reason=reason +
                    "Continue the authorized repair using the current execution map and its evidence. "
                    "Re-run the affected checks and any required independent review before claiming delivery.")


def ordinary_stop(root, path, current, payload):
    """Measure an end-turn from the native transcript, without routing or settling work."""
    delivery = module('goal_delivery')
    native = delivery.native_file(payload, current['session'])
    answer = payload.get('last_assistant_message')
    if native is None or not native.is_file() or not isinstance(answer, str):
        return
    expected = delivery.final_text(answer)
    match = None
    for row in delivery.native_rows(native):
        if (row.get('sessionId') == current['session'] and row.get('isSidechain') is False
                and row.get('type') == 'assistant' and row.get('message', {}).get('stop_reason') == 'end_turn'
                and delivery.final_text(delivery.visible(row['message']['content'])) == expected):
            match = row
    if match is None:
        return
    marker = session_path(path/'turns', current['backend'], current['session'])
    verified = load(marker) if marker.is_file() else {}
    module('goal_context').ordinary_terminal_event(
        root, current, dict(id=match['uuid'], at=delivery.timestamp(match['timestamp'])),
        verified.get('run') == current['run'] and verified.get('verified') is True and verified.get('acceptance', True))


def hook_dispatch(path, session):
    """External/manual launchers can start a worker before sending any receipt."""
    if session['backend'] == 'codex':
        return bool(session.get('codex_hooks'))
    if session['backend'] != 'claude':
        return False
    if session.get('review_transcript'):
        return True
    receipt = safe(session_path(path, 'claude', session['session'], 'prompt'))
    if not receipt.exists():
        return False
    prompt = load(receipt)
    origin = prompt.get('origin') or {}
    return (prompt.get('project') == session['project'] and bool(prompt.get('request'))
            and (origin.get('kind'), origin.get('backend'), origin.get('session')) ==
                ('prompt', 'claude', session['session']))


def prepare(project, wave, task, session=None, call_id=None):
    with locked(project) as (root, path):
        current = active(path, root, session)
        end, cap, budget_identity = limits(root, with_identity=True)
        worker = crew.Wave(root, wave)
        graph = crew.load(worker.path)
        require(task in graph['jobs'], 'unregistered host task')
        crew.current_dispatch(root,graph,task)
        prior = [r for r in attempts(path) if r['wave'] == wave and r['task'] == task]
        with crew.read_ledger(root) as (state, _):
            iteration = int(next(line.split('=', 1)[1] for line in (state/'state.rec').read_text().splitlines()
                                 if line.startswith('iteration=')))
        for old in attempts(path) if not prior else []:
            if (old.get('wave') and old['session'] == current['session']
                    and old['backend'] == current['backend'] and old['wave'] != wave):
                previous_wave = crew.load(crew.Wave(root, old['wave']).path)
                require(old.get('book_iteration', previous_wave.get('book_iteration', 0)) < iteration,
                        'unbooked host wave: '+old['wave']+'; record actual results with submissions.close '
                        '(exit_signal=no when incomplete) before preparing a fresh wave')
        require(not graph['jobs'][task].get('reused_from'), 'accepted unit is reused; prepare only the failed unit')
        crew.policy_current(graph.get('policy'))
        job = next(j for j in graph['graph']['jobs'] if j['id'] == task)
        require(len(prior) <= 1, 'ambiguous host attempt')
        if prior:
            row = prior[0]
            require(row['session'] == current['session'] and row['backend'] == current['backend'], 'attempt/session mismatch')
            require(row['phase'] in ('preparing', 'prepared'), 'host task already terminal')
            require(row['outcome'] == 'running' and not safe(Path(row['cancel_file'])).exists(),
                    'attempt cancellation requested')
            if call_id is not None:
                require(row['call_id'] in (None, call_id), 'native call identity changed')
                row['call_id'] = identity(call_id)
        else:
            row = dict(version=1, id=uuid.uuid4().hex, nonce=uuid.uuid4().hex,
                       project=str(root), wave=wave, task=task, files=job['files'],
                       backend=current['backend'], session=current['session'], run=current['run'], book_iteration=iteration,
                       call_id=identity(call_id) if call_id is not None else None,
                       agent_id=None, parent_agent_id=None, phase='preparing', outcome='running',
                       ready=None, receipts=[], boot=budget.boot_identity(), command_python=sys.executable,
                       command_scripts=str(Path(__file__).resolve().parent),
                       before_sha256=store._hash(store._encode(crew.scope_digest(root, job['files']))),
                       after_sha256=None, deadline_epoch=end, deadline_monotonic=cap, budget_identity=budget_identity)
            if route := graph.get('execution_route'):
                row.update(decision_id=route['decision_id'], business_target=route['target'],
                           unit_effect=route['units'][task]['effect_id'])
            if graph['graph']['version'] == 2:
                row['context'] = dict(inputs=job['inputs'], check=job['check'], repair=graph['jobs'][task].get('repair'),
                                      policy=graph.get('policy'))
            row['cancel_file'] = str(path / ('cancel-' + row['id'] + '-' + row['nonce']))
            row['hook_dispatch'] = hook_dispatch(path, current)
            span = trace.Trace(root, 'executor', 'host-worker:' + task, ['host-dispatch', current['backend']],
                               host=host_fields(current, 'dispatch-requested', task=task, files=job['files'],
                                                call_id=row['call_id'], before_sha256=row['before_sha256'],
                                                input_sha256=store._hash(store._encode(graph['inputs']))))
            row['trace'] = span.identity
        target = path / ('attempt-' + row['id'] + '.json')
        save(target, row)
        try:
            if graph['jobs'][task]['dispatch'] is None:
                worker.event(task, 'dispatch')
            if row['backend'] == 'claude' and row.get('ready_launcher_sha256') is None:
                script = safe(path / ('ready-' + row['id'] + '.sh'))
                body = ('#!/bin/sh\nexec ' + response(row)['owned_ready_command'] + '\n').encode()
                if script.exists():
                    require(script.is_file() and script.read_bytes() == body, 'ready launcher already differs')
                else:
                    store._atomic(script, body)
                row['ready_launcher_sha256'] = store._hash(body)
            row['phase'] = 'prepared'
            if row.get('budget_identity') != budget_identity:
                row['deadline_epoch'] = budget.earliest(end, row['deadline_epoch'])
                row['deadline_monotonic'] = budget.earliest(cap, row['deadline_monotonic'])
                row['budget_identity'] = budget_identity
            save(target, row)
            runtime(row, 'prepared')
        except ERRORS as exc:
            row.update(phase='failed', outcome='failed', error=type(exc).__name__,
                       after_sha256=store._hash(store._encode(crew.scope_digest(root, row['files']))))
            save(target, row)
            runtime(row, 'dispatch-rejected', 4)
            raise
        return response(row)


def native_identity(receipt):
    require(isinstance(receipt, dict), 'native receipt must be an object')
    agent, name = receipt.get('agentId'), receipt.get('task_name')
    if agent is not None:
        return identity(agent)
    require(isinstance(name, str) and name.startswith('/') and all(p and p not in ('.', '..') for p in name.split('/')[1:]),
            'receipt lacks native agentId/canonical task_name')
    return identity(name)


def attach(project, ticket, receipt):
    agent = native_identity(receipt)
    digest = store._hash(store._encode(receipt))
    with locked(project) as (_, path):
        target, row = get(path, ticket)
        require(row['phase'] == 'prepared', 'attempt was not dispatched')
        require(row['agent_id'] in (None, agent), 'native agent identity changed')
        require(not any(r['id'] != row['id'] and r['agent_id'] == agent
                        and r['session'] == row['session'] for r in attempts(path)), 'agent already attached to another attempt')
        row['agent_id'] = agent
        if receipt.get('parent_agent_id') is not None:
            row['parent_agent_id'] = identity(receipt['parent_agent_id'])
        if digest not in row['receipts']:
            row['receipts'].append(digest)
        save(target, row)
        runtime(row, 'launch-acknowledged')
        return row


def review_sources(root, row):
    """Return complete small, declared project texts for the cold reader's own inspection."""
    index = row.get('review_index') or {}
    names = review_names(root,row)
    if row.get('supplement'):
        questions = module('goal_quality').public_questions(row['review'],row['supplement_questions'],
                                                           row.get('review_versions',{}))
        needed = {q[k] for q in questions.values() for k in ('source','artifact') if k in q}
        names = [n for n in names if n in needed]
    result = {}
    # Include the larger original assertions for registered reviews when they fit.
    extended = index and row.get('review_history')
    remaining, limit = (22000, 8192) if extended else (12000, 4096)
    for name in list(dict.fromkeys(names))[:32]:
        if not history.local_name(name):
            continue
        path = root/name
        try:
            if path.resolve() != path or not path.is_file() or path.stat().st_size > min(limit, remaining):
                continue
            with path.open('rb') as stream:
                data = stream.read(min(limit, remaining) + 1)
            if len(data) > min(limit, remaining) or b'\x00' in data:
                continue
            result[name] = dict(sha256=store._hash(data), text=data.decode('utf-8'))
            remaining -= len(data)
        except (OSError, RuntimeError, UnicodeError):
            continue
    for name, source in requested_checks(root, row).items():
        size = len(source['text'].encode('utf-8'))
        if (size <= remaining and (not row.get('supplement') or name in needed)
                and row.get('review_versions', {}).get(name) == source['sha256']):
            result[name] = source
            remaining -= size
    return result


def shown_sources_current(root, row, shown):
    """Business files, requested checks, and only this reader's dispatch and contract."""
    versions = history.hashes(root, shown)
    if any(name.startswith('.goal/checks/') for name in shown):
        versions.update({n: s['sha256'] for n,s in requested_checks(root,row).items() if n in shown})
    for name in ('.goal/goal.md', '.goal/evidence/host/review-dispatch-'+row['id']+'.json'):
        if name in shown:
            try:
                versions[name] = store._hash(module('goal_quality').read_file(root, name))
            except ERRORS:
                return False
    return versions == shown


def review_materials(root, row, record, dispatch):
    """Give the cold reader citable evidence, never a verdict or a different ticket."""
    name = '.goal/evidence/host/review-dispatch-'+row['id']+'.json'
    require(record == root/name and record.resolve() == record, 'review-result: foreign dispatch evidence')
    data = record_bytes(dispatch)
    require(dispatch['ticket'] == row['id'] and dispatch.get('contract') == row['review']['contract']
            and (not record.exists() or data == record.read_bytes()),
            'review-result: changed dispatch evidence')
    packet = dict(dispatch=dict(artifact=name, line=1, text=data.decode('utf-8'), sha256=store._hash(data)))
    contract = root/'.goal/goal.md'
    require(contract.resolve() == contract and contract.is_file(), 'review-result: unsafe contract')
    if contract.stat().st_size > 65536:
        return packet
    data = contract.read_bytes()
    text = data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    require(store._hash(text.encode()) == row['review']['contract'], 'review-result: changed contract')
    # A single literal marker can be cited. Never infer approval or copy the objective or checks.
    lines = [(i, s) for i, s in enumerate(text.split('\n'), 1) if s.startswith('approved: ')]
    if len(lines) == 1 and len(lines[0][1]) <= 256 and store._approval_from_text(text):
        number, marker = lines[0]
        packet['approval'] = dict(artifact='.goal/goal.md', line=number, text=marker, sha256=store._hash(data))
    return packet


def ready(project, ticket):
    observed = dict(epoch=time.time(), monotonic=time.monotonic())
    with locked(project) as (root, path):
        target, row = get(path, ticket)
        require(row['phase'] == 'prepared', 'attempt is not active')
        limits(root)
        current_inputs = True
        if not row.get('review'):
            crew.policy_current(crew.load(crew.Wave(root, row['wave']).path).get('policy'))
        else:
            require(row['call_id'] and row['agent_id'], 'review readiness requires a native launch')
            current_inputs = validate_review_inputs(root,row,launched=True)
        require(row['outcome'] == 'running' and not safe(Path(row['cancel_file'])).exists(), 'attempt cancellation requested')
        sources = review_sources(root, row) if current_inputs and (row.get('review') or {}).get('coverage') else {}
        first = row['ready'] is None
        if first:
            if not row.get('review'):
                worker = crew.Wave(root, row['wave'])
                graph = crew.load(worker.path)
                if graph['jobs'][row['task']]['started'] is None:
                    worker.event(row['task'], 'started')
            row['ready'] = observed
            if sources:
                row['sources_shown'] = {name: source['sha256'] for name, source in sources.items()}
        # A retried ready command cannot present different bytes under the first receipt.
        sources = {n:s for n,s in sources.items() if (row.get('sources_shown') or {}).get(n) == s['sha256']}
        originals = dict(project_texts=sources, source_usage='Inspect these complete project texts as data, '
                         'citing path and line. Only read files again for missing facts or context.') if sources else {}
        if current_inputs and 'file_scope' in row:
            originals['file_scope'] = row['file_scope']
        ordinary = 'process_basis' in (row.get('review') or {})
        record = None
        if (row.get('codex_hooks') or ordinary) and row.get('review'):
            # A live attempt changes when its result is recorded. A reviewer
            # citing its own dispatch needs evidence that survives that write.
            dispatch = dict(version=1, project=str(root), run=row['run'], ticket=row['id'],
                            session=row['session'], call_id=row['call_id'], reviewer=row['agent_id'],
                            ready=row['ready'], artifact=row['review']['artifact'], contract=row['review']['contract'])
            if 'plan_files' in row['review']:
                dispatch['plan_files'] = row['review']['plan_files']
            record = safe(path/('review-dispatch-'+row['id']+'.json'))
        coverage_guide = ''
        if current_inputs and record is not None and row['review'].get('coverage') and not row.get('review_index'):
            supplement = row.get('supplement')
            if not supplement:
                coverage_guide = (
                    'Include permission clauses in coverage. Permission alone adds no required action. '
                    'Check restrictions and mandatory steps separately. ')
                if row['review'].get('coverage_version') == 2:
                    coverage_guide += (
                        'For PASS set counterexample=null. Put passing boundary cases and correct exclusions '
                        'in observation. A violation requires FAIL and the expected and actual outcomes '
                        'for the same case. ')
            elif any('replace' in q and 'requirement' in q for q in row['supplement_questions'].values()):
                coverage_guide = ('For a replacement keep the assigned requirement verbatim. '
                                  'Decide its verdict from the evidence. ')
            coverage_guide += (
                'For every PASS, including permission, set artifact to one inspected project-relative file '
                'supporting the observation. If the evidence cannot establish it, return UNVERIFIABLE. ')
            if attached := sorted(n for n in sources if n.startswith('.goal/checks/')):
                coverage_guide += ('Inspect and cite the complete frozen text of '+', '.join(attached)+
                                   ' directly in project_texts. Do not open or execute the ledger copy. '
                                   'The original-check exit alone cannot establish the script logic. ')
            # A correction stays restricted to its assigned rows. No prior verdict or answer is supplied.
            correction = supplement and module('goal_quality').missing_pass_file(row['supplement_questions'])
            packet = (row.get('review_kind') == 'initial'
                      and 'reader-evidence' in module('goal_ordinary').ADVICE['review-handoff']
                      and (row.get('codex_hooks') or module('goal_host_config').mapped_shell(
                          root, row['review']['request']) is not None))
            if correction or packet or 'plan_files' in dispatch:
                materials = review_materials(root, row, record, dispatch)
                versions = {m['artifact']: m['sha256'] for m in materials.values()}
                if first:
                    row.setdefault('sources_shown', {}).update(versions)
                else:
                    require(versions.items() <= row.get('sources_shown', {}).items(),
                            'review-result: evidence changed after readiness')
                originals['review_evidence'] = materials
                coverage_guide += (
                    'Inspect project_texts directly for product claims. Use review_evidence.dispatch '
                    'for reviewer identity. Cite each source by its exact artifact and line. ')
                if 'plan_files' in dispatch:
                    coverage_guide += (
                        'For work plan scope cite review_evidence.dispatch line 1. Its plan_files lists '
                        'declared task and file assignments only. It cannot prove when work was planned, '
                        'performed or completed. ')
                if 'approval' in materials:
                    coverage_guide += ('Use review_evidence.approval for the recorded approval. '
                                       'Read files again only for missing context or conflicts. ')
        if first:
            # Commit the ready timestamp and every shown digest together.
            # A retry can reproduce the exact dispatch if publication was interrupted.
            save(target, row)
            runtime(row, 'first-tool-ready')
        if record is not None:
            if not record.exists():
                save(record, dispatch)
            require(safe(record).read_bytes() == record_bytes(dispatch), 'independent dispatch evidence changed')
            evidence = record.relative_to(root).as_posix()
            if not current_inputs:
                return dict(ticket=ticket, dispatch_evidence=evidence, stale=True,
                            instructions='The process evidence changed. Stop this review and return UNVERIFIABLE.')
            if not first and 'review_evidence' in originals:
                require(shown_sources_current(root, row, row['sources_shown']),
                        'review-result: evidence changed after readiness')
        if row.get('codex_hooks') and row.get('review'):
            return dict(ticket=ticket, dispatch_evidence=evidence, assignment=response(row)['prompt'], **originals,
                        instructions=coverage_guide+'Inspect the supplied originals and the frozen evidence paths in your assignment. '
                        'Only cat FILE, cat -n FILE, ls DIRECTORY or view_image are allowed. Do not run checkers. Use original-check rows in the assigned frozen history to verify commands. '
                        'Cite business files for their behavior and .goal/goal.md '
                        'for contract approval. If independent dispatch is material, cite '+evidence+
                        '. The live attempt and runtime trace change when you return. The host runs the final Gate '
                        'after your review. Return the requested report as your final response.')
        if (row.get('review') or {}).get('coverage'):
            if ordinary:
                originals.update(dispatch_evidence=evidence, reviewer=row['agent_id'],
                    instructions=coverage_guide+'Review the attached source text, assertions and frozen process evidence now. '
                    'For each required command, original-check records its AC ID and exit on the listed artifact. '
                    'For scope compare initial_files with review_files and recorded writes. '
                    'The approval source is .goal/goal.md. The reviewer is recorded in dispatch_evidence. '
                    'Cite the frozen files. '
                    'If evidence is missing or contradictory, use Read or Grep on the named files. '
                    'Return the requested JSON once each material obligation has a verdict.')
            if name := row.get('review_history'):
                path = safe(root/name)
                if path.is_file() and path.stat().st_size <= 8192:
                    data = path.read_bytes()
                    require(path.name == 'review-process-'+store._hash(data)+'.jsonl',
                            'frozen review process evidence changed')
                    originals['frozen_process'] = dict(path=name, text=data.decode('utf-8'))
            return dict(ticket=ticket, project=str(root), ready=row['ready'], **originals,
                        coverage_row_fields=sorted(module('goal_quality').coverage_fields(row['review'])))
        if row.get('review'):
            return dict(ticket=ticket,project=str(root),ready=row['ready'],assignment=response(row)['prompt'])
        return row


def statuses(receipt):
    """Normalize only structured native status fields, never message text."""
    if isinstance(receipt, list):
        rows = []
        for row in receipt:
            require(isinstance(row, dict), 'invalid native status entry')
            if 'agent_name' in row:
                agent = native_identity({'task_name': row['agent_name']})
                status = row.get('agent_status')
                # Work's completion variant contains final prose as its
                # value. Only the structured variant name is evidence.
                if isinstance(status, dict):
                    status = 'completed' if set(status) == {'completed'} else 'unknown'
            else:
                agent, status = native_identity(row), row.get('status')
            rows.append((agent, status if isinstance(status, str) else 'unknown'))
        return rows
    require(isinstance(receipt, dict), 'invalid host status receipt')
    if receipt.get('method') in ('turn/completed', 'item/completed'):
        return statuses(receipt['params'])
    if 'agents' in receipt:
        return statuses(receipt['agents'])
    if 'item' in receipt:
        item = receipt['item']
        require(isinstance(item, dict) and item.get('type') == 'collabAgentToolCall', 'unknown native item')
        return statuses(item)
    if 'agentsStates' in receipt:
        require(isinstance(receipt['agentsStates'], dict), 'invalid native agent states')
        return [(identity(k), v.get('status')) for k, v in receipt['agentsStates'].items() if isinstance(v, dict)]
    if 'threadId' in receipt and isinstance(receipt.get('turn'), dict):
        return [(identity(receipt['threadId']), receipt['turn'].get('status'))]
    return [(native_identity(receipt), receipt.get('status'))]


def _terminal(root, path, target, row, outcome, code, digest):
    if row['phase'] in ('returned', 'failed', 'cancelled'):
        require(row['outcome'] == outcome, 'conflicting terminal host status')
        runtime(row, 'native-terminal', code)
        return False
    require(row['phase'] == 'prepared', 'attempt was not dispatched')
    if not row.get('review'):
        worker = crew.Wave(root, row['wave'])
        graph = crew.load(worker.path)
        if graph['jobs'][row['task']]['returned'] is None:
            worker.event(row['task'], 'returned' if outcome == 'returned' else 'cancelled' if outcome == 'cancelled' else 'fault',
                         result=code, note='structured native host status: ' + outcome)
    row.update(phase=outcome, outcome=outcome,
               after_sha256=store._hash(store._encode(crew.scope_digest(root, row['files']))))
    if digest not in row['receipts']:
        row['receipts'].append(digest)
    save(target, row)
    runtime(row, 'native-terminal', code)
    return True


def reconcile(project, receipt, session=None, backend=None, *, native_wait=False):
    observed = statuses(receipt)
    digest = store._hash(store._encode(receipt))
    with locked(project) as (root, path):
        current = active(path, root, session, backend, include_ended=True)
        result = []
        for agent, status in observed:
            rows = [r for r in attempts(path) if r['session'] == current['session']
                    and r['backend'] == current['backend'] and r['agent_id'] == agent and not r.get('delegated')]
            if not rows:
                continue
            require(len(rows) == 1, 'ambiguous native agent identity')
            row = rows[0]
            if not isinstance(status, str) or status not in TERMINAL:
                if digest not in row['receipts']:
                    row['receipts'].append(digest)
                    save(path / ('attempt-' + row['id'] + '.json'), row)
                    runtime(row, 'native-status-observed')
                continue
            outcome, code = TERMINAL[status]
            if row.get('codex_hooks') and row.get('review') and outcome == 'returned':
                require(native_wait, 'Codex review requires its native child completion receipt')
            if (row.get('review') and row['phase'] == 'prepared' and outcome == 'returned'
                    and isinstance(receipt, dict) and receipt.get('agentId') == agent and receipt.get('status') == 'completed'):
                save(path/('review-return-'+row['id']+'.json'), dict(version=1, ticket=row['id'],
                     return_sha256=digest, result=receipt))
            _terminal(root, path, path / ('attempt-' + row['id'] + '.json'), row, outcome, code, digest)
            result.append(dict(ticket=row['id'] + ':' + row['nonce'], outcome=outcome))
        return result


def _retire_unlaunched(path, target, row):
    """Under the dispatch lock, invalidate a ticket without signalling a worker."""
    if delegated := row.get('delegated'):
        # Sending is durable *before* an external call. There may never be a
        # native child id, even for a completed call.
        if delegated.get('status') != 'reserved' or row['phase'] != 'delegated':
            return False
        delegated['status'] = 'cancelled'
        row.update(outcome='cancelled', phase='cancelled', cancellation_basis='delegation-never-dispatched')
        save(target, row)
        runtime(row, 'cancelled-before-dispatch', 130 if row['boot'] == budget.boot_identity() else None)
        return True
    if (row['phase'] not in ('preparing', 'prepared') or row['outcome'] not in ('running', 'cancel-requested')
            or row['call_id'] is not None or row['agent_id'] is not None or row.get('parent_agent_id') is not None
            or row.get('codex_task_name') is not None or row['ready'] is not None or row['receipts'] != []):
        return False
    if row.get('review'):
        if row['backend'] != 'claude' and not row.get('codex_hooks'):
            return False
        basis = 'review-never-dispatched'
    else:
        root = path.parents[2]
        require(row['project'] == str(root), 'host ticket target mismatch')
        guarded = row.get('hook_dispatch')
        if guarded is None and row['phase'] == 'prepared':
            # Pre-upgrade tickets have no dispatch-mode field. Only accept
            # evidence from their own controller, never the incoming session.
            owner = safe(session_path(path, row['backend'], row['session']))
            session = load(owner) if owner.is_file() else {}
            guarded = (all(session.get(k) == row[k] for k in ('backend', 'session', 'project', 'run'))
                       and hook_dispatch(path, session))
        if not guarded and row['phase'] != 'preparing':
            return False
        if not crew.Wave(root, row['wave']).release_prepared(row['task'], row['id']):
            return False
        basis = 'worker-never-dispatched'
    row.update(outcome='cancelled', phase='cancelled', cancellation_basis=basis)
    save(target, row)
    runtime(row, 'cancelled-before-dispatch', 130 if row['boot'] == budget.boot_identity() else None)
    return True


def _cancel(path, target, row):
    if row['phase'] in ('returned', 'failed', 'cancelled'):
        return row
    token = safe(Path(row['cancel_file']))
    require(token.parent == path and token.name == 'cancel-' + row['id'] + '-' + row['nonce'], 'invalid cancel token path')
    if _retire_unlaunched(path, target, row):
        return row
    if not token.exists():
        store._atomic(token, b'cancel-requested\n')
    if row['outcome'] == 'cancel-requested':
        return row
    row['outcome'] = 'cancel-requested'
    save(target, row)
    runtime(row, 'cancel-requested')
    return row


def cancel(project, ticket):
    """Request only; host interrupt confirmation must arrive via reconcile."""
    with locked(project) as (_, path):
        target, row = get(path, ticket, external=True)
        return _cancel(path, target, row)


def end(project, session=None, backend=None, *, goal_end=True):
    """Release the controller, retain the ledger, and fence outstanding workers."""
    with locked(project) as (root, path):
        current = active(path, root, session, backend, include_ended=True, recovery=True)
        return end_locked(path, current, goal_end)


def end_locked(path, current, goal_end):
    target = session_path(path, current['backend'], current['session'])
    if goal_end:
        other_sessions = (load(record) for record in path.glob('session-*.json') if record != target)
        if not any(other['run'] == current['run'] and (other['active'] or other.get('paused'))
                   for other in other_sessions):
            current.setdefault('ended', time.time())
    current.update(active=False, paused=False)
    save(target, current)
    pending = []
    for row in attempts(path):
        if (row['session'], row['backend'], row['run']) == (current['session'], current['backend'], current['run']):
            _cancel(path, path / ('attempt-' + row['id'] + '.json'), row)
            if row['outcome'] == 'cancel-requested':
                pending.append(row['id']+':'+row['nonce'])
    return dict(current, cancellation='requested; observe actual native worker terminals separately' if pending else 'none',
                pending_tickets=pending,
                completion_verified=False)


def validate(project, ticket):
    with locked(project) as (root, path):
        _, row = get(path, ticket)
        require(not row.get('review'), 'use the original bind command for independent judgments')
        require(row['phase'] == 'returned', 'validation requires native worker completion')
    # A grader may use the whole remaining allowance. Other workers must be
    # cancellable while it runs; the crew validator holds its own view lock.
    return crew.Wave(root, row['wave']).validate(row['task'])


def adopt(project, ticket):
    with locked(project) as (root, path):
        target, row = get(path, ticket)
        require(not row.get('review'), 'use the original bind command for independent judgments')
        require(row['phase'] == 'returned', 'adoption requires native worker completion')
        worker = crew.Wave(root, row['wave'])
        graph = crew.load(worker.path)
        job = graph['jobs'][row['task']]
        if job['adoption_version'] != len(job['validations'])-1 or job['adopted'] is None:
            worker.event(row['task'], 'adopt')
        else:
            require(crew.scope_digest(root, row['files']) == job['adopted_digest'], 'adoption evidence is stale/failed')
        row['after_sha256'] = store._hash(store._encode(crew.scope_digest(root, row['files'])))
        save(target, row)
        runtime(row, 'validated-adoption')
        return row


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': 'goal-loop: ' + reason}}


def model_clear(payload):
    """A tool invocation is not a user's management prompt. Never turn a failed check into an archive."""
    info = payload.get('tool_input')
    if payload.get('tool_name') not in ('Bash', 'exec_command', 'functions.exec_command', 'shell_command', 'shell') or not isinstance(info,dict):
        return False
    command = info.get('command', info.get('cmd'))
    if not isinstance(command,str) or 'goal_commands.py' not in command or 'clear' not in command:
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return False
    return any(Path(arg).name == 'goal_commands.py' and words[i+1] == 'clear'
               for i,arg in enumerate(words[:-1]))


def maintenance_command(root, backend, session, payload):
    inputs = payload.get('tool_input')
    if payload.get('tool_name') != 'Bash' or not isinstance(inputs, dict) or set(inputs) - {'command', 'description', 'timeout'}:
        return None
    scripts = Path(__file__).resolve().parent
    cli = shlex.join(['bash', str(scripts/'goal_ctl.sh'), 'recover', '--project', str(root)])
    command = inputs.get('command')
    if command == cli:
        return 'recover'
    # Management commands emitted by UserPromptSubmit include the actual session.
    for action in ('recover', 'clear'):
        prefix = [sys.executable, '-I', str(scripts/'goal_commands.py'), action, '--project', str(root)]
        if isinstance(command, str) and command.startswith(shlex.join(prefix + ['--backend']) + ' '):
            require(command == shlex.join(prefix + ['--backend', backend, '--session', session]),
                    action+' requires the exact bound controller command and session')
            return action
        if command == shlex.join(prefix):
            return action
    return None


def misplaced_project_file(root, payload):
    """Suggest a local path for a missing project directory, never retarget a read or edit."""
    if payload.get('tool_name') not in ('Read', 'Edit', 'Write', 'MultiEdit'):
        return
    inputs = payload.get('tool_input')
    path = inputs.get('file_path') if isinstance(inputs, dict) else None
    if not isinstance(path, str) or not Path(path).is_absolute():
        return
    target = Path(path)
    if '..' in target.parts:
        return
    ledger = next((part for part in target.parents if part.name == '.goal'), None)
    if ledger and ledger.parent != root and not ledger.parent.exists():
        expected = root/'.goal'/target.relative_to(ledger)
        return deny('That project directory does not exist. Use the current goal file: '+str(expected))
    if (payload['tool_name'] == 'Read' and not target.is_relative_to(root)
            and root.name in target.parts and not target.parent.exists()):
        # An invented absolute prefix can turn a normal project read into
        # a permission request. Require an existing, unambiguous local match.
        matches = [root/target.relative_to(parent) for parent in target.parents
                   if parent.name == root.name and not parent.exists()]
        if len(matches) == 1 and matches[0].is_file() and matches[0].resolve() == matches[0]:
            return deny('That directory does not exist. If you meant the project file, read '+str(matches[0]))


def preserves_frozen_criteria(text, approved):
    """Use the Gate's exact R3 parser before a native edit can invalidate the contract."""
    with tempfile.TemporaryDirectory(prefix='goal-proposed-') as tmp:
        state = Path(tmp)/'.goal'
        state.mkdir()
        (state/'goal.md').write_text(text, encoding='utf-8')
        body = subprocess.run(['bash', '-c', 'set -o pipefail; source "$1" && gp_ac_body_hash "$2"',
                               'goal-proposed', str(Path(__file__).with_name('goal_parse.sh')), tmp],
                              capture_output=True, text=True)
        return body.returncode == 0 and body.stdout.strip() == approved[:8]


def intact_checker(root, target):
    """Protect only the script version frozen by the Gate. Permit restoration after drift."""
    freeze = root/'.goal/check_freeze'
    if (not target.is_relative_to(root) or not freeze.is_file() or not target.is_file()
            or target.suffix not in ('.sh','.py','.rb','.js','.mjs','.cjs')):
        return False
    for field in freeze.read_text().strip().split(';'):
        name, _, digest = field.rpartition('=')
        if (not name or not re.fullmatch('[0-9a-f]{1,8}',digest)
                or (root/name).resolve() != target or not store.current_approval(root/'.goal')):
            continue
        # Use the Gate's portable hash (sha1sum or cksum), not a second algorithm.
        with target.open('rb') as source:
            result = subprocess.run(['bash','-c','source "$1" && gp_hash_std','goal-checker',
                                     str(Path(__file__).with_name('goal_parse.sh'))],
                                    stdin=source, capture_output=True, text=True)
        return result.returncode == 0 and result.stdout.strip()[:8] == digest
    return False


def managed_write(root, payload):
    if payload.get('tool_name') not in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
        return None
    inputs = payload.get('tool_input')
    if not isinstance(inputs, dict):
        return None
    name = inputs.get('file_path', inputs.get('notebook_path', inputs.get('path')))
    if not isinstance(name, str) or not name:
        return None
    target = (root/name).resolve()
    state = root/'.goal'
    if (target.parent == state and not store._is_view(target.name)
            and module('goal_feedback').shadowed_file(root, target.name)
            and not intact_checker(root, root/target.name)):
        return deny('A ledger copy cannot stand in for a project file. Use the project root for '
                    +target.name+'. Repair the checker path before approval. If already frozen, '
                    'preserve the original check and report the faulty path.')
    if intact_checker(root, target):
        return deny('The approved checker is frozen. This edit did not run. Preserve the checker and '
                    'correct deliverables. If the check is wrong, report the failing input, expected and '
                    'observed results and a proposed amendment for approval. Do not clear or stamp again.')
    if target == state/'goal.md' and (approved := store.current_approval(state)):
        # Predict only the native file edit. The stamp and ledger still verify
        # the resulting file for every writer, including shell and external edits.
        proposed = inputs.get('content') if payload['tool_name'] == 'Write' else target.read_text()
        if payload['tool_name'] in ('Edit', 'MultiEdit'):
            edits = inputs.get('edits') if payload['tool_name'] == 'MultiEdit' else [inputs]
            if not isinstance(edits, list) or not all(isinstance(edit, dict) for edit in edits):
                return deny('Expected native edits to the stamped contract.')
            for edit in edits:
                old, new = edit.get('old_string'), edit.get('new_string')
                if not isinstance(old, str) or not old or old not in proposed or not isinstance(new, str):
                    return deny('The stamped contract edit could not be matched. Read the current contract first.')
                proposed = proposed.replace(old, new, -1 if edit.get('replace_all') else 1)
        try:
            intact = isinstance(proposed, str) and store._approval_from_text(proposed) == approved
        except store.StoreError:
            intact = False
        if not intact or payload['tool_name'] == 'NotebookEdit':
            return deny('Keep the current approval marker. Present a proposed contract amendment to the user '
                        'and preserve this run for its original Gate.')
        if proposed != target.read_text() and not preserves_frozen_criteria(proposed, approved):
            return deny('The original Gate freezes the approved acceptance criteria, checks and expected values. '
                        'The proposed edit did not run. Keep the original contract and do not stamp again. '
                        'For a checker defect, report the failing input, expected correction and reason to the user '
                        'as a proposed amendment. Do not change a correct deliverable to match a faulty check.')
    if target.is_relative_to(state):
        field = target.relative_to(state).as_posix()
        if store._is_view(field) or target.is_relative_to(state/'store'):
            return deny('The controller owns .goal/'+field+'. Use the mapped controller action to record progress.')
    return None


def owned_write(root, files, value):
    """Check the declared path of a known structured write, not arbitrary code."""
    require(isinstance(value, str) and value and '\0' not in value,
            'structured worker write requires file_path')
    try:
        candidate = Path(value)
        target = (candidate if candidate.is_absolute() else root / candidate).resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ValueError('structured worker write path cannot be resolved') from exc
    require(target != root and root in target.parents,
            'structured worker write outside project')
    relative = target.relative_to(root)
    require('.goal' not in relative.parts, 'structured worker write to .goal refused')
    require(any(target == root / name or root / name in target.parents for name in files),
            'structured worker write outside owned scope')


def reviewer_path(root, row, target):
    """Keep the controller ledger and other reviewers' reports out of the ticket."""
    if not target.is_relative_to(root):
        return False
    relative = target.relative_to(root)
    if not any(part.casefold() == '.goal' for part in relative.parts):
        return True
    allowed = {'.goal/goal.md', '.goal/evidence/host/review-dispatch-'+row['id']+'.json'}
    for name in (row.get('review_history'), (row.get('supplement') or {}).get('history')):
        if isinstance(name, str) and re.fullmatch(r'\.goal/evidence/host/review-process-[0-9a-f]{64}\.jsonl', name):
            allowed.add(name)
    return relative.as_posix() in allowed


def failed_review_hint(row, records):
    """Explain an observed startup failure without guessing a provider error or settling the task."""
    scope = row.get('review')
    if not scope or row.get('ready') or row.get('phase') != 'failed' or not row.get('call_id'):
        return
    failures = {r['id'] for r in records if r.get('phase') == 'failed' and not r.get('ready')
                and r.get('call_id') and r.get('review')
                and all(r.get(k) == row.get(k) for k in ('backend', 'run', 'session', 'review_kind'))
                and all(r['review'].get(k) == scope.get(k) for k in ('contract', 'artifact', 'iteration'))}
    if row['id'] not in failures:
        return
    message = ('The reviewer failed before ready. This ticket is terminal. No review was recorded. '
               'Preserve the files and checks. Do not wait on or reuse the failed ticket or change models. ')
    if len(failures) > 1:
        return message + ('Repeated startup failure on this revision. Stop automatic retries and report '
                          'the missing independent review. Resume only after the host issue is resolved.')
    return message + 'For a transient failure, refresh the current map and use a fresh review ticket.'


def review_read_hint(root, row):
    """Name only the ticket's existing read scope. No listings or additional authority."""
    paths = ['.goal/goal.md', '.goal/evidence/host/review-dispatch-'+row['id']+'.json',
             row.get('review_history'), (row.get('supplement') or {}).get('history')]
    commands = []
    for name in dict.fromkeys(paths):
        if not name or not name.startswith('.goal/') or not history.local_name(name[6:]):
            continue
        target = root/name
        if reviewer_path(root, row, target) and target.resolve() == target and target.is_file():
            commands.append('cat '+shlex.quote(name))
    return ('Use project_texts in the ready result first. Read missing business files with cat FILE or cat -n FILE. '
            'No combined commands, ledger listings, plugin files or checker execution. '
            'For missing assigned evidence run a single line below. Report UNVERIFIABLE if still unresolved.\n'
            + '\n'.join(commands))


def owned_shell(root, path, current, payload):
    """Bind first-tool tickets without guessing Start-event arrival order."""
    agent = payload.get('agent_id')
    if agent is None:
        return {}
    identity(agent)
    tool = payload.get('tool_input')
    shell = payload.get('tool_name') in ('Bash', 'shell', 'shell_command', 'exec_command', 'functions.exec_command')
    key = 'cmd' if isinstance(tool, dict) and 'cmd' in tool else 'command'
    command = tool.get(key) if isinstance(tool, dict) else None
    rows = [r for r in attempts(path) if r['session'] == current['session'] and r['backend'] == current['backend']]
    linked = [r for r in rows if r['agent_id'] == agent]
    if not linked and current.get('codex_hooks') and any(r.get('codex_task_name') for r in rows):
        task_name = module('goal_codex').child_task(root, payload)
        named = [r for r in rows if task_name and r.get('codex_task_name') == task_name
                 and r['run'] == current['run'] and r['phase'] == 'prepared' and r['agent_id'] is None]
        if len(named) == 1:
            row = named[0]
            linked = [attach(root, row['id']+':'+row['nonce'], {'agentId': agent})]
    if not linked and shell and isinstance(command, str):
        for row in rows:
            if (row['run'] != current['run'] or row['phase'] != 'prepared' or row.get('agent_id') is not None
                    or row['outcome'] != 'running' or row.get('review') and not module('goal_quality').delivery_review(row)):
                continue
            brief = response(row)
            if command.strip() in (brief['ready_command'], brief.get('owned_ready_command'), brief.get('launcher_command')):
                if row.get('codex_reserved_task'):
                    require(row.get('codex_task_name') == row['codex_reserved_task'],
                            'wait for the matching native task acknowledgement before ready')
                if command.strip() == brief.get('launcher_command'):
                    ready_launcher(row, verify=True)
                attach(root, row['id']+':'+row['nonce'], {'agentId': agent})
                linked = [get(path, row['id']+':'+row['nonce'])[1]]
                break
    require(len(linked) == 1, 'unregistered native worker; execute its exact owned_ready_command first')
    row = linked[0]
    require(row['phase'] == 'prepared' and row['outcome'] == 'running' and not safe(Path(row['cancel_file'])).exists(),
            'attempt is not active or cancellation requested; retain this receipt, book the wave, '
            'and prepare a fresh ticket/worker for new evidence; do not resume a completed reviewer')
    if row.get('review'):
        require(row['call_id'] is not None and row['run'] == current['run'], 'review was not dispatched in this goal')
        if shell and command == response(row)['ready_command']:
            return {}
        if row.get('codex_hooks'):
            if not row['ready']:
                return deny('Start the assigned review by running this exact command: '+response(row)['ready_command'])
            if not module('goal_codex').project_read(
                    root, payload.get('tool_name'), tool, allowed=lambda target: reviewer_path(root, row, target)):
                return deny(review_read_hint(root, row))
            return {}
        require(row['ready'] is not None and payload.get('tool_name') in ('Read', 'Grep', 'Glob'),
                'independent review uses Read, Grep or Glob after its exact ready command')
        require(isinstance(tool, dict), 'missing review input')
        name = payload['tool_name']
        target = tool.get('file_path') if name == 'Read' else tool.get('path', '.')
        require(isinstance(target, str) and (root/target).resolve().is_relative_to(root),
                'review file is outside the project')
        resolved = (root/target).resolve()
        relative = resolved.relative_to(root).as_posix()
        if relative.startswith('.goal/checks/') and relative in row.get('sources_shown', {}):
            return deny('Inspect and cite '+relative+' in project_texts from the ready result. '
                        'The live ledger copy stays private.')
        require(reviewer_path(root, row, resolved),
                'Use the current ticket and its frozen evidence. Other ledger files are private.')
        if name == 'Grep':
            require(resolved != root, 'Target Grep at a business file or subdirectory outside the ledger.')
        if name == 'Glob':
            # Root globs can enumerate private ledger names even without a literal ".goal".
            require(resolved != root and resolved.is_dir(),
                    'Set Glob path to a business subdirectory. Use Read or Grep on named project files at the root.')
            pattern = tool.get('pattern')
            require(isinstance(pattern, str) and not Path(pattern).is_absolute()
                    and '..' not in Path(pattern).parts and '.goal' not in pattern.casefold(),
                    'Use a project-relative business glob outside the ledger.')
        return {}
    crew.policy_current(crew.load(crew.Wave(root, row['wave']).path).get('policy'))
    if not shell:
        if current['backend'] == 'claude' and payload.get('tool_name') in ('Write', 'Edit'):
            owned_write(root, row['files'], tool.get('file_path') if isinstance(tool, dict) else None)
        return {}
    require(isinstance(command, str) and command, 'unsupported native shell input; use the owned command wrapper')
    brief = response(row)
    if command.strip() == brief['launcher_command']:
        ready_launcher(row, verify=True)
        return {}
    if command.strip() in (brief['ready_command'], brief['check_command']):
        return {}
    prefix = shlex.split(brief['tool_prefix'])
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = []
    if argv[:len(prefix)] == prefix and shlex.join(argv) == command.strip():
        return {}
    wrapped = shlex.join(prefix + ['/bin/sh', '-c', command])
    if current['backend'] == 'codex':
        # Codex accepts updatedInput only with an explicit allow. Retrying the
        # canonical wrapper preserves the host's normal permission decision.
        return deny('run this owned command through normal host permissions: ' + wrapped)
    updated = dict(tool); updated[key] = wrapped
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': updated}}


def lifecycle(root, path, current, payload, decision=None):
    """Unpaired Start/Stop remains an unknown lifecycle observation."""
    fields = {key: payload.get(key) for key in ('hook_event_name', 'tool_use_id', 'agent_id', 'turn_id')}
    fields.update(backend=current['backend'], session=current['session'])
    if current.get('binding_id'):
        fields['binding_id'] = current['binding_id']
    if fields['hook_event_name'] == 'Stop':
        reply = payload.get('last_assistant_message')
        if isinstance(reply, str):
            fields['reply_sha256'] = store._hash(reply.encode())
        fields['decision'] = decision or 'allow'
    elif fields['hook_event_name'] == 'SessionEnd' and isinstance(payload.get('reason'), str):
        fields['reason'] = payload['reason']
    digest = store._hash(store._encode(fields))
    target = path / ('event-' + digest + '.json')
    if not target.exists():
        event = dict(version=1, event=fields['hook_event_name'], known=False, agent_id=fields['agent_id'],
                     backend=current['backend'], session=current['session'], receipt_sha256=digest,
                     observed_at=time.time(), **{k: fields[k] for k in
                        ('turn_id', 'binding_id', 'reply_sha256', 'decision', 'reason') if fields.get(k) is not None})
        span = trace.Trace(root, 'command', 'host-lifecycle', ['host-event', fields['hook_event_name']],
                           host=host_fields(current, fields['hook_event_name'], agent_id=fields['agent_id'], receipt_sha256=digest))
        event['trace'] = span.identity
        save(target, event)


def control_command(root, path, current, payload, *, registered=False):
    """Recognize literal controller commands, never arbitrary shell wrappers.

    The original entrypoints still validate revision, receipts and settlement
    limits. A quoted JSON heredoc is allowed only for the emitted close submit.
    """
    if payload.get('tool_name') not in ('Bash', 'shell', 'shell_command', 'exec_command', 'functions.exec_command'):
        return False
    tool = payload.get('tool_input', {})
    if not isinstance(tool, dict):
        return False
    command = tool.get('cmd', tool.get('command'))
    if not isinstance(command, str):
        return False
    line, sep, body = command.strip().partition('\n')
    heredoc = re.fullmatch(r"(.+) <<'([A-Za-z_][A-Za-z0-9_]*)'", line) if sep else None
    if sep:
        if not heredoc or not body.endswith('\n' + heredoc[2]):
            return False
        try:
            if not isinstance(json.loads(body[:-(len(heredoc[2])+1)]), dict):
                return False
        except ValueError:
            return False
        line = heredoc[1]
    try:
        argv = shlex.split(line)
    except ValueError:
        return False
    # Canonical shell quoting rules out expansions, redirects and chained work.
    if shlex.join(argv) != line:
        return False
    here = Path(__file__).resolve().parent
    if len(argv) < 2 or argv[1] != '-I':
        return False
    launcher = Path(argv[0])
    configured = Path(sys.executable)
    if launcher != configured:
        # Python may render a versioned path to the same installed runtime.
        try:
            resolved = configured.resolve(strict=True)
            if launcher.parent not in (configured.parent, resolved.parent) or launcher.resolve(strict=True) != resolved:
                return False
        except (OSError, RuntimeError):
            return False
    python = argv[:2]
    context = python + [str(here/'goal_context.py')]
    host = python + [str(here/'goal_host.py')]
    management = python + [str(here/'goal_commands.py')]
    target = str(root)
    if argv[:len(management)] == management and not sep:
        args = argv[len(management):]
        if registered and args[:1] and args[0] not in ('status','check','doctor','help','recover'):
            return False  # Only the user's management entry can change the registered turn.
        return (len(args) >= 3 and args[0] in ('status', 'pause', 'resume', 'clear', 'check', 'recover', 'doctor', 'help')
                and args[1:3] == ['--project', target]
                and (args[3:] in ([], ['--backend', current['backend'], '--session', current['session']])
                     or args[0] == 'resume' and args[3:] in (
                         ['--auto'], ['--backend', current['backend'], '--session', current['session'], '--auto'])))
    if argv[:len(context)] == context:
        args = argv[len(context):]
        if len(args) < 2 or args[1] != target:
            return False
        if args[0] in ('show', 'receipt') and not sep:
            return args[2:] in ([], ['--brief'], ['--auto'], ['--auto', '--brief']) if args[0] == 'show' else args[2:] == []
        if len(args) < 4 or not re.fullmatch(r'[0-9a-f]{64}', args[2]):
            return False
        if registered and (args[0] != 'run' or args[3] not in ('status','receipt','recover','recover-improvement')):
            return False
        if args[0] == 'run' and not sep:
            return args[3] in ('status', 'receipt', 'close', 'retry-close', 'recover', 'recover-improvement', 'end') and args[4:] in ([], ['--auto'])
        return args[0] == 'submit' and args[3] == 'close' and args[4:] in (
            ['--input', '-'], ['--auto', '--input', '-'])
    if sep:
        return False
    if argv[:len(host)] == host:
        args = argv[len(host):]
        if len(args) < 2 or args[1] != target:
            return False
        if args[0] == 'end':
            return args[2:] == ['--session', current['session'], '--backend', current['backend']]
        if args[0] == 'cancel' and len(args) == 3:
            _, row = get(path, args[2])
            return row['session'] == current['session'] and row['backend'] == current['backend']
        if args[0] == 'reconcile' and len(args) == 7:
            return args[3:] == ['--session', current['session'], '--backend', current['backend']]
    prefix = ['bash', str(here/'goal_ctl.sh')]
    return argv[:2] == prefix and len(argv) >= 5 and argv[2] in ('context', 'status') and argv[3:5] == ['--project', target] and argv[5:] in ([], ['--auto'], ['--brief'], ['--auto', '--brief'])


def enable_review_history(root, session, receipt):
    target = history.record_path(root, session['run'])
    if not target.exists():
        initial = dict(initial_files=receipt.get('initial_files'))
        if receipt.get('initial_lines'):
            initial['initial_lines'] = receipt['initial_lines']
        if 'initial_inventory' in receipt:
            initial['initial_inventory'] = receipt['initial_inventory']
        save(target, dict(version=1, run=session['run'], session=session['session'],
                          pending={}, events=[], basis=None, **initial))
    session['review_transcript'] = receipt['native_transcript']


def observe_process_event(root, path, current, payload, *, rewritten_from=None):
    name = payload.get('tool_name')
    if name == 'Bash':
        inputs = payload.get('tool_input') or {}
        binding = history.check_binding(root, current['request'], inputs.get('command'))
        if not binding or inputs.get('run_in_background'):
            return
        if rewritten_from is not None:
            binding['rewritten_from'] = rewritten_from
    elif name in ('Write', 'Edit') and payload['hook_event_name'] == 'PostToolUse':
        binding = None
    else:
        return
    with locked(root):
        target = history.record_path(root, current['run'])
        bound_path = session_path(path, current['backend'], current['session'])
        bound = load(bound_path)
        if not bound['active'] or (goal_control(root) or {}).get('mode') == 'paused':
            return
        if not bound.get('review_transcript'):
            cached = session_path(path, current['backend'], current['session'], 'prompt')
            if not cached.is_file():
                return
            receipt = load(cached)
            if (not receipt.get('bind_on_first_tool') or receipt.get('native_transcript') != payload['transcript_path']
                    or receipt.get('request') != bound.get('request')):
                return
            enable_review_history(root, bound, receipt)
            save(bound_path, bound)
        record = load(target)
        if record['run'] == bound['run'] and history.observation(root, bound, payload, record, binding):
            save(target, record)
            if name in ('Edit', 'Write'):
                return record['events'][-1]['path']


def management_prompt(commands, action, prompt, target, session, payload, backend='claude'):
    """Execute management input in the host before it can become a model turn."""
    try:
        require(isinstance(target, (str, Path)) and Path(target).is_absolute(), 'missing absolute host project')
        require(isinstance(session, str) and session and not payload.get('agent_id'), 'missing controller identity')
        root = commands.root_path(target)
        options = commands.prompt_options(prompt, action)
        transcript = (module('goal_delivery').native_file(payload, session)
                      if backend == 'claude' and action in ('pause', 'clear') else None)
        if action == 'clear':
            selected = commands.clear_project(prompt)
            if selected is not None and selected != root:
                require((selected/'.goal/runner.json').is_file(), 'specified project has no bound goal')
            root = selected or root
            # An explicit destination also supports a fresh session after all old
            # controllers have released the run. Worker cancellation still applies.
            result, _ = commands.clear(root, backend, session, allow_released=selected is not None,
                                       management_transcript=transcript)
            if result.get('cleared'):
                message = 'Archived '+str(root)+' to '+result['archive']
            elif pending := result.get('cancellation_pending'):
                waiting = [w.get('agent_id') or w.get('ticket') or w.get('session') for w in pending]
                message = 'Paused '+str(root)+'. Waiting for native worker termination: '+', '.join(map(str, waiting))
            else:
                message = 'No active goal to archive in '+str(root)+'. For a different project use clear --project /absolute/path.'
        else:
            if action == 'pause':
                result = commands.pause(root, backend, session, management_transcript=transcript)
            elif action == 'status':
                result = commands.status(root)
            elif action == 'doctor':
                result = commands.doctor()
            elif action == 'check':
                result = commands.check(root, backend, session)
            elif action == 'recover':
                result = commands.recover(root, backend, session)
            elif action == 'resume':
                run_work = options == ['--run']
                if (root/'.goal/evidence/host/desktop-delivery.json').is_file():
                    delivery = module('goal_delivery')
                    result = delivery.resume_command(root, delivery.current(root), backend, session,
                                                     prompt, payload, run_work=run_work)
                    if run_work and 'hookSpecificOutput' in result:
                        return result
                else:
                    result, _ = commands.resume(root, backend, session, with_context=False)
                    if run_work and result.get('resumed'):
                        return work_prompt(root, backend, request=result['host'].get('request'))
                if result.get('resumed'):
                    result['next'] = 'To start goal work in this session, use '+commands.resume_work_command(backend)+'.'
            else:
                result = commands.command_help()
                if backend == 'codex':
                    result['usage'] = '$goal-loop <command>'
            message = json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as exc:
        # Storage errors must also consume the native management input.
        message = action.capitalize()+' did not finish: '+str(exc)
    return dict(decision='block', reason=message, systemMessage=message)


def record_codex_prompt(root, session, payload, prompt):
    raw = payload['prompt']
    prompt['raw_request_sha256'] = store._hash(raw.encode())
    transcript = payload.get('transcript_path')
    if not isinstance(transcript, str):
        return
    try:
        native = Path(transcript)
        home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').resolve()
        if (native != native.resolve() or not native.is_relative_to(home/'sessions')
                or not native.name.startswith('rollout-') or not native.name.endswith('-'+session+'.jsonl')):
            return
        prompt['native_transcript'] = str(native)
        intake = module('goal_host_config').release_intake(backend='codex')
        if intake:
            prompt['release_submission'] = record_release_submission(
                intake, root, native, prompt['origin'], raw, prompt['codex_turn'])
    except (*ERRORS, RuntimeError) as exc:
        print('GOAL_HOST: Codex intake unavailable: '+str(exc), file=sys.stderr)


def codex_prompt(arguments, target, session, payload):
    backend = 'codex'
    commands = module('goal_commands')
    management = '/goal-loop '+arguments
    action = commands.prompt_action(management)
    if action is not None:
        return management_prompt(commands, action, management, target, session, payload, backend)
    if module('goal_ordinary').forbids_ledger(arguments):
        return module('goal_ordinary').ledger_conflict()
    try:
        require(isinstance(target, (str, Path)) and Path(target).is_absolute() and not payload.get('agent_id'),
                'missing native Codex project or parent identity')
        root = commands.root_path(target)
        session = identity(session)
        turn = identity(payload.get('turn_id'))
        if routed := module('goal_campaign').route(root, arguments, backend, session, payload):
            return routed
        begin(root, backend, session, origin=capture(backend, session, 'prompt'),
              request=arguments, reuse=True, codex_turn=turn, codex_payload=payload)
        receipt = load(session_path(folder(root)[1], backend, session, 'prompt'))
        return work_prompt(root, backend, receipt=receipt)
    except (*ERRORS, RuntimeError) as exc:
        message = 'Goal Loop / Codex: '+str(exc)
        return dict(decision='block', reason=message, systemMessage=message)


def work_prompt(root, backend, *, request=None, receipt=None):
    command = shlex.join([sys.executable, '-I', str(Path(__file__).with_name('goal_context.py')),
                          'show', str(root), '--brief'])
    instruction = ('Goal Loop / Codex bound this objective to the native session. ' if backend == 'codex'
                   else 'Goal Loop bound the saved objective to the native session. ')
    if not (root/'.goal/goal.md').exists():
        if request:
            instruction += 'Original objective: '+json.dumps(request, ensure_ascii=False)+'\n'
        receipt = receipt or {}
        author = ordinary_author(root, receipt.get('request') or request or '', receipt.get('initial_files') or {})
        instruction += (author.get('evidence_options', {}).get('instruction', '')+' Inspect the relevant project files, then write '+
                        author['path']+' from this template:\n'+author['template']+
                        '\nWrite '+author['work_plan']+' with '+author['task_line']+'. ')
    instruction += ('Run '+command+' for the current commands. With explicit automatic approval append '
                    '--auto to that show command, then run the exact stamp command from that map. '
                    'Use the original checks, independent reviewer and Gate. '
                    'For a requested baseline or staged handoff, stamp first and run verify_current as a '
                    'standalone tool call at each required version. It records the version and original '
                    'check result for independent review. Keep the acceptance check on the deliverable. '
                    'For required checkpoints, verify_current saves the evidence. Only create snapshot files '
                    'if requested. Repair remaining rows before requesting the final coverage review.')
    if backend == 'codex':
        instruction += (' When the user gives an exact checker, use that command as the mechanical criterion. '
                        'Cover the other obligations through independent review. Test extra checks before stamping. '
                        'Never edit a stamped contract, clear the run or replace the ledger to repair a check. '
                        'Report a faulty frozen check with its failing input and expected result. '
                        'For auditable source citations use cat FILE or cat -n FILE with workdir, '
                        'and use native apply_patch for the project edit. Use next_command when offered. '
                        'Report delivery once the current receipt says completion_verified=true.')
    return {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': instruction}}


def bound_subdirectory(cwd, session, payload):
    """A native cd can move the next hook. Never cross a nested workspace or bind a new session."""
    transcript = payload.get('transcript_path')
    if not transcript or (cwd/'.goal').exists() or (cwd/'.git').exists():
        return
    for parent in cwd.parents:
        state = parent/'.goal'
        if state.is_symlink():
            return
        if state.is_dir():
            host = state/'evidence/host'
            record = session_path(host, 'claude', session)
            if (not record.is_file() or record.resolve() != record or (host/'desktop-delivery.json').exists()):
                return
            owner = load(record)
            if (owner.get('project') == str(parent) and owner.get('backend') == 'claude'
                    and owner.get('session') == session and owner.get('review_transcript') == transcript):
                return parent
            return
        if (parent/'.git').exists():
            return


def scoped_file_input(root, cwd, payload):
    """Anchor native paths to the actual cwd. A shell check in a subdirectory is never a root check."""
    tool = payload.get('tool_input')
    if not isinstance(tool, dict):
        return payload
    if payload.get('tool_name') == 'Bash':
        if 'apply_patch' in (tool.get('command') or '') and 'workdir' not in tool:
            return dict(payload, tool_input=dict(tool, workdir=str(cwd)))
        return payload
    if payload.get('tool_name') not in ('Read','Write','Edit','MultiEdit','NotebookEdit','Glob','Grep'):
        return payload
    anchored = dict(tool)
    for key in ('file_path','path','notebook_path'):
        if isinstance(tool.get(key),str) and tool[key]:
            anchored[key] = str(cwd/tool[key])
    return dict(payload, cwd=str(root), tool_input=anchored)


def hook(payload, backend, project=None, *, plugin_entry=False, returned=None):
    require(isinstance(payload, dict), 'hook input must be an object')
    event, session = payload.get('hook_event_name'), payload.get('session_id')
    target = project if project is not None else payload.get('cwd')
    prompt = payload.get('prompt', '')
    codex = module('goal_codex') if backend == 'codex' else None
    arguments = codex.arguments(prompt) if codex and event == 'UserPromptSubmit' else None
    if arguments is not None:
        return codex_prompt(arguments, target, session, payload)
    if event == 'UserPromptSubmit' and isinstance(target, (str, Path)) and isinstance(prompt, str):
        if routed := module('goal_campaign').route(Path(target).resolve(), prompt, backend, session, payload, explicit=False):
            return routed
    if plugin_entry:
        # A globally installed Codex plugin must be inert in every unbound thread.
        if not isinstance(target, (str, Path)) or not isinstance(session, str) or not session:
            return {}
        directory = Path(target).resolve()/'.goal/evidence/host'
        bound = session_path(directory, 'codex', session)
        if not bound.is_file() or not load(bound).get('codex_hooks'):
            return {}
    commands = (module('goal_commands') if not plugin_entry and event == 'UserPromptSubmit' and isinstance(prompt, str)
                and re.match(r'^\s*/(?:goal-loop|goal-loop-host:goal-loop)(?:\s|$)', prompt) else None)
    action = commands.prompt_action(prompt) if commands else None
    if action is not None:
        return management_prompt(commands, action, prompt, target, session, payload, backend)
    if not isinstance(session, str) or not session or not isinstance(target, (str, Path)):
        return {}
    root = Path(target).resolve(strict=True)
    if backend == 'claude' and project is None and commands is None:
        with contextlib.suppress(*ERRORS):
            if parent := bound_subdirectory(root, session, payload):
                payload = scoped_file_input(parent, root, payload)
                root = parent
                target = str(root)
    delivery = None
    desktop = None
    requested = commands is not None and len(prompt.split(maxsplit=1)) == 2
    if requested and module('goal_ordinary').forbids_ledger(prompt):
        return module('goal_ordinary').ledger_conflict()
    if requested and (routed := module('goal_campaign').route(root, prompt.split(maxsplit=1)[1],
                                                             backend, session, payload)):
        return routed
    origin = capture(backend, session, 'prompt') if event == 'UserPromptSubmit' and (requested or project is not None) else None
    native = None
    release_submission = None
    if backend == 'claude' and requested and isinstance(payload.get('transcript_path'), str):
        delivery = module('goal_delivery')
        native = delivery.native_file(payload, session)
        if native is not None:
            try:
                intake = module('goal_host_config').release_intake()
                if intake is not None:
                    launcher = payload.get('cwd')
                    release_submission = record_release_submission(
                        intake, root, native, origin, prompt, payload.get('turn_id'),
                        launcher=Path(launcher).resolve() if isinstance(launcher, str) else root)
                    origin = load(intake/('submission-'+release_submission+'.json'))['origin']
            except ERRORS as exc:
                print('GOAL_HOST: release intake could not record submission: '+str(exc), file=sys.stderr)
    if backend == 'claude' and (root/'.goal/evidence/host/desktop-delivery.json').is_file():
        delivery = delivery or module('goal_delivery')
        desktop = delivery.current(root)
    if event == 'UserPromptSubmit' and isinstance(prompt, str):
        if not requested and not payload.get('agent_id') and not desktop and re.fullmatch(
                r'(?:进度怎么样[?？]\s*)?先?暂停(?:，别再改了)?[。！!]?', prompt.strip()):
            owner = session_path(root/'.goal/evidence/host', backend, session)
            if owner.is_file() and load(owner).get('active'):
                return management_prompt(module('goal_commands'), 'pause', '/goal-loop pause',
                                         target, session, payload, backend)
        if not requested and not payload.get('agent_id') and re.fullmatch(
                r"(?:进度怎么样|当前进度|what is the status|what['’]s the status)[?？]?",
                prompt.strip(), re.I):
            owner = session_path(root/'.goal/evidence/host', backend, session)
            if owner.is_file():
                bound = load(owner)
                if (bound.get('active') and (bound.get('review_transcript') or bound.get('codex_hooks')
                        or desktop and desktop['turn']['session'] == session)):
                    return management_prompt(module('goal_commands'), 'status', '/goal-loop status',
                                             target, session, payload, backend)
        if prompt.strip() and backend == 'claude' and not desktop and (root/'.goal/evidence/host').is_dir():
            host = root/'.goal/evidence/host'
            markers = turn_markers(host, backend, session)
            bound_path = session_path(host, backend, session)
            if any(marker.is_file() for marker in markers) or bound_path.is_file():
                with locked(root):
                    for marker in markers:
                        marker.unlink(missing_ok=True)
                    if bound_path.is_file() and load(bound_path).get('review_transcript'):
                        turns = safe(host/'turns')
                        turns.mkdir(mode=0o700, exist_ok=True)
                        save(session_path(turns, backend, session, 'followup'), dict(version=1))
        if desktop:
            try:
                routed = delivery.on_prompt(root, desktop, session, prompt)
                if routed is not None:
                    return routed
            except delivery.ERRORS as exc:
                return delivery.context_message('Inspect the existing goal with status or recover before dispatch: '+str(exc))
    if requested and (root/'.goal'/store.CLEAR_PENDING).exists():
        raise ValueError('clear-recovery-required: run recover before a new goal')
    if requested and goal_control(root) and goal_control(root)['mode'] == 'paused':
        raise ValueError('goal paused; use resume or clear before a new goal')
    if requested and store.empty_ledger(root/'.goal'):
        initialized = subprocess.run(['bash', str(Path(__file__).with_name('goal_ctl.sh')), 'init', '--project', str(root)],
                                     capture_output=True, timeout=3)
        require(initialized.returncode == 0, 'goal initialization failed at prompt entry')
    if not (root / '.goal').is_dir() or (root / '.goal').is_symlink():
        return {}
    if (codex and not requested and project is None and event != 'UserPromptSubmit'
            and not session_path(root/'.goal/evidence/host', backend, session).is_file()):
        return {}
    try:
        _, path = folder(root)
    except ValueError:
        # Explicit prompt target may cache entry for a later opt-in begin.
        if event != 'UserPromptSubmit' or not (requested or project is not None):
            return {}
        _, path = folder(root, create=True)
    if event == 'UserPromptSubmit' and (requested or project is not None):
        bind_on_first_tool = False
        with locked(root):
            if backend == 'claude' and requested and any(load(p).get('codex_hooks') for p in path.glob('session-*.json')):
                message = 'This project has a Codex goal. Use its original controller to resume or archive it.'
                return dict(decision='block', reason=message, systemMessage=message)
            cached = session_path(path, backend, session, 'prompt')
            if not cached.exists():
                value = dict(version=1, project=str(root), origin=origin)
                # A later follow-up is not the original request of an already
                # bound manual session. Keep its earlier text and origin.
                bound = session_path(path, backend, session)
                if requested and not bound.exists():
                    value['request'] = prompt
                    value['build_sha256'] = observed_build()
                    if native is not None:
                        value['native_transcript'] = str(native)
                        bind_on_first_tool = not desktop and fresh_ordinary_entry(root)
                        if bind_on_first_tool:
                            value['bind_on_first_tool'] = True
                            value.update(history.entry(root, prompt))
                    if release_submission is not None:
                        value['release_submission'] = release_submission
                save(cached, value)
            elif native is not None and not desktop and fresh_ordinary_entry(root):
                previous = load(cached)
                bind_on_first_tool = previous.get('bind_on_first_tool') and previous.get('request') == prompt
        if native is not None and not desktop:
            try:
                result = delivery.start(root, backend, session, origin, prompt, payload)
                if result is not None:
                    return result
            except delivery.ERRORS as exc:
                return delivery.context_message('The registered entry could not bind the project checks. Inspect its actual '
                                                'status before executing; reason: '+str(exc))
        if requested:
            entry = [sys.executable, '-I', str(Path(__file__).resolve()), 'enter', str(root)]
            enter = shlex.join([*entry, '--context'])
            if bind_on_first_tool:
                author = ordinary_author(root, prompt, load(cached).get('initial_files') or {})
                return delivery.context_message(
                    'Ordinary Goal Loop entry. The host has recorded the original request and start time. '
                    'Start with the first useful project Read, Glob, Grep, Write, or Edit. '
                    'The host binds the session at that tool call with no overall time limit. '
                    'Only if the user specified a deadline, run the bind command at the end first, inserting '
                    'the requested duration in seconds immediately before --context. '
                    +author['first_step']+' Inspect only files in this project. For Grep or Glob use the project root '
                    'or a named input, never its parent or the plugin directory. '
                    'Preserve any supplied checker verbatim. Run mapped commands as standalone Bash calls. '
                    'For optional probes prefer the existing checker and Read. Avoid ad hoc python -c, '
                    'shell listings, pipelines or redirection when the current map already supplies the answer. '
                    'For stale context use the returned refresh command. Do not change a stamped contract. '
                    'Record the original objective and its checks in '+author['path']+' using this template:\n'
                    +author['template']+'Add the deliverable to '+author['work_plan']+' using '+author['task_line']+'.\n'
                    'Keep project exploration inside '+str(root)+'. Use Read on the existing work-plan before Edit. '
                    'Run each requested acceptance command or mapped action verbatim '
                    'as its own Bash call, without cd, pipelines or an exit-code echo. The tool reports its exit status. '
                    'Use the returned actions directly. The reviewer runs ready and reports its evidence. '
                    'For staged work, stamp the draft, then run verify_current separately on each required version. '
                    'This records the snapshot. Only create additional files when requested. '
                    'Plan edits and stamping return the next mapped command. After a project tool, do not re-enter. '
                    'Only for a deadline or a different first tool, bind before starting with this command on its own line:\n'
                    +enter+' --brief')
            return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext':
                'Ordinary Goal Loop entry. Start with the installed controller command:\n'+enter+
                '\nUse the execution map it returns. Include the overall seconds at entry only if the user gave a time limit.'}}
        return {}
    maintenance = None
    if event == 'PreToolUse':
        if model_clear(payload):
            bound = session_path(path, backend, session)
            owner = load(bound) if bound.is_file() else {}
            if desktop or owner.get('codex_hooks') or owner.get('review_transcript'):
                return deny('Only a user management prompt may archive this goal. Do not clear or start a new run. '
                            'Preserve the approved contract and report any irreconcilable checker conflict.')
        try:
            maintenance = maintenance_command(root, backend, session, payload)
        except ValueError as exc:
            return deny(str(exc))
        if maintenance and payload.get('agent_id') is not None:
            return deny('only the controller can run '+maintenance)
        if maintenance == 'recover' and (root/'.goal'/store.CLEAR_PENDING).is_file():
            # A committed clear can already have moved the session and runner into history.
            return {}
    if desktop and event == 'PreToolUse' and not maintenance:
        routed = delivery.pretool(root, path, desktop, session, payload)
        if routed is not None:
            if routed == {}:
                with contextlib.suppress(*delivery.ERRORS):
                    delivery.tool_start(root, desktop, payload)
                    delivery.local_trial_tool(root, desktop, payload)
            return routed
    if desktop and event == 'PostToolUse':
        with contextlib.suppress(*delivery.ERRORS):
            delivery.local_trial_tool(root, desktop, payload)
        try:
            delivery.tool_return(root, desktop, payload)
            routed = delivery.policy_after_read(root, desktop, payload)
            if routed is not None:
                return routed
        except (*delivery.ERRORS, sqlite3.Error):
            pass  # Optional policy delivery never prevents business settlement.
    if desktop and event == 'PostToolUseFailure':
        if payload.get('tool_name') in ('Edit','Write'):
            delivery.tool_return(root, desktop, payload)
        with contextlib.suppress(*delivery.ERRORS):
            delivery.local_trial_tool(root, desktop, payload)
    if desktop and event == 'Stop':
        try:
            result = delivery.stop(root, desktop, payload)
            if result:
                return result
        except delivery.ERRORS as exc:
            if session == desktop['turn']['session']:
                delivery.update(root, desktop, last_error=str(exc))
    try:
        current = active(path, root, session, backend, include_ended=True, recovery=True, maintenance=maintenance)
    except BlockingIOError:
        # Slow foreground commands may be continued by the native host in a
        # background task while holding the ledger. Observation needs no writer.
        if backend == 'claude' and not desktop and not payload.get('agent_id') and event in (
                'PreToolUse', 'PostToolUse', 'PostToolUseFailure'):
            owner = load(session_path(path, backend, session))
            if (owner.get('active') and owner.get('review_transcript')
                    and owner['review_transcript'] == payload.get('transcript_path')
                    and owner['project'] == str(root) and owner['session'] == session):
                if payload.get('tool_name') == 'TaskOutput':
                    return {}
                if event == 'PreToolUse':
                    return deny('Goal ledger busy. If a check is running in the background, wait for its '
                                'TaskOutput before continuing. Do not submit it again.')
        raise
    except ValueError as exc:
        if 'missing/ambiguous' not in str(exc):
            raise
        if maintenance == 'recover':
            return deny('recovery requires the original bound controller session')
        current = (bind_first_project_tool(root, path, backend, session, payload)
                   if event == 'PreToolUse' and not desktop else None)
        if current is None:
            return {}
    if maintenance == 'clear':
        return {}
    if maintenance == 'recover':
        return {} if current.get('active') or current.get('paused') else deny('controller session ended')
    codex_native = backend == 'codex' and current.get('codex_hooks')
    ordinary_native = backend == 'claude' or codex_native
    if codex_native:
        if event == 'UserPromptSubmit' and prompt.strip() and not payload.get('agent_id'):
            with locked(root):
                for marker in turn_markers(path, backend, session):
                    marker.unlink(missing_ok=True)
        payload = codex.normalized(payload)
        event = payload['hook_event_name']
    targets = []
    if event == 'PreToolUse' and current.get('active'):
        inputs = payload.get('tool_input')
        if not desktop and not payload.get('agent_id') and isinstance(inputs, dict):
            request = current.get('request') or ''
            if payload.get('tool_name') == 'Bash' and not store.current_approval(root/'.goal'):
                if any(cmd in (inputs.get('command') or '') for cmd in module('goal_ordinary').forbidden_before(request)):
                    return deny('The request prohibits this check before editing. Resolve the ordering conflict first.')
            dest = inputs.get('file_path',inputs.get('notebook_path',inputs.get('path')))
            if (current.get('review_transcript') and payload.get('tool_name') in ('Edit','Write','MultiEdit','NotebookEdit')
                    and isinstance(dest, str)):
                targets = [(root/dest).resolve()]
                if guidance := before_checkpoint_edit(root, current, targets):
                    return guidance
        if codex_native or (backend == 'claude' and payload.get('tool_name') == 'Bash'
                            and isinstance(inputs, dict) and isinstance(inputs.get('command'), str)
                            and 'apply_patch' in inputs['command']):
            targets = [(root/name).resolve() for name in (codex or module('goal_codex')).patch_paths(payload)]
            if (not desktop and targets and not payload.get('agent_id') and payload.get('permission_mode') != 'plan'
                    and (codex_native or current.get('review_transcript') or current.get('delegation') or current.get('routing_profile'))):
                if guidance := before_checkpoint_edit(root, current, targets):
                    return guidance
            for dest in targets:
                if dest == root/'.goal/goal.md' and store.current_approval(root/'.goal'):
                    return deny('This contract has already been stamped. Keep the approved version for the Gate.')
                if guard := managed_write(root, dict(tool_name='Write', tool_input={'file_path': str(dest)})):
                    return guard
                if payload.get('agent_id'):
                    members = [r for r in attempts(path) if r['agent_id'] == payload['agent_id']
                               and r['backend'] == backend and r['session'] == session and r['phase'] == 'prepared']
                    if len(members) != 1 or members[0].get('review'):
                        return deny('Only a registered worker may edit its assigned files.')
                    owned_write(root, members[0]['files'], str(dest))
        if (targets and ordinary_native and not desktop and not payload.get('agent_id')
                and payload.get('permission_mode') != 'plan'):
            with contextlib.suppress(*ERRORS):
                if guidance := before_reviewed_edit(root, path, current, targets):
                    return guidance
    if not desktop and event == 'PreToolUse' and current.get('active') and payload.get('agent_id') is None:
        if protected := misplaced_project_file(root, payload) or managed_write(root, payload):
            return protected
        if ordinary_native and (guidance := startup_redirect(root, path, current, payload)):
            return guidance
        if ordinary_native and (guidance := redirect_model_end(root, path, current, payload)):
            return guidance
        if backend == 'claude':
            with contextlib.suppress(*ERRORS):
                if guidance := ordinary_probe(root, path, current, payload):
                    return guidance
    normalized_action = None
    rewritten_from = None
    if backend == 'claude' and not desktop and event == 'PreToolUse' and current.get('active'):
        normalized_action = project_action(root, current, payload)
        if normalized_action:
            rewritten_from = payload['tool_input']['command']
            payload = dict(payload, tool_input=normalized_action['hookSpecificOutput']['updatedInput'])
        if guidance := mapped_shell_hint(root, current, payload):
            return guidance
    if (ordinary_native and not desktop and current.get('active') and not payload.get('agent_id')
            and event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure')):
        if handoff := delivery_turn(root, path, current, payload):
            return handoff
        if payload.get('permission_mode') != 'plan' and (event != 'PreToolUse' or targets):
            if refusal := native_edit(root,path,current,payload,targets):
                return refusal
        if event == 'PreToolUse':
            with contextlib.suppress(*ERRORS):
                ordinary_continuation(root, path, current, payload)
    observed_write = None
    if (backend == 'claude' and not desktop and current.get('active') and isinstance(payload.get('transcript_path'), str)
            and current.get('request') and not payload.get('agent_id')
            and event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure')):
        with contextlib.suppress(*ERRORS):
            observed_write = observe_process_event(root, path, current, payload, rewritten_from=rewritten_from)

    if (not desktop and event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure')
            and (current.get('active') or event != 'PreToolUse' and current.get('paused'))
            and not payload.get('agent_id')):
        try:
            evidence = codex.evidence_tool(root, payload) if codex_native else payload
            has_feedback = (root/'.goal/evidence/verification-feedback.json').is_file()
            if current.get('active') and current.get('method_scope') == 'goal':
                evidence = method_sources(root, path, backend, session, current['run'], evidence, initial=not has_feedback)
                if (backend == 'claude' and event == 'PostToolUse' and payload.get('tool_name') == 'Read'
                        and evidence is not payload and (observed := evidence.get('_source_observation'))
                        and current.get('review_transcript') == payload.get('transcript_path')
                        and history.preserves_source(current.get('request') or '')
                        and not (root/'.goal/goal.md').exists()
                        and not session_path(path/'turns', backend, session, 'followup').exists()):
                    initial = load(history.record_path(root, current['run'])).get('initial_files') or {}
                    match = initial.get(observed['path']) == observed['before']
                    suffix = module('goal_evidence').preserve(observed['path'], observed['before'])
                    return dict(hookSpecificOutput=dict(hookEventName=event, additionalContext=(
                        'Complete Read observed '+read_facts(observed)+'. SHA-256 is '+observed['before']+
                        ('. It matches the entry snapshot. ' if match else '. This only describes the version read. ')+
                        'For byte preservation compare that digest in the authorized check. Do not infer '
                        'an extra line from a trailing newline. No extra shell probe is needed.'+
                        (' For unchanged inputs only, use this exact AC suffix:\n'+suffix if suffix else ''))))
            starting_check = (event == 'PreToolUse' and evidence.get('tool_name') == 'Bash'
                              and 'goal_context.py' in str(evidence.get('tool_input')))
            verified = (has_feedback or starting_check) and module('goal_context').ordinary_tool_event(root, current, evidence)
            if verified:
                instruction = verified.get('instruction') if isinstance(verified, dict) else None
                decision = verified['decision'] if isinstance(verified, dict) else verified
                with locked(root):
                    if load(session_path(path, backend, session)) == current:
                        turns = safe(path/'turns')
                        turns.mkdir(mode=0o700, exist_ok=True)
                        save(session_path(turns, backend, session, 'verification'), dict(version=1, run=current['run'], decision=decision))
                        if instruction:
                            if returned is not None:
                                returned.append((root, current, evidence['tool_use_id'], verified))
                            return dict(hookSpecificOutput=dict(hookEventName='PostToolUse', additionalContext=instruction))
        except ERRORS:
            pass  # Optional decision evidence cannot deny a business tool or manufacture a missing return.
    if event == 'PreToolUse':
        try:
            worker = payload.get('agent_id') is not None
            name = payload.get('tool_name')
            dispatch = name in ('Agent', 'Task', 'spawn_agent', 'collaboration.spawn_agent') or (codex_native and name in codex.SPAWN)
            tool = payload.get('tool_input')
            message = tool.get('prompt', tool.get('message')) if dispatch and isinstance(tool, dict) else None
            ticket = HEADER.match(message) if isinstance(message, str) else None
            private = codex_native and dispatch and codex.private_spawn(name, tool)
            control = goal_control(root)
            if not current.get('active') or control and control['mode'] == 'paused':
                if ticket or private:
                    return deny('goal dispatch requires an active session; inspect the original ticket')
                return deny('host session ended; worker remains fenced') if worker else {}
            if not worker and (payload.get('tool_name') in ('Read', 'Grep', 'Glob', 'AskUserQuestion', 'TaskGet', 'TaskList')
                               or control_command(root, path, current, payload)):
                return normalized_action or {}
            limits(root)
            shell_result = owned_shell(root, path, current, payload)
            if shell_result:
                return shell_result
            if dispatch:
                require(isinstance(tool, dict), 'missing native agent input')
                require(ticket is not None or private, 'unregistered agent dispatch; prepare a host ticket'
                        + (' and use its exact task_name, fork_turns="none" and spawn_message'
                           if codex_native and name in codex.NAMED_SPAWN else ''))
                with locked(root):
                    require((goal_control(root) or {}).get('mode') != 'paused', 'goal paused; no dispatch')
                    require(load(session_path(path, backend, session)) == current, 'controller changed; retry from the current session')
                    if private:
                        # Named Codex calls may seal the message before hooks see it.
                        # Never select by "only pending review" or trust the envelope.
                        matches = [r['id']+':'+r['nonce'] for r in attempts(path)
                                   if r.get('codex_hooks') and r.get('review') and r['phase'] == 'prepared'
                                   and r['session'] == session and r['run'] == current['run']
                                   and codex.review_name(r['id']+':'+r['nonce']) == tool['task_name']]
                        require(len(matches) == 1, 'unregistered named reviewer; use the current ticket task_name')
                        record, row = get(path, matches[0])
                    else:
                        record, row = get(path, ticket[1])
                    require(row['backend'] == backend and row['session'] == session and row['run'] == current['run']
                            and row['phase'] == 'prepared', 'ticket/session scope mismatch')
                    if row.get('review'):
                        require(not worker and row['run'] == current['run'], 'only the bound controller dispatches a review')
                        if row.get('codex_hooks'):
                            fresh = (tool.get('fork_turns') == 'none' if name in codex.NAMED_SPAWN
                                     else not tool.get('fork_context') and tool.get('fork_turns', 'none') == 'none')
                            require(name in codex.SPAWN and fresh and (private or message == response(row)['spawn_message']),
                                    'use a fresh Codex reviewer with the exact spawn_message and no inherited context')
                        else:
                            require(tool.get('subagent_type') == REVIEW_ROLE
                                    and not any(tool.get(key) for key in ('resume', 'run_in_background', 'isolation')),
                                    'use the prepared independent reviewer role in a new foreground Agent call')
                            if ('process_basis' in row['review'] and row['call_id'] is None
                                    and module('goal_quality').process_basis(root, path, row) != row['review']['process_basis']):
                                _retire_unlaunched(path, record, row)
                                context = module('goal_context')
                                fresh = review_handoff(root, row['review'], row['id'], context,
                                                       error='The observed edits or checks changed after ticket preparation.')
                                return deny('Review evidence changed before dispatch. No reviewer launched. '
                                            'Use the current map and prepare a fresh ticket.\n'+fresh['next_command'])
                        try:
                            validate_review_inputs(root,row)
                            if row['call_id'] is None:
                                current_review_step(root,row)
                        except ERRORS:
                            _retire_unlaunched(path,record,row)
                            raise
                    else:
                        wave = crew.load(crew.Wave(root, row['wave']).path)
                        crew.policy_current(wave.get('policy'))
                        crew.current_dispatch(root,wave,row['task'])
                        if route := wave.get('execution_route'):
                            require((row.get('decision_id'), row.get('business_target'), row.get('unit_effect')) ==
                                    (route['decision_id'], route['target'], route['units'][row['task']]['effect_id']),
                                    'automatic worker lost its decision or job binding')
                    require(row['outcome'] == 'running' and not safe(Path(row['cancel_file'])).exists(),
                            'attempt cancellation requested')
                    require('files' not in tool or tool['files'] == row['files'], 'native owned scope differs from registered task')
                    call = identity(payload.get('tool_use_id'))
                    require(row['call_id'] in (None, call), 'ticket already bound to another native call')
                    reserved = '/root/'+tool['task_name'] if private else None
                    require(row['call_id'] is None or row.get('codex_reserved_task') == reserved,
                            'native task name changed')
                    require(not any(r['id'] != row['id'] and r['call_id'] == call and r['session'] == session for r in attempts(path)),
                            'native call already bound')
                    if row['call_id'] is None:
                        row['call_id'] = call
                        if reserved:
                            row['codex_reserved_task'] = reserved
                        save(record, row)
                        runtime(row, 'native-pre-tool')
                    if row.get('review') and not row.get('codex_hooks') and message != response(row)['prompt']:
                        updated = dict(tool, prompt=response(row)['prompt'])
                        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': updated}}
        except ERRORS as exc:
            reason = str(exc)
            if not payload.get('agent_id') and 'time-budget-exhausted' in reason:
                reason += '; read the current settlement/end actions with: ' + shlex.join([
                    sys.executable, '-I', str(Path(__file__).with_name('goal_context.py').resolve()), 'show', str(root)])
            return deny(reason)
        return normalized_action or {}
    if event in ('SessionEnd','Interrupt') and (current.get('reused_session') or payload.get('binding_id')):
        # Native ids survive a resume and can span archived runs. Without
        # evidence of the binding, keep the event but leave the new owner and
        # workers intact. Explicit pause/end still use the active controller.
        if not current.get('binding_id') or payload.get('binding_id') != current['binding_id']:
            with locked(root):
                directory = safe(path/'turns')
                directory.mkdir(mode=0o700,exist_ok=True)
                lifecycle(root, directory, dict(current, binding_id=None), payload)
            return {}
    if event in ('SubagentStart', 'SubagentStop', 'Stop', 'SessionEnd'):
        instruction = None
        if event == 'Stop' and ordinary_native and not desktop and current.get('active'):
            with contextlib.suppress(*ERRORS):
                instruction = ordinary_continuation(root, path, current, payload)
        with locked(root):
            if event == 'SessionEnd':
                # A concurrent explicit resume can rebind the same native session id.
                if load(session_path(path, backend, session)) != current:
                    return {}
                end_locked(path, current, goal_end=False)
            lifecycle(root, path, current, payload, decision=instruction and instruction['decision'])
        if instruction:
            return instruction
        if (event == 'Stop' and backend == 'claude' and not desktop and current.get('active')
                and (root/'.goal/evidence/verification-feedback.json').is_file()):
            with contextlib.suppress(*ERRORS):
                if (goal_control(root) or {}).get('mode') != 'paused':
                    ordinary_stop(root, path, current, payload)
        return {}
    if event == 'Interrupt':
        with locked(root):
            if load(session_path(path,backend,session)) != current:
                return {}
            for row in attempts(path):
                if row['session'] == session and row['backend'] == backend and row['run'] == current['run']:
                    _cancel(path, path / ('attempt-' + row['id'] + '.json'), row)
        return {}
    if event in ('PostToolUse', 'PostToolUseFailure'):
        if codex_native and event == 'PostToolUse' and not payload.get('agent_id'):
            handoffs = []
            for agent, phase, content in codex.wait_results(payload):
                matches = [r for r in attempts(path) if r['backend'] == backend and r['session'] == session
                           and r['run'] == current['run'] and agent in (r['agent_id'], r.get('codex_task_name'))]
                if len(matches) != 1:
                    continue
                row = matches[0]
                if row['phase'] != 'prepared':
                    continue
                if row['agent_id'] is None:
                    # A named worker may terminate before its first tool. Record the
                    # terminal, but the missing ready receipt still prevents review.
                    row = attach(root, row['id']+':'+row['nonce'], {'task_name': agent})
                receipt = dict(agentId=row['agent_id'], status=phase, content=content)
                if agent != row['agent_id']:
                    receipt['task_name'] = agent
                reconcile(root, receipt, session, backend, native_wait=True)
                if phase in ('failed', 'errored') and row.get('review') and not row.get('ready'):
                    records = attempts(path)
                    settled = next((r for r in records if r['id'] == row['id']), None)
                    if settled and (hint := failed_review_hint(settled, records)):
                        handoffs.append(hint)
                if phase == 'completed' and (row.get('review') or {}).get('structured'):
                    try:
                        result = capture_review(root, row['id']+':'+row['nonce'], receipt)
                    except ERRORS as exc:
                        result = review_handoff(root, row['review'], row['id'], module('goal_context'), error=str(exc))
                    handoffs.append('CONTEXT: REVIEW '+json.dumps(result, ensure_ascii=False))
            if handoffs:
                return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': '\n'.join(handoffs)}}
            if payload.get('tool_name') in codex.NAMED_WAIT:
                notice = codex.body(payload.get('tool_response'))
                if isinstance(notice, dict) and notice.get('timed_out') is False and any(
                        r['run'] == current['run'] and r['session'] == session and r.get('codex_task_name')
                        and r['phase'] == 'prepared' for r in attempts(path)):
                    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext':
                            'Call collaboration.list_agents now to collect the registered worker’s actual terminal status and result.'}}
        if (event == 'PostToolUse' and backend == 'claude' and not desktop and current.get('active')
                and not payload.get('agent_id')):
            handoff = None
            with contextlib.suppress(*ERRORS):
                handoff = ordinary_handoff(root, current, payload, observed_write)
            if current.get('policy_tool'):
                with contextlib.suppress(*ERRORS, sqlite3.Error):
                    if policy := ordinary_policy_return(root, current, payload):
                        if handoff:
                            handoff['hookSpecificOutput']['additionalContext'] = (
                                policy+'\n'+handoff['hookSpecificOutput']['additionalContext'])
                        else:
                            return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': policy}}
            if handoff:
                return handoff
        rows = [r for r in attempts(path) if r['call_id'] == payload.get('tool_use_id') and r['session'] == session
                and r['backend'] == backend and r['call_id'] is not None]
        if not rows:
            return {}
        require(len(rows) == 1, 'ambiguous native call')
        row = rows[0]
        ticket = row['id'] + ':' + row['nonce']
        if event == 'PostToolUseFailure':
            digest = store._hash(store._encode({k: payload.get(k) for k in ('tool_use_id', 'is_interrupt')}))
            with locked(root):
                target, row = get(path, ticket)
                if payload.get('is_interrupt') is True:
                    _cancel(path, target, row)
                else:
                    _terminal(root, path, target, row, 'failed', 1, digest)
            return {}
        receipt = payload.get('tool_response')
        if codex_native and payload.get('tool_name') in codex.SPAWN:
            ack = codex.body(receipt)
            if row.get('codex_reserved_task') and not (isinstance(ack, dict) and ack.get('error')):
                require(isinstance(ack, dict) and ack.get('task_name') == row['codex_reserved_task'],
                        'native task name does not match the reserved reviewer')
            if isinstance(ack, dict) and isinstance(ack.get('agent_id'), str) and not row.get('codex_reserved_task'):
                if row['phase'] == 'prepared':
                    attach(root, ticket, {'agentId': ack['agent_id']})
                return {}
            if isinstance(ack, dict) and isinstance(ack.get('task_name'), str):
                # Named collaboration acknowledges the task path; child tool
                # hooks carry a distinct UUID and bind it via the exact ready command.
                name = native_identity({'task_name': ack['task_name']})
                with locked(root):
                    target, live = get(path, ticket)
                    require(live.get('codex_task_name') in (None, name), 'native task name changed')
                    require(not any(r['id'] != live['id'] and r['session'] == session
                                    and r.get('codex_task_name') == name for r in attempts(path)), 'native task name reused')
                    live['codex_task_name'] = name
                    save(target, live)
                if row.get('review') and not payload.get('transcript_path'):
                    message = ('Deliver the exact registered assignment to '+name+
                               ' using collaboration.send_message, then wait and call list_agents.\n'+response(row)['spawn_message'])
                    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': message}}
                return {}
            if isinstance(ack, dict) and ack.get('error'):
                with locked(root):
                    record, live = get(path, ticket)
                    _terminal(root, path, record, live, 'failed', 1, store._hash(store._encode(ack)))
                return {}
        if isinstance(receipt, dict) and ('agentId' in receipt or 'task_name' in receipt):
            if row['phase'] == 'prepared':
                attach(root, ticket, receipt)
            reconcile(root, receipt, session, backend)
            if (row.get('review') or {}).get('structured') and payload.get('tool_name') in ('Agent', 'Task') \
                    and not payload.get('agent_id') and receipt.get('status') == 'completed':
                try:
                    handoff = capture_review(root, ticket, receipt)
                    message = 'CONTEXT: REVIEW '+json.dumps(handoff, ensure_ascii=False)
                except ERRORS as exc:
                    if (row.get('review') or {}).get('review_phrases'):
                        retry = module('goal_delivery').review_retry(root, row, str(exc))
                        message = 'CONTEXT: REVIEW '+json.dumps(retry, ensure_ascii=False)
                    else:
                        retry = review_handoff(root, row['review'], row['id'], module('goal_context'), error=str(exc))
                        message = 'CONTEXT: REVIEW '+json.dumps(retry, ensure_ascii=False)
                return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': message}}
        return {}
    return {}


def policy_registered(root):
    try:
        return (Path.home()/'.goal-loop/rsi/bindings'/(store._hash(str(root).encode())+'.json')).is_file()
    except OSError:
        return False


def ordinary_policy_return(root, current, payload):
    claim = current['policy_tool']
    carrier = claim['carrier']
    if (payload.get('agent_id') is not None or payload.get('tool_use_id') != carrier['tool_use_id']
            or payload.get('tool_name') != carrier['tool_name'] or payload.get('transcript_path') != claim['transcript']
            or store._hash(store._encode(payload.get('tool_input'))) != claim['input_sha256']):
        return None
    tool = payload['tool_input']
    target = tool.get('path', '.') if carrier['tool_name'] in ('Glob', 'Grep') else tool['file_path']
    if str((root/target).resolve()) != carrier['file']:
        return None
    with locked(root) as (_, receipts), crew.read_ledger(root) as (state, _):
        bound = load(session_path(receipts, 'claude', current['session']))
        runner = budget.runner_data((state/'runner.json').read_bytes())
        if (not bound.get('active') or bound.get('policy_tool') != claim or bound['run'] != current['run']
                or runner['run'] != bound['run'] or (goal_control(root) or {}).get('mode') == 'paused'):
            return None
        cap, expired = budget.gate_limit(state, settlement=False)
        if expired:
            return None
        # read_ledger has already verified the chain and holds its shared lock.
        ledger = json.loads((state/'store/commits/current').read_bytes())['head']
        live = dict(bound, deadline_epoch=runner['deadline'], deadline_monotonic=cap, scope='host-prompt-entry')
        adapter = module('goal_policy_host')
        frame = adapter.bind_tool(live, ledger, claim['origin'], carrier,
                                  local_deadline=budget.earliest(cap, time.monotonic()+.05))
        return adapter.read_policy_text(frame) if frame else None


def rsi_frame(host, view):
    """The optional pin cannot require recovery of the business ledger."""
    if host.get('method_scope') == 'goal' or 'binding' not in view:
        return None
    root = Path(host['project'])
    if not policy_registered(root):
        return None
    deadline = budget.earliest(time.monotonic()+.05, host['deadline_monotonic'])
    try:
        _, path = folder(root)
        prompt = session_path(path, host['backend'], host['session'], 'prompt')
        if not prompt.exists():
            return None
        # Prompt receipts are published atomically. A concurrent clear or
        # missing receipt leaves this optional policy unbound.
        origin = load(prompt)['origin']
        adapter = module('goal_policy_host')
        # Keep the spelling actually passed to Python. macOS commonly
        # gives the same plugin root through /tmp and /private/tmp.
        argv = [sys.executable, '-I', *sys.argv]
        return adapter.bind_entry(host, view, origin, argv, local_deadline=deadline)
    except (ValueError, OSError, KeyError, TypeError, store.StoreError, sqlite3.Error):
        # Some hosts merge stderr into the same tool result as stdout.
        # Falling back leaves the original result parseable and unqualified.
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('begin')
    p.add_argument('project'); p.add_argument('backend'); p.add_argument('session')
    p.add_argument('seconds', nargs='?', type=float, help='optional explicit goal time limit')
    p.add_argument('--origin', type=Path)
    p.add_argument('--request-stdin', action='store_true', help='capture the verbatim original user request from stdin')
    p.add_argument('--context', action='store_true', help='return the current action map with the bound host entry')
    p.add_argument('--auto', action='store_true', help='context: only with existing automatic approval authorization')
    p = commands.add_parser('enter')
    p.add_argument('project'); p.add_argument('seconds', nargs='?', type=float, help='optional time limit for first entry')
    p.add_argument('--backend'); p.add_argument('--session')
    p.add_argument('--brief', action='store_true', help='context: show the authoring task for a fresh ordinary goal')
    p.add_argument('--request-stdin', action='store_true', help='capture the verbatim original user request from stdin')
    p.add_argument('--context', action='store_true', help='return the current action map with the bound host entry')
    p.add_argument('--auto', action='store_true', help='context: only with existing automatic approval authorization')
    p = commands.add_parser('prepare')
    p.add_argument('project'); p.add_argument('wave'); p.add_argument('task'); p.add_argument('--session'); p.add_argument('--call-id')
    p = commands.add_parser('prepare-review')
    p.add_argument('project'); p.add_argument('revision'); p.add_argument('--auto', action='store_true')
    p = commands.add_parser('end', help='release this controller without resetting budget or granting completion')
    p.add_argument('project'); p.add_argument('--session'); p.add_argument('--backend')
    for name in ('attach', 'ready', 'cancel', 'validate', 'adopt'):
        p = commands.add_parser(name); p.add_argument('project'); p.add_argument('ticket')
        if name == 'attach': p.add_argument('receipt', type=Path)
    p = commands.add_parser('reconcile')
    p.add_argument('project'); p.add_argument('receipt', type=Path); p.add_argument('--session'); p.add_argument('--backend')
    p = commands.add_parser('hook')
    p.add_argument('--backend', choices=('claude', 'codex'), required=True); p.add_argument('--project')
    p.add_argument('--plugin-entry', action='store_true', help='observe only explicitly bound Codex plugin sessions')
    args = parser.parse_args()
    if args.command == 'hook' and args.plugin_entry and (args.backend != 'codex' or args.project is not None):
        parser.error('--plugin-entry uses the project reported by native Codex')
    if args.command in ('begin', 'enter') and args.auto and not args.context:
        parser.error('--auto requires --context')
    if args.command == 'enter' and args.brief and not args.context:
        parser.error('--brief requires --context')
    returned = []
    if args.command == 'hook':
        payload = json.load(sys.stdin)
        try:
            result = hook(payload, args.backend, args.project, plugin_entry=args.plugin_entry, returned=returned)
        except ERRORS as exc:
            if isinstance(payload, dict) and payload.get('hook_event_name') == 'PreToolUse':
                result = deny(str(exc))
            else:
                raise
    elif args.command == 'enter':
        result = enter(args.project, args.seconds, args.backend, args.session,
                       request_stdin(args.seconds) if args.request_stdin else None)
    elif args.command == 'begin':
        observed = (json.loads(args.origin.read_bytes()) if args.origin else
                    capture(args.backend, args.session, 'tool') if args.request_stdin else None)
        result = begin(args.project, args.backend, args.session, args.seconds,
                       observed, request_stdin(args.seconds) if args.request_stdin else None, reuse=args.context)
    elif args.command == 'prepare':
        result = prepare(args.project, args.wave, args.task, args.session, args.call_id)
    elif args.command == 'prepare-review':
        result = prepare_review(args.project, args.revision, args.auto)
        # Keep the existing --auto command recognized by scoped host permissions.
        if (args.auto and args.revision.startswith('v2-') and result.get('role') == REVIEW_ROLE
                and 'state' not in result and (Path(args.project)/'.goal/evidence/host/desktop-delivery.json').is_file()):
            delivery = module('goal_delivery')
            current = delivery.current(Path(args.project).resolve())
            invitation = delivery.review_request(current) if current else {}
            if invitation and invitation is not current.get('stop'):
                result = dict(role=result['role'], header=result['header'])
    elif args.command == 'end':
        result = end(args.project, args.session, args.backend)
    elif args.command == 'attach':
        result = attach(args.project, args.ticket, json.loads(args.receipt.read_bytes()))
    elif args.command == 'reconcile':
        result = reconcile(args.project, json.loads(args.receipt.read_bytes()), args.session, args.backend)
    else:
        result = globals()[args.command](args.project, args.ticket)
    if getattr(args, 'context', False):
        context = module('goal_context')
        try:
            view = context.show(args.project, args.auto)
        except context.store.StoreError as exc:
            raise ValueError(str(exc)) from exc
        result = dict(host=result, context=context.entry_view(view) if getattr(args, 'brief', False) else view)
        frame = rsi_frame(result['host'], view)
        if frame is not None:
            result['_rsi'] = frame
    print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
    for reply in returned:
        with contextlib.suppress(*ERRORS):
            module('goal_context').context_returned(*reply)


if __name__ == '__main__':
    try:
        main()
    except ERRORS as exc:
        print('GOAL_HOST: ERROR %s' % exc, file=sys.stderr)
        sys.exit(4)
