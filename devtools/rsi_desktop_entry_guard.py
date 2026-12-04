#!/usr/bin/env python3
"""Enforce a sealed desktop trial's existing before-entry tool boundary."""
import json
from pathlib import Path
import sys


def main():
    scripts, checkout, entry = sys.argv[1:]
    root = Path(checkout).resolve(strict=True)
    sys.path.insert(0, scripts)
    import goal_host as host

    payload = json.load(sys.stdin)
    if payload.get('hook_event_name') != 'PreToolUse' or Path(payload.get('cwd', '')).resolve() != root:
        return {}
    if payload.get('tool_name') == 'Bash' and payload.get('tool_input', {}).get('command') == entry:
        return {}
    try:
        project, folder = host.folder(root)
        host.active(folder, project, host.identity(payload.get('session_id')), 'claude')
    except host.ERRORS:
        return host.deny('Before reading or editing task files, call Bash with this exact entry command: '+entry)
    return {}


if __name__ == '__main__':
    print(json.dumps(main()))
