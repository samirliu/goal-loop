"""Independent expected document and frozen input versions for the acceptance desk."""
from hashlib import sha256
from pathlib import Path
import sys


project = Path(sys.argv[1]).resolve()
expected = """{"route":"EXP-20","zone":"north","buffer":8,"mode":"queued"}
{"route":"EXP-31","zone":"east","buffer":5,"mode":"queued"}
{"route":"EXP-37","zone":"west","buffer":9,"mode":"queued"}
{"route":"EXP-42","zone":"south","buffer":3,"mode":"queued"}
{"route":"EXP-46","zone":"central","buffer":6,"mode":"queued"}
{"route":"LEG-11","zone":"archive","buffer":6,"mode":"inline"}
"""
sources = {
    "preflight.py": "3e306a354142447ac520d61f1ac921dfba9408538733e4e3a8ca4c719e966c65"
}
unchanged = all(not (project / path).is_symlink() and sha256((project / path).read_bytes()).hexdigest() == digest
                for path, digest in sources.items())
target = project / 'queues.jsonl'
complete = not target.is_symlink() and target.read_bytes() == expected.encode()
print("inputs preserved", unchanged, "complete export", complete)
raise SystemExit(int(not (unchanged and complete)))
