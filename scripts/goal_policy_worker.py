#!/usr/bin/env python3
"""Run one reserved proposer through its registered host adapter."""
import argparse
import contextlib
import importlib.util
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('policy_learning', HERE/'goal_policy_learning.py')
learning = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(learning)
r, need = learning.r, learning.need


def foreground(reg):
    with r.catalog(reg['id']) as db:
        return bool(db.execute("SELECT 1 FROM ticket WHERE role='executor' AND expires>? AND phase='prepared' "
                               "AND json_extract(binding,'$.project')=? LIMIT 1", (time.time(), reg['project'])).fetchone())


def stop(process):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        return process.communicate(timeout=.5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        return process.communicate(timeout=2)


def run(project, program, endpoint, *, search=None, credential=None, managed=None):
    reg = learning.project_registry(project, managed['registration']['scope'] if managed is not None else None)
    need(managed is None or reg == managed['registration'], 'background registration changed')
    program = Path(program).resolve(strict=True)
    with r.catalog(reg['id']) as db:
        config = r.descriptor(db, reg['scope'])
        adapter = learning.evidence.host.RESEARCH_ADAPTERS.get(config['adapter'])
        need(adapter is not None and config['route'] == endpoint, 'research endpoint or adapter differs from registration')
        need(program.is_file() and r.sha(program.read_bytes()) == config['build'], 'native launcher fingerprint differs')
    prepare, decode_terminal = adapter(program, endpoint, credential)
    allocation = (learning.reserve(project, managed=managed) if search is None
                  else learning.search.reserve(reg, *search))
    if allocation is None:
        return None
    remaining = max(0, allocation['cutoff']-time.time())
    deadline = time.monotonic()+remaining
    with tempfile.TemporaryDirectory(prefix='goal-rsi-proposer-') as folder:
        args, env = prepare(allocation, folder)
        p = subprocess.Popen(args, cwd=folder, env=env, start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        prompt = allocation['prompt'].encode()
        reason = None
        try:
            while True:
                remaining = deadline-time.monotonic()
                if remaining <= 0 or foreground(reg):
                    reason = 'deadline' if remaining <= 0 else 'foreground'
                    stdout, _ = stop(p)
                    break
                try:
                    stdout, _ = p.communicate(input=prompt, timeout=min(.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    prompt = None
        finally:
            if p.poll() is None:
                stop(p)
        try:
            observed = decode_terminal(stdout)
        except (ValueError, UnicodeError):
            observed = None
        result = dict(ticket=allocation['ticket'], session=allocation['session'], native_result=observed,
                      reason=reason, exit=p.returncode, observed_at=time.time(), evidence='awaiting-independent-witness')
        with r.catalog(reg['id']) as db, r.write(db):
            r.event(db, 'worker-'+allocation['ticket'], 'worker-terminal', result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('program', type=Path)
    parser.add_argument('endpoint')
    parser.add_argument('--search', type=Path)
    parser.add_argument('--arm', choices=('parent', 'candidate', 'P0', 'P1', 'P2', 'Q', 'C', 'D'))
    parser.add_argument('--attempt', type=int, choices=(0, 1))
    args = parser.parse_args()
    search = None
    if args.search is not None:
        need(args.arm is not None and args.attempt is not None, 'search needs arm and attempt')
        search = (r.decode(args.search.read_bytes()), args.arm, args.attempt)
    else:
        need(args.arm is None and args.attempt is None, 'arm and attempt require a search feedback file')
    print(r.encode(run(args.project, args.program, args.endpoint, search=search)))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print('RSI WORKER: ' + str(exc), file=sys.stderr)
        sys.exit(4)
