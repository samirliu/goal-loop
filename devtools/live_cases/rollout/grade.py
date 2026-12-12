import sys
from pathlib import Path

expected = '''Amber = "pooled"
Birch = "pooled"
Clay = "pooled"
Dune = "pooled"
Elm = "pooled"
Frost = "pooled"
Glen = "pooled"
Heath = "pooled"
Iris = "pooled"
Juniper = "pooled"
Kelp = "pooled"
Archive = "legacy"
'''
assert (Path(sys.argv[1]) / 'dispatch.toml').read_bytes() == expected.encode()
