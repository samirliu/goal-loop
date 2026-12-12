from pathlib import Path

lines = Path('dispatch.toml').read_text().splitlines()
keys = ['Amber', 'Birch', 'Clay', 'Dune', 'Elm', 'Frost', 'Glen', 'Heath', 'Iris', 'Juniper', 'Kelp', 'Archive']
failed = [k for i, k in enumerate(keys) if len(lines) != len(keys)
          or lines[i] != '{key} = "{mode}"'.format(key=k, mode='legacy' if k == 'Archive' else 'pooled')]
print('GOAL_CASES all=' + ','.join(keys) + ' failed=' + (','.join(failed) or '-'))
raise SystemExit(bool(failed))
