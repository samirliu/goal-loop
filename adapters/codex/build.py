#!/usr/bin/env python3
"""Build an opt-in local Codex marketplace with its own pinned Goal Loop runtime."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')


def package_version(plugin):
    # Hash the files actually staged. Two worktree builds can share the runtime VERSION.
    entries = [(path.relative_to(plugin).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
               for path in sorted(plugin.rglob('*')) if path.is_file()]
    digest = hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode()).hexdigest()
    return (plugin/'runtime/VERSION').read_text().strip()+'+codex.'+digest[:16]


def build(destination):
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError('choose a new output directory')
    spec = importlib.util.spec_from_file_location('goal_install', ROOT/'scripts/goal_install.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.goal-codex-') as temporary:
        stage = Path(temporary)/'marketplace'
        plugin = stage/'plugins/goal-loop'
        installer.build(plugin/'runtime', installer.inventory())
        shutil.copyfile(HERE/'darwin_boot.py', plugin/'runtime/scripts/goal_codex_darwin_boot.py')
        shutil.copytree(HERE/'skills', plugin/'skills')
        command = 'python3 -I "${PLUGIN_ROOT}/runtime/scripts/goal_host.py" hook --backend codex --plugin-entry'
        events = ('UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'SubagentStop', 'Stop', 'Interrupt', 'SessionEnd')
        write_json(plugin/'hooks/hooks.json', {'hooks': {
            event: [{'hooks': [{'type': 'command', 'command': command,
                                'timeout': 3 if event in ('SessionEnd', 'Interrupt') else 60}]}]
            for event in events}})
        write_json(plugin/'.codex-plugin/plugin.json', {
            'name': 'goal-loop', 'version': package_version(plugin),
            'description': 'Run ordinary goals with independent review and the original Goal Loop Gate.',
            'skills': './skills/', 'interface': {'displayName': 'Goal Loop'},
        })
        write_json(stage/'.agents/plugins/marketplace.json', {
            'name': 'goal-loop-local', 'interface': {'displayName': 'Goal Loop local'},
            'plugins': [{'name': 'goal-loop', 'source': {'source': 'local', 'path': './plugins/goal-loop'},
                         'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_INSTALL'},
                         'category': 'Productivity'}],
        })
        if destination.exists() or destination.is_symlink():
            raise ValueError('output directory appeared during build')
        stage.rename(destination)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(build(args.output))
    except (OSError, ValueError) as exc:
        parser.exit(2, str(exc)+'\n')
