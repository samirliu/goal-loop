#!/usr/bin/env python3
"""Bind a single stock desktop goal turn to its independently captured Messages."""
import argparse
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE/(name+'.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


relay = load('rsi_messages_relay')
desktop = load('rsi_desktop_smoke')
r, receipt = relay.r, relay.receipt


def terminal(journal, attempts, logged, prompt):
    sends = [row for row in journal if row['direction'] == 'sent' and row['event']['type'] == 'user_message']
    if len(sends) != 1 or sends[0]['event']['content'] != prompt or not attempts:
        return None
    sent = sends[0]['at']
    events = [row for row in journal if row['direction'] == 'received' and row['at'] >= sent]
    completions = [row['at'] for row in events if row['event']['type'] == 'message_complete']
    if len(completions) != 1 or any(row['event']['type'] == 'error' for row in events):
        return None
    observed = completions[0]
    if not all(a['upstream'] and a['done'] is not None and sent <= a['sent'] <= a['done'] <= observed for a in attempts):
        return None
    final = attempts[-1]
    response = final['response'] or {}
    reply = relay.adapter.result_text(response)
    if final['kind'] != 'business' or not reply or not response.get('id'):
        return None
    rows = [entry for entry in logged if entry['message'] == response['id']
            and entry['reply_sha256'] == r.sha(reply)
            and entry['within_ticket_deadline'] and final['sent'] <= entry['at'] <= observed]
    if len(rows) != 1:
        return None
    return dict(id=rows[0]['event'], status='success', observed=observed, result=reply)


def registered_terminal(root, package, transcript, snapshot, journal, attempts, prompt):
    path = root/'.goal/evidence/host/desktop-delivery.json'
    if not path.is_file() or not attempts:
        return None
    delivery = desktop.from_package(package, 'goal_delivery')
    record = delivery.current(root)
    if (not record or record['state'] not in ('completed', 'blocked', 'needs-resume')
            or record['run'] != snapshot['goal']['run']
            or Path(record['turn']['transcript']).resolve() != transcript.resolve()
            or record['turn']['prompt'] != prompt):
        return None
    native = delivery.terminal(root, record)
    if not native or native != record['native'] or native['session'] != snapshot['goal']['session']:
        return None
    response = attempts[-1]['response'] or {}
    reply = relay.adapter.result_text(response)
    if reply is None or delivery.final_text(reply) != native['reply_sha256']:
        return None
    matches = [row for row in delivery.native_rows(transcript) if row.get('uuid') == native['assistant']]
    if len(matches) != 1 or matches[0].get('message', {}).get('id') != response.get('id'):
        return None
    logged = dict(event=native['assistant'], at=delivery.timestamp(matches[0]['timestamp']),
                  within_ticket_deadline=native['at'] <= snapshot['ticket']['expires'],
                  message=response['id'], reply_sha256=r.sha(reply))
    return terminal(journal, attempts, [logged], prompt)


def observe_registered(root, package, session, env, grade):
    """Judge the saved artifact as soon as the installed host records its terminal."""
    delivery = desktop.from_package(package, 'goal_delivery')
    record = delivery.current(root)
    r.need(record and record['state'] in ('completed', 'blocked', 'needs-resume')
           and record['turn']['session'] == session and record.get('native')
           and delivery.terminal(root, record) == record['native'], 'original registered terminal is not available')
    deadline = record['deadline']
    r.need(time.time() < deadline, 'original registered deadline has elapsed')
    files = record['last_files']
    before = delivery.host.crew.scope_digest(root, files)
    r.need(before == files and all(before.values()), 'saved files differ from the original Stop observation')
    # The judge receives captured bytes. It confirms their identity again after
    # the verdict so a late write cannot be associated with this native result.
    artifact = {name: (root/name).read_bytes() for name in files}
    hashes = {name: r.sha(content) for name, content in artifact.items()}
    r.need(hashes == {name: value[1] for name, value in before.items()}, 'artifact changed during capture')
    gate = record.get('gate')
    if record['state'] != 'completed':
        report = record.get('verified') or {}
        r.need(report.get('result') == 2 and re.fullmatch(
            r'GATE: NO-GO reason=verify-failures:fail=[1-9][0-9]* broken=0\s*', report.get('stderr', '')),
            'original Gate did not record a behavioral failure')
        result = subprocess.run([sys.executable, '-I', package/'scripts/goal_context.py', 'receipt', root],
                                env=env, cwd=root, text=True, capture_output=True,
                                timeout=max(0.001, deadline-time.time()))
        r.need(result.returncode == 2, 'original rejection receipt is unavailable')
        gate = r.decode(result.stdout)
        r.need(gate['completion_verified'] is False and gate['checks']['audit']['result'] == 0,
               'original rejection has an unresolved audit')
    else:
        r.need(gate and gate['completion_verified'] is True, 'original completion receipt is unavailable')
    verdict = grade(artifact, max(0, deadline-time.time()))
    at = time.time()
    r.need(at <= deadline and record == delivery.current(root)
           and before == delivery.host.crew.scope_digest(root, files),
           'independent judgment is late or the original delivery changed')
    frame = (record.get('policy') or {}).get('frame') or {}
    return dict(run=record['run'], session=session, ticket=frame.get('ticket'), at=at,
                deadline=deadline, artifact=r.digest(hashes), verdict=verdict, gate=gate)


def attempt_limit_terminal(journal, attempts, log, logged, prompt):
    """Link a single witnessed cap refusal to the same conversation's native failure."""
    refusals = log['refusals']
    if (log['stop'] is not None or len(refusals) != 1 or len(attempts) != log['attempt_limit']
            or refusals[0]['reason'] != 'physical attempt limit reached' or not attempts):
        return None
    sends = [row for row in journal if row['direction'] == 'sent' and row['event']['type'] == 'user_message']
    if len(sends) != 1 or sends[0]['event']['content'] != prompt:
        return None
    sent, refused = sends[0]['at'], refusals[0]['at']
    events = [row for row in journal if row['direction'] == 'received' and row['at'] >= sent]
    errors = [row for row in events if row['event']['type'] == 'error']
    complete = [row for row in events if row['event']['type'] == 'message_complete']
    if (len(errors) != 1 or len(complete) != 1 or not sent <= refused <= errors[0]['at'] <= complete[0]['at']
            or attempts[-1]['kind'] != 'business'
            or not all(a['upstream'] and a['done'] is not None and (a['response'] or {}).get('stop_reason')
                       and sent <= a['sent'] <= a['done'] <= refused for a in attempts)):
        return None
    error = errors[0]['event']
    message = error.get('message')
    if not isinstance(message, str) or not message.startswith('API Error: 400 '):
        return None
    matches = [row for row in logged if row['event'] == error.get('transcriptMessageId')
               and refused-0.001 <= row['at'] <= errors[0]['at'] and row['text'] == message]
    if len(matches) != 1:
        return None
    return dict(id=matches[0]['event'], status='failure', observed=complete[0]['at'], result=message)


def index(root, package, transcript, archive):
    capture = (archive/'capture').resolve(strict=True)
    submission = r.decode((archive/'turn-request.json').read_bytes())
    request = submission['prompt']
    journal_path = archive/'native-ws.jsonl'
    journal = [r.decode(line) for line in journal_path.read_bytes().splitlines()]
    snapshot = desktop.inspect(root, package, transcript, expected_goal=request)
    log = relay.closed_log(capture)
    entry = snapshot['transcript']
    if not ((snapshot['goal'] or {}).get('matches_frozen_request') and entry is not None
            and entry['entry_return'] is not None):
        events = [row['event'] for row in journal if row['direction'] == 'received']
        tool_ids = {event['toolUseId'] for event in events if event['type'] == 'tool_use_complete'
                    and event.get('toolName') == 'Bash' and isinstance(event.get('toolUseId'), str)
                    and (event.get('input') or {}).get('command') == submission.get('command')}
        error = next((event for event in events if event['type'] == 'tool_result' and event.get('isError') is True
                      and event.get('toolUseId') in tool_ids), None)
        if error is not None:
            raise ValueError('the frozen entry failed: '+str(error.get('content', 'no detail'))[:500])
        raise ValueError('the conversation lacks a unique return for the frozen entry at '+snapshot['stage'])
    returned = entry['entry_return']
    kinds, attempts = {}, []
    session = snapshot['goal']['session']
    for row in log['attempts']:
        raw = row['raw']
        attempt = receipt.attempt(capture, dict(raw, kind='business'))
        bound = relay.adapter.messages_session(attempt['request'], session)
        kind = ('bootstrap' if raw['sent'] < returned['at'] else 'business') if bound is True else 'auxiliary'
        kinds[raw['id']] = kind
        attempts.append(dict(attempt, kind=kind))
    isolation = archive/'isolation.json'
    options = r.decode(isolation.read_bytes()) if isolation.is_file() else {}
    if options.get('guarded_entry'):
        results = [row['event'] for row in journal if row['direction'] == 'received' and row['event']['type'] == 'tool_result']
        entries = [i for i, result in enumerate(results) if result.get('toolUseId') == returned['call']
                   and result.get('isError') is False]
        r.need(len(entries) == 1 and all(result.get('isError') is True for result in results[:entries[0]]),
               'a guarded run needs one original entry return and no successful early tool use')
    frozen_tools = options.get('tools')
    if frozen_tools is not None:
        r.need(all(a['request'] is not None and sorted(t['name'] for t in a['request'].get('tools', ()))
                   == sorted(frozen_tools) for a in attempts if a['kind'] != 'auxiliary'),
               'actual native tool list differs from the frozen trial')
    effort = options.get('effort')
    if effort is not None:
        r.need(all(a['request'] is not None and a['request'].get('output_config', {}).get('effort') == effort
                   for a in attempts if a['kind'] != 'auxiliary'), 'actual native effort differs from the frozen trial')
    end = terminal(journal, attempts, returned['logged_end_turn'], request)
    if end is None:
        end = registered_terminal(root, package, transcript, snapshot, journal, attempts, request)
    limited = attempt_limit_terminal(journal, attempts, log, returned['logged_api_errors'], request) if end is None else None
    coverage = (not entry['partial_last_line'] and (end is not None or limited is not None) and log['stop'] is None
                and (not log['refusals'] or limited is not None) and 'auxiliary' not in kinds.values())
    metadata = dict(v=1, profile=snapshot['profile'], ticket=snapshot['ticket']['id'], run=snapshot['goal']['run'],
                    session=session, coverage=coverage, terminal=end or limited, kinds=kinds)
    if limited is not None:
        metadata['fault'] = 'model-limit'
    indexed = relay.make_index(log, metadata)
    relay.verify_executor_capture(log, capture, root, indexed)
    return indexed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('project', 'package', 'transcript', 'archive'):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    args = parser.parse_args()
    try:
        print(r.encode(index(args.project, args.package, args.transcript, args.archive)))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print('RSI DESKTOP RECEIPT: '+str(exc), file=sys.stderr)
        sys.exit(4)
