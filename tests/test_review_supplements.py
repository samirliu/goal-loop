import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1]/'scripts/goal_quality.py'
spec = importlib.util.spec_from_file_location('quality_supplement', SCRIPT)
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class PreservationEvidence(unittest.TestCase):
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
