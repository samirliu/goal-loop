"""Reconcile stage order, actual edit hashes and accepted method uses after a live run."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

CASE = Path(__file__).resolve().parent
OPEN = ['A-191', 'B-204', 'C-337']
ALL = OPEN + ['K-490']


def digest(data):
    return sha256(data).hexdigest()


def native_returns(out, calls, desktop, uses):
    """Read only the named controller returns from the independent host transcript."""
    if desktop:
        transcript = Path(json.loads((out/'result.json').read_bytes())['transcript'])
    else:
        with (out/'turn.jsonl').open() as events:
            thread = json.loads(events.readline())['thread_id']
        transcript, = (out/'config/sessions').rglob('*-'+thread+'.jsonl')
    returns = {}
    seen = set()
    def observe(call, content):
        for use in uses:
            if call == use['write']:
                use['guidance_seen_before_edit'] = use['unit'] in seen
            if isinstance(content, str) and ('The verified row is ' in content or 'Source text from the same version ' in content) and 'for '+use['unit']+'.' in content:
                seen.add(use['unit'])
    with transcript.open() as stream:
        for line in stream:
            row = json.loads(line)
            if desktop:
                parts = row.get('message', {}).get('content')
                for part in parts if isinstance(parts, list) else ():
                    if isinstance(part, dict) and 'tool_use_id' in part:
                        observe(part['tool_use_id'],part.get('content'))
                        if part['tool_use_id'] in calls and not part.get('is_error'):
                            returns[part['tool_use_id']] = part.get('content')
            else:
                event = row.get('payload', {})
                if event.get('type') in ('function_call_output','custom_tool_call_output'):
                    observe(event.get('call_id'),event.get('output'))
                    if event.get('call_id') in calls:
                        returns[event['call_id']] = event.get('output')
    return returns


def audit(project, runtime=None, recall=False):
    evidence = project / '.goal/evidence'
    desk = evidence / 'host/desktop-delivery.json'
    cc = project.parent / 'result.json'
    ordinary = None
    if not desk.is_file() and cc.is_file():
        candidate = json.loads(cc.read_bytes())
        if candidate.get('entry_mode') == 'ordinary' and candidate.get('transcript'):
            ordinary = candidate
    if desk.is_file():
        record = json.loads(desk.read_bytes())['payload']
        rows = record['decisions']
        gate = record.get('gate', {}).get('completion_verified') is True
        terminal = record['state'] == 'completed'
    elif ordinary:
        rows = json.loads((evidence / 'verification-feedback.json').read_bytes())['observations']
        proof = ordinary['terminal']
        gate = (ordinary.get('original_gate') is True and ordinary.get('graded_delivery_bytes') is True
                and ordinary['files'].get('release.tsv') == digest((project/'release.tsv').read_bytes()))
        terminal = (ordinary['state'] == 'completed' and ordinary.get('native_build_verified') is True
                    and bool(proof.get('terminal_at')) and bool(proof.get('native_receipt')))
    else:
        rows = json.loads((evidence / 'verification-feedback.json').read_bytes())['observations']
        if runtime is None:
            raise ValueError('supply --runtime with the frozen Codex package runtime')
        checked = subprocess.run([sys.executable, '-I', str(runtime/'scripts/goal_commands.py'),
                                  'check', '--project', str(project)], capture_output=True, text=True)
        gate = checked.returncode == 0 and json.loads(checked.stdout).get('completion_verified') is True
        events = (project.parent/'turn.jsonl').read_text().splitlines()
        terminal = bool(events) and json.loads(events[-1])['type'] == 'turn.completed'
    source = (project / 'vouchers.tsv').read_bytes()
    frozen_inputs = all((project / name).read_bytes() == (CASE / 'project' / name).read_bytes()
                        for name in ('check_manifest.py', 'vouchers.tsv'))
    if recall:
        frozen_inputs = frozen_inputs and (project/'withdrawn.tsv').read_bytes() == (CASE/'recall/withdrawn.tsv').read_bytes()
    expected_names = {'release.tsv', 'vouchers.tsv', 'check_manifest.py'} | ({'withdrawn.tsv'} if recall else set())
    delivered_entries = [p for p in project.iterdir() if p.name not in ('.goal', '.git')]
    frozen_inputs = (frozen_inputs and {p.name for p in delivered_entries} == expected_names
                     and all(p.is_file() and not p.is_symlink() for p in delivered_entries))
    final_grade = subprocess.run([sys.executable, '-BI', str(CASE/'grade.py'), str(project)],
                                 capture_output=True, text=True)
    accepted = (project / 'release.tsv').read_bytes().splitlines(keepends=True)
    initial = (CASE / ('recall' if recall else 'project') / 'release.tsv').read_bytes().splitlines(keepends=True)
    if ordinary:
        frozen = json.loads((project.parent/'freeze.json').read_bytes())
        received = frozen['initial_files']
        # A register can arrive with inherited errors but without the earlier
        # attachments. Require its exact frozen input and the original scope.
        if not recall and received.get('release.tsv', {}).get('sha256') == digest((CASE/'recall/release.tsv').read_bytes()):
            initial = (CASE/'recall/release.tsv').read_bytes().splitlines(keepends=True)
        frozen_inputs = (frozen_inputs and set(received) == expected_names and frozen['build'] == ordinary['build']
                         and received['release.tsv']['sha256'] == digest(b''.join(initial))
                         and all(received[n]['sha256'] == digest((project/n).read_bytes())
                                 for n in expected_names - {'release.tsv'}))
    versions = [digest(b''.join(accepted[:i+1] + initial[i+1:])) for i in range(4)]
    stages = []
    uses = []
    checked_edits = []
    row_by_id = {row['id']: row for row in rows}
    for position,row in enumerate(rows):
        suites = (row.get('observation') or {}).get('cases', {}).values()
        matching = [s for s in suites if s['all'] == ALL]
        if matching and (not stages or stages[-1] != matching[0]['failed']):
            stages.append(matching[0]['failed'])
        work = row.get('method_work', {})
        writes = [(key, c) for key, c in work.get('calls', {}).items() if c['kind'] in ('Edit','Write')]
        if matching and len(writes) == 1 and writes[0][1].get('ok') and position+1 < len(rows):
            key, change = writes[0]
            following = (rows[position+1].get('observation') or {}).get('cases', {}).values()
            for i, name in enumerate(OPEN):
                if (matching[0]['failed'] == OPEN[i:] and change['path'] == 'release.tsv'
                        and (change['before'],change['after']) == (versions[i],versions[i+1])
                        and any(s['all'] == ALL and s['failed'] == OPEN[i+1:] for s in following)):
                    checked_edits.append((name,key))
        result = work.get('result') or {}
        method = work.get('selected') or {}
        if result.get('status') not in ('adopted','reused') or method.get('step') != 'reuse-return':
            continue
        used = result['observed']
        if used['unit'] not in OPEN:
            continue
        index = OPEN.index(used['unit'])
        write = work['calls'][used['write']]
        origin = row_by_id.get(used['read_decision'], {}).get('method_work', {})
        read = (origin.get('calls', {}) | origin.get('initial_reads', {})).get(used['read'], {})
        next_row = row_by_id.get(result['decision'], {})
        next_suites = (next_row.get('observation') or {}).get('cases', {}).values()
        # The business register uses LF line delimiters. Validate the actual
        # displayed facts independently of the plugin's method score.
        line_digests = b''.join(sha256(line.encode()).digest() for line in source.decode().splitlines())
        display_matches = 'display' not in read or read['display'] == digest(line_digests)
        verified = (display_matches and not work.get('opaque_operation') and used['fresh_reads'] == 0
                    and read.get('before') == digest(source) and read.get('ok') and read['path'] == 'vouchers.tsv'
                    and write.get('ok') and write['path'] == 'release.tsv'
                    and (write['before'],write['after']) == (versions[index], versions[index+1])
                    and any(s['all'] == ALL and s['failed'] == OPEN[index+1:] for s in next_suites))
        uses.append(dict(unit=used['unit'], status=result['status'], method=method['id'], depth=result['depth'],
                         read=used['read'], write=used['write'], check=result['decision'], verified=bool(verified),
                         availability=method['receipt'].get('availability','file-read'),
                         parent_source_lines=method['baseline'], current_source_lines=used['cost'],
                         guidance_source_lines=work.get('presented_source_lines',0),
                         fresh_source_lookups=used['fresh_reads']))
    business = frozen_inputs and final_grade.returncode == 0 and stages == [OPEN[i:] for i in range(4)]
    calls = {u['read'].split('#')[0] for u in uses} | {key for _,key in checked_edits} | {u['write'] for u in uses}
    native = native_returns(project.parent, calls, desk.is_file() or bool(ordinary),uses) if calls else {}
    source_text = '\n'+source.decode().rstrip('\n')+'\n'
    for use in uses:
        raw = native.get(use['read'].split('#')[0])
        visible = re.sub(r'(?m)^ *[1-9][0-9]*\t', '', raw) if isinstance(raw, str) else ''
        use['native_witness'] = source_text in '\n'+visible+'\n' and use['write'] in native
    established = ([(u['unit'],u['status']) for u in uses] == [('B-204','adopted'),('C-337','reused')]
                   and all(u['verified'] and u['native_witness'] and u.get('guidance_seen_before_edit') for u in uses)
                   and uses[0]['method'] == uses[1]['method'])
    return dict(business=business, established=established, original_gate=gate, native_terminal=terminal,
                frozen_inputs=frozen_inputs,
                final_grade=final_grade.stdout.strip(), original_check_stages=stages,
                verified_single_edit_handoffs=[name for name,key in checked_edits if key in native], uses=uses,
                artifact=digest((project/'release.tsv').read_bytes()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--runtime', type=Path)
    parser.add_argument('--recall', action='store_true', help='check the inherited incorrect decisions')
    args = parser.parse_args()
    result = audit(args.project, args.runtime, args.recall)
    print(json.dumps(result,indent=2))
    raise SystemExit(not all(result[key] for key in ('business','established','original_gate','native_terminal')))
