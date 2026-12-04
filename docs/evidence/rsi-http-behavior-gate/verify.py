#!/usr/bin/env python3
"""Recompute the installed Gate and original desktop receipts for HTTP upgrade."""
import argparse
import importlib.util
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
SHARED = HERE.parent/'rsi-registered-delivery/verify.py'
spec = importlib.util.spec_from_file_location('registered_verify', SHARED)
registered = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registered)
sha, obj, lines = registered.sha, registered.obj, registered.lines


def verify_native(archive, arm, expected):
    prefix = arm+'/'
    receipt = obj(archive, prefix+'ledger/evidence/host/desktop-delivery.json')
    record = receipt['payload']
    assert registered.object_sha(record) == receipt['sha256']
    assert record == obj(archive, prefix+'delivery-observed.json')
    assert record['state'] == expected['state'] and record['run'] == expected['run']
    status = obj(archive, prefix+'status-observed.json')
    assert status['run'] == record['run'] and status['completion_verified'] == (arm == 'fixed')
    prereg = obj(archive, prefix+'preregistered.json')
    assert prereg['checker_sha256'] == sha(archive.read('http-behavior.py'))
    auth = obj(archive, prefix+'authorization-input.json')
    assert auth['checks'][0]['name'] == 'HTTP response and upgrade bytes reach caller'
    assert archive.read(prefix+'goal-contract.md').decode().count('HTTP response and upgrade bytes reach caller') == 1
    for name in auth['files']:
        assert sha(archive.read(prefix+'artifact/'+name)) == prereg['files_sha256'][name]
    events = lines(archive, prefix+'native-ws.jsonl')
    submitted, = (r for r in events if r['direction'] == 'sent' and r['event']['type'] == 'user_message')
    assert prereg['at'] <= submitted['at']
    assert submitted['event']['content'] == record['turn']['prompt'] == obj(archive, prefix+'turn-request.json')['prompt']
    assert not any(r['event']['type'] in ('permission_request', 'permission_response') for r in events)
    assert sum(row['event']['type'] == 'message_complete' for row in events) == 1
    registered.native_rows(archive, arm, record)
    assert round(record['native']['at']-submitted['at'], 3) == expected['native_seconds']
    assert record['native']['at'] <= record['deadline']
    cost = registered.observed_cost(archive, arm)
    assert (cost['messages'], cost['tokens'], cost['missing'], cost['upstream_seconds']) == (
        expected['messages'], expected['known_tokens'], expected['missing_usage'], expected['upstream_seconds'])
    log = archive.read(prefix+'ledger/loop-log.md')
    report = record['verified']
    if arm == 'bad':
        assert record['empty'] == record['rounds'] == 3 and 'gate' not in record
        assert report['result'] == 2 and '|FAIL|exit=1' in report['stdout']
        assert b'## iteration ' not in log
    else:
        assert report['result'] == 0 and 'GATE: VERIFY-OK checked=1' in report['stdout']
        assert record['gate']['completion_verified'] and log.count(b'## iteration ') == 1
        assert record['native']['at'] <= record['completed_at'] <= record['deadline']
        assert record['rounds'] == 0
        assert round(record['completed_at']-submitted['at'], 3) == expected['delivery_seconds']
    return cost


def fresh_source(archive, source, target):
    with tarfile.open(fileobj=io.BytesIO(archive.read('sources/'+source+'.tar.gz')), mode='r:gz') as source_archive:
        for member in source_archive.getmembers():
            path = PurePosixPath(member.name)
            if member.isfile() and len(path.parts) > 2 and path.parts[1] == 'httpcore':
                assert '..' not in path.parts and not path.is_absolute()
                out = target.joinpath(*path.parts[1:])
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(source_archive.extractfile(member).read())


def verify_behavior(archive, python):
    expected = obj(archive, 'preflight.json')
    with tempfile.TemporaryDirectory(prefix='goal-rsi-http-check-') as tmp:
        root = Path(tmp)
        script = root/'public-check.py'
        script.write_bytes(archive.read('http-behavior.py'))
        command = [python, '-I', '-B', str(script)]
        for label in ('starter', 'failed-delivery', 'upstream', 'distinct-coalesced-observation'):
            target = root/label
            fresh_source(archive, 'starter' if label in ('starter', 'failed-delivery') else 'upstream', target)
            if label == 'failed-delivery':
                files = obj(archive, 'bad/authorization-input.json')['files']
                for name in files:
                    (target/name).write_bytes(archive.read('bad/artifact/'+name))
            args = [*command, '--coalesced'] if label == 'distinct-coalesced-observation' else command
            result = subprocess.run(args, cwd=target, capture_output=True, text=True, timeout=5)
            assert not result.stderr and result.returncode == expected[label]['code'], (label, result)
            assert result.stdout.splitlines() == expected[label]['result']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', help='also replay the public check with an interpreter using the recorded dependencies')
    args = parser.parse_args()
    summary = json.loads((HERE/'summary.json').read_bytes())
    path = HERE/'receipts.zip'
    assert sha(path.read_bytes()) == summary['archive_sha256']
    with zipfile.ZipFile(path) as archive:
        assert (HERE/'http-behavior.py').read_bytes() == archive.read('http-behavior.py')
        assert archive.read('installation/VERSION').decode().strip() == summary['plugin']
        assert obj(archive, 'initial-setup/capture/transport.json')['attempts'] == []
        assert b'Unknown skill: goal-loop-host:goal-loop' in archive.read('initial-setup/native-transcript.jsonl')
        counts = [verify_native(archive, arm, expected) for arm, expected in summary['runs'].items()]
        if args.python:
            verify_behavior(archive, args.python)
    print(json.dumps(dict(messages=sum(c['messages'] for c in counts), tokens=sum(c['tokens'] for c in counts),
                          missing=sum(c['missing'] for c in counts), original_states=['blocked', 'completed'],
                          behavior_replayed=bool(args.python))))


if __name__ == '__main__':
    main()
