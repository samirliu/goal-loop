"""Verify the public diagram bundle and print the implementation commit it cites."""
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def check(condition, detail):
    if not condition:
        raise ValueError(f'architecture out of date: {detail}')


def check_file(path, expected):
    check(hashlib.sha256(path.read_bytes()).hexdigest() == expected, path.relative_to(ROOT))


def source_revision():
    index = json.loads((HERE / 'checks.json').read_text())
    version = (ROOT / 'VERSION').read_text().strip()
    pin = index['source_revision']
    check(index['plugin_version'] == version, 'plugin version')
    check(re.fullmatch('[0-9a-f]{40}', pin), 'Git revision')
    for name, expected in index['sources'].items():
        check_file(ROOT / name, expected)

    localized = {}
    for name, locale, readme in [('goal-loop', 'zh-CN', 'README.zh-CN.md'), ('goal-loop.en', 'en', 'README.md')]:
        row = index['diagrams'][name]
        definition = HERE / row['definition']
        html = HERE / row['html']
        preview = HERE / row['preview']['path']
        check_file(definition, row['definition_sha256'])
        check_file(html, row['html_sha256'])
        check_file(preview, row['preview']['sha256'])
        doc = json.loads(definition.read_text())
        meta = doc['meta']
        check(row['locale'] == meta['locale'] == locale and version in meta['title'], name)
        check(meta['repository']['revision'] == pin and pin in html.read_text(), f'{name} source links')
        check(meta['output'] == html.relative_to(ROOT).as_posix(), f'{name} output')
        links = (ROOT / readme).read_text()
        for path in (preview, html):
            check(f'({path.relative_to(ROOT).as_posix()})' in links, f'{readme} link to {path.name}')

        refs = [(item['id'], src['path'], src['line'], src['end_line'])
                for item in doc['components'] for src in item['sources']]
        check(len(refs) == row['source_references'], f'{name} references')
        check({ref[1] for ref in refs} == set(index['sources']), f'{name} cited files')
        edges = [(edge['id'], edge['from'], edge['to']) for edge in doc['connections']]
        localized[locale] = (sorted(refs), sorted(edges))

    check(localized['en'] == localized['zh-CN'], 'localized sources or connections')
    check(index['preview'] == index['diagrams'][index['entry'].removesuffix('.html')]['preview'],
          'default preview')
    return pin


if __name__ == '__main__':
    print(source_revision())
