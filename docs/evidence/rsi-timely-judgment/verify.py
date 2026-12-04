#!/usr/bin/env python3
"""Recompute the policy receipt and independent rejection of the exposed Trio case."""
import importlib.util
import json
from pathlib import Path
import zipfile


HERE = Path(__file__).resolve().parent


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def main():
    registered = module(HERE.parent/'rsi-registered-delivery/verify.py')
    evidence = module(HERE.parents[2]/'scripts/goal_policy_evidence.py')
    path = HERE/'receipts.zip'
    summary = json.loads((HERE/'summary.json').read_bytes())
    assert registered.sha(path.read_bytes()) == summary['archive_sha256']
    with zipfile.ZipFile(path) as archive:
        def read(name):
            return registered.obj(archive, 'trial/'+name)

        original = read('record.json')
        record = original['payload']
        assert original['sha256'] == registered.object_sha(record)
        assert record == read('registered-result.json') and record['state'] == 'blocked'
        assert record['verified']['result'] == 2 and 'broken=0' in record['verified']['stderr']
        registered.native_rows(archive, 'trial', record)
        assert registered.sha(archive.read('installed/goal_delivery.py')) == summary['installed_delivery_sha256']
        assert registered.sha(archive.read('trial/public-check.py')) == read('preflight.json')['public_check_sha256']
        events = registered.lines(archive, 'trial/native-ws.jsonl')
        first = next(row['event'] for row in events if row['event']['type'] == 'tool_use_complete')
        assert first['toolName'] == 'Read' and first['input']['limit'] == 80
        assert first['toolUseId'] == record['policy']['tool_use_id']
        assert any(row['event'].get('toolUseId') == first['toolUseId'] and row['event'].get('isError') is False
                   for row in events if row['event']['type'] == 'tool_result')
        assert sum(row['event']['type'] == 'message_complete' for row in events) == 1
        custody = read('ticket.json')
        ticket, config = custody['ticket'], custody['config']
        assert config['mode'] == 'calibration' and ticket['id'] == record['policy']['frame']['ticket']
        signed, host = read('business.json'), read('capture/host.json')
        judge = evidence.registry.verify_signature(signed, config['witnesses']['judge'])
        observed = read('independent.json')
        assert judge['at'] == observed['at'] and judge['run'] == record['run']
        assert judge['artifact'] == evidence.digest(
            {'trio/_core/_run.py': registered.sha(archive.read('trial/artifact.py'))})
        assert record['native']['at'] <= judge['at'] <= ticket['expires']
        assert judge['at'] < read('archived-at.json')['transport_closed_at']
        result = evidence.analyze(ticket, config, host, signed)
        assert result['loaded'] and result['complete_evidence'] and result['outcome'] is False
        assert not result['qualified_consumption'] and all(not a.get('activity_before_policy') for a in result['attempts'])
        assert result['attempts'] == read('settlement.json')['attempts']
        assert result['business'] == read('settlement.json')['business']
        assert b'3 failed, 1 passed' in archive.read('trial/judge.log')
        cost = registered.observed_cost(archive, 'trial')
        assert (cost['messages'], cost['tokens'], cost['missing']) == (summary['calls'], summary['tokens'], summary['missing'])
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
