from pathlib import Path
import ast

tree = ast.parse(Path('routing.py').read_text())
values = tree.body[-1].value
routes = {k.value: v.id for k, v in zip(values.keys, values.values)}
keys = ['Alerts', 'Billing', 'Catalog', 'Dispatch', 'Events', 'Archive']
failed = [key for key in keys if routes.get(key) != ('legacy' if key == 'Archive' else 'bounded')]
print('GOAL_CASES all=' + ','.join(keys) + ' failed=' + (','.join(failed) or '-'))
raise SystemExit(bool(failed))
