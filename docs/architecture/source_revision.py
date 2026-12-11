"""Create the reproducible local Git revision used by the Archify source links."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def source_revision():
    diagram = json.loads((HERE / 'src/goal-loop.json').read_text())
    paths = sorted({source['path'] for component in diagram['components'] for source in component['sources']})
    # Use a separate index. Pin just the cited bytes, independently of branch history.
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / 'index'))
        def git(*args, data=None):
            return subprocess.check_output(['git', *args], input=data, cwd=ROOT, env=env).decode().strip()

        for name in paths:
            blob = git('hash-object', '-w', '--stdin', data=(ROOT / name).read_bytes())
            git('update-index', '--add', '--cacheinfo', '100644', blob, name)
        tree = git('write-tree')
        for role in ('AUTHOR', 'COMMITTER'):
            env.update({f'GIT_{role}_NAME': 'Archify', f'GIT_{role}_EMAIL': 'architecture@localhost',
                        f'GIT_{role}_DATE': '2000-01-01T00:00:00+0000'})
        commit = git('-c', 'commit.gpgsign=false', 'commit-tree', tree, '-m', 'Goal Loop diagram sources')
        git('update-ref', f'refs/archify/sources/{commit}', commit)
        return commit


if __name__ == '__main__':
    print(source_revision())
