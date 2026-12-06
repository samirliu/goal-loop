#!/usr/bin/env python3
"""Verify a release evidence bundle against its root sha256.json manifest.

Usage: python3 verify_evidence_bundle.py BUNDLE.zip

The manifest maps member names to SHA-256 hex digests.  Members are hashed
from the archive's uncompressed bytes without extracting anything to disk.
Directory entries and the manifest itself are ignored.

Prints one JSON object with exactly these keys:

  verified    integer count of listed files whose digest matches
  missing     listed names that are absent from the archive
  changed     listed names present with a different digest
  unexpected  file names in the archive that the manifest does not list

The three name arrays are sorted by name.  Exit status is 0 for an exact
match and 1 for any discrepancy.
"""

import hashlib
import json
import sys
import zipfile

MANIFEST = 'sha256.json'
CHUNK = 1 << 20


def digest(stream):
    """SHA-256 hex digest of a binary stream, read in bounded chunks."""
    hasher = hashlib.sha256()
    while True:
        block = stream.read(CHUNK)
        if not block:
            break
        hasher.update(block)
    return hasher.hexdigest()


def fail(message):
    print('error: %s' % message, file=sys.stderr)
    return 1


def main(argv):
    if len(argv) != 2:
        return fail('usage: verify_evidence_bundle.py BUNDLE.zip')

    path = argv[1]
    try:
        with zipfile.ZipFile(path) as bundle:
            try:
                manifest = json.loads(bundle.read(MANIFEST).decode('utf-8'))
            except KeyError:
                return fail('%s has no root %s' % (path, MANIFEST))
            if not isinstance(manifest, dict):
                return fail('%s is not a JSON object' % MANIFEST)

            actual = {}
            for info in bundle.infolist():
                name = info.filename
                if info.is_dir() or name.endswith('/') or name == MANIFEST:
                    continue
                with bundle.open(info) as stream:
                    actual[name] = digest(stream)
    except (OSError, RuntimeError, ValueError, NotImplementedError,
            zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        return fail(exc)

    missing = []
    changed = []
    verified = 0
    for name, want in manifest.items():
        got = actual.get(name)
        if got is None:
            missing.append(name)
        elif got == want:
            verified += 1
        else:
            changed.append(name)
    unexpected = [name for name in actual if name not in manifest]

    print(json.dumps({
        'verified': verified,
        'missing': sorted(missing),
        'changed': sorted(changed),
        'unexpected': sorted(unexpected),
    }))
    return 0 if not (missing or changed or unexpected) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
