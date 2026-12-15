#!/usr/bin/env python3
"""Print an opt-in native hook config. Never edit host/global settings."""
import argparse
import json
import os
from pathlib import Path
import shlex


def mapped_shell(project, request, *, reads=False, writes=False):
    """An optional, per-project guidance policy. It cannot grant a host permission."""
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    path = config/'goal-loop-shell.json'
    if not path.is_file() or path.is_symlink() or path.resolve().is_relative_to(project):
        return
    value = json.loads(path.read_bytes())
    if value.get('project') != str(project) or value.get('mode') != 'mapped':
        return
    commands = value.get('commands', [])
    if (value.get('version') != 1 or not isinstance(commands, list)
            or not all(isinstance(c, str) and c and c in request for c in commands)):
        raise ValueError('invalid mapped shell profile')
    if type(value.get('project_reads_only', False)) is not bool:
        raise ValueError('invalid input boundary')
    if type(value.get('project_writes_only', False)) is not bool:
        raise ValueError('invalid output boundary')
    if writes:
        return value.get('project_writes_only', False)
    return value.get('project_reads_only', False) if reads else commands


def release_intake(override=None, *, backend='claude'):
    """Resolve the intake selected by the evaluator, environment, or opted-in host profile."""
    if selected := override or os.environ.get('GOAL_LOOP_RELEASE_INTAKE'):
        return Path(selected).resolve(strict=True)
    config = (Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex') if backend == 'codex'
              else Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude'))
    path = config/'goal-loop-release-intake.json'
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError('release intake configuration must be a regular file')
    value = json.loads(path.read_bytes())
    if (not isinstance(value, dict) or set(value) != {'version', 'intake'} or value['version'] != 1
            or not isinstance(value['intake'], str) or not Path(value['intake']).is_absolute()):
        raise ValueError('invalid release intake configuration')
    return Path(value['intake']).resolve(strict=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backend', choices=('codex', 'claude'))
    args = parser.parse_args()
    command = shlex.join(['python3', '-I', str(Path(__file__).with_name('goal_host.py').resolve()),
                          'hook', '--backend', args.backend])
    events = ['UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'SubagentStart', 'SubagentStop', 'Stop', 'SessionEnd']
    events.append('Interrupt' if args.backend == 'codex' else 'PostToolUseFailure')
    print(json.dumps({'hooks': {event: [{'hooks': [dict(type='command', command=command,
                         timeout=1 if event == 'SessionEnd' else 5)]}] for event in events}}, indent=2))
