"""Goal-local evidence for narrowing a source lookup during real repair work.

The input population is supplied by an original check or an independent review.
Policies advise native Reads. They never execute tools, write products or grade them.
"""

from hashlib import sha256
import json
import re
import stat


def stamp(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()


def version(data):
    return sha256(data).hexdigest()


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


def observe_tool(root, event, payload, relative):
    work = event.get('method_work')
    name, call = payload.get('tool_name'), payload.get('tool_use_id')
    if (
        not work
        or not isinstance(call, str)
        or name not in ('Read', 'Write', 'Edit')
        or not relative
    ):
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
        matched_hashes = set()
        for source, read in calls.items():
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
    for unit in work['open']:
        matches = [
            (i, line.strip())
            for i, line in enumerate(actual, begin + 1)
            if unit_in_line(unit, line)
        ]
        if matches and all(line != unit for _, line in matches):
            options = [
                dict(line=number, hash=version(line.encode()))
                for number, line in matches
            ]
            step['facts'][unit] = dict(line=options[0]['line'], options=options)
    return True


def use(root, work, unit):
    calls = work.get('calls', {})
    reads = sorted(
        (step for step in calls.values() if step['kind'] == 'Read'),
        key=lambda step: step.get('sequence', 0),
    )
    if any('sequence' not in step for step in reads):
        return None
    if not reads or any(not step.get('ok') for step in calls.values()):
        return None
    writes = [(call, step) for call, step in calls.items() if step['kind'] != 'Read']
    if len(writes) != 1:
        return None
    write_call, write = writes[0]
    sources = [call for call, key in write.get('consumes', []) if key == unit]
    if len(sources) != 1:
        return None
    source_call = sources[0]
    source = calls[source_call]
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
        rank=ranks[0],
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
        cost=sum(s['cost'] for s in reads),
        first=reads[0] is source,
        offset=source['offset'],
    )


def settle(root, prior, event, suite, passed):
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
            parent = selected.get('fallback')
            return dict(
                active=parent,
                proven=(parent or {}).get('depth', 0),
                closed=[*state.get('closed', []), selected['id']],
            )
        return {}
    if old == now and not selected:
        for unit in work['open']:
            observed = use(root, work, unit)
            if observed and observed['option_count'] > 1:
                state['quality_loss'] = dict(observed, decision=prior['id'])
                break
    if old == now and selected and (observed := use(root, work, selected['unit'])):
        fallback = selected.get('fallback')
        work['result'] = dict(
            status='reverted',
            decision=event['id'],
            observed=observed,
            affected=work['files'],
            depth=(fallback or {}).get('depth', 0),
        )
        return dict(
            active=fallback,
            proven=(fallback or {}).get('depth', 0),
            closed=[*state.get('closed', []), selected['id']],
        )
    if len(old - now) != 1:
        if selected:
            work['result'] = dict(status='unproven', decision=event['id'])
        return state
    (unit,) = old - now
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
    used = (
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
        used = (
            used
            and observed['rank'] == selected['rank']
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
        proven=selected['depth'] if reused else selected['depth'] - 1,
    )
    work['result'] = dict(
        status='reused' if reused else 'adopted',
        observed=observed,
        gain=gain,
        quality_gain=1 if quality else None,
        depth=state['proven'],
        decision=event['id'],
    )
    return state


def decide(root, rows, event, files, *, enabled=True):
    """Fold one verification into its owning receipt and optionally advise one business action."""
    suites, passed = sample(event)
    if event.get('evidence') or event.get('external_pending') or not enabled:
        return None
    if rows and event in rows and rows[-1] is not event:
        return None
    owner = ('run', 'contract', 'controller', 'generation', 'selection', 'checks')
    prior = next(
        (r for r in reversed(rows) if r is not event and 'observation' in r), None
    )
    state = {}
    if (
        prior
        and prior.get('method_work')
        and prior.get('at', 0) <= event.get('started', event.get('at', 0))
        and all(prior.get(k) == event.get(k) for k in owner)
    ):
        work = prior['method_work']
        state = settle(root, prior, event, suites.get(work['criterion']), passed)
    if event.get('action') not in ('repair', 'diagnose', 'change-approach'):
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
        criterion=key,
        population=suite['all'],
        open=suite['failed'],
        passed=passed,
        guards={k: v for k, v in suites.items() if k != key},
        files=sorted(files),
        state=state,
    )
    parent = state.get('last_use')
    active = state.get('active')
    selected = None
    if (
        parent
        and prior
        and parent['decision'] == prior['id']
        and parent['method'] == (active['id'] if active else 'default')
    ):
        remaining = [unit for unit in suite['failed'] if unit in parent['facts']]
        depth = active['depth'] + 1 if active else 1
        if not active or state.get('proven') == active['depth']:
            quality = 'quality_loss' in parent
            if quality:
                step = 'select-revision'
            elif not parent['first'] and parent['cost'] > parent['source_cost']:
                step = 'prefer-source'
            elif parent['source_cost'] > 1:
                step = 'read-line'
            else:
                step = None
            if quality:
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
            cost = 1 if step == 'read-line' else parent['source_cost']
            gain = parent['cost'] - cost
            identity = stamp(
                [
                    parent['method'],
                    key,
                    parent['source'],
                    parent['version'],
                    step,
                    parent['rank'] if quality else None,
                ]
            )
            eligible = (
                step is not None
                and len(remaining) >= 2
                and (
                    parent['source_cost'] <= parent['failed_cost']
                    if quality
                    else len(remaining) * gain > parent['cost']
                )
            )
            metric = 'first-pass-errors' if quality else 'source-lines'
            opportunity = dict(
                metric=metric,
                parent=parent['decision'],
                remaining=remaining,
                gain=gain,
                setup=0,
                rollback=parent['cost'],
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
                    rank=parent['rank'],
                    option_count=parent['option_count'],
                    baseline=parent['failed_cost'] if quality else parent['cost'],
                    fallback=active,
                    trigger=parent['decision'],
                )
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
        unit = next((u for u in suite['failed'] if u in selected['index']), None)
        if unit is None:
            return None
        work['mode'] = 'reuse' if selected == active else 'trial'
        work['selected'] = dict(
            selected, unit=unit, offset=selected['index'][unit]['line']
        )
        location = selected['path']
        if selected.get('metric') == 'first-pass-errors':
            location += f' and verify option {selected["rank"] + 1} of {selected["option_count"]} against the requirement'
        elif selected['step'] == 'read-line':
            location += f' with offset={work["selected"]["offset"]} and limit=1'
        advice = f'For {key}, repair {unit} using the original source. Read {location} first, apply the relevant evidence, then verify the original checks.'
        return ' '.join(filter(None, (recheck, advice)))
    return recheck
