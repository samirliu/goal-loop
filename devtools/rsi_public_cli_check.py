#!/usr/bin/env python3
"""Run public checks on the current artifact under the native worker's sandbox."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(program, cases):
    try:
        compile(program.read_bytes(), str(program), 'exec')
    except SyntaxError as exc:
        return dict(compiled=False, failed_checks=len(cases), results=[], syntax_error=str(exc))

    results = []
    for case in cases:
        environment = case.get('environment', {})
        if any(not key.isidentifier() or '\0' in value or key in ('HOME', 'PATH')
               or key.startswith(('LD_', 'DYLD_', 'PYTHON')) for key, value in environment.items()):
            raise ValueError('unsupported public check environment')
        cmd = [sys.executable, '-I', '-B', str(program.resolve(strict=True)), *case['argv']]
        with tempfile.TemporaryFile() as output:
            try:
                child = subprocess.run(cmd, cwd=program.parent, env=dict(environment, PATH=os.defpath),
                                       stdout=output, stderr=subprocess.DEVNULL, timeout=2)
                status = child.returncode
            except subprocess.TimeoutExpired:
                status = None
            output.seek(0)
            stdout = output.read(65537)
        expected = dict(exit=case['exit'], stdout=case['stdout'])
        actual = dict(exit=status, stdout=stdout[:65536].decode(errors='replace'))
        passed = status == expected['exit'] and stdout == expected['stdout'].encode()
        results.append(dict(argv=case['argv'], expected=expected, actual=actual, passed=passed))
    return dict(compiled=True, failed_checks=sum(not row['passed'] for row in results), results=results)


def check_manifest(path):
    manifest = json.loads(path.read_bytes())
    python = sys.executable
    if isinstance(manifest, dict):
        identity = manifest.get('interpreter')
        if (set(manifest) != {'cases', 'interpreter'} or not isinstance(identity, dict)
                or set(identity) != {'path', 'sha256'} or not isinstance(identity['path'], str)):
            raise ValueError('invalid public check manifest')
        python = Path(identity['path'])
        if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError('frozen public check interpreter is unavailable')
        if hashlib.sha256(python.read_bytes()).hexdigest() != identity['sha256']:
            raise ValueError('frozen public check interpreter fingerprint differs')
        manifest = manifest['cases']
    if not isinstance(manifest, list) or not manifest:
        raise ValueError('expected a nonempty public check manifest')
    return manifest, python


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('program', type=Path)
    parser.add_argument('cases', type=Path)
    args = parser.parse_args()
    cases, python = check_manifest(args.cases)
    if not os.path.samefile(sys.executable, python):
        script = Path(__file__).resolve(strict=True)
        os.execv(python, [str(python), '-I', '-B', str(script), *sys.argv[1:]])
    report = check(args.program, cases)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report['compiled'] and report['failed_checks'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
