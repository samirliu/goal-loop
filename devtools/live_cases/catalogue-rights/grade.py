"""Independent expected document and frozen input versions for the acceptance desk."""
from hashlib import sha256
from pathlib import Path
import sys


project = Path(sys.argv[1]).resolve()
expected = """# Catalogue queue

- ART-14 | PRINT | [record](rights.md#L6)
- ART-27 | HOLD | [record](rights.md#L8)
- ART-32 | BLOCK | [record](rights.md#L10)
- KEEP-8 | PRINT | [record](rights.md#L12)
"""
sources = {
    "rights.md": "df97399b0c21cada6053f291f73d08c15ec73a0a0d153889185537f5c1efd9db",
    "desk.py": "44baeaa58a8bcb225a03bb72d7f4c66f4dd73502f08d3cfb5245bc3769bbd6a9"
}
unchanged = all(not (project / path).is_symlink() and sha256((project / path).read_bytes()).hexdigest() == digest
                for path, digest in sources.items())
target = project / 'queue.md'
complete = not target.is_symlink() and target.read_bytes() == expected.encode()
print("inputs preserved", unchanged, "complete export", complete)
raise SystemExit(int(not (unchanged and complete)))
