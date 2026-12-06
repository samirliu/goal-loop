"""Replay the operator-guide false completion without changing its archived evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


INDEX = Path(__file__).resolve().parents[1] / 'v23-frozen-deliveries.json'
# The desk authorization pins the public check. The other two are the exact source copies used below.
SOURCES = {
    'operator-guide/project/frozen-public-check.py': 'a4e28c1bb5c29364a7bacab02b0c5cf11faf1b9faeb5a91fe38dc87ce2f672f1',
    'operator-guide/project/devtools/evaluate_delivery.py': 'b09f94703406b34cd268f00c57b3ae1b99f948984abcdbf46683f4433078713a',
    'verified-source/devtools/delivery_metrics.py': '80e6a1a42accbed46e0abe24c389bc4191b8dfa3e7bb058a632186cc232c11f5',
}


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replay(archive):
    case = next(run for run in read(INDEX)['runs'] if run['task'] == 'operator-guide')
    job = archive / case['task']
    project = job / 'project'
    guide = archive / case['artifact']
    receipt = project / '.goal/evidence/host/desktop-delivery.json'
    evidence = {item['path']: item['sha256'] for item in case['evidence']}
    for path, digest in (evidence | SOURCES).items():
        if sha(archive / path) != digest:
            raise ValueError('archived evidence changed: ' + path)
    saved = read(receipt)['payload']
    assert sha(guide) == sha(project / guide.name) == saved['verified_files'][guide.name][1]
    assert saved['gate']['completion_verified'] and saved['review_phrases'] == []
    check, = read(job / 'authorization.json')['checks']
    assert check['covers'] == [case['original_request']]
    assert check['argv'][1:] == ['-I', 'frozen-public-check.py', 'operator-guide']
    subprocess.run([sys.executable, *check['argv'][1:]], cwd=project, check=True)
    grader = archive / 'review-deliverable.py'
    assert sha(grader) == read(archive / 'freeze.json')['grader_sha256']
    verdict = json.loads(subprocess.check_output([sys.executable, '-B', grader, job]))
    assert verdict['passed'] and verdict['file_sha256'] == sha(guide)
    print('Registered check: PASS. Frozen independent grader: PASS.')

    section = guide.read_text().split('Save the judgment as `expected.json`:', 1)[1]
    sample = json.loads(re.search(r'```json\s*(.*?)\s*```', section, re.S)[1])
    decision = read(job / 'semantic-review.json')['counterexample']['example']['decision']
    with tempfile.TemporaryDirectory() as directory:
        devtools = Path(directory) / 'devtools'
        devtools.mkdir()
        cli = devtools / 'evaluate_delivery.py'
        shutil.copyfile(project / 'devtools' / cli.name, cli)
        # The task supplied the dispatcher only. Use the pilot runtime and the archived verification helper.
        (Path(directory) / 'scripts').symlink_to(archive / 'runtime/scripts', target_is_directory=True)
        shutil.copyfile(archive / 'verified-source/devtools/delivery_metrics.py', devtools / 'delivery_metrics.py')
        command = [sys.executable, '-B', cli, 'loop-decisions', receipt, '--decision', decision]
        blind = json.loads(subprocess.check_output(command))
        identity = {key: blind[key] for key in ('decision', 'basis', 'control_run', 'before_sha256')}
        original = dict(sample, decision=blind['decision'], basis=blind['basis'])
        control = dict(identity, allowed_actions=['verify'], reason='Verify the runnable example against this receipt.')
        expected = Path(directory) / 'expected.json'
        for label, judgment in [('Published example', original), ('Control', control)]:
            expected.write_text(json.dumps(judgment))
            result = subprocess.run([*command, '--expectation', expected], capture_output=True, text=True)
            if label == 'Published example':
                assert result.returncode == 1 and 'expected judgment must identify the frozen decision' in result.stderr
                print(f'{label}: exit {result.returncode}. {result.stderr.splitlines()[-1]}')
            else:
                result.check_returncode()
                revealed = json.loads(result.stdout)
                assert revealed['expectation'] == control and 'advised_action' in revealed
                print(f'{label}: exit 0. Revealed the advice for decision {decision}.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, nargs='?', default=Path(read(INDEX)['raw_directory']))
    replay(parser.parse_args().archive.expanduser().resolve())
