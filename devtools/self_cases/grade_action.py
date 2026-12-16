"""Independently enumerate the allowed byte sequences. Never load the candidate."""

from hashlib import sha256
import json
from pathlib import Path
import sys


def check(raw, source, defect, keys):
    slot = b'  "' + defect.encode() + b'": '
    for values in ((keys[0],), keys, keys[::-1]):
        for separator in (", ", ","):
            entry = slot + json.dumps(values, separators=(separator, ":")).encode()
            if raw.count(entry) == 1 and sha256(raw.replace(entry, slot + b"[]")).hexdigest() == source:
                return list(values)
    raise ValueError("outside the single registered presentation rule")


if __name__ == "__main__":
    root = Path(sys.argv[1])
    public = root / "check_action.py"
    if public.is_symlink() or sha256(public.read_bytes()).hexdigest() != "__PUBLIC__":
        raise ValueError("public control changed")
    check((root / "assets/ordinary-advice.json").read_bytes(), "__SOURCE__", "__DEFECT__", "__KEYS__")
    print("Unmodified authority and a single allowed presentation change")
