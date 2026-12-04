#!/usr/bin/env python3
"""Have an independent observer seal a goal-loop evidence body."""
import argparse
import base64
import importlib.util
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('registry',
        Path(__file__).resolve().parents[1]/'scripts/goal_policy.py')
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)


def sign(body, key):
    signature = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(key)],
                               input=r.encode(body).encode(), capture_output=True, check=True, timeout=15)
    return dict(body=body, signature=base64.b64encode(signature.stdout).decode('ascii'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('body', type=Path)
    parser.add_argument('--key', type=Path, required=True)
    args = parser.parse_args()
    print(r.encode(sign(r.decode(args.body.read_bytes()), args.key)))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print('RSI WITNESS: ' + str(exc), file=sys.stderr)
        sys.exit(4)
