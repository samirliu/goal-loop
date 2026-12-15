"""Goal-local evidence for improving repeated decisions during real repair work.

The input population is supplied by an original check or an independent review.
Policies advise native reads and edits. They never execute tools, write products or grade them.
"""

from base64 import b64decode, b64encode
from hashlib import sha256
import json
from pathlib import Path
import re
import stat


def stamp(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()


def version(data):
    return sha256(data).hexdigest()


def guidance(root, event):
    """Never replay version-specific advice from another schema or source."""
    work = event.get('method_work')
    if work is not None:
        if work.get('schema_version') != 2:
            return None
        if selected := work.get('selected'):
            current = file_bytes(root, selected['path'])
            if (current is None or version(current) != selected['version']
                    or work.get('binding') != stamp(selected)):
                return None
    return event.get('guidance')


def sample(event):
    observation = event.get('observation')
    if not isinstance(observation, dict):
        return {}, []
    visual = event.get('visual')
    if visual:
        if visual.get('conflicts') or visual['verdict'] == 'UNVERIFIABLE':
            return {}, []
        views = visual['views']
        return {
            visual['criterion']: dict(
                all=sorted(views),
                failed=sorted(k for k, v in views.items() if v['verdict'] == 'FAIL'),
            )
        }, []
    return observation.get('cases', {}), observation.get('passed', [])


def file_bytes(root, relative):
    path = root / relative
    try:
        resolved = path.resolve()
        if (
            not resolved.is_relative_to(root)
            or resolved.is_relative_to(root / '.goal')
            or resolved != path
        ):
            return None
        info = path.stat()
        # The diagnostic recorder may decline large or binary evidence. Business IO is unaffected.
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
            return None
        with path.open('rb') as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024 or b'\0' in data:
            return None
        data.decode()
        return data
    except (OSError, RuntimeError, UnicodeError):
        return None


def returned_text(response):
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        file = response.get('file')
        if isinstance(file, dict):
            return file.get('content')
        return response.get('content')
    return None


def unit_in_line(unit, line):
    return re.search(r'(?<![\w.-])' + re.escape(unit) + r'(?![\w.-])', line)


def initial_read(root, payload):
    """A content-free receipt for a complete native return before the first check."""
    inputs = payload.get('tool_input') or {}
    target = inputs.get('file_path')
    call = payload.get('tool_use_id')
    if not isinstance(target, str) or not isinstance(call, str) or not call or payload.get('is_error'):
        return None
    path = (root / target).absolute()
    if not path.is_relative_to(root) or path.is_relative_to(root / '.goal'):
        return None
    relative = path.relative_to(root).as_posix()
    raw = file_bytes(root, relative)
    text = returned_text(payload.get('tool_response'))
    if raw is None or not isinstance(text, str) or not text:
        return None
    lines = raw.decode().splitlines()
    if inputs.get('offset', 1) not in (0, 1) or text.splitlines() != lines:
        return None
    return dict(read=call, path=relative, before=version(raw), cost=len(lines), size=len(raw),
                lf=raw.count(b'\n'), crlf=raw.count(b'\r\n'), final_newline=raw.endswith((b'\n', b'\r')))


def line_signatures(lines):
    return b''.join(sha256(line.encode()).digest() for line in lines)


def initial_display(payload):
    """Record line digests from a bounded native return. No content or physical IO claim."""
    text, call = payload.get('tool_response'), payload.get('tool_use_id')
    if not isinstance(text, str) or len(text) > 128 * 1024 or not isinstance(call, str) or not call:
        return None
    lines = text.splitlines()
    if not 2 <= len(lines) <= 512:
        return None
    plain = [re.sub(r'^ *[1-9][0-9]{0,8}\t', '', line) for line in lines]
    variants = [lines] if plain == lines else [lines, plain]
    return dict(read=call, displays=[b64encode(line_signatures(v)).decode() for v in variants])


def displayed_at(receipt, signature):
    # Match only a complete file on whole-line boundaries. An ambiguous repeated
    # block has no unique locator in this return.
    offsets = set()
    for block in receipt.get('displays', ()):
        raw = b64decode(block)
        start = raw.find(signature)
        if start >= 0 and start % 32 == 0:
            if raw.find(signature, start + 32) >= 0:
                return None
            offsets.add(start // 32 + 1)
    return offsets.pop() if len(offsets) == 1 else None


def bind_initial_reads(root, work, calls, citations, receipts):
    """Resolve only newly cited sources, from a path-bound read or a full display match."""
    if not receipts:
        return
    fresh = {s['path'] for s in calls.values() if s['kind'] == 'Read'}
    paths = {name for name, _ in citations} - fresh - set(work['files'])
    if not any(r.get('displays') for r in receipts):
        paths.intersection_update(r['path'] for r in receipts if 'path' in r)
    if len(paths) > 16:
        return
    for path in sorted(paths):
        if Path(path).is_absolute() or '..' in Path(path).parts:
            continue
        data = file_bytes(root, path)
        if data is None:
            continue
        lines = data.decode().splitlines()
        current = version(data)
        signature = line_signatures(lines) if 2 <= len(lines) <= 512 else None
        # The most recent exact return witnesses availability. It does not identify
        # which of several identical displays caused the model's business decision.
        for item in reversed(receipts):
            if item.get('path') == path and item['before'] == current:
                receipt = item
            elif signature and (offset := displayed_at(item, signature)) is not None:
                receipt = dict(read=f"{item['read']}#{offset}", native_call=item['read'],
                               display=version(signature), display_start=offset, cost=len(lines))
            else:
                continue
            captured = dict(receipt, kind='Read', path=path, before=current, ok=True, sequence=-1, offset=1,
                            facts=read_facts(work['open'], lines, 1), before_check=True)
            work.setdefault('initial_reads', {})[receipt['read']] = captured
            break


def read_facts(units, lines, begin):
    facts = {}
    for unit in units:
        matches = [(i, line.strip()) for i, line in enumerate(lines, begin)
                   if unit_in_line(unit, line)]
        if matches and all(line != unit for _, line in matches):
            facts[unit] = dict(line=matches[0][0], options=[
                dict(line=number, hash=version(line.encode())) for number, line in matches])
    return facts


def pattern_lines(text, population):
    """Index only unambiguous case-bearing rows, with no product text in the ledger."""
    if len(population) > 128 or len(text) > 131072 or text.count('\n') > 2048:
        return {}
    pattern = re.compile(r'(?<![\w.-])(?:' + '|'.join(map(re.escape, population)) + r')(?![\w.-])')
    index = {}
    for n, line in enumerate(text.splitlines(keepends=True)):
        matches = list(pattern.finditer(line))
        if len(matches) == 1:
            match = matches[0]
            index[n] = (match[0], stamp([line[:match.start()], line[match.end():]]))
    return index


def edit_pattern(work, before, after):
    left, right = before.splitlines(keepends=True), after.splitlines(keepends=True)
    if len(left) != len(right) or not work['population']:
        return
    old = pattern_lines(before, work['population'])
    new = pattern_lines(after, work['population'])
    changes = {}
    for n, (a, b) in enumerate(zip(left, right)):
        if a == b:
            continue
        if n not in old or n not in new or old[n][0] != new[n][0]:
            return
        unit = old[n][0]
        if unit in changes or unit not in work['open']:
            return
        changes[unit] = (old[n][1], new[n][1])
    if len(set(changes.values())) == 1:
        source, target = next(iter(changes.values()))
        return dict(source=source, target=target, units=sorted(changes))


def settle_edits(root, work, state, fixed, prior, event):
    decision, checked = prior['id'], event['id']
    selected = work.get('selected')
    if selected and selected['step'] != 'batch-edit' or not selected and state.get('active'):
        return
    writes = [(key, step) for key, step in work.get('calls', {}).items() if step['kind'] != 'Read']
    if len(writes) != 1 or work.get('opaque_operation'):
        return
    call, write = writes[0]
    pattern = write.get('edit_pattern')
    if (not write.get('ok') or not pattern or write.get('consumes') or pattern['units'] != sorted(fixed)
            or not selected and len(fixed) != 1):
        return
    path = write['path']
    if 'files' in prior or 'files' in event:
        # A separate edit to a different output cannot be credited to this call.
        before, after = prior.get('files'), event.get('files')
        if not isinstance(before, dict) or not isinstance(after, dict):
            return
        if (not before.get(path) or not after.get(path) or before[path][-1] != write['before']
                or after[path][-1] != write['after'] or dict(before, **{path: after[path]}) != after):
            return
    data = file_bytes(root, path)
    if data is None or version(data) != write['after']:
        return
    pattern_id = stamp([prior.get('run'),prior.get('contract'),work['criterion'],path,
                        'batch-edit',pattern['source'],pattern['target']])
    closed = state.get('closed', [])
    if pattern_id in closed:
        return
    if not selected:
        return dict(batch=dict(id=pattern_id, pattern=pattern_id, path=path, version=write['after'],
                               source=pattern['source'], adopted=False, trigger=decision,
                               parent='default', depth=1, baseline=1), proven=0, closed=closed)
    if (pattern_id != selected.get('pattern', selected['id']) or selected['version'] != write['before']
            or len(fixed) < 2 or not fixed.issubset(selected['remaining'])):
        return
    reused = work['mode'] == 'reuse'
    # Price against the proven parent width, not the original one-row edit.
    width = selected['baseline']
    gain = (len(fixed) - 1) // width
    observed = dict(write=call, units=sorted(fixed), target=path, product=write['after'],
                    method=selected['id'], checked=checked, decision=decision)
    depth = selected['depth'] if reused and gain else selected['depth'] - 1
    work['result'] = dict(status=('reused' if reused else 'adopted') if gain else 'no-gain',
                          depth=depth, decision=checked, gain=gain, observed=observed)
    if not gain:
        return batch_fallback(selected, state, write['after'])
    # Retain only the method and the two distinct observed checkpoints.
    batch = {k:v for k,v in selected.items() if k not in ('remaining', 'metric', 'step')}
    batch.update(adopted=True, version=write['after'], pattern=pattern_id,
                 capacity=max(len(fixed), selected.get('capacity', 0)))
    if reused:
        batch.update(proof=checked)
    return dict(batch=batch, proven=depth, closed=closed)


def batch_fallback(selected, state, version=None):
    closed = [*state.get('closed', []), selected['id']]
    parent = selected.get('fallback')
    if not parent:
        return dict(closed=closed, proven=0)
    # A regression must be repaired and checked before recommending another batch.
    result = dict(closed=closed, proven=parent['depth'])
    if version:
        result['batch'] = dict(parent, version=version)
    else:
        result['recheck_parent'] = parent
    return result


def advise_edits(root, work, batch):
    data = file_bytes(root, batch['path'])
    if data is None or version(data) != batch['version'] or batch['path'] not in work['files']:
        return
    rows = list(pattern_lines(data.decode(), work['population']).values())
    remaining = [unit for unit in work['open'] if (unit, batch['source']) in rows
                 and sum(u == unit for u, _ in rows) == 1]
    # Grow only after a second independent return confirms the parent. Require
    # space for both the new trial and its reuse. Never combine checkpoints.
    capacity = batch.get('capacity', 1)
    if batch.get('proof') and batch['depth'] == 1 and len(remaining) >= 2 * (capacity + 1):
        child = stamp([batch['id'], 'wider', capacity])
        if child not in work['state'].get('closed', []):
            batch = dict(batch, id=child, parent=batch['id'], depth=2, baseline=capacity,
                         fallback=batch, adopted=False, trigger=batch['proof'])
            del batch['proof']
    minimum = batch['baseline'] + 1
    eligible = len(remaining) >= minimum * (1 if batch['adopted'] else 2)
    if not batch['adopted']:
        work['opportunity'] = dict(metric='write-calls', parent=batch['trigger'], remaining=remaining,
                                   gain=1, setup=0, rollback=1, eligible=eligible)
    if eligible:
        work['mode'] = 'reuse' if batch['adopted'] else 'trial'
        work['selected'] = dict(batch, step='batch-edit', metric='write-calls', remaining=remaining)
        return (f'The same row change may apply in {batch["path"]} to {", ".join(remaining[:16])}. '
                f'If at least {minimum} require the same fix within the NEXT authorized handoff, use a single '
                'multi-line Edit for those rows with both old and new blocks. Preserve every required '
                'checkpoint and original check.')


def observe_tool(root, event, payload, relative):
    work = event.get('method_work')
    name, call = payload.get('tool_name'), payload.get('tool_use_id')
    if (
        not work or work.get('schema_version') != 2
        or not isinstance(call, str)
        or not relative
        or relative == '.goal' or relative.startswith('.goal/')
    ):
        return False
    if name not in ('Read', 'Write', 'Edit'):
        if (payload['hook_event_name'] == 'PreToolUse' and not work.get('opaque_operation')
                and (work.get('selected') or {}).get('step') in ('reuse-return', 'batch-edit')):
            work['opaque_operation'] = call
            return True
        return False
    inputs = payload.get('tool_input') or {}
    calls = work.setdefault('calls', {})
    start = payload['hook_event_name'] == 'PreToolUse'
    key = stamp([inputs, payload.get('session_id'), payload.get('transcript_path')])
    step = calls.get(call)
    if start:
        if step is not None:
            return False
        step = calls[call] = dict(
            kind=name, path=relative, request=key, sequence=len(calls)
        )
        if name in ('Edit','Write') and payload.get('enclosed_verification') == event.get('run') and event.get('run'):
            step['enclosed_verification'] = event['run']
        raw = file_bytes(root, relative)
        if raw is None and name == 'Write' and not (root / relative).exists():
            raw = b''
        if raw is None:
            return True
        step['before'] = version(raw)
        if name == 'Read':
            return True
        if relative not in work['files']:
            return True
        content = raw.decode()
        if name == 'Write':
            after = inputs.get('content')
        else:
            old, new = inputs.get('old_string'), inputs.get('new_string')
            if (
                not isinstance(old, str)
                or not old
                or old not in content
                or not isinstance(new, str)
            ):
                return True
            after = content.replace(old, new, -1 if inputs.get('replace_all') else 1)
        if not isinstance(after, str) or after == content:
            return True
        new_lines = set(after.splitlines()) - set(content.splitlines())
        added = {version(line.strip().encode()) for line in new_lines}
        added -= {version(line.strip().encode()) for line in content.splitlines()}
        # A derived decision can carry a precise source locator instead of quoting its input.
        # Bind one new locator to one open unit on the same output line.
        citations = {}
        for line in new_lines:
            refs = list(re.finditer(r'\[([^\[\]\n]+):([1-9][0-9]{0,8})\]', line))
            if len(refs) != 1 or refs[0][0] in content:
                continue
            ref = refs[0]
            decision = line[:ref.start()] + line[ref.end():]
            units = [u for u in work['population'] if unit_in_line(u, decision)]
            if len(units) == 1 and units[0] in work['open']:
                citations.setdefault((ref[1], units[0]), set()).add(int(ref[2]))
        step.update(after=version(after.encode()), consumes=[], inserted=[])
        if (work.get('selected') or {}).get('step') in (None, 'batch-edit') and len(work['population']) >= 5:
            if pattern := edit_pattern(work, content, after):
                step['edit_pattern'] = pattern
        # The model can inspect its inputs before the as-received check. Only import
        # a returned version when the new output actually cites it.
        if work.get('accept_initial_reads') and not work.get('selected'):
            bind_initial_reads(root, work, calls, citations, payload.get('_initial_method_reads', ()))
        selected = work.get('selected') or {}
        if selected.get('step') == 'reuse-return':
            unit = selected['unit']
            lines = citations.get((selected['path'], unit), set())
            if len(lines) == 1 and lines <= {o['line'] for o in selected['index'][unit]['options']}:
                step['returned_citation'] = dict(unit=unit, line=next(iter(lines)))
        matched_hashes = set()
        for source, read in {**work.get('initial_reads', {}), **calls}.items():
            if not read.get('ok') or read['kind'] != 'Read' or read['path'] == relative:
                continue
            for unit, fact in read.get('facts', {}).items():
                cited = citations.get((read['path'], unit), set())
                copied = {opt['hash'] for opt in fact['options'] if opt['hash'] in added}
                lines = [opt['line'] for opt in fact['options'] if opt['line'] in cited]
                if copied or lines:
                    step['consumes'].append([source, unit])
                    matched_hashes.update(copied)
                if lines:
                    step.setdefault('citations', {}).setdefault(source, {})[unit] = lines
        step['inserted'] = sorted(matched_hashes)
        return True
    if not step or step['request'] != key or 'ok' in step:
        return False
    step['ok'] = False
    response = payload.get('tool_response')
    if (
        payload['hook_event_name'] != 'PostToolUse'
        or payload.get('is_error')
        or isinstance(response, dict)
        and (response.get('is_error') or response.get('success') is False)
    ):
        return True
    raw = file_bytes(root, relative)
    if raw is None:
        return True
    if name != 'Read':
        step['ok'] = version(raw) == step.get('after')
        return True
    text = returned_text(response)
    if not isinstance(text, str) or version(raw) != step.get('before'):
        return True
    lines = raw.decode().splitlines()
    offset, limit = inputs.get('offset', 1), inputs.get('limit', len(lines))
    if type(offset) != int or type(limit) != int or offset < 0 or limit < 1:
        return True
    begin = max(0, offset - 1)
    visible = text.splitlines()
    numbered = [re.sub(r'^\s*\d+[\t→](?:\t)?', '', line) for line in visible]
    actual = lines[begin : begin + limit]
    if visible != actual and numbered != actual:
        return True
    step.update(
        ok=True, cost=len(actual), offset=begin + 1, full=actual == lines, facts={}
    )
    step['facts'] = read_facts(work['open'], actual, begin + 1)
    return True


def use(root, work, unit):
    calls = work.get('calls', {})
    reads = sorted(
        (step for step in calls.values() if step['kind'] == 'Read'),
        key=lambda step: step.get('sequence', 0),
    )
    if any('sequence' not in step for step in reads):
        return None
    if any(not step.get('ok') for step in calls.values()):
        return None
    writes = [(call, step) for call, step in calls.items() if step['kind'] != 'Read']
    if len(writes) != 1:
        return None
    write_call, write = writes[0]
    selected = work.get('selected') or {}
    if selected.get('step') == 'reuse-return':
        if unit != selected['unit'] or work.get('opaque_operation'):
            return None
        receipt = selected['receipt']
        path = selected['path']
        reference = write.get('returned_citation', {})
        facts = selected['index'][unit]['options']
        if reference.get('unit') != unit or reference.get('line') not in {o['line'] for o in facts}:
            return None
        target, origin = file_bytes(root, write['path']), file_bytes(root, path)
        if (target is None or version(target) != write.get('after')
                or origin is None or version(origin) != selected['version']
                or work.get('presented_source_lines') != len(facts)):
            return None
        return dict(unit=unit, source=path, version=selected['version'], target=write['path'],
                    product=write['after'], read=receipt['read'], read_decision=receipt['decision'],
                    write=write_call, source_evidence='prior-return-citation', cited_line=reference['line'],
                    fresh_reads=sum(s['path'] == path for s in reads),
                    fresh_read_lines=sum(s['cost'] for s in reads if s['path'] == path),
                    cost=work.get('presented_source_lines', 0) + sum(s['cost'] for s in reads if s['path'] == path))
    sources = [call for call, key in write.get('consumes', []) if key == unit]
    if len(sources) != 1:
        return None
    source_call = sources[0]
    source = calls.get(source_call) or work['initial_reads'][source_call]
    target, origin = file_bytes(root, write['path']), file_bytes(root, source['path'])
    if (
        target is None
        or version(target) != write['after']
        or origin is None
        or version(origin) != source['before']
    ):
        return None
    options = source['facts'][unit]['options']
    cited = write.get('citations', {}).get(source_call, {}).get(unit, [])
    ranks = [i for i, opt in enumerate(options) if opt['hash'] in write['inserted'] or opt['line'] in cited]
    if len(ranks) != 1:
        return None
    return dict(
        rank=ranks[0], cited_line=options[ranks[0]]['line'],
        complete=bool(source.get('full') or source.get('before_check')),
        source_evidence='citation' if options[ranks[0]]['line'] in cited else 'copied-line',
        option_count=len(options),
        unit=unit,
        read=source_call,
        write=write_call,
        product=write['after'],
        target=write['path'],
        source=source['path'],
        version=source['before'],
        facts=source['facts'],
        source_cost=source['cost'],
        cost=sum(s['cost'] for s in reads) + (source['cost'] if source.get('before_check') else 0),
        first=bool(source.get('before_check') or reads and reads[0] is source),
        before_check=bool(source.get('before_check')),
        availability='displayed-content' if 'display' in source else 'file-read',
        offset=source['offset'],
    )


def _settle(root, prior, event, suite, passed):
    work = prior['method_work']
    selected = work.get('selected')
    state = dict(work.get('state') or {})
    key = work['criterion']
    suites, _ = sample(event)
    guards = work.get('guards', {})
    if (
        not suite
        or suite['all'] != work['population']
        or any(
            k not in suites or suites[k]['all'] != prior_suite['all']
            for k, prior_suite in guards.items()
        )
    ):
        if selected:
            work['result'] = dict(status='unknown')
        return {}
    attempted = set(state.get('attempted', []))
    for call in work.get('calls', {}).values():
        if call['kind'] != 'Read' and call.get('ok'):
            attempted.update(unit for _, unit in call.get('consumes', []))
    state['attempted'] = sorted(attempted)
    old, now = set(work['open']), set(suite['failed'])
    lost_guard = any(
        set(suites[k]['failed']) - set(before['failed']) for k, before in guards.items()
    )
    if now - old or lost_guard or not set(work['passed']).issubset(passed):
        if selected:
            work['result'] = dict(
                status='reverted',
                decision=event['id'],
                affected=work['files'],
                depth=(selected.get('fallback') or {}).get('depth', 0),
            )
            if selected['step'] == 'batch-edit':
                recovery = batch_fallback(selected, state)
                if 'recheck_parent' in recovery:
                    recovery['required_passes'] = work['passed']
                    recovery['required_open'] = sorted(old)
                    recovery['required_guards'] = guards
                return recovery
            parent = selected.get('fallback')
            return dict(
                active=parent,
                proven=(parent or {}).get('depth', 0),
                closed=[*state.get('closed', []), selected['id']],
            )
        return {}
    if parent := state.get('recheck_parent'):
        # Do not turn a recovery into a trial. A fresh original check must restore
        # every previously green guard and case before reusing the proven parent.
        if (not set(state.get('required_passes', ())).issubset(passed)
                or not now.issubset(state.get('required_open', old))
                or any(set(suites[k]['failed']) - set(before['failed'])
                       for k, before in state.get('required_guards', {}).items())):
            return state
        data = file_bytes(root, parent['path'])
        if data is None:
            return {}
        return dict(batch=dict(parent, version=version(data)), proven=parent['depth'], closed=state['closed'])
    if batch := settle_edits(root, work, state, old - now, prior, event):
        return batch
    if selected and selected['step'] == 'batch-edit':
        work['result'] = dict(status='unproven', decision=event['id'])
        return batch_fallback(selected, state)
    if old == now and not selected:
        for unit in work['open']:
            observed = use(root, work, unit)
            if observed and observed['option_count'] > 1:
                state['quality_loss'] = dict(observed, decision=prior['id'])
                break
    if old == now and selected and (observed := use(root, work, selected['unit'])):
        fallback = selected.get('fallback')
        # A wrong choice made from a complete, unchanged display contradicts
        # the revision assumption as well. A missing display alone does not.
        retired = [selected['id']]
        if (selected['step'] == 'reuse-return' and not observed['fresh_reads']
                and fallback and fallback['step'] == 'select-revision'):
            retired.append(fallback['id'])
            fallback = fallback.get('fallback')
        work['result'] = dict(
            status='reverted',
            decision=event['id'],
            observed=observed, retired=retired,
            affected=work['files'],
            depth=(fallback or {}).get('depth', 0),
        )
        return dict(
            active=fallback,
            proven=(fallback or {}).get('depth', 0),
            closed=[*state.get('closed', []), *retired],
        )
    fixed = old - now
    cached = selected and selected['step'] == 'reuse-return'
    if (cached and selected['unit'] not in fixed) or (not cached and len(fixed) != 1):
        if selected:
            work['result'] = dict(status='unproven', decision=event['id'])
        return state
    unit = selected['unit'] if cached else next(iter(fixed))
    observed = use(root, work, unit)
    if not observed:
        work['result'] = dict(status='unproven', decision=event['id'])
        return state
    observed.update(decision=prior['id'], checked=event['id'])
    if not selected:
        loss = state.pop('quality_loss', None)
        if (
            loss
            and loss['unit'] == unit
            and loss['source'] == observed['source']
            and loss['version'] == observed['version']
            and loss['rank'] != observed['rank']
            and loss['option_count'] == observed['option_count']
        ):
            observed['quality_loss'] = loss['decision']
            observed['failed_cost'] = loss['cost']
        state['last_use'] = dict(observed, method='default')
        return state
    used = not observed['fresh_reads'] if cached else (
        unit == selected['unit']
        and observed['first']
        and observed['source'] == selected['path']
        and observed['version'] == selected['version']
        and (
            selected['step'] != 'read-line'
            or observed['source_cost'] == 1
            and observed['offset'] == selected['offset']
        )
    )
    gain = selected['baseline'] - observed['cost']
    quality = selected.get('metric') == 'first-pass-errors'
    if quality:
        # Positions are diagnostics only. Repeated agreement on the same ordinal
        # cannot distinguish an evidence-based choice from an ordinal shortcut.
        if observed['rank'] != selected['baseline_ordinal']:
            selected = dict(selected, distinct_case=event['id'])
        used = (
            used
            and observed['complete']
            and observed['facts'][unit]['options'] == selected['index'][unit]['options']
            and observed['option_count'] == selected['option_count']
        )
    if not used or (gain < 0 if quality else gain <= 0):
        work['result'] = dict(
            status='unused' if not used else 'no-gain',
            depth=(selected.get('fallback') or {}).get('depth', 0),
            observed=observed,
            gain=gain if used else None,
        )
        return dict(
            active=selected.get('fallback'),
            proven=(selected.get('fallback') or {}).get('depth', 0),
            closed=[*state.get('closed', []), selected['id']],
        )
    reused = work['mode'] == 'reuse'
    observed['method'] = selected['id']
    # Preserve the parent's source index when a bounded Read sees just one line.
    if selected['step'] == 'read-line':
        observed['facts'] = selected['index']
    state.update(
        active=selected,
        last_use=observed,
        proven=selected['depth'] if reused and (not quality or selected.get('distinct_case'))
               else selected['depth'] - 1,
    )
    work['result'] = dict(
        status='reused' if reused else 'adopted',
        observed=observed,
        gain=gain,
        first_pass_correct=True if quality else None,
        discriminating=selected.get('distinct_case') if quality else None,
        depth=state['proven'],
        decision=event['id'],
    )
    if cached:
        work['result']['checked_together'] = sorted(fixed)
    return state


def settle(root, prior, event, suite, passed):
    """Keep observed use, attribution and control state independent."""
    work = prior['method_work']
    selected = work.get('selected')
    invalid = selected and work.get('binding') != stamp(selected)
    if invalid:
        work['result'] = dict(status='unproven', reason='unbound-method')
        state = {}
    else:
        state = _settle(root, prior, event, suite, passed)
    result = work.get('result')
    if work['state'].get('rejected'):
        state['rejected'] = work['state']['rejected']
    if not result:
        return state
    observed = result.get('observed')
    status = result['status']
    used = 'unused' if status == 'unused' else 'consumed' if observed else 'unknown'
    calls = work.get('calls', {})
    links = [dict(call=call, path=step['path'], before=step['before'], after=step['after'])
             for call, step in calls.items() if step.get('ok') and step['kind'] != 'Read']
    cost = dict(read_lines=sum(step.get('cost',0) for step in calls.values() if step['kind']=='Read'),
                displayed_lines=work.get('presented_source_lines',0), writes=len(links),
                failed_calls=sum(s.get('ok') is False for s in calls.values()))
    if status == 'reverted' and selected and not observed and not invalid:
        # A failed protection check still requires repair. Attribute it only if
        # the exact proposed operation and its output can be reconstructed.
        if selected['step'] == 'batch-edit':
            if len(links)==1 and suite:
                step = calls[links[0]['call']]
                pattern = step.get('edit_pattern') or {}
                if (pattern.get('source') == selected['source']
                        and set(pattern['units']) <= set(selected['remaining'])
                        and not work.get('opaque_operation')):
                    used = 'consumed'
        elif evidence := use(root, work, selected['unit']):
            if evidence['source']==selected['path'] and evidence['version']==selected['version']:
                used = 'consumed'
    effect = 'unknown'
    if used == 'consumed':
        if status == 'reverted':
            effect = 'worse'
        elif status == 'no-gain':
            effect = 'no-gain'
        elif status in ('reused','adopted'):
            if not result.get('first_pass_correct') or result.get('discriminating'):
                effect = 'better'
    result.update(use=used, effect=effect, comparison='local' if effect!='unknown' else 'none',
                  cost=cost, links=links, checked=event['id'])
    rejected = set(work['state'].get('rejected', []))
    if selected and status in ('no-gain','reverted','unused'):
        retired = result.setdefault('retired', [selected['id']])
        cursor = selected
        while cursor:
            if cursor['id'] in retired:
                rejected.add(cursor['hypothesis'])
            cursor = cursor.get('fallback')
    if rejected:
        state['rejected'] = sorted(rejected)
    return state


def _display_options(step, facts):
    # The original line identities determine presentation order. Never truncate
    # an ambiguous set just to satisfy a narrower reading strategy.
    if len(facts) != 1 and step not in ('select-revision', 'reuse-return'):
        return []
    return sorted(facts, key=lambda f:f['line'])


def _fold(root, rows, event, files, *, enabled=True):
    """Fold one verification into its owning receipt and optionally advise one business action."""
    suites, passed = sample(event)
    if event.get('evidence') or event.get('external_pending'):
        return None
    if rows and event in rows and rows[-1] is not event:
        return None
    owner = ('run', 'contract', 'controller', 'generation', 'checks')
    prior = next(
        (r for r in reversed(rows) if r is not event and 'observation' in r), None
    )
    state = {}
    if (
        prior
        and (prior.get('method_work') or {}).get('schema_version') == 2
        and prior.get('at', 0) <= event.get('started', event.get('at', 0))
        and all(prior.get(k) == event.get(k) for k in owner)
    ):
        work = prior['method_work']
        pending = [call for call, step in work.get('calls', {}).items()
                   if 'ok' not in step and step.get('enclosed_verification')
                   and step['enclosed_verification'] == event.get('run')]
        if len(pending) == 1:
            event['method_pending_return'] = pending[0]
            return None
        state = settle(root, prior, event, suites.get(work['criterion']), passed)
        # Link the new check to the actual trial. A proposal in this event
        # is separate and may be denied even when that prior trial succeeded.
        result = work.get('result') or {}
        if work.get('selected') and result.get('checked') == event['id']:
            event['method_outcome'] = dict(
                decision=prior['id'], method_id=work['selected']['id'], criterion=work['criterion'],
                **{k:result[k] for k in ('status','use','effect','affected','depth','gain') if k in result})
    if not enabled or event.get('action') not in ('repair', 'diagnose', 'change-approach'):
        return None
    key = next((key for key, suite in suites.items() if suite['failed']), None)
    rollback = (prior or {}).get('method_work', {}).get('result', {})
    recheck = (
        (
            'Return to the last verified method. Recheck the original criteria for '
            + ', '.join(rollback.get('affected', []))
            + '.'
        )
        if rollback.get('status') == 'reverted'
        else None
    )
    if key is None or not files:
        return recheck
    suite = suites[key]
    if prior and prior.get('method_work', {}).get('criterion') != key:
        state = {}
    work = event['method_work'] = dict(
        schema_version=2, criterion=key,
        population=suite['all'],
        open=suite['failed'],
        passed=passed,
        guards={k: v for k, v in suites.items() if k != key},
        files=sorted(files),
        state=state,
    )
    previous_work = (prior or {}).get('method_work') or {}
    if prior is None or (previous_work.get('accept_initial_reads')
                         and all(prior.get(k) == event.get(k) for k in owner)
                         and not any(s['kind'] in ('Edit', 'Write') for s in previous_work.get('calls', {}).values())):
        work['accept_initial_reads'] = True
    if batch := state.pop('batch', None):
        return advise_edits(root, work, batch)
    parent = state.get('last_use')
    active = state.get('active')
    selected = None
    if (
        parent and parent.get('complete')
        and prior
        and parent['decision'] == prior['id']
        and parent['method'] == (active['id'] if active else 'default')
    ):
        remaining = [unit for unit in suite['failed'] if unit in parent['facts']
                     and unit not in state.get('attempted',())]
        depth = active['depth'] + 1 if active else 1
        if not active or (state.get('proven') == active['depth'] and active['step'] != 'reuse-return'):
            quality = 'quality_loss' in parent
            if quality:
                step = 'select-revision'
            elif (parent['source_evidence'] == 'citation'
                  and (parent['option_count'] == 1 or active and active['step'] == 'select-revision')):
                step = 'reuse-return'
            elif not parent['first'] and parent['cost'] > parent['source_cost']:
                step = 'prefer-source'
            elif parent['source_cost'] > 1:
                step = 'read-line'
            else:
                step = None
            if quality or step == 'reuse-return':
                remaining = [
                    u
                    for u in remaining
                    if u not in state.get('attempted', [])
                    and len(parent['facts'][u]['options']) == parent['option_count']
                ]
            else:
                remaining = [
                    u for u in remaining if len(parent['facts'][u]['options']) == 1
                ]
            baseline = parent['source_cost'] if step == 'reuse-return' else parent['cost']
            cost = (parent['option_count'] if step == 'reuse-return' else
                    1 if step == 'read-line' else parent['source_cost'])
            gain = baseline - cost
            identity = stamp(
                [
                    event.get('run'), event.get('contract'), parent['method'],
                    key,
                    parent['source'],
                    parent['version'],
                    step,
                    parent['option_count'],
                ]
            )
            eligible = (
                step is not None
                and len(remaining) >= 2
                and (
                    parent['source_cost'] <= parent['failed_cost']
                    if quality
                    else len(remaining) * gain > baseline
                )
            )
            metric = 'first-pass-errors' if quality else 'source-return-lines' if step == 'reuse-return' else 'source-lines'
            opportunity = dict(
                metric=metric,
                parent=parent['decision'],
                remaining=remaining,
                gain=gain,
                setup=0,
                rollback=baseline,
                eligible=eligible,
            )
            if step and (quality or gain > 0):
                work['opportunity'] = opportunity
            if eligible and identity not in state.get('closed', []):
                selected = dict(
                    id=identity,
                    parent=parent['method'],
                    step=step,
                    depth=depth,
                    path=parent['source'],
                    version=parent['version'],
                    index={u: parent['facts'][u] for u in remaining},
                    metric=metric,
                    option_count=parent['option_count'],
                    baseline=parent['failed_cost'] if quality else baseline,
                    fallback=active,
                    trigger=parent['decision'],
                )
                if quality:
                    selected['baseline_ordinal'] = parent['rank']
                if step == 'reuse-return':
                    selected['receipt'] = dict(read=parent['read'], decision=parent['decision'],
                                               availability=parent.get('availability', 'file-read'))
    if selected is None:
        selected = active
    if selected:
        source = file_bytes(root, selected['path'])
        if source is None or version(source) != selected['version']:
            work['state'] = dict(
                proven=0, closed=[*state.get('closed', []), selected['id']]
            )
            work['result'] = dict(
                status='reverted', decision=event['id'], affected=work['files'], depth=0
            )
            return 'The source version changed. Use the original method and recheck all authorized outputs.'
    if selected:
        unit = next((u for u in suite['failed'] if u in selected['index']
                     and u not in state.get('attempted', [])), None)
        if unit is None:
            return None
        step = selected['step']
        locations = _display_options(step,selected['index'][unit]['options'])
        location = selected['path']
        actual = read_facts([unit], source.decode().splitlines(), 1).get(unit)
        if not actual or actual['options'] != locations:
            work['probe'] = dict(status='contradicted', reason='incomplete-source-index')
            work['state'] = dict(closed=[*state.get('closed', []),selected['id']],proven=0)
            return f'Recheck the complete applicable source for {unit}.'
        work['mode'] = 'reuse' if selected == active else 'trial'
        work['selected'] = dict(selected, unit=unit)
        if len(locations) == 1:
            work['selected']['offset'] = locations[0]['line']
        else:
            work['selected'].pop('offset', None)
        if step == 'reuse-return':
            lines = source.decode().splitlines()
            shown = [(o['line'], lines[o['line']-1].strip()) for o in locations]
            if (sum(len(text.encode()) for _, text in shown) > 512
                    or any(version(text.encode()) != o['hash'] for (_,text),o in zip(shown, locations))):
                work.pop('selected')
                work.pop('mode')
                return f'Read {location} and compare all relevant records for {unit} under the original rule.'
            work['presented_source_lines'] = len(shown)
            locators = ', '.join(str(n) for n,_ in shown)
            advice = (f'The earlier tool return includes {location}:{locators} for {unit}. '
                      'Check all matching records against the original requirement, including any ordering rule. '
                      'Cite the applicable source line in the deliverable and verify at the required handoff. '
                      'Source text from the same version '+json.dumps(shown,ensure_ascii=False)+'.')
        elif step == 'select-revision':
            advice = (f'For {key}, compare all matching records for {unit} in {location} against the original '
                      'requirement. Read the complete source. Apply ordering only if specified. '
                      'If unresolved, report the conflicting evidence. Verify the original checks.')
        else:
            if step == 'read-line':
                location += f' with offset={work["selected"]["offset"]} and limit=1'
            advice = f'For {key}, repair {unit} using the original source. Read {location} first, apply the relevant evidence, then verify the original checks.'
        return ' '.join(filter(None, (recheck, advice)))
    return recheck

# Evidence requirements for the small set of bounded transformations. None
# interprets the user's domain terms or executes a synthesized checker.
CHANGES = {
    'batch-edit': ('combine-like-edits', 'outside-authorized-batch'),
    'read-line': ('read-exact-range', 'missing-or-ambiguous-range'),
    'prefer-source': ('inspect-cited-source-first', 'different-source-or-cost'),
    'select-revision': ('compare-all-revisions', 'choice-not-supported-by-original-check'),
    'reuse-return': ('use-complete-prior-display', 'changed-source-or-incomplete-display'),
}


def _probe(work, selected):
    """Test the action on the frozen facts, never on a mutated product."""
    step = selected['step']
    unit = selected.get('unit')
    if step == 'batch-edit':
        allowed = set(selected['remaining'])
        # A protected adjacent item must be excluded even if it looks identical.
        protected = set(work['population']) - set(work['open'])
        valid = allowed <= set(work['open']) and not (allowed & protected)
        before, after = sorted(allowed | protected), sorted(allowed)
        reason = 'preserve-checkpoint-and-protected-items'
    else:
        facts = selected['index'][unit]['options']
        before = [(f['line'],f['hash']) for f in facts]
        if step in ('select-revision', 'reuse-return'):
            # Shuffle the storage order, preserving original line identities
            # (which the requirement may intentionally make significant).
            after = [(f['line'],f['hash']) for f in _display_options(step,facts[::-1])]
            valid = before == after and (step!='reuse-return'
                                         or work.get('presented_source_lines')==len(before))
            reason = 'retain-complete-evidence-in-source-order'
        else:
            after = before[:1]
            valid = len(before)==1 and before[0][0]==selected['offset']
            reason = 'one-source-location'
    return dict(status='supported' if valid else 'contradicted', reason=reason,
                before=stamp(before), after=stamp(after), external_calls=0)


def decide(root, rows, event, files, *, enabled=True):
    """Settle the prior operation even if there is no budget for another trial."""
    facts = event.get('before', {}).get('routing_inputs', {})
    enabled = enabled and not any(facts.get(k) or event.get(k) for k in (
        'paused','expired','exhausted','stale','permission','in_flight','external_pending'))
    if event.get('method_work'):
        return guidance(root, event) if enabled else None
    if rows and rows[-1] is not event and (legacy := rows[-1].get('method_work')):
        if legacy.get('schema_version',2) != 2:
            return None
    instruction = _fold(root, rows, event, files, enabled=enabled)
    work = event.get('method_work')
    if not work:
        return instruction
    selected = work.get('selected')
    if opportunity := work.get('opportunity'):
        opportunity.update(criterion=work['criterion'], threshold=1,
                           reason='eligible' if opportunity['eligible'] else
                           'insufficient-opportunities-or-gain')
    if not selected:
        if opportunity and opportunity['eligible']:
            opportunity.update(eligible=False, reason='not-applicable')
        return instruction
    change, falsifier = CHANGES[selected['step']]
    scope = dict(run=event.get('run'), contract=event.get('contract'),
                 owner=event.get('controller',event.get('generation')),
                 criterion=work['criterion'], population=stamp(work['population']),
                 checks=stamp(event.get('checks')), path=selected['path'])
    basis = (selected.get('pattern'), selected['baseline']) if selected['step']=='batch-edit' else (
        selected['version'],selected['option_count'])
    hypothesis = stamp([scope, change, basis])
    selected.update(scope=scope,delta=change,falsifier=falsifier,hypothesis=hypothesis)
    probe = work['probe'] = _probe(work, selected)
    if probe['status']!='supported' or hypothesis in work['state'].get('rejected',[]):
        work.pop('selected')
        work.pop('mode')
        if opportunity:
            opportunity.update(eligible=False, reason='contradicted')
        return None
    work['binding'] = stamp(selected)
    return instruction
