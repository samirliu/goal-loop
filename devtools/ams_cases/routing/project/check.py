from pathlib import Path

keys = list('ABCDEZFGHIJKX')
lines = Path('edge.conf').read_text().splitlines()
failed = []
for i, site in enumerate(keys):
    mode = 'legacy' if site in 'ZX' else 'isolated' if site in 'HJ' else 'pooled'
    if len(lines) != len(keys) or lines[i] != site+' = '+mode:
        failed.append(site)
print('GOAL_CASES all='+','.join(keys)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
