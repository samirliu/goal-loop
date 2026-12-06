"""Reproduce v23 architecture observations using the repository's isolated fixtures."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'scripts')]
import goal_context as context
import test_context_submit as ordinary
import test_rsi_policy as policy


def entry_observation():
    registry = policy.Registry()
    entry = ordinary.ContextEntry()
    with ExitStack() as cleanup:
        registry.setUp()
        cleanup.callback(registry.doCleanups)
        entry.setUp()
        cleanup.callback(entry.doCleanups)
        cleanup.enter_context(patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(registry.base / 'claude')))
        os.environ.pop('GOAL_LOOP_RELEASE_INTAKE', None)
        project = entry.f.project.resolve()
        policy.r.register(project, policy.profile(policy.host.NATIVE), registry.registration['id'])
        rule = 'Inspect the original answer before repeating its check.'
        policy.r.stage_demo(project, policy.h(rule))
        entry.native_hook('UserPromptSubmit', prompt='/goal-loop Read the answer.')
        prompt, = (entry.f.state / 'evidence/host').glob('prompt-*.json')
        transcript = json.loads(prompt.read_bytes())['payload']['native_transcript']
        answer = project / 'answer'
        answer.write_text('42')
        call = dict(tool_name='Read', tool_use_id='audit-read', tool_input=dict(file_path=str(answer)),
                    transcript_path=transcript)
        pre = entry.native_hook('PreToolUse', **call)
        post = entry.native_hook('PostToolUse', **call, tool_response=answer.read_text())
        run = json.loads((entry.f.state / 'runner.json').read_bytes())['run']

        def ticket_count():
            return sum(row['run'] == run and row['role'] == 'executor'
                       for row in policy.r.status(project)['tickets'])

        repeated = entry.native_hook('PostToolUse', **call, tool_response=answer.read_text())
        fast = dict(pre=pre, post=post, same_return_on_redelivery=repeated == post,
                    carries_calibration_rule=rule in post.get('hookSpecificOutput', {}).get('additionalContext', ''),
                    executor_tickets=ticket_count())
        command = [sys.executable, '-I', str(ROOT / 'scripts/goal_host.py'), 'enter', str(project), '--context']
        explicit = json.loads(subprocess.check_output(command))
        rules = explicit.get('_rsi', {}).get('bundle', {}).get('items', [])
        return dict(first_project_read=fast, explicit_entry=dict(same_run=explicit['host']['run'] == run,
                    carries_calibration_rule=rule in rules, executor_tickets=ticket_count()))


def history_observation():
    feedback = context.feedback
    cases = list('abcdefgh')
    run = 'a' * 32
    contract = 'b' * 64
    examples = []
    packets = []
    with TemporaryDirectory() as directory:
        path = Path(directory) / 'verification-feedback.json'
        for first in (8, 4):
            counts = [first, None, 8, 7, 6, 5]
            events = []
            for index, count in enumerate(counts):
                observed = None if count is None else dict(passed=[], cases={'AC-1': dict(all=cases, failed=cases[:count])})
                summary = feedback.evaluate(['AC-1'], [row['observation'] for row in events] + [observed])
                event = dict(id=f'{index + 1:032x}', source='tool', run=run, contract=contract,
                             at=index + 1, iteration=1, artifact=feedback.decision_digest(count),
                             controller=['claude', 'audit', 'active'], checks=['AC-1'], observation=observed,
                             trend=summary['trend'], action=summary['action'], open_checks=summary['open_checks'])
                feedback.freeze_decision(event, run=run, contract=contract, objective='Resolve all eight cases.',
                                         requirements=['AC-1: eight fixed cases'], previous=events)
                events.append(event)
            context.save_verification(path, run, contract, events)
            raw_packet = subprocess.check_output([sys.executable, '-B', str(ROOT / 'devtools/evaluate_delivery.py'),
                                                 'loop-decisions', str(path), '--decision', events[-1]['id']])
            packets.append(raw_packet)
            packet = json.loads(raw_packet)
            examples.append(dict(failure_counts=counts, action=events[-1]['action'], trend=events[-1]['trend'],
                                 prior_events_in_blind_packet=len(packet['previous']), before_sha256=packet['before_sha256']))
    return dict(examples=examples, same_final_blind_packet=packets[0] == packets[1])


def shadow_observation():
    fixture = policy.Registry()
    fixture.setUp()
    try:
        first, _ = fixture.start()
        fixture.failure(first)
        policy.learning.allow_learning(fixture.project, 120, 6000, 1, time.time() + 300)
        text = 'Inspect the failing example'
        candidate, _ = fixture.propose('H', policy.h(text + '.'), policy.r.seed('P'))
        scope = fixture.registration['scope']
        with policy.r.catalog(fixture.registration['id']) as db:
            origin = policy.evidence.trace_lineage(db, candidate)[0]
            source = policy.r.ticket(db, origin['ticket'])['binding']['feedback']
        groups = [policy.r.digest((candidate, index)) for index in range(8)]
        checks = {key: policy.r.digest(key) for key in ('trigger', 'action', 'gain', 'control')}
        observations = {}
        for name, output in [('identical', text), ('only_final_period_changed', text + '.')]:
            plan = fixture.judgement('gate-plan', proposal=candidate, parent=policy.r.seed('H'), protocol='f' * 64,
                                     sources=groups, behavior=checks,
                                     shadow=dict(feedback=source, parent_output=text, candidate_output=output))
            try:
                policy.learning.register_gate(fixture.project, plan)
                observations[name] = 'plan-registered'
            except ValueError as error:
                observations[name] = str(error)
        with policy.r.catalog(fixture.registration['id']) as db:
            head = policy.r.head(db, scope, 'H')
            observations['active_is_parent'] = head['active'] == policy.r.seed('H')
            observations['trial_open'] = head['trial'] is not None
        return observations
    finally:
        fixture.doCleanups()


def installed_observation(directory):
    saved = json.loads((directory/'result.json').read_bytes())
    project, archive = directory/'project', directory/'capture'
    with patch.dict(os.environ, HOME=str(directory/'home')):
        registration = policy.r.configured(project)
        with policy.r.catalog(registration['id']) as db:
            ticket = policy.r.ticket(db, saved['ticket'])
        ids = [row['id'] for row in policy.r.status(project)['tickets']
               if row['role'] == 'executor' and row['run'] == ticket['run']]
    transport = json.loads((archive/'transport.json').read_bytes())
    index, = [i for i, a in enumerate(transport['attempts']) if a['raw']['upstream'] == saved['upstream_response_id']]
    policy.r.need(index > 0, 'missing preceding native launch')
    attempt = transport['attempts'][index]
    previous = policy.wire.attempt(archive, dict(transport['attempts'][index-1]['raw'], kind='bootstrap'))
    raw = attempt['raw']
    wire = policy.wire.attempt(archive, dict(raw, kind='business'))
    request, response = wire['request'], wire['response']
    carrier = ticket['binding']['carrier']
    launch, = [call for call in policy.host.message_blocks(request, 'assistant', 'tool_use')
               if policy.host.read_launch(call, ticket)]
    original, = [call for call in previous['response']['content'] if policy.host.read_launch(call, ticket)]
    loaded = policy.host.executor_slot(request, launch['id'], ticket)
    policy.r.need(ids == [ticket['id']] and carrier == saved['carrier'] and loaded is True
                  and original == launch and ticket['id'] not in json.dumps(previous['request'])
                  and policy.host.messages_session(previous['request'], ticket['session']) is True
                  and policy.host.messages_session(request, ticket['session']) is True
                  and request['model'] == response['model'] == saved['model']
                  and raw['done'] and response.get('stop_reason') and attempt['http_status'] == 200
                  and saved['request_sha256'] == policy.r.sha((archive/raw['request_file']).read_bytes())
                  and ticket['frame']['bundle']['items'] == [saved['rule']], 'native receipt mismatch')
    return dict(run=ticket['run'], executor_tickets=len(ids), carrier=carrier['tool_name'], loaded=loaded,
                model=response['model'], request=raw['request_file'], response=raw['response_file'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installed-proof', type=Path, help='recheck a captured ordinary-entry calibration')
    args = parser.parse_args()
    result = (installed_observation(args.installed_proof) if args.installed_proof else
              dict(registered_ordinary=entry_observation(), blind_history=history_observation(), shadow=shadow_observation()))
    print(json.dumps(result, indent=2))
