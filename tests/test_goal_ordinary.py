"""Controller handoffs must not manufacture a command or evidence for a different revision."""
import importlib.util
from pathlib import Path
import shlex
import tempfile
import unittest


spec = importlib.util.spec_from_file_location('ordinary', Path(__file__).resolve().parents[1]/'scripts/goal_ordinary.py')
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)


class OrdinaryGuidance(unittest.TestCase):
    def test_system_inventory_only_with_local_checker_and_optional_literal_listing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            cmd = 'node --version; ls /opt/local/modules 2>/dev/null | head -5; ls /opt/lib/ | head -20'
            request = 'Verify with python3 -BI public_check.py first.'
            self.assertFalse(guide.runtime_inventory(root, request, cmd))
            (root/'public_check.py').touch()
            self.assertTrue(guide.runtime_inventory(root, request, cmd))
            combined = 'ls -la '+str(root/'.goal')+'; echo "---"; node --version; echo "---"; ls /opt/lib/ 2>/dev/null | head'
            self.assertTrue(guide.runtime_inventory(root, request, combined))
            for extra in ('; touch file', '; ls ../elsewhere', '; echo $(pwd)', '; pwd', ' && echo ---'):
                self.assertFalse(guide.runtime_inventory(root, request, combined+extra))
            for suffix in (' Check dependencies.', ' Inspect /opt/lib/.', ' 请确认版本。'):
                self.assertFalse(guide.runtime_inventory(root, request+suffix, cmd))
            for bad in (cmd+'; echo x', cmd+' >out', 'node --version; ls '+str(root),
                        'node --version; ls /opt/../etc', 'node --version', 'node --version; ls /opt/$(pwd)'):
                self.assertFalse(guide.runtime_inventory(root, request, bad))

    def test_late_check_requires_a_full_current_measurement(self):
        view = dict(next='review-remaining-criteria-and-close', binding=dict(artifact='new'))
        row = dict(type='original-check', native_call='call', artifact='new', checks=['AC-1','AC-2'],
                   observation=['AC-1','AC-2'], details={'AC-2':{'exit':0}})
        self.assertTrue(guide.current_pass(view, [row], 'AC-2'))
        for change in (dict(artifact='old'),dict(native_call=None),dict(observation=['AC-2']),
                       dict(details={}),dict(type='observed-edit')):
            self.assertFalse(guide.current_pass(view, [row, dict(row, **change)], 'AC-2'))
        self.assertFalse(guide.current_pass(dict(view,evidence_gap={'reason':'missing'}),[row],'AC-2'))

    def test_draft_needs_one_literal_existing_project_checker(self):
        initial = {'tools/check.js': 'a'*64, 'empty.py': None, 'unseen.py': 'missing', '../outside.py': 'b'*64}
        literal = 'node tools/check.js'
        self.assertEqual(guide.draft_example('交付说明。验收命令：`'+literal+'`。', initial), literal)
        self.assertEqual(guide.draft_example('Run node tools/check.js before editing and after the change.', initial), literal)
        for request in ('Verify with python3 empty.py.', 'Verify with python3 unseen.py.',
                        'Run node tools/check.js before deployment.', 'Run node tools/check.js && echo done.',
                        'Test with node tools/check.js. Run node tools/check.js before editing and after the change.',
                        'Test with python3 ../outside.py.', 'Verify with node tools/check.js && echo ok.',
                        'Verify with node tools/check.js. Test with node tools/check.js.',
                        'See node tools/check.js in the source.', 'Test with node tools/check.js partial.'):
            self.assertIsNone(guide.draft_example(request, initial), request)

    def test_explicit_repeat_and_staged_work_have_no_late_hint(self):
        cmd = 'ruby verify.rb'
        initial = {'verify.rb': '1'*64}
        request = 'Normalize each row. Verify with '+cmd+'.'
        self.assertTrue(guide.single_check(request, initial, cmd))
        for more in (' Repeat twice.', ' Then run it again.', ' Rerun after the review.',
                     ' Every change requires a fresh check.', ' 审阅之后再跑。', ' 需要单独执行。', ' Run '+cmd+'.'):
            self.assertFalse(guide.single_check(request+more, initial, cmd), more)

    def test_late_hint_needs_a_single_native_pass_and_an_open_delivery(self):
        view = dict(next='review-and-submit-close', pending=[], binding=dict(artifact='a'))
        row = dict(type='original-check', artifact='a', native_call='check', checks=['AC-2'],
                   observation=['AC-2'], details={'AC-2': {'exit': 0}})
        self.assertTrue(guide.reviewed_check(view, [row], 'AC-2'))
        for change in (dict(artifact='old'), dict(observation=[]), dict(native_call=None),
                       dict(details={'AC-2': {'exit': 1}}), dict(checks=['AC-1','AC-2'])):
            self.assertFalse(guide.reviewed_check(view, [dict(row, **change)], 'AC-2'))
        for rows in ([], [row, row]):
            self.assertFalse(guide.reviewed_check(view, rows, 'AC-2'))
        for change in (dict(pending=['one']), dict(next='repair-original-request')):
            self.assertFalse(guide.reviewed_check(dict(view, **change), [row], 'AC-2'))

    def test_stdin_batches_must_only_exercise_the_same_file(self):
        root = Path('/tmp/project with spaces')
        example = "printf '%s' 'two; lines' | python3 -BI app.py"
        doc = "python3 app.py <<'END'\ntext\nEND"
        loop = 'for data in 1 2 3; do echo "$data"; printf "%s" "$data" | python3 app.py; done'
        for command in (example, example+'; echo; '+example+'; echo', example+'; echo data|python3 ./app.py', doc, loop, example+' && '+example,
                        'cd '+shlex.quote(str(root))+' && '+example,
                        "python3 -c 'import runpy; runpy.run_path(\"app.py\")'"):
            self.assertTrue(guide.sample(root, command, 'app.py'), command)
        for command in (doc+'\ntrue', doc.replace("'END'", 'END'), example+'; pwd',
                        'echo; echo', example+'; echo hi', example+'; echo; echo',
                        example+'; echo; '+example.replace('app.py', 'other.py'),
                        loop.replace('echo', 'rm'), loop.replace('app.py;', 'app.py; pwd;'),
                        loop.replace('app.py', 'other.py'), loop.replace('in 1', 'in $(ls)'),
                        'echo data | custom app.py', example+'; echo data | python3 other.py',
                        example+' && rm app.py', 'echo $(pwd) | python3 app.py', 'cat data | python3 app.py',
                        'python3 -c "print(1)"', 'cd / && '+example):
            self.assertFalse(guide.sample(root, command, 'app.py'), command)

    def test_wrong_verifier_hint_does_not_override_an_existing_other_script(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'a').mkdir()
            words = shlex.split(guide.verification(root, 'run'))
            words[2] = 'a/../goal_context.py'
            self.assertTrue(guide.noncanonical_path(root, 'run', words))
            (root/'goal_context.py').write_text('pass')
            self.assertFalse(guide.noncanonical_path(root, 'run', words))

    def test_unavailable_or_stopped_actions_are_never_suggested(self):
        view = dict(next='implement-or-dispatch', verify_current='original')
        self.assertIn('original', guide.next_action(view))
        for change in (dict(paused=True), dict(expired=True), dict(iteration_budget={'exhausted': True}),
                       dict(verify_current=None), dict(next='repair-original-request'),
                       dict(next='review-and-submit-close')):
            self.assertIsNone(guide.next_action(dict(view, **change)))
