"""Verify the public architecture bundle and print the implementation commit it cites."""
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EVIDENCE = re.compile(
    r'<script id="archify-source-evidence-data" type="application/json">(.*?)</script>',
    re.S,
)


def check(condition, detail):
    if not condition:
        raise ValueError(f'architecture out of date: {detail}')


def check_file(path, expected):
    check(path.is_file(), path.relative_to(ROOT))
    check(hashlib.sha256(path.read_bytes()).hexdigest() == expected, path.relative_to(ROOT))


def embedded_evidence(html):
    match = EVIDENCE.search(html.read_text())
    check(match is not None, f'{html.name} source evidence')
    evidence = json.loads(match.group(1))
    check(evidence.get('verified') is True, f'{html.name} verified evidence')
    return html.read_text(), evidence


def source_revision():
    index = json.loads((HERE / 'checks.json').read_text())
    version = (ROOT / 'VERSION').read_text().strip()
    pin = index['source_revision']
    check(index['plugin_version'] == version, 'plugin version')
    check(re.fullmatch('[0-9a-f]{40}', pin), 'Git revision')
    for name, expected in index['sources'].items():
        check_file(ROOT / name, expected)

    index_doc = (HERE / index.get('index', 'README.md')).read_text()
    used, localized = set(), {}
    for name, row in index['diagrams'].items():
        definition = HERE / row['definition']
        html = HERE / row['html']
        check_file(definition, row['definition_sha256'])
        check_file(html, row['html_sha256'])
        doc = json.loads(definition.read_text())
        meta = doc['meta']
        check(row['locale'] == meta['locale'], f'{name} locale')
        check(version in meta['title'], f'{name} version')
        check(meta['repository']['revision'] == pin, f'{name} repository revision')
        check(meta['output'] == html.relative_to(ROOT).as_posix(), f'{name} output')
        check(f'({html.name})' in index_doc, f'architecture index link to {html.name}')

        refs = [(item['id'], src['path'], src['line'], src['end_line'])
                for item in doc['components'] for src in item['sources']]
        check(len(refs) == row['source_references'], f'{name} references')
        check(all(0 < src['line'] <= src['end_line'] for item in doc['components']
                  for src in item['sources']), f'{name} source ranges')
        used.update(ref[1] for ref in refs)

        html_text, evidence = embedded_evidence(html)
        check(evidence['repository']['revision'] == pin and pin in html_text,
              f'{name} source links')
        check(evidence['referenceCount'] == len(refs), f'{name} evidence references')
        check(sum(len(items) for items in evidence['nodes'].values()) == len(refs),
              f'{name} evidence nodes')
        check(set(row['gates']) == {'validate', 'deliver', 'check', 'browser-check'}
              and all(value == 'pass' for value in row['gates'].values()), f'{name} gates')

        if row.get('svg'):
            svg = HERE / row['svg']
            check_file(svg, row['svg_sha256'])
            check(version in svg.read_text(), f'{name} svg title')
        doc_path = (ROOT if row['doc'] in ('README.md', 'README.zh-CN.md') else HERE) / row['doc']
        check(doc_path.is_file(), f'{name} documentation')
        links = doc_path.read_text()
        if row['doc'] in ('README.md', 'README.zh-CN.md'):
            for path in (html, HERE / row['preview']['path'] if row.get('preview') else None):
                if path is not None:
                    check(f'({path.relative_to(ROOT).as_posix()})' in links,
                          f'{row["doc"]} link to {path.name}')
        else:
            for target in [html, HERE / row['svg'] if row.get('svg') else None]:
                if target is not None:
                    check(f'(./{target.name})' in links or f'({target.name})' in links,
                          f'{name} documentation link to {target.name}')

        visual = row.get('preview') or row.get('visual')
        check(visual is not None and all(value == 'pass' for value in visual['checks'].values()),
              f'{name} visual checks')
        check(bool(re.fullmatch('[0-9a-f]{64}', visual['source_sha256'])), f'{name} capture digest')
        check(visual['source_capture'].endswith('.visual-check.1440x900.light.png'),
              f'{name} capture source')
        if row.get('preview'):
            preview = HERE / row['preview']['path']
            check_file(preview, row['preview']['sha256'])
            crop = row['preview']['crop']
            check(set(crop) == {'x', 'y', 'width', 'height'}
                  and all(type(value) is int for value in crop.values())
                  and crop['x'] >= 0 and crop['y'] >= 0 and crop['width'] > 0 and crop['height'] > 0,
                  f'{name} preview crop')
        edges = [(edge['id'], edge['from'], edge['to']) for edge in doc['connections']]
        localized[name] = (sorted(refs), sorted(edges))

    check(used == set(index['sources']), 'cited files')
    check(localized['goal-loop'][0] == localized['goal-loop.en'][0]
          and localized['goal-loop'][1] == localized['goal-loop.en'][1],
          'localized sources or connections')
    check(index['preview'] == index['diagrams'][index['entry'].removesuffix('.html')]['preview'],
          'default preview')
    return pin


if __name__ == '__main__':
    print(source_revision())
