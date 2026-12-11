"""Executable design example: issue the commissioned cards and audit the methods used.

Each pass uses a fresh local directory. The planner has only a page catalogue
and host read receipts. The independent checker holds the original source rows.
This is an architecture fixture, outside the plugin and its business metrics.
"""
import hashlib
import json
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory


FIELDS = ('district', 'audience')
DISTRICTS = ('east', 'west')
AUDIENCES = ('crew', 'visitors', 'suppliers')
UNITS = tuple(dict(id=f'card-{i}', district=d, audience=a)
              for i, (d, a) in enumerate(product(DISTRICTS, AUDIENCES), 1))


def encode(value):
    return json.dumps(value, sort_keys=True).encode()


def digest(content):
    return hashlib.sha256(content).hexdigest()


def make_sources(root, units):
    catalogue, originals = [], []
    for district in DISTRICTS:
        for audience in AUDIENCES:
            tags = dict(district=district, audience=audience)
            page = f'{district}-{audience}.json'
            notices = []
            for unit in units:
                if any(tags[key] != unit[key] for key in FIELDS):
                    continue
                for revision in (1, 2):
                    notice = dict(card=unit['id'], revision=revision, source=f'{page}/{revision}',
                                  text=f"{unit['id']} duty at {7 + revision}:00", **tags)
                    notices.append(notice)
            originals.extend(notices)
            raw = encode(notices)
            (root/page).write_bytes(raw)
            catalogue.append(dict(page=page, version=digest(raw), **tags))
    (root/'catalogue.json').write_bytes(encode(catalogue))
    return catalogue, originals


def pages(catalogue, unit, method):
    return [page for page in catalogue if all(page[k] == unit[k] for k in method)]


def issue(root, catalogue, unit, method, *, fault=None, latest=True):
    returned, reads = [], []
    for page in pages(catalogue, unit, method):
        raw = (root/page['page']).read_bytes()
        assert digest(raw) == page['version']
        reads.append(page)
        returned.extend(json.loads(raw))
    matches = [row for row in returned if row['card'] == unit['id']]
    source = max(matches, key=lambda row: row['revision']) if latest else matches[0]
    product = dict(source=source['source'], text=source['text'], revision=source['revision'])
    if fault == 'bad-revision':
        product['revision'] -= 1
    path = root/(unit['id'] + '.out')
    before = path.read_bytes() if path.exists() else None
    path.write_bytes(encode(product))
    after = path.read_bytes()
    written = json.loads(after)
    before_source = json.loads(before).get('source') if before is not None else None
    # Dropping a return loses attribution while preserving the calls' measured cost.
    visible = [] if fault == 'missing-return' else returned
    consumed = before_source != written['source'] and any(
        row['source'] == written['source'] and row['text'] == written['text'] for row in visible)
    policy = dict(match_fields=method, select_revision='highest' if latest else 'first-in-source')
    receipt = dict(unit=unit['id'], method=method, policy=policy, method_version=digest(encode(policy)), reads=reads,
                   consumed=consumed,
                   returned_source=source['source'] if visible else None,
                   before=digest(before) if before is not None else None,
                   written=written, product=digest(after))
    receipt['id'] = digest(encode(receipt))
    return receipt


def check(root, originals, units):
    for unit in units:
        row = max((r for r in originals if r['card'] == unit['id']), key=lambda r: r['revision'])
        expected = {k: row[k] for k in ('source', 'text', 'revision')}
        if json.loads((root/(unit['id']+'.out')).read_bytes()) != expected:
            return False
    return True


def proposal(catalogue, unit, use, remaining, tried):
    if not use['consumed'] or len(remaining) < 2:
        return None
    parent = use['method']
    for field in FIELDS:
        if field in parent or all(row[field] == unit[field] for row in use['reads']):
            continue
        candidate = (*parent, field)
        if candidate in tried:
            continue
        # Cardinality is known before reading any new business content.
        # Include the trial card once and reserve a complete parent retry.
        costs = [(len(pages(catalogue, u, parent)), len(pages(catalogue, u, candidate))) for u in remaining]
        gain = min(p - c for p, c in costs)
        upper = 1 + max(p for p, _ in costs)
        if len(remaining) * gain > upper:
            return candidate
    return None


def replay(count=6, *, faults=None, allow_trial=True):
    units = UNITS[:count]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        catalogue, originals = make_sources(root, units)
        active, prior = (), None
        tried, proven = set(), set()
        uses, trials = [], []
        reads = extra = 0
        for index, unit in enumerate(units):
            candidate = None
            if allow_trial and prior and not prior['trial'] and prior['method'] == active:
                candidate = proposal(catalogue, units[index - 1], prior, units[index:], tried)
            if candidate:
                tried.add(candidate)
                # One actual extra catalogue read to qualify the proposed narrowing.
                qualified = json.loads((root/'catalogue.json').read_bytes())
                if qualified != catalogue:
                    raise ValueError('catalogue changed during qualification')
                extra += 1
            selected = candidate or active
            use = issue(root, catalogue, unit, selected, fault=(faults or {}).get(unit['id']))
            reads += len(use['reads'])
            passed = check(root, originals, units[:index + 1])
            use.update(trial=bool(candidate), passed=passed)
            uses.append(use)
            if candidate:
                # This fixture has equal page counts for all six scopes. The
                # comparator is the immediately preceding actual use of the parent.
                difference = len(prior['reads']) - len(use['reads'])
                accepted = bool(use['consumed'] and passed and difference > 1)
                trials.append(dict(parent=prior['method_version'], child=use['method_version'],
                                   unit=unit['id'], trial_use=use['id'],
                                   trigger=prior['unit'], parent_use=prior['id'], outcome='kept' if accepted else 'closed',
                                   original_pass=passed))
                if accepted:
                    active = candidate
            elif active and passed and use['consumed']:
                proven.add(active)
            if not passed:
                # Restore the validated method and repair the failed deliverable.
                use = issue(root, catalogue, unit, active)
                reads += len(use['reads'])
                use.update(trial=False, passed=check(root, originals, units[:index + 1]))
                assert use['passed']
                uses.append(use)
            prior = use
        depth = 0
        for length in range(1, len(active) + 1):
            if active[:length] not in proven:
                break
            depth = length
        return dict(gate=check(root, originals, units), delivered=len(units), source_reads=reads,
                    qualification_reads=extra, total_reads=reads + extra, depth=depth, trials=trials, actual=uses)


def quality_replay():
    """First-pass revision errors per card, at a fixed one-page read allowance."""
    units = UNITS[:3]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        catalogue, originals = make_sources(root, units)
        parent = issue(root, catalogue, units[0], FIELDS, latest=False)
        parent_pass = check(root, originals, units[:1])
        # Diagnose the observed counterexample using the returned versions.
        card_path = root/(units[0]['id'] + '.out')
        notices = json.loads((root/parent['reads'][0]['page']).read_bytes())
        recorded = json.loads(card_path.read_bytes())
        revision_loss = any(n['card'] == units[0]['id'] and n['revision'] > recorded['revision'] for n in notices)
        if parent_pass or not revision_loss:
            raise ValueError('missing first-pass revision loss')
        repair = issue(root, catalogue, units[0], FIELDS)
        assert check(root, originals, units[:1])
        use = issue(root, catalogue, units[1], FIELDS, latest=True)
        trial_pass = check(root, originals, units[:2])
        reuse = issue(root, catalogue, units[2], FIELDS)
        gate = check(root, originals, units)
        assert use['consumed'] and reuse['consumed'] and gate
        assert parent['method_version'] != use['method_version'] == reuse['method_version']
        assert len(parent['reads']) == len(use['reads']) == 1 and trial_pass
        return dict(parent_use=parent, candidate_use=use, subsequent_use=reuse,
                    first_pass_errors=[int(not parent_pass), int(not trial_pass)],
                    first_pass_page_reads=[len(parent['reads']), len(use['reads'])],
                    diagnosis_page_reads=1, repair_page_reads=len(repair['reads']),
                    reuse_page_reads=len(reuse['reads']), delivered=len(units), gate=gate)


def no_residual_loss():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        catalogue, originals = make_sources(root, UNITS)
        unit, remaining = UNITS[2], UNITS[3:]
        # Here the parent's district already returned only the required audience.
        allowed = [page for page in catalogue if page['district'] != unit['district']
                   or page['audience'] == unit['audience']]
        use = issue(root, allowed, unit, ('district',))
        assert use['consumed'] and check(root, originals, [unit]) and len(use['reads']) == 1
        assert proposal(allowed, unit, use, remaining, set()) is None
        return dict(parent_consumed=True, parent_pass=True, remaining=len(remaining), proposed=False)


def main():
    ordinary = replay(1)
    baseline = replay(allow_trial=False)
    chain = replay()
    missing = replay(faults={'card-3': 'missing-return'})
    regression = replay(faults={'card-4': 'bad-revision'})
    tie = replay(5)
    assert ordinary['gate'] and ordinary['depth'] == 0 and ordinary['qualification_reads'] == 0
    assert all(r['gate'] for r in (baseline, chain, missing, regression, tie))
    assert (baseline['total_reads'], chain['source_reads'], chain['qualification_reads']) == (36, 15, 2)
    assert chain['depth'] == 2 and [t['trigger'] for t in chain['trials']] == ['card-1', 'card-3']
    assert [r['product'] for r in baseline['actual']] == [r['product'] for r in chain['actual']]
    uses = {r['id']: r for r in chain['actual']}
    for trial in chain['trials']:
        assert uses[trial['parent_use']]['method_version'] == trial['parent']
        assert uses[trial['trial_use']]['method_version'] == trial['child']
    assert chain['trials'][0]['child'] == chain['trials'][1]['parent']
    assert missing['depth'] == 1 and len(missing['trials']) == 1
    assert regression['depth'] == 1 and not regression['trials'][-1]['original_pass']
    assert [u['passed'] for u in regression['actual'] if u['unit'] == 'card-4'] == [False, True]
    assert tie['depth'] == 1 and len(tie['trials']) == 1
    print(json.dumps(dict(one_card=ordinary, original_method=baseline, improved=chain,
                          missing_return=missing, regression=regression, break_even=tie,
                          quality_only=quality_replay(), no_parent_loss=no_residual_loss()), indent=2))


if __name__ == '__main__':
    main()
