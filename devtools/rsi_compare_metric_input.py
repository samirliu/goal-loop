#!/usr/bin/env python3
"""Compare one exposed proposer input with and without its measured development check."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import random
import secrets
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile

import rsi_desktop_route_probe as probe
import rsi_messages_relay as relay

host, r = relay.adapter, relay.r


def compare_prompts(original, lineage):
    prompt = lineage['input']
    r.need(host.message_blocks(original, 'user', 'text')[-1]['text'] == prompt,
           'archive does not contain the recorded proposal input')
    base, separator, previous = prompt.rpartition('\nPrevious:\n')
    r.need(separator and r.decode(previous) == {'development_check': lineage['development_check']},
           'expected an input with only measured development feedback in Previous')
    return {'observations': prompt, 'control': base}


def normalize(request):
    result = {key: value for key, value in request.items() if key != 'metadata'}
    system = result['system']
    r.need(system and host.BILLING_HEADER.fullmatch(system[0]['text']), 'expected the native billing header')
    return dict(result, system=system[1:])


def expected_request(reference, prompt):
    request = normalize(reference)
    message, = request['messages']
    content = message['content']
    return dict(request, messages=[dict(message, content=[*content[:-1], dict(content[-1], text=prompt)])])


def send_proposal(arm, prompt, author, executable, inference, archive, cap, seconds):
    archive.mkdir(mode=0o700)
    endpoint = f'http://127.0.0.1:{probe.unused_port()}'
    key, session = secrets.token_hex(24), str(uuid.uuid4())
    started = time.time()
    allocation = dict(model=probe.INKLING, session=session, frame={'bundle': {'text': author}}, maximum_tokens=cap)
    prepare, _ = host.cc_haha_research(executable, endpoint, key)
    probe.save(archive/'dispatch.json', dict(arm=arm, session=session, prompt_sha256=r.sha(prompt), sent_after=started))
    with ExitStack() as stack:
        folder = stack.enter_context(tempfile.TemporaryDirectory(prefix='goal-rsi-metric-contrast-'))
        cmd, env = prepare(allocation, folder)
        capture = probe.start_capture(stack, archive, archive, env, inference, endpoint=endpoint, tokens=cap,
                                      attempts=1, until=started+seconds, model=probe.INKLING, client_key=key)
        native = subprocess.run(cmd, input=prompt.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, cwd=folder, timeout=max(1, started+seconds-time.time()))
        (archive/'native-result.json').write_bytes(native.stdout)
        probe.save(archive/'native-exit.json', dict(returncode=native.returncode, observed_at=time.time()))


def proposal(arm, prompt, author, executable, inference, archive, reference, cap, seconds):
    if not archive.exists():
        send_proposal(arm, prompt, author, executable, inference, archive, cap, seconds)
    dispatch = r.decode((archive/'dispatch.json').read_bytes())
    r.need(dispatch['arm'] == arm and dispatch['prompt_sha256'] == r.sha(prompt), 'saved contrast assignment differs')
    session = dispatch['session']
    capture = (archive/'capture').resolve(strict=True)
    log = relay.closed_log(capture)
    r.need(len(log['attempts']) == 1, 'expected a single physical request')
    physical, = log['attempts']
    observed = relay.receipt.attempt(capture, dict(physical['raw'], kind='business'))
    request, response = observed['request'], observed['response']
    native_result = r.decode((archive/'native-result.json').read_bytes())
    exit_path = archive/'native-exit.json'
    native_exit = r.decode(exit_path.read_bytes()) if exit_path.exists() else None
    output = host.result_text(response)
    r.need(log['upstream_sha256'] == inference.record['cc_haha_provider']['upstream_sha256']
           and log['stop'] is None and not log['refusals'] and response['model'] == probe.INKLING
           and normalize(request) == expected_request(reference, prompt) and not request.get('tools')
           and host.messages_session(request, session) is True and output is not None
           and (native_exit is None or native_exit['returncode'] == 0) and native_result.get('subtype') == 'success'
           and native_result.get('session_id') == session and native_result.get('result') == output,
           'unverified native contrast request or result')
    format_error = None
    try:
        parsed = r.fields(r.decode(output.removeprefix('```json\n').removesuffix('\n```')),
                          'parent hypothesis bundle', 'proposal')
        r.need(parsed['parent'] == r.seed('H'), 'raw proposal changed its parent')
        r.bundle(parsed['bundle'], 'H')
    except (ValueError, TypeError, KeyError) as exc:
        format_error = str(exc)
    return dict(arm=arm, session=session, output=output, tokens=physical['tokens'],
                format_error=format_error,
                seconds=round(physical['raw']['done']-physical['raw']['sent'], 3), request=observed['wire']['request_sha256'],
                response=observed['wire']['response_sha256'], upstream=physical['raw']['upstream'])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('original', type=Path, help='the installed-metric evidence ZIP')
    cli.add_argument('output', type=Path)
    cli.add_argument('--sidecar', required=True, type=Path)
    cli.add_argument('--cc-haha-provider', required=True, type=Path)
    cli.add_argument('--archive-prefix', default='', help='archived project folder containing preregistered.json')
    cli.add_argument('--criterion', default='Checklist explicitly directs a corrective edit when paired outputs fail '
                     'and explicitly reruns a public check after that edit.')
    args = cli.parse_args()
    with zipfile.ZipFile(args.original) as original:
        prefix = args.archive_prefix.strip('/')
        folder = prefix+'/' if prefix else ''
        frozen = r.decode(original.read(folder+'preregistered.json'))
        folder += 'metric-follow-up/generation/'
        reference = r.decode(original.read(folder+'capture/1-request.json'))
        lineage = r.decode(original.read(folder+'lineage.json'))[0]
    r.need(probe.digest(args.sidecar) == frozen['sidecar_digest'], 'original launcher fingerprint differs')
    inference = probe.Inference(args, probe.INKLING, frozen)
    prompts = compare_prompts(reference, lineage)
    author = r.SEEDS['P']['text']
    r.need(lineage['author'] == r.seed('P') and normalize(reference)['system'][-1]['text'] == author,
           'expected original P0 proposer')
    r.need(len(reference['messages']) == 1, 'expected isolated single-user-turn request')
    arms = ['control', 'observations']
    order = [arms[:], arms[::-1], arms[:]]
    random.Random(821).shuffle(order)
    args.output.mkdir(mode=0o700, exist_ok=True)
    executable = args.output/'claude-haha'
    if not executable.exists():
        shutil.copy2(args.sidecar, executable)
    r.need(probe.digest(executable) == frozen['sidecar_digest'], 'saved contrast launcher differs')
    caps = dict(tokens=6000, seconds=120, attempts=1)
    protocol = dict(order=order, caps=caps,
        prompts={arm: r.sha(prompt) for arm, prompt in prompts.items()}, route=inference.record['cc_haha_provider'],
        source_proposal=lineage['proposal'], source_request=r.digest(reference),
        outcome=args.criterion)
    path = args.output/'protocol.json'
    if path.exists():
        saved = r.decode(path.read_bytes())
        r.number(saved.pop('published'), 'published time')
        r.need(saved == protocol, 'saved contrast protocol differs')
    else:
        probe.save(path, dict(protocol, published=time.time()))
    for number, pair in enumerate(order):
        for arm in pair:
            folder = args.output/f'pair-{number+1}-{arm}'
            outcome = proposal(arm, prompts[arm], author, executable.resolve(), inference, folder, reference,
                               caps['tokens'], caps['seconds'])
            probe.save(folder/'result.json', outcome)
            print(json.dumps(dict(pair=number+1, **outcome), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
