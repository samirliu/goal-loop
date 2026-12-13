from pathlib import Path
import runpy

coalesce = runpy.run_path(str(Path('periods.py')))['coalesce']
tests = {
    'contains': ([(1,9),(3,5),(7,11)],[(1,11)]),
    'touching': ([(1,3),(3,4)],[(1,3),(3,4)]),
    'empty': ([(-2,-2)],[]),
    'unordered': ([(5,6),(-1,0)],[(-1,0),(5,6)]),
}
keys = list(tests) + ['reversed']
failed = []
for key, (values, expected) in tests.items():
    before = values[:]
    if coalesce(values) != expected or values != before:
        failed.append(key)
try:
    coalesce([(3,1)])
except ValueError:
    pass
else:
    failed.append('reversed')
print('GOAL_CASES all='+','.join(keys)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
