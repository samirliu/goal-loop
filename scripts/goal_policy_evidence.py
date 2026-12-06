"""Verify native and business evidence at the policy registry seam."""
import argparse
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('policy_observation', HERE/'goal_policy_host.py')
host = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host)
registry = host.registry
need, decode, encode, digest = registry.need, registry.decode, registry.encode, registry.digest
trusted, save = registry.verify_signature, registry.save_evidence
FEEDBACK_FIELDS = 'ticket run source artifact check contract input expected actual failed ended closure regression'
FAILURE_FACTS = ('check', 'contract', 'input', 'expected', 'actual')
PILOT_PARENT_PAIR = 'pilot-parent-pair'
PROPOSAL_PROMPT_VERSION = 9
METRIC_PROMPT_VERSION = 11
EXECUTOR_PROMPT_VERSION = 12


def envelope(body, signature=None):
    return dict(body=body, signature=signature)


def judge_body(packet, config, kind, keys):
    body = trusted(packet, config['witnesses']['judge'], config['mode'] == 'calibration')
    registry.fields(body, 'v kind profile '+keys, kind)
    need(type(body['v']) is int and body['v'] == 1 and body['kind'] == kind
         and body['profile'] == digest(config), 'independent judgement scope or kind differs')
    return body


def feedback_body(packet, config):
    optional = ' observations' if isinstance(packet.get('body'), dict) and 'observations' in packet['body'] else ''
    return judge_body(packet, config, 'feedback', FEEDBACK_FIELDS+optional)


def read(db, ref, scope=None):
    item = registry.row(db, 'SELECT * FROM evidence WHERE digest=?', (ref,), 'evidence')
    need(scope is None or scope == item['scope'], 'evidence scope differs')
    packet = envelope(decode(item['body']), item['signature'])
    need(digest(packet) == ref, 'evidence checksum differs')
    return packet


def business(packet, ticket, config):
    if packet is None:
        return None
    check = trusted(packet, config['witnesses']['judge'], config['mode'] == 'calibration')
    fields = 'v kind profile ticket run session at artifact check gate critical human_seconds'
    if 'behavior_checks' in check:
        fields += ' behavior_checks'
    if 'delivery_cost' in check:
        fields += ' delivery_cost'
    registry.fields(check, fields, 'business judge')
    need(type(check['v']) is int and check['v'] == 1 and check['kind'] == 'business', 'unsupported business judge')
    need(check['profile'] == ticket['scope'] and check['ticket'] == ticket['id']
         and check['run'] == ticket['run'] and check['session'] == ticket['session'], 'judge scope/session/ticket differs')
    need(registry.number(check['at'], 'judge time') >= ticket['created'], 'judge predates ticket')
    registry.number(check['human_seconds'], 'human seconds')
    need(type(check['check']) is bool and type(check['critical']) is bool, 'invalid business judgement')
    registry.identity(check['artifact'], registry.SHA, 'sealed artifact')
    gate = check['gate']
    need(isinstance(gate, dict) and gate.get('project') == ticket['binding']['project'], 'gate project differs')
    registry.identity(gate.get('head'), registry.SHA, 'gate ledger head')
    checks = registry.fields(gate.get('checks'), 'audit gate', 'original checks')
    need(all(type(row.get('result')) is int for row in checks.values()), 'invalid original check results')
    passed = all(row['result'] == 0 for row in checks.values())
    need(gate.get('completion_verified') is passed, 'inconsistent original gate')
    timely = check['at'] <= ticket['expires']
    result = dict(gate=passed, check=check['check'], critical=check['critical'], timely=timely,
                  artifact=check['artifact'], human_seconds=check['human_seconds'], gate_head=gate['head'])
    if 'delivery_cost' in check:
        costs = registry.fields(check['delivery_cost'], 'worker_seconds interventions receipt', 'signed delivery costs')
        registry.identity(costs['receipt'], registry.SHA, 'native worker and interventions receipt')
        registry.number(costs['worker_seconds'], 'worker seconds')
        need(type(costs['interventions']) is int, 'expected observed intervention count')
        registry.number(costs['interventions'], 'user interventions')
        result['delivery_cost'] = costs
    if 'behavior_checks' in check:
        behaviors = check['behavior_checks']
        need(isinstance(behaviors, dict) and len(behaviors) <= 32, 'invalid behavior checks')
        for check_id, value in behaviors.items():
            registry.identity(check_id, registry.SHA, 'sealed behavior check')
            need(type(value) is bool, 'invalid behavior check result')
        result['behavior_checks'] = behaviors
    return result


def trial_effect(packet, config, ticket):
    body = judge_body(packet, config, 'trial-effect', 'plan ticket run session artifact behavior_checks receipt')
    need(ticket['purpose'] == 'trial' and body['plan'] == ticket['binding'].get('behavior_plan')
         and body['ticket'] == ticket['id'] and body['run'] == ticket['run'] and body['session'] == ticket['session'],
         'trial effect does not match original ticket and plan')
    registry.identity(body['artifact'], registry.SHA, 'trial artifact')
    registry.identity(body['receipt'], registry.SHA, 'independent effect evidence')
    checks = body['behavior_checks']
    need(isinstance(checks, dict) and 0 < len(checks) <= 4 and all(type(value) is bool for value in checks.values()),
         'invalid trial effect checks')
    return body


def current(db, ticket):
    if ticket['purpose'] == 'evaluation':
        return False
    slot = 'H' if ticket['role'] == 'executor' else 'P'
    binding = ticket['binding']
    h, p = (registry.head(db, ticket['scope'], item) for item in ('H', 'P'))
    used = h if slot == 'H' else p
    return not used['frozen'] and ticket['frame']['epoch'] == used['epoch'] and (
        slot == 'P' or binding['active_p'] == p['active'] and binding['p_epoch'] == p['epoch'])


def verify_host(capture, item, config):
    attempts, terminal = host.observe(capture, item, config)
    executed = [attempt for attempt in attempts if attempt['kind'] == 'business']
    missing_slot = any(a['loaded'] is False for a in executed)
    wrong_session = any(a.get('session_match', True) is False for a in attempts)
    missing_session = any(a.get('session_match', True) is None for a in attempts)
    loaded, reason = None, 'wire-unverified'
    if wrong_session:
        loaded, reason = False, 'native-session-mismatch'
    elif missing_slot:
        loaded, reason = False, 'policy-slot-missing'
    elif missing_session:
        reason = 'native-session-unverified'
    elif (capture['coverage'] and executed and all(a['loaded'] is True and a['request'] for a in executed)
          and any(a['complete'] and a['upstream'] for a in executed)):
        loaded, reason = True, None
    model_match = bool(executed) and all(a['model'] == config['model'] for a in attempts if a['kind'] != 'auxiliary')
    timely = (terminal is not None and terminal['observed'] <= item['expires'] and all(
        a['sent'] <= terminal['observed'] and (a['done'] is None or a['done'] <= terminal['observed']) for a in attempts))
    terminal_ok = terminal is not None and terminal['status'] == 'success' and timely
    usage_complete = bool(attempts) and capture['coverage'] and all(
        a['upstream'] and a['done'] is not None and a['tokens'] is not None for a in attempts)
    reply = None
    if item['role'] == 'proposer' and len(executed) == 1 and terminal_ok and loaded:
        upstream_reply = executed[0]['raw_reply']
        if terminal['result'] == upstream_reply:
            reply = upstream_reply
    result = dict(loaded=loaded, reason=reason,
                  terminal=terminal_ok, status=terminal['status'] if terminal else None, timely=timely,
                  model_match=model_match, attempts=attempts, tokens=sum(a['tokens'] for a in attempts) if usage_complete else None,
                  raw_reply=reply, calibration=config['mode'] == 'calibration')
    early = [a['id'] for a in attempts if a.get('activity_before_policy')]
    if early:
        result['activity_before_policy'] = early
        if result['reason'] is None:
            result['reason'] = 'activity-before-policy'
    if 'settings' in item['binding']:
        result['settings_match'] = capture.get('settings') == item['binding']['settings']
        if not result['settings_match'] and result['reason'] is None:
            result['reason'] = 'runtime-settings-unverified'
    if 'fault' in capture:
        result['fault'] = capture['fault']
    pilot_cap = item['binding'].get('max_tokens') if 'pilot_position' in item['binding'] else None
    if capture.get('budget_breach') or (pilot_cap is not None and result['tokens'] is not None
                                        and result['tokens'] > pilot_cap):
        result['budget_breach'] = True
        if result['reason'] is None:
            result['reason'] = 'budget-breach'
    return result


def analyze(ticket, config, host_packet, judge_packet=None):
    native = trusted(host_packet, config['witnesses']['host'], config['mode'] == 'calibration')
    report = verify_host(native, ticket, config)
    judged = business(judge_packet, ticket, config)
    # Delivery and policy provenance are distinct. The original Gate result
    # remains available when transport, budget or assignment is inconclusive.
    outcome = None if judged is None or report['status'] is None else bool(
        report['terminal'] and judged['timely'] and judged['gate'] and judged['check'] and not judged['critical'])
    complete = (report['loaded'] is True and not report.get('activity_before_policy') and not report.get('budget_breach')
                and report['model_match'] and report['tokens'] is not None
                and report.get('settings_match', True))
    return dict(report, business=judged, outcome=outcome, complete_evidence=complete,
                qualified_consumption=bool(outcome and complete and not report['calibration']))


def observe_study_stop(db, plan, item, report, receipt, tokens, ended):
    """Stop new dispatch on observed drift, uncapped use, or repeated infrastructure failures."""
    if report['calibration'] or not db.execute('SELECT 1 FROM event WHERE id=?', ('study-'+plan,)).fetchone():
        return
    scope = item['scope']
    fault = report.get('fault')
    reason = None
    if report.get('budget_breach'):
        reason = 'budget-breach'
    elif report['tokens'] is None or report['loaded'] is not True:
        reason = 'unverified-attempts'
    elif report.get('activity_before_policy'):
        reason = 'activity-before-policy'
    elif not report['model_match'] or not report.get('settings_match', True):
        reason = 'runtime-drift'
    elif report['tokens'] > tokens or ended is not None and ended > item['expires']:
        reason = 'budget-breach'
    elif fault == 'infrastructure':
        prior = db.execute("SELECT body FROM event WHERE kind='study-run-observed' AND json_extract(body,'$.plan')=? "
                           "ORDER BY created DESC, rowid DESC LIMIT 1", (plan,)).fetchone()
        if prior is not None and decode(prior['body'])['fault'] == fault:
            reason = 'consecutive-infrastructure-failures'
    registry.event(db, 'study-observed-'+item['id'], 'study-run-observed',
                   dict(plan=plan, scope=scope, ticket=item['id'], fault=fault, evidence=receipt))
    if reason is not None and not db.execute('SELECT 1 FROM event WHERE id=?', ('study-stop-'+plan,)).fetchone():
        registry.event(db, 'study-stop-'+plan, 'study-dispatch-stopped',
                       dict(plan=plan, scope=scope, reason=reason, ticket=item['id'], evidence=receipt))


def deployment_spend(db, position, item, report, terminal, receipt, review_time=None):
    attempts = report['attempts']
    start = min([item['binding'].get('origin_epoch', item['created']), *(step['sent'] for step in attempts)])
    end = max(start, review_time or start, terminal['observed'] if terminal else start,
              *(step['done'] or step['sent'] for step in attempts))
    known_tokens = sum(step['tokens'] or 0 for step in attempts)
    measured = bool(terminal and end <= time.time() and all(step['done'] is not None and step['upstream'] for step in attempts))
    reviewed = item['role'] == 'proposer' or review_time is not None
    registry.deployment_actual(db, position, dict(evidence=receipt, known_tokens=known_tokens,
                                                   seconds=end-start if measured and reviewed else None,
                                                   tokens=report['tokens'] if measured else None))


def settle(project, ticket_id, host_packet, judge_packet=None):
    reg = registry.configured(project)
    need(reg is not None, 'project is not registered')
    with registry.catalog(reg['id']) as db:
        item = registry.ticket_in_project(db, reg, ticket_id)
        config = registry.descriptor(db, item['scope'])
        report = analyze(item, config, host_packet, judge_packet)
        with registry.write(db):
            refs = dict(host=save(db, host_packet, item['scope'], item['id']),
                        judge=save(db, judge_packet, item['scope'], item['id']) if judge_packet is not None else None)
            existing = db.execute('SELECT report FROM settlement WHERE ticket=?', (item['id'],)).fetchone()
            if existing is not None:
                prior = decode(existing['report'])
                need(prior['evidence'] == refs, 'conflicting settlement replay')
                return prior
            if item['purpose'] == 'evaluation':
                grant = read(db, item['binding']['evaluation'], item['scope'])['body']
                registry.require_open_evaluation(db, grant['plan'])
            fresh = current(db, item)
            report.update(evidence=refs, policy_current=fresh, ticket=item['id'], run=item['run'],
                          scope=item['scope'], proposal=item['frame']['proposal_id'])
            report['qualified_consumption'] &= fresh
            db.execute('INSERT INTO settlement VALUES (?, ?, ?)', (item['id'], refs['host'], encode(report)))
            db.execute("UPDATE ticket SET phase='settled' WHERE id=?", (item['id'],))
            registry.event(db, 'settle-'+item['id'], 'settle', dict(ticket=item['id'], **refs))
            if item['purpose'] == 'evaluation':
                terminal = host_packet['body']['terminal']
                judge_time = judge_packet['body']['at'] if judge_packet else item['created']
                end = max(judge_time, terminal['observed'] if terminal else item['created'])
                observe_study_stop(db, grant['plan'], item, report, refs['host'], grant['tokens'], end)
                deployment_spend(db, registry.evaluation_position(grant), item, report, terminal, refs['host'],
                                 judge_time if judge_packet is not None else None)
    return report


def evaluation_grant(packet, config):
    body = trusted(packet, config['witnesses']['judge'], config['mode'] == 'calibration')
    fields = 'v kind profile plan group arm stage source attempt proposal project request seconds tokens until'
    fields += ''.join(' '+key for key in ('original_seconds', 'settings') if key in body)
    registry.fields(body, fields, 'evaluation grant')
    need(type(body['v']) is int and body['v'] == 1 and body['kind'] == 'evaluation-grant'
         and body['profile'] == digest(config), 'evaluation grant scope differs')
    for key in ('plan', 'group', 'source', 'proposal', 'request'):
        registry.identity(body[key], registry.SHA, key)
    if 'settings' in body:
        registry.identity(body['settings'], registry.SHA, 'frozen runtime settings')
    registry.text(body['arm'], 'evaluation arm')
    registry.text(body['project'], 'evaluation checkout', 4096)
    pilot = config.get('pilot')
    stages = ('gate', 'selection', 'test', 'monitor') if pilot is not None else ('gate', 'selection', 'test')
    need(body['stage'] in stages, 'invalid evaluation stage')
    need(type(body['attempt']) is int and 0 <= body['attempt'] < 4, 'invalid evaluation attempt')
    for key in ('seconds', 'tokens'):
        limit = 2**53-1 if key == 'tokens' and pilot is not None else 90_000
        need(type(body[key]) is int and 0 < body[key] <= limit, 'invalid evaluation allowance')
    if 'original_seconds' in body:
        need(type(body['original_seconds']) is int and 0 < body['original_seconds'] <= 90_000,
             'invalid shared business allowance')
    registry.number(body['until'], 'evaluation deadline')
    if pilot is not None:
        position = {key: body[key] for key in registry.PILOT_KEYS}
        need(position in pilot['positions'], 'evaluation position is outside the pilot plan')
        need((body['seconds'], body['tokens']) == registry.allowance(config, body['stage'], None)
             and body['until'] <= pilot['until'], 'pilot allowance differs')
    return body


def authorize_evaluation(reg, packet, validate):
    with registry.catalog(reg['id']) as db:
        config = registry.descriptor(db, reg['scope'])
        body = evaluation_grant(packet, config)
        root = registry.project_root(body['project'])
        sponsor = Path(reg['project'])
        need(str(root) == body['project'] and root != sponsor and not root.is_relative_to(sponsor)
             and not sponsor.is_relative_to(root), 'evaluation requires a separate checkout')
        ref = digest(packet)
        binding = dict(project=str(root), id=reg['id'], scope=reg['scope'], evaluation=ref)
        existing = registry.configured(root)
        need(existing in (None, binding), 'checkout already has another registration')
        with registry.write(db):
            position = registry.evaluation_position(body)
            event_id = 'evaluation-'+position
            prior = db.execute('SELECT body FROM event WHERE id=?', (event_id,)).fetchone()
            payload = dict(grant=ref, project=str(root), scope=reg['scope'])
            if prior:
                need(decode(prior['body']) == payload, 'conflicting evaluation reservation')
            else:
                registry.require_dispatch(db, body['plan'])
                need(not (root/'.goal').exists() and not (root/'.goal').is_symlink(), 'evaluation checkout has previous goal state')
                need(body['until'] > time.time(), 'evaluation grant expired')
                need(registry.policy(db, body['proposal'])['slot'] == 'H', 'evaluation executor must use H')
                validate(db, config, body)
                save(db, packet, reg['scope'], None)
                registry.event(db, event_id, 'evaluation-authorized', payload)
                if 'pilot' in config:
                    slot = {key: body[key] for key in registry.PILOT_KEYS}
                    registry.event(db, 'pilot-evaluation-'+reg['scope']+'-'+digest(slot), 'pilot-evaluation', payload)
        registry.publish_registration(binding, exclusive=True)
        return dict(binding, position=position)


def parse_proposal_reply(db, item, report):
    binding = item['binding']
    need(report['raw_reply'] is not None and report['complete_evidence'] and report['terminal']
         and report['tokens'] <= binding['max_tokens'] and len(report['attempts']) == 1,
         'unverified, repeated or over-budget proposal')
    raw = report['raw_reply']
    header, _, payload = raw.strip(' \t\r\n').partition('\n')
    # Some native models wrap a complete JSON value in an output fence.
    # Keep the signed original intact and accept only a whole fenced value.
    if header in ('```json', '```json\r') and payload.endswith('\n```'):
        raw = payload.removesuffix('\n```')
    parsed = registry.fields(decode(raw), 'parent hypothesis bundle', 'proposal output')
    need(parsed['parent'] == binding['parent'], 'upstream proposal parent differs')
    registry.text(parsed['hypothesis'], 'hypothesis', 2048)
    registry.bundle(parsed['bundle'], binding['target'])
    need(digest(parsed['bundle']) != registry.policy(db, binding['parent'])['bundle'], 'unchanged proposal')
    if binding['target'] == 'E' and binding.get('prompt_version') == 11:
        rules = registry.metric_rules()
        observations = read(db, binding['feedback'], item['scope'])['body']['observations']
        controls = [row for row in observations if rules.correct(row) is True]
        if controls:
            need(all(row['passed'] is True for row in rules.evaluate(parsed['bundle'], controls)),
                 'development check does not pass every correct public observation')
    return parsed


def proposal_prompt(db, parent, target, feedback, previous=None, *, version=PROPOSAL_PROMPT_VERSION):
    if target == 'E':
        need(version in (9, 10, METRIC_PROMPT_VERSION), 'unsupported metric prompt version')
        shape = dict(parent=parent, hypothesis='<one predicted recovered defect and safe control>',
                     bundle=dict(v=1, surface=registry.SLOTS['E'], checks=[dict(left='<selector>', right='<selector>')],
                                 report=['<selector>']))
        fields = ', '.join(sorted(registry.metric_rules().FIELDS))
        selectors = 'JSON array length such as stdout.json[0].length (expected_stdout also works). '
        if version in (10, METRIC_PROMPT_VERSION):
            selectors = ('JSON scalar such as stdout.json["state"] or array length such as '
                         'stdout.json["items"].length or stdout.json[0].length. '
                         'Use up to four quoted member names or array indices. '
                         'Both sides must be selectors. Compare exit with expected_exit, or the same path under '
                         'stdout and expected_stdout, such as stdout.json["state"] and expected_stdout.json["state"]. '
                         'For an array use a scalar at an index or append .length, including in report. '
                         'Do not use literal numbers, booleans or text in place of selectors. '
                         'The selector true is available for compiled. ')
        coverage = ''
        if version == 11:
            coverage = ('Every check must pass for each correct public observation. '
                        'An absent value makes that check inconclusive. '
                        'Compare lengths when array sizes can vary and a correct result can be empty or short. '
                        'Use an item position in a check only if that item exists on both sides for every correct observation. ')
        return (f'Output one JSON object. Copy parent {parent} exactly. Use this shape:\n{encode(shape)}\n'
                'Propose a reusable development check that catches the observed defect and keeps correct controls. '
                f'Use 1–4 equality checks and 1–8 distinct report selectors. Selector names are {fields}, or a '
                f'{selectors}{coverage}'
                'Do not write code, use tools, or insert literal case values. Report values that could guide a later repair.\n'
                f'Public failure facts: {encode(feedback)}\nCurrent check: {encode(registry.policy(db, parent)["body"])}\n'
                f'Current measurements and observations: {encode(previous or {})}')
    content = (dict(items=['<one short instruction for similar tasks>']) if target == 'H' else
               dict(text='<one method for finding a useful execution strategy>'))
    shape = dict(parent=parent, hypothesis='<why the change should help and how to test it>',
                 bundle=dict(v=1, surface=registry.SLOTS[target], **content))
    need(type(version) is int and (version in (1, 2, 3, 4, 5, 6, 7, 9)
         or version == EXECUTOR_PROMPT_VERSION and target == 'H'), 'unsupported proposal prompt version')
    if version in (9, EXECUTOR_PROMPT_VERSION) and target == 'H':
        shape['hypothesis'] = '<short prediction>'
        if version == EXECUTOR_PROMPT_VERSION:
            shape['bundle']['items'] = ['<short reusable action>', '<short independent check>']
            requirements = ('Include parent, hypothesis, and bundle. Fill the two checklist items with one action and one verification. '
                            'Use at most 16 words or 45 Chinese characters for each item, and at most 256 UTF-8 bytes per item. '
                            'Keep authorization and tools. ')
        else:
            shape['bundle']['items'] = ['<one short action and its check>']
            requirements = ('Include parent, hypothesis, and bundle. Only replace the two short placeholders. '
                            'Use at most 256 UTF-8 bytes for the checklist item. Keep authorization and tools. ')
        header = json.dumps(shape, ensure_ascii=False, separators=(',', ':'))
        parent_bundle = encode(registry.policy(db, parent)['body'])
        prompt = (f'Output one JSON object. Copy parent {parent} exactly. Use this JSON shape:\n{header}\n'
                  f'{requirements}'
                  'Describe the behavior generically, without literal case names, inputs, or outputs.\n\n'
                  f'Observed development feedback:\n{encode(feedback)}\n'
                  f'Current executor checklist:\n{parent_bundle}')
        if previous:
            prompt += f'\nPrevious:\n{encode(previous)}'
        return prompt
    if version == 1:
        program = ('Return only one JSON object, without Markdown or surrounding text. '
                   f'Use this exact output shape {encode(shape)}. '
                   'Copy parent exactly. Replace the hypothesis and bundle placeholders with one reusable change. '
                   'Use feedback, parent_bundle and previous as inputs only. '
                   'For H, include at most eight short instructions. Preserve the given authorization and tools.')
    elif version in (3, 4, 5, 6, 7) and target == 'H':
        shape['hypothesis'] = '<one short prediction>'
        shape['bundle']['items'] = ['<one general action and its check>']
        if version == 6:
            shape['bundle']['items'] = ['<under 25 words: decision and check for both cases>']
            program = ('Return only this JSON object. Copy parent exactly. Fill hypothesis in one short sentence. '
                       'In items use under 25 words and generic input roles. State a decision with a check for both '
                       'a triggering and a contrasting input. Preserve the given permissions and tools.')
        elif version == 5:
            shape['hypothesis'] = '<short prediction distinguishing two contrasting inputs>'
            shape['bundle']['items'] = ['<one reusable decision and a check comparing both cases>']
            program = ('Return only the JSON below. Copy parent exactly and fill the two placeholders. '
                       'In items, identify both cases by their input roles and say how to compare their behavior on any similar task. '
                       'Keep original names, values and outputs in hypothesis. Keep the existing permissions and tools.')
        else:
            transfer = ('In items, describe a reusable decision and how to verify it. '
                        'Omit the failed task\'s names, literal inputs and expected outputs. '
                        if version in (4, 7) else '')
            length = ('Write the single item in under 25 words and at most 256 UTF-8 bytes. '
                      if version == 7 else '')
            program = ('Return only this JSON object. Copy parent exactly. Replace the two placeholders. '
                       'Use one short sentence each, without quoting the example. '
                       f'{transfer}{length}Keep the existing permissions and tools.')
        program += '\n'+json.dumps(shape, ensure_ascii=False, separators=(',', ':'))
    else:
        ordered = json.dumps(shape, ensure_ascii=False, separators=(',', ':'))
        scope = ('In H, describe a reusable decision and how to check it on new tasks. Use generic terms. '
                 'Keep the original command, flag names, test values and expected output in the hypothesis only. '
                 'Include at most eight short H instructions.'
                 if target == 'H' else 'In P, describe how to find and test useful execution strategies across new tasks.')
        program = ('Output one JSON object. Begin with the required parent field, copying its full value exactly. '
                   f'Follow this template: {ordered} '
                   'Include exactly three top-level keys in this order: parent, hypothesis, bundle. '
                   'Replace the hypothesis and bundle placeholders. Use feedback, parent_bundle and previous as inputs. '
                   f'{scope} Preserve the given authorization and tools.')
    return encode(dict(instruction=program, parent=parent, target=target, feedback=feedback,
                       parent_bundle=registry.policy(db, parent)['body'], previous=previous or {}))


def save_proposal(db, item, parsed, proof):
    content = registry.put_bundle(db, parsed['bundle'])
    binding = item['binding']
    parent, author = binding['parent'], item['frame']['proposal_id']
    proposal_id = digest(dict(ticket=item['id'], parent=parent, author=author, bundle=content, evidence=proof))
    db.execute('INSERT INTO proposal VALUES (?, ?, ?, ?, ?, ?, ?)',
               (proposal_id, binding['target'], parent, author, content, proof, time.time()))
    return proposal_id


def verify_feedback_settlement(db, config, item, observed):
    report, native, _ = verify_settlement(db, item, config)
    terminal = native['body']['terminal']
    need(report['complete_evidence'] and report['business'] is not None and terminal is not None
         and report['timely'] and terminal['observed'] <= observed['ended']
         and report['status'] != 'interrupted' and not report.get('fault'), 'feedback requires verified native settlement')
    if observed['regression']:
        need(report['outcome'] is False and report['business']['artifact'] == observed['artifact'],
             'counterexample requires the original failed delivery')


def metric_context(previous, observed, measurement, target):
    if measurement is None:
        return previous
    result = dict(previous or {}, development_check=measurement)
    if target == 'E':
        result['public_observations'] = observed['observations']
    return result


def method_revision(db, config, feedback_id, observed, author, epoch, until):
    """Resolve the actual adopted method and consumer behind an eligible failure."""
    scope = digest(config)
    origin = registry.ticket(db, observed['ticket'])
    binding = origin['binding']
    purpose = 'calibration' if config['mode'] == 'calibration' else 'active'
    if (origin['scope'] != scope or origin['purpose'] != purpose or origin['role'] != 'executor'
            or origin['run'] != observed['run'] or binding['active_p'] != author or binding['p_epoch'] != epoch
            or not origin['created'] <= observed['failed'] <= min(origin['expires'], observed['ended'])
            or observed['ended'] > until):
        return None
    used = registry.policy(db, origin['frame']['proposal_id'])
    if used['author'] != author:
        return None
    activation = registry.adoption(db, scope, 'H', used['id'], origin['created'])
    if activation is None:
        return None
    withdrawal = db.execute(
        "SELECT id FROM event WHERE kind='withdraw' AND json_extract(body,'$.scope')=? "
        "AND json_extract(body,'$.feedback')=? AND created<=?",
        (scope, feedback_id, until)).fetchone()
    if observed['regression'] and withdrawal is None:
        return None
    admission = None
    if author != registry.seed('P'):
        admission = registry.adoption(db, scope, 'P', author, origin['created'])
        if admission is None or admission['created'] > activation['created']:
            return None
    if config['mode'] == 'live':
        if not db.execute('SELECT 1 FROM settlement WHERE ticket=?', (origin['id'],)).fetchone():
            return None
        verify_feedback_settlement(db, config, origin, observed)
    prior = dict(source_h=used['body'], prior_trial=decode((admission or activation)['body'])['summary'])
    if withdrawal is not None:
        prior['regression'] = {key: observed[key] for key in ('check', 'input', 'expected', 'actual')}
    references = dict(delivery=origin['id'], H=used['id'], h_activation=activation['id'],
                      p_activation=admission['id'] if admission else None,
                      withdrawal=withdrawal['id'] if withdrawal else None)
    return references, prior


def verify_learning_source(db, item, config):
    scope, binding = item['scope'], item['binding']
    feedback_id = binding['feedback']
    observed = feedback_body(read(db, feedback_id, scope), config)
    need(observed['ended'] <= item['created'], 'feedback settled after dispatch')
    row = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                       ('send-'+item['id'], 'proposal-sending'), 'learning dispatch')
    need(decode(row['body']) == dict(ticket=item['id'], feedback=feedback_id, frame=item['frame'],
                                   binding=binding, expires=item['expires']) and item['created'] <= row['created'],
         'learning dispatch differs')
    if 'service' in binding:
        service = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                               (binding['service'], 'background-started'), 'installation background service')
        dispatch = registry.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                                ('auto-'+item['id'], 'background-dispatch'), 'installation background dispatch')
        need(decode(service['body'])['scope'] == scope and service['created'] <= item['created']
             and decode(dispatch['body']) == dict(scope=scope, ticket=item['id'], service=binding['service'],
                                                  feedback=feedback_id), 'installation dispatch differs')
        if config['mode'] == 'live' and 'pilot' not in config:
            verify_feedback_settlement(db, config, registry.ticket(db, observed['ticket']), observed)
    previous = {}
    if 'revision' in binding:
        revision = method_revision(db, config, feedback_id, observed, item['frame']['proposal_id'],
                                   item['frame']['epoch'], item['created'])
        need(binding['target'] == 'P' and revision is not None and binding['revision'] == revision[0],
             'proposal did not use an eligible adopted method and fresh failure')
        previous = revision[1]
    if 'pilot' in config:
        origin = registry.ticket(db, observed['ticket'])
        source = registry.verify_pilot_origin(db, config, origin)
        verify_feedback_settlement(db, config, origin, observed)
        slot = dict(source, stage='generation', arm=binding['target'], attempt=0)
        seconds, tokens = registry.allowance(config, 'generation', None)
        need(source['stage'] == 'delivery' and source['source'] == observed['source']
             and slot in config['pilot']['positions'] and binding['pilot_position'] == slot
             and binding['max_tokens'] == tokens and item['expires'] == item['created']+seconds
             and item['expires'] <= config['pilot']['until'] and (binding['target'] != 'P' or 'revision' in binding),
             'generation is outside the frozen pilot position')
    if 'metric' in binding or 'observations' in observed:
        origin = registry.ticket(db, observed['ticket'])
        measurement = registry.metric_rules().feedback(registry, db, origin, observed)
        need(measurement == binding.get('metric'), 'development measurements differ from the pinned check')
        previous = metric_context(previous, observed, measurement, binding['target'])
    if binding['target'] == 'E':
        plan = binding['metric_plan']
        enrollment = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                                  ('metric-plan-'+plan, 'metric-plan'), 'development check qualification plan')
        reserved = registry.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                                ('metric-assigned-'+plan, 'metric-assigned'), 'development check reservation')
        frozen = judge_body(read(db, plan, scope), config, 'metric-plan', 'parent groups max_ns until')
        need(enrollment['created'] <= item['created'] < frozen['until'] and measurement['misses']
             and binding['parent'] == measurement['version'] == frozen['parent']
             and decode(reserved['body']) == dict(scope=scope, ticket=item['id']), 'development check plan differs')
    failure = {key: observed[key] for key in FAILURE_FACTS}
    need(binding['prompt'] == proposal_prompt(db, binding['parent'], binding['target'], failure, previous,
                                              version=binding.get('prompt_version', 1)),
         'learning prompt differs from the archived feedback and parent')


def study_search_arms(mode, batch):
    if mode == 'deployment-training':
        return ('C', 'D') if batch == 'deployment-pair' else ('C',)
    if batch not in ('p1', 'p2'):
        return ()
    if mode == 'screen':
        return ('P2',)
    if mode in ('parent-pair', PILOT_PARENT_PAIR):
        return ('P1', 'P2')
    return ('P0', 'P1') if batch == 'p1' else ('P0', 'P1', 'P2', 'Q')


def study_search_record(db, scope, plan_id, group_id):
    registry.identity(plan_id, registry.SHA, 'study plan')
    enrollment = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                              ('study-'+plan_id, 'study-preregistered'), 'study enrollment')
    need(decode(enrollment['body'])['profile'] == scope, 'study profile differs')
    plan = read(db, plan_id, scope)['body']
    if plan['kind'] == 'deployment-plan':
        source = read(db, plan['feedback'], scope)['body']['source']
        group = dict(id=plan['group'], batch='deployment-pair' if plan['method'] else 'deployment-single', development=source)
        need(group['id'] == group_id, 'unknown deployment training group')
        return dict(mode='deployment-training', methods={'C': registry.seed('P'), 'D': plan['method']},
                    settings=plan['settings'], until=plan['until']), group, enrollment['created']
    group = next((entry for entry in plan['groups'] if entry['id'] == group_id), None)
    need(group is not None and study_search_arms(plan['mode'], group['batch']), 'unknown proposer study group')
    return plan, group, enrollment['created']


def study_search_setup(db, scope, plan_id, group_id):
    setup_id = 'study-search-open-'+digest((plan_id, group_id))
    opened = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                          (setup_id, 'study-search-opened'), 'opened proposer study group')
    saved = decode(opened['body'])
    need(saved['scope'] == scope and saved['group'] == group_id and saved['plan'] == plan_id,
         'proposer study setup differs')
    return saved, opened['created']


def verify_pilot_child(db, scope, parent, candidate):
    proof = trace_lineage(db, candidate)[0]
    need(proof['kind'] == 'proposed' and proof['scope'] == scope and proof['parent'] == proof['author'] == parent
         and proof.get('revision', {}).get('p_activation') is not None, 'pilot child lacks the adopted-parent generation proof')
    return proof


def verify_search_author(db, item, config, author):
    binding, scope = item['binding'], item['scope']
    plan_id, group_id, arm, attempt = (binding[key] for key in ('plan', 'group', 'arm', 'attempt'))
    position = digest((plan_id, group_id, arm, attempt))
    launched = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                            ('search-attempt-'+position, 'search-sending'), 'search position')
    need(decode(launched['body']) == dict(ticket=item['id'], binding=binding) and item['entry'] == position,
         'search dispatch identity differs')
    if item['purpose'] == 'study-search':
        setup, opened = study_search_setup(db, scope, plan_id, group_id)
        plan, group, registered = study_search_record(db, scope, plan_id, group_id)
        role = 'decoy' if arm == 'Q' else 'development'
        seconds, tokens = registry.allowance(config, 'search', (120, 6000))
        need(arm in study_search_arms(plan['mode'], group['batch']) and attempt in (0, 1)
             and author == plan['methods']['P2' if arm == 'Q' else arm]
             and binding['feedback'] == setup['feedback'][role] and binding['parent'] == setup['reference']
             and binding['target'] == 'H' and binding['max_tokens'] == tokens and binding['settings'] == plan['settings']
             and item['expires']-item['created'] <= seconds and registered <= opened <= item['created'] <= launched['created'],
             'study proposal does not match the frozen arm')
        opening = judge_body(read(db, setup['evidence'], scope), config, 'study-search-open',
                             'plan group development decoy')
        need((opening['plan'], opening['group']) == (plan_id, group_id)
             and digest(opening[role]['packet']) == binding['feedback'], 'study feedback differs from opening')
        if plan['mode'] == 'deployment-training':
            charge = registry.row(db, 'SELECT body FROM event WHERE id=?',
                                  ('deployment-charge-'+position,), 'deployment proposal reservation')
            need(decode(charge['body']) == dict(plan=plan_id, payers=[arm], seconds=120, tokens=6000)
                 and item['expires'] <= plan['until'], 'deployment proposal allowance differs')
        adopted_method = author
        if plan['mode'] == PILOT_PARENT_PAIR:
            need('pilot' in config, 'pilot comparison requires a frozen pilot plan')
            adopted_method = plan['methods']['P1']
            if arm == 'P2':
                verify_pilot_child(db, scope, adopted_method, author)
        if config['mode'] != 'calibration' and adopted_method != registry.seed('P'):
            adoption = registry.row(db, "SELECT created FROM event WHERE kind='activate' AND json_extract(body,'$.scope')=? "
                                    "AND json_extract(body,'$.P')=? AND created<=? ORDER BY created DESC LIMIT 1",
                                    (scope, adopted_method, registered), 'preregistered proposer adoption')
            need(not db.execute("SELECT 1 FROM event WHERE kind='withdraw' AND json_extract(body,'$.scope')=? "
                                "AND json_extract(body,'$.from_proposal')=? AND created>? AND created<=? LIMIT 1",
                                (scope, adopted_method, adoption['created'], launched['created'])).fetchone(),
                 'study proposer was withdrawn before launch')
        reference, source_id = setup['reference'], group[role]
    else:
        opened = registry.row(db, 'SELECT * FROM qualification_plan WHERE id=? AND scope=?',
                          (plan_id, scope), 'search plan')
        plan = judge_body(read(db, opened['evidence'], scope), config, 'gate-plan',
                          'proposal parent protocol sources groups reference')
        group = next((group for group in plan['groups'] if group['id'] == group_id), None)
        need(arm in ('parent', 'candidate') and group is not None and attempt in (0, 1)
             and opened['created'] <= item['created'] <= launched['created']
             and binding['parent'] == plan['reference'] and binding['target'] == 'H'
             and author == plan['parent' if arm == 'parent' else 'proposal'], 'search author or group differs')
        reference, source_id = plan['reference'], group['development']
    source = judge_body(read(db, binding['feedback'], scope), config, 'search-feedback',
                        'plan group source check contract input expected actual')
    need((source['plan'], source['group'], source['source']) == (plan_id, group_id, source_id),
         'search received another development case')
    feedback = {key: source[key] for key in ('check', 'contract', 'input', 'expected', 'actual')}
    need(binding['prompt'] == proposal_prompt(db, reference, 'H', feedback, version=binding.get('prompt_version', 1)),
         'search prompt differs')
    if 'pilot' in config:
        slot = dict(stage='search', group=group_id, arm=arm, attempt=attempt, source=source_id, request=digest(feedback))
        seconds, tokens = registry.allowance(config, 'search', None)
        need(slot in config['pilot']['positions'] and binding['pilot_position'] == slot and binding['max_tokens'] == tokens
             and item['expires'] == item['created']+seconds and item['expires'] <= config['pilot']['until'],
             'search assignment is outside the frozen pilot position')
        proof = registry.row(db, 'SELECT body FROM event WHERE id=? AND kind=?',
                             ('pilot-search-'+scope+'-'+digest(slot), 'pilot-search'), 'frozen search reservation')
        need(decode(proof['body']) == dict(ticket=item['id']), 'frozen search reservation differs')
    return dict(kind='search', plan=plan_id, group=group_id, arm=arm, attempt=attempt)


def trace_lineage(db, proposal_id):
    """Verify exact authorship from the original response, through every parent."""
    result, pending, seen = [], [proposal_id], set()
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        item = registry.policy(db, ref)
        parent, author, origin = (item[key] for key in ('parent', 'author', 'evidence'))
        entry = dict(proposal=ref, parent=parent, author=author, bundle=item['bundle'], origin=origin)
        if origin is None:
            entry['kind'] = 'seed' if ref == registry.seed(item['slot']) else 'manual-calibration'
            need(parent is None and author is None or entry['kind'] == 'manual-calibration' and author is None,
                 'non-seed proposal has no original evidence')
        else:
            source = registry.row(db, 'SELECT ticket, scope FROM evidence WHERE digest=?', (origin,), 'proposal origin')
            ticket = registry.ticket(db, source['ticket'])
            config = registry.descriptor(db, ticket['scope'])
            packet = read(db, origin, ticket['scope'])
            report = analyze(ticket, config, packet)
            expected = dict(ticket=ticket['id'], parent=parent, author=author, bundle=item['bundle'], evidence=origin)
            need(ticket['role'] == 'proposer' and ref == digest(expected), 'proposal origin differs')
            value = parse_proposal_reply(db, ticket, report)
            finished = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                                    ('proposal-'+ticket['id'], 'proposal-finished'), 'accepted proposal')
            need(decode(finished['body']) == dict(evidence=origin, proposal=ref, error=None, tokens=report['tokens'])
                 and ticket['created'] <= item['created'] <= finished['created'], 'proposal settlement differs')
            need(value['parent'] == ticket['binding']['parent'] == parent
                 and ticket['frame']['proposal_id'] == author
                 and item['body'] == value['bundle'], 'proposal author, parent or original bytes differ')
            entry.update(kind='calibration' if report['calibration'] else 'proposed', ticket=ticket['id'], scope=ticket['scope'],
                         input=ticket['binding']['prompt'], output=report['raw_reply'], tokens=report['tokens'],
                         attempts=len(report['attempts']), seconds=packet['body']['terminal']['observed']-ticket['created'],
                         upstream=report['attempts'][0]['upstream'], qualification=None)
            if 'wire' in report['attempts'][0]:
                entry['wire'] = report['attempts'][0]['wire']
            if ticket['purpose'] in ('gate-search', 'study-search'):
                entry['kind'] = 'qualification-draft'
                entry['qualification'] = verify_search_author(db, ticket, config, author)
            elif 'pilot' in config or any(key in ticket['binding'] for key in ('revision', 'service', 'metric')):
                verify_learning_source(db, ticket, config)
                if 'revision' in ticket['binding']:
                    entry['revision'] = ticket['binding']['revision']
                if 'service' in ticket['binding']:
                    entry['service'] = ticket['binding']['service']
                if 'metric' in ticket['binding']:
                    entry['development_check'] = ticket['binding']['metric']
            if ticket['purpose'] == 'learning' and author != registry.seed('P'):
                used_scope = ticket['scope']
                admit_scope = registry.deployed_qualification(db, used_scope, 'P', author, ticket['created']) or used_scope
                qualification = registry.row(db, 'SELECT * FROM qualification WHERE scope=? AND proposal=?',
                                             (admit_scope, author), 'author qualification')
                packet = read(db, qualification['evidence'], admit_scope)
                judgement = trusted(packet, config['witnesses']['judge'], report['calibration'])
                gate = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                                    ('qualified-'+judgement['plan'], 'gate-result'), 'author gate result')
                gate_result = decode(gate['body'])
                need(judgement['kind'] == 'gate-result' and judgement['profile'] == admit_scope
                     and gate_result['proposal'] == author and gate_result['passed'] is True
                     and gate_result['evidence'] == qualification['evidence'] and gate['created'] <= ticket['created'],
                     'author qualification was not valid before proposal')
                if ticket['binding']['trial_method']:
                    need(item['slot'] == 'H' and ticket['expires'] <= qualification['expires'],
                         'an unadopted or expired proposer cannot take this trial')
                    source_kind, adopt = 'trial', None
                else:
                    adopt = registry.adoption(db, used_scope, 'P', author, ticket['created'])
                    need(adopt is not None, 'unknown adoption before proposal')
                    withdrawn = db.execute("SELECT 1 FROM event WHERE kind='withdraw' AND "
                                           "json_extract(body,'$.scope')=? AND json_extract(body,'$.from_proposal')=? "
                                           "AND created>? AND created<=?",
                                           (ticket['scope'], author, adopt['created'], item['created'])).fetchone()
                    need(not withdrawn, 'author withdrawn before proposal completed')
                    source_kind = 'adopted'
                entry['qualification'] = dict(evidence=qualification['evidence'], kind=source_kind,
                                              admission=adopt['id'] if adopt else None)
        result.append(entry)
        pending.extend(value for value in (parent, author) if value is not None)
    return result


def verify_settlement(db, item, config):
    item_policy = registry.policy(db, item['frame']['proposal_id'])
    need(item_policy['body'] == item['frame']['bundle'], 'pinned bundle differs')
    ledger = registry.row(db, 'SELECT * FROM settlement WHERE ticket=?', (item['id'],), 'settlement')
    saved = decode(ledger['report'])
    need(saved['evidence']['host'] == ledger['evidence'] and saved['proposal'] == item['frame']['proposal_id']
         and all(saved[key] == item[key] for key in ('run', 'scope')) and saved['ticket'] == item['id'],
         'settlement identity differs')
    host_packet = read(db, ledger['evidence'], item['scope'])
    judge_ref = saved['evidence']['judge']
    judge_packet = read(db, judge_ref, item['scope']) if judge_ref else None
    report = analyze(item, config, host_packet, judge_packet)
    for key, value in report.items():
        if key != 'qualified_consumption':
            need(value == saved[key], 'settled report differs: '+key)
    verified = report['qualified_consumption'] and saved['policy_current']
    need(verified == saved['qualified_consumption'], 'settled qualification differs')
    return saved, host_packet, judge_packet


def verify_evaluation(db, scope, ticket_id):
    item = registry.ticket(db, ticket_id)
    need(item['purpose'] == 'evaluation' and item['role'] == 'executor' and item['scope'] == scope,
         'expected an isolated evaluation ticket for this scope')
    config = registry.descriptor(db, scope)
    ref = item['binding']['evaluation']
    grant = evaluation_grant(read(db, ref, scope), config)
    position = registry.evaluation_position(grant)
    def event_record(prefix, kind, payload):
        event = registry.row(db, 'SELECT body, created FROM event WHERE id=? AND kind=?',
                             (prefix+position, kind), kind)
        need(decode(event['body']) == payload, 'evaluation event differs')
        return event['created']

    issued = event_record('evaluation-', 'evaluation-authorized', dict(grant=ref, project=grant['project'], scope=scope))
    event_record('evaluation-run-', 'evaluation-bound', dict(ticket=ticket_id, grant=ref))
    if 'pilot' in config:
        slot = {key: grant[key] for key in registry.PILOT_KEYS}
        permit = registry.row(db, 'SELECT created, body FROM event WHERE id=? AND kind=?',
                              ('pilot-evaluation-'+scope+'-'+digest(slot), 'pilot-evaluation'), 'frozen evaluation permit')
        need(decode(permit['body']) == dict(grant=ref, project=grant['project'], scope=scope),
             'frozen evaluation permit differs')
    binding = item['binding']
    start = registry.number(binding['origin_epoch'], 'evaluation entry time')
    need(binding['project'] == grant['project'] and binding['request_sha'] == grant['request']
         and binding.get('settings') == grant.get('settings')
         and item['frame']['proposal_id'] == grant['proposal'] and issued <= start <= item['created']
         and item['created'] < item['expires'] <= min(start+grant['seconds'], grant['until']),
         'evaluation ticket or original deadline differs from reservation')
    saved, host_packet, judge_packet = verify_settlement(db, item, config)
    terminal = host_packet['body']['terminal']
    finished = max(start, terminal['observed'] if terminal else start,
                   judge_packet['body']['at'] if judge_packet else start,
                   *(a['done'] or a['sent'] for a in saved['attempts']))
    need(all(start <= a['sent'] for a in saved['attempts']) and finished <= time.time(),
         'evaluation timestamps differ from observed entry')
    within = finished-start <= grant['seconds'] and saved['tokens'] is not None and saved['tokens'] <= grant['tokens']
    # A transport failure or externally interrupted run cannot give the other
    # arm a win. A witnessed model limit is an attributable failed attempt.
    attributable = saved['status'] == 'success' or saved.get('fault') == 'model-limit'
    known = saved['complete_evidence'] and saved['outcome'] is not None and within and attributable
    judged = saved['business']
    attempts = [{key: attempt[key] for key in ('id', 'kind', 'sent', 'done', 'upstream', 'request', 'response', 'tokens')}
                for attempt in saved['attempts']]
    result = dict(grant=grant, issued=issued, ticket=ticket_id, run=item['run'], session=item['session'],
                entry=start, finished=finished, seconds=finished-start, tokens=saved['tokens'], attempts=attempts,
                human_seconds=judged['human_seconds'] if judged else None,
                behavior_checks=judged.get('behavior_checks', {}) if judged else {},
                passed=saved['outcome'] if known else None, critical=judged['critical'] if judged else False,
                artifact=judged['artifact'] if judged else None,
                host=saved['evidence']['host'], judge=saved['evidence']['judge'],
                attempt_ids=[a['upstream'] for a in saved['attempts'] if a['upstream']])
    if judged and 'delivery_cost' in judged:
        result['delivery_cost'] = judged['delivery_cost']
    return result


def verify_delivery(project_id, ticket_id):
    """Recalculate recorded delivery from immutable evidence references."""
    with registry.catalog(project_id) as db:
        item = registry.ticket(db, ticket_id)
        config = registry.descriptor(db, item['scope'])
        saved, _, _ = verify_settlement(db, item, config)
        lineage = trace_lineage(db, item['frame']['proposal_id'])
        return dict(saved, policy_current_now=current(db, item), lineage=lineage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for operation in ('inspect', 'settle'):
        use = commands.add_parser(operation)
        use.add_argument('project')
        use.add_argument('ticket')
        use.add_argument('observation', type=Path)
        use.add_argument('--judge', type=Path)
    check = commands.add_parser('verify')
    check.add_argument('project_id')
    check.add_argument('ticket')
    check.add_argument('--evaluation', action='store_true', help='verify the paired position and its scorable outcome')
    history = commands.add_parser('lineage')
    history.add_argument('project_id')
    history.add_argument('proposal')
    args = parser.parse_args()
    if args.action in ('inspect', 'settle'):
        packet = decode(args.observation.read_bytes())
        judge = decode(args.judge.read_bytes()) if args.judge else None
        if args.action == 'settle':
            result = settle(args.project, args.ticket, packet, judge)
        else:
            reg = registry.configured(args.project)
            need(reg is not None, 'project is not registered')
            with registry.catalog(reg['id']) as db:
                item = registry.ticket_in_project(db, reg, args.ticket)
                result = analyze(item, registry.descriptor(db, item['scope']), packet, judge)
    elif args.action == 'verify' and args.evaluation:
        with registry.catalog(args.project_id) as db:
            item = registry.ticket(db, args.ticket)
            result = verify_evaluation(db, item['scope'], args.ticket)
    elif args.action == 'verify':
        result = verify_delivery(args.project_id, args.ticket)
    else:
        with registry.catalog(args.project_id) as db:
            result = trace_lineage(db, args.proposal)
    print(encode(result))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print('RSI EVIDENCE: ' + str(exc), file=sys.stderr)
        sys.exit(4)
