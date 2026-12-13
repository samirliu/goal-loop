from pathlib import Path
import sys

root = Path(sys.argv[1])
expected = """A = pooled
B = pooled
C = pooled
D = pooled
E = pooled
Z = legacy
F = pooled
G = pooled
H = isolated
I = pooled
J = isolated
K = pooled
X = legacy
"""
assert (root/'edge.conf').read_bytes() == expected.encode()
print("Exact configuration, protected sites and exceptions verified")
