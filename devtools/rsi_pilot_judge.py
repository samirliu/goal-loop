#!/usr/bin/env python3
"""Evaluate a copied CLI artifact without giving it the judge's filesystem or network."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import sysconfig
import tempfile


def artifact(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise ValueError('expected a bounded regular CLI program')
        return stream.read(65537)


def execute(program, cases, protected=()):
    results = []
    python = Path(sys.executable).resolve(strict=True)
    standard_library = Path(sysconfig.get_path('stdlib')).resolve(strict=True)
    library = (Path(sysconfig.get_config_var('LIBDIR') or python.parent) /
               (sysconfig.get_config_var('LDLIBRARY') or python.name)).resolve()
    runtime = ('(require-not (literal (param "PYTHON"))) '
               '(require-not (literal (param "LIBPYTHON"))) '
               '(require-not (subpath (param "STDLIB")))')
    policy = ('(version 1) (allow default) (deny file-write* network* process-fork) '
              f'(deny file-read* (require-all (require-any (subpath "/Users") (subpath "/Volumes")) {runtime})) '
              f'(deny file-read* (require-all (subpath "/private/tmp") {runtime} '
              '(require-not (literal (param "ARTIFACT")))))')
    protected_args = ['-D', f'PYTHON={python}', '-D', f'LIBPYTHON={library}', '-D', f'STDLIB={standard_library}']
    for index, path in enumerate(protected):
        parameter = f'PRIVATE{index}'
        policy += f' (deny file-read* (subpath (param "{parameter}")))'
        protected_args.extend(['-D', f'{parameter}={Path(path).resolve()}'])
    with tempfile.TemporaryDirectory(prefix='rsi-cli-grade-', dir='/private/tmp') as directory:
        copy = Path(directory)/'cli.py'
        copy.write_bytes(program)
        for case in cases:
            cmd = ['/usr/bin/sandbox-exec', '-p', policy, *protected_args, '-D', f'ARTIFACT={copy}',
                   str(python), '-I', '-B', str(copy), *case['argv']]
            environment = case.get('environment', {})
            if not isinstance(environment, dict) or any(
                    not isinstance(k, str) or not k.isidentifier() or not isinstance(v, str) or '\0' in v
                    or k in ('HOME', 'PATH') or k.startswith(('LD_', 'DYLD_', 'PYTHON')) for k, v in environment.items()):
                raise ValueError('unsupported CLI fixture environment')
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                try:
                    child = subprocess.run(cmd, cwd=directory, env=dict(environment, PATH=os.defpath, HOME=directory),
                                           stdout=stdout, stderr=stderr, timeout=3)
                    status = child.returncode
                except subprocess.TimeoutExpired:
                    status = None
                stdout.seek(0)
                stderr.seek(0)
                output = stdout.read(65537)
                error = stderr.read(1024).decode(errors='replace')
                if error.startswith('sandbox-exec: '):
                    raise RuntimeError('judge sandbox failed to start')
                passed = status == case['exit'] and output == case['stdout'].encode()
                results.append(dict(status=status, stdout=output[:65536].decode(errors='replace'), stderr=error, passed=passed,
                                    critical=case.get('critical') is True and not passed))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('program', type=Path)
    parser.add_argument('cases', type=Path)
    parser.add_argument('--protect', action='append', type=Path, default=[])
    args = parser.parse_args()
    checked = execute(artifact(args.program), json.loads(args.cases.read_bytes()), args.protect)
    print(json.dumps(checked, ensure_ascii=False))
    return 0 if all(row['passed'] for row in checked) else 1


if __name__ == '__main__':
    sys.exit(main())
