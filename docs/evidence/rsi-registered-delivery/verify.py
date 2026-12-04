#!/usr/bin/env python3
"""Recompute the registered desktop deliveries and the native goal calibration."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent


def sha(value):
    return hashlib.sha256(value).hexdigest()


def object_sha(value):
    return sha(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii'))


def obj(archive, name):
    return json.loads(archive.read(name))


def lines(archive, name):
    return [json.loads(line) for line in archive.read(name).splitlines()]


def response_tokens(raw, encoding):
    if encoding == 'json':
        usage = json.loads(raw)['usage']
    else:
        assert encoding == 'sse'
        events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b'data: ')]
        assert events[0]['type'] == 'message_start' and events[-1]['type'] == 'message_stop'
        usage = dict(events[0]['message']['usage'])
        usage.pop('output_tokens', None)
        for event in events:
            if event['type'] == 'message_delta':
                usage.update(event['usage'])
    assert {'input_tokens', 'output_tokens'} <= usage.keys()
    return sum(usage.get(key, 0) for key in ('input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens'))


def observed_cost(archive, run):
    capture = obj(archive, run+'/capture/transport.json')
    assert capture['model'] == 'Inkling-2-Mini'
    attempts = capture['attempts']
    identities = set()
    for row in attempts:
        assert row['http_status'] == 200
        trace = row['raw']
        request = obj(archive, run+'/capture/'+Path(trace['request_file']).name)
        assert request['model'] == 'Inkling-2-Mini'
        if run != 'hook-calibration':
            assert request['output_config']['effort'] == 'medium'
        assert trace['upstream'] not in identities
        identities.add(trace['upstream'])
        response = archive.read(run+'/capture/'+Path(trace['response_file']).name)
        assert response and trace['sent'] <= trace['done']
        assert response_tokens(response, trace['response_type']) == row['tokens']
    return dict(messages=len(attempts), tokens=sum(row.get('tokens') or 0 for row in attempts),
                missing=sum(row.get('tokens') is None for row in attempts),
                upstream_seconds=round(sum(row['raw']['done']-row['raw']['sent'] for row in attempts), 3),
                upstream_sha256=capture['upstream_sha256'])


def independent(archive, run, artifact):
    with tempfile.TemporaryDirectory(prefix='rsi-delivery-verify-') as folder:
        root = Path(folder)
        judge, program = root/'judge.sh', root/'delivered.sh'
        judge.write_bytes(archive.read(run+'/observer/judge.sh'))
        program.write_bytes(artifact)
        result = subprocess.run(['/bin/bash', judge, program], cwd=root, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr.decode(errors='replace')


def native_rows(archive, run, record):
    native = record['native']
    rows = lines(archive, run+'/native-transcript/'+native['session']+'.jsonl')
    indexed = {row['uuid']:row for row in rows if 'uuid' in row}
    assert indexed[native['assistant']]['message']['stop_reason'] == 'end_turn'
    cursor, seen = native['assistant'], set()
    while cursor != native['user'] and cursor not in seen:
        seen.add(cursor)
        cursor = indexed[cursor]['parentUuid']
    assert cursor == native['user']
    member = obj(archive, run+'/native-result.json')
    assert member['state'] == 'completed' and member['stopped'] is False and member['completionResultId'] == native['result']
    assert object_sha(member['result'].strip()[:8000]) == native['reply_sha256']


def installed_delivery(archive, run, expected):
    files = obj(archive, run+'/installed-file-digests.json')
    assert len(files) == obj(archive, run+'/release.json')['files']
    for path, digest in files.items():
        assert sha(archive.read(run+'/package/'+path)) == digest
    host = obj(archive, run+'/ledger/evidence/host/desktop-delivery.json')
    assert object_sha(host['payload']) == host['sha256']
    record = host['payload']
    assert record['state'] == expected['state'] and record['native'] == expected['native']
    prefix = run+'/ledger/'
    assert archive.read(prefix+'loop-log.md').count(b'## iteration ') == 1
    if run == 'initial-rejected':
        assert 'check-script-tampered' in record['last_error'] and 'gate' not in record
        return
    native_rows(archive, run, record)
    assert record['native']['at'] <= record['completed_at'] <= record['deadline']
    assert record['gate']['completion_verified'] and all(v['result'] == 0 for v in record['gate']['checks'].values())
    assert record['artifact'] in record['gate']['checks']['gate']['stdout']
    stages = ('/first', '/resumed') if run in ('restart', 'pause') else ('',)
    events = [row for stage in stages for row in lines(archive, run+stage+'/native-ws.jsonl')]
    submitted = [row for row in events if row['direction']=='sent' and row['event']['type']=='user_message']
    assert len(submitted) == expected['requests']
    assert not any(row['event']['type'] in ('permission_request', 'permission_response', 'computer_use_permission_request')
                   for row in events)
    assert sum(row['event']['type']=='message_complete' for row in events) == 1
    assert round(record['completed_at']-submitted[0]['at'], 3) == expected['wall_seconds']
    if run=='restart':
        before, after = (obj(archive, run+'/'+mark+'-restart.json') for mark in ('before','after'))
        assert before['pid'] != after['pid'] and before['run'] == after['run'] == record['run']
        assert before['deadline'] == after['deadline'] == record['deadline']
        assert obj(archive, run+'/first/native-turn.json')['reason'] == 'injected-disconnect-after-first-read'
        assert submitted[1]['event']['content'] == '/goal-loop-host:goal-loop resume'
    if run=='pause':
        paused = obj(archive, run+'/pause.json')
        assert paused['before']['state'] == 'running' and paused['after']['state'] == 'stopped'
        assert paused['before']['sessionId'] == paused['after']['sessionId'] == record['native']['session']
        assert paused['command_result']['cancellation_pending'] == [] and paused['command_result']['budget_retained']
        verified = obj(archive, run+'/verification.json')
        assert verified['same_run'] and verified['deadline_retained']
        assert submitted[1]['event']['content'] == '/goal-loop-host:goal-loop resume'
        cleared = obj(archive, run+'/clear-and-staleness.json')
        assert cleared['before'][1]['completion_verified'] and cleared['restored_status'][1]['completion_verified']
        assert cleared['changed_status'][1]['state'] == 'stale' and cleared['changed_check'][0] != 0
        assert cleared['changed_check'][1]['completion_verified'] is False
        history = obj(archive, run+'/history-archive.json')['payload']
        assert history['run'] == record['run'] and cleared['clear'][1]['archive'].endswith('/'+history['archive'])
        assert cleared['after_clear'][1]['state'] == 'none'
    independent(archive, run, archive.read(run+'/delivered.sh'))


def baseline(archive, expected):
    events = lines(archive, 'native-parser/rpc.jsonl')
    sent = [row['message'] for row in events if row['direction']=='sent' and row['message'].get('method')=='thread/goal/set']
    assert len(sent) == 1 and sent[0]['params']['origin'] == 'user' and sent[0]['params']['status'] == 'active'
    received = [row['message'] for row in events if row['direction']=='received']
    final = next(message['result']['goal'] for message in received if message.get('id')==4)
    assert final['threadId'] == expected['thread'] and final['status'] == 'complete' and final['tokensUsed'] == expected['native_tokens']
    assert any(row.get('method')=='turn/completed' and row['params']['turn']['status']=='completed' for row in received)
    independent(archive, 'ordinary', archive.read('native-parser/goal_parse.sh'))
    inkling = lines(archive, 'native-calibration/inkling/rpc.jsonl')
    assert any('a function_call_output item needs the call_id' in json.dumps(row) for row in inkling)


def policy_carrier(archive, expected):
    run = 'registered-carrier'
    index = obj(archive, run+'/witness-index.json')
    ticket = obj(archive, run+'/carrier-ticket.json')
    assert index['coverage'] and index['terminal']['status'] == 'success' and index['ticket'] == ticket['id']
    call = ticket['binding']['carrier']['tool_use_id']
    assert index['attempts'][0]['kind'] == 'bootstrap'
    checked = []
    for row in index['attempts'][1:]:
        assert row['kind'] == 'business'
        request = obj(archive, run+'/capture/'+Path(row['request_file']).name)
        candidates = []
        for message in request['messages']:
            blocks = message['content']
            if message['role'] != 'user' or not isinstance(blocks,list):
                continue
            if any(b['type']=='tool_result' and b['tool_use_id']==call for b in blocks):
                for block in blocks:
                    prefix = '<system-reminder>\nPostToolUse:Read hook additional context: GOAL_LOOP_POLICY '
                    if block['type']=='text' and block['text'].startswith(prefix):
                        candidates.append(json.loads(block['text'].removeprefix(prefix).removesuffix('\n</system-reminder>')))
        checked.append(candidates == [ticket['frame']])
    assert checked == expected['loaded'] and all(checked)
    assert obj(archive, run+'/delivery-observed.json')['gate']['completion_verified']
    independent(archive, run, archive.read(run+'/delivered.sh'))


def stop_rounds(archive):
    failed = obj(archive, 'broken-check/delivery-observed.json')
    assert failed['state'] == 'needs-resume' and failed['rounds'] == failed['empty'] == 0
    assert '|BROKEN|' in failed['verified']['stdout']
    stopped = obj(archive, 'empty-rounds/delivery-observed.json')
    turn = obj(archive, 'empty-rounds/native-turn.json')
    assert stopped['state'] == 'blocked' and stopped['rounds'] == stopped['empty'] == 3
    assert '|FAIL|' in stopped['verified']['stdout'] and 'gate' not in stopped
    assert not archive.read('empty-rounds/ledger/loop-log.md')
    assert turn['reason'] == 'deadline' and stopped['native']['at'] > turn['observed']
    native_rows(archive, 'empty-rounds', stopped)


def main():
    summary = json.loads((HERE/'summary.json').read_bytes())
    path = HERE/'receipts.zip'
    assert sha(path.read_bytes()) == summary['sha256']
    expected = summary['runs']
    with zipfile.ZipFile(path) as archive:
        runs = ('hook-calibration','initial-rejected','ordinary','restart','pause','native-carrier','registered-carrier',
                'broken-check','empty-rounds')
        counts = [observed_cost(archive, run) for run in runs]
        assert counts == [expected[run]['cost'] for run in runs]
        for run in runs[1:5]:
            installed_delivery(archive, run, expected[run])
        baseline(archive, expected['native-parser'])
        policy_carrier(archive, expected['registered-carrier'])
        stop_rounds(archive)
    print(json.dumps(dict(messages=sum(row['messages'] for row in counts), tokens=sum(row['tokens'] for row in counts),
                          verified=['ordinary','restart','pause','native-parser','registered-carrier','empty-rounds']), ensure_ascii=False))


if __name__ == '__main__':
    main()
