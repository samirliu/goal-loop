#!/usr/bin/env python3
"""Bind original requests, calibration anchors and actual visual evidence.

This checks declared coverage and evidence integrity, not image semantics.
The cold reviewer still has to judge fidelity against the original request.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

sys.dont_write_bytecode = True
VISUAL = re.compile(r'(?:逼真|写实|栩栩如生|美观|精美).{0,24}(?:场景|模型|建筑|教堂|网页|画面|效果)|'
                    r'(?:场景|模型|建筑|网页|画面).{0,16}(?:逼真|写实|美观|精美)|'
                    r'(?:构建|创建|制作|交付)[^\n]{0,120}3\s*d\s*场景|'
                    r'photo[- ]?real(?:istic|ism)?\s+(?:3d|reconstruction|render|scene|model|building)|'
                    r'visually (?:faithful|accurate|polished)|'
                    r'(?:realistic|faithful) (?:3d|reconstruction|render|scene)', re.I)
DECLARATION = re.compile(r'quality: visual (AC-[0-9]+) views=([^\s|]+)')
VIEW = re.compile(r'[\w.-]{1,64}')
SHA = re.compile(r'[0-9a-f]{64}')
ORIGINAL_REVIEW = 'original-review=1'
# A positive citation must still identify the same bytes after the close
# transaction. These controller views are rewritten by that very transaction.
CLOSE_VIEWS = ('.goal/state.rec', '.goal/loop-log.md', '.goal/scores.rec',
               '.goal/evidence/adversarial.rec', '.goal/evidence/faults.rec')
QUOTES = str.maketrans('‘’“”', "''\"\"")


class QualityError(ValueError):
    pass


def require(value, message):
    if not value:
        raise QualityError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(root, name):
    require(isinstance(name, str) and name and not Path(name).is_absolute()
            and not any(p in ('', '.', '..') for p in name.split('/')) and '\\' not in name,
            'quality-evidence-path: use a project-relative file')
    path = root
    for part in name.split('/'):
        path = path/part
        require(not path.is_symlink(), 'quality-evidence-path: symlink refused')
    require(stat.S_ISREG(path.stat().st_mode), 'quality-evidence-path: regular file required')
    return path.read_bytes()


def calibration_anchor(root, name, label):
    try:
        return dict(path=name, sha256=digest(read_file(root, name)))
    except (OSError, QualityError) as exc:
        raise QualityError('calibration-broken:'+label+' '+str(exc)) from exc


def requests(root):
    """Use original host-observed text when available; never invent missing text."""
    folder = root/'.goal/evidence/host'
    require(not folder.is_symlink(), 'quality-request: symlink host directory')
    runner = root/'.goal/runner.json'
    origin = (json.loads(runner.read_bytes()).get('origin') or {}) if runner.exists() else {}
    rows, seen = [], set()
    for path in [*sorted(folder.glob('prompt-*.json')), *sorted(folder.glob('session-*.json'))]:
        envelope = json.loads(read_file(root, path.relative_to(root).as_posix()))
        require(set(envelope) == {'payload', 'sha256'} and digest(encode(envelope['payload'])) == envelope['sha256'],
                'quality-request: corrupt host receipt')
        row = envelope['payload']
        session = row.get('origin', {}).get('session', row.get('session'))
        backend = row.get('origin', {}).get('backend', row.get('backend'))
        if (row.get('project') != str(root) or (origin.get('session') and session != origin['session'])
                or (origin.get('backend') and backend != origin['backend'])):
            continue
        text = row.get('request')
        if text is not None:
            require(isinstance(text, str) and text.strip(), 'quality-request: invalid original request')
            identity = digest(text.encode())
            if identity not in seen:
                rows.append(dict(source=path.relative_to(root).as_posix(), text=text, sha256=identity))
                seen.add(identity)
    return rows


def evaluation(acceptance, tracked, feedback, bound, outstanding):
    """Describe evidence per obligation. Only the original Gate can authorize delivery."""
    latest = feedback or {}
    if latest.get('source') == 'review':
        latest = latest.get('mechanical') or {}
    current = latest.get('artifact_current') and latest.get('open_checks') is not None
    review = {item['criterion'].split()[1]: item['status'] for item in outstanding}
    result = dict(passed=[], failed=[], unknown=[], channels={},
                  failing_cases=latest.get('failing_cases', {}) if current else {},
                  regressed=latest.get('regressed_checks', []) if current else [])
    for line in acceptance:
        key = line.split()[1]
        status = 'unknown'
        if key in tracked:
            channel = 'check'
            if current:
                status = 'failed' if key in latest['open_checks'] else 'passed'
        elif re.search(r'\bexternal:', re.sub(r'`[^`]*`', '', line)):
            channel = 'external'
        else:
            channel = 'review'
            if key in bound:
                status = 'passed'
            elif review.get(key) == 'failed':
                status = 'failed'
        result['channels'][key] = channel
        result[status].append(key)
    return result


def brief_sections(text):
    return re.findall(r'^## (?:Objective|Request|Goal)\s*\n([\s\S]*?)(?=^## |\Z)', text, re.M)


def inspect(project):
    root = Path(project).resolve(strict=True)
    goal = root/'.goal/goal.md'
    text = goal.read_text().replace('\r', '') if goal.exists() else ''
    # Only the brief, not commands, comments, calibration descriptions or
    # mentions in the rest of the contract, supplies automatic intent hints.
    clean = re.sub(r'<!--[\s\S]*?-->', '', text)
    objectives = brief_sections(clean)
    original = requests(root)
    signals = [dict(source='.goal/goal.md#Objective', text=VISUAL.search(part)[0]) for part in objectives if VISUAL.search(part)]
    signals += [dict(source=row['source'], text=VISUAL.search(row['text'])[0]) for row in original if VISUAL.search(row['text'])]
    lines = re.findall(r'^quality:.*$', clean, re.M)
    result = dict(required=bool(signals or lines), signals=signals, original_requests=original, declaration=None)
    if lines:
        require(len(lines) == 1, 'quality-contract: declare one visual quality AC')
        match = DECLARATION.fullmatch(lines[0])
        require(match is not None, 'quality-contract: use quality: visual AC-N views=view1,view2')
        views = match[2].split(',')
        require(views and len(set(views)) == len(views) and all(VIEW.fullmatch(v) for v in views),
                'quality-contract: unique named views required')
        result['declaration'] = dict(ac=match[1], views=views)
    return result, text


def contract(project):
    root = Path(project).resolve(strict=True)
    info, text = inspect(root)
    if not info['required']:
        return info, b''
    spec = info['declaration']
    require(spec is not None, 'quality-contract-required: visual intent needs quality: visual AC-N views=... and a calibrated judged AC')
    rows = re.findall(r'^- '+re.escape(spec['ac'])+r'\s*\|.*$', text, re.M)
    require(len(rows) == 1, 'quality-contract: quality AC must exist exactly once')
    row = re.sub(r'`[^`]*`', '', rows[0])
    require(re.search(r'\bexpected:\s*judged\s*$', row), 'quality-contract: quality AC must be judged, not a proxy exit code')
    anchors = {}
    for kind in ('good', 'bad'):
        match = re.search(r'\bcalib:[^|]*\b'+kind+r'\s*=\s*([^ |]+)', row)
        require(match is not None, 'quality-contract: quality AC needs good and bad calibration anchors')
        anchors[kind] = calibration_anchor(root, match[1], spec['ac']+'/'+kind)
    require(anchors['good']['sha256'] != anchors['bad']['sha256'], 'quality-contract: good and bad anchors have identical bytes')
    # Approval changes at stamp; the original objective, declaration and
    # host-observed request must not change the qualification after stamp.
    clean = re.sub(r'<!--[\s\S]*?-->', '', text)
    objectives = brief_sections(clean)
    frozen = dict(declaration=spec, objectives=objectives, original_requests=info['original_requests'], anchors=anchors)
    return info, encode(frozen)


def coverage_required(root):
    freeze = root/'.goal/check_freeze'
    return freeze.is_file() and ORIGINAL_REVIEW in freeze.read_text().strip().split(';')


def native_review_supported(origin, info, text):
    return (origin.get('backend') in ('claude', 'codex')
            and (origin.get('kind') == 'prompt' or info.get('declaration'))
            and not re.search(r'^(?:exit: *forge|objective: *(?:maximize|minimize)\b)', text, re.M))


def uncovered_phrases(request, excerpts, *, fold_quotes=False):
    """Return the original wording outside the explicitly covered spans."""
    covered = [False] * len(request)
    # QUOTES is a one-for-one translation. Match normalized quotations but
    # ask the reader for the exact characters in the original request.
    source = request.translate(QUOTES) if fold_quotes else request
    for excerpt in excerpts:
        if fold_quotes:
            excerpt = excerpt.translate(QUOTES)
        for match in re.finditer(re.escape(excerpt), source):
            covered[match.start():match.end()] = [True] * len(excerpt)
    pieces = ''.join('\0' if marked else char for char, marked in zip(request, covered)).split('\0')
    return [part.strip() for part in pieces if any(char.isalnum() for char in part)]


def obligations(original, instruction):
    """Index verbatim spans, not a planner's interpretation of the request.

    Boundaries only make omissions addressable. A reviewer can cover multiple
    spans together, or cite several observations for one span.
    """
    text = original['text']
    result = []
    require(text.endswith(instruction), 'review-coverage: expected original instruction')
    start = len(text) - len(instruction)
    for boundary in re.compile(r'(?<=[.!?;])\s+|(?<=[。！？；])|\n+|\Z').finditer(text, start):
        quote = text[start:boundary.start()].strip()
        if quote:
            offset = text.index(quote, start)
            result.append(dict(ref=f"request:{original['sha256']}:{offset}:{offset+len(quote)}",
                               source=original['source'], start=offset, end=offset+len(quote)))
        start = boundary.end()
    return result


def obligation_spans(scope, excerpts):
    """Resolve a quotation to a single occurrence. Repeated text needs distinct coverage."""
    request = scope['request'].translate(QUOTES)
    occurrences = {}
    for quote in excerpts:
        text = quote.strip().translate(QUOTES)
        if text not in request:
            text = re.sub(r'\s+\([^()\n]+\)$', '', text)
        offset = request.find(text, occurrences.get(text, 0)) if text else -1
        if offset < 0:
            offset = request.find(text) if text else -1
        if offset >= 0:
            occurrences[text] = offset + len(text)
        yield offset, offset+len(text)


def obligation_gaps(scope, excerpts):
    spans = [(start, end) for start, end in obligation_spans(scope, excerpts) if start >= 0]
    for index, item in enumerate(scope['obligations'], 1):
        start, end = item['start'], item['end']
        for left, right in sorted(spans):
            if right <= start or left >= end:
                continue
            gap = scope['request'][start:left].strip()
            if any(c.isalnum() for c in gap):
                yield index, item['ref'], gap
            start = max(start, right)
        gap = scope['request'][start:end].strip()
        if any(c.isalnum() for c in gap):
            yield index, item['ref'], gap


def coverage_at_stamp(root, info, text):
    runner = root/'.goal/runner.json'
    if not info['original_requests'] or not runner.is_file():
        return False
    desktop = root/'.goal/evidence/host/desktop-delivery.json'
    if desktop.exists():
        record = json.loads(read_file(root, desktop.relative_to(root).as_posix()))['payload']
        return bool(record.get('review_phrases'))
    origin = json.loads(runner.read_bytes()).get('origin') or {}
    if info['required'] or not native_review_supported(origin, info, text):
        return False
    for item in info['original_requests']:
        source = item['source']
        if Path(source).name.startswith('prompt-'):
            prompt = json.loads(read_file(root, source))['payload']
            if prompt.get('origin') == origin and (prompt.get('native_transcript') or
                                                    origin['backend'] == 'codex' and prompt.get('codex_turn')):
                return True
    return False


def review_report(receipt):
    content = receipt.get('content')
    if isinstance(content, list):
        parts = [item['text'] for item in content if isinstance(item, dict)
                 and item.get('type') == 'text' and isinstance(item.get('text'), str)]
        # Claude places native identity and accounting in a separate text block.
        agent = receipt.get('agentId')
        if parts and isinstance(agent, str) and parts[-1].startswith('agentId: '+agent+' ('):
            parts.pop()
        content = '\n'.join(parts)
    require(isinstance(content, str) and len(content) <= 65536, 'review-report: expected a short JSON report')
    blocks = re.findall(r'^```(?:json)?[ \t]*\n([\s\S]*?)^```[ \t]*$', content, re.M | re.I)
    document = blocks[0] if len(blocks) == 1 else content
    try:
        value = json.loads(document)
    except json.JSONDecodeError as exc:
        if document[exc.pos:exc.pos+1] != '\t' or not exc.msg.startswith('Invalid control character'):
            raise
        # Reviewers sometimes quote a TSV cell with literal tabs inside a JSON string.
        # Escape only those tabs. Keep the original signed return and all schema checks.
        quoted = re.sub(r'"(?:[^"\\]|\\.)*"', lambda m: m[0].replace('\t', r'\t'), document)
        value = json.loads(quoted)
    require(isinstance(value, dict), 'review-report: expected a JSON object')
    require(value.get('purpose','delivery') == 'delivery' and value.get('verdict') not in
            ('ALIGNED','REALIGN','REPLAN','INSUFFICIENT_EVIDENCE'),
            'review-report: a direction observation cannot settle a delivery')
    return value


def coverage_fields(scope):
    fields = {'requirement', 'criteria', 'verdict', 'artifact', 'observation'}
    if scope.get('coverage_version') == 2:
        fields.add('counterexample')
    return fields


def needs_citations(request):
    return bool(re.search(r'\b(?:cite|citing|citations?|references?)\b|引用|出处|引注|标注来源', request, re.I))


def source_challenges(root, request, deliverables, originals):
    """Focus the existing cold review on decision claims. Selection never decides truth."""
    if not (needs_citations(request) or
            re.search(r'\b(?:sources?|according to|based on)\b|据原文|依据|根据', request, re.I)):
        return
    def small_text(name):
        path = root/name
        return (path.suffix.lower() in ('.md', '.txt', '.rst') and not Path(name).is_absolute()
                and all(not part.startswith('.') for part in Path(name).parts)
                and path.resolve() == path and path.is_file() and path.stat().st_size <= 65536)
    sources = {name: sha for name, sha in originals.items()
               if name not in deliverables and isinstance(sha, str) and SHA.fullmatch(sha) and small_text(name)
               and digest(read_file(root, name)) == sha}
    if not sources or len(sources) > 8:
        return
    questions = []
    for name in sorted(deliverables):
        if not small_text(name):
            continue
        text = read_file(root, name).decode('utf-8', errors='replace')
        for phrase in re.split(r'(?<=[.?!。！？])\s+|\n\s*\n|(?<=[。！？])', text.replace('**', '')):
            phrase = ' '.join(phrase.split())
            absolute = re.search(r'\b(?:nobody|everyone|always|never|no one|no longer|cannot|need not|no .{1,48} (?:required|needed|may|can|must))\b|任何人|无人|无需|不得|一律', phrase, re.I)
            obligation = re.search(r'\b(?:must|may|need(?:s)?|require[sd]?|approved|authorized|prohibited)\b|批准|必须|需要|可以|允许|禁止', phrase, re.I)
            if absolute or obligation or re.search(r'\b(?:the only|only if|only when)\b|唯一|只有', phrase, re.I):
                questions.append((0 if absolute else 1 if obligation else 2, dict(artifact=name, text=phrase[:480])))
    if questions:
        top = sorted(questions, key=lambda row: row[0])[:3]
        return dict(sources=sources, claims={f'S{i}': claim for i, (_, claim) in enumerate(top, 1)})


def confirm_support(root, scope, report):
    """Verify literal provenance only. An unsupported assertion is still a reviewer decision."""
    challenge = scope.get('support')
    if not challenge or any(r.get('verdict') != 'PASS' or r.get('counterexample') for r in report['coverage']):
        return
    support = report.get('support')
    require(isinstance(support, dict) and support.keys() == challenge['claims'].keys(),
            'review-support: missing original passages for decision claims')
    for key, pair in support.items():
        require(isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) and v.strip() for v in pair)
                and pair[0] in challenge['sources'], 'review-support: cite an assigned source and literal passage')
        raw = read_file(root, pair[0])
        require(digest(raw) == challenge['sources'][pair[0]] and
                ' '.join(pair[1].split()) in ' '.join(raw.decode('utf-8').split()),
                'review-support: stale or absent original passage for '+key)
    return support


def coverage_row(scope, row):
    """A signed PASS can omit the nullable counterexample; preserve every supplied finding."""
    if (scope.get('coverage_version') == 2 and isinstance(row, dict)
            and row.get('verdict') == 'PASS' and 'counterexample' not in row):
        return dict(row, counterexample=None)
    return row


def qualified_reading(row):
    """Find an explicit substitution the reviewer used to justify a passing row."""
    observation = row.get('observation')
    if row.get('verdict') != 'PASS' or row.get('counterexample') is not None or not isinstance(observation, str):
        return None
    text = ' '.join(observation.translate(QUOTES).split())
    # Require two quoted readings joined by the reviewer's restrictive assertion.
    # A caveat, hedge, or stylistic suggestion by itself is not a finding.
    match = re.search(
        r"""(?P<q>['"`])(?P<claim>[^'"`]{1,512})(?P=q)\s*(?:\([^()]{1,160}\)\s*)?"""
        r"""(?:is (?:only (?:defensible|correct|supported|true) (?:as|if (?:read|interpreted) as))|"""
        r"""只有(?:理解|解读|解释)为|仅在(?:理解|解读|解释)为)\s*(?P<r>['"`])(?P<reading>[^'"`]{1,512})(?P=r)""",
        text, re.I)
    if match and match['claim'].strip() != match['reading'].strip():
        return dict(claim=match['claim'], reading=match['reading'])
    return None


def cited_qualification(root, row):
    reading = qualified_reading(row)
    if reading:
        try:
            source = read_file(root, row['artifact']).decode('utf-8').translate(QUOTES)
        except (OSError, QualityError, UnicodeDecodeError):
            return None
        if reading['claim'] in ' '.join(source.split()):
            return reading
    return None


def supplement_items(scope, report, *, root=None):
    """Identify incomplete coverage and ancillary observations in the original signed return."""
    rows = report.get('coverage')
    if not scope.get('coverage') or not isinstance(rows, list):
        return {}
    items = {}
    fields = coverage_fields(scope)
    for index, row in enumerate(rows):
        row = coverage_row(scope, row)
        if isinstance(row, dict) and set(row) < fields:
            items[f'R{index+1}'] = dict(row=row, missing=sorted(fields-set(row)))
        elif not isinstance(row, dict) or set(row) != fields:
            items[f'R{index+1}'] = dict(replace=row)
        if (root is not None and scope.get('coverage_version') == 2 and isinstance(row, dict)
                and isinstance(row.get('artifact'), str) and row.get('requirement')
                and (reading := cited_qualification(root, row))):
            items[f'R{index+1}'] = dict(replace=row, as_written=reading)
    # Keep the accepted rows. A missing clause cannot be repaired by supplying
    # a counterexample field on a different, already quoted obligation.
    excerpts = [row['requirement'].strip() for row in rows
                if isinstance(row, dict) and isinstance(row.get('requirement'), str)]
    if 'obligations' in scope:
        # Several gaps between quotations can belong to a single obligation.
        # A fragment (even a conjunction) is not a meaningful review assignment.
        for index, _, _ in obligation_gaps(scope, excerpts):
            passage = scope['obligations'][index-1]
            items[f'C{index}'] = dict(requirement=scope['request'][passage['start']:passage['end']])
    phrases = scope.get('review_phrases', [])
    extra = len(phrases)
    for index, phrase in enumerate(phrases, 1):
        if any(phrase.translate(QUOTES) in excerpt.translate(QUOTES) for excerpt in excerpts):
            continue
        for position, missing in enumerate(uncovered_phrases(phrase, excerpts, fold_quotes=True)):
            # A fragment may have several holes. Preserve the original C IDs
            # and allocate additional ones after all the reserved positions.
            if position:
                extra += 1
            items[f'C{extra if position else index}'] = dict(requirement=missing)
    for section in ('findings', 'discoveries'):
        notes = report.get(section, [])
        require(isinstance(notes, list), 'review-report: invalid '+section)
        for index, note in enumerate(notes, 1):
            items[f'{section}-{index}'] = dict(finding=note)
    return include_source_questions(scope,report,items)


def include_source_questions(scope,report,items):
    # A replacement can turn an invalid UNVERIFIABLE row into a supported
    # statement. Ask about the surviving ambiguity on the same ticket. Never
    # re-open an intact negative verdict to obtain a more favorable answer.
    rows = report['coverage']
    if scope.get('review_phrases') and rows and all(
            ('replace' in items.get(f'R{i}',{}) or 'verdict' in items.get(f'R{i}',{}).get('missing',())
             or isinstance(row,dict) and row.get('verdict')=='PASS' and row.get('counterexample') is None)
            for i,row in enumerate(rows,1)):
        gaps = report.get('ambiguities', [])
        require(isinstance(gaps, list) and all(isinstance(gap, dict) for gap in gaps),
                'review-result: invalid reported ambiguities')
        for index, gap in enumerate(gaps, 1):
            items[f'A{index}'] = dict(finding=gap, ambiguity=index)
    return items


def cited_versions(root, report):
    versions = {}
    for row in report.get('coverage', []):
        name = row.get('artifact') if isinstance(row, dict) else None
        if isinstance(name, str) and name not in versions:
            try:
                versions[name] = digest(read_file(root, name))
            except (OSError, QualityError):
                versions[name] = None
    return versions


def uncited_pass(row):
    """A signed positive claim with no file, distinct from a changed citation or an adverse finding."""
    return (isinstance(row, dict) and row.get('verdict') == 'PASS' and row.get('counterexample') is None
            and (not isinstance(row.get('artifact'), str) or not row['artifact'].strip()))


def missing_pass_file(questions):
    """Detect the same omission in a partial row and in a full replacement."""
    return any(key.startswith('R') and uncited_pass(item.get('row', item.get('replace')))
               for key, item in questions.items())


def supplement_questions(root, scope, original, parent, *, codex_hooks=False):
    items = dict(parent['items'])
    current = cited_versions(root, original)
    ordinary = 'process_basis' in scope or codex_hooks
    for index, row in enumerate(original['coverage'], 1):
        if not isinstance(row, dict):
            continue
        name = row.get('artifact')
        clause = row.get('requirement')
        if (ordinary and scope.get('coverage_version') == 2 and uncited_pass(row)
                and isinstance(clause, str) and clause.strip() and clause in scope['request']):
            # Filling just the path would force the reader to endorse the
            # previous PASS. Reopen its exact clause, preserving every other row.
            items[f'R{index}'] = dict(replace=row, requirement=clause)
            continue
        if isinstance(name, str) and (not current.get(name) or current[name] != parent.get('cited_versions', {}).get(name)):
            key = f'R{index}'
            if 'as_written' not in items.get(key, {}):
                items[key] = dict(replace=row)
            items[key] = dict(items[key], reason='Reinspect the changed or unavailable evidence.')
        elif set(coverage_row(scope, row)) >= coverage_fields(scope):
            try:
                coverage_rows(root, scope, [row], complete=False)
            except (QualityError, OSError) as exc:
                items[f'R{index}'] = dict(replace=row, reason=str(exc))
    return include_source_questions(scope,original,items)


def delivery_review(row):
    """Legacy delivery readers had no purpose field. Never borrow a different reader's result."""
    return (not row.get('stale_return') and row.get('review_purpose','delivery') == 'delivery'
            and row.get('review_kind','initial') in ('initial','revision','supplement','format-retry')
            and all((part or {}).get('purpose','delivery') == 'delivery'
                    for part in (row,row.get('review'),row.get('review_result'))))


def review_binding(row):
    fields = ('id','run','project','session','backend','codex_hooks','review','review_kind','review_index','review_purpose',
              'review_versions','review_revision','review_history','file_scope','staged_checks','supplement',
              'supplement_questions','supplement_feedback','format_feedback','revision_questions',
              'execution_route','effect_id','review_auto')
    return digest(encode({k:row[k] for k in fields if k in row}))


def public_questions(scope, items, files):
    """Project the private merge instructions onto the questions a cold reader can answer."""
    public = {}
    for key, item in items.items():
        question = {}
        raw = item.get('row', item.get('replace', item.get('finding',item)))
        if isinstance(raw, dict):
            requirement = raw.get('requirement')
            if isinstance(requirement,str) and requirement and requirement in scope['request']:
                question['requirement'] = requirement
            for field in ('artifact','source'):
                if isinstance(raw.get(field),str) and raw[field] in files:
                    question[field] = raw[field]
            if isinstance(raw.get('criteria'),list):
                question['criteria'] = [c for c in raw['criteria'] if c in scope.get('criteria',())]
            if 'ambiguity' in item and question.get('source') and isinstance(raw.get('quote'),str):
                question['quote'] = raw['quote']
        if 'missing' in item:
            question['missing'] = item['missing']
        if 'replace' in item:
            question['replace'] = True
        if reading := item.get('as_written'):
            question['as_written'] = {'claim':reading['claim']}
        if 'finding' in item and 'ambiguity' not in item:
            # A disputed factual claim can be the subject of the question. Never
            # pass a structured verdict, remediation advice or vote alongside it.
            claim = raw.get('claim') if isinstance(raw,dict) else raw
            if isinstance(claim,str):
                question['claim_to_verify'] = claim
            elif not question:
                question['check'] = 'Independently inspect the original obligations for missing evidence.'
        public[key] = question
    return public


def supplement_shape(scope, items):
    """Describe only assigned fields. Never seed answers from a previous review."""
    fields = dict.fromkeys(sorted(coverage_fields(scope)), '<fill>')
    answers = {}
    for key, item in items.items():
        if 'missing' in item:
            answers[key] = dict.fromkeys(item['missing'], '<fill>')
        elif 'replace' in item or 'requirement' in item:
            answers[key] = fields
        else:
            answers[key] = dict(kind='<fill>', row=fields)
    return answers


def format_issue(error):
    """Never echo validator input (which can contain a prior answer)."""
    for token, instruction in (
            ('direct coverage row', 'put coverage fields directly under the assigned ID, without kind or row'),
            ('project-relative', 'artifact must name one project-relative file'),
            ('original user request', 'requirement must quote the original user request exactly'),
            ('assigned ID', 'answer every assigned ID exactly once'),
            ('missing fields', 'fill only the assigned missing fields'),
            ('counterexample', 'check the required counterexample field'),
            ('criteria', 'use only assigned AC IDs in criteria'),
            ('observation', 'check the required observation field')):
        if token in error:
            return instruction
    return 'Check the JSON shape, assigned fields, evidence references and literal quotes.'


def review_format_key(attempt):
    """Compare reviews of the same material and the same assigned questions."""
    scope = attempt['review']
    parent = attempt.get('supplement') or {}
    return digest(encode([attempt['run'], scope['contract'], scope['artifact'],
                          scope.get('process_basis'), scope.get('plan_files'), scope.get('judgments'), attempt.get('review_versions'),
                          parent.get('ticket'), attempt.get('supplement_questions')]))


def review_format_gap(rejected, outstanding):
    groups = {}
    for attempt in rejected:
        parent = (attempt.get('supplement') or {}).get('ticket')
        unresolved = parent in outstanding if outstanding else parent is None
        if unresolved:
            groups.setdefault(review_format_key(attempt), []).append(attempt)
    for group in groups.values():
        latest = max(group, key=lambda attempt: attempt['review_rejection']['at'])
        feedback = latest['review_rejection']['reason']
        repeated = [a for a in group if a['review_rejection']['reason'] == feedback]
        if len(repeated) < 2 and len(group) < 3:
            continue
        questions = sorted(latest.get('supplement_questions', {}))
        subject = 'questions '+', '.join(questions) if questions else 'the assigned review'
        return dict(reason='review-format', questions=questions, feedback=feedback,
                    attempts=sorted(a['id'] for a in group),
                    instruction='Report the missing independent answer for '+subject+'. '
                    'The reviewer returned invalid answers again for the same evidence. '
                    'Keep the existing observations. The latest correction was to '+feedback.rstrip('.')+'.')


def apply_supplement(scope, original, items, answers):
    require(isinstance(answers, dict) and set(answers) == set(items),
            'review-supplement: answer every assigned ID exactly once')
    rows = list(original['coverage'])
    ambiguities = dict(enumerate(original.get('ambiguities', []), 1))
    dispositions = []
    for key, item in items.items():
        answer = answers[key]
        require(isinstance(answer, dict), 'review-supplement: expected an object for '+key)
        if 'missing' in item:
            require(set(answer) == set(item['missing']), 'review-supplement: fill only the missing fields for '+key)
            rows[int(key[1:])-1] = dict(item['row'], **answer)
            continue
        if 'replace' in item or 'requirement' in item:
            require('kind' not in answer and 'row' not in answer,
                    'review-supplement: expected a direct coverage row for '+key)
        if 'requirement' in item:
            require(answer.get('requirement') == item['requirement'],
                    'review-supplement: cover the assigned original wording for '+key)
        if 'replace' in item:
            if reading := item.get('as_written'):
                prior = item['replace']
                require(all(answer.get(k) == prior[k] for k in ('requirement', 'artifact'))
                        and (answer.get('verdict') != 'FAIL' or answer.get('counterexample') is not None),
                        'review-supplement: settle the same claim and cite its counterexample on failure')
                if answer.get('verdict') == 'PASS':
                    evidence = answer.get('observation')
                    require(isinstance(evidence, str) and reading['claim'] in ' '.join(evidence.translate(QUOTES).split())
                            and not qualified_reading(answer),
                            'review-supplement: support the literal claim in context or report the remaining gap')
            rows[int(key[1:])-1] = answer
            continue
        if 'requirement' in item:
            rows.append(answer)
            continue
        kind = answer.get('kind')
        finding = answer.get('row')
        expected = {'defect': 'FAIL', 'unverified': 'UNVERIFIABLE', 'checker-gap': 'PASS', 'resolved': 'PASS'}
        if isinstance(kind, str) and '/' in kind:
            label, _, verdict = kind.partition('/')
            if expected.get(label) == verdict:
                kind = label
        if isinstance(finding, dict) and isinstance(finding.get('requirement'), str):
            require(finding['requirement'] in scope['request'],
                    'review-supplement: '+key+'.row.requirement must quote the original user request exactly. '
                    'Quote the clause naming the specification and put its details in row.observation.')
        require(isinstance(kind, str) and kind in expected and isinstance(finding, dict)
                and finding.get('verdict') == expected[kind]
                and isinstance(finding.get('requirement'), str) and finding['requirement'].strip()
                and finding['requirement'] in scope['request']
                and (kind != 'defect' or finding.get('counterexample') is not None),
                'review-supplement: classify and cite evidence for '+key)
        if 'ambiguity' in item:
            index = item['ambiguity']
            require(index in ambiguities and ambiguities[index] == item['finding']
                    and kind in ('resolved', 'defect', 'unverified'),
                    'review-supplement: classify the same source question for '+key)
            if kind == 'unverified':
                explanation = {field: answer.get(field) for field in ('decision_needed', 'why_conditional_fails')}
                require(all(isinstance(text, str) and text.strip() for text in explanation.values()),
                        'review-supplement: cite the specific decision and why both readings cannot be satisfied')
                ambiguities[index] = dict(ambiguities[index], requirement=finding['requirement'], **explanation)
            else:
                # The second reader has either resolved both readings on the
                # same bytes or supplied a concrete contradiction in a FAIL row.
                require(finding.get('artifact'), 'review-supplement: cite the actual file for '+key)
                del ambiguities[index]
        rows.append(finding)
        dispositions.append(dict(id=key, finding=item['finding'], kind=kind, row=finding))
    merged = dict(original, coverage=rows)
    if 'ambiguities' in original:
        merged['ambiguities'] = list(ambiguities.values())
    return merged, dispositions


def coverage_rows(root, scope, rows, *, complete=True):
    require(isinstance(rows, list) and rows, 'review-coverage: missing observations on the original request')
    observations = []
    request = scope['request']
    folded_request = request.translate(QUOTES)
    titles = scope.get('criterion_titles', {})
    fields = coverage_fields(scope)
    for number, row in enumerate(rows, 1):
        row = coverage_row(scope, row)
        if not isinstance(row, dict) or set(row) != fields:
            missing = fields.difference(row) if isinstance(row, dict) else fields
            details = ('missing '+', '.join(sorted(missing)) if missing
                       else 'expected only '+', '.join(sorted(fields)))
            raise QualityError(f'review-coverage: invalid observation fields in row {number}: {details}')
        phrase, criteria, verdict, artifact, observed = (row[k] for k in (
            'requirement', 'criteria', 'verdict', 'artifact', 'observation'))
        require(isinstance(phrase, str) and phrase.strip(), 'review-coverage: missing original requirement')
        # Some providers render straight and typographic quotes interchangeably.
        # Preserve the exact original substring in the receipt.
        require(isinstance(criteria, list) and all(isinstance(ac, str) and ac in scope['criteria'] for ac in criteria),
                'review-coverage: cite only actual criterion IDs')
        require(verdict in ('PASS', 'FAIL', 'UNVERIFIABLE') and isinstance(observed, str) and observed.strip(),
                'review-coverage: missing verdict or decisive observation')
        counterexample = row.get('counterexample')
        if scope.get('review_phrases') and verdict == 'FAIL':
            require(counterexample is not None, 'review-coverage: cite the expected and actual result of the failure')
        if counterexample is not None:
            require(isinstance(counterexample, dict) and set(counterexample) == {'subject', 'expected', 'actual'}
                    and isinstance(counterexample['subject'], str) and counterexample['subject'].strip()
                    and len(encode(counterexample)) <= 2048
                    and encode(counterexample['expected']) != encode(counterexample['actual']),
                    'review-coverage: invalid counterexample')
            verdict = 'FAIL'
        quoted = phrase.translate(QUOTES).strip()
        start = folded_request.find(quoted)
        if start < 0:
            quoted = re.sub(r'\s+\([^()\n]+\)$', '', quoted)
            start = folded_request.find(quoted)
        if start < 0 and verdict == 'PASS' and any(titles.get(ac) and titles[ac] in phrase for ac in criteria):
            # Supplemental criteria still run at the Gate. They do not prove a request clause.
            continue
        require(start >= 0, 'review-coverage: quote the original request')
        require(artifact is not None or verdict != 'PASS', 'review-coverage: PASS needs a reviewed file')
        require(artifact is None or isinstance(artifact, str), 'quality-evidence-path: use a project-relative file')
        if verdict == 'PASS' and artifact in CLOSE_VIEWS:
            raise QualityError('review-coverage: '+artifact+' changes during close. Cite the frozen review-process '
                               'file for a process claim or the reviewed product for a product claim. '
                               'Report UNVERIFIABLE if neither establishes the requirement.')
        if complete and scope.get('coverage_version') == 2 and verdict == 'PASS':
            require(not cited_qualification(root, row), 'review-coverage: settle the cited claim as written')
        observation = dict(row, verdict=verdict, requirement=request[start:start+len(quoted)],
                           sha256=digest(read_file(root, artifact)) if artifact is not None else None)
        observations.append(observation)
    if complete:
        require(observations, 'review-coverage: missing observations on the original request')
    excerpts = [row['requirement'] for row in observations]
    if 'obligations' in scope:
        for observation, (start, end) in zip(observations, obligation_spans(scope, excerpts)):
            observation['obligations'] = [item['ref'] for item in scope['obligations']
                                          if item['start'] < end and item['end'] > start]
        if complete and (gap := next(obligation_gaps(scope, excerpts), None)):
            raise QualityError('review-coverage: missing original wording: '+gap[2])
    elif scope.get('review_phrases') and scope.get('request_sha256'):
        # Registered checks already cover part of the request. Identify only
        # the quoted observations, leaving the original coverage rules intact.
        for observation, (start, end) in zip(observations, obligation_spans(scope, excerpts)):
            if start >= 0:
                observation['obligations'] = [f"request:{scope['request_sha256']}:{start}:{end}"]
    for phrase in scope.get('review_phrases', []) if complete else ():
        require(any(phrase in excerpt for excerpt in excerpts) or not uncovered_phrases(phrase, excerpts),
                'review-coverage: missing original wording: '+phrase)
    return observations


def judged_rows(root, scope, rows):
    allowed = scope['judgments']
    require(isinstance(rows, list), 'review-verdicts: expected an array of verdict rows')
    observations = {}
    fields = {'id', 'verdict', 'artifact', 'observation'}
    for row in rows:
        require(isinstance(row, dict) and fields <= row.keys() <= fields | {'calibration'},
                'review-verdicts: invalid observation fields')
        identity, verdict, artifact, observed = (row[k] for k in ('id', 'verdict', 'artifact', 'observation'))
        if isinstance(identity, str) and identity not in allowed and identity in scope['criteria']:
            continue
        require(isinstance(identity, str) and identity in allowed and identity not in observations,
                'review-verdicts: each ID must be assigned to this ticket only once')
        require(verdict in ('PASS', 'FAIL', 'UNVERIFIABLE') and isinstance(observed, str) and observed.strip()
                and '\x00' not in observed, 'review-verdicts: missing verdict or decisive observation')
        require(verdict != 'UNVERIFIABLE' or re.search(r'PROBE=.+REASON=.', ' '.join(observed.split())),
                'review-verdicts: UNVERIFIABLE needs PROBE and REASON')
        fixture = allowed[identity]
        require(fixture is None or artifact == fixture, 'review-verdicts: calibration must cite '+str(fixture))
        require(artifact is None and verdict != 'PASS' or isinstance(artifact, str) and not re.search(r'[|\r\n\x00]', artifact),
                'review-verdicts: expected a project-relative artifact file')
        # Calibration evidence still comes from its own assigned, bound fixture rows.
        observations[identity] = {key: row[key] for key in fields}
        observations[identity]['sha256'] = digest(read_file(root, artifact)) if artifact is not None else None
    for identity in allowed:
        if '#' in identity:
            parent = observations.get(identity.split('#')[0], {})
            require(parent.get('verdict') != 'PASS' or identity in observations,
                    'review-verdicts: missing calibration observation '+identity)
        else:
            require(identity in observations, 'review-verdicts: missing judgment '+identity)
    return list(observations.values())


def requested_plan_files(root, request):
    """Only attest declared file assignments. No ticks, instructions, owners or private paths."""
    if not re.search(r'\bwork[ -]plans?\b|工作计划|任务计划|工作规划', request, re.I):
        return None
    text = read_file(root, '.goal/work-plan.md').decode('utf-8')

    def public_file(name):
        # Simple declarations may refer to future products. A phrase with
        # spaces could also be a note. Require its exact file, without
        # following a symlink in any component or reading the product.
        if re.fullmatch(r'(?:[\w-][\w.-]*/)*[\w-][\w.-]*', name):
            return True
        if ' ' not in name or '\\' in name or not name.isprintable():
            return False
        parts = name.split('/')
        if any(not part or part.startswith('.') for part in parts):
            return False
        path = root
        try:
            for part in parts[:-1]:
                path = path/part
                if not stat.S_ISDIR(path.lstat().st_mode):
                    return False
            return stat.S_ISREG((path/parts[-1]).lstat().st_mode)
        except OSError:
            return False

    assignments = []
    for line in text.splitlines():
        if not (task := re.match(r'^- \[[ x]\] (T[0-9]+)\b', line)):
            continue
        columns = [m[1] for field in line.split('|')[1:] if (m := re.fullmatch(r'\s*files[=:]\s*(.*)', field))]
        if len(columns) != 1:
            continue
        files = sorted({p for part in columns[0].split(',') if public_file(p := part.strip())})
        if files:
            assignments.append(dict(task=task[1], files=files))
    return assignments


def process_basis(root, host, runner):
    path = host/('ordinary-process-'+runner['run']+'.json')
    if path.exists():
        saved = json.loads(read_file(root, path.relative_to(root).as_posix()))
        payload = saved['payload']
        require(digest(encode(payload)) == saved['sha256'] and payload['run'] == runner['run'],
                'review-coverage: corrupt ordinary process receipt')
        return payload['basis']
    return None


def coverage_status(root, contract, artifact, iteration):
    if not coverage_required(root):
        return None
    runner = json.loads(read_file(root, '.goal/runner.json'))
    reports = []
    rejected = []
    pending_supplements = set()
    uncovered = {}
    host = root/'.goal/evidence/host'
    ordinary = not (host/'desktop-delivery.json').exists()
    basis_loaded, basis = False, None
    plan_files = None
    versions = {}
    def same_process(scope):
        nonlocal basis_loaded, basis
        if not basis_loaded:
            basis = process_basis(root, host, runner)
            basis_loaded = True
        return scope.get('process_basis') == basis

    def current_version(name):
        if name not in versions:
            try:
                versions[name] = digest(read_file(root, name))
            except (OSError, QualityError):
                versions[name] = None
        return versions[name]

    for path in sorted((root/'.goal/evidence/host').glob('attempt-*.json')):
        envelope = json.loads(read_file(root, path.relative_to(root).as_posix()))
        record = envelope['payload']
        if not delivery_review(record):
            continue
        scope = record.get('review') or {}
        result = record.get('review_result') or {}
        pending = record.get('supplement_needed')
        rejection = record.get('review_rejection')
        if record.get('run') == runner['run'] and scope.get('contract') == contract and (pending or result or rejection):
            if 'review_kind' in record:
                require(record.get('review_binding') == review_binding(record), 'review-coverage: binding mismatch')
                if 'plan_files' in scope:
                    if plan_files is None:
                        plan_files = requested_plan_files(root, scope['request'])
                    if plan_files != scope['plan_files']:
                        continue
                if any(current_version(n) != version for n,version in record['review_versions'].items()):
                    continue
                if (frozen := record.get('review_history')) and (
                        Path(frozen).name != 'review-process-'+str(current_version(frozen))+'.jsonl'):
                    continue
        if (rejection and record['phase'] == 'returned' and record['ready'] and not record.get('stale_return')
                and record['run'] == runner['run'] and scope.get('contract') == contract
                and scope.get('artifact') == artifact and rejection['return_sha256'] in record['receipts']
                and ('process_basis' not in scope or same_process(scope))
                and all(current_version(name) == expected for name, expected in record.get('sources_shown', {}).items())):
            require(digest(encode(record)) == envelope['sha256'], 'review-coverage: corrupt rejection receipt')
            rejected.append(record)
        if (pending and record['phase'] == 'returned' and not record.get('stale_return')
                and record.get('run') == runner['run'] and scope.get('contract') == contract
                and scope.get('iteration') == iteration and scope.get('artifact') == artifact):
            require(digest(encode(record)) == envelope['sha256'] and pending['return_sha256'] in record['receipts'],
                    'review-coverage: corrupt supplement request')
            if 'process_basis' not in scope or same_process(scope):
                pending_supplements.add(record['id'])
                uncovered[record['id']] = pending.get('uncovered', [])
        if not (record['phase'] == 'returned' and record.get('run') == runner['run']
                and scope.get('contract') == contract and scope.get('artifact') == artifact
                and isinstance(scope.get('iteration'), int) and scope['iteration'] <= iteration and result.get('coverage')):
            continue
        require(record.get('version') == 1 and digest(encode(record)) == envelope['sha256']
                and record['ready'] and result['return_sha256'] in record['receipts'],
                'review-coverage: corrupt host receipt')
        # A missing fact stays missing when only the iteration counter advances.
        # Passing and failing judgments keep their original Gate iteration.
        verdicts = {row['verdict'] for row in result['coverage']}
        evidence_gap = (ordinary and not scope.get('review_phrases') and 'FAIL' not in verdicts
                        and ('UNVERIFIABLE' in verdicts or result.get('ambiguities')))
        if scope['iteration'] != iteration and not evidence_gap:
            continue
        if (evidence_gap or ordinary and 'process_basis' in scope and verdicts == {'PASS'}) and not same_process(scope):
            continue
        if any(current_version(name) != expected for name, expected in record.get('sources_shown', {}).items()):
            continue
        current = [row for row in result['coverage'] if row['artifact'] is None
                   or row['sha256'] is not None and current_version(row['artifact']) == row['sha256']]
        if len(current) == len(result['coverage']):
            reports.append((record['id'], result))
        elif ordinary and (blocking := [row for row in current if row['verdict'] != 'PASS']):
            # A stale positive citation cannot discard an independent, still-current
            # defect or evidence gap. A partial report can only block delivery.
            reports.append((record['id'], dict(result, coverage=blocking)))
    outstanding = pending_supplements.difference(result.get('supplements') for _, result in reports)
    # A later same-version review cannot discard an open contrary finding.
    defects = [row for _, result in reports for row in result['coverage'] if row['verdict'] != 'PASS']
    if not reports or outstanding and not any(row['verdict'] == 'FAIL' for row in defects):
        if gap := review_format_gap(rejected, outstanding):
            return dict(status='unverifiable', gap=gap, receipts=gap['attempts'], observations=[], ambiguities=[])
        result = dict(status='pending', supplements=sorted(outstanding)) if outstanding else dict(status='pending')
        if missing := sorted({key for ticket in outstanding for key in uncovered.get(ticket, ())}):
            result['uncovered'] = missing
        return result
    ambiguities = [row for _, result in reports for row in result.get('ambiguities', [])]
    status = ('failed' if any(row['verdict'] == 'FAIL' for row in defects) else
              'unverifiable' if defects or ambiguities else 'passed')
    result = dict(status=status, receipts=[identity for identity, _ in reports],
                  observations=defects or reports[0][1]['coverage'], ambiguities=ambiguities)
    if ordinary and status == 'unverifiable':
        unique = {}
        for observation in defects:
            unique.setdefault(encode(observation), observation)
        result['observations'] = list(unique.values())
        result['instruction'] = ('Use the quoted observations below. Supply a missing, scoped check or repair the '
                                 'deliverable, then refresh. A new iteration alone does not provide evidence. '
                                 'If the historical fact can no longer be observed, report that specific gap.')
    return result


def acceptance_freeze(project, info, visual, *, stamping=False):
    """Original intent and known answers are instruments for every task."""
    root = Path(project).resolve(strict=True)
    goal = root/'.goal/goal.md'
    text = goal.read_text().replace('\r', '') if goal.exists() else ''
    clean = re.sub(r'<!--[\s\S]*?-->', '', text)
    objectives = brief_sections(clean)
    brief = dict(objectives=objectives, original_requests=info['original_requests'])
    tokens = ['brief='+digest(encode(brief))+';']
    anchors = {}
    for identity, row in re.findall(r'^- (AC-[0-9]+)\s*\|([^\n]*)$', clean, re.M):
        row = re.sub(r'`[^`]*`', '', row)
        if not re.search(r'\bcalib:[^|]*(?:good|bad)\s*=', row):
            continue
        pair = {}
        for kind in ('good', 'bad'):
            match = re.search(r'\bcalib:[^|]*\b'+kind+r'\s*=\s*([^ |]+)', row)
            require(match is not None, 'calibration-malformed:'+identity+' needs good and bad anchors')
            pair[kind] = calibration_anchor(root, match[1], identity+'/'+kind)
        require(pair['good']['sha256'] != pair['bad']['sha256'],
                'calibration-identical:'+identity+' good and bad anchors have identical bytes')
        anchors[identity] = pair
    if anchors:
        tokens.append('calibration='+digest(encode(anchors))+';')
    if visual:
        tokens.extend(['quality='+digest(visual)+';', 'quality-ac='+info['declaration']['ac']+';'])
    if coverage_required(root) or stamping and coverage_at_stamp(root, info, clean):
        tokens.append(ORIGINAL_REVIEW+';')
    return ''.join(tokens)


def review(project, evidence):
    root = Path(project).resolve(strict=True)
    info, _ = contract(root)
    if not info['required']:
        return
    value = json.loads(read_file(root, evidence))
    validate_review(root, info['declaration']['views'], value)


def validate_review(root, views, value, *, observation=False):
    """Validate the observed images in a negative report as rigorously as a passing report."""
    require(isinstance(value, dict) and {'version', 'views', 'findings', 'summary'} <= set(value)
            and type(value['version']) is int and value['version'] == 1, 'quality-review: invalid review record')
    require(isinstance(value['findings'], list) and all(isinstance(x, str) and x.strip() for x in value['findings']),
            'quality-review: findings must be a list of nonempty strings describing unresolved goal-related defects; '
            'preserve the original report and request a correctly shaped cold review, never erase defects to pass')
    if not observation:
        require(not value['findings'], 'quality-open-findings: '+str(value['findings']))
        require(value.get('verdict', 'PASS') == 'PASS' and value.get('completion_eligible', True) is True,
                'quality-review-conflict: review does not grant a quality PASS')
    require(isinstance(value['summary'], str) and value['summary'].strip(), 'quality-review: missing observed comparison')
    require(isinstance(value['views'], dict) and set(value['views']) == set(views),
            'quality-review: cover every declared view exactly')
    artifacts, images = set(), set()
    for name, item in value['views'].items():
        require(isinstance(item, dict) and {'artifact', 'sha256'} <= set(item)
                and isinstance(item['sha256'], str) and SHA.fullmatch(item['sha256']), 'quality-review: invalid view evidence '+name)
        if observation:
            require(item.get('verdict') in ('PASS', 'FAIL', 'UNVERIFIABLE'),
                    'quality-review-conflict: invalid view verdict: '+name)
        else:
            require(item.get('verdict', 'PASS') == 'PASS',
                    'quality-review-conflict: declared view did not pass: '+name)
        data = read_file(root, item['artifact'])
        require(data.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')) or
                (data.startswith(b'RIFF') and data[8:12] == b'WEBP'), 'quality-review: actual image required for '+name)
        require(digest(data) == item['sha256'], 'quality-review: changed view evidence '+name)
        require(item['artifact'] not in artifacts and item['sha256'] not in images,
                'quality-review: one image cannot stand in for different views')
        artifacts.add(item['artifact'])
        images.add(item['sha256'])


def context(project):
    try:
        info, frozen = contract(project)
        info['acceptance_sha256'] = digest(acceptance_freeze(project, info, frozen).encode())
        info['error'] = None
        info['frozen_sha256'] = digest(frozen) if frozen else None
    except (QualityError, OSError) as exc:
        try:
            info, _ = inspect(project)
        except QualityError:
            info = dict(required=True, signals=[], original_requests=[], declaration=None)
        info.update(error=str(exc), frozen_sha256=None, acceptance_sha256=None)
    if info['required']:
        info['guidance'] = ('Read references/packs/visual.md. Give the cold seat the verbatim request, AC, anchors, '
            'actual views and this review_template. findings is a list of strings; retain detailed observations in extra fields. '
            'A successful report-format check is not a quality PASS. Keep reviewed images immutable; '
            'changed evidence needs a fresh worker/ticket after booking this wave. Bind the actual review JSON as the quality AC artifact.')
        info['review_template'] = dict(version=1, views={v:dict(artifact=None, sha256=None) for v in
            (info['declaration'] or {}).get('views', [])}, findings=None, summary=None)
    elif info['error']:
        info['guidance'] = 'Read references/packs/instrument.md. Preserve the original request and use distinct, frozen calibration anchors with content-bound grades.'
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('freeze', 'review', 'coverage', 'context'))
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--evidence')
    parser.add_argument('--stamp', action='store_true')
    parser.add_argument('--artifact')
    parser.add_argument('--iteration', type=int)
    args = parser.parse_args()
    if args.command == 'freeze':
        info, frozen = contract(args.project)
        print(acceptance_freeze(args.project, info, frozen, stamping=args.stamp), end='')
    elif args.command == 'review':
        review(args.project, args.evidence)
    elif args.command == 'coverage':
        root = args.project.resolve(strict=True)
        contract_sha = digest((root/'.goal/goal.md').read_text().encode())
        status = coverage_status(root, contract_sha, args.artifact, args.iteration)
        if status and status['status'] != 'passed':
            print('original-request-review:'+status['status'])
            sys.exit(2)
    else:
        print(json.dumps(context(args.project), ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print('QUALITY: ERROR '+str(exc), file=sys.stderr)
        sys.exit(2)
