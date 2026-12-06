"""Replay the same observations at both native entries and review the live submission."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_context_submit as ordinary
import test_desktop_delivery as desktop


ROOT = Path(__file__).resolve().parents[1]
EVALUATE = ROOT / 'devtools/evaluate_delivery.py'
CASES = list('abcdefghij')


def cli(*args):
    return json.loads(subprocess.check_output([sys.executable, '-B', str(EVALUATE), *map(str, args)]))


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')
    return path


class EntryParity(unittest.TestCase):
    def setUp(self):
        parent = os.environ.get('GOAL_LOOP_REPLAY_EVIDENCE')
        if parent:
            self.files = Path(tempfile.mkdtemp(prefix=self._testMethodName + '-', dir=parent)).resolve()
        else:
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            self.files = Path(folder.name)
        self.intake = self.files / 'intake'
        self.intake.mkdir()
        self.counter = self.files / 'checker-calls.txt'
        enrollment = patch.dict(os.environ, GOAL_LOOP_RELEASE_INTAKE=str(self.intake))
        enrollment.start()
        self.addCleanup(enrollment.stop)

    def checker(self, artifact):
        return (f'from pathlib import Path\ncases = {CASES!r}\n'
                f'count = int(Path({artifact.name!r}).read_text())\n'
                f'with Path({str(self.counter)!r}).open("a") as log: print(count, file=log)\n'
                'print("GOAL_CASES all=" + ",".join(cases) + " failed=" + (",".join(cases[:count]) or "-"))\n'
                'raise SystemExit(bool(count))\n')

    def test_ordinary(self):
        entry = ordinary.ContextEntry()
        entry.setUp()
        self.addCleanup(entry.doCleanups)
        project = entry.f.project.resolve()
        entry.begin_review_session('Correct the omissions in the answer.')
        entry.author(dict(context=entry.f.view()))
        target = project / 'answer'
        target.write_text('0')
        (project / 'check.py').write_text(self.checker(target))
        result = entry.stamp(entry.f.view())
        self.assertEqual(result.returncode, 0, result.stderr)

        def measure(call, repeat):
            command = entry.f.view()['verify_current']
            result = subprocess.run(shlex.split(command), text=True, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            response = dict(tool_name='Bash', tool_input=dict(command=command), tool_use_id=call,
                            tool_response=dict(stdout=result.stdout))
            for _ in range(1 + repeat):
                entry.native_hook('PostToolUseFailure', **response)

        self.exercise(target, entry.f.state / 'evidence/verification-feedback.json', measure, entry.native_hook)
        # A real clear publishes the old ledger under .goal/history; score it from the original admission.
        cleared = json.loads(subprocess.check_output([sys.executable, '-I', str(ROOT / 'scripts/goal_commands.py'),
                                                      'clear', '--project', str(project)]))
        self.assertTrue((Path(cleared['archive']) / 'evidence/verification-feedback.json').is_file())
        score = cli('loop-score', self.files / 'window.json', '--intake', self.intake,
                    '--labels', self.files / 'labels.json')
        self.assertEqual(score['decision_quality']['targeted']['fully_judged'], 2)
        save(self.files / 'archived-score.json', score)

    def test_registered_desktop(self):
        entry = desktop.DesktopDelivery()
        entry.setUp()
        self.addCleanup(entry.doCleanups)
        target = entry.artifact
        (entry.root / 'check.py').write_text(self.checker(target))
        rule = dict(name='Required records', covers=[entry.objective], argv=[sys.executable, '-I', 'check.py'],
                    inputs=['check.py'])
        desktop.delivery.authorize(entry.root, dict(objective=entry.objective, files=[target.name], checks=[rule]))
        entry.hook('UserPromptSubmit', prompt=entry.prompt)
        command = shlex.join(desktop.delivery.approved(entry.root, entry.objective)['checks'][0]['argv'])

        def measure(call, repeat):
            for _ in range(1 + repeat):
                result = entry.run_check_tool(command, call)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

        self.exercise(target, entry.root / desktop.delivery.RECEIPT, measure, entry.hook)

    def exercise(self, target, receipt, measure, hook):
        def identifiers():
            raw = json.loads(receipt.read_bytes())
            events = raw['observations'] if 'observations' in raw else raw['payload']['decisions']
            return [row['id'] for row in events]

        self.counter.write_text('')  # Exclude pre-approval smoke from the measured calls.
        target.write_text('8')
        measure('baseline', 10)
        self.assertEqual(len(identifiers()), 1)
        measure('repeated', 0)
        decisions = identifiers()
        self.assertEqual(len(decisions), 2)
        admissions = list(self.intake.glob('submission-*.json'))
        admission, = [desktop.delivery.host.load(path) for path in admissions]
        run = admission['submission']
        control = desktop.delivery.host.load(self.intake / f'binding-{run}.json')['control_run']
        window = save(self.files / 'window.json',
                      dict(release_window=dict(build_sha256=admission['build_sha256'], admissions=[]), runs=[]))

        def freeze(decision, name, allowed, reason):
            blind = cli('loop-decisions', receipt, '--decision', decision)
            self.assertFalse({'advised_action', 'operations', 'next', 'outcome', 'terminal'} & blind.keys())
            self.assertEqual(blind['control_run'], control)
            prior, current = blind['previous'][-1], blind['current']
            prior_cases = prior['observation']['cases']['AC-1']
            cases = current['observation']['cases']['AC-1']
            self.assertEqual(prior_cases, dict(all=CASES, failed=CASES[:8]))
            self.assertEqual(cases, dict(all=CASES, failed=CASES[:8 if allowed == 'change' else 4]))
            artifact = 'artifact' if 'artifact' in current else 'files'
            self.assertEqual(prior[artifact] == current[artifact], allowed == 'change')
            save(self.files / f'{name}-before.json', blind)
            identity = {key: blind[key] for key in ('control_run', 'decision', 'before_sha256', 'basis')}
            return save(self.files / f'{name}-expect.json', dict(identity, allowed_actions=[allowed], reason=reason))

        def act(tool, call, count):
            args = dict(tool_name=tool, tool_use_id=call, tool_input=dict(file_path=str(target)))
            permitted = hook('PreToolUse', **args)
            self.assertNotEqual(permitted.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny', permitted)
            if tool == 'Edit':
                target.write_text(str(count))
            value = target.read_text()
            self.assertEqual(value, str(count))
            hook('PostToolUse', **args, tool_response=value)

        repeat = freeze(decisions[-1], 'repeat', 'change',
                        'The same bytes still fail the same eight cases. Inspect a failing example.')
        act('Read', 'inspect', 8)
        act('Edit', 'repair-4', 4)
        measure('four', 0)
        improved = identifiers()[-1]
        progress = freeze(improved, 'progress', 'continue',
                          'Four of eight omissions were repaired and previously passing cases still pass.')
        for count in (2, 1):
            act('Edit', f'repair-{count}', count)
            measure(f'check-{count}', 0)

        moved = self.files / receipt.name
        shutil.copyfile(receipt, moved)
        rows = cli('loop-decisions', moved)['decisions']
        counts = [8, 8, 4, 2, 1]
        self.assertEqual(self.counter.read_text().splitlines(), list(map(str, counts)))
        self.assertEqual([r['observation']['cases']['AC-1']['failed'] for r in rows], [CASES[:i] for i in counts])
        self.assertEqual([r['advised_action'] for r in rows], ['continue', 'change', 'continue', 'continue', 'continue'])
        self.assertEqual([r['trend'] for r in rows[2:]], ['advanced'] * 3)

        labels = []
        for file, name, tool, call, count in ((repeat, 'repeat', 'Read', 'inspect', 4),
                                              (progress, 'progress', 'Edit', 'repair-2', 2)):
            expected = json.loads(file.read_text())
            args = ('loop-decisions', moved, '--decision', expected['decision'], '--expectation', file)
            reveal = cli(*args)
            save(self.files / f'{name}-reveal.json', reveal)
            self.assertEqual(reveal['next']['tool_use_id'], call)
            self.assertEqual((reveal['next']['kind'], reveal['next']['ok']), (tool, True))
            self.assertEqual(reveal['next_measurement']['cases']['AC-1']['failed'], CASES[:count])
            identity = {key: expected[key] for key in ('control_run', 'decision', 'basis', 'before_sha256')}
            actual = 'change' if tool == 'Read' else 'continue'
            observed = save(self.files / f'{name}-observed.json',
                            dict(identity, run=run, actual_action=actual, action_receipt=call,
                                 reason=f'{tool} returned successfully on the saved artifact.'))
            labels.extend(cli(*args, '--observed', observed))
        review = save(self.files / 'labels.json', labels)
        score = cli('loop-score', window, '--intake', self.intake, '--labels', review)
        duplicate = save(self.files / 'resent.json', [*labels, labels[0]])
        self.assertEqual(score, cli('loop-score', window, '--intake', self.intake, '--labels', duplicate))
        self.assertEqual(score['submitted'], 1)
        self.assertEqual(score['decision_quality']['targeted']['fully_judged'], 2)
        save(self.files / 'score.json', score)
        # Re-export the relocated originals so the development score can be reproduced after fixture cleanup.
        original = dict(run=run, receipt=str(moved), decisions=rows, deadline_mode='unlimited', delivered=None,
                        accepted=None, delivered_on_time=None, completion_claimed=None)
        offline = save(self.files / 'replay-window.json', dict(runs=[original]))
        replay = cli('loop-score', offline, '--labels', review)
        self.assertEqual(replay['decision_quality'], score['decision_quality'])
