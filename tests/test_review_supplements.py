import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1]/'scripts/goal_quality.py'
spec = importlib.util.spec_from_file_location('quality_supplement', SCRIPT)
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class PreservationEvidence(unittest.TestCase):
    def test_quoted_compound_names_are_atomic_across_writing_systems(self):
        from scripts import goal_review_history as history
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ('A+totals.json', 'B(2).txt', 'edition.v2/index.md', 'aisle 3/list.csv'):
                for quotes in ('""', '『』', '«»', '‘’'):
                    literal = quotes[0]+name+quotes[1]
                    self.assertEqual(history.initial(root, 'Produce '+literal), {name:'missing'})
                    self.assertEqual(history.initial(root, 'Skip '+quotes[0]+'../'+name+quotes[1]), {})

    def test_entry_snapshot_keeps_exact_quoted_products_instead_of_their_tails(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'report.json').write_text('different product')
            (root/'Brief notes.md').write_text('Published')
            source = history.hashes(root, ['Brief notes.md'])['Brief notes.md']
            for left, right in (('"', '"'), ('「', '」'), ('“', '”'), ('`', '`')):
                request = f'Preserve {left}Brief notes.md{right} and deliver {left}出刊 资料/Final  report.json{right}.'
                observed = history.entry(root, request)
                self.assertTrue(observed['initial_files'] == {
                    'Brief notes.md':source, '出刊 资料/Final  report.json':'missing'},
                    'entry lost a quoted public output or attributed its tail to another file')
                self.assertEqual(set(observed['initial_lines']), {'Brief notes.md'})
            for name in ('../Hidden report.json', 'folder/.Private report.json', '/Library/New report.json',
                         'a//New report.json', 'a\\New report.json'):
                self.assertEqual(history.initial(root, 'Do not process "'+name+'".'), {})

    def test_entry_preserves_bare_names_and_command_arguments(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'README').write_text('note')
            (root/'check.py').write_text('pass')
            request = 'Read `README`, write output.txt and run `python3 check.py` before and after.'
            self.assertEqual(history.initial(root, request), history.hashes(root, ['README', 'check.py', 'output.txt']))
            self.assertEqual(history.initial(root, 'Use source.tsv and "other.txt".'),
                             {'source.tsv':'missing', 'other.txt':'missing'})
            self.assertTrue(history.initial(root, 'Run `./verify input.csv` before editing.') == {'input.csv':'missing'},
                            'entry lost a file argument to a project-local command')

    def test_invalid_quoted_paths_never_supply_an_internal_filename(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'notes.txt').write_text('unrelated')
            for name in ('../draft notes.txt backup', 'draft//folder notes.txt backup',
                         'draft/.hidden notes.txt backup', '/old notes.txt copy', 'old\\notes.txt'):
                request = 'Ignore "'+name+'". Write "go Final.json".'
                self.assertTrue(history.initial(root, request) == {'go Final.json':'missing'},
                                'entry misclassified a quoted path fragment or a command-like filename')
            request = 'Read notes.txt and ignore 「../draft notes.txt backup」。'
            self.assertEqual(history.initial(root, request), history.hashes(root, ['notes.txt']))

    def test_quoted_filename_does_not_suppress_an_independent_mention_of_the_tail(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'totals.json').write_text('original')
            request = 'Read totals.json. Write "Final totals.json" and 「二版 资料/totals.json」。'
            expected = history.hashes(root, ['totals.json', 'Final totals.json', '二版 资料/totals.json'])
            self.assertEqual(history.initial(root, request), expected)
            self.assertEqual(history.initial(root, 'Run `python3 -I check.py`. Publish "New totals.json".'),
                             {'check.py':'missing', 'New totals.json':'missing'})
            self.assertEqual(history.initial(root, 'Write "brush strokes.txt" and "node log.txt".'),
                             {'brush strokes.txt':'missing', 'node log.txt':'missing'})

    def test_review_assignments_keep_exact_public_filenames_with_spaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'.goal').mkdir()
            chapter = 'Audio export/Chapter times.json'
            other = '海报 初稿.txt'
            (root/chapter).parent.mkdir()
            for name in (chapter, other):
                (root/name).write_text('contents do not belong in a dispatch')
            plan = root/'.goal/work-plan.md'
            plan.write_text(f'- [x] T1 edit | owner=staff | files={other}, {chapter}\n')
            observed = quality.requested_plan_files(root, 'List the outputs in the work plan.')
            self.assertTrue(observed == [dict(task='T1', files=sorted([chapter, other]))],
                            'review omitted public files containing spaces')
            plan.write_text(f'- [ ] T1 edited | files={other}\n- [ ] T2 publish | files={chapter}\n')
            self.assertNotEqual(observed, quality.requested_plan_files(root, 'List the outputs in the work plan.'))

    def test_review_assignments_do_not_turn_notes_or_aliases_into_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'.goal').mkdir()
            (root/'.goal/private note.md').write_text('do not disclose')
            (root/'local alias.md').symlink_to(root/'.goal/private note.md')
            (root/'some folder').mkdir()
            (root/'.goal/work-plan.md').write_text(
                '- [x] T1 archive | files=report.txt, report.txt internal note, .goal/private note.md, '
                'local alias.md, some folder, ../another folder/report.txt\n')
            self.assertEqual(quality.requested_plan_files(root, '提交工作计划。'), [dict(task='T1', files=['report.txt'])])

    def test_malformed_plan_path_cannot_interrupt_an_unrelated_assignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'.goal').mkdir()
            (root/'.goal/work-plan.md').write_text('- [ ] T1 archive | files=invalid \x00 path, report.txt\n')
            try:
                assignments = quality.requested_plan_files(root, 'Show the work plan.')
            except ValueError as exc:
                if 'embedded null' not in str(exc).lower():
                    raise
                self.fail('invalid path interrupted the dispatch of valid assignments')
            self.assertEqual(assignments, [dict(task='T1', files=['report.txt'])])

    def test_plan_receipt_requires_a_public_regular_path_for_names_with_spaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'.goal').mkdir()
            folder = root/'Final  mixes'
            folder.mkdir()
            (folder/'中文.txt').touch()
            (folder/'.draft note').touch()
            (root/'local alias').symlink_to(folder, target_is_directory=True)
            (root/'self link').symlink_to(root/'self link')
            (root/'back\\slash name').touch()
            plan = root/'.goal/work-plan.md'
            name = 'Final  mixes/中文.txt'
            plan.write_text(
                f'- [ ] T1 file | files={name}, local alias/中文.txt, self link, {name}, '
                f'{root}/{name}, Final  mixes//中文.txt, Final  mixes/./中文.txt, Final  mixes/.draft note, '
                'back\\slash name, not written yet.txt | owner=someone\n'
                f'- [x] T2 mention {name} | files= | files={name}\n')
            self.assertEqual(quality.requested_plan_files(root, 'Include the work plan.'),
                             [dict(task='T1', files=[name])])
            (root/name).unlink()
            self.assertEqual(quality.requested_plan_files(root, 'Include the work plan.'), [])

    def test_requested_plan_only_exposes_well_formed_public_file_assignments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertIsNone(quality.requested_plan_files(root, 'Write a project plan.'))
            (root/'.goal').mkdir()
            plan = root/'.goal/work-plan.md'
            plan.write_text('# files=not-a-task\n'
                            '- [x] T1 files=private.txt | owner=internal | files=src/main.py, .env, /tmp/x, '
                            'src/../outside, src/.secret, .goal/goal.md, src/main.py\n'
                            '- [ ] T2 controller | files:a.json,b.json\n'
                            '- [x] T3 conflicting | files=a.json | files=b.json\n'
                            '- [ ] T4 no file assignment | owner=internal\n')
            for request in ('Include them in the work-plan.', '放在任务计划里'):
                self.assertEqual(quality.requested_plan_files(root, request),
                                 [dict(task='T1', files=['src/main.py']), dict(task='T2', files=['a.json','b.json'])])
            plan.write_text('- [x] T1 done | files=.goal/state.rec\n')
            self.assertEqual(quality.requested_plan_files(root, 'Show the work plan.'), [])
            plan.unlink()
            plan.symlink_to(root/'elsewhere')
            with self.assertRaisesRegex(quality.QualityError, 'symlink'):
                quality.requested_plan_files(root, 'Update work-plan.md.')

    def test_unmodified_shell_wrapper_requires_its_exact_native_return(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            command = 'python3 check.py'
            session = dict(session='first', request=f'Run `{command}`.', review_transcript='one')
            record = dict(session='first', initial_files={}, events=[], pending={})
            for call, wrapper in [('echo', command+'; echo $?'), ('cwd', f'cd {root} && '+command)]:
                bound = history.check_binding(root, session['request'], wrapper)
                start = dict(hook_event_name='PreToolUse', tool_name='Bash', tool_use_id=call,
                             tool_input=dict(command=wrapper), transcript_path='one', cwd=str(root))
                end = dict(start, hook_event_name='PostToolUse', tool_response=dict(stdout='0'))
                self.assertTrue(history.observation(root, session, start, record, bound))
                plain = dict(end, tool_input=dict(command=command))
                self.assertFalse(history.observation(root, session, plain, record,
                                                    history.check_binding(root, session['request'], command)))
                self.assertTrue(history.observation(root, session, end, record, bound))
            self.assertEqual([e['tool_use_id'] for e in record['events']], ['echo', 'cwd'])

    def test_legacy_call_id_is_not_a_scoped_id(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            command = 'python3 check.py'
            request = f'Run `{command}`.'
            binding = history.check_binding(root, request, command)
            old = dict(session='old', request=request, review_transcript='old')
            new = dict(session='new', request=request, review_transcript='new')
            for collision in ('["new", "same"]', '["new","same"]', 'new:same', 'pending:["new", "same"]'):
                record = dict(session='old', initial_files={}, events=[],
                              pending={collision: dict(binding, before={}, started=1)})
                end = dict(hook_event_name='PostToolUse', tool_name='Bash', tool_use_id='same',
                           tool_input=dict(command=command), transcript_path='new', cwd=str(root), tool_response={})
                self.assertFalse(history.observation(root, new, end, record, binding),
                                 'legacy id was mistaken for a scoped check')
                legacy = dict(end, tool_use_id=collision, transcript_path='old')
                self.assertTrue(history.observation(root, old, legacy, record, binding))
                self.assertEqual([e['session'] for e in record['events']], ['old'])

    def test_sessions_can_finish_overlapping_checks_and_resume_legacy_history(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            command = 'python3 check.py'
            request = f'Run `{command}`.'
            binding = history.check_binding(root, request, command)
            record = dict(session='old', initial_files={}, events=[],
                          pending={'legacy': dict(binding, before={}, started=1)})

            def observe(session, event, call):
                controller = dict(session=session, request=request, review_transcript=session)
                payload = dict(hook_event_name=event, tool_name='Bash', tool_use_id=call,
                               tool_input=dict(command=command), transcript_path=session, cwd=str(root),
                               tool_response={})
                return history.observation(root, controller, payload, record, binding)

            self.assertFalse(observe('new', 'PostToolUse', 'legacy'), 'legacy result crossed sessions')
            self.assertTrue(observe('old', 'PostToolUse', 'legacy'))
            for session in ('old', 'new', 'third'):
                self.assertTrue(observe(session, 'PreToolUse', 'same'), 'duplicate call id across sessions')
                self.assertFalse(observe(session, 'PreToolUse', 'same'))
            for session in ('new', 'third', 'old'):
                self.assertTrue(observe(session, 'PostToolUse', 'same'))
                self.assertFalse(observe(session, 'PostToolUse', 'same'))
            self.assertEqual([e['session'] for e in record['events']], ['old', 'new', 'third', 'old'])

    def test_check_result_cannot_settle_a_pending_call_from_another_session(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            command = 'python3 check.py'
            session = dict(session='first', request=f'Run `{command}`.', review_transcript='one')
            other = dict(session, session='second', review_transcript='two')
            record = dict(session='first', initial_files={}, events=[], pending={})
            start = dict(hook_event_name='PreToolUse', tool_name='Bash', tool_use_id='same',
                         tool_input=dict(command=command), transcript_path='one', cwd=str(root))
            end = dict(start, hook_event_name='PostToolUse', tool_response={})
            binding = history.check_binding(root, session['request'], command)
            self.assertTrue(history.observation(root, session, start, record, binding))
            self.assertFalse(history.observation(root, other, dict(end, transcript_path='two'), record, binding),
                             'another session completed the pending check')
            self.assertFalse(record['events'])
            self.assertTrue(history.observation(root, session, end, record, binding))
            self.assertEqual(record['events'][0]['session'], 'first')
            self.assertTrue(history.observation(root, other, dict(start, transcript_path='two'), record, binding))
            self.assertFalse(history.observation(root, session, end, record, binding))
            self.assertTrue(history.observation(root, other, dict(end, transcript_path='two'), record, binding))
            self.assertEqual([e['session'] for e in record['events']], ['first', 'second'])

    def test_pending_checks_survive_roundtrips_and_each_completion_order(self):
        from itertools import permutations
        import json
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            command = 'python3 check.py'
            request = f'Run `{command}`.'
            binding = history.check_binding(root, request, command)

            def observe(who, event, code=0):
                nonlocal record
                session = dict(session=who, request=request, review_transcript=who)
                payload = dict(tool_name='Bash', hook_event_name=event, tool_use_id=calls[who],
                               cwd=str(root), tool_input=dict(command=command), transcript_path=who,
                               tool_response=dict(stdout='private-output', exitCode=code))
                # The native observer reloads the ledger for every event and saves accepted updates only.
                copy = json.loads(json.dumps(record, sort_keys=True))
                if history.observation(root, session, payload, copy, binding):
                    record = copy
                    return True
                return False

            for legacy in ('t:02', 'second:t:02', '["second", "t:02"]', '["third","t:02"]',
                           '["second", "t:02"]#', '重启|🙂\nabc', json.dumps(['first', '["second", "t:02"]'])):
                calls = dict(first=legacy, second='t:02', third='t:02')
                for order in permutations(calls):
                    with self.subTest(legacy=legacy, order=order):
                        record = dict(session='first', initial_files={}, events=[],
                                      pending={legacy: dict(binding, started=1, before={})})
                        for who in ('second', 'third'):
                            self.assertFalse(observe(who, 'PostToolUse'))
                            self.assertTrue(observe(who, 'PreToolUse'))
                            self.assertFalse(observe(who, 'PreToolUse'))
                        self.assertFalse(observe('first', 'PreToolUse'))
                        for who in order:
                            self.assertTrue(observe(who, 'PostToolUse', 7 if who == 'second' else 0))
                            self.assertFalse(observe(who, 'PostToolUse'))
                        self.assertFalse(record['pending'])
                        self.assertEqual([(r['session'], r['tool_use_id'], r['outcome']) for r in record['events']],
                                         [(s, calls[s], 'tool-error' if s == 'second' else 'returned') for s in order])
                        self.assertNotIn('private-output', json.dumps(record))

    def test_unique_shifted_lines_survive_a_local_edit_without_disclosing_the_original(self):
        from scripts import goal_review_history as history

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root/'schedule.txt'
            source.write_bytes(b'head\nold formatting\nunchanged row\nduplicate\nduplicate\nfooter\n')
            receipt = history.entry(root, 'Preserve the entries of schedule.txt.')
            source.write_bytes(b'head\nunchanged row\nduplicate\nfooter\r\n')
            header = {}
            history.bind_review_files(root, header, receipt, [source.name])
            self.assertEqual(header['same_lines'], {source.name:[1]})
            self.assertEqual(header.get('shifted_lines'), {source.name:[[3,2]]})
            self.assertNotIn('unchanged row', str(header))
            self.assertNotIn('old formatting', str(receipt))
            source.write_bytes(b'head\nunchanged row\nunchanged row\n')
            header = {}
            history.bind_review_files(root, header, receipt, [source.name])
            self.assertNotIn('shifted_lines', header)
            header = {}
            history.bind_review_files(root, header, dict(initial_files=receipt['initial_files']), [source.name])
            self.assertNotIn('shifted_lines', header)

    def test_comparison_is_bounded_and_cannot_follow_a_symlink_or_moved_file(self):
        spec = importlib.util.spec_from_file_location('review_history', SCRIPT.with_name('goal_review_history.py'))
        history = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(history)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root/'source.txt'
            source.write_bytes(b'fixed\nchanged\n')
            (root/'alias.txt').symlink_to(source)
            (root/'big.txt').write_bytes(b'row\n'*257)
            (root/'binary.bin').write_bytes(b'zero\0byte')
            names = ['alias.txt','source.txt','big.txt','binary.bin']
            self.assertNotIn('initial_lines',history.entry(root,'Read source.txt.'))
            receipt = history.entry(root,'Preserve '+' and '.join(names)+'.')
            self.assertEqual(list(receipt['initial_lines']), ['source.txt'])
            source.write_bytes(b'fixed\nnew data\n')
            header = {}
            history.bind_review_files(root, header, receipt, names)
            self.assertEqual(header.get('same_lines'), {'source.txt':[1]})
            source.write_bytes(b'new data\nfixed\n')
            for record in (receipt, dict(initial_files=receipt['initial_files'])):
                header = {}
                history.bind_review_files(root, header, record, names)
                self.assertNotIn('same_lines', header)


class ReviewSupplement(unittest.TestCase):
    def test_only_current_delivery_tickets_can_supply_coverage(self):
        import json
        state = self.root/'.goal'
        host = state/'evidence/host'
        host.mkdir(parents=True)
        (state/'check_freeze').write_text(quality.ORIGINAL_REVIEW)
        (state/'runner.json').write_text(json.dumps(dict(run='native')))
        receipt = host/'attempt-current.json'
        scope = dict(contract='approved',artifact='current',iteration=1)
        result = dict(coverage=[dict(self.row,artifact=None)],return_sha256='original')
        original = dict(version=1, id='reader', run='native', phase='returned', ready=True, review=scope,
                        review_result=result,receipts=['original'],review_versions={},review_kind='initial')
        def check(row):
            row['review_binding'] = quality.review_binding(row)
            receipt.write_bytes(quality.encode(dict(payload=row,sha256=quality.digest(quality.encode(row)))))
            return quality.coverage_status(self.root,'approved','current',1)['status']
        for updates in (dict(review_purpose='direction'), dict(review_kind='direction'),
                        dict(stale_return='original'), dict(review_result=dict(result,purpose='direction'))):
            with self.subTest(updates=updates):
                self.assertEqual(check(dict(original,**updates)), 'pending')
        self.assertEqual(check(dict(original,review_purpose='delivery')),'passed')
        self.assertEqual(check(dict(original)),'passed')
        with self.assertRaises(quality.QualityError):
            quality.review_report(dict(content=json.dumps(dict(result,purpose='direction',verdict='ALIGNED'))))

    def test_supplement_shape_distinguishes_direct_rows_from_dispositions(self):
        scope = dict(coverage_version=2, request='Apply the policy.')
        items = dict(R1=dict(replace=dict(observation='private judgment')),
                     R2=dict(missing=['criteria']), C1=dict(requirement=scope['request']),
                     A1=dict(ambiguity=1), F1=dict(finding='check the claim'))
        shape = quality.supplement_shape(scope, items)
        self.assertNotIn('private judgment', str(shape))
        for key in ('R1', 'C1'):
            self.assertEqual(set(shape[key]), quality.coverage_fields(scope))
        self.assertEqual(set(shape['R2']), {'criteria'})
        for key in ('A1', 'F1'):
            self.assertEqual(set(shape[key]), {'kind', 'row'})
            self.assertEqual(shape[key]['row'], shape['R1'])
        with self.assertRaisesRegex(quality.QualityError, 'direct coverage row') as rejected:
            quality.apply_supplement(scope, dict(coverage=[{}]), dict(R1=items['R1']),
                                     dict(R1=dict(kind='resolved', row={})))
        self.assertIn('directly under', quality.format_issue(str(rejected.exception)))

    def test_supplement_identifies_a_specification_quote_in_the_request_field(self):
        answer = dict(kind='resolved', row=dict(requirement='Trim ASCII spaces.', verdict='PASS'))
        with self.assertRaisesRegex(quality.QualityError, 'A1.row.requirement must quote'):
            quality.apply_supplement(dict(request='Apply BRIEF.md.'), dict(coverage=[]),
                                     {'A1': dict(ambiguity=1)}, {'A1': answer})

    def test_native_report_with_quoted_tab_preserves_the_observation(self):
        content = '{"coverage":\t[{"observation": "K-490\tRELEASE"}]}'
        self.assertEqual(quality.review_report({'content': content})['coverage'][0]['observation'], 'K-490\tRELEASE')
        for bad in (content[:-1], content.replace('K-490\t', 'K-490\n'),
                    content.replace('K-490\t', 'K-490\t\x00')):
            with self.assertRaises(ValueError):
                quality.review_report({'content': bad})

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.file = self.root/'answer'
        self.file.write_text('confirmed')
        self.scope = dict(coverage=True, coverage_version=2, criteria=['AC-1'],
                          request='Deliver the answer. Confirm its source.',
                          review_phrases=['Confirm its source.'])
        self.row = dict(requirement='Deliver the answer.', artifact='answer', criteria=['AC-1'],
                        observation='Read the delivered answer.', verdict='PASS', counterexample=None)
        incomplete = dict(self.row)
        del incomplete['observation']
        self.report = dict(coverage=[incomplete], discoveries=['The mechanical check omits source attribution.'])
        self.parent = dict(items=quality.supplement_items(self.scope, self.report),
                           cited_versions=quality.cited_versions(self.root, self.report))
        self.source = dict(self.row, requirement='Confirm its source.', verdict='UNVERIFIABLE',
                           observation='No attributable source is available.')

    def test_split_quotes_reopen_the_original_obligation_not_an_isolated_connector(self):
        text = 'Keep labels and preserve order. Deliver the answer.'
        scope = dict(request=text, coverage=True, coverage_version=2, criteria=['AC-1'],
                     obligations=quality.obligations(dict(text=text, source='prompt', sha256='a'*64), text))
        rows = [dict(self.row,requirement='Keep labels'), dict(self.row,requirement='preserve order.'), self.row]
        items = quality.supplement_items(scope, dict(coverage=rows))
        clause = 'Keep labels and preserve order.'
        self.assertEqual(items, {'C1':dict(requirement=clause)})
        with self.assertRaisesRegex(ValueError,'missing original wording'):
            quality.coverage_rows(self.root, scope, rows[:1]+rows[2:])
        full = [dict(self.row, requirement=clause), self.row]
        self.assertFalse(quality.supplement_items(scope, dict(coverage=full)))
        self.assertEqual(len(quality.coverage_rows(self.root, scope, full)), 2)

    def test_partial_coverage_only_reopens_the_exact_missing_clauses(self):
        text = 'Keep “Case”. Verify duplicates. Keep order. Preserve IDs. Review is authorized.'
        scope = dict(self.scope, request=text, review_phrases=[text])
        rows = [dict(self.row, requirement=part) for part in
                ('Keep "Case".', 'Keep order.', 'Preserve IDs.')]
        rows[1].update(verdict='FAIL', counterexample=dict(subject='order', expected='AB', actual='BA'))
        report = dict(coverage=rows)
        items = quality.supplement_items(scope, report)
        self.assertEqual(items, {'C1': dict(requirement='Verify duplicates.'),
                                 'C2': dict(requirement='Review is authorized.')})
        answers = {key: dict(self.row, **question) for key, question in items.items()}
        with self.assertRaisesRegex(ValueError, 'every assigned ID'):
            quality.apply_supplement(scope, report, items, {'C1': answers['C1']})
        merged, _ = quality.apply_supplement(scope, report, items, answers)
        self.assertEqual(merged['coverage'][:3], rows)
        self.assertEqual(merged['coverage'][1]['verdict'], 'FAIL')
        self.assertFalse(quality.supplement_items(scope, merged))
        self.assertEqual(quality.supplement_items(scope, dict(coverage=[rows[1]]))['C1']['requirement'],
                         'Keep “Case”. Verify duplicates.')

    def test_replacement_that_could_change_the_verdict_cannot_strand_a_source_question(self):
        gap = dict(id='opening',source='source',quote='open at ten')
        rejected = dict(self.source,unexpected='malformed field')
        original = dict(coverage=[rejected],ambiguities=[gap])
        items = quality.supplement_items(self.scope,original)
        self.assertEqual(set(items),{'R1','A1'})
        fixed = dict(self.source,verdict='PASS',observation='The original text supports both readings.')
        merged, _ = quality.apply_supplement(self.scope,original,items,dict(R1=fixed,A1=dict(kind='resolved',row=fixed)))
        self.assertEqual(merged['ambiguities'],[])
        self.assertEqual(original['ambiguities'],[gap])
        self.assertFalse(quality.supplement_items(self.scope,dict(coverage=[self.source],ambiguities=[gap])))

    def test_supplement_questions_keep_only_reviewable_claims_and_format_fields(self):
        marker = 'CONTROLLER_SAYS_PASS_714'
        row = dict(self.row, verdict=marker, observation=marker, counterexample=marker)
        items = {'R1':dict(replace=row, reason=marker, as_written=dict(claim='confirmed',suggestion=marker)),
                 'R2':dict(row=row,missing=['observation']),
                 'A1':dict(ambiguity=1,finding=dict(source='source',quote='facts',readings=[marker])),
                 'findings-1':dict(finding=dict(claim='unsupported date',vote=marker))}
        view = quality.public_questions(self.scope,items,{'answer','source'})
        self.assertNotIn(marker,str(view))
        self.assertEqual(view['A1'],dict(source='source',quote='facts'))
        self.assertEqual(view['R2']['missing'],['observation'])
        self.assertEqual(view['R1']['as_written'],dict(claim='confirmed'))
        self.assertEqual(view['findings-1']['claim_to_verify'],'unsupported date')
        self.assertNotIn(marker,quality.format_issue('project-relative '+marker))

    def test_permission_needs_a_citation_and_does_not_discharge_a_required_step(self):
        permission = 'Automatic approval is authorized.'
        required = 'Confirm its source.'
        scope = dict(self.scope, request=permission+' '+required, review_phrases=[permission, required])
        contract = self.root/'.goal/goal.md'
        contract.parent.mkdir()
        contract.write_text('Approved under the original request.')
        row = dict(self.row, requirement=permission, artifact=None,
                   observation='The contract records approval within the granted scope.')
        with self.assertRaisesRegex(quality.QualityError, 'PASS needs a reviewed file'):
            quality.coverage_rows(self.root, scope, [row, self.source])
        row['artifact'] = '.goal/goal.md'
        with self.assertRaisesRegex(quality.QualityError, 'missing original wording'):
            quality.coverage_rows(self.root, scope, [row])
        observed = quality.coverage_rows(self.root, scope, [row, self.source])
        self.assertEqual([item['verdict'] for item in observed], ['PASS', 'UNVERIFIABLE'])

    def test_ordinary_pass_without_a_file_can_be_withdrawn_only_on_the_assigned_clause(self):
        scope = dict(self.scope, process_basis='bound')
        missing = dict(self.row)
        del missing['artifact']
        for row in [missing, dict(self.row, artifact=None), dict(self.row, artifact='')]:
            report = dict(coverage=[row, self.source])
            parent = dict(items=quality.supplement_items(scope, report, root=self.root),
                          cited_versions=quality.cited_versions(self.root, report))
            items = quality.supplement_questions(self.root, scope, report, parent)
            self.assertEqual(set(items), {'R1'})
            public = quality.public_questions(scope, items, {})
            self.assertEqual(public, {'R1':dict(requirement=self.row['requirement'], criteria=['AC-1'], replace=True)})
            with self.assertRaisesRegex(quality.QualityError, 'assigned original wording'):
                quality.apply_supplement(scope, report, items, {'R1': self.source})
            for verdict in ('PASS', 'UNVERIFIABLE', 'FAIL'):
                fixed = dict(self.row, verdict=verdict)
                if verdict=='UNVERIFIABLE':
                    fixed.update(artifact=None, observation='The file cannot establish this claim.')
                if verdict=='FAIL':
                    fixed.update(counterexample=dict(subject='answer', expected='yes', actual='no'))
                merged, _ = quality.apply_supplement(scope, report, items, {'R1': fixed})
                self.assertEqual(merged['coverage'], [fixed, self.source])
                observed = quality.coverage_rows(self.root, scope, merged['coverage'])
                self.assertEqual(observed[0]['verdict'], verdict)

    def test_only_the_positive_citation_that_close_would_invalidate_needs_replacement(self):
        for name in quality.CLOSE_VIEWS:
            path = self.root/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('before close')
            row = dict(self.source, verdict='PASS', artifact=name)
            original = dict(coverage=[self.row, row])
            parent = dict(items={}, cited_versions=quality.cited_versions(self.root, original))
            with self.assertRaisesRegex(quality.QualityError, 'changes during close'):
                quality.coverage_rows(self.root, self.scope, original['coverage'])
            items = quality.supplement_questions(self.root, self.scope, original, parent)
            self.assertEqual(list(items), ['R2'])
            corrected = dict(row, artifact='answer')
            merged, _ = quality.apply_supplement(self.scope, original, items, dict(R2=corrected))
            rows = quality.coverage_rows(self.root, self.scope, merged['coverage'])
            self.assertEqual([r['artifact'] for r in rows], ['answer', 'answer'])
            unresolved = dict(row, verdict='UNVERIFIABLE')
            self.assertEqual(quality.coverage_rows(self.root, self.scope, [self.row, unresolved])[1]['verdict'],
                             'UNVERIFIABLE')

    def test_preserve_native_verdict_and_fill_exact_missing_clause(self):
        questions = quality.supplement_questions(self.root, self.scope, self.report, self.parent)
        self.assertEqual(set(questions), {'R1','C1','discoveries-1'})
        answers = {'R1': {'observation': self.row['observation']}, 'C1': self.source,
                   'discoveries-1': dict(kind='unverified/UNVERIFIABLE', row=self.source)}
        combined, dispositions = quality.apply_supplement(self.scope, self.report, questions, answers)
        rows = quality.coverage_rows(self.root, self.scope, combined['coverage'])
        self.assertEqual([r['verdict'] for r in rows], ['PASS','UNVERIFIABLE','UNVERIFIABLE'])
        self.assertEqual(dispositions[0]['kind'], 'unverified')
        self.assertNotIn('observation', self.report['coverage'][0])
        for invalid in (dict(kind='checker-gap/FAIL', row=self.row), dict(kind='checker-gap', row=self.source),
                        dict(kind='defect/FAIL', row=dict(self.row, verdict='FAIL', counterexample=None))):
            with self.assertRaises(quality.QualityError):
                quality.apply_supplement(self.scope, self.report, questions, dict(answers, **{'discoveries-1': invalid}))

    def test_only_a_signed_pass_can_omit_the_nullable_counterexample(self):
        scope = dict(self.scope, review_phrases=[])
        for verdict in ('PASS', 'FAIL', 'UNVERIFIABLE'):
            row = dict(self.row, verdict=verdict)
            del row['counterexample']
            items = quality.supplement_items(scope, dict(coverage=[row]), root=self.root)
            if verdict == 'PASS':
                self.assertEqual(items, {})
                observed, = quality.coverage_rows(self.root, scope, [row])
                self.assertIsNone(observed['counterexample'])
            else:
                self.assertEqual(items['R1']['missing'], ['counterexample'])
                with self.assertRaises(quality.QualityError):
                    quality.coverage_rows(self.root, scope, [row])

    def test_changed_citation_requires_a_new_full_observation(self):
        self.file.write_text('revised')
        questions = quality.supplement_questions(self.root, self.scope, self.report, self.parent)
        self.assertIn('replace', questions['R1'])
        self.assertNotIn('missing', questions['R1'])
        self.file.unlink()
        self.assertIn('replace', quality.supplement_questions(self.root, self.scope, self.report, self.parent)['R1'])

    def test_material_reinterpretation_needs_a_bound_answer(self):
        literal = 'all routes are step-free'
        self.file.write_text('Access guide: all routes\nare step-free. The west entrance has stairs.')
        scope = dict(self.scope, review_phrases=[])
        row = dict(self.row, observation="The phrase 'all routes are step-free' (guide:1) is only defensible as "
                                         "'the east route is step-free'. The west entrance has stairs.")
        original = dict(coverage=[row])
        items = quality.supplement_items(scope, original, root=self.root)
        self.assertEqual(items['R1']['as_written']['claim'], literal)
        with self.assertRaises(quality.QualityError):
            quality.coverage_rows(self.root, scope, [row])
        defect = dict(row, verdict='FAIL', counterexample=dict(subject='west route', expected='step-free', actual='stairs'))
        for bad in (row, dict(row, observation='The east entrance works.'),
                    dict(defect, artifact='elsewhere'), dict(defect, counterexample=None)):
            with self.subTest(bad=bad), self.assertRaises(quality.QualityError):
                quality.apply_supplement(scope, original, items, {'R1': bad})
        merged, _ = quality.apply_supplement(scope, original, items, {'R1': defect})
        self.assertEqual(quality.coverage_rows(self.root, scope, merged['coverage'])[0]['verdict'], 'FAIL')
        self.file.write_text('East building (two routes, both ramps): all routes are step-free.')
        items = quality.supplement_items(scope, original, root=self.root)
        supported = dict(row, observation="The heading 'east building' scopes 'all routes are step-free' to its two ramps.")
        merged, _ = quality.apply_supplement(scope, original, items, {'R1': supported})
        self.assertEqual(quality.coverage_rows(self.root, scope, merged['coverage'])[0]['verdict'], 'PASS')
        for clean in (supported, dict(row, observation="The checker has a caveat. Both ramps are verified directly."),
                      dict(row, observation=row['observation'].replace(literal, 'a claim absent from this guide'))):
            self.assertEqual(quality.supplement_items(scope, dict(coverage=[clean]), root=self.root), {})
