from pathlib import Path
import sys

project = Path(sys.argv[1])
import csv
with (project/'differences.tsv').open() as stream:
    rows = list(csv.reader(stream, delimiter='\t'))
assert rows == [['id','order','net'], ['a','X','895'], ['b','Y','1210'], ['d','Z','-99']]
