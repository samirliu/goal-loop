from pathlib import Path
import sys

root = Path(sys.argv[1])
import csv
import json
expected = {'stock':{'AC':10,'BB':5,'CF':0,'TT':3},'demand':{'AC':10,'BB':4,'CF':2,'NG':8}}
for key, spec in expected.items():
    values = json.loads((root/(key+'.json')).read_text())
    assert values == spec and all(type(n) is int for n in values.values())
actual = list(csv.reader((root/'allocation.csv').read_text().splitlines()))
assert actual == [s.split(',') for s in ['sku,ship,backlog,remaining','AC,10,0,0','BB,4,0,1',
                                            'CF,0,2,0','NG,0,8,0','TT,0,0,3']]
print('Both maps, joined allocation, zero and missing SKUs verified')
