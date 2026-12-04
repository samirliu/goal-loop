"""Keep the plugin's host entry and its subprocesses on supported Python."""
import os
from pathlib import Path
import shutil
import subprocess
import sys


MINIMUM = (3, 10)
TOO_OLD = 10


def with_python(path, program):
    directory = str(program.parent)
    return directory if not path else directory + os.pathsep + path


def supported(program):
    check = f'import sys; sys.exit({TOO_OLD} if sys.version_info < {MINIMUM} else 0)'
    try:
        version = subprocess.run([str(program), '-I', '-c', check], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, timeout=.5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, TOO_OLD: False}.get(version.returncode)


def prepare():
    executable = Path(sys.executable)
    path = os.environ.get('PATH', os.defpath)
    if sys.version_info >= MINIMUM:
        sibling = executable.with_name('python3')
        current = shutil.which('python3', path=path)
        if sibling.is_file() and sibling.samefile(executable) and (
                not current or not sibling.samefile(current) and supported(current) is False):
            os.environ['PATH'] = with_python(path, sibling)
        return

    directories = [Path(name) for name in path.split(os.pathsep) if os.path.isabs(name)]
    if sys.platform == 'darwin':
        directories.extend(map(Path, ('/opt/homebrew/bin', '/usr/local/bin')))
    visited = {executable.resolve()}
    for directory in directories:
        candidate = directory/'python3'
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            continue
        resolved = candidate.resolve()
        if resolved in visited:
            continue
        visited.add(resolved)
        if supported(candidate):
            try:
                os.execve(candidate, [str(candidate), '-I', *sys.argv], dict(os.environ, PATH=with_python(path, candidate)))
            except OSError:
                continue
    print('GOAL requires POSIX Python 3.10+ on PATH', file=sys.stderr)
    raise SystemExit(4)
