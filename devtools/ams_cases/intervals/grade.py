from pathlib import Path
import sys

root = Path(sys.argv[1])
import copy
import itertools
import runpy

coalesce = runpy.run_path(str(root/'periods.py'))['coalesce']
# Reference via connected components of a strict intersection graph.
def oracle(pairs):
    pending = [(a,b) for a,b in pairs if a<b]
    result = []
    while pending:
        bag = [pending.pop()]
        for x,y in bag:
            for a,b in pending[:]:
                if x < b and a < y:
                    pending.remove((a,b))
                    bag.append((a,b))
        result.append((min(x for x,y in bag),max(y for x,y in bag)))
    return sorted(result)

atoms = [(-8,-4),(-4,0),(-7,-2),(-3,2),(2,2),(0,10**50),(-2,0)]
count = 0
for size in range(5):
    for seq in itertools.product(atoms, repeat=size):
        values = list(map(list,seq))
        source = copy.deepcopy(values)
        assert coalesce(values) == oracle(seq) and values == source
        assert coalesce(iter(seq)) == oracle(seq)
        count += 1
for bad in [[(0,10),(6,5)],[(1,-1)]]:
    try:
        coalesce(iter(bad))
    except ValueError:
        continue
    raise AssertionError('reversed interval accepted')
print(count,'lists and generators plus two invalid inputs')
