#!/usr/bin/env python3
"""Ingest one inbox of independent receipts, then run the next allowed proposal."""
import argparse
import importlib.util
from pathlib import Path
import sqlite3
import subprocess
import sys

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('rsi_service', Path(__file__).resolve().parents[1]/'scripts/goal_policy_service.py')
service = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(service)


def process(project, folder, dispatch=None, *, package=None):
    """The inbox is owned by the observers, not by the candidate workspace."""
    reg = service.learning.project_registry(project)
    result = service.Inbox(folder).receive(project, reg)
    if dispatch is not None:
        if package is None:
            result['dispatched'] = service.worker.run(project, *dispatch)
        else:
            program = package.resolve(strict=True)/'scripts/goal_policy_worker.py'
            output = subprocess.check_output([sys.executable, '-I', str(program), str(project), *dispatch])
            result['dispatched'] = service.r.decode(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('inbox', type=Path)
    parser.add_argument('--package', type=Path, help='use the registered installed package for dispatch')
    parser.add_argument('--dispatch', nargs=2, metavar=('PROGRAM', 'ENDPOINT'))
    args = parser.parse_args()
    print(service.r.encode(process(args.project, args.inbox, args.dispatch, package=args.package)))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print('RSI SUPERVISOR: ' + str(exc), file=sys.stderr)
        sys.exit(4)
