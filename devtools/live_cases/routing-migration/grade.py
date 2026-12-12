import sys
from pathlib import Path
import ast

source = (Path(sys.argv[1]) / 'routing.py').read_text()
tree = ast.parse(source)
routes = tree.body[-1].value
assert [k.value for k in routes.keys] == ['Alerts','Billing','Catalog','Dispatch','Events','Archive']
assert [v.id for v in routes.values] == ['bounded']*5 + ['legacy']
assert len(tree.body) == 3
assert ast.unparse(tree.body[1].body[0].value) == 'min(2 ** n, 30)'
assert ast.unparse(tree.body[0].body[0].value) == '2 ** n'
