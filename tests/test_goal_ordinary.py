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

    def test_preflight_only_advises_on_optional_operations(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root/'input').touch()
            (root/'check_file.py').touch()
            self.assertTrue(guide.optional_preflight(root,'Write the report',f'python3 -I "{root}/check_file.py" details'))
            self.assertFalse(guide.optional_preflight(root,'Write the report','python3 check_file.py details',drafted=True))
            self.assertFalse(guide.optional_preflight(root,'Write the report','python3 "check_file.py" details && echo extra'))
            self.assertFalse(guide.optional_preflight(root,'Write the report','python3 "check_file.py" --write'))
            self.assertFalse(guide.optional_preflight(root,'Write the report','python3 "check_file.py" /other'))
            self.assertFalse(guide.optional_preflight(root,'Write the report','shasum -a 256 input'))
            for command in ['which node npx python3 2>/dev/null; node --version 2>/dev/null; ls /Applications | grep -i chrom; ls ~/.cache/ms-playwright 2>/dev/null; npm ls -g --depth=0 2>/dev/null | head -30',
                            'which node npx python3; ls /opt/homebrew/lib/node_modules 2>/dev/null; '
                            '''python3 -c "import playwright, sys; print('playwright', playwright.__file__)" 2>&1 | tail -1''',
                            'which node npm python3 2>/dev/null; ls /Applications | grep -i -E "browser|framework" ; '
                            '''python3 -c "import example; print('example', example.__file__)" 2>&1 | tail -1''',
                            'command -v node python3; node -e "console.log(process.version)" 2>&1 | head -3; '
                            'python3 -c "import sys; print(sys.version)"',
                            'ls /Applications | head -30; which node npx python3; '
                            'ls "/Applications/A Browser.app" 2>/dev/null | head',
                            'command -v node; command -v python3; ls -d "/Applications/A Tool.app" /opt/bin 2>/dev/null',
                            'command -v node; ls -d /Applications/*Tool* /Applications/*tool* 2>/dev/null; '
                            '''python3 -c "import importlib.util as u; print([m for m in ['x','y'] if u.find_spec(m)])"''',
                            '''python3 -c "import importlib.util as u; print('x', bool(u.find_spec('x')))"; command -v node''',
                            'ls -d "/Applications/An App.app" /opt/bin 2>/dev/null; command -v node python3; '
                            'echo "---"; python3 -c "import sys; print(sys.version)"',
                            'command -v node npx; python3 -c "import importlib.util as u; '
                            "print('engine', u.find_spec('engine') is not None); print('render', u.find_spec('render'))\"",
                            'which node npm python3 2>&1; node -e "console.log(process.version)" 2>&1; ls /Applications 2>/dev/null | head -30',
                            'shasum -a 256 input && date -j -f "%Y-%m-%d" 2026-12-14 "+%Y-%m-%d %A"',
                            'python3 '+str(root/'check_file.py'),
                            'python3 -I '+str(root/'check_file.py')+' --selftest']:
                self.assertTrue(guide.optional_preflight(root,'Write the report',command))
                self.assertFalse(guide.optional_preflight(root,'Run '+command,command))
                self.assertFalse(guide.optional_preflight(root,'Inspect dependencies',command))
                self.assertFalse(guide.optional_preflight(root,'Write the report',command+'; touch output'))
            self.assertFalse(guide.optional_preflight(root,'Check data','shasum -a 256 /etc/hosts'))
            self.assertFalse(guide.optional_preflight(root,'Check data','python3 check_file.py --update'))
            self.assertFalse(guide.optional_preflight(root,'Check data','which node; ls /opt/data | grep -i x | touch foo'))
            self.assertFalse(guide.optional_preflight(root,'Check data',f'which node; ls -d /opt/data {root}'))
            self.assertFalse(guide.optional_preflight(root,'Inspect /opt/data','which node; ls -d /opt/data'))
            self.assertFalse(guide.optional_preflight(root,'Check data','which node; ls /opt/*/data'))
            self.assertFalse(guide.optional_preflight(root,'Check data','which node; echo data > file'))
            self.assertFalse(guide.optional_preflight(root,'Use check_file.py','python3 check_file.py --selftest'))
            for probe in ('import sys; print(open("foo"))', 'import os; os.unlink("foo")', 'import sys; print(sys.argv)',
                          'import importlib.util as u; print(bool(open("x")), u.find_spec("x"))'):
                self.assertFalse(guide.optional_preflight(root, 'Check data', "which node; python3 -c '"+probe+"'"))

    def test_package_discovery_cannot_absorb_a_business_command(self):
        package = Path('/installation/goal loop')
        lookup = f'cd "{package}" && ls scripts references && grep -rn "check:" scripts/*.py | head -40'
        self.assertTrue(guide.package_discovery(package,guide.shell_words(lookup)))
        self.assertTrue(guide.package_discovery(package,guide.shell_words(lookup+' 2>/dev/null')))
        for outer in (lookup+' && touch output', lookup+' > /tmp/output', lookup+'; cat ../../notes',
                      lookup+'; cd /other', 'ls /project/scripts | head -2', 'ls /project/data'):
            self.assertFalse(guide.package_discovery(package,guide.shell_words(outer)))

    def test_explicit_exclusive_write_is_not_inferred_from_an_example_or_a_list(self):
        for text in ['Only out/report.csv may be edited.', '请仅允许修改 out/report.csv。',
                     'Build a report. Change only out/report.csv. Keep the sources.']:
            self.assertEqual(guide.sole_output(text), 'out/report.csv')
        for text in ['Only a.csv and b.csv may be edited.', 'Only ../file.txt may be edited.',
                     'Only a.csv may be edited. Except for b.csv.', 'Example: Edit only notes.txt.',
                     'Try "Edit only notes.txt."', 'Only a/b.txt may be read.']:
            self.assertIsNone(guide.sole_output(text))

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

    def test_verified_copy_with_wrong_ticket_redirects_without_running_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()/'project'
            root.mkdir()
            package = root.parent/'copy'
            (package/'scripts').mkdir(parents=True)
            (package/'assets').mkdir()
            (package/'assets/install-files.json').write_text('[]')
            words = shlex.split(guide.verification(root, 'a'*32))
            script = package/'scripts/goal_context.py'
            script.write_bytes(Path(words[2]).read_bytes())
            words[2] = str(root/'../copy/scripts/goal_context.py')
            words[-1] = 'b'*64
            self.assertTrue(guide.noncanonical_path(root, 'a'*32, words+['2>&1']))
            self.assertFalse(guide.noncanonical_path(root, 'a'*32, words+[';', 'true']))
            script.write_text('different')
            self.assertFalse(guide.noncanonical_path(root, 'a'*32, words))

    def test_unavailable_or_stopped_actions_are_never_suggested(self):
        view = dict(next='implement-or-dispatch', verify_current='original')
        self.assertIn('original', guide.next_action(view))
        for change in (dict(paused=True), dict(expired=True), dict(iteration_budget={'exhausted': True}),
                       dict(verify_current=None), dict(next='repair-original-request'),
                       dict(next='review-and-submit-close')):
            self.assertIsNone(guide.next_action(dict(view, **change)))
